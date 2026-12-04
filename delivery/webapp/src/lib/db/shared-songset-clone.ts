import "server-only";

import { randomUUID } from "node:crypto";

import { and, asc, eq, inArray, isNull, sql } from "drizzle-orm";
import { nanoid } from "nanoid";

import { db } from "@/db";
import { mutationDb } from "@/db/mutation-db";
import {
  glueJobs,
  glueTakes,
  recordings,
  songsetItems,
  songsets,
  users,
} from "@/db/schema";
import { loadSongsetBoundaries } from "@/lib/glue/boundaries";
import { loadResolvedGlueJunctions } from "@/lib/glue/resolve";
import { glueTakeR2Key } from "@/lib/glue/storage-keys";
import { createR2ClientFromEnv } from "@/lib/r2/client";
import {
  buildSharedSongsetClone,
  type VisibleSourceItem,
} from "@/lib/db/shared-songset-clone-plan";

/**
 * Copy a Shared Songset into the recipient's account (spec: "Copy to my
 * account"). The copy is independent: every in-use Generated Transition is
 * re-stored under the recipient's R2 prefix with its own ready take row and a
 * synthetic ready job row, so deleting the source leaves the copy playable.
 */

export interface CloneSharedSongsetResult {
  id: string;
  name: string;
  skippedGeneratedTransitions: number;
}

/** The two object operations a copy needs; injectable for tests. */
export interface CloneStorage {
  copyObject(sourceKey: string, destinationKey: string): Promise<void>;
  deleteObjects(keys: ReadonlyArray<string | null | undefined>): Promise<void>;
}

/** In-use take ids the source currently exposes at Junctions and boundaries. */
function collectCandidateTakeIds(
  junctionList: readonly { glueEnabled: boolean; fromItemId: string; toItemId: string | null; selectedTake: { id: string } | null }[],
  boundaryList: readonly { target?: string; fromItemId: string; selectedTake: { id: string } | null }[],
  visibleItemIds: readonly string[],
  itemCount: number,
): string[] {
  const ids = new Set<string>();
  const position = new Map(visibleItemIds.map((id, index) => [id, index] as const));
  for (const junction of junctionList) {
    if (!junction.glueEnabled || !junction.selectedTake) continue;
    const from = position.get(junction.fromItemId);
    const to = junction.toItemId === null ? undefined : position.get(junction.toItemId);
    // Adjacency in the filtered order: an omitted item must not inherit a take.
    if (from === undefined || to === undefined || to !== from + 1) continue;
    ids.add(junction.selectedTake.id);
  }
  for (const boundary of boundaryList) {
    if (!boundary.target || !boundary.selectedTake) continue;
    const anchor = boundary.target === "intro" ? visibleItemIds[0] : visibleItemIds[itemCount - 1];
    if (anchor === undefined || boundary.fromItemId !== anchor) continue;
    ids.add(boundary.selectedTake.id);
  }
  return [...ids];
}

/** Next free take ordinal per descriptor among the recipient's existing takes. */
async function allocateOrdinals(
  tx: Parameters<Parameters<typeof mutationDb.transaction>[0]>[0],
  userId: number,
  copiedTakes: ReadonlyMap<string, string>,
): Promise<Map<string, number>> {
  const ordinals = new Map<string, number>();
  const nextByDescriptor = new Map<string, number>();
  for (const descriptorKey of new Set(copiedTakes.values())) {
    // Same definition as `nextTakeOrdinal`: ready history and job rows share
    // one per-descriptor ordinal space.
    const [[takeMax], [jobMax]] = await Promise.all([
      tx
        .select({ value: sql<number | null>`max(${glueTakes.ordinal})` })
        .from(glueTakes)
        .where(
          and(eq(glueTakes.userId, userId), eq(glueTakes.descriptorKey, descriptorKey)),
        ),
      tx
        .select({ value: sql<number | null>`max(${glueJobs.takeOrdinal})` })
        .from(glueJobs)
        .where(
          and(eq(glueJobs.userId, userId), eq(glueJobs.descriptorKey, descriptorKey)),
        ),
    ]);
    nextByDescriptor.set(
      descriptorKey,
      Math.max(Number(takeMax?.value ?? 0), Number(jobMax?.value ?? 0)) + 1,
    );
  }
  // Ascending source take id keeps the allocation deterministic within a copy.
  for (const sourceTakeId of [...copiedTakes.keys()].sort()) {
    const descriptorKey = copiedTakes.get(sourceTakeId);
    if (!descriptorKey) continue;
    const ordinal = nextByDescriptor.get(descriptorKey) ?? 1;
    ordinals.set(sourceTakeId, ordinal);
    nextByDescriptor.set(descriptorKey, ordinal + 1);
  }
  return ordinals;
}

export async function copySongsetFromShare(
  sourceSongsetId: string,
  userId: number,
  storage?: CloneStorage,
): Promise<CloneSharedSongsetResult | null> {
  const source = await db.query.songsets.findFirst({
    where: eq(songsets.id, sourceSongsetId),
  });
  if (!source) return null;

  // Visible items: a soft-deleted Recording is omitted and positions renumber.
  const itemRows = await db
    .select({
      id: songsetItems.id,
      songId: songsetItems.songId,
      recordingHashPrefix: songsetItems.recordingHashPrefix,
      position: songsetItems.position,
      gapBeats: songsetItems.gapBeats,
      crossfadeEnabled: songsetItems.crossfadeEnabled,
      crossfadeDurationSeconds: songsetItems.crossfadeDurationSeconds,
      keyShiftSemitones: songsetItems.keyShiftSemitones,
      tempoRatio: songsetItems.tempoRatio,
      arrangementSteps: songsetItems.arrangementSteps,
      glueEnabled: songsetItems.glueEnabled,
      glueBeats: songsetItems.glueBeats,
      recordingDeletedAt: recordings.deletedAt,
    })
    .from(songsetItems)
    .leftJoin(recordings, eq(songsetItems.recordingHashPrefix, recordings.hashPrefix))
    .where(eq(songsetItems.songsetId, sourceSongsetId))
    .orderBy(asc(songsetItems.position));

  const items: VisibleSourceItem[] = itemRows
    .filter((row) => row.recordingDeletedAt === null)
    .map((row) => ({
      id: row.id,
      songId: row.songId,
      recordingHashPrefix: row.recordingHashPrefix,
      position: row.position,
      gapBeats: row.gapBeats,
      crossfadeEnabled: row.crossfadeEnabled,
      crossfadeDurationSeconds: row.crossfadeDurationSeconds,
      keyShiftSemitones: row.keyShiftSemitones,
      tempoRatio: row.tempoRatio,
      arrangementSteps: row.arrangementSteps,
      glueEnabled: row.glueEnabled,
      glueBeats: row.glueBeats,
    }));

  const boundarySettings = source.boundarySettings ?? {};
  const edgeCrossfades = source.edgeCrossfades ?? {};

  const [junctions, boundaries] = await Promise.all([
    loadResolvedGlueJunctions(sourceSongsetId, source.userId),
    loadSongsetBoundaries(sourceSongsetId, source.userId, boundarySettings),
  ]);

  const visibleItemIds = items.map((item) => item.id);
  const candidateIds = collectCandidateTakeIds(
    junctions,
    boundaries,
    visibleItemIds,
    items.length,
  );

  const sourceTakes = candidateIds.length
    ? await db
        .select()
        .from(glueTakes)
        .where(
          and(
            inArray(glueTakes.id, candidateIds),
            eq(glueTakes.userId, source.userId),
            eq(glueTakes.status, "ready"),
            isNull(glueTakes.purgedAt),
            sql`${glueTakes.r2Key} IS NOT NULL`,
            sql`${glueTakes.seconds} > 0`,
          ),
        )
    : [];

  const sourceJobRows = candidateIds.length
    ? await db
        .select()
        .from(glueJobs)
        .where(
          and(
            inArray(glueJobs.resultingTakeId, candidateIds),
            eq(glueJobs.userId, source.userId),
            eq(glueJobs.songsetId, sourceSongsetId),
          ),
        )
        .orderBy(asc(glueJobs.createdAt))
    : [];
  const sourceJobs = new Map<string, (typeof glueJobs.$inferSelect)[]>();
  for (const job of sourceJobRows) {
    if (!job.resultingTakeId) continue;
    const list = sourceJobs.get(job.resultingTakeId) ?? [];
    list.push(job);
    sourceJobs.set(job.resultingTakeId, list);
  }

  const newSongsetId = nanoid();
  // One destination key per copy candidate, generated up front so a failed
  // copy is a single skip rather than a partial row.
  const newTakeIdBySourceTakeId = new Map<string, string>(
    sourceTakes.map((take) => [take.id, randomUUID()] as const),
  );
  const destinationKeyBySourceTakeId = new Map<string, string>(
    sourceTakes.map((take) => [
      take.id,
      glueTakeR2Key(userId, take.descriptorKey, newTakeIdBySourceTakeId.get(take.id) ?? take.id),
    ] as const),
  );

  const copiedSourceTakeIds = new Set<string>();
  let objectStorage = storage;
  if (sourceTakes.length > 0 && !objectStorage) {
    try {
      objectStorage = createR2ClientFromEnv();
    } catch (error) {
      console.error(
        "Failed to construct R2 client for Songset copy; transitions will be skipped:",
        error,
      );
    }
  }

  if (objectStorage) {
    for (const take of sourceTakes) {
      const destinationKey = destinationKeyBySourceTakeId.get(take.id);
      if (!take.r2Key || !destinationKey) continue;
      try {
        await objectStorage.copyObject(take.r2Key, destinationKey);
        copiedSourceTakeIds.add(take.id);
      } catch (error) {
        console.error(
          `Failed to copy Glue take audio for Songset copy (source ${sourceSongsetId}, ` +
            `recipient ${userId}, take ${take.id} -> ${destinationKey}):`,
          error,
        );
      }
    }
  }

  const copiedTakes = new Map<string, string>(
    sourceTakes
      .filter((take) => copiedSourceTakeIds.has(take.id))
      .map((take) => [take.id, take.descriptorKey] as const),
  );

  try {
    const plan = await mutationDb.transaction(async (tx) => {
      // Serialize with this user's other Glue mutations so ordinal allocation
      // and the take unique index cannot interleave.
      const [owner] = await tx
        .select({ id: users.id })
        .from(users)
        .where(eq(users.id, userId))
        .for("update");
      if (!owner) throw new Error(`Recipient user ${userId} not found`);

      const takeOrdinalBySourceTakeId = await allocateOrdinals(tx, userId, copiedTakes);

      const built = buildSharedSongsetClone({
        now: new Date(),
        newSongsetId,
        newUserId: userId,
        source: {
          name: source.name,
          description: source.description,
          boundarySettings,
          edgeCrossfades,
        },
        items,
        junctions,
        boundaries,
        takes: sourceTakes,
        sourceJobs,
        copiedSourceTakeIds,
        newTakeIdBySourceTakeId,
        takeOrdinalBySourceTakeId,
      });

      await tx.insert(songsets).values(built.songsetValues);
      if (built.takeValues.length > 0) {
        await tx.insert(glueTakes).values(built.takeValues);
      }
      if (built.itemValues.length > 0) {
        await tx.insert(songsetItems).values(built.itemValues);
      }
      if (built.jobValues.length > 0) {
        await tx.insert(glueJobs).values(built.jobValues);
      }
      return built;
    });

    return {
      id: newSongsetId,
      name: source.name,
      skippedGeneratedTransitions: plan.skippedGeneratedTransitions,
    };
  } catch (error) {
    if (objectStorage && copiedSourceTakeIds.size > 0) {
      try {
        await objectStorage.deleteObjects(
          [...copiedSourceTakeIds].map((id) => destinationKeyBySourceTakeId.get(id)),
        );
      } catch (cleanupError) {
        console.error("Failed to clean up copied Glue audio after Songset copy failure:", cleanupError);
      }
    }
    throw error;
  }
}
