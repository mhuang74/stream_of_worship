import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { EdgeCrossfadeControls } from "@/components/songset/GlueVersionList";
import { SongList, type SongListItem } from "@/components/songset/SongList";
import { createSongsetAudioSession } from "@/lib/audio/songset-audio";
import type { UseGlueSlotsResult } from "@/hooks/useGlueSlots";
import type { ResolvedGlueSlot, ResolvedGlueTargetSlots } from "@/lib/glue/resolve";
import { renderWithLocale as render } from "@/test/render";

vi.mock("@/lib/audio/songset-audio", () => ({ createSongsetAudioSession: vi.fn() }));
vi.mock("@/lib/audio/audio-context", () => ({ unlockAudioContext: vi.fn() }));
vi.mock("@/contexts/AudioPlayerContext", () => ({ useAudioPlayerContext: () => ({ stop: vi.fn() }) }));
vi.mock("@/contexts/SongsetListenContext", () => ({ useSongsetListen: () => ({ close: vi.fn() }) }));
vi.mock("@/hooks/useSongPlayback", () => ({ useSongPlayback: () => ({}) }));

const arranged: SongListItem = {
  id: "arranged",
  songId: "song",
  position: 0,
  song: null,
  recording: { contentHash: "abc", hashPrefix: "ab", durationSeconds: 40, tempoBpm: 120, musicalKey: null },
  gapBeats: 2,
  crossfadeEnabled: 0,
  keyShiftSemitones: 0,
  tempoRatio: 1,
  arrangementSteps: JSON.stringify({
    version: 1,
    steps: [{ sectionIndex: 0, label: "Verse", startSeconds: 4, endSeconds: 16 }],
  }),
  arrangedDurationSeconds: 12,
  arrangementAnalysisAvailable: true,
};

const take: NonNullable<ResolvedGlueSlot["take"]> = {
  id: "take-1",
  seconds: 4,
  createdAt: "2026-11-22T10:00:00.000Z",
  status: "ready",
  stale: false,
};

const slot: ResolvedGlueSlot = {
  jobId: "job-1",
  mode: "standard",
  beats: 8,
  phase: "ready",
  active: false,
  elapsedSeconds: 30,
  createdAt: "2026-11-22T10:00:00.000Z",
  errorCode: null,
  errorDetail: null,
  take,
  inUse: false,
};

function targetSlots(target: "intro" | "outro"): ResolvedGlueTargetSlots {
  return {
    target,
    fromItemId: arranged.id,
    toItemId: null,
    inUseTakeId: null,
    versions: [slot],
    history: null,
    unavailableReason: null,
  };
}

const onSelect = vi.fn().mockResolvedValue(null);

function fakeGlue(): UseGlueSlotsResult {
  return {
    targets: [targetSlots("intro"), targetSlots("outro")],
    quota: {
      fast: { limit: 2, used: 0, remaining: 2, resetAt: null },
      standard: { limit: 10, used: 0, remaining: 10, resetAt: null },
    },
    standardInFlight: { used: 0, limit: 6 },
    loading: false,
    refreshing: false,
    error: null,
    failures: 0,
    canRefresh: false,
    activeCount: 0,
    readyCount: 2,
    summary: null,
    refresh: vi.fn(),
    targetFor: (target: "intro" | "outro") =>
      target === "intro" || target === "outro" ? targetSlots(target) : null,
    historyStatusFor: () => null,
    generate: vi.fn(),
    cancelJob: vi.fn(),
    deleteVersion: vi.fn(),
    finishJob: vi.fn(),
    retryPaidJob: vi.fn(),
    redispatchJob: vi.fn(),
    isGenerating: () => true,
    isJobPending: () => false,
  } as unknown as UseGlueSlotsResult;
}

function list(items: SongListItem[], edgeCrossfade?: EdgeCrossfadeControls) {
  return (
    <SongList
      items={items}
      onReorder={vi.fn()}
      onRemove={vi.fn()}
      boundaryRows={{
        songsetId: "set",
        disabled: false,
        onSelect,
        edgeCrossfade,
        glue: fakeGlue(),
        standardInFlight: { used: 0, limit: 6 },
      }}
    />
  );
}

describe("SongsetBoundaryRows with version slots", () => {
  beforeEach(() => vi.clearAllMocks());

  it("places Intro and Outro around the arranged edge item", () => {
    const { rerender } = render(list([arranged]));
    const intro = screen.getByTestId("songset-intro");
    const song = document.querySelector('[data-song-id="song"]')!;
    const outro = screen.getByTestId("songset-outro");
    expect(intro.compareDocumentPosition(song) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(song.compareDocumentPosition(outro) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    rerender(list([{ ...arranged, arrangementSteps: null }]));
    expect(screen.queryByTestId("songset-intro")).toBeNull();
    expect(screen.queryByTestId("songset-outro")).toBeNull();
  });

  it("persists Use and previews the candidate through the arranged timeline", async () => {
    const startAtSeconds = vi.fn().mockResolvedValue(undefined);
    vi.mocked(createSongsetAudioSession).mockReturnValue({
      startAtSeconds,
      onStateChange: vi.fn(),
      getTimelinePositionSeconds: () => 0,
      destroy: vi.fn(),
    } as never);

    const onSave = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(list([arranged], { onSave, settings: {} }));
    const row = within(screen.getByTestId("songset-intro"));
    fireEvent.click(row.getByTestId("glue-toggle-intro"));
    fireEvent.click(row.getByRole("button", { name: "Use" }));
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith("intro", "take-1"));

    fireEvent.click(row.getByRole("button", { name: "Preview" }));
    expect(createSongsetAudioSession).toHaveBeenCalledWith(
      [expect.objectContaining({ intro: { ...take, edgeMs: 30 } })],
      expect.objectContaining({ endAtSeconds: expect.closeTo(7.97) })
    );
    expect(startAtSeconds).toHaveBeenCalledWith(0);

    const length = row.getByRole("combobox", { name: "Into the recording" });
    expect(row.getAllByRole("combobox")).toHaveLength(1);
    expect(length).toHaveValue("30");
    fireEvent.change(length, { target: { value: "120" } });
    expect(onSave).toHaveBeenCalledWith({ target: "intro", side: "exit", milliseconds: 120 });

    rerender(list([arranged], { onSave, settings: { intro: 120 } }));
    fireEvent.click(row.getByRole("button", { name: "Preview" }));
    expect(createSongsetAudioSession).toHaveBeenLastCalledWith(
      [expect.objectContaining({ intro: { ...take, edgeMs: 120 } })],
      expect.objectContaining({ endAtSeconds: expect.closeTo(7.88) })
    );
  });
});
