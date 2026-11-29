"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Clock,
  Loader2,
  Pause,
  Play,
  Trash2,
  Volume2,
} from "lucide-react";

import { cn } from "@/lib/utils";
import { glueAudioUrl } from "@/lib/audio/songset-audio";
import {
  fetchGlueQuote,
  type GlueApiError,
  type GlueJobStatus,
} from "@/lib/glue/client";
import { glueErrorMessageKey } from "@/lib/glue/errors";
import type { GlueBeats } from "@/lib/glue/descriptor";
import type { GlueMode, GlueQuota } from "@/lib/glue/quota";
import type { GlueQuoteFields } from "@/lib/glue/quote";
import type {
  GlueUnavailableReason,
  ResolvedGlueSlot,
  ResolvedGlueTargetSlots,
} from "@/lib/glue/resolve";
import { GLUE_BEAT_CHOICES } from "@/lib/glue/timing";
import { useLocale } from "@/hooks/useLocale";
import type { TranslationKey } from "@/lib/i18n/messages";

const VERSION_LIMIT = 3;
const QUOTE_DEBOUNCE_MS = 300;

export interface GlueGenerateArgs {
  beats: GlueBeats;
  mode: GlueMode;
  expectedDescriptorKey?: string;
}

export interface GlueVersionListProps {
  songsetId: string;
  target: ResolvedGlueTargetSlots;
  headingId: string;
  title: string;
  quota: GlueQuota | null;
  /** Known per-user active Standard count when the server reports the cap. */
  standardInFlight?: { used: number; limit: number } | null;
  /** Dirty drafts or a mutation in flight disable only generation. */
  generateDisabled?: boolean;
  generateDisabledReason?: string | null;
  /** Candidate audition through the host's contextual arrangement preview. */
  onPreview?: (takeId: string) => void;
  previewingTakeId?: string | null;
  previewLoading?: boolean;
  pendingGenerate?: boolean;
  pendingSelection?: boolean;
  historyStatus?: GlueJobStatus | null;
  onGenerate: (args: GlueGenerateArgs) => Promise<GlueApiError | null>;
  onUse: (takeId: string) => Promise<GlueApiError | null>;
  onTurnOff: () => Promise<GlueApiError | null>;
  onDelete: (jobId: string) => Promise<GlueApiError | null>;
  onCancel: (jobId: string) => Promise<GlueApiError | null>;
  onFinish: (jobId: string) => Promise<GlueApiError | null>;
  onRetryPaid: (jobId: string) => Promise<GlueApiError | null>;
  onRedispatch: (jobId: string) => Promise<GlueApiError | null>;
  isJobPending: (jobId: string) => boolean;
}

function phaseKey(phase: string): TranslationKey {
  if (phase === "dispatch-failed" || phase === "failed") return "glue.state.failed";
  return `glue.state.${phase}` as TranslationKey;
}

const UNAVAILABLE_REASON_KEYS: Record<GlueUnavailableReason, TranslationKey> = {
  "unsaved-draft": "glue.reason.unsavedDraft",
  "no-next": "glue.reason.noNext",
  "no-tempo": "glue.reason.noTempo",
  "no-analysis": "glue.reason.noAnalysis",
  "invalid-arrangement": "glue.reason.invalidArrangement",
  quota: "glue.reason.quota",
  "active-job": "glue.reason.activeJob",
};

function formatSeconds(value: number): string {
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(value);
}

function relativeTimeLabel(iso: string, locale: string): string {
  const seconds = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
  const formatter = new Intl.RelativeTimeFormat(locale === "zh-Hant" ? "zh-Hant" : "en", {
    numeric: "auto",
  });
  const magnitude = Math.abs(seconds);
  if (magnitude < 60) return formatter.format(seconds, "second");
  if (magnitude < 3600) return formatter.format(Math.round(seconds / 60), "minute");
  if (magnitude < 86400) return formatter.format(Math.round(seconds / 3600), "hour");
  return formatter.format(Math.round(seconds / 86400), "day");
}

function VersionCard({
  slot,
  title,
  locale,
  t,
  pending,
  previewing,
  previewLoading,
  onPreview,
  onDelete,
  onCancel,
  onFinish,
  onRetryPaid,
  onRedispatch,
  onTurnOff,
  onUse,
  pendingSelection,
  historyStatus,
  onActionError,
}: {
  slot: ResolvedGlueSlot;
  title: string;
  locale: string;
  t: (key: TranslationKey) => string;
  pending: boolean;
  previewing: boolean;
  previewLoading: boolean;
  onPreview?: (takeId: string) => void;
  onDelete: (jobId: string) => Promise<GlueApiError | null>;
  onCancel: (jobId: string) => Promise<GlueApiError | null>;
  onFinish: (jobId: string) => Promise<GlueApiError | null>;
  onRetryPaid: (jobId: string) => Promise<GlueApiError | null>;
  onRedispatch: (jobId: string) => Promise<GlueApiError | null>;
  onTurnOff: () => Promise<GlueApiError | null>;
  onUse: (takeId: string) => Promise<GlueApiError | null>;
  pendingSelection: boolean;
  historyStatus: GlueJobStatus | null;
  onActionError: (error: GlueApiError | null) => void;
}) {
  const take = slot.take;
  const inUse = slot.inUse;
  const stale = take?.stale === true;
  const label = `${t(slot.mode === "fast" ? "glue.mode.fast" : "glue.mode.standard")} · ${t(
    "glue.beatsOption"
  ).replace("{beats}", String(slot.beats))} · ${relativeTimeLabel(
    take?.createdAt ?? slot.createdAt,
    locale
  )}`;
  const actionDisabled = pending || pendingSelection;
  const run = async (action: () => Promise<GlueApiError | null>) => {
    onActionError(await action());
  };

  return (
    <li
      role="listitem"
      data-testid={`glue-version-${slot.jobId}`}
      data-phase={slot.phase}
      className={cn(
        "space-y-2 rounded-md border p-2",
        inUse ? "border-sky-600/60 bg-sky-500/5" : "border-border/70 bg-muted/20"
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-[11px] font-medium text-foreground">{label}</p>
          <p className="text-[11px] leading-relaxed text-muted-foreground" title={title}>
            {take !== null
              ? t("glue.slots.takeSeconds").replace("{seconds}", formatSeconds(take.seconds))
              : t(phaseKey(slot.phase))}
          </p>
        </div>
        {inUse && (
          <span
            data-testid="glue-version-in-use"
            className="shrink-0 rounded-full border border-sky-600/50 px-2 py-0.5 text-[10px] font-medium text-sky-700"
          >
            {t("glue.slots.inUse")}
          </span>
        )}
      </div>

      {slot.active && (
        <p
          className="font-mono text-[11px] tabular-nums text-muted-foreground"
          data-testid="glue-version-elapsed"
        >
          {t("glue.slots.elapsed").replace("{seconds}", String(slot.elapsedSeconds))}
        </p>
      )}

      {take !== null && stale && (
        <p className="text-[11px] leading-relaxed text-amber-700" data-testid="glue-version-stale">
          {t("glue.slots.staleExplain")}
        </p>
      )}

      {slot.phase === "failed" && slot.errorCode !== null && (
        <p className="flex items-start gap-1 text-[11px] leading-relaxed text-amber-700">
          <AlertTriangle className="mt-0.5 size-3 shrink-0" aria-hidden="true" />
          <span>{t(glueErrorMessageKey(slot.errorCode) as TranslationKey)}</span>
        </p>
      )}

      <div className="flex flex-wrap items-center gap-1.5">
        {slot.active && (
          <button
            type="button"
            data-testid="glue-version-cancel"
            disabled={actionDisabled}
            onClick={() => void run(() => onCancel(slot.jobId))}
            className="h-7 rounded-md border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            {t("glue.slots.cancel")}
          </button>
        )}

        {take !== null && !stale && onPreview && (
          <button
            type="button"
            data-testid="glue-version-preview"
            disabled={actionDisabled || previewLoading}
            onClick={() => onPreview(take.id)}
            className="flex h-7 items-center gap-1 rounded-md border border-border px-2 text-[11px] text-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            {previewLoading ? (
              <Loader2 className="size-3 animate-spin" />
            ) : previewing ? (
              <Pause className="size-3" />
            ) : (
              <Play className="size-3" />
            )}
            {t("glue.slots.preview")}
          </button>
        )}

        {take !== null && stale && <BareAudioButton takeId={take.id} t={t} />}

        {take !== null && !inUse && !stale && (
          <button
            type="button"
            data-testid="glue-version-use"
            disabled={actionDisabled}
            onClick={() => void run(() => onUse(take.id))}
            className="h-7 rounded-md border border-primary bg-primary/10 px-2 text-[11px] font-medium text-primary transition-colors hover:bg-primary/15 disabled:opacity-60"
          >
            {t("glue.slots.use")}
          </button>
        )}

        {take !== null && inUse && (
          <button
            type="button"
            data-testid="glue-version-turn-off"
            disabled={actionDisabled}
            onClick={() => void run(onTurnOff)}
            className="h-7 rounded-md border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            {t("glue.slots.turnOff")}
          </button>
        )}

        {take !== null && inUse && (
          <button
            type="button"
            data-testid="glue-version-delete"
            disabled
            aria-describedby={`glue-delete-hint-${slot.jobId}`}
            className="h-7 rounded-md border border-border px-2 text-[11px] text-muted-foreground opacity-60"
          >
            {t("glue.slots.delete")}
          </button>
        )}
        {take !== null && !inUse && (
          <button
            type="button"
            data-testid="glue-version-delete"
            disabled={actionDisabled}
            onClick={() => void run(() => onDelete(slot.jobId))}
            className="flex h-7 items-center gap-1 rounded-md border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            <Trash2 className="size-3" aria-hidden="true" />
            {t("glue.slots.delete")}
          </button>
        )}
        {take !== null && inUse && (
          <p
            id={`glue-delete-hint-${slot.jobId}`}
            className="w-full text-[11px] leading-relaxed text-muted-foreground"
          >
            {t("glue.slots.deleteInUse")}
          </p>
        )}

        {slot.phase === "cancelled" && (
          <button
            type="button"
            data-testid="glue-version-dismiss"
            disabled={actionDisabled}
            onClick={() => void run(() => onDelete(slot.jobId))}
            className="h-7 rounded-md border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            {t(slot.willPurge ? "glue.slots.delete" : "glue.slots.dismiss")}
          </button>
        )}

        {slot.phase === "dispatch-failed" && (
          <button
            type="button"
            data-testid="glue-version-redispatch"
            disabled={actionDisabled}
            onClick={() => void run(() => onRedispatch(slot.jobId))}
            className="h-7 rounded-md border border-border px-2 text-[11px] text-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            {t("glue.slots.retry")}
          </button>
        )}

        {slot.phase === "failed" && slot.take === null && historyStatus?.retryKind === "free" && (
          <button
            type="button"
            data-testid="glue-version-finish"
            disabled={actionDisabled}
            onClick={() => void run(() => onFinish(slot.jobId))}
            className="h-7 rounded-md border border-primary bg-primary/10 px-2 text-[11px] font-medium text-primary transition-colors hover:bg-primary/15 disabled:opacity-60"
          >
            {t("glue.slots.finish")}
          </button>
        )}

        {slot.phase === "failed" &&
          slot.take === null &&
          (historyStatus === null || historyStatus.retryKind !== "free") && (
            <button
              type="button"
              data-testid="glue-version-retry"
              disabled={actionDisabled}
              onClick={() => void run(() => onRetryPaid(slot.jobId))}
              className="h-7 rounded-md border border-primary bg-primary/10 px-2 text-[11px] font-medium text-primary transition-colors hover:bg-primary/15 disabled:opacity-60"
            >
              {t("glue.slots.retry")}
            </button>
          )}

        {slot.phase === "failed" && slot.take === null && (
          <button
            type="button"
            data-testid="glue-version-delete-history"
            disabled={actionDisabled}
            onClick={() => void run(() => onDelete(slot.jobId))}
            className="flex h-7 items-center gap-1 rounded-md border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            {slot.willPurge && <Trash2 className="size-3" aria-hidden="true" />}
            {t(slot.willPurge ? "glue.slots.delete" : "glue.slots.dismiss")}
          </button>
        )}
      </div>
    </li>
  );
}

function BareAudioButton({
  takeId,
  t,
}: {
  takeId: string;
  t: (key: TranslationKey) => string;
}) {
  const [playing, setPlaying] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  useEffect(
    () => () => {
      audioRef.current?.pause();
      audioRef.current = null;
    },
    []
  );
  const toggle = () => {
    if (audioRef.current !== null && !audioRef.current.paused) {
      audioRef.current.pause();
      audioRef.current.src = "";
      audioRef.current = null;
      setPlaying(false);
      return;
    }
    audioRef.current?.pause();
    const audio = new Audio(glueAudioUrl(takeId));
    audioRef.current = audio;
    audio.onended = () => {
      if (audioRef.current === audio) {
        audioRef.current = null;
        setPlaying(false);
      }
    };
    audio.onerror = () => {
      if (audioRef.current === audio) {
        audioRef.current = null;
        setPlaying(false);
      }
    };
    setPlaying(true);
    void audio.play().catch(() => {
      audioRef.current = null;
      setPlaying(false);
    });
  };
  return (
    <button
      type="button"
      data-testid="glue-version-listen"
      onClick={toggle}
      aria-label={playing ? t("glue.slots.listenPause") : t("glue.slots.listen")}
      className="flex h-7 items-center gap-1 rounded-md border border-border px-2 text-[11px] text-foreground transition-colors hover:bg-muted"
    >
      {playing ? <Pause className="size-3" /> : <Volume2 className="size-3" />}
      {playing ? t("glue.slots.listenPause") : t("glue.slots.listen")}
    </button>
  );
}

export function GlueVersionList({
  songsetId,
  target,
  headingId,
  title,
  quota,
  standardInFlight = null,
  generateDisabled = false,
  generateDisabledReason = null,
  onPreview,
  previewingTakeId = null,
  previewLoading = false,
  pendingGenerate = false,
  pendingSelection = false,
  historyStatus = null,
  onGenerate,
  onUse,
  onTurnOff,
  onDelete,
  onCancel,
  onFinish,
  onRetryPaid,
  onRedispatch,
  isJobPending,
}: GlueVersionListProps) {
  const { t, locale } = useLocale();
  const [beats, setBeats] = useState<GlueBeats>(4);
  const [quote, setQuote] = useState<{ key: string; quote: GlueQuoteFields } | null>(null);
  const [quoteError, setQuoteError] = useState(false);
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [actionError, setActionError] = useState<GlueApiError | null>(null);

  const quoteKey = `${target.target}:${target.fromItemId}:${beats}`;
  const quotaKey = `${quota?.fast.remaining ?? ""}:${quota?.standard.remaining ?? ""}`;

  useEffect(() => {
    if (generateDisabled) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | null = setTimeout(() => {
      timer = null;
      setQuoteLoading(true);
      void fetchGlueQuote(
        songsetId,
        { target: target.target, fromItemId: target.fromItemId, beats },
        controller.signal
      ).then((result) => {
        if (controller.signal.aborted) return;
        setQuoteLoading(false);
        if (result.ok) {
          setQuote({ key: quoteKey, quote: result.data });
          setQuoteError(false);
        } else {
          setQuote(null);
          setQuoteError(true);
        }
      });
    }, QUOTE_DEBOUNCE_MS);
    return () => {
      controller.abort();
      if (timer !== null) clearTimeout(timer);
    };
    // quotaKey intentionally refreshes the quote after consumption.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [songsetId, target.target, target.fromItemId, beats, generateDisabled, quotaKey]);

  const currentQuote = quote?.key === quoteKey ? quote.quote : null;
  const standardUsed = standardInFlight?.used ?? null;
  const standardLimit = standardInFlight?.limit ?? null;
  const standardBusy =
    standardUsed !== null && standardLimit !== null && standardUsed >= standardLimit;
  const versionsFull = target.versions.length >= VERSION_LIMIT;
  const generateRegionDisabled = pendingGenerate || generateDisabled || versionsFull;
  const unavailableReason = target.unavailableReason;

  const useTake = useCallback(
    async (takeId: string) => {
      setActionError(null);
      return onUse(takeId);
    },
    [onUse]
  );
  const turnOff = useCallback(async () => {
    setActionError(null);
    return onTurnOff();
  }, [onTurnOff]);

  const fastReason = currentQuote?.fast.reason ?? null;
  const standardReason = currentQuote?.standard.reason ?? null;

  return (
    <section
      aria-labelledby={headingId}
      className="space-y-2 border-t border-border/60 pt-3"
      data-testid={`glue-version-list-${target.target}`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <h4 id={headingId} className="text-xs font-semibold">
            {title}
          </h4>
          <p className="text-[11px] text-muted-foreground" data-testid="glue-versions-used">
            {t("glue.slots.used")
              .replace("{count}", String(target.versions.length))
              .replace("{limit}", String(VERSION_LIMIT))}
          </p>
        </div>
        {target.inUseTakeId !== null && (
          <button
            type="button"
            data-testid="glue-versions-turn-off"
            disabled={pendingSelection}
            onClick={() => void turnOff()}
            className="h-6 shrink-0 rounded-md border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            {t("glue.slots.turnOff")}
          </button>
        )}
      </div>

      {target.versions.length > 0 ? (
        <ul role="list" className="space-y-1.5">
          {[...target.versions]
            .sort((a, b) => Number(b.inUse) - Number(a.inUse))
            .map((slot) => (
            <VersionCard
              key={slot.jobId}
              slot={slot}
              title={title}
              locale={locale}
              t={t}
              pending={isJobPending(slot.jobId)}
              previewing={previewingTakeId !== null && previewingTakeId === slot.take?.id}
              previewLoading={previewLoading && previewingTakeId === slot.take?.id}
              onPreview={onPreview}
              onDelete={onDelete}
              onCancel={onCancel}
              onFinish={onFinish}
              onRetryPaid={onRetryPaid}
              onRedispatch={onRedispatch}
              onTurnOff={turnOff}
              onUse={useTake}
              pendingSelection={pendingSelection}
              historyStatus={historyStatus}
              onActionError={setActionError}
            />
          ))}
        </ul>
      ) : (
        <p className="text-[11px] leading-relaxed text-muted-foreground">
          {t("glue.slots.noneYet")}
        </p>
      )}

      {target.history !== null && (
        <div className="space-y-1 border-t border-border/40 pt-2">
          <ul role="list">
            <VersionCard
              slot={target.history}
              title={title}
              locale={locale}
              t={t}
              pending={isJobPending(target.history.jobId)}
              previewing={false}
              previewLoading={false}
              onDelete={onDelete}
              onCancel={onCancel}
              onFinish={onFinish}
              onRetryPaid={onRetryPaid}
              onRedispatch={onRedispatch}
              onTurnOff={turnOff}
              onUse={useTake}
              pendingSelection={pendingSelection}
              historyStatus={historyStatus}
              onActionError={setActionError}
            />
          </ul>
        </div>
      )}

      <div className="space-y-2 border-t border-border/40 pt-2" data-testid="glue-generate-region">
        {unavailableReason !== null ? (
          <p className="text-[11px] leading-relaxed text-amber-600" data-testid="glue-generate-reason">
            {t(UNAVAILABLE_REASON_KEYS[unavailableReason])}
          </p>
        ) : (
          <>
            <div
              role="radiogroup"
              aria-label={t("glue.beatsLabel")}
              className="flex items-center gap-1"
            >
              {GLUE_BEAT_CHOICES.map((choice) => (
                <button
                  key={choice}
                  type="button"
                  role="radio"
                  aria-checked={beats === choice}
                  data-testid={`glue-beats-${choice}`}
                  disabled={generateRegionDisabled}
                  onClick={() => setBeats(choice)}
                  className={cn(
                    "h-7 flex-1 rounded-md border text-[11px] tabular-nums transition-colors disabled:opacity-60",
                    beats === choice
                      ? "border-primary bg-primary/10 text-primary"
                      : "border-border text-muted-foreground hover:bg-muted"
                  )}
                >
                  {t("glue.beatsOption").replace("{beats}", String(choice))}
                </button>
              ))}
            </div>

            <p className="text-[11px] leading-relaxed text-muted-foreground" data-testid="glue-quote-seconds">
              {currentQuote !== null
                ? t("glue.slots.quoteSeconds").replace(
                    "{seconds}",
                    formatSeconds(currentQuote.seconds)
                  )
                : quoteError
                  ? t("glue.slots.quoteUnavailable")
                  : quoteLoading
                    ? t("glue.slots.quoteLoading")
                    : t("glue.slots.quotePending")}
            </p>

            <div className="space-y-1.5">
              <button
                type="button"
                data-testid="glue-generate-fast"
                disabled={
                  generateRegionDisabled || currentQuote === null || !currentQuote.fast.available
                }
                onClick={() =>
                  void onGenerate({
                    beats,
                    mode: "fast",
                    ...(currentQuote?.descriptorKey
                      ? { expectedDescriptorKey: currentQuote.descriptorKey }
                      : {}),
                  }).then(setActionError)
                }
                className="w-full rounded-md border border-border p-2 text-left transition-colors hover:bg-muted disabled:opacity-60"
              >
                <span className="block text-[11px] font-medium text-foreground">
                  {t("glue.slots.generateFast")}
                </span>
                <span className="block text-[10px] text-muted-foreground">
                  {currentQuote !== null
                    ? t("glue.slots.fastRemaining")
                        .replace("{remaining}", String(currentQuote.fast.remaining))
                        .replace("{limit}", String(currentQuote.fast.limit))
                    : t("glue.slots.fastLimit")}
                </span>
              </button>
              {fastReason !== null && (
                <p className="text-[11px] leading-relaxed text-amber-600" data-testid="glue-fast-reason">
                  {t(
                    fastReason === "quota"
                      ? "glue.slots.fastQuota"
                      : fastReason === "recording-blocked"
                        ? "glue.reason.copyright"
                        : "glue.slots.fastUnavailable"
                  )}
                </p>
              )}

              <button
                type="button"
                data-testid="glue-generate-standard"
                disabled={
                  generateRegionDisabled ||
                  currentQuote === null ||
                  !currentQuote.standard.available ||
                  standardBusy
                }
                onClick={() =>
                  void onGenerate({
                    beats,
                    mode: "standard",
                    ...(currentQuote?.descriptorKey
                      ? { expectedDescriptorKey: currentQuote.descriptorKey }
                      : {}),
                  }).then(setActionError)
                }
                className="w-full rounded-md border border-primary/60 bg-primary/5 p-2 text-left transition-colors hover:bg-primary/10 disabled:opacity-60"
              >
                <span className="block text-[11px] font-medium text-foreground">
                  {t("glue.slots.generateStandard")}
                </span>
                <span className="block text-[10px] text-muted-foreground">
                  {standardBusy
                    ? t("glue.slots.standardBusy")
                        .replace("{used}", String(standardUsed))
                        .replace("{limit}", String(standardLimit))
                    : currentQuote !== null
                      ? t("glue.slots.standardRemaining")
                          .replace("{remaining}", String(currentQuote.standard.remaining))
                          .replace("{limit}", String(currentQuote.standard.limit))
                      : t("glue.slots.standardLimit")}
                </span>
              </button>
              {standardReason !== null && !standardBusy && (
                <p
                  className="text-[11px] leading-relaxed text-amber-600"
                  data-testid="glue-standard-reason"
                >
                  {t(
                    standardReason === "quota"
                      ? "glue.error.dailyLimit"
                      : "glue.slots.standardUnavailable"
                  )}
                </p>
              )}
              <p className="text-[10px] leading-relaxed text-muted-foreground">
                {t("glue.slots.modeCopy")}
              </p>
            </div>

            {(versionsFull || generateDisabledReason !== null) && (
              <p className="text-[11px] leading-relaxed text-amber-600" data-testid="glue-generate-blocked">
                {versionsFull ? t("glue.slots.full") : generateDisabledReason}
              </p>
            )}
          </>
        )}
        <p className="flex items-start gap-1 text-[11px] leading-relaxed text-muted-foreground">
          <Clock className="mt-0.5 size-3 shrink-0" aria-hidden="true" />
          <span>{t("glue.slots.leavePage")}</span>
        </p>
      </div>

      {actionError !== null && (
        <p role="alert" className="text-[11px] leading-relaxed text-destructive" data-testid="glue-action-error">
          {t(glueErrorMessageKey(actionError.code) as TranslationKey)}
        </p>
      )}
    </section>
  );
}
