import "server-only";

import { and, eq, inArray, isNotNull, ne, or } from "drizzle-orm";

import {
  glueJobs,
  glueNotifications,
  gluePaidAttempts,
  glueTakes,
  songsetItems,
  songsets,
  users,
} from "@/db/schema";
import { GlueJobRequestError } from "@/lib/glue/errors";
import { glueJobObjectKeys } from "@/lib/glue/storage-keys";
import type { GlueJobRecord, GlueTakeRecord } from "@/lib/glue/jobs";
import { createR2ClientFromEnv } from "@/lib/r2/client";

export type GlueCleanupDeleter = (keys: readonly string[]) => Promise<void>;

function isCascadeError(error: unknown): boolean {
  return (
    error !== null &&
    typeof error === "object" &&
    ("$metadata" in error || "Code" in error || "name" in error)
  );
}

async function deleteObjectsOrFail(
  keys: readonly string[],
  deleteObjects: GlueCleanupDeleter
): Promise<void> {
  try {
    await deleteObjects(keys);
  } catch (error) {
    // R2/S3 failures keep every DB row and key so the same delete can retry.
    throw new GlueJobRequestError(
      "GLUE_DELETE_FAILED",
      "Could not delete the Generated Transition audio. Try again.",
      {
        detail: isCascadeError(error)
          ? "audio storage unavailable"
          : error instanceof Error
            ? error.message
            : undefined,
      }
    );
  }
}

function takeIdsForJobs(jobs: readonly GlueJobRecord[]): string[] {
  const ids = new Set<string>();
  for (const job of jobs) {
    if (job.resultingTakeId) ids.add(job.resultingTakeId);
    if (job.activeTakeId) ids.add(job.activeTakeId);
  }
  return [...ids];
}

/**
 * Delete a Songset or one Item with its Generated Transition cleanup
 * (spec: specs/async_ai_transition_with_slots_v2.md §5). Audio deletion is
 * idempotent and happens under the user lock before the DB cascade; any
 * storage failure rolls back and leaves rows plus keys retryable.
 */
export async function deleteSongsetWithGlue(
  songsetId: string,
  userId: number,
  deleteObjects: GlueCleanupDeleter = (keys) => createR2ClientFromEnv().deleteObjects(keys)
): Promise<boolean> {
  return deleteWithGlue({ songsetId, userId, deleteObjects });
}

export async function deleteSongsetItemWithGlue(
  itemId: string,
  songsetId: string,
  userId: number,
  deleteObjects: GlueCleanupDeleter = (keys) => createR2ClientFromEnv().deleteObjects(keys)
): Promise<boolean> {
  return deleteWithGlue({ songsetId, userId, itemId, deleteObjects });
}

async function deleteWithGlue(args: {
  songsetId: string;
  userId: number;
  itemId?: string;
  deleteObjects: GlueCleanupDeleter;
}): Promise<boolean> {
  const { mutationDb } = await import("@/db/mutation-db");
  return mutationDb.transaction(async (tx) => {
    const [owner] = await tx
      .select({ id: users.id })
      .from(users)
      .where(eq(users.id, args.userId))
      .for("update");
    if (!owner) return false;

    const [songset] = await tx
      .select({ id: songsets.id })
      .from(songsets)
      .where(and(eq(songsets.id, args.songsetId), eq(songsets.userId, args.userId)))
      .for("update");
    if (!songset) return false;

    if (args.itemId !== undefined) {
      const [item] = await tx
        .select({ id: songsetItems.id })
        .from(songsetItems)
        .where(
          and(
            eq(songsetItems.id, args.itemId),
            eq(songsetItems.songsetId, args.songsetId)
          )
        )
        .limit(1);
      if (!item) return false;
    }

    const jobRows = await tx
      .select()
      .from(glueJobs)
      .where(
        and(
          eq(glueJobs.songsetId, args.songsetId),
          eq(glueJobs.userId, args.userId),
          args.itemId === undefined
            ? undefined
            : or(
                eq(glueJobs.fromItemId, args.itemId),
                eq(glueJobs.toItemId, args.itemId),
                eq(glueJobs.boundaryItemId, args.itemId)
              )
        )
      )
      .for("update");
    const jobs = jobRows;
    const jobIds = jobs.map((job) => job.id);
    const takeIds = takeIdsForJobs(jobs);
    const takeRows =
      takeIds.length === 0
        ? []
        : await tx
            .select()
            .from(glueTakes)
            .where(
              and(eq(glueTakes.userId, args.userId), inArray(glueTakes.id, takeIds))
            )
            .for("update");
    const takes = takeRows;
    const takesById = new Map(takes.map((take) => [take.id, take] as const));

    const otherSongsetItems =
      takeIds.length === 0
        ? []
        : await tx
            .select({ takeId: songsetItems.glueActiveTakeId })
            .from(songsetItems)
            .where(
              and(
                isNotNull(songsetItems.glueActiveTakeId),
                inArray(songsetItems.glueActiveTakeId, takeIds),
                args.itemId === undefined
                  ? ne(songsetItems.songsetId, args.songsetId)
                  : or(
                      ne(songsetItems.songsetId, args.songsetId),
                      ne(songsetItems.id, args.itemId)
                    )
              )
            );
    const allUserSongsets =
      takeIds.length === 0
        ? []
        : await tx
            .select({ id: songsets.id, settings: songsets.boundarySettings })
            .from(songsets)
            .where(eq(songsets.userId, args.userId));
    const otherJobs =
      takeIds.length === 0
        ? []
        : await tx
            .select({
              id: glueJobs.id,
              resultingTakeId: glueJobs.resultingTakeId,
              activeTakeId: glueJobs.activeTakeId,
            })
            .from(glueJobs)
            .where(
              and(
                or(
                  inArray(glueJobs.resultingTakeId, takeIds),
                  inArray(glueJobs.activeTakeId, takeIds)
                )
              )
            );
    const referenced = new Set<string>();
    for (const row of otherSongsetItems) {
      if (row.takeId) referenced.add(row.takeId);
    }
    const deletingJobIds = new Set(jobIds);
    for (const row of otherJobs) {
      if (deletingJobIds.has(row.id)) continue;
      if (row.resultingTakeId) referenced.add(row.resultingTakeId);
      if (row.activeTakeId) referenced.add(row.activeTakeId);
    }
    for (const row of allUserSongsets) {
      if (args.itemId === undefined && row.id === args.songsetId) continue;
      for (const config of Object.values(row.settings ?? {})) {
        if (!config) continue;
        if (config.takeId) referenced.add(config.takeId);
        for (const id of Object.values(config.selections ?? {})) referenced.add(id);
      }
    }

    const unreferenced = takes.filter((take) => !referenced.has(take.id));
    const protectedKeys = new Set<string>();
    for (const take of takes) {
      if (!referenced.has(take.id)) continue;
      if (take.r2Key) protectedKeys.add(take.r2Key);
      if (take.rawResponseR2Key) protectedKeys.add(take.rawResponseR2Key);
    }

    const keys = new Set<string>();
    for (const job of jobs) {
      const take = job.resultingTakeId ? takesById.get(job.resultingTakeId) : undefined;
      for (const key of glueJobObjectKeys(job, undefined)) keys.add(key);
      if (take && !referenced.has(take.id)) {
        for (const key of glueJobObjectKeys(job, take)) keys.add(key);
      }
    }
    for (const key of protectedKeys) keys.delete(key);

    if (keys.size > 0) {
      await deleteObjectsOrFail([...keys], args.deleteObjects);
    }

    const now = new Date();
    if (jobIds.length > 0) {
      await tx
        .update(glueJobs)
        .set({
          phase: "cancelled",
          active: false,
          nextPollAt: null,
          heartbeatAt: null,
          dismissedAt: now,
          paidReservationState: "released",
          finishedAt: now,
          updatedAt: now,
        })
        .where(and(inArray(glueJobs.id, jobIds), eq(glueJobs.active, true)));
      await tx
        .delete(glueNotifications)
        .where(inArray(glueNotifications.jobId, jobIds));
      await tx
        .update(gluePaidAttempts)
        .set({ state: "released", releasedAt: now })
        .where(
          and(
            inArray(gluePaidAttempts.glueJobId, jobIds),
            eq(gluePaidAttempts.userId, args.userId),
            eq(gluePaidAttempts.state, "reserved")
          )
        );
    }
    if (unreferenced.length > 0) {
      await tx
        .update(glueTakes)
        .set({ purgedAt: now, r2Key: null, rawResponseR2Key: null, updatedAt: now })
        .where(
          inArray(
            glueTakes.id,
            unreferenced.map((take) => take.id)
          )
        );
    }
    if (args.itemId === undefined) {
      await tx
        .delete(songsets)
        .where(and(eq(songsets.id, args.songsetId), eq(songsets.userId, args.userId)));
    } else {
      await tx
        .delete(songsetItems)
        .where(
          and(
            eq(songsetItems.id, args.itemId),
            eq(songsetItems.songsetId, args.songsetId)
          )
        );
      await tx
        .update(songsets)
        .set({ updatedAt: now })
        .where(eq(songsets.id, args.songsetId));
    }
    return true;
  });
}
