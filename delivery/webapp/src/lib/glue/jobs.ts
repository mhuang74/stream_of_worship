import "server-only";

import { randomBytes, randomUUID } from "node:crypto";

import { and, asc, desc, eq, ne, sql } from "drizzle-orm";

import { db } from "@/db";
import { mutationDb } from "@/db/mutation-db";
import { preciseTimestamp } from "@/lib/db/timestamps";
import {
  glueJobs,
  glueNotifications,
  gluePaidAttempts,
  glueStandardAdmission,
  glueTakes,
  recordings,
  songsetItems,
  songsets,
  users,
} from "@/db/schema";
import { parseRecordingBeats, parseRecordingSections } from "@/lib/arrangements";
import { glueJobObjectKeys } from "@/lib/glue/storage-keys";
import { GlueJobRequestError, sanitizeGlueError } from "@/lib/glue/errors";
import { logGlueError, logGlueEvent } from "@/lib/glue/log";
import { attributeGlueProvider } from "@/lib/glue/observability";
import { dispatchGlueMessage } from "@/lib/glue/dispatch";
import {
  GLUE_STANDARD_IN_FLIGHT_LIMIT,
  glueModeLimit,
  isGlueQuotaExempt,
  readGlueQuota,
  type GlueMode,
  type GlueModeQuota,
  type GlueQuota,
} from "@/lib/glue/quota";
import { isGlueModeConfigured } from "@/lib/glue/modes";
import { createR2ClientFromEnv } from "@/lib/r2/client";
import {
  computeGlueQuote,
  deriveGlueTarget,
  getGlueTargetItems,
  loadExcerptKeySets,
  loadGlueItemRows,
  type GlueJunctionReady,
  type GlueResolverItem,
} from "@/lib/glue/quote";
import type { GlueBeats } from "@/lib/glue/descriptor";
import { songsetBoundaries, type GlueTarget } from "./boundary-types";
import { updateSongsetBoundary } from "./boundaries";
import { currentBoundaryTakeId, loadResolvedGlueJunctions } from "@/lib/glue/resolve";
import { selectGlueTake } from "@/lib/db/songsets";

// Durable Glue job spine (spec: specs/async_ai_transition_with_slots_v2.md §3,
// §5). The job row is the request/version wrapper; up to three active or
// retained-ready versions may exist per stable target. Quota is reserved at
// creation and consumed only when a take becomes ready.

export const GLUE_TARGET_VERSION_LIMIT = 3 as const;

export const GLUE_ACTIVE_PHASES = [
  "queued",
  "preparing",
  "uploading",
  "composing",
  "storing-response",
  "staging",
] as const;

export const GLUE_TERMINAL_PHASES = [
  "ready",
  "failed",
  "cancelled",
  "dispatch-failed",
] as const;

export type GlueJobPhase =
  | (typeof GLUE_ACTIVE_PHASES)[number]
  | (typeof GLUE_TERMINAL_PHASES)[number];
export type GlueRetryKind = "free" | "paid" | "none";

export function isGlueJobTerminalPhase(phase: string): boolean {
  return (GLUE_TERMINAL_PHASES as readonly string[]).includes(phase);
}

/** Parse the immutable beats recorded in a job's descriptor. */
export function glueJobBeats(descriptorJson: string): GlueBeats {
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

/** The wire shape shared by `client.ts`, every route, and the editor. */
export interface GlueJobStatus {
  target?: GlueTarget;
  id: string;
  songsetId: string;
  fromItemId: string;
  toItemId: string;
  mode: GlueMode;
  beats: GlueBeats;
  versionNumber: number | null;
  descriptorKey: string;
  phase: string;
  active: boolean;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  elapsedSeconds: number;
  attemptId: string;
  providerContacted: boolean;
  selectedTakeId: string | null;
  resultingTakeId: string | null;
  errorCode: string | null;
  errorDetail: string | null;
  retryKind: GlueRetryKind | null;
  quota: GlueModeQuota;
}

export interface ActiveGlueJobsPayload {
  active: GlueJobStatus[];
  latestByFromItemId: Record<string, GlueJobStatus>;
}

export type GlueJobRecord = typeof glueJobs.$inferSelect;
export type GlueTakeRecord = typeof glueTakes.$inferSelect;

function iso(value: Date | string | null): string | null {
  if (value === null) return null;
  return value instanceof Date ? value.toISOString() : value;
}

/** Integer elapsed seconds; never a fraction and never a percentage. */
export function glueElapsedSeconds(
  row: Pick<GlueJobRecord, "createdAt" | "startedAt" | "finishedAt">,
  now: Date
): number {
  const end = row.finishedAt ?? now;
  return Math.max(0, Math.floor((end.getTime() - row.createdAt.getTime()) / 1000));
}

export function toGlueJobStatus(
  row: GlueJobRecord,
  quota: GlueQuota,
  now: Date = new Date()
): GlueJobStatus {
  const mode: GlueMode = row.mode === "fast" ? "fast" : "standard";
  return {
    id: row.id,
    songsetId: row.songsetId,
    ...(row.target && row.target !== "junction" ? { target: row.target } : {}),
    fromItemId: row.fromItemId ?? row.boundaryItemId ?? "",
    toItemId: row.toItemId ?? row.boundaryItemId ?? "",
    mode,
    beats: glueJobBeats(row.descriptorJson),
    versionNumber: row.versionNumber,
    descriptorKey: row.descriptorKey,
    phase: row.phase,
    active: row.active,
    createdAt: iso(row.createdAt) as string,
    startedAt: iso(row.startedAt),
    finishedAt: iso(row.finishedAt),
    elapsedSeconds: glueElapsedSeconds(row, now),
    attemptId: row.attemptId,
    providerContacted: row.providerContacted,
    selectedTakeId: row.activeTakeId,
    resultingTakeId: row.resultingTakeId,
    errorCode: row.errorCode,
    errorDetail: sanitizeGlueError(row.errorDetail) ?? null,
    retryKind:
      row.retryKind === "free" || row.retryKind === "paid" || row.retryKind === "none"
        ? row.retryKind
        : null,
    quota: quota[mode],
  };
}

// One line per terminal job per instance.
const LOGGED_TERMINAL_JOBS = new Set<string>();
const LOGGED_TERMINAL_LIMIT = 512;

function logTerminalGlueJob(row: GlueJobRecord, now: Date): void {
  if (!isGlueJobTerminalPhase(row.phase)) return;
  if (LOGGED_TERMINAL_JOBS.has(row.id)) return;
  if (LOGGED_TERMINAL_JOBS.size >= LOGGED_TERMINAL_LIMIT) LOGGED_TERMINAL_JOBS.clear();
  LOGGED_TERMINAL_JOBS.add(row.id);
  const attribution = attributeGlueProvider(row.providerContextJson);
  logGlueEvent("glue.job.completed", {
    glueJobId: row.id,
    userId: row.userId,
    songsetId: row.songsetId,
    fromItemId: row.fromItemId,
    toItemId: row.toItemId,
    attemptId: row.attemptId,
    phase: row.phase,
    takeId: row.resultingTakeId,
    mode: row.mode,
    provider: attribution?.provider ?? null,
    model: attribution?.model ?? null,
    durationMs: row.startedAt
      ? Math.max(0, (now.getTime() - row.startedAt.getTime()))
      : undefined,
    errorCode: row.errorCode,
    retryKind: row.retryKind,
  });
}

/** Latest job per Junction for discovery after a reload or reconnect. */
export function buildActiveGlueJobsPayload(
  rows: readonly GlueJobRecord[],
  quota: GlueQuota,
  now: Date = new Date()
): ActiveGlueJobsPayload {
  const latestByFromItemId: Record<string, GlueJobStatus> = {};
  for (const row of rows) {
    if (row.target && row.target !== "junction") continue;
    if (row.fromItemId) latestByFromItemId[row.fromItemId] ??= toGlueJobStatus(row, quota, now);
  }
  const active = rows
    .filter((row) => row.active)
    .map((row) => toGlueJobStatus(row, quota, now));
  for (const row of rows) logTerminalGlueJob(row, now);
  return { active, latestByFromItemId };
}

// ---------------------------------------------------------------------------
// Transactional repository
// ---------------------------------------------------------------------------

export type CreateJobAtomicResult =
  | { kind: "created"; job: GlueJobRecord }
  | { kind: "duplicate"; job: GlueJobRecord }
  | { kind: "slots-full"; count: number; jobId: string }
  | { kind: "in-flight-limit"; used: number; limit: number }
  | { kind: "quota"; mode: GlueMode; used: number; limit: number; resetAt: string | null }
  | { kind: "inputs-changed" }
  | { kind: "retry-not-eligible" };

export interface CreateJobAtomicInput {
  target?: GlueTarget;
  userId: number;
  songsetId: string;
  fromItemId: string;
  toItemId: string;
  clientRequestId: string;
  mode: GlueMode;
  beats: GlueBeats;
  /** Optional equality guard supplied by the editor after a quote. */
  expectedDescriptorKey?: string;
  descriptorKey: string;
  descriptorJson: string;
  expectedFromUpdatedAt: Date;
  expectedToUpdatedAt: Date;
  jobId: string;
  attemptId: string;
  pendingTakeId: string;
  reservationId: string;
  seed: number;
  now: Date;
  /** Retry: dismiss this terminal unsuccessful history row atomically. */
  dismissJobId?: string;
}

export type CancelJobResult =
  | { kind: "cancelled"; job: GlueJobRecord }
  | { kind: "already-cancelled" }
  | { kind: "provider-contacted" }
  | { kind: "terminal"; phase: string }
  | { kind: "not-found" };

export type RedispatchResult =
  | { kind: "prepared"; job: GlueJobRecord }
  | { kind: "not-found" }
  | { kind: "provider-contacted" }
  | { kind: "not-redispatchable"; phase: string };

export type RetryProcessingResult =
  | { kind: "prepared"; job: GlueJobRecord }
  | { kind: "already-ready"; job: GlueJobRecord }
  | { kind: "not-found" }
  | { kind: "no-raw-response" }
  | { kind: "not-retryable"; phase: string };

export type ResumeResult =
  | { kind: "prepared"; job: GlueJobRecord; phase: "queued" | "staging" }
  | { kind: "not-found" }
  | { kind: "not-resumable"; phase: string }
  | { kind: "requires-paid-retry" };

export type DismissResult =
  | { kind: "dismissed"; jobId: string }
  | { kind: "purged"; jobId: string }
  | { kind: "not-found" }
  | { kind: "active"; phase: string }
  | { kind: "not-dismissable"; phase: string };

export type DeleteVersionResult =
  | { kind: "purged"; jobId: string }
  | { kind: "not-found" }
  | { kind: "active"; phase: string }
  | { kind: "in-use"; reason: string }
  | { kind: "not-ready"; phase: string };

export type ObjectDeleter = (keys: readonly string[]) => Promise<void>;

export interface GlueJobRepository {
  findJobByClientRequestId(userId: number, clientRequestId: string): Promise<GlueJobRecord | null>;
  findJob(jobId: string, userId: number): Promise<GlueJobRecord | null>;
  listJobsForSongset(songsetId: string, userId: number): Promise<GlueJobRecord[]>;
  createJobAtomically(input: CreateJobAtomicInput): Promise<CreateJobAtomicResult>;
  markDispatchFailed(
    jobId: string,
    userId: number,
    detail: string | undefined
  ): Promise<GlueJobRecord | null>;
  cancelJob(jobId: string, userId: number): Promise<CancelJobResult>;
  prepareRedispatch(
    jobId: string,
    userId: number,
    attemptId: string,
    now: Date
  ): Promise<RedispatchResult>;
  prepareRetryProcessing(
    jobId: string,
    userId: number,
    attemptId: string,
    now: Date
  ): Promise<RetryProcessingResult>;
  prepareResume(
    jobId: string,
    userId: number,
    attemptId: string,
    now: Date
  ): Promise<ResumeResult>;
  markRetryDispatchFailed(
    jobId: string,
    userId: number,
    detail: string | undefined,
    now: Date
  ): Promise<void>;
  dismissJob(
    jobId: string,
    userId: number,
    deleteObjects: ObjectDeleter,
    now: Date
  ): Promise<DismissResult>;
  deleteReadyVersion(
    jobId: string,
    userId: number,
    deleteObjects: ObjectDeleter,
    now: Date
  ): Promise<DeleteVersionResult>;
}

/** Constraint names the create insert may race with. */
export function classifyCreateConstraintError(error: unknown): "duplicate-request" | null {
  const fields: string[] = [];
  if (error instanceof Error) fields.push(error.message);
  if (typeof error === "object" && error !== null) {
    const record = error as Record<string, unknown>;
    for (const key of ["constraint", "detail", "message"]) {
      const value = record[key];
      if (typeof value === "string") fields.push(value);
    }
    const cause = record.cause;
    if (cause instanceof Error) fields.push(cause.message);
  }
  const text = fields.join(" ");
  if (
    text.includes("glue_jobs_user_id_client_request_id_unique") ||
    text.includes("glue_jobs_user_id_client_request_id_key") ||
    text.includes("uq_glue_jobs_version")
  ) {
    return "duplicate-request";
  }
  return null;
}

/** Pure rolling-24h quota claim used inside the create transaction. */
export function evaluateQuotaClaim(
  countedAt: readonly Date[],
  now: Date,
  limit: number,
  exempt = false
): { allowed: true; used: number } | { allowed: false; used: number; resetAt: string | null } {
  if (exempt) return { allowed: true, used: 0 };
  const cutoff = now.getTime() - 24 * 60 * 60 * 1000;
  const relevant = countedAt
    .filter((value) => value.getTime() > cutoff && value.getTime() <= now.getTime())
    .sort((left, right) => left.getTime() - right.getTime());
  const used = relevant.length;
  if (used < limit) return { allowed: true, used };
  return {
    allowed: false,
    used,
    resetAt:
      relevant.length > 0
        ? new Date(relevant[0].getTime() + 24 * 60 * 60 * 1000).toISOString()
        : null,
  };
}

/** Next per-user/descriptor take ordinal: `max(glue_takes, glue_jobs) + 1`. */
export function nextTakeOrdinal(
  maxTakeOrdinal: number | null,
  maxJobOrdinal: number | null
): number {
  return Math.max(maxTakeOrdinal ?? 0, maxJobOrdinal ?? 0) + 1;
}

/** A durable raw response exists (key, checksum, and byte count together). */
export function hasGlueRawResponse(job: {
  rawResponseR2Key: string | null;
  rawResponseSha256: string | null;
  rawResponseBytes: number | null;
}): boolean {
  return (
    job.rawResponseR2Key !== null &&
    job.rawResponseSha256 !== null &&
    job.rawResponseBytes !== null
  );
}

export type GlueResumeEligibility =
  | { kind: "resumable"; phase: "queued" | "staging" }
  | { kind: "not-resumable"; phase: string }
  | { kind: "requires-paid-retry" };

export function evaluateGlueResume(job: {
  phase: string;
  retryKind: string | null;
  rawResponseR2Key: string | null;
  rawResponseSha256: string | null;
  rawResponseBytes: number | null;
}): GlueResumeEligibility {
  if (job.phase !== "failed" && job.phase !== "dispatch-failed") {
    return { kind: "not-resumable", phase: job.phase };
  }
  if (job.retryKind !== "free") return { kind: "requires-paid-retry" };
  return {
    kind: "resumable",
    phase: hasGlueRawResponse(job) ? "staging" : "queued",
  };
}

export function randomGlueSeed(): number {
  return randomBytes(4).readUInt32BE(0) & 0x7fffffff;
}

function buildResolverItem(row: {
  itemId: string;
  position: number;
  userId: number;
  glueEnabled: boolean;
  glueBeats: number;
  glueActiveTakeId: string | null;
  updatedAt: Date;
  arrangementSteps: string | null;
  contentHash: string | null;
  durationSeconds: number | null;
  tempoBpm: number | null;
  sections: string | null;
  beats: string | null;
  recordingDeletedAt: Date | null;
}): GlueResolverItem {
  return {
    itemId: row.itemId,
    position: row.position,
    userId: row.userId,
    glueEnabled: row.glueEnabled,
    glueBeats:
      row.glueBeats === 2 || row.glueBeats === 4 || row.glueBeats === 8 || row.glueBeats === 16
        ? row.glueBeats
        : 4,
    glueActiveTakeId: row.glueActiveTakeId,
    updatedAt: row.updatedAt.toISOString(),
    arrangementSteps: row.arrangementSteps,
    recording:
      row.contentHash === null || row.recordingDeletedAt !== null
        ? null
        : {
            contentHash: row.contentHash,
            durationSeconds: row.durationSeconds,
            tempoBpm: row.tempoBpm,
            sections: parseRecordingSections(row.sections),
            beats: parseRecordingBeats(row.beats),
          },
  };
}

function releaseReservationIfReservedSql() {
  return sql`CASE WHEN ${glueJobs.paidReservationState} = 'reserved' THEN 'released' ELSE ${glueJobs.paidReservationState} END`;
}


function occupiedVersionWhere(
  songsetId: string,
  userId: number,
  target: GlueTarget,
  fromItemId: string
) {
  return and(
    eq(glueJobs.songsetId, songsetId),
    eq(glueJobs.userId, userId),
    eq(glueJobs.target, target),
    target === "junction"
      ? eq(glueJobs.fromItemId, fromItemId)
      : sql`${glueJobs.fromItemId} IS NULL`,
    sql`${glueJobs.dismissedAt} IS NULL`,
    sql`(${glueJobs.active} OR EXISTS (
      SELECT 1 FROM ${glueTakes} t
      WHERE t.id = ${glueJobs.resultingTakeId}
        AND t.status = 'ready'
        AND t.purged_at IS NULL
    ))`
  );
}

type GlueMutation = Parameters<Parameters<typeof mutationDb.transaction>[0]>[0];

function standardPausedError() {
  return new GlueJobRequestError(
    "GLUE_STANDARD_PAUSED",
    "Standard generation is temporarily paused. Please try again shortly."
  );
}

async function requireStandardAdmission(tx: GlueMutation, mode: string) {
  if (mode !== "standard") return;
  const [gate] = await tx.select({ closed: glueStandardAdmission.closed })
    .from(glueStandardAdmission).where(eq(glueStandardAdmission.id, 1)).for("share");
  if (!gate || gate.closed) throw standardPausedError();
}

async function checkGlueCapacity(
  tx: GlueMutation,
  job: { songsetId: string; userId: number; target?: string; fromItemId: string | null; mode: string }
): Promise<Extract<CreateJobAtomicResult, { kind: "slots-full" | "in-flight-limit" }> | null> {
  const target = job.target === "intro" || job.target === "outro" ? job.target : "junction";
  const [occupied] = await tx
    .select({ count: sql<number>`count(*)::int` })
    .from(glueJobs)
    .where(occupiedVersionWhere(job.songsetId, job.userId, target, job.fromItemId ?? ""));
  const count = Number(occupied?.count ?? 0);
  if (count >= GLUE_TARGET_VERSION_LIMIT) {
    return { kind: "slots-full", count, jobId: "" };
  }

  if (job.mode === "standard") {
    const [inFlight] = await tx
      .select({ count: sql<number>`count(*)::int` })
      .from(glueJobs)
      .where(and(
        eq(glueJobs.userId, job.userId),
        eq(glueJobs.active, true),
        eq(glueJobs.mode, "standard")
      ));
    const used = Number(inFlight?.count ?? 0);
    if (used >= GLUE_STANDARD_IN_FLIGHT_LIMIT) {
      return { kind: "in-flight-limit", used, limit: GLUE_STANDARD_IN_FLIGHT_LIMIT };
    }
  }
  return null;
}

async function requireRecoveryCapacity(tx: GlueMutation, job: GlueJobRecord): Promise<void> {
  if (job.active) return;
  const limit = await checkGlueCapacity(tx, job);
  if (limit?.kind === "slots-full") {
    throw new GlueJobRequestError(
      "GLUE_SLOTS_FULL",
      "Three versions already exist here. Delete one before finishing this version.",
      { jobId: job.id }
    );
  }
  if (limit?.kind === "in-flight-limit") {
    throw new GlueJobRequestError(
      "GLUE_IN_FLIGHT_LIMIT",
      "Six Standard generations are already running.",
      { jobId: job.id, used: limit.used, limit: limit.limit }
    );
  }
}

async function lockJobForRecovery(
  tx: GlueMutation,
  jobId: string,
  userId: number
): Promise<GlueJobRecord | undefined> {
  const [owner] = await tx.select({ id: users.id }).from(users)
    .where(eq(users.id, userId)).for("update");
  if (!owner) return undefined;
  const [job] = await tx.select().from(glueJobs)
    .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId))).for("update");
  return job?.dismissedAt === null ? job : undefined;
}

export const glueJobRepository: GlueJobRepository = {
  async findJobByClientRequestId(userId, clientRequestId) {
    const [row] = await db
      .select()
      .from(glueJobs)
      .where(and(eq(glueJobs.userId, userId), eq(glueJobs.clientRequestId, clientRequestId)))
      .limit(1);
    return row ?? null;
  },

  async findJob(jobId, userId) {
    const [row] = await db
      .select()
      .from(glueJobs)
      .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId)))
      .limit(1);
    return row ?? null;
  },

  async listJobsForSongset(songsetId, userId) {
    return db
      .select()
      .from(glueJobs)
      .where(and(eq(glueJobs.songsetId, songsetId), eq(glueJobs.userId, userId)))
      .orderBy(desc(glueJobs.createdAt));
  },

  createJobAtomically: async function createJobAtomically(input, retries = 0) {
    try {
      return await mutationDb.transaction(
        async (tx) => {
          // The user row serializes every per-user generation mutation.
          const [owner] = await tx
            .select({ id: users.id })
            .from(users)
            .where(eq(users.id, input.userId))
            .for("update");
          if (!owner) return { kind: "inputs-changed" } as const;

          if (input.dismissJobId) {
            const [previous] = await tx
              .select()
              .from(glueJobs)
              .where(
                and(
                  eq(glueJobs.id, input.dismissJobId),
                  eq(glueJobs.userId, input.userId)
                )
              )
              .for("update");
            if (
              !previous ||
              previous.active ||
              previous.dismissedAt !== null ||
              previous.resultingTakeId !== null ||
              hasGlueRawResponse(previous) ||
              (previous.phase !== "failed" && previous.phase !== "cancelled")
            ) {
              return { kind: "retry-not-eligible" } as const;
            }
          }

          await requireStandardAdmission(tx, input.mode);

          const cutoff = new Date(
            input.now.getTime() - 24 * 60 * 60 * 1000
          ).toISOString();
          const attempts = await tx
            .select({
              state: gluePaidAttempts.state,
              createdAt: gluePaidAttempts.createdAt,
              consumedAt: gluePaidAttempts.consumedAt,
            })
            .from(gluePaidAttempts)
            .where(
              and(
                eq(gluePaidAttempts.userId, input.userId),
                eq(gluePaidAttempts.mode, input.mode),
                sql`((${gluePaidAttempts.state} = 'consumed' AND ${gluePaidAttempts.consumedAt} >= ${cutoff}::timestamptz)
                  OR (${gluePaidAttempts.state} = 'reserved' AND ${gluePaidAttempts.createdAt} >= ${cutoff}::timestamptz))`
              )
            );
          const counted = attempts
            .map((row) => (row.state === "consumed" ? row.consumedAt : row.createdAt))
            .filter((value): value is Date => value instanceof Date);
          const claim = evaluateQuotaClaim(
            counted,
            input.now,
            glueModeLimit(input.mode),
            isGlueQuotaExempt(input.userId)
          );
          if (!claim.allowed) {
            return {
              kind: "quota",
              mode: input.mode,
              used: claim.used,
              limit: glueModeLimit(input.mode),
              resetAt: claim.resetAt,
            } as const;
          }

          const snapshotRows = await tx
            .select({
              itemId: songsetItems.id,
              position: songsetItems.position,
              userId: songsets.userId,
              boundarySettings: songsets.boundarySettings,
              glueEnabled: songsetItems.glueEnabled,
              glueBeats: songsetItems.glueBeats,
              glueActiveTakeId: songsetItems.glueActiveTakeId,
              updatedAt: songsetItems.updatedAt,
              updatedAtPrecise: preciseTimestamp(songsetItems.updatedAt),
              arrangementSteps: songsetItems.arrangementSteps,
              contentHash: recordings.contentHash,
              durationSeconds: recordings.durationSeconds,
              tempoBpm: recordings.tempoBpm,
              sections: recordings.sections,
              beats: recordings.beats,
              recordingDeletedAt: recordings.deletedAt,
            })
            .from(songsetItems)
            .innerJoin(songsets, eq(songsets.id, songsetItems.songsetId))
            .leftJoin(recordings, eq(recordings.hashPrefix, songsetItems.recordingHashPrefix))
            .where(
              and(
                eq(songsetItems.songsetId, input.songsetId),
                eq(songsets.userId, input.userId)
              )
            )
            .orderBy(asc(songsetItems.position));
          const items = snapshotRows
            .filter((row) => row.recordingDeletedAt === null)
            .map((row) => ({
              ...buildResolverItem(row),
              updatedAtPrecise: row.updatedAtPrecise,
              boundarySettings: row.boundarySettings,
            }));
          const target = input.target ?? "junction";
          const inputs = getGlueTargetItems(items, target, input.fromItemId);
          if (!inputs) return { kind: "inputs-changed" } as const;
          const { from, to } = inputs;
          const derivation = deriveGlueTarget(
            target,
            { ...from, glueEnabled: true, glueBeats: input.beats },
            to
          );
          if (
            !derivation.ok ||
            derivation.descriptorKey !== input.descriptorKey ||
            derivation.descriptorJson !== input.descriptorJson ||
            (input.expectedDescriptorKey !== undefined &&
              derivation.descriptorKey !== input.expectedDescriptorKey)
          ) {
            return { kind: "inputs-changed" } as const;
          }

          if (input.mode === "fast") {
            const { cached, rejected } = await loadExcerptKeySets(
              input.userId,
              [derivation.fromSide.contentHash, derivation.toSide.contentHash],
              tx
            );
            const blocked = computeGlueQuote(derivation, cached, rejected).blockedSides[0];
            if (blocked) {
              throw new GlueJobRequestError(
                blocked.code,
                "This recording is unavailable for Fast generation."
              );
            }
          }

          const capacity = await checkGlueCapacity(tx, input);
          if (capacity?.kind === "slots-full") {
            return { ...capacity, jobId: input.dismissJobId ?? "" } as const;
          }
          if (capacity) return capacity;

          const [takeMax] = await tx
            .select({ value: sql<number | null>`max(${glueTakes.ordinal})` })
            .from(glueTakes)
            .where(
              and(
                eq(glueTakes.userId, input.userId),
                eq(glueTakes.descriptorKey, input.descriptorKey)
              )
            );
          const [jobMax] = await tx
            .select({ value: sql<number | null>`max(${glueJobs.takeOrdinal})` })
            .from(glueJobs)
            .where(
              and(
                eq(glueJobs.userId, input.userId),
                eq(glueJobs.descriptorKey, input.descriptorKey)
              )
            );
          const ordinal = nextTakeOrdinal(
            takeMax?.value == null ? null : Number(takeMax.value),
            jobMax?.value == null ? null : Number(jobMax.value)
          );
          const [versionMax] = await tx
            .select({ value: sql<number | null>`max(${glueJobs.versionNumber})` })
            .from(glueJobs)
            .where(
              and(
                eq(glueJobs.songsetId, input.songsetId),
                eq(glueJobs.target, target),
                target === "junction"
                  ? eq(glueJobs.fromItemId, input.fromItemId)
                  : sql`${glueJobs.fromItemId} IS NULL`
              )
            );

          const [job] = await tx
            .insert(glueJobs)
            .values({
              id: input.jobId,
              userId: input.userId,
              songsetId: input.songsetId,
              fromItemId: target === "junction" ? input.fromItemId : null,
              toItemId: target === "junction" ? to?.itemId ?? null : null,
              target,
              boundaryItemId: target === "junction" ? null : input.fromItemId,
              boundaryRevision:
                target === "junction" ? null : from.boundarySettings?.[target]?.revision,
              clientRequestId: input.clientRequestId,
              mode: input.mode,
              versionNumber: Number(versionMax?.value ?? 0) + 1,
              descriptorKey: input.descriptorKey,
              descriptorJson: input.descriptorJson,
              expectedFromUpdatedAt: sql`${from.updatedAtPrecise}::timestamptz`,
              expectedToUpdatedAt: sql`${to?.updatedAtPrecise ?? from.updatedAtPrecise}::timestamptz`,
              phase: "queued",
              active: true,
              dispatchState: "pending",
              dispatchAttempt: 0,
              attemptId: input.attemptId,
              pendingTakeId: input.pendingTakeId,
              takeOrdinal: ordinal,
              seed: input.seed,
              paidReservationId: input.reservationId,
              paidReservationState: "reserved",
              providerContacted: false,
              nextPollAt: new Date(input.now.getTime() + 60_000),
              createdAt: input.now,
              updatedAt: input.now,
            })
            .returning();

          await tx.insert(gluePaidAttempts).values({
            id: input.reservationId,
            userId: input.userId,
            glueJobId: input.jobId,
            mode: input.mode,
            state: "reserved",
            createdAt: input.now,
          });

          if (input.dismissJobId) {
            await tx
              .update(glueJobs)
              .set({ dismissedAt: input.now, updatedAt: input.now })
              .where(
                and(
                  eq(glueJobs.id, input.dismissJobId),
                  eq(glueJobs.userId, input.userId)
                )
              );
            await tx
              .delete(glueNotifications)
              .where(eq(glueNotifications.jobId, input.dismissJobId));
          }

          return { kind: "created", job } as const;
        },
        { isolationLevel: "serializable" }
      );
    } catch (error) {
      const constraint = classifyCreateConstraintError(error);
      if (constraint === "duplicate-request") {
        const existing = await glueJobRepository.findJobByClientRequestId(
          input.userId,
          input.clientRequestId
        );
        if (existing) return { kind: "duplicate", job: existing };
      }
      const cause = error instanceof Error && error.cause ? error.cause : error;
      if (
        retries < 3 &&
        (constraint === "duplicate-request" ||
          (typeof cause === "object" && cause !== null && "code" in cause && cause.code === "40001"))
      ) {
        return createJobAtomically(input, retries + 1);
      }
      throw error;
    }
  },

  async markDispatchFailed(jobId, userId, detail) {
    return mutationDb.transaction(async (tx) => {
      const now = new Date();
      const [job] = await tx
        .update(glueJobs)
        .set({
          phase: "dispatch-failed",
          active: false,
          dispatchState: "failed",
          nextPollAt: null,
          paidReservationState: releaseReservationIfReservedSql(),
          errorCode: "GLUE_DISPATCH_FAILED",
          errorDetail: sanitizeGlueError(detail) ?? null,
          finishedAt: now,
          updatedAt: now,
        })
        .where(
          and(
            eq(glueJobs.id, jobId),
            eq(glueJobs.userId, userId),
            eq(glueJobs.phase, "queued"),
            eq(glueJobs.dispatchState, "pending"),
            eq(glueJobs.providerContacted, false)
          )
        )
        .returning();
      if (!job) return null;
      await tx
        .update(gluePaidAttempts)
        .set({ state: "released", releasedAt: now })
        .where(
          and(
            eq(gluePaidAttempts.glueJobId, jobId),
            eq(gluePaidAttempts.userId, userId),
            eq(gluePaidAttempts.state, "reserved")
          )
        );
      return job;
    });
  },

  async cancelJob(jobId, userId) {
    return mutationDb.transaction(async (tx) => {
      const now = new Date();
      const [cancelled] = await tx
        .update(glueJobs)
        .set({
          phase: "cancelled",
          active: false,
          nextPollAt: null,
          paidReservationState: releaseReservationIfReservedSql(),
          finishedAt: now,
          updatedAt: now,
        })
        .where(
          and(
            eq(glueJobs.id, jobId),
            eq(glueJobs.userId, userId),
            eq(glueJobs.active, true),
            eq(glueJobs.providerContacted, false),
            ne(glueJobs.phase, "cancelled")
          )
        )
        .returning();

      if (cancelled) {
        await tx
          .update(gluePaidAttempts)
          .set({ state: "released", releasedAt: now })
          .where(
            and(
              eq(gluePaidAttempts.glueJobId, jobId),
              eq(gluePaidAttempts.userId, userId),
              eq(gluePaidAttempts.state, "reserved")
            )
          );
        return { kind: "cancelled", job: cancelled };
      }

      const [current] = await tx
        .select()
        .from(glueJobs)
        .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId)))
        .limit(1);
      if (!current) return { kind: "not-found" };
      if (current.providerContacted) return { kind: "provider-contacted" };
      if (current.phase === "cancelled") return { kind: "already-cancelled" };
      return { kind: "terminal", phase: current.phase };
    });
  },

  async prepareRedispatch(jobId, userId, attemptId, now) {
    return mutationDb.transaction(async (tx) => {
      const job = await lockJobForRecovery(tx, jobId, userId);
      if (!job) return { kind: "not-found" };
      if (job.providerContacted) return { kind: "provider-contacted" };
      if (job.phase !== "dispatch-failed") {
        return { kind: "not-redispatchable", phase: job.phase };
      }
      if (job.paidReservationState !== "reserved" && job.paidReservationState !== "released") {
        return { kind: "not-redispatchable", phase: job.phase };
      }

      await requireStandardAdmission(tx, job.mode);
      await requireRecoveryCapacity(tx, job);

      const [updated] = await tx
        .update(glueJobs)
        .set({
          phase: "queued",
          active: true,
          attemptId,
          dispatchState: "pending",
          dispatchAttempt: sql`${glueJobs.dispatchAttempt} + 1`,
          paidReservationState: "reserved",
          nextPollAt: new Date(now.getTime() + 60_000),
          dismissedAt: null,
          errorCode: null,
          errorDetail: null,
          retryKind: null,
          finishedAt: null,
          updatedAt: now,
        })
        .where(
          and(
            eq(glueJobs.id, jobId),
            eq(glueJobs.userId, userId),
            eq(glueJobs.phase, "dispatch-failed")
          )
        )
        .returning();
      if (!updated) return { kind: "not-redispatchable", phase: job.phase };
      if (job.paidReservationId) {
        await tx
          .update(gluePaidAttempts)
          .set({ state: "reserved", consumedAt: null, releasedAt: null })
          .where(
            and(
              eq(gluePaidAttempts.id, job.paidReservationId),
              eq(gluePaidAttempts.userId, userId),
              eq(gluePaidAttempts.glueJobId, jobId)
            )
          );
      }
      return { kind: "prepared", job: updated };
    });
  },

  async prepareRetryProcessing(jobId, userId, attemptId, now) {
    return mutationDb.transaction(async (tx) => {
      const job = await lockJobForRecovery(tx, jobId, userId);
      if (!job) return { kind: "not-found" };
      if (job.phase === "ready") return { kind: "already-ready", job };
      if (!hasGlueRawResponse(job)) return { kind: "no-raw-response" };
      if (job.phase === "cancelled") return { kind: "not-retryable", phase: job.phase };

      await requireRecoveryCapacity(tx, job);

      const [updated] = await tx
        .update(glueJobs)
        .set({
          phase: "staging",
          active: true,
          attemptId,
          dispatchState: "pending",
          dispatchAttempt: sql`${glueJobs.dispatchAttempt} + 1`,
          nextPollAt: new Date(now.getTime() + 60_000),
          errorCode: null,
          errorDetail: null,
          retryKind: "free",
          finishedAt: null,
          updatedAt: now,
        })
        .where(
          and(
            eq(glueJobs.id, jobId),
            eq(glueJobs.userId, userId),
            ne(glueJobs.phase, "ready"),
            ne(glueJobs.phase, "cancelled")
          )
        )
        .returning();
      if (!updated) return { kind: "not-retryable", phase: job.phase };
      await tx.delete(glueNotifications).where(eq(glueNotifications.jobId, jobId));
      return { kind: "prepared", job: updated };
    });
  },

  async prepareResume(jobId, userId, attemptId, now) {
    return mutationDb.transaction(async (tx) => {
      const job = await lockJobForRecovery(tx, jobId, userId);
      if (!job) return { kind: "not-found" };
      const eligibility = evaluateGlueResume(job);
      if (eligibility.kind === "not-resumable") {
        return { kind: "not-resumable", phase: eligibility.phase };
      }
      if (eligibility.kind === "requires-paid-retry") {
        return { kind: "requires-paid-retry" };
      }
      const phase = eligibility.phase;

      if (phase === "queued") await requireStandardAdmission(tx, job.mode);
      await requireRecoveryCapacity(tx, job);

      const [updated] = await tx
        .update(glueJobs)
        .set({
          phase,
          active: true,
          attemptId,
          dispatchState: "pending",
          dispatchAttempt: sql`${glueJobs.dispatchAttempt} + 1`,
          heartbeatAt: null,
          nextPollAt: new Date(now.getTime() + 60_000),
          errorCode: null,
          errorDetail: null,
          retryKind: "free",
          finishedAt: null,
          updatedAt: now,
        })
        .where(
          and(
            eq(glueJobs.id, jobId),
            eq(glueJobs.userId, userId),
            eq(glueJobs.phase, job.phase),
            eq(glueJobs.attemptId, job.attemptId),
            eq(glueJobs.retryKind, "free")
          )
        )
        .returning();
      if (!updated) return { kind: "not-resumable", phase: job.phase };
      await tx.delete(glueNotifications).where(eq(glueNotifications.jobId, jobId));
      return { kind: "prepared", job: updated, phase };
    });
  },

  async markRetryDispatchFailed(jobId, userId, detail, now) {
    await mutationDb.transaction(async (tx) => {
      await tx
        .update(glueJobs)
        .set({
          phase: "failed",
          active: false,
          dispatchState: "failed",
          nextPollAt: null,
          errorCode: "GLUE_DISPATCH_FAILED",
          errorDetail: sanitizeGlueError(detail) ?? null,
          finishedAt: now,
          updatedAt: now,
        })
        .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId)));
    });
  },

  async dismissJob(jobId, userId, deleteObjects, now) {
    return mutationDb.transaction(async (tx) => {
      const [owner] = await tx
        .select({ id: users.id })
        .from(users)
        .where(eq(users.id, userId))
        .for("update");
      if (!owner) return { kind: "not-found" };
      const [job] = await tx
        .select()
        .from(glueJobs)
        .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId)))
        .for("update");
      if (!job) return { kind: "not-found" };
      if (job.active) return { kind: "active", phase: job.phase };
      if (job.phase !== "failed" && job.phase !== "cancelled" && job.phase !== "dispatch-failed") {
        return { kind: "not-dismissable", phase: job.phase };
      }
      const [take] = job.resultingTakeId
        ? await tx.select().from(glueTakes).where(eq(glueTakes.id, job.resultingTakeId))
        : [];
      if (take && take.status === "ready" && take.purgedAt === null) {
        return { kind: "not-dismissable", phase: job.phase };
      }
      const keys = glueJobObjectKeys(job, take);
      const retained =
        job.rawResponseR2Key !== null ||
        (take !== undefined &&
          (take.r2Key !== null || take.rawResponseR2Key !== null));
      // A crash may leave staging audio without any recorded object metadata.
      await deleteObjects(keys);
      await tx
        .update(glueJobs)
        .set({ dismissedAt: now, updatedAt: now })
        .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId)));
      if (take && take.purgedAt === null) {
        await tx
          .update(glueTakes)
          .set({ purgedAt: now, r2Key: null, rawResponseR2Key: null, updatedAt: now })
          .where(eq(glueTakes.id, take.id));
      }
      await tx.delete(glueNotifications).where(eq(glueNotifications.jobId, jobId));
      return { kind: retained ? "purged" : "dismissed", jobId };
    });
  },

  async deleteReadyVersion(jobId, userId, deleteObjects, now) {
    return mutationDb.transaction(async (tx) => {
      const [owner] = await tx
        .select({ id: users.id })
        .from(users)
        .where(eq(users.id, userId))
        .for("update");
      if (!owner) return { kind: "not-found" };
      const [job] = await tx
        .select()
        .from(glueJobs)
        .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId)))
        .for("update");
      if (!job) return { kind: "not-found" };
      if (job.active) return { kind: "active", phase: job.phase };
      const [take] = job.resultingTakeId
        ? await tx
            .select()
            .from(glueTakes)
            .where(eq(glueTakes.id, job.resultingTakeId))
            .for("update")
        : [];
      if (!take || take.status !== "ready" || take.purgedAt !== null) {
        return { kind: "not-ready", phase: job.phase };
      }

      const [itemRef] = await tx
        .select({ id: songsetItems.id })
        .from(songsetItems)
        .where(eq(songsetItems.glueActiveTakeId, take.id))
        .limit(1);
      if (itemRef) return { kind: "in-use", reason: "selection" };

      const boundaryRows = await tx
        .select({ id: songsets.id, settings: songsets.boundarySettings })
        .from(songsets)
        .where(and(eq(songsets.userId, userId), sql`
          exists (
            select 1 from jsonb_each(${songsets.boundarySettings}) as boundary(target, config)
            where config ->> 'takeId' = ${take.id}
               or exists (
                 select 1 from jsonb_each_text(config -> 'selections') as selection(descriptor, take_id)
                 where take_id = ${take.id}
               )
          )
        `))
        .orderBy(asc(songsets.id))
        .for("update");

      for (const { id, settings } of boundaryRows) {
        const items = (await loadGlueItemRows([id], userId, tx)).get(id) ?? [];
        if (songsetBoundaries.some((target) => {
          const config = settings[target];
          return config && currentBoundaryTakeId(target, items, config) === take.id;
        })) return { kind: "in-use", reason: "selection" };
      }

      const keys = glueJobObjectKeys(job, take);
      await deleteObjects(keys);
      for (const { id, settings } of boundaryRows) {
        for (const target of songsetBoundaries) {
          const config = settings[target];
          if (!config) continue;
          settings[target] = {
            ...config,
            takeId: config.takeId === take.id ? null : config.takeId,
            selections: config.selections && Object.fromEntries(
              Object.entries(config.selections).filter(([, value]) => value !== take.id)
            ),
          };
        }
        await tx.update(songsets).set({ boundarySettings: settings }).where(eq(songsets.id, id));
      }
      await tx.update(glueJobs).set({ activeTakeId: null })
        .where(and(eq(glueJobs.userId, userId), eq(glueJobs.activeTakeId, take.id)));
      await tx
        .update(glueTakes)
        .set({ purgedAt: now, r2Key: null, rawResponseR2Key: null, updatedAt: now })
        .where(eq(glueTakes.id, take.id));
      await tx
        .update(glueJobs)
        .set({ dismissedAt: now, updatedAt: now })
        .where(and(eq(glueJobs.id, jobId), eq(glueJobs.userId, userId)));
      await tx.delete(glueNotifications).where(eq(glueNotifications.jobId, jobId));
      return { kind: "purged", jobId };
    });
  },
};

// ---------------------------------------------------------------------------
// Orchestration
// ---------------------------------------------------------------------------

export type GlueDispatch = typeof dispatchGlueMessage;

export interface GlueJobDeps {
  repository: GlueJobRepository;
  loadItems: typeof loadGlueItemRows;
  loadJunctions: typeof loadResolvedGlueJunctions;
  selectTake: typeof selectGlueTake;
  selectBoundaryTake: typeof updateSongsetBoundary;
  isConfigured: (mode: GlueMode) => boolean;
  dispatch: GlueDispatch;
  readQuota: typeof readGlueQuota;
  deleteObjects: (keys: readonly string[]) => Promise<void>;
  now: () => Date;
  randomId: () => string;
  randomSeed: () => number;
}

export function createGlueJobDeps(overrides: Partial<GlueJobDeps> = {}): GlueJobDeps {
  return {
    repository: glueJobRepository,
    loadItems: loadGlueItemRows,
    loadJunctions: loadResolvedGlueJunctions,
    selectTake: selectGlueTake,
    selectBoundaryTake: updateSongsetBoundary,
    isConfigured: (mode) => isGlueModeConfigured(mode),
    dispatch: dispatchGlueMessage,
    readQuota: readGlueQuota,
    deleteObjects: (keys) => createR2ClientFromEnv().deleteObjects(keys),
    now: () => new Date(),
    randomId: () => randomUUID(),
    randomSeed: randomGlueSeed,
    ...overrides,
  };
}

export interface CreateGlueJobInput {
  target?: GlueTarget;
  expectedDescriptorKey?: string;
  songsetId: string;
  userId: number;
  fromItemId: string;
  beats: GlueBeats;
  mode: GlueMode;
  clientRequestId: string;
}

export type CreateGlueJobOutcome = { kind: "job"; job: GlueJobStatus };

const MAX_GENERATION_SECONDS = 120;
const MIN_EXCERPT_SECONDS = 1;

function requireGlueTargetForCreate(
  target: GlueTarget,
  from: GlueResolverItem,
  to: GlueResolverItem | null
): GlueJunctionReady {
  if (to === null) {
    throw new GlueJobRequestError(
      "GLUE_NOT_READY",
      "The last Song has no next Song to transition into."
    );
  }
  const derivation = deriveGlueTarget(target, from, to);
  if (!derivation.ok) {
    throw new GlueJobRequestError(
      "GLUE_NOT_READY",
      `The Generated Transition inputs are not ready (${derivation.reason}).`
    );
  }
  if (
    derivation.fromSide.excerptSeconds < MIN_EXCERPT_SECONDS ||
    derivation.toSide.excerptSeconds < MIN_EXCERPT_SECONDS
  ) {
    throw new GlueJobRequestError(
      "GLUE_EXCERPT_TOO_SHORT",
      "Both sides of the junction must be at least 1 second."
    );
  }
  if (derivation.generationSeconds > MAX_GENERATION_SECONDS) {
    throw new GlueJobRequestError(
      "GLUE_DURATION_TOO_LONG",
      "This Generated Transition is too long. Choose fewer beats."
    );
  }
  return derivation;
}

export async function createGlueJob(
  input: CreateGlueJobInput,
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<CreateGlueJobOutcome> {
  const existing = await deps.repository.findJobByClientRequestId(
    input.userId,
    input.clientRequestId
  );
  if (existing) {
    return { kind: "job", job: await statusOf(existing, deps) };
  }

  const items =
    (await deps.loadItems([input.songsetId], input.userId)).get(input.songsetId) ?? [];
  const target = input.target ?? "junction";
  const inputs = getGlueTargetItems(items, target, input.fromItemId);
  if (!inputs) {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Songset item not found.");
  }
  const { from, to } = inputs;
  const withBeats = { ...from, glueEnabled: true, glueBeats: input.beats };
  const derivation = requireGlueTargetForCreate(target, withBeats, to);
  if (to === null) throw new GlueJobRequestError("GLUE_NOT_READY", "No successor.");
  if (
    input.expectedDescriptorKey !== undefined &&
    input.expectedDescriptorKey !== derivation.descriptorKey
  ) {
    throw new GlueJobRequestError(
      "GLUE_INPUTS_CHANGED",
      "The Song sequence changed. Try again."
    );
  }
  if (!deps.isConfigured(input.mode)) {
    throw new GlueJobRequestError(
      "GLUE_NOT_CONFIGURED",
      "This generation mode is not configured on this server."
    );
  }

  const now = deps.now();
  const jobId = deps.randomId();
  const result = await deps.repository.createJobAtomically({
    ...(target === "junction" ? {} : { target }),
    userId: input.userId,
    songsetId: input.songsetId,
    fromItemId: input.fromItemId,
    toItemId: to.itemId,
    clientRequestId: input.clientRequestId,
    mode: input.mode,
    beats: input.beats,
    ...(input.expectedDescriptorKey === undefined
      ? {}
      : { expectedDescriptorKey: input.expectedDescriptorKey }),
    descriptorKey: derivation.descriptorKey,
    descriptorJson: derivation.descriptorJson,
    expectedFromUpdatedAt: new Date(from.updatedAt),
    expectedToUpdatedAt: new Date(to.updatedAt),
    jobId,
    attemptId: deps.randomId(),
    pendingTakeId: deps.randomId(),
    reservationId: deps.randomId(),
    seed: deps.randomSeed(),
    now,
  });

  switch (result.kind) {
    case "duplicate":
      return { kind: "job", job: await statusOf(result.job, deps) };
    case "slots-full":
      throw new GlueJobRequestError(
        "GLUE_SLOTS_FULL",
        "Three versions already exist here. Delete one before generating another.",
        { detail: `versions ${result.count}/${GLUE_TARGET_VERSION_LIMIT}` }
      );
    case "in-flight-limit":
      throw new GlueJobRequestError(
        "GLUE_IN_FLIGHT_LIMIT",
        "Six Standard generations are already running.",
        { used: result.used, limit: result.limit }
      );
    case "quota":
      throw new GlueJobRequestError(
        "GLUE_DAILY_LIMIT",
        result.mode === "fast"
          ? "No Fast generations are left today."
          : "No Standard generations are left today.",
        {
          detail: `mode ${result.mode} used ${result.used}/${result.limit}`,
        }
      );
    case "inputs-changed":
    case "retry-not-eligible":
      throw new GlueJobRequestError(
        "GLUE_INPUTS_CHANGED",
        "The Song sequence changed while this Generated Transition was starting."
      );
    case "created":
      break;
  }

  await dispatchOrFail(result.job, input.userId, deps);
  logGlueEvent("glue.job.created", {
    glueJobId: result.job.id,
    songsetId: result.job.songsetId,
    fromItemId: result.job.fromItemId,
    toItemId: result.job.toItemId,
    mode: result.job.mode,
    versionNumber: result.job.versionNumber,
    takeOrdinal: result.job.takeOrdinal,
  });
  return { kind: "job", job: await statusOf(result.job, deps) };
}

async function statusOf(row: GlueJobRecord, deps: GlueJobDeps): Promise<GlueJobStatus> {
  const quota = await deps.readQuota(row.userId, deps.now());
  logTerminalGlueJob(row, deps.now());
  return toGlueJobStatus(row, quota, deps.now());
}

async function dispatchOrFail(
  row: GlueJobRecord,
  userId: number,
  deps: GlueJobDeps
): Promise<void> {
  const message = {
    kind: "glue.generate" as const,
    jobId: row.id,
    songsetId: row.songsetId,
    userId,
  };
  try {
    await deps.dispatch(message, {
      onAsyncFailure: (error) =>
        deps.repository
          .markDispatchFailed(
            row.id,
            userId,
            error instanceof Error ? error.message : String(error)
          )
          .then(() => undefined)
          .catch(() => undefined),
    });
  } catch (error) {
    logGlueError("glue.dispatch.failed", error, {
      glueJobId: row.id,
      songsetId: row.songsetId,
    });
    await deps.repository.markDispatchFailed(
      row.id,
      userId,
      error instanceof Error ? error.message : String(error)
    );
    throw new GlueJobRequestError(
      "GLUE_DISPATCH_FAILED",
      "Could not start the Generated Transition. Try again.",
      { jobId: row.id }
    );
  }
}

export async function getGlueJobStatus(
  jobId: string,
  userId: number,
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<GlueJobStatus> {
  const row = await deps.repository.findJob(jobId, userId);
  if (!row) {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", { jobId });
  }
  return statusOf(row, deps);
}

export async function listGlueJobsForSongset(
  songsetId: string,
  userId: number,
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<ActiveGlueJobsPayload> {
  const rows = await deps.repository.listJobsForSongset(songsetId, userId);
  const quota = await deps.readQuota(userId, deps.now());
  return buildActiveGlueJobsPayload(rows, quota, deps.now());
}

export async function cancelGlueJob(
  args: { jobId: string; userId: number },
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<{ jobId: string; status: "cancelled" }> {
  const result = await deps.repository.cancelJob(args.jobId, args.userId);
  switch (result.kind) {
    case "cancelled":
      logGlueEvent("glue.job.cancelled", {
        glueJobId: args.jobId,
        songsetId: result.job.songsetId,
        fromItemId: result.job.fromItemId,
      });
      return { jobId: args.jobId, status: "cancelled" };
    case "already-cancelled":
      return { jobId: args.jobId, status: "cancelled" };
    case "provider-contacted":
      throw new GlueJobRequestError(
        "GLUE_PAID_NOT_CANCELLABLE",
        "This request can't be cancelled or refunded.",
        { jobId: args.jobId }
      );
    case "terminal":
      throw new GlueJobRequestError("GLUE_NOT_READY", "This Generated Transition already finished.", {
        jobId: args.jobId,
        detail: result.phase,
      });
    case "not-found":
      throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
        jobId: args.jobId,
      });
  }
}

export async function redispatchGlueJob(
  args: { jobId: string; userId: number },
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<GlueJobStatus> {
  const result = await deps.repository.prepareRedispatch(
    args.jobId,
    args.userId,
    deps.randomId(),
    deps.now()
  );
  if (result.kind === "not-found") {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
      jobId: args.jobId,
    });
  }
  if (result.kind === "provider-contacted") {
    throw new GlueJobRequestError("GLUE_RETRY_PAID", "This attempt already contacted the provider.", {
      jobId: args.jobId,
    });
  }
  if (result.kind === "not-redispatchable") {
    throw new GlueJobRequestError(
      "GLUE_NOT_READY",
      "This Generated Transition is not waiting to be retried.",
      { jobId: args.jobId, detail: result.phase }
    );
  }

  await dispatchOrFail(result.job, args.userId, deps);
  return { ...(await statusOf(result.job, deps)), phase: "queued", active: true };
}

/**
 * Fresh paid generation from terminal failed/cancelled history (spec §5).
 * Never a delete-then-create: the old row and its mode/beats context remain if
 * admission fails, and it is dismissed only in the successful insert's
 * transaction.
 */
export async function retryGlueJob(
  args: { jobId: string; userId: number; clientRequestId: string },
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<CreateGlueJobOutcome> {
  const previous = await deps.repository.findJob(args.jobId, args.userId);
  if (!previous) {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
      jobId: args.jobId,
    });
  }
  const existing = await deps.repository.findJobByClientRequestId(args.userId, args.clientRequestId);
  if (existing) return { kind: "job", job: await statusOf(existing, deps) };
  if (previous.phase === "dispatch-failed") {
    throw new GlueJobRequestError(
      "GLUE_NOT_READY",
      "Use the same-job redispatch route for this request.",
      { jobId: args.jobId }
    );
  }
  if (
    previous.active ||
    previous.dismissedAt !== null ||
    (previous.phase !== "failed" && previous.phase !== "cancelled")
  ) {
    throw new GlueJobRequestError("GLUE_NOT_READY", "This version cannot be retried.", {
      jobId: args.jobId,
    });
  }
  if (previous.resultingTakeId !== null) {
    throw new GlueJobRequestError("GLUE_NOT_READY", "This version already has audio.", {
      jobId: args.jobId,
    });
  }
  if (hasGlueRawResponse(previous)) {
    throw new GlueJobRequestError(
      "GLUE_RETRY_PROCESSING_FREE",
      "Finish this version for free before generating a new one.",
      { jobId: args.jobId }
    );
  }

  const items =
    (await deps.loadItems([previous.songsetId], args.userId)).get(previous.songsetId) ?? [];
  const target = previous.target ?? "junction";
  const fromItemId = previous.fromItemId ?? previous.boundaryItemId ?? "";
  const inputs = getGlueTargetItems(items, target, fromItemId);
  if (!inputs) {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Songset item not found.");
  }
  const beats = glueJobBeats(previous.descriptorJson);
  const mode: GlueMode = previous.mode === "fast" ? "fast" : "standard";
  const derivation = requireGlueTargetForCreate(
    target,
    { ...inputs.from, glueEnabled: true, glueBeats: beats },
    inputs.to
  );
  if (inputs.to === null) throw new GlueJobRequestError("GLUE_NOT_READY", "No successor.");
  if (!deps.isConfigured(mode)) {
    throw new GlueJobRequestError(
      "GLUE_NOT_CONFIGURED",
      "This generation mode is not configured on this server."
    );
  }

  const now = deps.now();
  const jobId = deps.randomId();
  const result = await deps.repository.createJobAtomically({
    ...(target === "junction" ? {} : { target }),
    userId: args.userId,
    songsetId: previous.songsetId,
    fromItemId,
    toItemId: inputs.to.itemId,
    clientRequestId: args.clientRequestId,
    mode,
    beats,
    descriptorKey: derivation.descriptorKey,
    descriptorJson: derivation.descriptorJson,
    expectedFromUpdatedAt: new Date(inputs.from.updatedAt),
    expectedToUpdatedAt: new Date(inputs.to.updatedAt),
    jobId,
    attemptId: deps.randomId(),
    pendingTakeId: deps.randomId(),
    reservationId: deps.randomId(),
    seed: deps.randomSeed(),
    now,
    dismissJobId: previous.id,
  });

  if (result.kind === "duplicate") {
    return { kind: "job", job: await statusOf(result.job, deps) };
  }
  if (result.kind === "slots-full") {
    throw new GlueJobRequestError(
      "GLUE_SLOTS_FULL",
      "Three versions already exist here. Delete one before generating another.",
      { jobId: previous.id }
    );
  }
  if (result.kind === "in-flight-limit") {
    throw new GlueJobRequestError(
      "GLUE_IN_FLIGHT_LIMIT",
      "Six Standard generations are already running.",
      { jobId: previous.id, used: result.used, limit: result.limit }
    );
  }
  if (result.kind === "quota") {
    throw new GlueJobRequestError(
      "GLUE_DAILY_LIMIT",
      mode === "fast"
        ? "No Fast generations are left today."
        : "No Standard generations are left today.",
      { jobId: previous.id, detail: `mode ${result.mode} used ${result.used}/${result.limit}` }
    );
  }
  if (result.kind === "inputs-changed") {
    throw new GlueJobRequestError(
      "GLUE_INPUTS_CHANGED",
      "The Song sequence changed. Try again.",
      { jobId: previous.id }
    );
  }
  if (result.kind === "retry-not-eligible") {
    throw new GlueJobRequestError(
      "GLUE_NOT_READY",
      "This version is no longer retryable. Refresh and try again.",
      { jobId: previous.id }
    );
  }

  await dispatchOrFail(result.job, args.userId, deps);
  logGlueEvent("glue.job.retried", {
    glueJobId: result.job.id,
    previousJobId: previous.id,
    songsetId: result.job.songsetId,
    mode,
  });
  return { kind: "job", job: await statusOf(result.job, deps) };
}

export async function retryGlueProcessing(
  args: { jobId: string; userId: number },
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<GlueJobStatus> {
  const result = await deps.repository.prepareRetryProcessing(
    args.jobId,
    args.userId,
    deps.randomId(),
    deps.now()
  );
  if (result.kind === "not-found") {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
      jobId: args.jobId,
    });
  }
  if (result.kind === "no-raw-response") {
    throw new GlueJobRequestError("GLUE_NOT_READY", "There is no saved AI response to finish.", {
      jobId: args.jobId,
    });
  }
  if (result.kind === "not-retryable") {
    throw new GlueJobRequestError("GLUE_NOT_READY", "This Generated Transition cannot be retried.", {
      jobId: args.jobId,
      detail: result.phase,
    });
  }
  if (result.kind === "already-ready") {
    return statusOf(result.job, deps);
  }

  try {
    await deps.dispatch(
      {
        kind: "glue.generate",
        jobId: result.job.id,
        songsetId: result.job.songsetId,
        userId: args.userId,
        mode: "staging",
      },
      {
        onAsyncFailure: (error) =>
          deps.repository
            .markRetryDispatchFailed(
              args.jobId,
              args.userId,
              error instanceof Error ? error.message : String(error),
              deps.now()
            )
            .catch(() => undefined),
      }
    );
  } catch (error) {
    logGlueError("glue.dispatch.failed", error, { glueJobId: args.jobId, mode: "staging" });
    await deps.repository.markRetryDispatchFailed(
      args.jobId,
      args.userId,
      error instanceof Error ? error.message : String(error),
      deps.now()
    );
    throw new GlueJobRequestError(
      "GLUE_DISPATCH_FAILED",
      "Could not finish the Generated Transition. Try again.",
      { jobId: args.jobId }
    );
  }
  return { ...(await statusOf(result.job, deps)), phase: "staging", active: true };
}

export async function resumeGlueJob(
  args: { jobId: string; userId: number },
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<GlueJobStatus> {
  const current = await deps.repository.findJob(args.jobId, args.userId);
  if (!current) {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
      jobId: args.jobId,
    });
  }
  if (current.phase === "uploading" || current.phase === "composing") {
    throw new GlueJobRequestError(
      "GLUE_RETRY_PAID",
      "The provider may already be working on this Generated Transition.",
      { jobId: args.jobId }
    );
  }
  const eligibility = evaluateGlueResume(current);
  if (eligibility.kind === "requires-paid-retry") {
    throw new GlueJobRequestError("GLUE_RETRY_PAID", "This attempt needs a new paid request.", {
      jobId: args.jobId,
    });
  }
  if (eligibility.kind === "not-resumable") {
    throw new GlueJobRequestError("GLUE_NOT_READY", "This Generated Transition cannot be resumed.", {
      jobId: args.jobId,
      detail: eligibility.phase,
    });
  }

  const items =
    (await deps.loadItems([current.songsetId], args.userId)).get(current.songsetId) ?? [];
  const target = current.target ?? "junction";
  const inputs = getGlueTargetItems(
    items,
    target,
    current.fromItemId ?? current.boundaryItemId ?? undefined
  );
  const beats = glueJobBeats(current.descriptorJson);
  const derivation = inputs
    ? deriveGlueTarget(target, { ...inputs.from, glueEnabled: true, glueBeats: beats }, inputs.to)
    : null;
  if (!inputs || !derivation || !derivation.ok || derivation.descriptorKey !== current.descriptorKey) {
    throw new GlueJobRequestError(
      "GLUE_INPUTS_CHANGED",
      "The Song sequence changed. Try again.",
      { jobId: args.jobId }
    );
  }

  const result = await deps.repository.prepareResume(
    args.jobId,
    args.userId,
    deps.randomId(),
    deps.now()
  );
  if (result.kind === "not-found") {
    throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
      jobId: args.jobId,
    });
  }
  if (result.kind === "requires-paid-retry") {
    throw new GlueJobRequestError("GLUE_RETRY_PAID", "This attempt needs a new paid request.", {
      jobId: args.jobId,
    });
  }
  if (result.kind === "not-resumable") {
    throw new GlueJobRequestError("GLUE_NOT_READY", "This Generated Transition cannot be resumed.", {
      jobId: args.jobId,
      detail: result.phase,
    });
  }

  await dispatchOrFail(result.job, args.userId, deps);
  return { ...(await statusOf(result.job, deps)), phase: result.phase, active: true };
}

/** Legacy SSE snapshot kept readable during the rollout drain. */
export async function glueJobStreamSnapshot(
  jobId: string,
  userId: number,
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<GlueJobStatus | null> {
  const row = await deps.repository.findJob(jobId, userId);
  if (!row) return null;
  return statusOf(row, deps);
}

export async function dismissGlueJob(
  args: { jobId: string; userId: number },
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<{ jobId: string; dismissed?: true; purged?: true }> {
  let result: Awaited<ReturnType<GlueJobRepository["dismissJob"]>>;
  try {
    result = await deps.repository.dismissJob(
      args.jobId,
      args.userId,
      deps.deleteObjects,
      deps.now()
    );
  } catch (error) {
    logGlueError("glue.dismiss.failed", error, { glueJobId: args.jobId });
    throw new GlueJobRequestError(
      "GLUE_DELETE_FAILED",
      "Could not delete the Generated Transition audio. Try again.",
      {
        jobId: args.jobId,
        detail: error instanceof Error ? error.message : undefined,
      }
    );
  }
  switch (result.kind) {
    case "dismissed":
      return { jobId: result.jobId, dismissed: true };
    case "purged":
      return { jobId: result.jobId, purged: true };
    case "active":
      throw new GlueJobRequestError("GLUE_ACTIVE_JOB", "Cancel this version before deleting it.", {
        jobId: args.jobId,
      });
    case "not-dismissable":
      throw new GlueJobRequestError(
        "GLUE_VERSION_IN_USE",
        "Turn off this version before deleting it.",
        { jobId: args.jobId }
      );
    case "not-found":
      throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
        jobId: args.jobId,
      });
  }
}

export async function deleteGlueVersion(
  args: { jobId: string; userId: number },
  deps: GlueJobDeps = createGlueJobDeps()
): Promise<{ jobId: string; purged?: true; dismissed?: true }> {
  let result: Awaited<
    ReturnType<GlueJobRepository["deleteReadyVersion"]>
  >;
  try {
    result = await deps.repository.deleteReadyVersion(
      args.jobId,
      args.userId,
      deps.deleteObjects,
      deps.now()
    );
  } catch (error) {
    logGlueError("glue.delete.failed", error, { glueJobId: args.jobId });
    throw new GlueJobRequestError(
      "GLUE_DELETE_FAILED",
      "Could not delete the Generated Transition audio. Try again.",
      {
        jobId: args.jobId,
        detail: error instanceof Error ? error.message : undefined,
      }
    );
  }
  switch (result.kind) {
    case "purged":
      return { jobId: result.jobId, purged: true };
    case "active":
      throw new GlueJobRequestError("GLUE_ACTIVE_JOB", "Cancel this version before deleting it.", {
        jobId: args.jobId,
      });
    case "in-use":
      throw new GlueJobRequestError(
        "GLUE_VERSION_IN_USE",
        "Turn off this version before deleting it.",
        { jobId: args.jobId }
      );
    case "not-ready":
      return dismissGlueJob(args, deps);
    case "not-found":
      throw new GlueJobRequestError("GLUE_NOT_FOUND", "Generated Transition not found.", {
        jobId: args.jobId,
      });
  }
}

export interface GlueErrorBody {
  code: string;
  message: string;
  jobId?: string;
  providerStatus?: number;
  detail?: string;
  used?: number;
  limit?: number;
}

export function describeGlueError(error: unknown): { status: number; body: GlueErrorBody } {
  const cause = error instanceof Error && error.cause ? error.cause : error;
  if (
    typeof cause === "object" && cause !== null &&
    (("constraint" in cause && cause.constraint === "glue_standard_admission_closed") ||
      ("constraint_name" in cause && cause.constraint_name === "glue_standard_admission_closed"))
  ) {
    error = standardPausedError();
  }
  if (error instanceof GlueJobRequestError) {
    return {
      status: error.status,
      body: {
        code: error.code,
        message: error.message,
        ...(error.jobId === undefined ? {} : { jobId: error.jobId }),
        ...(error.providerStatus === undefined ? {} : { providerStatus: error.providerStatus }),
        ...(error.detail === undefined ? {} : { detail: error.detail }),
        ...(error.used === undefined ? {} : { used: error.used }),
        ...(error.limit === undefined ? {} : { limit: error.limit }),
      },
    };
  }
  logGlueError("glue.request.failed", error);
  return {
    status: 500,
    body: {
      code: "GLUE_PROVIDER_UNKNOWN",
      message: "Generated Transitions are not available right now.",
    },
  };
}
