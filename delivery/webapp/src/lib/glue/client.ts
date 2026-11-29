// Browser-facing Generated Transition client (spec §2.4, §6.3). Every credit, phase,
// and quota value comes from the server; this module only fetches, subscribes,
// and classifies failures. It never computes or fabricates a percentage.

import type { GlueMode, GlueModeQuota, GlueQuota } from "@/lib/glue/quota";
import type { GlueBeats } from "@/lib/glue/descriptor";
import type { GlueQuoteFields } from "@/lib/glue/quote";
import type { ResolvedGlueTargetSlots } from "@/lib/glue/resolve";
import type { GlueTarget, SongsetBoundary } from "./boundary-types";

export type { GlueMode, GlueModeQuota };

export type GlueRetryKind = "free" | "paid" | "none";

export const GLUE_TERMINAL_PHASES = [
  "ready",
  "failed",
  "cancelled",
  "dispatch-failed",
] as const;

export function isGlueTerminalPhase(phase: string): boolean {
  return (GLUE_TERMINAL_PHASES as readonly string[]).includes(phase);
}

/** Identical shape to the server route serialization. */
export interface GlueJobStatus {
  target?: SongsetBoundary;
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
  latestByBoundary?: Partial<Record<SongsetBoundary, GlueJobStatus>>;
  active: GlueJobStatus[];
  latestByFromItemId: Record<string, GlueJobStatus>;
}

export interface GlueApiError {
  httpStatus: number;
  code: string;
  message: string;
  jobId?: string;
  providerStatus?: number;
  detail?: string;
  /** Present on GLUE_IN_FLIGHT_LIMIT / mode daily-limit failures. */
  used?: number;
  limit?: number;
}

export type GlueApiResult<T> =
  | { ok: true; data: T }
  | { ok: false; error: GlueApiError };

export interface CreateGlueJobRequest {
  target?: GlueTarget;
  expectedDescriptorKey?: string;
  fromItemId: string;
  clientRequestId: string;
  beats: GlueBeats;
  mode: GlueMode;
}

export interface CreateGlueJobResponse {
  jobId: string;
  status: GlueJobStatus;
}

/** One songset-level projection for every Junction plus Intro and Outro. */
export interface GlueSlotsResponse {
  songsetId: string;
  targets: ResolvedGlueTargetSlots[];
  quota: GlueQuota;
  standardInFlight: { used: number; limit: number };
}

function normalizeApiError(body: unknown, httpStatus: number): GlueApiError {
  if (typeof body === "object" && body !== null) {
    const record = body as Record<string, unknown>;
    const code = typeof record.code === "string" ? record.code : "GLUE_ERROR";
    const message =
      typeof record.message === "string"
        ? record.message
        : typeof record.error === "string"
          ? record.error
          : "The Generated Transition request failed.";
    return {
      httpStatus,
      code,
      message,
      ...(typeof record.jobId === "string" ? { jobId: record.jobId } : {}),
      ...(typeof record.providerStatus === "number"
        ? { providerStatus: record.providerStatus }
        : {}),
      ...(typeof record.detail === "string" ? { detail: record.detail } : {}),
      ...(typeof record.used === "number" ? { used: record.used } : {}),
      ...(typeof record.limit === "number" ? { limit: record.limit } : {}),
    };
  }
  return {
    httpStatus,
    code: "GLUE_ERROR",
    message: "The Generated Transition request failed.",
  };
}

async function glueRequest<T>(url: string, init?: RequestInit): Promise<GlueApiResult<T>> {
  try {
    // Glue endpoints answer with saved state that changes under a stable URL
    // (job phase, credits for the same Junction and beat count). A default
    // browser-cached GET would replay the previous body — a stale phase or the
    // previous beat count's credits — so reads always revalidate. Mutations
    // keep their explicit methods.
    const response = await fetch(url, { cache: "no-store", ...init });
    const body: unknown = await response.json().catch(() => null);
    if (!response.ok) {
      return { ok: false, error: normalizeApiError(body, response.status) };
    }
    return { ok: true, data: body as T };
  } catch {
    return {
      ok: false,
      error: {
        httpStatus: 0,
        code: "GLUE_NETWORK",
        message: "Could not reach the server. Try again.",
      },
    };
  }
}

function postJson(url: string): Promise<GlueApiResult<unknown>> {
  return glueRequest(url, { method: "POST" });
}

export function createGlueJobRequest(
  songsetId: string,
  body: CreateGlueJobRequest
): Promise<GlueApiResult<CreateGlueJobResponse>> {
  return glueRequest<CreateGlueJobResponse>(
    `/api/songsets/${encodeURIComponent(songsetId)}/glue-jobs`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }
  );
}

export function fetchGlueJob(jobId: string): Promise<GlueApiResult<GlueJobStatus>> {
  return glueRequest<GlueJobStatus>(`/api/glue-jobs/${encodeURIComponent(jobId)}`);
}

export function fetchActiveGlueJobs(
  songsetId: string
): Promise<GlueApiResult<ActiveGlueJobsPayload>> {
  return glueRequest<ActiveGlueJobsPayload>(
    `/api/songsets/${encodeURIComponent(songsetId)}/glue-jobs?active=1`
  );
}

/** The single polled projection for every target (spec §4, §9). */
export function fetchGlueSlots(
  songsetId: string,
  signal?: AbortSignal
): Promise<GlueApiResult<GlueSlotsResponse>> {
  return glueRequest<GlueSlotsResponse>(
    `/api/songsets/${encodeURIComponent(songsetId)}/glue-slots`,
    signal ? { signal } : undefined
  );
}

/** Per-length duration and per-mode availability for one target. */
export function fetchGlueQuote(
  songsetId: string,
  args: { target: GlueTarget; fromItemId: string; beats: GlueBeats },
  signal?: AbortSignal
): Promise<GlueApiResult<GlueQuoteFields>> {
  const query = new URLSearchParams({
    target: args.target,
    fromItemId: args.fromItemId,
    beats: String(args.beats),
  });
  return glueRequest<GlueQuoteFields>(
    `/api/songsets/${encodeURIComponent(songsetId)}/glue-quote?${query.toString()}`,
    signal ? { signal } : undefined
  );
}

export function cancelGlueJobRequest(
  jobId: string
): Promise<GlueApiResult<{ jobId: string; status: "cancelled" }>> {
  return postJson(`/api/glue-jobs/${encodeURIComponent(jobId)}/cancel`) as Promise<
    GlueApiResult<{ jobId: string; status: "cancelled" }>
  >;
}

export function redispatchGlueJobRequest(
  jobId: string
): Promise<GlueApiResult<{ jobId: string; status: string; charged: false }>> {
  return postJson(`/api/glue-jobs/${encodeURIComponent(jobId)}/redispatch`) as Promise<
    GlueApiResult<{ jobId: string; status: string; charged: false }>
  >;
}

export function retryGlueProcessingRequest(
  jobId: string
): Promise<GlueApiResult<{ jobId: string; status: string; charged: false }>> {
  return postJson(`/api/glue-jobs/${encodeURIComponent(jobId)}/retry-processing`) as Promise<
    GlueApiResult<{ jobId: string; status: string; charged: false }>
  >;
}

export function resumeGlueJobRequest(
  jobId: string
): Promise<GlueApiResult<{ jobId: string; status: string; charged: false }>> {
  return postJson(`/api/glue-jobs/${encodeURIComponent(jobId)}/resume`) as Promise<
    GlueApiResult<{ jobId: string; status: string; charged: false }>
  >;
}

/** Atomic paid retry from terminal failure/cancelled history (spec §5). */
export function retryGlueJobRequest(
  jobId: string,
  clientRequestId: string
): Promise<GlueApiResult<{ jobId: string; status: GlueJobStatus }>> {
  return glueRequest<{ jobId: string; status: GlueJobStatus }>(
    `/api/glue-jobs/${encodeURIComponent(jobId)}/retry`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ clientRequestId }),
    }
  );
}

/** Dismiss terminal history or purge one ready version (spec §5). */
export function deleteGlueVersionRequest(
  jobId: string
): Promise<GlueApiResult<{ jobId: string; dismissed?: true; purged?: true }>> {
  return glueRequest<{ jobId: string; dismissed?: true; purged?: true }>(
    `/api/glue-jobs/${encodeURIComponent(jobId)}`,
    { method: "DELETE" }
  );
}
