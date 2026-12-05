import { randomUUID } from "node:crypto";

import { nanoid } from "nanoid";

import type { EdgeCrossfades } from "@/lib/glue/edge-crossfade";
import type {
  SongsetBoundary,
  SongsetBoundarySettings,
} from "@/lib/glue/boundary-types";
import type { ResolvedGlueJunction } from "@/lib/glue/resolve";
import { normalizeGlueBeats } from "@/lib/glue/timing";
import { glueTakeR2Key } from "@/lib/glue/storage-keys";
import type { glueJobs, glueTakes, songsetItems, songsets } from "@/db/schema";

/**
 * Pure row planning for "Copy to my account". Everything here derives from rows
 * the orchestrator already loaded, so the remapping rules (ids, ordinals,
 * boundary settings, edge-crossfade keys) are testable without a database, R2,
 * or `server-only` guards.
 */

/** The source `songset_items` facts a copy carries verbatim. */
export interface VisibleSourceItem {
  id: string;
  songId: string;
  recordingHashPrefix: string | null;
  position: number;
  gapBeats: number | null;
  crossfadeEnabled: number | null;
  crossfadeDurationSeconds: number | null;
  keyShiftSemitones: number | null;
  tempoRatio: number | null;
  arrangementSteps: string | null;
  glueEnabled: boolean;
  /** Stored beat count, unnormalized; the copy normalizes it. */
  glueBeats: number;
}

export interface BuildSharedSongsetCloneInput {
  now: Date;
  newSongsetId: string;
  newUserId: number;
  source: {
    name: string;
    description: string | null;
    boundarySettings: SongsetBoundarySettings;
    edgeCrossfades: EdgeCrossfades;
  };
  items: readonly VisibleSourceItem[];
  junctions: readonly ResolvedGlueJunction[];
  boundaries: readonly ResolvedGlueJunction[];
  takes: readonly (typeof glueTakes.$inferSelect)[];
  sourceJobs: ReadonlyMap<string, readonly (typeof glueJobs.$inferSelect)[]>;
  /** Source take ids whose audio was copied and may therefore be referenced. */
  copiedSourceTakeIds: ReadonlySet<string>;
  newTakeIdBySourceTakeId: ReadonlyMap<string, string>;
  takeOrdinalBySourceTakeId: ReadonlyMap<string, number>;
}

export interface BuildSharedSongsetCloneResult {
  songsetValues: typeof songsets.$inferInsert;
  itemValues: (typeof songsetItems.$inferInsert)[];
  takeValues: (typeof glueTakes.$inferInsert)[];
  jobValues: (typeof glueJobs.$inferInsert)[];
  skippedGeneratedTransitions: number;
}

const BOUNDARY_TARGETS: readonly SongsetBoundary[] = ["intro", "outro"];

/** One target that carries a copied Generated Transition. */
interface CopyUsage {
  target: "junction" | SongsetBoundary;
  fromItemId: string | null;
  toItemId: string | null;
  boundaryItemId: string | null;
  boundaryRevision: string | null;
  takeId: string;
  take: typeof glueTakes.$inferSelect;
}

function copyEdgeCrossfades(
  source: EdgeCrossfades | undefined,
  newItemIdBySourceId: ReadonlyMap<string, string>,
  hasNextVisible: ReadonlySet<string>,
  copiedBoundaryTargets: ReadonlySet<SongsetBoundary>,
): EdgeCrossfades {
  const result: EdgeCrossfades = {};
  for (const [key, value] of Object.entries(source ?? {})) {
    if (value !== 30 && value !== 120) continue;
    if (key === "intro" || key === "outro") {
      if (copiedBoundaryTargets.has(key)) result[key] = value;
      continue;
    }
    const match = /^junction:(.+):(entrance|exit)$/.exec(key);
    if (!match) continue;
    const [, sourceItemId, side] = match;
    const newItemId = newItemIdBySourceId.get(sourceItemId);
    // A trailing item owns no Junction, so its keys describe nothing.
    if (!newItemId || !hasNextVisible.has(sourceItemId)) continue;
    result[`junction:${newItemId}:${side}`] = value;
  }
  return result;
}

/**
 * Plan every insert row for a copy. A source with no visible items yields
 * empty item/take/job arrays and empty Junction/Boundary settings; the Songset
 * row itself is always planned.
 */
export function buildSharedSongsetClone(
  input: BuildSharedSongsetCloneInput,
): BuildSharedSongsetCloneResult {
  const {
    now, newSongsetId, newUserId, source, items, junctions, boundaries,
    takes, sourceJobs, copiedSourceTakeIds, newTakeIdBySourceTakeId,
    takeOrdinalBySourceTakeId,
  } = input;

  // New item ids, generated once so both the item rows and every reference to
  // them remap consistently.
  const newItemIds = items.map(() => nanoid());
  const newItemIdBySourceId = new Map<string, string>(
    items.map((item, index) => [item.id, newItemIds[index]] as const),
  );
  const hasNextVisible = new Set(items.slice(0, -1).map((item) => item.id));

  const junctionByFromItemId = new Map<string, ResolvedGlueJunction>();
  const boundaryByTarget = new Map<SongsetBoundary, ResolvedGlueJunction>();
  for (const junction of junctions) {
    if (junction.target) boundaryByTarget.set(junction.target, junction);
    else junctionByFromItemId.set(junction.fromItemId, junction);
  }
  for (const boundary of boundaries) {
    if (boundary.target) boundaryByTarget.set(boundary.target, boundary);
  }

  const takeById = new Map(takes.map((take) => [take.id, take] as const));
  /** The copied take for a source take id, or null when its audio was skipped. */
  const copiedTake = (
    sourceTakeId: string | null | undefined,
  ): { take: typeof glueTakes.$inferSelect; newTakeId: string } | null => {
    if (!sourceTakeId || !copiedSourceTakeIds.has(sourceTakeId)) return null;
    const newTakeId = newTakeIdBySourceTakeId.get(sourceTakeId);
    const take = takeById.get(sourceTakeId);
    if (!newTakeId || !take) return null;
    return { take, newTakeId };
  };

  let skippedGeneratedTransitions = 0;
  const usages: CopyUsage[] = [];

  // Boundary settings carry the in-use Intro/Outro take (when copied) plus a
  // fresh revision so the synthetic job and the snapshot agree on one edit.
  const boundarySettings: SongsetBoundarySettings = {};
  for (const target of BOUNDARY_TARGETS) {
    const config = source.boundarySettings?.[target];
    const anchorIndex = target === "intro" ? 0 : items.length - 1;
    const anchor = items[anchorIndex];
    if (!config || !anchor) continue;
    const boundary = boundaryByTarget.get(target);
    const selected = boundary?.fromItemId === anchor.id ? boundary.selectedTake : null;
    const copied = copiedTake(selected?.id);
    if (config.enabled === true && selected !== null && !copied) {
      skippedGeneratedTransitions++;
    }
    const revision = randomUUID();
    boundarySettings[target] = {
      enabled: config.enabled,
      beats: normalizeGlueBeats(config.beats),
      takeId: copied?.newTakeId ?? null,
      revision,
      ...(copied ? { selections: { [copied.take.descriptorKey]: copied.newTakeId } } : {}),
    };
    if (copied) {
      usages.push({
        target,
        fromItemId: null,
        toItemId: null,
        boundaryItemId: newItemIds[anchorIndex],
        boundaryRevision: revision,
        takeId: copied.newTakeId,
        take: copied.take,
      });
    }
  }

  const itemValues: (typeof songsetItems.$inferInsert)[] = [];
  for (let index = 0; index < items.length; index++) {
    const item = items[index];
    const nextItem = items[index + 1];
    const junction = junctionByFromItemId.get(item.id);
    // Only a Junction whose own next item survived still describes this copy's
    // outgoing transition; otherwise the item is the copy's last item and the
    // stored Junction inputs no longer exist.
    const junctionApplies =
      nextItem !== undefined &&
      junction !== undefined &&
      junction.toItemId === nextItem.id;
    const selected = junctionApplies ? junction.selectedTake : null;
    const copied = copiedTake(selected?.id);
    if (junctionApplies && item.glueEnabled === true && selected !== null && !copied) {
      skippedGeneratedTransitions++;
    }
    itemValues.push({
      id: newItemIds[index],
      songsetId: newSongsetId,
      songId: item.songId,
      recordingHashPrefix: item.recordingHashPrefix,
      position: index,
      gapBeats: item.gapBeats,
      crossfadeEnabled: item.crossfadeEnabled,
      crossfadeDurationSeconds: item.crossfadeDurationSeconds,
      keyShiftSemitones: item.keyShiftSemitones,
      tempoRatio: item.tempoRatio,
      arrangementSteps: item.arrangementSteps,
      glueEnabled: junctionApplies ? item.glueEnabled : false,
      glueBeats: normalizeGlueBeats(item.glueBeats),
      glueActiveTakeId: copied?.newTakeId ?? null,
      createdAt: now,
      updatedAt: now,
    });
    if (copied && nextItem) {
      usages.push({
        target: "junction",
        fromItemId: newItemIds[index],
        toItemId: newItemIds[index + 1],
        boundaryItemId: null,
        boundaryRevision: null,
        takeId: copied.newTakeId,
        take: copied.take,
      });
    }
  }

  const takeValues: (typeof glueTakes.$inferInsert)[] = [];
  for (const take of takes) {
    const copied = copiedTake(take.id);
    if (!copied) continue;
    takeValues.push({
      id: copied.newTakeId,
      userId: newUserId,
      descriptorKey: take.descriptorKey,
      descriptorJson: take.descriptorJson,
      ordinal: takeOrdinalBySourceTakeId.get(take.id) ?? take.ordinal,
      seed: take.seed,
      status: "ready",
      r2Key: glueTakeR2Key(newUserId, take.descriptorKey, copied.newTakeId),
      seconds: take.seconds,
      rawResponseR2Key: null,
      rawResponseSha256: null,
      rawResponseBytes: null,
      metricsJson: take.metricsJson,
      reasonsJson: take.reasonsJson,
      errorCode: null,
      purgedAt: null,
      audioBytes: take.audioBytes,
      createdAt: now,
      updatedAt: now,
    });
  }

  // One synthetic ready job per copied usage: the editor's version list and
  // "active take" both read jobs, so a take alone would look orphaned.
  const jobValues: (typeof glueJobs.$inferInsert)[] = usages.map((usage) => {
    const sourceJob = sourceJobs.get(usage.take.id)?.at(-1);
    const mode = sourceJob?.mode === "fast" || sourceJob?.mode === "standard"
      ? sourceJob.mode
      : "standard";
    return {
      id: randomUUID(),
      userId: newUserId,
      songsetId: newSongsetId,
      fromItemId: usage.fromItemId,
      toItemId: usage.toItemId,
      target: usage.target,
      boundaryItemId: usage.boundaryItemId,
      boundaryRevision: usage.boundaryRevision,
      clientRequestId: randomUUID(),
      mode,
      versionNumber: 1,
      descriptorKey: usage.take.descriptorKey,
      descriptorJson: usage.take.descriptorJson,
      expectedFromUpdatedAt: now,
      expectedToUpdatedAt: now,
      phase: "ready",
      active: false,
      dispatchState: "dispatched",
      dispatchAttempt: 1,
      attemptId: randomUUID(),
      pendingTakeId: null,
      takeOrdinal: takeOrdinalBySourceTakeId.get(usage.take.id) ?? usage.take.ordinal,
      seed: sourceJob?.seed ?? usage.take.seed,
      paidReservationId: null,
      paidReservationState: null,
      providerContacted: true,
      providerPhase: null,
      providerStatus: null,
      providerContextJson: null,
      retryKind: null,
      resultingTakeId: usage.takeId,
      activeTakeId: usage.takeId,
      rawResponseR2Key: null,
      rawResponseSha256: null,
      rawResponseBytes: null,
      errorCode: null,
      errorDetail: null,
      heartbeatAt: null,
      nextPollAt: null,
      dismissedAt: null,
      createdAt: now,
      startedAt: now,
      finishedAt: now,
      updatedAt: now,
    } satisfies typeof glueJobs.$inferInsert;
  });

  const copiedBoundaryTargets = new Set<SongsetBoundary>(
    BOUNDARY_TARGETS.filter((target) => boundarySettings[target] !== undefined),
  );

  const songsetValues: typeof songsets.$inferInsert = {
    id: newSongsetId,
    userId: newUserId,
    name: source.name,
    description: source.description,
    boundarySettings,
    edgeCrossfades: copyEdgeCrossfades(
      source.edgeCrossfades,
      newItemIdBySourceId,
      hasNextVisible,
      copiedBoundaryTargets,
    ),
    ...(copiedBoundaryTargets.size > 0 ? { boundaryUpdatedAt: now } : {}),
    createdAt: now,
    updatedAt: now,
  };

  return { songsetValues, itemValues, takeValues, jobValues, skippedGeneratedTransitions };
}
