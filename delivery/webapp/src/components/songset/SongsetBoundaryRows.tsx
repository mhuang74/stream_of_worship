"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { useAudioPlayerContext } from "@/contexts/AudioPlayerContext";
import { useSongsetListen } from "@/contexts/SongsetListenContext";
import { useGlueJob } from "@/hooks/useGlueJob";
import { useLocale } from "@/hooks/useLocale";
import { buildArrangementTimeline } from "@/lib/arrangements";
import { unlockAudioContext } from "@/lib/audio/audio-context";
import { createSongsetAudioSession, type SongsetAudioSession } from "@/lib/audio/songset-audio";
import {
  cancelGlueJobRequest, createGlueJobRequest, fetchActiveGlueJobs,
  redispatchGlueJobRequest, resumeGlueJobRequest, retryGlueProcessingRequest,
  type GlueTakeMode,
} from "@/lib/glue/client";
import { songsetBoundaries, songsetBoundaryRowId, type BoundarySettings, type SongsetBoundary } from "@/lib/glue/boundary-types";
import type { GlueBeats } from "@/lib/glue/descriptor";
import type { GlueQuoteFields } from "@/lib/glue/quote";
import type { ResolvedSongsetBoundary } from "@/lib/glue/resolve";
import { GLUE_BEAT_CHOICES } from "@/lib/glue/timing";
import { glueTakeVersionLabel } from "@/lib/glue/version-label";
import type { TranslationKey } from "@/lib/i18n/messages";
import type { SongListItem } from "./SongList";

export interface SongsetBoundaryRowsProps {
  songsetId: string;
  boundaries: ResolvedSongsetBoundary[];
  disabled: boolean;
  onSave: (target: SongsetBoundary, patch: Partial<BoundarySettings>) => Promise<void>;
  onRefresh: () => Promise<void>;
}

export function SongsetBoundaryRows({ boundaries, items, children, ...props }: SongsetBoundaryRowsProps & {
  items: readonly SongListItem[];
  children: (rows: Partial<Record<SongsetBoundary, ReactNode>>) => ReactNode;
}) {
  const player = useAudioPlayerContext();
  const listen = useSongsetListen();
  const previewRef = useRef<{ session: SongsetAudioSession; takeId: string; itemId: string } | null>(null);
  const [previewTarget, setPreviewTarget] = useState<SongsetBoundary | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const edges = { intro: items[0], outro: items.at(-1) };
  const visible = boundaries.filter(({ eligible, target, fromItemId }) =>
    eligible && edges[target]?.id === fromItemId && edges[target]?.arrangementSteps != null
  );

  const stopPreview = useCallback(() => {
    previewRef.current?.session.destroy();
    previewRef.current = null;
    setPreviewTarget(null);
  }, []);
  useEffect(() => () => { previewRef.current?.session.destroy(); }, []);
  const playingBoundary = visible.find((boundary) => boundary.target === previewTarget);
  const playingItemId = playingBoundary?.fromItemId;
  const playingTakeId = playingBoundary?.selectedTake?.id;
  useEffect(() => {
    const preview = previewRef.current;
    if (preview && (preview.itemId !== playingItemId || preview.takeId !== playingTakeId)) {
      stopPreview();
    }
  }, [playingItemId, playingTakeId, stopPreview]);
  useEffect(() => {
    if (!listen.request || !previewRef.current) return;
    // A new Listen session owns the transport.
    stopPreview();
  }, [listen.request, stopPreview]);

  function preview(boundary: ResolvedSongsetBoundary) {
    const { target, selectedTake, previewBarSeconds, fromItemId } = boundary;
    const item = edges[target];
    if (!selectedTake || !item || item.id !== fromItemId || !previewBarSeconds) return;
    stopPreview();
    if (previewTarget === target) return;
    unlockAudioContext();
    listen.close();
    player.stop();
    setPreviewError(null);
    const sources = [{
      itemId: item.id,
      recordingHashPrefix: item.recording?.hashPrefix || null,
      arrangementSteps: item.arrangementSteps,
      recordingDurationSeconds: item.recording?.durationSeconds,
      recordingSections: item.recording?.sections,
      recordingBeats: item.recording?.beats,
      tempoBpm: item.recording?.tempoBpm,
      [target]: selectedTake,
    }];
    const timeline = buildArrangementTimeline(sources);
    const song = timeline.items[0];
    const bar = Math.min(previewBarSeconds, song.durationSeconds);
    const start = target === "intro" ? 0 : song.startSeconds + song.durationSeconds - bar;
    const end = target === "intro" ? song.startSeconds + bar : timeline.totalSeconds;
    const reportFailure = () => {
      if (previewRef.current?.session !== session) return;
      stopPreview();
      setPreviewError(`${target}:${fromItemId}`);
    };
    const session = createSongsetAudioSession(sources, {
      endAtSeconds: end,
      onGlueFailure: reportFailure,
    });
    previewRef.current = { session, takeId: selectedTake.id, itemId: fromItemId };
    setPreviewTarget(target);
    session.onStateChange(() => {
      if (previewRef.current?.session === session && session.getTimelinePositionSeconds() >= end) {
        stopPreview();
      }
    });
    void session.startAtSeconds(start).catch(reportFailure);
  }

  const rows: Partial<Record<SongsetBoundary, ReactNode>> = {};
  for (const target of songsetBoundaries) {
    const boundary = visible.find((candidate) => candidate.target === target);
    if (!boundary) continue;
    const rowKey = `${target}:${boundary.fromItemId}`;
    rows[target] = (
      <BoundaryRow key={rowKey} {...props} boundary={boundary}
        onPreview={() => preview(boundary)}
        previewing={previewTarget === target}
        previewFailed={previewError === rowKey}
        onStopPreview={stopPreview}
      />
    );
  }
  return children(rows);
}

function BoundaryRow({
  boundary, songsetId, disabled, onSave, onRefresh, onPreview, previewing,
  previewFailed, onStopPreview,
}: Omit<SongsetBoundaryRowsProps, "boundaries"> & {
  boundary: ResolvedSongsetBoundary;
  onPreview: () => void;
  previewing: boolean;
  previewFailed: boolean;
  onStopPreview: () => void;
}) {
  const { t } = useLocale();
  const { target, glueEnabled, descriptorKey } = boundary;
  const label = t(`glue.boundary.${target}`);
  const rowId = songsetBoundaryRowId(target);
  const controlId = `${rowId}-enabled`;
  const [jobId, setJobId] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<TranslationKey | null>(null);
  const [confirmation, setConfirmation] = useState<{
    quote: GlueQuoteFields; takeMode: GlueTakeMode; requestId: string; beats: GlueBeats;
  } | null>(null);
  const watching = jobId ?? boundary.activeJob?.id ?? null;
  const job = useGlueJob({ jobId: watching, songsetId, fromItemId: boundary.fromItemId || target, target });
  const status = job.status?.id === watching ? job.status : null;
  const currentStatus = status?.descriptorKey === descriptorKey ? status : null;
  const active = status?.active ?? Boolean(watching && (!job.terminal || boundary.activeJob));
  const settledRef = useRef<string | null>(null);
  useEffect(() => {
    if (watching || !glueEnabled) return;
    let cancelled = false;
    void fetchActiveGlueJobs(songsetId).then((result) => {
      if (cancelled || !result.ok) return;
      const latest = result.data.latestByBoundary?.[target];
      if (latest && (latest.active || (latest.descriptorKey === descriptorKey &&
          ["failed", "dispatch-failed"].includes(latest.phase)))) {
        setJobId(latest.id);
      }
    });
    return () => { cancelled = true; };
  }, [watching, glueEnabled, songsetId, target, descriptorKey]);
  useEffect(() => {
    if (!job.terminal || !status) return;
    const key = `${status.id}:${status.attemptId}:${status.phase}`;
    if (settledRef.current === key) return;
    settledRef.current = key;
    void onRefresh();
  }, [job.terminal, status, onRefresh]);

  async function save(patch: Partial<BoundarySettings>) {
    setError(null);
    setPending(true);
    onStopPreview();
    try {
      await onSave(target, patch);
    } catch {
      setError("glue.error.save");
    } finally {
      setPending(false);
    }
  }

  async function quoteGeneration() {
    setError(null);
    setPending(true);
    const takeMode = boundary.selectedTake || boundary.staleTake || boundary.availableTakes.length
      ? "new-take" : "initial";
    try {
      const response = await fetch(
        `/api/songsets/${encodeURIComponent(songsetId)}/glue-quote?${new URLSearchParams({
          target, fromItemId: boundary.fromItemId, takeMode,
        })}`, { cache: "no-store", signal: AbortSignal.timeout(30_000) }
      );
      if (!response.ok) throw new Error("Quote unavailable");
      const quote = await response.json() as GlueQuoteFields;
      setConfirmation({ quote, takeMode, requestId: crypto.randomUUID(), beats: boundary.glueBeats });
    } catch {
      setError("glue.error.quote");
    } finally {
      setPending(false);
    }
  }

  async function generate() {
    if (!confirmation) return;
    const { quote, takeMode, requestId } = confirmation;
    setPending(true);
    setError(null);
    try {
      const result = await createGlueJobRequest(songsetId, {
        target, takeMode, clientRequestId: requestId, fromItemId: quote.fromItemId,
        expectedFromUpdatedAt: quote.expectedFromUpdatedAt,
        expectedToUpdatedAt: quote.expectedToUpdatedAt,
        expectedDescriptorKey: quote.descriptorKey,
      });
      if (!result.ok) {
        if (result.error.jobId) setJobId(result.error.jobId);
        setError(result.error.code === "GLUE_STALE_SNAPSHOT"
          ? "glue.error.staleSnapshot" : "glue.error.unknown");
      } else if (result.data.status === "ready") {
        await onRefresh();
      } else {
        setJobId(result.data.jobId);
      }
    } finally {
      setPending(false);
      setConfirmation(null);
    }
  }

  async function recover(cancel = false) {
    if (!watching) return;
    setPending(true);
    setError(null);
    try {
      const action = cancel ? cancelGlueJobRequest
        : status?.phase === "dispatch-failed" ? redispatchGlueJobRequest
        : status?.providerContacted && status.errorCode === "GLUE_RETRY_PROCESSING_FREE"
          ? retryGlueProcessingRequest : resumeGlueJobRequest;
      const result = await action(watching);
      if (result.ok) {
        await job.refresh();
        if (!cancel) job.restart();
        await onRefresh();
      } else {
        setError("glue.error.unknown");
      }
    } finally {
      setPending(false);
    }
  }

  const locked = disabled || pending;
  const phase = active ? status?.phase ?? boundary.activeJob?.phase ?? "queued"
    : currentStatus?.phase === "dispatch-failed" ? "failed" : boundary.state;
  const showStatus = boundary.unavailableReason === "no-tempo" || active || phase === "stale" || phase === "failed";
  const canCancel = active && status && !status.providerContacted;
  const showRetry = !active && (currentStatus?.phase === "dispatch-failed" || currentStatus?.retryKind === "free");
  const quota = confirmation?.quote;
  return (
    <Card id={rowId} role="listitem" data-testid={rowId}
      className="scroll-mt-24 border-border/50 transition-colors hover:border-border">
      <CardContent className="space-y-2 p-3">
        <div className="flex flex-col gap-2 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex shrink-0 items-center gap-3">
            <Switch id={controlId} checked={glueEnabled} disabled={locked}
              onCheckedChange={(enabled) => void save({ enabled })} />
            <label className="text-sm font-medium" htmlFor={controlId}>{label}</label>
          </div>
          {glueEnabled && (
            <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 lg:flex-nowrap">
              <div className="flex items-center gap-2 whitespace-nowrap">
                <label className="text-xs" htmlFor={`${rowId}-beats`}>{t("glue.beatsLabel")}</label>
                <select id={`${rowId}-beats`} value={boundary.glueBeats} disabled={locked}
                  className="h-8 rounded-md border bg-background px-2 text-xs disabled:opacity-50"
                  onChange={(event) => void save({ beats: Number(event.target.value) as GlueBeats })}>
                  {GLUE_BEAT_CHOICES.map((beats) => <option key={beats} value={beats}>
                    {t("glue.beatsOption").replace("{beats}", String(beats))}
                  </option>)}
                </select>
              </div>
              <div className="flex min-w-0 items-center gap-2 whitespace-nowrap">
                <label className="text-xs" htmlFor={`${rowId}-history`}>{t("glue.takes.label")}</label>
                <select id={`${rowId}-history`}
                  className="h-8 min-w-0 rounded-md border bg-background px-2 text-xs disabled:opacity-50"
                  value={boundary.selectedTake?.id ?? ""}
                  disabled={locked || boundary.availableTakes.length === 0}
                  onChange={(event) => void save({ takeId: event.target.value })}>
                  <option value="" disabled>{t("glue.boundary.restore")}</option>
                  {boundary.availableTakes.map((take) => <option key={take.id} value={take.id}>
                    {glueTakeVersionLabel(t, take)}
                  </option>)}
                </select>
              </div>
              <div className="flex shrink-0 gap-2">
                <Button type="button" size="sm" variant="outline" onClick={onPreview}
                  disabled={locked || !boundary.selectedTake}>
                  {t(previewing ? "glue.boundary.stop" : "glue.boundary.preview")}
                </Button>
                <Button type="button" size="sm" onClick={() => void quoteGeneration()}
                  disabled={locked || active || !descriptorKey || boundary.unavailableReason === "active-job"}>
                  {t("glue.boundary.generate")}
                </Button>
              </div>
            </div>
          )}
        </div>
        {glueEnabled && (showStatus || canCancel || showRetry) && (
          <div className="flex flex-wrap items-center gap-2">
            {showStatus && (
              <p className="text-sm text-muted-foreground" aria-live="polite">
                {boundary.unavailableReason === "no-tempo" ? t("glue.boundary.tempo")
                  : phase === "stale" ? t("glue.reason.stale")
                  : t(`glue.state.${phase}` as TranslationKey)}
              </p>
            )}
            {canCancel && (
              <Button type="button" size="sm" variant="outline" onClick={() => void recover(true)} disabled={locked}>
                {t("glue.boundary.cancel")}
              </Button>
            )}
            {showRetry && (
              <Button type="button" size="sm" variant="outline" onClick={() => void recover()} disabled={locked}>
                {t("glue.boundary.retry")}
              </Button>
            )}
          </div>
        )}
        {(error || previewFailed) && (
          <p className="text-sm text-destructive" role="alert">{t(error ?? "glue.boundary.previewFailed")}</p>
        )}
      </CardContent>
      <AlertDialog open={confirmation !== null} onOpenChange={(open) => { if (!open && !pending) setConfirmation(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{label}</AlertDialogTitle>
            <AlertDialogDescription>
              {confirmation && t("glue.boundary.confirm").replace("{beats}", String(confirmation.beats))}
              {quota && quota.quotaLimit !== null && (
                <span className="mt-2 block">{t("glue.remaining")
                  .replace("{remaining}", String(quota.quotaRemaining))
                  .replace("{limit}", String(quota.quotaLimit))}</span>
              )}
              {quota?.blockedSides[0] && (
                <span className="mt-2 block">{t(quota.blockedSides[0].code === "GLUE_EXCERPT_TOO_SHORT"
                  ? "glue.reason.tooShort" : "glue.reason.copyright")}</span>
              )}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("glue.confirm.dismiss")}</AlertDialogCancel>
            <AlertDialogAction disabled={pending || !quota || quota.quotaRemaining <= 0 || quota.blockedSides.length > 0}
              onClick={(event) => { event.preventDefault(); void generate(); }}>
              {t("glue.confirm.confirm")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  );
}
