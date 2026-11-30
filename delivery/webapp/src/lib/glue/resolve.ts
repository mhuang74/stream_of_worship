import "server-only";

import { and, asc, desc, eq, gt, inArray, isNotNull, isNull, or, sql } from "drizzle-orm";

import { db } from "@/db";
import { glueJobs, glueTakes, songsetItems, songsets } from "@/db/schema";
import { canonicalSixDp } from "@/lib/glue/canonical";
import type { GlueBeats } from "@/lib/glue/descriptor";
import {
  computeGlueQuote,
  deriveGlueJunction,
  deriveGlueTarget,
  getGlueTargetItems,
  isBoundaryEligible,
  loadExcerptKeySets,
  loadGlueItemRows,
  type GlueJunctionReady,
  type GlueJunctionDerivation,
  type GlueQuoteCore,
  type GlueResolverItem,
} from "@/lib/glue/quote";
import { defaultBoundarySettings, hasEnabledBoundary, songsetBoundaries, type GlueTarget, type SongsetBoundary, type SongsetBoundarySettings } from "./boundary-types";
import {
  GLUE_STANDARD_IN_FLIGHT_LIMIT,
  readGlueQuota,
  type GlueMode,
  type GlueModeQuota,
  type GlueQuota,
} from "@/lib/glue/quota";
import { describeGlueDescriptorDrift, type GlueStaleChangeDetail } from "@/lib/glue/stale";
import type { SongsetItemDetail } from "@/lib/db/songsets";

// Single readiness source for a Songset's outgoing Junction (spec:
// specs/inpaint-transition-elevenlabs-v2.md §5.1). `resolveGlueJunctions` is
// pure; `loadResolvedGlueJunctions` is the only DB reader for this payload.

export type ResolvedGlueState =
  | "disabled"
  | "needs-generation"
  | "queued"
  | "preparing"
  | "uploading"
  | "composing"
  | "storing-response"
  | "staging"
  | "ready"
  | "failed"
  | "stale";

export type GlueUnavailableReason =
  | "unsaved-draft"
  | "no-next"
  | "no-tempo"
  | "no-analysis"
  | "invalid-arrangement"
  | "quota"
  | "active-job";

export interface ResolvedGlueTake {
  id: string;
  ordinal: number;
  seconds: number;
  /** The take's own Transition length, from its stored descriptor; null if unparsable. */
  beats: number | null;
  r2Key: string;
  descriptorKey: string;
  status: "ok" | "check";
  reasons: string[];
}

/** Menu entry: the resolved take plus when this take finished staging. */
export interface ResolvedGlueTakeOption extends ResolvedGlueTake {
  createdAt: string;
}

export interface ResolvedGlueActiveJob {
  id: string;
  phase: string;
  createdAt: string;
  startedAt: string | null;
}

export interface ResolvedGlueJunctionQuote {
  uncachedSides: GlueQuoteCore["uncachedSides"];
  generationSeconds: number;
  /** @deprecated Compatibility for deployed bundles. New clients display attempts. */
  uploadCredits: number;
  /** @deprecated Compatibility for deployed bundles. New clients display attempts. */
  generationCredits: number;
  /** @deprecated Compatibility for deployed bundles. New clients display attempts. */
  estimatedNewCredits: number;
}

export interface ResolvedGlueJunction {
  target?: SongsetBoundary;
  fromItemId: string;
  toItemId: string | null;
  glueEnabled: boolean;
  glueBeats: GlueBeats;
  descriptorKey: string | null;
  state: ResolvedGlueState;
  inUseTakeId?: string | null;
  selectedTake: ResolvedGlueTake | null;
  /** What changed since the selected take was made; null unless `state === "stale"`. */
  staleChange: GlueStaleChangeDetail | null;
  /** The selected take itself when `state === "stale"` (listen-only); else null. */
  staleTake: ResolvedGlueTake | null;
  /** Ready takes for this descriptor, oldest ordinal first (free restore). */
  availableTakes: ResolvedGlueTakeOption[];
  activeJob: ResolvedGlueActiveJob | null;
  quote: ResolvedGlueJunctionQuote | null;
  quotaLimit: number;
  quotaUsed: number;
  quotaRemaining: number;
  quotaResetAt: string | null;
  expectedFromUpdatedAt: string | null;
  expectedToUpdatedAt: string | null;
  unavailableReason: GlueUnavailableReason | null;
}

export interface ResolvedSongsetBoundary extends ResolvedGlueJunction {
  target: SongsetBoundary;
  eligible: boolean;
  suspended: boolean;
  previewBarSeconds: number | null;
}

/** Take row shape accepted by the pure resolver (spec §5.1). */
export interface GlueTakeRow {
  id: string;
  userId: number;
  descriptorKey: string;
  descriptorJson: string;
  ordinal: number;
  status: string;
  r2Key: string | null;
  rawResponseR2Key?: string | null;
  seconds: number | null;
  /** Staged WAV checksum (`metrics_json.audioSha256`); null until ready. */
  audioSha256: string | null;
  metricsJson: string;
  reasonsJson: string;
  createdAt: string;
  /** Tombstone: the ready audio was permanently deleted. */
  purgedAt?: string | null;
  /** Staged WAV byte length, persisted when the take becomes ready. */
  audioBytes?: number | null;
}

/** Job row shape accepted by the pure resolver (spec §5.1). */
export interface GlueJobRow {
  target?: GlueTarget;
  id: string;
  userId: number;
  fromItemId: string;
  toItemId: string;
  takeMode?: string;
  mode?: GlueMode;
  versionNumber?: number | null;
  dismissedAt?: string | null;
  nextPollAt?: string | null;
  descriptorKey: string;
  descriptorJson: string;
  phase: string;
  active: boolean;
  attemptId: string;
  providerContacted: boolean;
  resultingTakeId: string | null;
  activeTakeId: string | null;
  errorCode: string | null;
  errorDetail: string | null;
  retryKind: string | null;
  rawResponseR2Key?: string | null;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  heartbeatAt: string | null;
}

export interface ResolveGlueJunctionsArgs {
  target?: SongsetBoundary;
  items: GlueResolverItem[];
  takes: GlueTakeRow[];
  jobs: GlueJobRow[];
  quota: GlueQuota | GlueModeQuota;
  cachedExcerptKeys: ReadonlySet<string>;
  rejectedExcerptKeys: ReadonlySet<string>;
  scopeAvailableTakes?: boolean;
}

const ACTIVE_JOB_STATES = new Set<ResolvedGlueState>([
  "queued",
  "preparing",
  "uploading",
  "composing",
  "storing-response",
  "staging",
]);

function parseReasons(serialized: string): string[] {
  try {
    const parsed: unknown = JSON.parse(serialized);
    return Array.isArray(parsed)
      ? parsed.filter((value): value is string => typeof value === "string")
      : [];
  } catch {
    return [];
  }
}

function parseTakeQa(take: GlueTakeRow): { status: "ok" | "check"; reasons: string[] } {
  let status: "ok" | "check" = "ok";
  try {
    const metrics: unknown = JSON.parse(take.metricsJson);
    if (
      typeof metrics === "object" &&
      metrics !== null &&
      "status" in metrics &&
      metrics.status === "check"
    ) {
      status = "check";
    }
  } catch {
    status = "ok";
  }
  return { status, reasons: parseReasons(take.reasonsJson) };
}

function parseTakeBeats(take: GlueTakeRow): number | null {
  try {
    const descriptor: unknown = JSON.parse(take.descriptorJson);
    if (
      typeof descriptor === "object" &&
      descriptor !== null &&
      "beats" in descriptor &&
      typeof descriptor.beats === "number"
    ) {
      return descriptor.beats;
    }
  } catch {
    return null;
  }
  return null;
}

function toResolvedTake(take: GlueTakeRow): ResolvedGlueTake {
  const qa = parseTakeQa(take);
  return {
    id: take.id,
    ordinal: take.ordinal,
    seconds: canonicalSixDp(take.seconds ?? 0),
    beats: parseTakeBeats(take),
    r2Key: take.r2Key as string,
    descriptorKey: take.descriptorKey,
    status: qa.status,
    reasons: qa.reasons,
  };
}

function toAvailableTake(take: GlueTakeRow): ResolvedGlueTakeOption {
  return { ...toResolvedTake(take), createdAt: take.createdAt };
}

function latestJobFor(jobs: readonly GlueJobRow[], fromItemId: string): GlueJobRow | null {
  let latest: GlueJobRow | null = null;
  for (const job of jobs) {
    if (job.fromItemId !== fromItemId) continue;
    if (latest === null || job.createdAt > latest.createdAt) latest = job;
  }
  return latest;
}

function activeJobFor(jobs: readonly GlueJobRow[], fromItemId: string): GlueJobRow | null {
  const active = jobs
    .filter((job) => job.fromItemId === fromItemId && job.active)
    .sort((left, right) => (left.createdAt < right.createdAt ? 1 : -1));
  return active[0] ?? null;
}

function toActiveJob(job: GlueJobRow | null): ResolvedGlueActiveJob | null {
  if (job === null || !ACTIVE_JOB_STATES.has(job.phase as ResolvedGlueState)) return null;
  return {
    id: job.id,
    phase: job.phase,
    createdAt: job.createdAt,
    startedAt: job.startedAt,
  };
}

export type GlueSelectionErrorCode =
  | "GLUE_NOT_ENABLED"
  | "GLUE_NO_SUCCESSOR"
  | "GLUE_INPUTS_CHANGED"
  | "GLUE_NOT_READY"
  | "GLUE_STALE_SNAPSHOT";

/**
 * Pure validation for a PATCH selection. `null` means the take is an effective
 * selection for the saved Junction. Cross-user, non-ready, missing, and
 * wrong-junction takes are `GLUE_NOT_READY`; a ready owner take whose stored
 * descriptor no longer matches is `GLUE_STALE_SNAPSHOT`.
 */
export function glueTakeSelectionError(args: {
  glueEnabled: boolean;
  hasSuccessor: boolean;
  derivation: GlueJunctionDerivation;
  take: GlueTakeRow | null;
  ownerUserId: number;
}): GlueSelectionErrorCode | null {
  if (!args.glueEnabled) return "GLUE_NOT_ENABLED";
  if (!args.hasSuccessor) return "GLUE_NO_SUCCESSOR";
  if (!args.derivation.ok) return "GLUE_INPUTS_CHANGED";
  if (args.take === null) return "GLUE_NOT_READY";
  if (
    args.take.userId !== args.ownerUserId ||
    args.take.status !== "ready" ||
    args.take.r2Key === null ||
    !((args.take.seconds ?? 0) > 0)
  ) {
    return "GLUE_NOT_READY";
  }
  if (
    args.take.descriptorKey !== args.derivation.descriptorKey ||
    args.take.descriptorJson !== args.derivation.descriptorJson
  ) {
    return "GLUE_STALE_SNAPSHOT";
  }
  return null;
}

function toJunctionQuote(
  derivation: GlueJunctionReady,
  cachedExcerptKeys: ReadonlySet<string>,
  rejectedExcerptKeys: ReadonlySet<string>
): ResolvedGlueJunctionQuote {
  const core = computeGlueQuote(derivation, cachedExcerptKeys, rejectedExcerptKeys);
  return {
    uncachedSides: core.uncachedSides,
    generationSeconds: core.generationSeconds,
    uploadCredits: core.uploadCredits,
    generationCredits: core.generationCredits,
    estimatedNewCredits: core.estimatedNewCredits,
  };
}

/**
 * Pure resolver: one Junction per outgoing item, in position order. It never
 * invents take or job rows. `ready` requires an effective selected take:
 * enabled + ready status + same owner + stored descriptor exactly equal to the
 * freshly derived descriptor.
 */
function standardQuota(quota: GlueQuota | GlueModeQuota): GlueModeQuota {
  return "standard" in quota ? quota.standard : quota;
}

export function resolveGlueJunctions(args: ResolveGlueJunctionsArgs): ResolvedGlueJunction[] {
  const { items, takes, jobs, quota, cachedExcerptKeys, rejectedExcerptKeys } = args;
  const quotaSnapshot = standardQuota(quota);
  const anyActiveJob = jobs.some((job) => job.active);
  const target = args.target ?? "junction";
  const targetJobs = jobs.filter((job) => (job.target ?? "junction") === target);

  return items.map((item, index) => {
    const to = target === "junction" ? items[index + 1] ?? null : item;
    const base = {
      ...(target === "junction" ? {} : { target }),
      fromItemId: item.itemId,
      toItemId: to?.itemId ?? null,
      glueEnabled: item.glueEnabled,
      glueBeats: item.glueBeats,
      inUseTakeId: item.glueActiveTakeId,
      quotaLimit: quotaSnapshot.limit,
      quotaUsed: quotaSnapshot.used,
      quotaRemaining: quotaSnapshot.remaining,
      quotaResetAt: quotaSnapshot.resetAt,
      expectedFromUpdatedAt: item.updatedAt,
      expectedToUpdatedAt: to?.updatedAt ?? null,
    } satisfies Partial<ResolvedGlueJunction>;

    if (to === null) {
      return {
        ...base,
        descriptorKey: null,
        state: "disabled",
        selectedTake: null,
        staleChange: null,
        staleTake: null,
        availableTakes: [],
        activeJob: null,
        quote: null,
        unavailableReason: "no-next",
      };
    }

    const derivation = deriveGlueTarget(target, item, to);
    const descriptorKey = derivation.ok ? derivation.descriptorKey : null;
    const activeJobRow = activeJobFor(targetJobs, item.itemId);
    const activeJob = toActiveJob(activeJobRow);
    const latestJob = latestJobFor(targetJobs, item.itemId);
    const previousSelection = target !== "junction" && descriptorKey
      ? item.boundarySettings?.[target]?.selections?.[descriptorKey]
      : undefined;
    const selectedId = previousSelection ?? item.glueActiveTakeId;
    const selectedRow =
      selectedId === null
        ? null
        : takes.find((take) => take.id === selectedId &&
            (target === "junction" || take.userId === item.userId)) ?? null;
    // The selected-take menu restores any ready take of this descriptor for
    // free, so the resolved payload carries the full list (oldest first).
    const localResultIds = args.scopeAvailableTakes
      ? new Set(targetJobs.filter((job) => target !== "junction" || job.fromItemId === item.itemId)
          .filter((job) => !job.dismissedAt).map((job) => job.resultingTakeId))
      : null;
    const availableTakes = derivation.ok
      ? takes
          .filter(
            (take) =>
              take.userId === item.userId &&
              (localResultIds === null || localResultIds.has(take.id)) &&
              take.descriptorKey === derivation.descriptorKey &&
              take.status === "ready" &&
              take.r2Key !== null &&
              (take.seconds ?? 0) > 0
          )
          .sort((left, right) => left.ordinal - right.ordinal)
          .map(toAvailableTake)
      : [];

    if (!item.glueEnabled && (target !== "junction" || selectedId === null)) {
      return {
        ...base,
        inUseTakeId: null,
        descriptorKey,
        state: "disabled",
        selectedTake: null,
        staleChange: null,
        staleTake: null,
        availableTakes,
        activeJob,
        quote: null,
        unavailableReason: null,
      };
    }

    if (!derivation.ok) {
      return {
        ...base,
        inUseTakeId: selectedId,
        descriptorKey: null,
        state: selectedRow
          ? "stale"
          : activeJob
            ? (activeJob.phase as ResolvedGlueState)
            : "needs-generation",
        selectedTake: null,
        // The rail shows the derivation reason here, not a descriptor diff.
        staleChange: null,
        staleTake: null,
        availableTakes: [],
        activeJob,
        quote: null,
        unavailableReason: activeJob ? "active-job" : derivation.reason,
      };
    }

    const selectionError = glueTakeSelectionError({
      glueEnabled: item.glueEnabled || selectedId !== null,
      hasSuccessor: true,
      derivation,
      take: selectedRow,
      ownerUserId: item.userId,
    });
    const selectedTake: ResolvedGlueTake | null =
      selectionError === null && selectedRow !== null ? toResolvedTake(selectedRow) : null;

    let state: ResolvedGlueState;
    let unavailableReason: GlueUnavailableReason | null = null;
    let staleChange: GlueStaleChangeDetail | null = null;
    let staleTake: ResolvedGlueTake | null = null;
    if (selectedTake !== null) {
      state = "ready";
    } else if (selectedRow !== null) {
      state = "stale";
      staleChange = target === "junction" ? describeGlueDescriptorDrift(
        selectedRow.descriptorJson,
        derivation.descriptorJson
      ) : null;
      staleTake = toResolvedTake(selectedRow);
    } else if (activeJob) {
      state = activeJob.phase as ResolvedGlueState;
      unavailableReason = "active-job";
    } else if (
      latestJob !== null &&
      latestJob.phase === "failed" &&
      latestJob.descriptorKey === derivation.descriptorKey
    ) {
      state = "failed";
    } else {
      state = "needs-generation";
      if (quotaSnapshot.remaining <= 0) unavailableReason = "quota";
      else if (anyActiveJob) unavailableReason = "active-job";
    }

    return {
      ...base,
      inUseTakeId: selectedId,
      descriptorKey,
      state,
      selectedTake,
      staleChange,
      staleTake,
      availableTakes,
      activeJob,
      quote: toJunctionQuote(derivation, cachedExcerptKeys, rejectedExcerptKeys),
      unavailableReason,
    };
  });
}

export function resolveSongsetBoundaries(
  args: ResolveGlueJunctionsArgs,
  settings?: SongsetBoundarySettings
): ResolvedSongsetBoundary[] {
  if (settings === undefined) settings = args.items[0]?.boundarySettings;
  return songsetBoundaries.map((target) => {
    const inputs = getGlueTargetItems(args.items, target);
    const eligible = Boolean(inputs && isBoundaryEligible(inputs.from));
    const config = settings?.[target] ?? defaultBoundarySettings;
    const bpm = inputs?.from.recording?.tempoBpm;
    const resolved = eligible && inputs
      ? resolveGlueJunctions({
          ...args, target,
          items: [{
            ...inputs.from,
            boundarySettings: settings,
            glueEnabled: config.enabled,
            glueBeats: config.beats,
            glueActiveTakeId: config.takeId,
          }],
        })[0]
      : {
          fromItemId: inputs?.from.itemId ?? "",
          toItemId: inputs?.to?.itemId ?? null,
          glueEnabled: config.enabled,
          glueBeats: config.beats,
          descriptorKey: null,
          state: "disabled" as const,
          selectedTake: null,
          staleChange: null,
          staleTake: null,
          availableTakes: [],
          activeJob: null,
          quote: null,
          quotaLimit: standardQuota(args.quota).limit,
          quotaUsed: standardQuota(args.quota).used,
          quotaRemaining: standardQuota(args.quota).remaining,
          quotaResetAt: standardQuota(args.quota).resetAt,
          expectedFromUpdatedAt: inputs?.from.updatedAt ?? null,
          expectedToUpdatedAt: inputs?.to?.updatedAt ?? null,
          unavailableReason: null,
        };
    return {
      ...resolved,
      target,
      eligible,
      suspended: !eligible && config.enabled,
      previewBarSeconds: eligible && bpm && bpm > 0 ? 240 / bpm : null,
    };
  });
}

function toIso(value: Date | string | null): string | null {
  if (value === null) return null;
  return value instanceof Date ? value.toISOString() : value;
}

export function takeRowFromDb(row: typeof glueTakes.$inferSelect): GlueTakeRow {
  let audioSha256: string | null = null;
  try {
    const metrics: unknown = JSON.parse(row.metricsJson);
    if (
      typeof metrics === "object" &&
      metrics !== null &&
      "audioSha256" in metrics &&
      typeof metrics.audioSha256 === "string"
    ) {
      audioSha256 = metrics.audioSha256;
    }
  } catch {
    audioSha256 = null;
  }
  return {
    id: row.id,
    userId: row.userId,
    descriptorKey: row.descriptorKey,
    descriptorJson: row.descriptorJson,
    ordinal: row.ordinal,
    status: row.status,
    r2Key: row.r2Key,
    rawResponseR2Key: row.rawResponseR2Key,
    seconds: row.seconds,
    audioSha256,
    metricsJson: row.metricsJson,
    reasonsJson: row.reasonsJson,
    createdAt: row.createdAt.toISOString(),
    purgedAt: toIso(row.purgedAt),
    audioBytes: row.audioBytes === null ? null : Number(row.audioBytes),
  };
}

export function jobRowFromDb(row: typeof glueJobs.$inferSelect): GlueJobRow {
  return {
    id: row.id,
    userId: row.userId,
    target: row.target,
    fromItemId: row.fromItemId ?? row.boundaryItemId ?? "",
    toItemId: row.toItemId ?? row.boundaryItemId ?? "",
    mode: row.mode === "fast" ? "fast" : "standard",
    versionNumber: row.versionNumber,
    dismissedAt: toIso(row.dismissedAt),
    nextPollAt: toIso(row.nextPollAt),
    descriptorKey: row.descriptorKey,
    descriptorJson: row.descriptorJson,
    phase: row.phase,
    active: row.active,
    attemptId: row.attemptId,
    providerContacted: row.providerContacted,
    resultingTakeId: row.resultingTakeId,
    activeTakeId: row.activeTakeId,
    errorCode: row.errorCode,
    errorDetail: row.errorDetail,
    retryKind: row.retryKind,
    rawResponseR2Key: row.rawResponseR2Key,
    createdAt: row.createdAt.toISOString(),
    startedAt: toIso(row.startedAt),
    finishedAt: toIso(row.finishedAt),
    heartbeatAt: toIso(row.heartbeatAt),
  };
}

/**
 * Loads everything `resolveGlueJunctions` needs for one or more owned
 * Songsets. Kept private to this module so every caller shares one readiness
 * definition; `loadResolvedGlueJunctions` is the public single-Songset reader.
 */
async function loadResolvedGlueJunctionsForSongsets(
  songsetIds: readonly string[],
  userId: number,
  includeBoundaries = false
): Promise<Map<string, ResolvedGlueJunction[]>> {
  const resolved = new Map<string, ResolvedGlueJunction[]>();
  if (songsetIds.length === 0) return resolved;

  const itemsBySongset = await loadGlueItemRows(songsetIds, userId);
  const allItems = [...itemsBySongset.values()].flat();
  const activeTakeIds = allItems
    .map((item) => item.glueActiveTakeId)
    .filter((id): id is string => id !== null);
  // Ready takes for every Junction descriptor feed the free restore menu.
  const descriptorKeys = new Set<string>();
  for (const items of itemsBySongset.values()) {
    for (let index = 0; index + 1 < items.length; index += 1) {
      const derivation = deriveGlueJunction(items[index], items[index + 1]);
      if (derivation.ok) descriptorKeys.add(derivation.descriptorKey);
    }
    if (!includeBoundaries) continue;
    for (const target of songsetBoundaries) {
      const inputs = getGlueTargetItems(items, target);
      if (!inputs?.from.glueEnabled) continue;
      const derivation = deriveGlueTarget(target, inputs.from, inputs.to);
      if (!derivation.ok) continue;
      descriptorKeys.add(derivation.descriptorKey);
      if (inputs.from.glueActiveTakeId) activeTakeIds.push(inputs.from.glueActiveTakeId);
    }
  }
  const activeTakeClause =
    activeTakeIds.length > 0
      ? inArray(glueTakes.id, [...new Set(activeTakeIds)])
      : undefined;
  const descriptorTakeClause =
    descriptorKeys.size > 0
      ? and(
          eq(glueTakes.userId, userId),
          eq(glueTakes.status, "ready"),
          inArray(glueTakes.descriptorKey, [...descriptorKeys]),
          isNotNull(glueTakes.r2Key),
          gt(glueTakes.seconds, 0)
        )
      : undefined;
  const takeWhere =
    activeTakeClause && descriptorTakeClause
      ? or(activeTakeClause, descriptorTakeClause)
      : activeTakeClause ?? descriptorTakeClause;

  const [takeRows, jobRows, quota] = await Promise.all([
    takeWhere
      ? db.select().from(glueTakes).where(takeWhere)
      : Promise.resolve([]),
    db
      .select()
      .from(glueJobs)
      .where(
        and(
          inArray(glueJobs.songsetId, [...songsetIds]),
          eq(glueJobs.userId, userId)
        )
      )
      .orderBy(asc(glueJobs.createdAt)),
    readGlueQuota(userId),
  ]);

  const takes = takeRows.map(takeRowFromDb);
  const jobsBySongset = new Map<string, GlueJobRow[]>();
  for (const row of jobRows) {
    const jobs = jobsBySongset.get(row.songsetId) ?? [];
    jobs.push(jobRowFromDb(row));
    jobsBySongset.set(row.songsetId, jobs);
  }
  const contentHashes = allItems
    .map((item) => item.recording?.contentHash)
    .filter((hash): hash is string => typeof hash === "string");
  const { cached, rejected } = await loadExcerptKeySets(userId, contentHashes);

  for (const [songsetId, items] of itemsBySongset) {
    const args = {
        items,
        takes,
        jobs: jobsBySongset.get(songsetId) ?? [],
        scopeAvailableTakes: true,
        quota,
        cachedExcerptKeys: cached,
        rejectedExcerptKeys: rejected,
    };
    resolved.set(songsetId, [
      ...resolveGlueJunctions(args),
      ...(includeBoundaries && hasEnabledBoundary(items[0]?.boundarySettings)
        ? resolveSongsetBoundaries(args) : []),
    ]);
  }
  return resolved;
}

/** The only DB reader for the resolved Junction payload. */
export async function loadResolvedGlueJunctions(
  songsetId: string,
  userId: number
): Promise<ResolvedGlueJunction[]> {
  const resolved = await loadResolvedGlueJunctionsForSongsets([songsetId], userId);
  return resolved.get(songsetId) ?? [];
}

/** Batch reader used by Songset list durations; same readiness definition. */
export async function loadResolvedGlueJunctionsForList(
  songsetIds: readonly string[],
  userId: number
): Promise<Map<string, Map<string, ResolvedGlueJunction>>> {
  const resolved = await loadResolvedGlueJunctionsForSongsets(songsetIds, userId, true);
  return new Map(
    [...resolved.entries()].map(([songsetId, junctions]) => [
      songsetId,
      new Map(junctions.map((junction) => [
        junction.target ? `songset:${junction.target}` : junction.fromItemId, junction
      ] as const)),
    ])
  );
}

/**
 * Validates and stores a take selection. The detailed implementation lives in
 * `songsets.ts` (it owns the relational item mapping); this lazy import keeps
 * the module graph acyclic.
 */
export async function selectGlueTake(
  itemId: string,
  songsetId: string,
  userId: number,
  takeId: string
): Promise<{ item: SongsetItemDetail; glue: ResolvedGlueJunction } | null> {
  // Static import cannot work: songsets.ts imports the resolver loaders above,
  // and this function is the only reverse edge. The literal specifier is
  // loaded at call time, after both modules have initialized.
  const { selectGlueTake: select } = await import("@/lib/db/songsets");
  return select(itemId, songsetId, userId, takeId);
}

// ---------------------------------------------------------------------------
// Stable-target version list (spec: specs/async_ai_transition_with_slots_v2.md §4)
// ---------------------------------------------------------------------------

export interface ResolvedGlueSlotTake {
  id: string;
  seconds: number;
  createdAt: string;
  status: "ready" | "check";
  stale: boolean;
}

export interface ResolvedGlueSlot {
  jobId: string;
  mode: GlueMode;
  beats: GlueBeats;
  phase: GlueJobPhaseWire;
  active: boolean;
  elapsedSeconds: number;
  createdAt: string;
  errorCode: string | null;
  errorDetail: string | null;
  take: ResolvedGlueSlotTake | null;
  inUse: boolean;
  /** Dismissing this history row also deletes retained raw/staged objects. */
  willPurge?: boolean;
}

export type GlueJobPhaseWire =
  | "queued"
  | "preparing"
  | "uploading"
  | "composing"
  | "storing-response"
  | "staging"
  | "ready"
  | "failed"
  | "cancelled"
  | "dispatch-failed";

export interface ResolvedGlueTargetSlots {
  target: GlueTarget;
  fromItemId: string;
  toItemId: string | null;
  inUseTakeId: string | null;
  versions: ResolvedGlueSlot[];
  history: ResolvedGlueSlot | null;
  unavailableReason: GlueUnavailableReason | null;
}

/** Stable target identity: junctions by outgoing item, boundaries by Songset. */
export function glueTargetIdentityKey(target: GlueTarget, fromItemId: string | null): string {
  return target === "junction" ? `junction:${fromItemId ?? ""}` : target;
}

const UNSUCCESSFUL_HISTORY_PHASES = new Set(["failed", "cancelled", "dispatch-failed"]);

function parseJobBeats(row: GlueJobRow): GlueBeats {
  return descriptorJsonBeats(row.descriptorJson);
}

function parseTakeDescriptorBeats(take: GlueTakeRow): GlueBeats {
  const beats = parseTakeBeats(take);
  return beats === 2 || beats === 4 || beats === 8 || beats === 16 ? beats : 4;
}

function descriptorJsonBeats(descriptorJson: string): GlueBeats {
  try {
    const descriptor: unknown = JSON.parse(descriptorJson);
    if (typeof descriptor === "object" && descriptor !== null && "beats" in descriptor) {
      const beats = (descriptor as { beats?: unknown }).beats;
      if (beats === 2 || beats === 4 || beats === 8 || beats === 16) return beats;
    }
  } catch {
    // fall through
  }
  return 4;
}

function takeQaStatus(take: GlueTakeRow): "ready" | "check" {
  try {
    const metrics: unknown = JSON.parse(take.metricsJson);
    if (
      typeof metrics === "object" &&
      metrics !== null &&
      "status" in metrics &&
      metrics.status === "check"
    ) {
      return "check";
    }
  } catch {
    // treat unreadable metrics as ready
  }
  return "ready";
}

function takeIsReady(take: GlueTakeRow | undefined): take is GlueTakeRow {
  return (
    take !== undefined &&
    take.status === "ready" &&
    take.r2Key !== null &&
    (take.seconds ?? 0) > 0 &&
    (take.purgedAt ?? null) === null
  );
}

function slotElapsed(job: GlueJobRow, now: Date): number {
  const end = job.finishedAt === null ? now.getTime() : new Date(job.finishedAt).getTime();
  return Math.max(0, Math.floor((end - new Date(job.createdAt).getTime()) / 1000));
}

function slotTakeStaleness(args: {
  target: GlueTarget;
  take: GlueTakeRow;
  from: GlueResolverItem;
  to: GlueResolverItem | null;
}): boolean {
  const beats = parseTakeDescriptorBeats(args.take);
  const derivation = deriveGlueTarget(
    args.target,
    { ...args.from, glueBeats: beats, glueEnabled: true },
    args.to
  );
  return !derivation.ok || derivation.descriptorJson !== args.take.descriptorJson;
}

function unavailableReasonFor(
  target: GlueTarget,
  items: readonly GlueResolverItem[],
  from: GlueResolverItem | undefined,
  to: GlueResolverItem | null
): GlueUnavailableReason | null {
  if (target === "junction" && to === null) return "no-next";
  if (from === undefined) return "no-analysis";
  const derivation = deriveGlueTarget(target, from, to);
  return derivation.ok ? null : derivation.reason;
}

export interface ResolveGlueTargetSlotsArgs {
  items: GlueResolverItem[];
  takes: GlueTakeRow[];
  jobs: GlueJobRow[];
  settings?: SongsetBoundarySettings;
  now?: Date;
}

/**
 * Pure stable-target projection. Version capacity counts active requests and
 * retained ready takes; failed/cancelled/dispatch-failed jobs are outside the
 * cap and surface as at most one newest history entry.
 */
export function currentBoundaryTakeId(
  target: SongsetBoundary,
  items: readonly GlueResolverItem[],
  config: NonNullable<SongsetBoundarySettings[SongsetBoundary]>
): string | null {
  if (!config.enabled) return null;
  const inputs = getGlueTargetItems(items, target);
  const derivation = inputs
    ? deriveGlueTarget(target, { ...inputs.from, glueBeats: config.beats }, inputs.to)
    : null;
  return (derivation?.ok ? config.selections?.[derivation.descriptorKey] : null) ?? config.takeId;
}

export function resolveGlueTargetSlots(
  args: ResolveGlueTargetSlotsArgs
): ResolvedGlueTargetSlots[] {
  const now = args.now ?? new Date();
  const takesById = new Map(args.takes.map((take) => [take.id, take] as const));
  const targets: Array<{
    target: GlueTarget;
    fromItemId: string;
    toItemId: string | null;
    inUseTakeId: string | null;
    from: GlueResolverItem | undefined;
    to: GlueResolverItem | null;
  }> = [];

  for (let index = 0; index < args.items.length; index += 1) {
    const item = args.items[index];
    targets.push({
      target: "junction",
      fromItemId: item.itemId,
      toItemId: args.items[index + 1]?.itemId ?? null,
      inUseTakeId: item.glueActiveTakeId,
      from: item,
      to: args.items[index + 1] ?? null,
    });
  }
  for (const target of songsetBoundaries) {
    const inputs = getGlueTargetItems(args.items, target);
    const config = args.settings?.[target] ?? defaultBoundarySettings;
    targets.push({
      target,
      fromItemId: inputs?.from.itemId ?? "",
      toItemId: null,
      inUseTakeId: currentBoundaryTakeId(target, args.items, config),
      from: inputs?.from,
      to: inputs?.to ?? null,
    });
  }

  return targets.map((target) => {
    const targetJobs = args.jobs.filter((job) => {
      const jobTarget = job.target ?? "junction";
      if (jobTarget !== target.target) return false;
      return target.target !== "junction" || job.fromItemId === target.fromItemId;
    });
    // `job.fromItemId` for boundaries is the boundary item, which is not
    // identity; only target distinguishes Intro/Outro history.
    const visible = targetJobs
      .filter((job) => (job.dismissedAt ?? null) === null)
      .filter((job) => {
        if (job.active) return true;
        const take = job.resultingTakeId ? takesById.get(job.resultingTakeId) : undefined;
        return takeIsReady(take);
      })
      .sort((left, right) =>
        new Date(right.createdAt).getTime() - new Date(left.createdAt).getTime()
      );

    const toSlot = (job: GlueJobRow): ResolvedGlueSlot => {
      const take = job.resultingTakeId ? takesById.get(job.resultingTakeId) : undefined;
      const ready = takeIsReady(take);
      return {
        jobId: job.id,
        mode: job.mode ?? "standard",
        beats: parseJobBeats(job),
        phase: job.phase as GlueJobPhaseWire,
        active: job.active,
        elapsedSeconds: slotElapsed(job, now),
        createdAt: job.createdAt,
        errorCode: job.errorCode,
        errorDetail: job.errorDetail,
        take: ready
          ? {
              id: take.id,
              seconds: canonicalSixDp(take.seconds ?? 0),
              createdAt: take.createdAt,
              status: takeQaStatus(take),
              stale:
                target.from === undefined ||
                slotTakeStaleness({
                  target: target.target,
                  take,
                  from: target.from,
                  to: target.to,
                }),
            }
          : null,
        inUse: target.inUseTakeId !== null && take !== undefined && take.id === target.inUseTakeId,
        willPurge:
          (job.rawResponseR2Key ?? null) !== null ||
          (take !== undefined &&
            ((take.r2Key ?? null) !== null || (take.rawResponseR2Key ?? null) !== null)),
      };
    };

    const versions = visible
      .map(toSlot)
      .sort((left, right) => {
        if (left.inUse !== right.inUse) return left.inUse ? -1 : 1;
        return new Date(right.createdAt).getTime() - new Date(left.createdAt).getTime();
      });

    const historyJob = targetJobs
      .filter((job) => (job.dismissedAt ?? null) === null)
      .filter((job) => UNSUCCESSFUL_HISTORY_PHASES.has(job.phase))
      .filter((job) => {
        const take = job.resultingTakeId ? takesById.get(job.resultingTakeId) : undefined;
        return !takeIsReady(take);
      })
      .sort((left, right) =>
        new Date(right.createdAt).getTime() - new Date(left.createdAt).getTime()
      )[0];

    return {
      target: target.target,
      fromItemId: target.fromItemId,
      toItemId: target.toItemId,
      inUseTakeId: target.inUseTakeId,
      versions,
      history: historyJob ? toSlot(historyJob) : null,
      unavailableReason: unavailableReasonFor(target.target, args.items, target.from, target.to),
    };
  });
}

/** The only DB reader for the stable-target version projection. */
export async function loadResolvedGlueTargets(
  songsetId: string,
  userId: number
): Promise<{
  targets: ResolvedGlueTargetSlots[];
  quota: GlueQuota;
  standardInFlight: { used: number; limit: number };
}> {
  const [owned] = await db
    .select({ id: songsets.id })
    .from(songsets)
    .where(and(eq(songsets.id, songsetId), eq(songsets.userId, userId)))
    .limit(1);
  if (!owned) throw new Error("Songset not found");
  const items = (await loadGlueItemRows([songsetId], userId)).get(songsetId) ?? [];
  const [jobRows, quota, [standardActive]] = await Promise.all([
    db
      .select()
      .from(glueJobs)
      .where(and(eq(glueJobs.songsetId, songsetId), eq(glueJobs.userId, userId)))
      .orderBy(desc(glueJobs.createdAt)),
    readGlueQuota(userId),
    db
      .select({ count: sql<number>`count(*)::int` })
      .from(glueJobs)
      .where(
        and(
          eq(glueJobs.userId, userId),
          eq(glueJobs.active, true),
          eq(glueJobs.mode, "standard"),
          isNull(glueJobs.dismissedAt)
        )
      ),
  ]);
  const jobs = jobRows.map(jobRowFromDb);
  const takeIds = new Set<string>();
  for (const job of jobs) {
    if (job.resultingTakeId) takeIds.add(job.resultingTakeId);
  }
  for (const item of items) {
    if (item.glueActiveTakeId) takeIds.add(item.glueActiveTakeId);
  }
  const settings = items[0]?.boundarySettings;
  if (settings) {
    for (const target of songsetBoundaries) {
      const config = settings[target];
      if (config?.takeId) takeIds.add(config.takeId);
      for (const id of Object.values(config?.selections ?? {})) takeIds.add(id);
    }
  }
  const takeRows =
    takeIds.size > 0
      ? await db.select().from(glueTakes).where(inArray(glueTakes.id, [...takeIds]))
      : [];
  return {
    targets: resolveGlueTargetSlots({
      items,
      takes: takeRows.map(takeRowFromDb),
      jobs,
      settings,
    }),
    quota,
    standardInFlight: {
      used: Number(standardActive?.count ?? 0),
      limit: GLUE_STANDARD_IN_FLIGHT_LIMIT,
    },
  };
}
