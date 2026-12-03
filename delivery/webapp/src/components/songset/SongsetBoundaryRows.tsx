"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Card, CardContent } from "@/components/ui/card";

import { useAudioPlayerContext } from "@/contexts/AudioPlayerContext";
import { useSongsetListen } from "@/contexts/SongsetListenContext";
import { useLocale } from "@/hooks/useLocale";
import type { UseGlueSlotsResult } from "@/hooks/useGlueSlots";
import { buildArrangementTimeline } from "@/lib/arrangements";
import { unlockAudioContext } from "@/lib/audio/audio-context";
import {
  createSongsetAudioSession,
  type SongsetAudioSession,
} from "@/lib/audio/songset-audio";
import type { GlueApiError } from "@/lib/glue/client";
import {
  songsetBoundaries,
  songsetBoundaryRowId,
  type SongsetBoundary,
} from "@/lib/glue/boundary-types";
import type { ResolvedGlueTargetSlots } from "@/lib/glue/resolve";

import { boundaryCrossfade, type EdgeCrossfades } from "@/lib/glue/edge-crossfade";
import { GlueVersionList, type EdgeCrossfadeControls } from "./GlueVersionList";
import type { SongListItem } from "./SongList";

export interface SongsetBoundaryRowsProps {
  songsetId: string;
  disabled: boolean;
  onSelect: (target: SongsetBoundary, takeId: string | null) => Promise<GlueApiError | null>;
  glue: UseGlueSlotsResult;
  standardInFlight?: { used: number; limit: number } | null;
  edgeCrossfade?: EdgeCrossfadeControls;
  revealTarget?: { target: SongsetBoundary; request: number } | null;
}

export function useBoundaryPreview(items: readonly SongListItem[], settings?: EdgeCrossfades) {
  const player = useAudioPlayerContext();
  const listen = useSongsetListen();
  const previewRef = useRef<{ session: SongsetAudioSession; takeId: string; itemId: string } | null>(null);
  const [previewTakeId, setPreviewTakeId] = useState<string | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const stopPreview = useCallback(() => {
    previewRef.current?.session.destroy();
    previewRef.current = null;
    setPreviewTakeId(null);
  }, []);
  useEffect(() => () => { previewRef.current?.session.destroy(); }, []);

  const preview = useCallback(
    (target: SongsetBoundary, slot: ResolvedGlueTargetSlots, takeId: string) => {
      const take = slot.versions.find((version) => version.take?.id === takeId)?.take;
      const item = target === "intro" ? items[0] : items.at(-1);
      if (!take || !item || item.id !== slot.fromItemId) return;
      if (previewRef.current?.takeId === takeId) {
        stopPreview();
        return;
      }
      stopPreview();
      unlockAudioContext();
      listen.close();
      player.stop();
      setPreviewError(null);
      const source = {
        itemId: item.id,
        recordingHashPrefix: item.recording?.hashPrefix || null,
        arrangementSteps: item.arrangementSteps,
        recordingDurationSeconds: item.recording?.durationSeconds,
        recordingSections: item.recording?.sections,
        recordingBeats: item.recording?.beats,
        tempoBpm: item.recording?.tempoBpm,
        [target]: { ...take, edgeMs: boundaryCrossfade(settings, target) },
      };
      const timeline = buildArrangementTimeline([source]);
      const song = timeline.items[0];
      const bar = Math.min(take.seconds, song.durationSeconds);
      const start = target === "intro" ? 0 : song.startSeconds + song.durationSeconds - bar;
      const end = target === "intro" ? song.startSeconds + bar : timeline.totalSeconds;
      const reportFailure = () => {
        if (previewRef.current?.session !== session) return;
        stopPreview();
        setPreviewError(`${target}:${item.id}`);
      };
      const session = createSongsetAudioSession([source], {
        endAtSeconds: end,
        onGlueFailure: reportFailure,
      });
      previewRef.current = { session, takeId, itemId: item.id };
      setPreviewTakeId(takeId);
      session.onStateChange(() => {
        if (previewRef.current?.session === session && session.getTimelinePositionSeconds() >= end) {
          stopPreview();
        }
      });
      void session.startAtSeconds(start).catch(reportFailure);
    },
    [items, listen, player, settings, stopPreview]
  );

  return { preview, previewTakeId, previewError, stopPreview };
}

export function SongsetBoundaryRows({
  songsetId,
  disabled,
  onSelect,
  glue,
  standardInFlight = null,
  items,
  children,
  revealTarget,
  edgeCrossfade,
}: SongsetBoundaryRowsProps & {
  items: readonly SongListItem[];
  children: (rows: Partial<Record<SongsetBoundary, ReactNode>>) => ReactNode;
}) {
  const { preview, previewTakeId, previewError, stopPreview } = useBoundaryPreview(items, edgeCrossfade?.settings);
  const edges = { intro: items[0], outro: items.at(-1) };
  const rows: Partial<Record<SongsetBoundary, ReactNode>> = {};
  for (const target of songsetBoundaries) {
    const edge = edges[target];
    if (!edge) continue;
    const slot = glue.targetFor(target, edge.id);
    if (!slot) continue;
    const refreshPending = slot.fromItemId !== edge.id;
    // Settled and ineligible means the song at this edge has no arrangement.
    // While the version payload is stale, keep the previous row mounted with
    // its expanded state instead of unmounting it and losing the panel.
    if (!refreshPending && edge.arrangementSteps == null) continue;
    const rowKey = `${target}:${slot.fromItemId}`;
    rows[target] = (
      <BoundaryRow
        key={target}
        reveal={revealTarget?.target === target ? revealTarget.request : false}
        songsetId={songsetId}
        target={target}
        slot={slot}
        refreshPending={refreshPending}
        disabled={disabled}
        glue={glue}
        standardInFlight={standardInFlight}
        onSelect={onSelect}
        edgeCrossfade={edgeCrossfade}
        onPreview={(takeId) => preview(target, slot, takeId)}
        previewingTakeId={previewTakeId}
        previewFailed={previewError === rowKey}
        onStopPreview={stopPreview}
      />
    );
  }
  return <>{children(rows)}</>;
}

export function BoundaryRow({
  songsetId,
  target,
  slot,
  refreshPending = false,
  disabled,
  glue,
  standardInFlight,
  onSelect,
  onPreview,
  previewingTakeId,
  previewFailed,
  onStopPreview,
  reveal,
  rowId: customRowId,
  disabledReason,
  arrangementActionsDisabled,
  edgeCrossfade,
}: {
  songsetId: string;
  target: SongsetBoundary;
  slot: ResolvedGlueTargetSlots;
  /** The slot's boundary item no longer matches; versions are being re-read. */
  refreshPending?: boolean;
  disabled: boolean;
  reveal?: boolean | number;
  rowId?: string;
  disabledReason?: string;
  arrangementActionsDisabled?: boolean;
  edgeCrossfade?: EdgeCrossfadeControls;
  glue: UseGlueSlotsResult;
  standardInFlight: { used: number; limit: number } | null;
  onSelect: (target: SongsetBoundary, takeId: string | null) => Promise<GlueApiError | null>;
  onPreview: (takeId: string) => void;
  previewingTakeId: string | null;
  previewFailed: boolean;
  onStopPreview: () => void;
}) {
  const { t } = useLocale();
  const label = t(`glue.boundary.${target}`);
  const rowId = customRowId ?? songsetBoundaryRowId(target);
  const headingId = `${rowId}-versions`;

  const useTake = useCallback(
    async (takeId: string) => {
      onStopPreview();
      return onSelect(target, takeId);
    },
    [onSelect, onStopPreview, target]
  );
  const turnOff = useCallback(async () => {
    onStopPreview();
    return onSelect(target, null);
  }, [onSelect, onStopPreview, target]);

  return (
    <Card
      id={rowId}
      role="listitem"
      tabIndex={-1}
      data-testid={rowId}
      className="scroll-mt-24 gap-0 border-border/50 py-0 transition-colors hover:border-border"
    >
      <CardContent className="p-1">
        <GlueVersionList
          songsetId={songsetId}
          target={slot}
          headingId={headingId}
          title={label}
          reveal={reveal}
          refreshPending={refreshPending}
          refreshFailed={refreshPending && glue.error !== null}
          onRefresh={() => void glue.refresh()}
          arrangementActionsDisabled={arrangementActionsDisabled}
          quota={glue.quota}
          standardInFlight={standardInFlight}
          generateDisabled={disabled || glue.isGenerating(target, slot.fromItemId)}
          generateDisabledReason={disabled ? disabledReason ?? t("glue.slots.waitForSave") : null}
          onPreview={onPreview}
          edgeCrossfade={edgeCrossfade && {
            ...edgeCrossfade,
            disabled: disabled || edgeCrossfade.disabled,
            onSave: (edit) => {
              onStopPreview();
              return edgeCrossfade.onSave(edit);
            },
          }}
          previewingTakeId={previewingTakeId}
          pendingGenerate={glue.isGenerating(target, slot.fromItemId)}
          historyStatus={glue.historyStatusFor(slot.history?.jobId)}
          onGenerate={async (args) => {
            return glue.generate({
              target,
              fromItemId: slot.fromItemId,
              beats: args.beats,
              mode: args.mode,
              ...(args.expectedDescriptorKey
                ? { expectedDescriptorKey: args.expectedDescriptorKey }
                : {}),
            });
          }}
          onUse={useTake}
          onTurnOff={turnOff}
          onDelete={glue.deleteVersion}
          onCancel={glue.cancelJob}
          onFinish={glue.finishJob}
          onRetryPaid={glue.retryPaidJob}
          onRedispatch={glue.redispatchJob}
          isJobPending={glue.isJobPending}
        />
        {previewFailed && (
          <p className="text-sm text-destructive" role="alert">
            {t("glue.boundary.previewFailed")}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
