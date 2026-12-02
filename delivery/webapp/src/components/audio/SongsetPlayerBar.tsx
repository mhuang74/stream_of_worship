"use client";

/**
 * Persistent bottom bar for the Songset audition: the same dock surface as the
 * Song Play bar, including an inline Lyrics pullup. Everything transport-shaped
 * lives in `SongsetListenContext`; this component only renders it.
 */

import { glueVisualWindow } from "@/lib/arrangements";
import { type KeyboardEvent, type PointerEvent, useRef } from "react";
import {
  AlignLeft,
  Headphones,
  Loader2,
  Pause,
  Play,
  SkipBack,
  SkipForward,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/hooks/useLocale";
import { useSongsetListen } from "@/contexts/SongsetListenContext";
import { findTimelineItemIndex } from "@/lib/arrangements";
import { contextSecondsForTempo } from "@/lib/audio/glue-preview";
import { cn } from "@/lib/utils";
import { SongsetLyricsPanel } from "./SongsetLyricsPanel";
import { useLyricsPullup } from "./useLyricsPullup";

/** Boundary snap distance for pointer seeks, in CSS pixels. */
const SEEK_SNAP_PX = 8;

/**
 * Categorical hues for the seek strip, indexed by timeline order. The hue is
 * index-stable, so the strip reads as N Songs at a glance; the ramp repeats
 * past six Items.
 */
const ITEM_HUES = [
  "var(--songset-item-1)",
  "var(--songset-item-2)",
  "var(--songset-item-3)",
  "var(--songset-item-4)",
  "var(--songset-item-5)",
  "var(--songset-item-6)",
] as const;

/** `m:ss` for the seek readout; minutes are unbounded. */
function formatTime(seconds: number): string {
  const whole = Number.isFinite(seconds) && seconds > 0 ? Math.floor(seconds) : 0;
  const minutes = Math.floor(whole / 60);
  const remainder = whole % 60;
  return `${minutes}:${remainder.toString().padStart(2, "0")}`;
}

export function SongsetPlayerBar() {
  const { t } = useLocale();
  const {
    request,
    loadState,
    loadErrorKey,
    items,
    deletedItemCount,
    timeline,
    validation,
    previewErrorKind,
    glueFailures,
    retryGlueAudio,
    audio,
    close,
    retryLoad,
  } = useSongsetListen();

  const {
    play,
    pause,
    retry,
    status,
    progress,
    seek,
    timelinePositionSeconds,
    totalSeconds,
    errorMessage,
  } = audio;

  const { showLyrics, isMounted, toggle, handleTransitionEnd, panelId } = useLyricsPullup({
    available: items.length > 0,
    panelId: "songset-lyrics-panel",
  });
  const seekBarRef = useRef<HTMLDivElement>(null);

  const clampedPosition =
    totalSeconds > 0 ? Math.min(Math.max(timelinePositionSeconds, 0), totalSeconds) : 0;
  const currentIndex = findTimelineItemIndex(timeline, clampedPosition);
  const currentItem = items[currentIndex] ?? items[0] ?? null;
  const currentTitle = currentItem?.song?.title ?? t("songsets.listen.untitled");
  const titlesById = new Map(
    items.map((entry) => [entry.id, entry.song?.title ?? null] as const),
  );
  const currentClips = timeline.items[currentIndex]?.clips ?? [];
  const segments = timeline.items.map((item, index) => ({
    item,
    index,
    start: item.startSeconds,
    end:
      index + 1 < timeline.items.length
        ? timeline.items[index + 1]!.startSeconds
        : totalSeconds,
  }));

  const playedFraction = (start: number, end: number) => {
    if (totalSeconds <= 0 || end <= start) return 0;
    return Math.min(1, Math.max(0, (clampedPosition - start) / (end - start)));
  };

  const hardError =
    loadErrorKey === "notFound"
      ? t("songsets.listen.error.notFound")
      : loadErrorKey === "build"
        ? t("songsets.listen.error.build")
        : loadState === "ready" && items.length === 0
          ? t("songsets.listen.error.empty")
          : loadState === "ready" && deletedItemCount > 0
            ? t("songsets.listen.error.deletedRecording")
            : loadState === "ready" && validation
              ? t(
                  validation.kind === "no-recording"
                    ? "songsets.listen.error.noRecording"
                    : "songsets.listen.error.invalidArrangement",
                )
              : null;

  const sessionError =
    !hardError && status === "error"
      ? previewErrorKind === "playback-failed"
        ? t("songsets.listen.error.playbackFailed")
        : errorMessage
      : null;
  const errorText = hardError ?? sessionError;

  const totalBytes = progress?.totalBytes ?? null;
  const percent =
    totalBytes !== null && totalBytes > 0
      ? Math.min(100, Math.floor(((progress?.receivedBytes ?? 0) / totalBytes) * 100))
      : null;
  const loadingItem = items[progress?.itemIndex ?? 0] ?? items[0] ?? null;
  const loadingTitle = loadingItem?.song?.title ?? t("songsets.listen.untitled");
  const loadingLabel =
    percent !== null
      ? t("songsets.listen.loading")
          .replace("{title}", loadingTitle)
          .replace("{percent}", String(percent))
      : t("songsets.listen.loadingIndeterminate").replace("{title}", loadingTitle);

  const playingOrPaused = status === "playing" || status === "paused";
  const loadingCurrent =
    !errorText &&
    items.length > 0 &&
    playingOrPaused &&
    progress !== null &&
    progress.phase !== "ready" &&
    progress.itemIndex <= currentIndex;
  const preparingNext =
    !errorText && status === "playing" && progress !== null && progress.phase !== "ready" && progress.itemIndex > currentIndex;

  if (!request) return null;

  const canSeek = !errorText && loadState === "ready" && totalSeconds > 0;
  let subtitle: string;
  if (errorText) {
    subtitle = errorText;
  } else if (loadState !== "ready") {
    subtitle = t("songsets.listen.loadingSongset");
  } else if (loadingCurrent) {
    subtitle = loadingLabel;
  } else if (preparingNext) {
    subtitle = t("songsets.listen.preparingNext");
  } else {
    subtitle = `${t("songsets.listen.currentItem")} · ${currentTitle}`;
  }

  const resolveSeek = (clientX: number) => {
    const rect = seekBarRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return;
    const x = Math.min(Math.max(clientX - rect.left, 0), rect.width);
    const seconds = (x / rect.width) * totalSeconds;
    const snapSeconds = (SEEK_SNAP_PX / rect.width) * totalSeconds;
    const boundary = timeline.items.find(
      (timelineItem) => Math.abs(timelineItem.startSeconds - seconds) <= snapSeconds,
    );
    seek(boundary ? boundary.startSeconds : seconds);
  };

  const handleSeekPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    resolveSeek(event.clientX);
  };

  const handleSeekPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      resolveSeek(event.clientX);
    }
  };

  const handleSeekPointerRelease = (event: PointerEvent<HTMLDivElement>) => {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  };

  const handleSeekKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    let next: number;
    switch (event.key) {
      case "ArrowLeft":
        next = clampedPosition - 5;
        break;
      case "ArrowRight":
        next = clampedPosition + 5;
        break;
      case "ArrowDown":
        next = clampedPosition - 10;
        break;
      case "ArrowUp":
        next = clampedPosition + 10;
        break;
      case "PageDown":
        next = clampedPosition - 60;
        break;
      case "PageUp":
        next = clampedPosition + 60;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = totalSeconds;
        break;
      default:
        return;
    }
    event.preventDefault();
    seek(Math.min(Math.max(next, 0), totalSeconds));
  };

  return (
    <div
      className={cn(
        "fixed bottom-0 left-0 right-0 z-[60]",
        "bg-background/95 backdrop-blur-sm border-t",
      )}
      data-testid="songset-player-bar"
      role="region"
      aria-label={request.name}
    >
      {/* Animated lyrics panel — always in DOM for transition */}
      <div
        onTransitionEnd={handleTransitionEnd}
        className={cn(
          "overflow-hidden transition-[max-height,opacity] duration-300 ease-in-out border-t bg-background/95 backdrop-blur-sm",
          showLyrics && items.length > 0
            ? "max-h-[40dvh] md:max-h-[400px] opacity-100"
            : "max-h-0 opacity-0 border-t-0",
        )}
      >
        {isMounted && items.length > 0 && (
          <div
            id={panelId}
            role="region"
            aria-label={`${t("audio.lyricsFor")} ${currentTitle}`}
            className="overflow-y-auto overscroll-y-contain h-full"
          >
            <SongsetLyricsPanel
              key={currentItem?.id ?? "empty"}
              contentHash={currentItem?.recording?.contentHash ?? null}
              clips={currentClips}
              sections={currentItem?.recording?.sections ?? null}
              tempoBpm={currentItem?.recording?.tempoBpm ?? null}
              positionSeconds={clampedPosition}
              onSeek={seek}
            />
          </div>
        )}
      </div>

      {/* Persistent, non-blocking local Glue warning: names the junction and
          offers a local retry of the same immutable take. */}
      {glueFailures.length > 0 && (
        <div
          className="border-t bg-background/95 px-3 py-1.5 lg:px-4"
          data-testid="songset-glue-warnings"
        >
          {glueFailures.map((failure) => (
            <div
              key={failure.takeId}
              role="status"
              data-testid="songset-glue-warning"
              data-take-id={failure.takeId}
              className="flex items-center gap-2 text-xs"
            >
              <span className="min-w-0 flex-1 text-muted-foreground">
                {t("songsets.listen.glueFallback")
                  .replace(
                    "{from}",
                    failure.fromItemId === null
                      ? t("songsets.listen.untitled")
                      : titlesById.get(failure.fromItemId) ??
                          t("songsets.listen.untitled"),
                  )
                  .replace(
                    "{to}",
                    titlesById.get(failure.toItemId) ??
                      t("songsets.listen.untitled"),
                  )}
              </span>
              <Button
                variant="outline"
                size="sm"
                data-testid="songset-glue-retry"
                onClick={() => void retryGlueAudio(failure.takeId)}
              >
                {t("songsets.listen.glueRetry")}
              </Button>
            </div>
          ))}
        </div>
      )}

      {/* Proportional seek bar: one segment per Songset Item */}
      <div className="relative w-full pt-2 lg:pt-3">
        <div
          ref={seekBarRef}
          role="slider"
          tabIndex={canSeek ? 0 : -1}
          data-testid="songset-seek"
          aria-label={t("songsets.listen.seekAria")}
          aria-valuemin={0}
          aria-valuemax={totalSeconds}
          aria-valuenow={clampedPosition}
          aria-valuetext={`${formatTime(clampedPosition)} / ${formatTime(totalSeconds)}`}
          aria-disabled={!canSeek}
          className={cn(
            "relative h-6 w-full touch-none select-none px-3",
            !canSeek && "opacity-50 cursor-not-allowed",
          )}
          onPointerDown={canSeek ? handleSeekPointerDown : undefined}
          onPointerMove={canSeek ? handleSeekPointerMove : undefined}
          onPointerUp={canSeek ? handleSeekPointerRelease : undefined}
          onPointerCancel={canSeek ? handleSeekPointerRelease : undefined}
          onKeyDown={canSeek ? handleSeekKeyDown : undefined}
        >
          <div className="relative h-2 w-full">
            <div className="relative h-2 w-full overflow-hidden rounded-full bg-muted">
              {totalSeconds > 0 &&
                segments.map(({ item, index, start, end }) => {
                  const hue = ITEM_HUES[index % ITEM_HUES.length]!;
                  const played = playedFraction(start, end);
                  const isCurrent = index === currentIndex;
                  return (
                    <div
                      key={item.itemId}
                      data-testid="songset-seek-segment"
                      data-item-id={item.itemId}
                      data-active={isCurrent || undefined}
                      className="absolute inset-y-0"
                      style={{
                        left: `${(start / totalSeconds) * 100}%`,
                        width: `${((end - start) / totalSeconds) * 100}%`,
                      }}
                    >
                      <div
                        data-testid="songset-seek-segment-hue"
                        aria-hidden="true"
                        className={cn("absolute inset-0", isCurrent ? "opacity-50" : "opacity-30")}
                        style={{ backgroundColor: hue }}
                      />
                      <div
                        data-testid="songset-seek-segment-played"
                        aria-hidden="true"
                        className="absolute inset-y-0 left-0"
                        style={{ width: `${played * 100}%`, backgroundColor: hue }}
                      />
                      {index > 0 && item.crossfadeSeconds > 0 && (
                        <div
                          data-testid="songset-seek-transition"
                          className="absolute inset-y-0 left-0 border-l border-foreground/50 bg-foreground/20"
                          style={{
                            width: `${(item.crossfadeSeconds / totalSeconds) * 100}%`,
                          }}
                        />
                      )}
                      {index > 0 && (
                        <div
                          aria-hidden="true"
                          className="absolute inset-y-0 left-0 w-px bg-background"
                        />
                      )}
                    </div>
                  );
                })}
              {/* The effective Glue window at each junction is its own seek
                  segment; its seconds are already inside the shifted item
                  starts, so it overlays the boundary. */}
              {totalSeconds > 0 &&
                timeline.items.flatMap((item) => [item.glueWindowBefore, item.glueWindowAfter]).map((glue) => {
                  if (!glue) return null;
                  const visual = glueVisualWindow(glue);
                  const width = visual.endSeconds - visual.startSeconds;
                  if (width <= 0) return null;
                  return (
                    <div
                      key={`glue-${glue.takeId}-${glue.startSeconds}`}
                      data-testid="songset-seek-glue"
                      data-take-id={glue.takeId}
                      aria-hidden="true"
                      className="absolute inset-y-0 border-x border-foreground/50 bg-foreground/25"
                      style={{
                        left: `${(visual.startSeconds / totalSeconds) * 100}%`,
                        width: `${(width / totalSeconds) * 100}%`,
                      }}
                    />
                  );
                })}
            </div>
            {totalSeconds > 0 && (
              <div
                data-testid="songset-seek-playhead"
                aria-hidden="true"
                className="pointer-events-none absolute -top-1 -bottom-1 z-10 -translate-x-1/2"
                style={{ left: `${(clampedPosition / totalSeconds) * 100}%` }}
              >
                <div className="absolute inset-y-0 left-1/2 w-[3px] -translate-x-1/2 rounded-full bg-foreground shadow-[0_0_0_1.5px_var(--background)]" />
                <div className="absolute left-1/2 top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-background bg-foreground" />
              </div>
            )}
          </div>
        </div>

        {/* The AI windows drawn inside the slider are visual only: a slider's
            descendants are presentational, so the tappable copy is a sibling
            layer whose buttons keep their own tab stop. */}
        {totalSeconds > 0 && (
          <div className="pointer-events-none absolute inset-x-3 top-2 h-2 lg:top-3">
            {timeline.items.flatMap((item, index) => [
              { glue: item.glueWindowBefore, index }, { glue: item.glueWindowAfter, index },
            ]).map(({ glue, index }) => {
              if (!glue) return null;
              const fromTitle =
                (index > 0 ? items[index - 1]?.song?.title : null) ??
                t("songsets.listen.untitled");
              const toTitle =
                items[index]?.song?.title ?? t("songsets.listen.untitled");
              const outgoingIndex = glue.target === "outro" ? index : index - 1;
              const tempoBpm = items[outgoingIndex]?.recording?.tempoBpm ?? null;
              const leadIn = contextSecondsForTempo(tempoBpm);
              const visual = glueVisualWindow(glue);
              const width = visual.endSeconds - visual.startSeconds;
              if (width <= 0) return null;
              return (
                <button
                  key={`glue-preview-${glue.takeId}-${glue.startSeconds}`}
                  type="button"
                  data-testid="songset-glue-preview"
                  data-take-id={glue.takeId}
                  aria-label={glue.target ? t(`glue.boundary.${glue.target}`) : t("songsets.listen.glueSegmentAria")
                    .replace("{from}", fromTitle)
                    .replace("{to}", toTitle)}
                  // A 3-8 s transition is a few pixels wide, so the hit area is
                  // widened (invisibly) around the segment it stands for.
                  className="pointer-events-auto absolute inset-y-0 -translate-x-1/2 cursor-pointer rounded-full bg-transparent"
                  style={{
                    left: `${((visual.startSeconds + width / 2) / totalSeconds) * 100}%`,
                    width: `${(width / totalSeconds) * 100}%`,
                    minWidth: 16,
                  }}
                  onPointerDown={(event) => event.stopPropagation()}
                  onClick={(event) => {
                    event.stopPropagation();
                    const target = Math.min(
                      Math.max(Math.min(glue.startSeconds, visual.startSeconds - leadIn), timeline.items[outgoingIndex]?.startSeconds ?? 0),
                      totalSeconds,
                    );
                    void audio
                      .prepareAt(target)
                      .catch(() => undefined)
                      .then(() => audio.startAtSeconds(target));
                  }}
                />
              );
            })}
          </div>
        )}
      </div>

      <div className="flex items-center gap-2 px-3 pb-2 pt-1 lg:px-4 lg:pb-3">
        {/* Songset identity */}
        <div className="flex items-center gap-3 min-w-0 flex-1 lg:flex-none">
          <div className="shrink-0 w-10 h-10 lg:w-12 lg:h-12 rounded-md bg-muted flex items-center justify-center">
            <Headphones className="size-5 lg:size-6 text-muted-foreground" />
          </div>
          <div className="min-w-0 flex-1">
            <p className="font-medium text-sm truncate" data-testid="songset-title">
              {request.name}
            </p>
            <p
              className={cn(
                "text-xs truncate",
                errorText ? "text-destructive" : "text-muted-foreground",
              )}
              data-testid="songset-subtitle"
              role={errorText ? "alert" : undefined}
            >
              {subtitle}
            </p>
          </div>
        </div>

        {/* Transport */}
        <div className="flex items-center justify-center gap-1 lg:gap-2 flex-1">
          <Button
            variant="ghost"
            size="icon"
            className="size-8 lg:size-10 shrink-0"
            onClick={() => seek(Math.max(0, clampedPosition - 10))}
            aria-label={t("audio.skipBack")}
            data-testid="songset-skip-back"
          >
            <SkipBack className="size-4 lg:size-5" />
          </Button>

          <Button
            variant="default"
            size="icon"
            className="size-10 lg:size-12 shrink-0 rounded-full"
            onClick={() => {
              if (status === "playing") {
                pause();
              } else {
                void play();
              }
            }}
            disabled={loadState !== "ready" || Boolean(errorText)}
            aria-label={status === "playing" ? t("audio.pause") : t("audio.play")}
            data-testid="songset-play"
          >
            {loadState !== "ready" ? (
              <Loader2 className="size-5 lg:size-6 animate-spin" />
            ) : status === "playing" ? (
              <Pause className="size-5 lg:size-6" />
            ) : (
              <Play className="size-5 lg:size-6 ml-0.5" />
            )}
          </Button>

          <Button
            variant="ghost"
            size="icon"
            className="size-8 lg:size-10 shrink-0"
            onClick={() => seek(Math.min(totalSeconds, clampedPosition + 10))}
            aria-label={t("audio.skipForward")}
            data-testid="songset-skip-forward"
          >
            <SkipForward className="size-4 lg:size-5" />
          </Button>
        </div>

        <div className="flex items-center gap-2 lg:gap-4 min-w-0 flex-1 lg:flex-none justify-end">
          <span
            className="text-xs text-muted-foreground tabular-nums whitespace-nowrap"
            data-testid="songset-time"
          >
            {formatTime(clampedPosition)} / {formatTime(totalSeconds)}
          </span>

          {(errorText && loadState === "ready") || loadErrorKey !== null ? (
            <Button
              variant="outline"
              size="sm"
              data-testid="songset-retry"
              onClick={() => {
                if (loadErrorKey !== null) {
                  retryLoad();
                } else {
                  void retry();
                }
              }}
            >
              {t("songsets.listen.action.retry")}
            </Button>
          ) : null}
        </div>

        {/* Lyrics toggle */}
        {items.length > 0 && (
          <Button
            variant={showLyrics ? "secondary" : "ghost"}
            size="icon"
            className="size-8 lg:size-10 shrink-0"
            onClick={toggle}
            aria-expanded={showLyrics}
            aria-controls={panelId}
            aria-label={showLyrics ? t("audio.hideLyrics") : t("audio.showLyrics")}
            title={t("audio.lyricsTitle")}
            data-testid="songset-lyrics-toggle"
          >
            <AlignLeft className="size-4 lg:size-5" />
          </Button>
        )}

        {/* Close */}
        <Button
          variant="ghost"
          size="icon"
          className="size-8 lg:size-10 shrink-0"
          onClick={close}
          aria-label={t("audio.closePlayer")}
          data-testid="songset-close"
        >
          <X className="size-4 lg:size-5" />
        </Button>
      </div>
    </div>
  );
}
