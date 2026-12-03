"use client";

import { crossfadeLength, type EdgeCrossfadeEdit, type EdgeCrossfades, type EdgeLocation } from "@/lib/glue/edge-crossfade";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  Info,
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

import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

function Help({ label, children }: { label: string; children: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        type="button"
        openOnHover
        aria-label={label}
        onFocus={(event) => {
          if (event.currentTarget.matches(":focus-visible")) setOpen(true);
        }}
        className="inline-flex size-7 items-center justify-center rounded text-muted-foreground hover:bg-muted"
      >
        <Info className="size-3.5" aria-hidden="true" />
      </PopoverTrigger>
      <PopoverContent className="max-w-64 px-3 py-2 text-xs" initialFocus={false}>
        {children}
      </PopoverContent>
    </Popover>
  );
}

const VERSION_LIMIT = 3;
const QUOTE_DEBOUNCE_MS = 300;

export interface GlueGenerateArgs {
  beats: GlueBeats;
  mode: GlueMode;
  expectedDescriptorKey?: string;
}

export interface EdgeCrossfadeControls {
  settings: EdgeCrossfades;
  onSave: (edit: EdgeCrossfadeEdit) => Promise<void>;
  disabled?: boolean;
}

export interface GlueVersionListProps {
  songsetId: string;
  target: ResolvedGlueTargetSlots;
  headingId: string;
  title: string;
  reveal?: boolean | number;
  arrangementActionsDisabled?: boolean;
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
  edgeCrossfade?: EdgeCrossfadeControls;
  pendingGenerate?: boolean;
  pendingSelection?: boolean;
  /** Boundary identity changed; versions are being re-read for the saved order. */
  refreshPending?: boolean;
  /** The last version read during refreshPending failed. */
  refreshFailed?: boolean;
  onRefresh?: () => void;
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
  refreshPending,
  historyStatus,
  onActionError,
  arrangementActionsDisabled,
  onConfirmDelete,
}: {
  slot: ResolvedGlueSlot;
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
  refreshPending: boolean;
  historyStatus: GlueJobStatus | null;
  arrangementActionsDisabled: boolean;
  onConfirmDelete: (jobId: string, label: string) => void;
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
  const actionDisabled = pending || pendingSelection || refreshPending;
  const run = async (action: () => Promise<GlueApiError | null>) => {
    onActionError(await action());
  };

  return (
    <li
      role="listitem"
      data-testid={`glue-version-${slot.jobId}`}
      data-phase={slot.phase}
      className={cn(
        "flex flex-wrap items-center justify-between gap-x-3 gap-y-1 rounded-md border px-2 py-1",
        inUse ? "border-sky-600/60 bg-sky-500/5" : "border-border/70 bg-muted/20"
      )}
    >
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <span className="font-medium">{label}</span>
        {!take && <span className="text-muted-foreground">{t(phaseKey(slot.phase))}</span>}
        {inUse && <span data-testid="glue-version-in-use" className="text-sky-700">{t("glue.slots.inUse")}</span>}
        {stale && (
          <span data-testid="glue-version-stale">
            <Help label={t("glue.slots.stale")}>{t("glue.slots.staleExplain")}</Help>
          </span>
        )}
      </div>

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
            disabled={actionDisabled || arrangementActionsDisabled || previewLoading}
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

        {take !== null && stale && <BareAudioButton takeId={take.id} t={t} disabled={refreshPending} />}

        {take !== null && !inUse && !stale && (
          <button
            type="button"
            data-testid="glue-version-use"
            disabled={actionDisabled || arrangementActionsDisabled}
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
            onClick={() => onConfirmDelete(slot.jobId, label)}
            className="flex h-7 items-center gap-1 rounded-md border border-border px-2 text-[11px] text-muted-foreground transition-colors hover:bg-muted disabled:opacity-60"
          >
            <Trash2 className="size-3" aria-hidden="true" />
            {t("glue.slots.delete")}
          </button>
        )}
        {take !== null && inUse && (
          <Help label={t("glue.slots.deleteInUse")}>{t("glue.slots.deleteInUse")}</Help>
        )}

        {slot.phase === "cancelled" && (
          <button
            type="button"
            data-testid="glue-version-dismiss"
            disabled={actionDisabled}
            onClick={() => slot.willPurge
              ? onConfirmDelete(slot.jobId, label)
              : void run(() => onDelete(slot.jobId))}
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
            onClick={() => slot.willPurge
              ? onConfirmDelete(slot.jobId, label)
              : void run(() => onDelete(slot.jobId))}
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
  disabled = false,
}: {
  takeId: string;
  t: (key: TranslationKey) => string;
  disabled?: boolean;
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
      disabled={disabled}
      aria-label={playing ? t("glue.slots.listenPause") : t("glue.slots.listen")}
      className="flex h-7 items-center gap-1 rounded-md border border-border px-2 text-[11px] text-foreground transition-colors hover:bg-muted disabled:opacity-60"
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
  reveal = false,
  arrangementActionsDisabled = false,
  quota,
  standardInFlight = null,
  generateDisabled = false,
  generateDisabledReason = null,
  onPreview,
  previewingTakeId = null,
  previewLoading = false,
  edgeCrossfade,
  pendingGenerate = false,
  pendingSelection = false,
  refreshPending = false,
  refreshFailed = false,
  onRefresh,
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
  const [beats, setBeats] = useState<GlueBeats>(8);
  const [open, setExpanded] = useState(false);
  const [dismissedReveal, setDismissedReveal] = useState<boolean | number>(false);
  const expanded = open || Boolean(reveal && reveal !== dismissedReveal);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const contentId = useId();
  const [confirmation, setConfirmation] = useState<
    { kind: "generate"; args: GlueGenerateArgs } | { kind: "delete"; jobId: string; label: string } | null
  >(null);
  const submitting = useRef(false);

  useEffect(() => {
    if (!reveal) return;
    toggleRef.current?.focus({ preventScroll: true });
    toggleRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [reveal]);
  const [quote, setQuote] = useState<{ key: string; quote: GlueQuoteFields } | null>(null);
  const [quoteError, setQuoteError] = useState(false);
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [actionError, setActionError] = useState<GlueApiError | null>(null);

  const quoteKey = `${target.target}:${target.fromItemId}:${beats}`;
  const quotaKey = `${quota?.fast.remaining ?? ""}:${quota?.standard.remaining ?? ""}`;

  useEffect(() => {
    if (!expanded || generateDisabled || refreshPending) return;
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
  }, [songsetId, target.target, target.fromItemId, beats, expanded, generateDisabled, quotaKey, refreshPending]);

  const currentQuote = quote?.key === quoteKey ? quote.quote : null;
  const standardUsed = standardInFlight?.used ?? null;
  const standardLimit = standardInFlight?.limit ?? null;
  const standardBusy =
    standardUsed !== null && standardLimit !== null && standardUsed >= standardLimit;
  const versionsFull = target.versions.length >= VERSION_LIMIT;
  const generateRegionDisabled = pendingGenerate || generateDisabled || versionsFull || refreshPending;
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

  const locations: EdgeLocation[] = target.target === "intro"
    ? [{ target: "intro", side: "exit" }]
    : target.target === "outro"
      ? [{ target: "outro", side: "entrance" }]
      : [
          { target: "junction", itemId: target.fromItemId, side: "entrance" },
          { target: "junction", itemId: target.fromItemId, side: "exit" },
        ];
  const selected = target.versions.find((version) => version.inUse);
  const count = t("glue.slots.used")
    .replace("{count}", String(target.versions.length))
    .replace("{limit}", String(VERSION_LIMIT));
  const generateLabel = (mode: GlueMode) =>
    t(mode === "fast" ? "glue.slots.generateFast" : "glue.slots.generateStandard");
  const generateBlocked = (mode: GlueMode) =>
    generateRegionDisabled || !currentQuote?.[mode].available ||
    (mode === "standard" && standardBusy);
  const askToGenerate = (mode: GlueMode) => {
    if (generateBlocked(mode) || !currentQuote) return;
    setConfirmation({ kind: "generate", args: { beats, mode, expectedDescriptorKey: currentQuote.descriptorKey } });
  };
  const confirmDelete = (jobId: string, label: string) => {
    setConfirmation({ kind: "delete", jobId, label });
  };
  const confirmedVersion = confirmation?.kind === "delete"
    ? [...target.versions, target.history].find((version) => version?.jobId === confirmation.jobId)
    : null;
  const confirmationBlocked = confirmation?.kind === "generate"
    ? generateBlocked(confirmation.args.mode) || currentQuote?.descriptorKey !== confirmation.args.expectedDescriptorKey
    : !confirmedVersion || confirmedVersion.inUse || confirmedVersion.active ||
      pendingSelection || refreshPending || isJobPending(confirmedVersion.jobId);
  const submitConfirmation = async () => {
    if (submitting.current || !confirmation || confirmationBlocked) return;
    submitting.current = true;
    setConfirmation(null);
    setActionError(null);
    try {
      const error = confirmation.kind === "generate"
        ? await onGenerate(confirmation.args)
        : await onDelete(confirmation.jobId);
      setActionError(error);
    } finally {
      submitting.current = false;
    }
  };

  return (
    <section aria-labelledby={headingId} data-testid={`glue-version-list-${target.target}`}>
      <h4 id={headingId} className="flex items-center gap-2">
        <button
          ref={toggleRef}
          type="button"
          aria-expanded={expanded}
          aria-controls={contentId}
          data-testid={`glue-toggle-${target.target}`}
          onClick={() => {
            setDismissedReveal(reveal);
            setExpanded(!expanded);
          }}
          className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 rounded px-1 py-1 text-left text-xs hover:bg-muted"
        >
          <ChevronDown className={cn("size-4 shrink-0", !expanded && "-rotate-90")} aria-hidden="true" />
          <span className="font-semibold">{title}</span>
          {selected && (
            <span className="text-muted-foreground">
              {t("glue.slots.inUse")} · {t(`glue.mode.${selected.mode}`)} · {t("glue.beatsOption").replace("{beats}", String(selected.beats))}
            </span>
          )}
          {!selected && target.inUseTakeId && <span>{t("glue.slots.inUse")}</span>}
          <span className="ml-auto text-[11px] text-muted-foreground" data-testid="glue-versions-used">{count}</span>
        </button>
        {refreshPending && (
          <span
            role="status"
            data-testid={`glue-refreshing-${target.target}`}
            className="flex shrink-0 items-center gap-1 text-[11px] text-muted-foreground"
          >
            <Loader2
              className={cn("size-3", !refreshFailed && "animate-spin")}
              aria-hidden="true"
            />
            {t(refreshFailed ? "glue.slots.refreshFailed" : "glue.slots.refreshing")}
          </span>
        )}
        {refreshPending && refreshFailed && onRefresh && (
          <button
            type="button"
            data-testid={`glue-refresh-${target.target}`}
            onClick={onRefresh}
            className="h-7 shrink-0 rounded-md border border-border px-2 text-[11px] text-foreground transition-colors hover:bg-muted"
          >
            {t("glue.slots.retry")}
          </button>
        )}
      </h4>

      <div id={contentId} hidden={!expanded} className="space-y-2 px-1 pb-1 pt-1">
        {target.inUseTakeId !== null && !selected && (
          <div className="flex items-center justify-between rounded-md border px-2 py-1 text-xs">
            {t("glue.slots.inUse")}
            <button type="button" disabled={pendingSelection || refreshPending} onClick={() => void turnOff().then(setActionError)}>
              {t("glue.slots.turnOff")}
            </button>
          </div>
        )}
        {edgeCrossfade && (
          <fieldset className="flex flex-wrap gap-x-4 gap-y-2 text-xs"
            disabled={edgeCrossfade.disabled || arrangementActionsDisabled || refreshPending}>
            <legend className="mb-1 font-medium">{t("glue.edge.length")}</legend>
            {locations.map((location) => (
              <label key={location.side} className="flex items-center gap-2">
                {t(`glue.edge.${location.side}`)}
                <select
                  className="rounded border border-border bg-background px-2 py-1"
                  value={crossfadeLength(edgeCrossfade.settings, location)}
                  onChange={(event) => void edgeCrossfade.onSave({
                    ...location,
                    milliseconds: event.target.value === "120" ? 120 : 30,
                  })}
                >
                  <option value={30}>{t("glue.edge.ms").replace("{ms}", "30")}</option>
                  <option value={120}>{t("glue.edge.ms").replace("{ms}", "120")}</option>
                </select>
              </label>
            ))}
          </fieldset>
        )}
        {target.versions.length > 0 ? (
          <ul role="list" className="space-y-1.5">
            {[...target.versions]
              .sort((a, b) => Number(b.inUse) - Number(a.inUse))
              .map((slot) => (
              <VersionCard
                key={slot.jobId}
                slot={slot}
                arrangementActionsDisabled={arrangementActionsDisabled || Boolean(edgeCrossfade?.disabled)}
                onConfirmDelete={confirmDelete}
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
                refreshPending={refreshPending}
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
                arrangementActionsDisabled={arrangementActionsDisabled || Boolean(edgeCrossfade?.disabled)}
                onConfirmDelete={confirmDelete}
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
                refreshPending={refreshPending}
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
              <div className="flex items-center gap-1">
                <div
                  role="radiogroup"
                  aria-label={t("glue.beatsLabel")}
                  className="flex flex-1 items-center gap-1"
                >
                  {GLUE_BEAT_CHOICES.map((choice) => (
                    <label key={choice} className="flex-1">
                      <input
                        className="peer sr-only"
                        type="radio"
                        name={contentId}
                        checked={beats === choice}
                        data-testid={`glue-beats-${choice}`}
                        disabled={generateRegionDisabled}
                        onChange={() => setBeats(choice)}
                      />
                      <span className="flex h-7 items-center justify-center rounded-md border px-1 text-[11px] tabular-nums peer-checked:border-primary peer-checked:bg-primary/10 peer-checked:text-primary peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-disabled:opacity-60">
                        {t("glue.beatsOption").replace("{beats}", String(choice))}
                      </span>
                    </label>
                  ))}
                </div>
                <Help label={t("glue.slots.generationHelp")}>
                  {`${t("glue.slots.modeCopy")} ${t("glue.slots.leavePage")}`}
                </Help>
              </div>

              {currentQuote === null && !generateRegionDisabled && (quoteError || quoteLoading) && (
                <p role="status" className="text-[11px] text-muted-foreground">
                  {t(quoteError ? "glue.slots.quoteUnavailable" : "glue.slots.quoteLoading")}
                </p>
              )}

              <div className="grid grid-cols-2 gap-1.5">
                <button
                  type="button"
                  data-testid="glue-generate-fast"
                  disabled={generateBlocked("fast")}
                  onClick={() => askToGenerate("fast")}
                  className="rounded-md border border-border p-1.5 text-left transition-colors hover:bg-muted disabled:opacity-60"
                >
                  <span className="block text-[11px] font-medium">{generateLabel("fast")}</span>
                  {currentQuote && (
                    <span className="block text-[10px] text-muted-foreground">
                      {t("glue.slots.fastRemaining").replace("{remaining}", String(currentQuote.fast.remaining)).replace("{limit}", String(currentQuote.fast.limit))}
                    </span>
                  )}
                </button>
                <button
                  type="button"
                  data-testid="glue-generate-standard"
                  disabled={generateBlocked("standard")}
                  onClick={() => askToGenerate("standard")}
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
              </div>

              {(versionsFull || generateDisabledReason !== null) && (
                <p className="text-[11px] leading-relaxed text-amber-600" data-testid="glue-generate-blocked">
                  {versionsFull ? t("glue.slots.full") : generateDisabledReason}
                </p>
              )}
            </>
          )}
        </div>

        {actionError !== null && (
          <p role="alert" className="text-[11px] leading-relaxed text-destructive" data-testid="glue-action-error">
            {t(glueErrorMessageKey(actionError.code) as TranslationKey)}
          </p>
        )}
      </div>
      <AlertDialog open={confirmation !== null} onOpenChange={(open) => { if (!open) setConfirmation(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {confirmation?.kind === "generate"
                ? `${generateLabel(confirmation.args.mode)}?`
                : t("glue.slots.confirmDeleteTitle")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {confirmation?.kind === "generate"
                ? t("glue.confirm.body")
                    .replace("{beats}", String(confirmation.args.beats))
                    .replace("{remaining}", String(currentQuote?.[confirmation.args.mode].remaining ?? 0))
                    .replace("{limit}", String(currentQuote?.[confirmation.args.mode].limit ?? 0))
                : t("glue.slots.confirmDeleteBody").replace("{version}", confirmation?.label ?? "")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("glue.slots.cancel")}</AlertDialogCancel>
            <AlertDialogAction
              variant={confirmation?.kind === "delete" ? "destructive" : "default"}
              disabled={confirmationBlocked}
              onClick={() => void submitConfirmation()}
            >
              {confirmation?.kind === "generate" ? generateLabel(confirmation.args.mode) : t("glue.slots.delete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
