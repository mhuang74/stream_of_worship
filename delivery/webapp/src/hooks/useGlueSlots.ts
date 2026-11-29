"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import {
  cancelGlueJobRequest,
  createGlueJobRequest,
  deleteGlueVersionRequest,
  fetchGlueJob,
  fetchGlueSlots,
  redispatchGlueJobRequest,
  retryGlueJobRequest,
  resumeGlueJobRequest,
  type GlueApiError,
  type GlueJobStatus,
  type GlueSlotsResponse,
} from "@/lib/glue/client";
import type { GlueTarget } from "@/lib/glue/boundary-types";
import type { GlueBeats } from "@/lib/glue/descriptor";
import type { GlueMode, GlueQuota } from "@/lib/glue/quota";
import type {
  ResolvedGlueSlot,
  ResolvedGlueTargetSlots,
} from "@/lib/glue/resolve";
import { useLocale } from "@/hooks/useLocale";
import { GLUE_NOTIFICATIONS_REFRESH_EVENT } from "@/lib/glue/notifications";

/**
 * One poller for every Generated Transition target in a Songset (spec:
 * specs/async_ai_transition_with_slots_v2.md §9). It never derives a
 * percentage; elapsed seconds and phases are server facts.
 */

export { GLUE_NOTIFICATIONS_REFRESH_EVENT };

const POLL_INTERVAL_MS = 10_000;
const BACKOFF_SECONDS = [10, 20, 40, 60] as const;

export function glueTargetKey(target: GlueTarget, fromItemId: string): string {
  return target === "junction" ? `junction:${fromItemId}` : target;
}

function targetSlots(targets: readonly ResolvedGlueTargetSlots[], target: GlueTarget, fromItemId: string) {
  return targets.find(
    (candidate) =>
      candidate.target === target &&
      (target !== "junction" || candidate.fromItemId === fromItemId)
  ) ?? null;
}

function slotList(target: ResolvedGlueTargetSlots): ResolvedGlueSlot[] {
  return target.history ? [...target.versions, target.history] : [...target.versions];
}

function anyActive(targets: readonly ResolvedGlueTargetSlots[]): boolean {
  return targets.some((target) => target.versions.some((slot) => slot.active));
}

export interface GenerateGlueVersionArgs {
  target: GlueTarget;
  fromItemId: string;
  beats: GlueBeats;
  mode: GlueMode;
  expectedDescriptorKey?: string;
}

export interface UseGlueSlotsOptions {
  enabled: boolean;
  /** Used by the one completion toast; never provider or job jargon. */
  songsetName: string;
}

export interface UseGlueSlotsResult {
  targets: ResolvedGlueTargetSlots[];
  quota: GlueQuota | null;
  standardInFlight: { used: number; limit: number } | null;
  loading: boolean;
  refreshing: boolean;
  error: GlueApiError | null;
  failures: number;
  canRefresh: boolean;
  activeCount: number;
  readyCount: number;
  summary: string | null;
  refresh: () => Promise<void>;
  targetFor: (target: GlueTarget, fromItemId: string) => ResolvedGlueTargetSlots | null;
  historyStatusFor: (jobId: string | null | undefined) => GlueJobStatus | null;
  generate: (args: GenerateGlueVersionArgs) => Promise<GlueApiError | null>;
  cancelJob: (jobId: string) => Promise<GlueApiError | null>;
  deleteVersion: (jobId: string) => Promise<GlueApiError | null>;
  finishJob: (jobId: string) => Promise<GlueApiError | null>;
  retryPaidJob: (jobId: string) => Promise<GlueApiError | null>;
  redispatchJob: (jobId: string) => Promise<GlueApiError | null>;
  isGenerating: (target: GlueTarget, fromItemId: string) => boolean;
  isJobPending: (jobId: string) => boolean;
}

export function useGlueSlots(
  songsetId: string,
  { enabled, songsetName }: UseGlueSlotsOptions
): UseGlueSlotsResult {
  const { t } = useLocale();
  const [data, setData] = useState<
    Pick<GlueSlotsResponse, "targets" | "quota" | "standardInFlight"> | null
  >(null);
  const [error, setError] = useState<GlueApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [failures, setFailures] = useState(0);
  const [pendingGenerates, setPendingGenerates] = useState<ReadonlySet<string>>(new Set());
  const [pendingJobs, setPendingJobs] = useState<ReadonlySet<string>>(new Set());
  const [historyStatuses, setHistoryStatuses] = useState<Record<string, GlueJobStatus>>({});

  const mountedRef = useRef(true);
  const abortRef = useRef<AbortController | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const failuresRef = useRef(0);
  const previousPhasesRef = useRef(
    new Map<string, { active: boolean; phase: string }>()
  );
  const requestIdsRef = useRef(new Map<string, string>());
  const historyFetchedRef = useRef(new Set<string>());
  const readRef = useRef<(manual: boolean) => Promise<void>>(async () => {});

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const schedule = useCallback(
    (delayMs: number | null) => {
      clearTimer();
      if (delayMs === null) return;
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        void readRef.current(false);
      }, delayMs);
    },
    [clearTimer]
  );

  const announceSettlement = useCallback(
    (slot: ResolvedGlueSlot) => {
      if (slot.phase === "ready") {
        toast.success(
          t("glue.notifications.toastReady").replace("{songset}", songsetName)
        );
      } else if (slot.phase === "failed") {
        toast.error(
          t("glue.notifications.toastFailed").replace("{songset}", songsetName)
        );
      }
      if (typeof window !== "undefined") {
        window.dispatchEvent(new Event(GLUE_NOTIFICATIONS_REFRESH_EVENT));
      }
    },
    [songsetName, t]
  );

  const detectTransitions = useCallback(
    (targets: readonly ResolvedGlueTargetSlots[]) => {
      const previous = previousPhasesRef.current;
      const next = new Map<string, { active: boolean; phase: string }>();
      for (const target of targets) {
        for (const slot of slotList(target)) {
          next.set(slot.jobId, { active: slot.active, phase: slot.phase });
          const before = previous.get(slot.jobId);
          if (
            before?.active === true &&
            slot.active === false &&
            (slot.phase === "ready" || slot.phase === "failed")
          ) {
            announceSettlement(slot);
          }
        }
      }
      previousPhasesRef.current = next;
    },
    [announceSettlement]
  );

  // Terminal history needs the persisted retry classification (`retryKind`)
  // that the slot projection does not carry. Fetch it once per history id.
  const fetchMissingHistory = useCallback((targets: readonly ResolvedGlueTargetSlots[]) => {
    for (const target of targets) {
      const jobId = target.history?.jobId;
      if (!jobId || historyFetchedRef.current.has(jobId)) continue;
      historyFetchedRef.current.add(jobId);
      void fetchGlueJob(jobId).then((result) => {
        if (!mountedRef.current || !result.ok) {
          historyFetchedRef.current.delete(jobId);
          return;
        }
        setHistoryStatuses((previous) => ({ ...previous, [jobId]: result.data }));
      });
    }
  }, []);

  const read = useCallback(
    async (manual: boolean) => {
      if (!enabled || !mountedRef.current) return;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      if (manual) {
        failuresRef.current = 0;
        setFailures(0);
        setRefreshing(true);
      }
      const result = await fetchGlueSlots(songsetId, controller.signal);
      if (controller.signal.aborted || !mountedRef.current) return;
      setLoading(false);
      setRefreshing(false);
      if (result.ok) {
        failuresRef.current = 0;
        setFailures(0);
        setError(null);
        setData({
          targets: result.data.targets,
          quota: result.data.quota,
          standardInFlight: result.data.standardInFlight,
        });
        detectTransitions(result.data.targets);
        fetchMissingHistory(result.data.targets);
        schedule(anyActive(result.data.targets) ? POLL_INTERVAL_MS : null);
      } else {
        const nextFailures = failuresRef.current + 1;
        failuresRef.current = nextFailures;
        setFailures(nextFailures);
        setError(result.error);
        const backoff =
          BACKOFF_SECONDS[Math.min(nextFailures - 1, BACKOFF_SECONDS.length - 1)];
        schedule(backoff * 1000);
      }
    },
    [detectTransitions, enabled, fetchMissingHistory, schedule, songsetId]
  );
  useEffect(() => {
    readRef.current = read;
  }, [read]);

  useEffect(() => {
    if (!enabled) return;
    mountedRef.current = true;
    void readRef.current(false);
    const onVisibilityChange = () => {
      if (typeof document !== "undefined" && document.visibilityState === "visible") {
        void readRef.current(true);
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }
    return () => {
      mountedRef.current = false;
      clearTimer();
      abortRef.current?.abort();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
    };
  }, [clearTimer, enabled, songsetId]);

  const refresh = useCallback(async () => {
    await readRef.current(true);
  }, []);

  const targetFor = useCallback(
    (target: GlueTarget, fromItemId: string) =>
      data === null ? null : targetSlots(data.targets, target, fromItemId),
    [data]
  );

  const historyStatusFor = useCallback(
    (jobId: string | null | undefined) =>
      jobId ? historyStatuses[jobId] ?? null : null,
    [historyStatuses]
  );

  const generate = useCallback(
    async (args: GenerateGlueVersionArgs): Promise<GlueApiError | null> => {
      const key = glueTargetKey(args.target, args.fromItemId);
      setPendingGenerates((previous) => new Set(previous).add(key));
      const requestKey = JSON.stringify([key, args.beats, args.mode, args.expectedDescriptorKey]);
      let requestId = requestIdsRef.current.get(requestKey);
      if (requestId === undefined) {
        requestId = crypto.randomUUID();
        requestIdsRef.current.set(requestKey, requestId);
      }
      try {
        const result = await createGlueJobRequest(songsetId, {
          ...args,
          clientRequestId: requestId,
        });
        if (result.ok) {
          requestIdsRef.current.delete(requestKey);
          await readRef.current(false);
          return null;
        }
        // A definitive rejection is not the same network request any more.
        if (result.error.code !== "GLUE_NETWORK") {
          requestIdsRef.current.delete(requestKey);
        }
        if (result.error.code === "GLUE_IN_FLIGHT_LIMIT") {
          await readRef.current(false);
        }
        return result.error;
      } finally {
        if (mountedRef.current) {
          setPendingGenerates((previous) => {
            const next = new Set(previous);
            next.delete(key);
            return next;
          });
        }
      }
    },
    [songsetId]
  );

  const runJobAction = useCallback(
    async (
      jobId: string,
      action: () => Promise<{ ok: boolean; error?: GlueApiError }>
    ): Promise<GlueApiError | null> => {
      setPendingJobs((previous) => new Set(previous).add(jobId));
      try {
        const result = await action();
        if (result.ok) {
          await readRef.current(false);
          return null;
        }
        return result.error ?? null;
      } finally {
        if (mountedRef.current) {
          setPendingJobs((previous) => {
            const next = new Set(previous);
            next.delete(jobId);
            return next;
          });
        }
      }
    },
    []
  );

  const cancelJob = useCallback(
    (jobId: string) => runJobAction(jobId, () => cancelGlueJobRequest(jobId)),
    [runJobAction]
  );
  const deleteVersion = useCallback(
    (jobId: string) => runJobAction(jobId, () => deleteGlueVersionRequest(jobId)),
    [runJobAction]
  );
  const finishJob = useCallback(
    (jobId: string) => runJobAction(jobId, () => resumeGlueJobRequest(jobId)),
    [runJobAction]
  );
  const retryPaidJob = useCallback(
    (jobId: string) =>
      runJobAction(jobId, () => retryGlueJobRequest(jobId, crypto.randomUUID())),
    [runJobAction]
  );
  const redispatchJob = useCallback(
    (jobId: string) => runJobAction(jobId, () => redispatchGlueJobRequest(jobId)),
    [runJobAction]
  );

  const isGenerating = useCallback(
    (target: GlueTarget, fromItemId: string) =>
      pendingGenerates.has(glueTargetKey(target, fromItemId)),
    [pendingGenerates]
  );
  const isJobPending = useCallback(
    (jobId: string) => pendingJobs.has(jobId),
    [pendingJobs]
  );

  const activeCount = useMemo(
    () =>
      data === null
        ? 0
        : data.targets.reduce(
            (count, target) =>
              count + target.versions.filter((slot) => slot.active).length,
            0
          ),
    [data]
  );
  const readyCount = useMemo(
    () =>
      data === null
        ? 0
        : data.targets.reduce(
            (count, target) =>
              count + target.versions.filter((slot) => slot.take !== null).length,
            0
          ),
    [data]
  );
  const summary =
    data !== null && (activeCount > 0 || readyCount > 0)
      ? t("glue.slots.summary")
          .replace("{generating}", String(activeCount))
          .replace("{ready}", String(readyCount))
      : null;

  return {
    targets: data?.targets ?? [],
    quota: data?.quota ?? null,
    standardInFlight: data?.standardInFlight ?? null,
    loading,
    refreshing,
    error,
    failures,
    canRefresh: failures >= 3,
    activeCount,
    readyCount,
    summary,
    refresh,
    targetFor,
    historyStatusFor,
    generate,
    cancelJob,
    deleteVersion,
    finishJob,
    retryPaidJob,
    redispatchJob,
    isGenerating,
    isJobPending,
  };
}
