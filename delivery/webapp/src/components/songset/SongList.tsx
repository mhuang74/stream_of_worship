"use client";

import { useState, useCallback, useEffect, useId, type ReactNode } from "react";
import {
  DndContext,
  closestCenter,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  DragEndEvent,
} from "@dnd-kit/core";
import {
  arrayMove,
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
  useSortable,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { GripVertical, Trash2, Music, Clock, ChevronRight, Play, Pause, Loader2, ListMusic, Copy } from "lucide-react";
import { cn } from "@/lib/utils";
import { useSongPlayback } from "@/hooks/useSongPlayback";
import { useLocale } from "@/hooks/useLocale";
import type { RecordingSection } from "@/lib/arrangements";
import type { ResolvedGlueJunction } from "@/lib/glue/resolve";
import { describeReorderImpact, type ReorderImpactEntry } from "@/lib/glue/reorder-impact";
import { FavoriteButton } from "./FavoriteButton";
import { SongsetBoundaryRows, type SongsetBoundaryRowsProps } from "./SongsetBoundaryRows";
import { ThemeLabel, toSongTheme } from "./ThemeLabel";

function escapeCssSelectorValue(value: string): string {
  const globalCss = (globalThis as { CSS?: { escape?: (v: string) => string } }).CSS;
  if (typeof globalCss?.escape === "function") {
    return globalCss.escape(value);
  }
  // Fallback for older webviews: escape backslash and double-quote, which are
  // the only characters that can break out of a quoted CSS attribute selector.
  return value.replace(/["\\]/g, "\\$&");
}

export interface SongListItem {
  id: string;
  songId: string;
  position: number;
  song: {
    id: string;
    title: string;
    composer: string | null;
    lyricist: string | null;
    albumName: string | null;
    musicalKey: string | null;
    effectiveKey?: string | null;
    effectiveKeyStartPitchClass?: number | null;
    effectiveKeyEndPitchClass?: number | null;
  } | null;
  recording: {
    contentHash: string;
    hashPrefix: string;
    durationSeconds: number | null;
    tempoBpm: number | null;
    musicalKey: string | null;
    effectiveKey?: string | null;
    effectiveKeyStartPitchClass?: number | null;
    effectiveKeyEndPitchClass?: number | null;
    theme?: string | null;
    /** Parsed sections (recordings.sections); absent/NULL means analysis unavailable. */
    sections?: RecordingSection[] | null;
    /** Parsed beats (recordings.beats); empty means analysis unavailable. */
    beats?: number[];
  } | null;
  gapBeats: number;
  crossfadeEnabled: number;
  crossfadeDurationSeconds?: number | null;
  keyShiftSemitones: number;
  tempoRatio: number;
  markedLineCount?: number;
  /** Raw persisted arrangement JSON, verbatim from the API (NULL = untouched). */
  arrangementSteps: string | null;
  /** Arranged duration via getItemDurationSeconds; null when the present arrangement is invalid/unmeasurable. */
  arrangedDurationSeconds: number | null;
  /** Client-computed availability of sections+beats analysis for this item. */
  arrangementAnalysisAvailable: boolean;
  /** Row timestamp reported by the API; absent on older payloads/tests. */
  updatedAt?: string;
  /** Outgoing Generated Transition switch and resolved state. */
  glueEnabled?: boolean;
  glueBeats?: 2 | 4 | 8 | 16;
  glue?: ResolvedGlueJunction;
}

interface SongListProps {
  items: SongListItem[];
  onReorder: (items: SongListItem[]) => void;
  onRemove: (itemId: string) => void;
  onEditTransition?: (itemId: string) => void;
  onEditArrangement?: (itemId: string) => void;
  onDuplicateItem?: (itemId: string) => void;
  readOnly?: boolean;
  className?: string;
  isRemoving?: boolean;
  isItemMutationPending?: boolean;
  isDuplicateDisabled?: boolean;
  songsetId?: string;
  highlightSongId?: string | null;
  onHighlightConsumed?: () => void;
  favoriteIds?: Set<string>;
  onToggleFavorite?: (songId: string) => void | Promise<void>;
  boundaryRows?: SongsetBoundaryRowsProps;
}

interface SortableSongItemProps {
  item: SongListItem;
  index: number;
  onRemove: (itemId: string) => void;
  onEditTransition?: (itemId: string) => void;
  onEditArrangement?: (itemId: string) => void;
  onDuplicateItem?: (itemId: string) => void;
  readOnly?: boolean;
  isPlaying?: boolean;
  isPreviewLoading?: boolean;
  onPlaySong?: (songId: string) => void;
  isConfirming: boolean;
  onRequestConfirm: () => void;
  onCancelConfirm: () => void;
  isRemoving?: boolean;
  isItemMutationPending?: boolean;
  isDuplicateDisabled?: boolean;
  isHighlighted?: boolean;
  favoriteIds?: Set<string>;
  onToggleFavorite?: (songId: string) => void | Promise<void>;
}

function SortableSongItem({
  item,
  index,
  onRemove,
  onEditTransition,
  onEditArrangement,
  onDuplicateItem,
  readOnly = false,
  isPlaying = false,
  isPreviewLoading = false,
  onPlaySong,
  isConfirming,
  onRequestConfirm,
  onCancelConfirm,
  isRemoving = false,
  isItemMutationPending = false,
  isDuplicateDisabled = false,
  isHighlighted = false,
  favoriteIds,
  onToggleFavorite,
}: SortableSongItemProps) {
  const { t } = useLocale();
  const {
    attributes,
    listeners,
    setNodeRef,
    transform,
    transition,
    isDragging,
  } = useSortable({ id: item.id, disabled: readOnly || isItemMutationPending });

  const confirmRemove = isConfirming;

  useEffect(() => {
    if (isDragging) onCancelConfirm();
  }, [isDragging, onCancelConfirm]);

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
    zIndex: isDragging ? 50 : undefined,
  };

  const formatDuration = (seconds?: number | null) => {
    if (!seconds) return "--:--";
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${mins}:${secs.toString().padStart(2, "0")}`;
  };

  const hasMarkedLines = (item.markedLineCount ?? 0) > 0;

  // Analysis is usable only when sections and beats are both present; a saved
  // arrangement stays editable even when analysis is unavailable/stale so the
  // user can open the explanation and Reset it.
  const hasArrangement = item.arrangementSteps != null;
  const isArrangeDisabled = !hasArrangement && !item.arrangementAnalysisAvailable;
  const arrangeDisabledReason = t("arrangement.disabled.noAnalysis");

  const itemTheme = item.recording?.theme ? toSongTheme(item.recording.theme) : null;

  return (
    <div
      ref={setNodeRef}
      role="listitem"
      style={style}
      data-song-id={item.songId}
      className={cn(
        "group",
        isDragging && "opacity-50"
      )}
    >
      <Card className={cn(
        "border-border/50 hover:border-border transition-colors",
        isPlaying && "border-primary/30 bg-primary/5",
        confirmRemove && "border-destructive/40 bg-destructive/5",
        isHighlighted && "ring-2 ring-primary border-primary animate-pulse"
      )}>
        <CardContent className="p-3">
          <div className="flex items-center gap-3">
            {/* Drag handle */}
            {!readOnly && (
              <Button
                variant="ghost"
                size="icon-sm"
                className="cursor-grab active:cursor-grabbing shrink-0 touch-none"
                {...attributes}
                {...listeners}
                aria-label={`${t("browse.dragReorder")}${index + 1}`}
              >
                <GripVertical className="size-4 text-muted-foreground" />
              </Button>
            )}

            <Button
              variant="ghost"
              size="icon-sm"
              className={cn(
                "shrink-0 rounded-full",
                isPlaying && "bg-primary/10 text-primary"
              )}
              onClick={() => onPlaySong?.(item.songId)}
              aria-label={`${isPlaying ? t("browse.pause") : t("browse.play")}${item.song?.title || t("browse.song")}`}
              disabled={!item.recording}
            >
              {isPreviewLoading ? (
                <Loader2 className="size-4 animate-spin" />
              ) : isPlaying ? (
                <Pause className="size-4" />
              ) : (
                <Play className="size-4 ml-0.5" />
              )}
            </Button>

            {(!readOnly || (favoriteIds?.has(item.songId) ?? false)) && (
              <FavoriteButton
                songId={item.songId}
                isFavorite={favoriteIds?.has(item.songId) ?? false}
                onToggle={onToggleFavorite}
              />
            )}

            {/* Song info */}
            <div className="flex-1 min-w-0">
              <div className="flex items-center gap-2">
                <h4 className="font-medium text-sm truncate">
                  {item.song?.title || t("browse.unknownSong")}
                </h4>
                {hasMarkedLines && (
                  <Badge variant="outline" className="text-xs shrink-0 text-amber-600 border-amber-500/50">
                    {item.markedLineCount} {t("browse.marked")}
                  </Badge>
                )}
                {hasArrangement && (
                  <Badge variant="outline" className="text-xs shrink-0 text-primary border-primary/40">
                    {t("arrangement.badge.arranged")}
                  </Badge>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted-foreground mt-0.5">
                <span className="flex items-center gap-1">
                  <Music className="size-3" />
                  {item.song?.composer || item.song?.lyricist || t("browse.unknownArtist")}
                </span>
                {item.recording?.durationSeconds && (
                  <span className="flex items-center gap-1" data-testid="original-duration">
                    <Clock className="size-3" />
                    {formatDuration(item.recording.durationSeconds)}
                  </span>
                )}
                {hasArrangement && item.arrangedDurationSeconds != null && (
                  <span
                    className="flex items-center gap-1 text-primary"
                    data-testid="arranged-duration"
                    title={t("arrangement.duration.arrangedLabel")}
                  >
                    <ListMusic className="size-3" />
                    {formatDuration(item.arrangedDurationSeconds)}
                  </span>
                )}
                {hasArrangement && item.arrangedDurationSeconds == null && (
                  <span
                    className="flex items-center gap-1 text-amber-600 dark:text-amber-400"
                    data-testid="arranged-invalid"
                    title={t("arrangement.error.unavailableOrStale")}
                  >
                    <ListMusic className="size-3" />
                    {t("arrangement.duration.unavailable")}
                  </span>
                )}
                {(item.song?.effectiveKey ?? item.song?.musicalKey) && (
                  <span>• {item.song?.effectiveKey ?? item.song?.musicalKey}</span>
                )}
                {item.recording?.tempoBpm && (
                  <span>• {Math.round(item.recording.tempoBpm)} {t("browse.bpm")}</span>
                )}
                {item.song?.albumName && (
                  <span className="truncate hidden sm:inline" data-testid="song-album">
                    • {item.song?.albumName}
                  </span>
                )}
              </div>
              {itemTheme && (
                <div className="mt-1">
                  <ThemeLabel theme={itemTheme} />
                </div>
              )}
            </div>

            {/* Transition indicator (for non-first songs) */}
            {index > 0 && (
              <Button
                variant="ghost"
                size="sm"
                className="shrink-0 text-xs text-muted-foreground hidden md:flex"
                onClick={() => onEditTransition?.(item.id)}
                aria-label={`${t("browse.transition.editBefore")}${item.song?.title || t("browse.song")}${t("browse.transition.ariaGap")}${item.gapBeats} ${t("browse.unit.beats")}${item.crossfadeEnabled ? t("browse.transition.ariaCrossfade") : ""}`}
              >
                {t("browse.transition.gapLabel")}{item.gapBeats} {t("browse.unit.beats")}
                {item.crossfadeEnabled ? t("browse.transition.crossfadeSuffix") : ""}
                <ChevronRight className="size-3 ml-1" />
              </Button>
            )}

            {/* Arrange button — always visible (including mobile), unlike the
                desktop-only transition indicator. */}
            {!readOnly && (
              <Button
                variant="ghost"
                size="sm"
                className="shrink-0 text-xs text-muted-foreground"
                onClick={() => onEditArrangement?.(item.id)}
                disabled={isArrangeDisabled}
                title={isArrangeDisabled ? arrangeDisabledReason : t("arrangement.action.open")}
                aria-label={`${t("arrangement.action.open")} ${item.song?.title || t("browse.song")}${isArrangeDisabled ? ` — ${arrangeDisabledReason}` : ""}`}
                data-testid={`arrange-button-${item.id}`}
              >
                <ListMusic className="size-4 md:mr-1" />
                <span className="hidden md:inline">{t("arrangement.action.open")}</span>
              </Button>
            )}

            {/* Duplicate button — the same Song may occupy several Items.
                Hidden only when the host supplies no duplicate capability;
                disabled while another mutation or an active render owns the
                Item order. */}
            {!readOnly && onDuplicateItem && (
              <Button
                variant="ghost"
                size="icon-sm"
                // Visible on phones (`sm:` is 0px in globals.css); hover-revealed from md up.
                className="shrink-0 opacity-100 md:opacity-0 md:group-hover:opacity-100 focus:opacity-100 transition-opacity"
                onClick={() => onDuplicateItem(item.id)}
                disabled={isDuplicateDisabled || isItemMutationPending}
                aria-label={t("songsets.action.duplicateItem")}
                title={t("songsets.action.duplicateItem")}
                data-testid={`duplicate-item-${item.id}`}
              >
                <Copy className="size-4" />
              </Button>
            )}

            {/* Remove button */}
            {!readOnly && (
              <div className="shrink-0 min-w-[32px] flex justify-end">
                {!confirmRemove ? (
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    className="opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity"
                    onClick={onRequestConfirm}
                    disabled={isRemoving || isItemMutationPending}
                    aria-label={`${t("browse.remove")}${item.song?.title || t("browse.song")}`}
                  >
                    <Trash2 className="size-4 text-destructive" />
                  </Button>
                ) : (
                  <Button
                    variant="destructive"
                    size="sm"
                    className="h-7 px-2 text-xs"
                    onClick={() => onRemove(item.id)}
                    disabled={isRemoving || isItemMutationPending}
                    aria-label={`${t("browse.confirmDelete")}${item.song?.title || t("browse.song")}`}
                  >
                    {t("browse.delete")}
                  </Button>
                )}
              </div>
            )}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

export function SongList({
  items,
  onReorder,
  onRemove,
  onEditTransition,
  onEditArrangement,
  onDuplicateItem,
  readOnly = false,
  className,
  isRemoving = false,
  isItemMutationPending = false,
  isDuplicateDisabled = false,
  songsetId,
  highlightSongId,
  onHighlightConsumed,
  favoriteIds,
  onToggleFavorite,
  boundaryRows,
}: SongListProps) {
  const { t } = useLocale();
  const [localItems, setLocalItems] = useState(items);
  const [previousItems, setPreviousItems] = useState(items);
  // A drag that would stop an in-use Generated Transition from being used
  // asks first; this holds the order the confirmation would commit.
  const [pendingReorder, setPendingReorder] = useState<{
    nextItems: SongListItem[];
    fromIndex: number;
    toIndex: number;
    impact: ReorderImpactEntry[];
  } | null>(null);
  if (items !== previousItems) {
    setPreviousItems(items);
    setLocalItems(items);
    // A parent-driven layout change cannot leave a confirmation armed against
    // an order that no longer exists.
    setPendingReorder(null);
  }
  const [confirmingItemId, setConfirmingItemId] = useState<string | null>(null);
  const dndContextId = useId();
  const [highlightedSongId, setHighlightedSongId] = useState<string | null>(null);

  useEffect(() => {
    if (!confirmingItemId || isRemoving) return;
    const timer = setTimeout(() => setConfirmingItemId(null), 5000);
    return () => clearTimeout(timer);
  }, [confirmingItemId, isRemoving]);

  const resolveSong = useCallback(
    (songId: string) => {
      const item = localItems.find((i) => i.songId === songId);
      if (!item) return null;
      return {
        id: item.songId,
        title: item.song?.title || t("browse.unknownSong"),
        artist: item.song?.composer || item.song?.lyricist || t("browse.unknownArtist"),
        recording: item.recording
          ? {
              hashPrefix: item.recording.hashPrefix,
              contentHash: item.recording.contentHash,
              durationSeconds: item.recording.durationSeconds,
            }
          : null,
      };
    },
    [localItems, t]
  );

  const { playingSongId, previewLoadingSongId, handlePlay: handlePlaySong } = useSongPlayback({
    resolveSong,
    originSongsetId: songsetId,
    noAudioMessage: t("browse.noAudioAvailable"),
    failedToLoadMessage: t("browse.failedToLoadPreview"),
  });

  // Scroll to and highlight the target song when highlightSongId is provided.
  // Uses requestAnimationFrame with a short retry loop to handle drag-and-drop
  // layout shifts and slow hydration reliably. Once the ring is shown and
  // dismissed, onHighlightConsumed is called so the parent can clear the
  // highlight state (decoupled from URL cleanup).
  useEffect(() => {
    if (!highlightSongId) return;

    let raf: number;
    let timeoutId: ReturnType<typeof setTimeout>;
    let attempts = 0;
    const maxAttempts = 20;

    const tryScroll = () => {
      const el = document.querySelector(
        `[data-song-id="${escapeCssSelectorValue(highlightSongId)}"]`
      );
      if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        setHighlightedSongId(highlightSongId);
        dismissTimer = setTimeout(() => {
          setHighlightedSongId(null);
          onHighlightConsumed?.();
        }, 3000);
        return;
      }
      if (++attempts < maxAttempts) {
        timeoutId = setTimeout(() => {
          raf = requestAnimationFrame(tryScroll);
        }, 50);
      } else {
        onHighlightConsumed?.();
      }
    };

    let dismissTimer: ReturnType<typeof setTimeout>;
    raf = requestAnimationFrame(tryScroll);

    return () => {
      cancelAnimationFrame(raf);
      clearTimeout(timeoutId);
      clearTimeout(dismissTimer);
    };
  }, [highlightSongId, onHighlightConsumed]);

  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 8,
      },
    }),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    })
  );

  const handleDragEnd = useCallback(
    (event: DragEndEvent) => {
      const { active, over } = event;
      if (isItemMutationPending) return;
      // An armed confirmation owns the pending order: further drags wait for it.
      if (pendingReorder) return;

      if (over && active.id !== over.id) {
        const oldIndex = localItems.findIndex((item) => item.id === active.id);
        const newIndex = localItems.findIndex((item) => item.id === over.id);
        const newItems = arrayMove(localItems, oldIndex, newIndex);
        const updatedItems = newItems.map((item, index) => ({
          ...item,
          position: index,
        }));
        // Approximate and client-side: only a ready (in-use) take that stops
        // being in use is named, and dnd-kit has already reverted the row, so
        // nothing is applied until the user confirms.
        const impact = describeReorderImpact(localItems, updatedItems);
        if (impact.length > 0) {
          setPendingReorder({ nextItems: updatedItems, fromIndex: oldIndex, toIndex: newIndex, impact });
          return;
        }
        setLocalItems(updatedItems);
        onReorder(updatedItems);
      }
    },
    [onReorder, localItems, isItemMutationPending, pendingReorder]
  );

  if (items.length === 0) {
    return (
      <div className={cn("text-center py-12 border-2 border-dashed rounded-lg", className)}>
        <Music className="size-8 mx-auto text-muted-foreground mb-3" />
        <p className="text-muted-foreground">{t("browse.empty.noSongs")}</p>
        <p className="text-sm text-muted-foreground mt-1">
          {t("browse.empty.tapToAdd")}
        </p>
      </div>
    );
  }

  const renderList = ({ intro, outro }: { intro?: ReactNode; outro?: ReactNode }) => (
    <div className={cn("space-y-2", className)} role="list" aria-label={t("browse.songs")}>
      {intro}
      <DndContext
        id={dndContextId}
        sensors={sensors}
        collisionDetection={closestCenter}
        onDragEnd={handleDragEnd}
      >
        <SortableContext
          items={localItems.map((item) => item.id)}
          strategy={verticalListSortingStrategy}
        >
          {localItems.map((item, index) => (
            <SortableSongItem
              key={item.id}
              item={item}
              index={index}
              onRemove={onRemove}
              onEditTransition={onEditTransition}
              onEditArrangement={onEditArrangement}
              onDuplicateItem={onDuplicateItem}
              readOnly={readOnly}
              isPlaying={playingSongId === item.songId}
              isPreviewLoading={previewLoadingSongId === item.songId}
              onPlaySong={handlePlaySong}
              isConfirming={confirmingItemId === item.id}
              onRequestConfirm={() => setConfirmingItemId(item.id)}
              onCancelConfirm={() => setConfirmingItemId(null)}
              isRemoving={isRemoving}
              isItemMutationPending={isItemMutationPending}
              isDuplicateDisabled={isDuplicateDisabled}
              isHighlighted={highlightedSongId === item.songId}
              favoriteIds={favoriteIds}
              onToggleFavorite={onToggleFavorite}
            />
          ))}
        </SortableContext>
      </DndContext>
      {outro}
    </div>
  );

  /** Row title for the confirmation copy; unknown items read as "Unknown song". */
  const titleOf = (itemId: string | null | undefined) =>
    localItems.find((item) => item.id === itemId)?.song?.title ?? t("browse.unknownSong");

  return (
    <>
      {boundaryRows
        ? <SongsetBoundaryRows {...boundaryRows} items={localItems}>{renderList}</SongsetBoundaryRows>
        : renderList({})}
      {pendingReorder && (
        <AlertDialog
          open
          onOpenChange={(open) => {
            if (!open) setPendingReorder(null);
          }}
        >
          <AlertDialogContent data-testid="reorder-confirm">
            <AlertDialogHeader>
              <AlertDialogTitle>
                {t("songsets.reorder.title")
                  .replace("{song}", titleOf(localItems[pendingReorder.fromIndex]?.id))
                  .replace("{position}", String(pendingReorder.toIndex + 1))}
              </AlertDialogTitle>
              <AlertDialogDescription>{t("songsets.reorder.body")}</AlertDialogDescription>
            </AlertDialogHeader>
            <ul className="space-y-2 text-sm" data-testid="reorder-confirm-list">
              {pendingReorder.impact.map((entry) => (
                <li key={entry.fromItemId}>
                  <span className="font-medium">
                    {titleOf(entry.fromItemId)} → {titleOf(entry.previousToItemId)}
                  </span>
                  <span className="block text-muted-foreground">
                    {entry.outcome === "stale"
                      ? t("songsets.reorder.repaired")
                          .replace("{from}", titleOf(entry.fromItemId))
                          .replace("{to}", titleOf(entry.proposedToItemId))
                      : t("songsets.reorder.endsSet").replace("{from}", titleOf(entry.fromItemId))}
                  </span>
                </li>
              ))}
            </ul>
            <AlertDialogFooter>
              <AlertDialogCancel data-testid="reorder-cancel">
                {t("songsets.reorder.keep")}
              </AlertDialogCancel>
              <AlertDialogAction
                data-testid="reorder-confirm-action"
                onClick={() => {
                  setLocalItems(pendingReorder.nextItems);
                  onReorder(pendingReorder.nextItems);
                  setPendingReorder(null);
                }}
              >
                {t("songsets.reorder.confirm")}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      )}
    </>
  );
}
