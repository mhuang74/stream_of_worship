import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SongList, type SongListItem } from "@/components/songset/SongList";
import type { SongsetBoundary } from "@/lib/glue/boundary-types";
import type { ResolvedGlueTakeOption, ResolvedSongsetBoundary } from "@/lib/glue/resolve";
import { renderWithLocale as render } from "@/test/render";

const { createSession, fetchJobs } = vi.hoisted(() => ({
  createSession: vi.fn(),
  fetchJobs: vi.fn().mockResolvedValue({ ok: false }),
}));
vi.mock("@/lib/audio/songset-audio", () => ({ createSongsetAudioSession: createSession }));
vi.mock("@/lib/audio/audio-context", () => ({ unlockAudioContext: vi.fn() }));
vi.mock("@/contexts/AudioPlayerContext", () => ({ useAudioPlayerContext: () => ({ stop: vi.fn() }) }));
vi.mock("@/contexts/SongsetListenContext", () => ({ useSongsetListen: () => ({ close: vi.fn() }) }));
vi.mock("@/hooks/useSongPlayback", () => ({ useSongPlayback: () => ({}) }));
vi.mock("@/hooks/useGlueJob", () => ({ useGlueJob: () => ({ status: null, terminal: false }) }));
vi.mock("@/lib/glue/client", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/glue/client")>(),
  fetchActiveGlueJobs: fetchJobs,
}));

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
    version: 1, steps: [{ sectionIndex: 0, label: "Verse", startSeconds: 4, endSeconds: 16 }],
  }),
  arrangedDurationSeconds: 12,
  arrangementAnalysisAvailable: true,
};
const untouched = { ...arranged, id: "untouched", songId: "other", arrangementSteps: null };

const saved: ResolvedGlueTakeOption = {
  id: "new", ordinal: 2, seconds: 4, beats: 8, r2Key: "audio.wav",
  descriptorKey: "descriptor", status: "ok", reasons: [], createdAt: "2026-11-22T10:00:00Z",
};
const legacy = { ...saved, id: "legacy", ordinal: 1, beats: null };

function boundary(target: SongsetBoundary, overrides: Partial<ResolvedSongsetBoundary> = {}): ResolvedSongsetBoundary {
  return {
    target, fromItemId: arranged.id, toItemId: arranged.id, eligible: true, suspended: false,
    previewBarSeconds: 2, glueEnabled: false, glueBeats: 8, state: "disabled",
    descriptorKey: "descriptor", selectedTake: null, staleTake: null, staleChange: null,
    availableTakes: [], activeJob: null, quote: null, quotaLimit: 5, quotaUsed: 0,
    quotaRemaining: 5, quotaResetAt: null, expectedFromUpdatedAt: null, expectedToUpdatedAt: null,
    unavailableReason: null, ...overrides,
  };
}

const ready = { glueEnabled: true, state: "ready", selectedTake: saved, availableTakes: [legacy, saved] } as const;
const onSave = vi.fn().mockResolvedValue(undefined);

function list(items: SongListItem[], boundaries?: ResolvedSongsetBoundary[]) {
  return (
    <SongList items={items} onReorder={vi.fn()} onRemove={vi.fn()}
      boundaryRows={boundaries && { songsetId: "set", boundaries, disabled: false, onSave, onRefresh: vi.fn() }}
    />
  );
}

describe("generated songset rows", () => {
  beforeEach(() => vi.clearAllMocks());

  it("puts the rows on either side of one song and enables each independently", async () => {
    const { rerender } = render(list([arranged], [boundary("intro"), boundary("outro")]));
    const rows = screen.getAllByRole("listitem");
    expect(rows.map((row) => row.id)).toEqual(["songset-intro", "", "songset-outro"]);
    expect(rows[1]).toHaveAttribute("data-song-id", arranged.songId);
    const intro = within(rows[0]);
    const outro = within(rows[2]);
    expect(outro.getByRole("switch", { name: "Generated Songset Outro" })).not.toBeChecked();
    expect(intro.queryByLabelText("Length in Beats")).toBeNull();
    fireEvent.click(intro.getByRole("switch", { name: "Generated Songset Intro" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith("intro", { enabled: true }));

    rerender(list([arranged], [boundary("intro", { glueEnabled: true }), boundary("outro")]));
    expect(intro.getByLabelText("Length in Beats")).toHaveValue("8");
    expect(intro.getByLabelText("Previous versions")).toBeDisabled();
    expect(intro.getByRole("button", { name: "Preview" })).toBeDisabled();
    expect(intro.getByRole("button", { name: "Generate" })).toBeEnabled();
    expect(outro.queryByLabelText("Length in Beats")).toBeNull();
  });

  it("rechecks the edges on reorder, reset, removal and an empty list", () => {
    const boundaries = [boundary("intro"), boundary("outro")];
    const { rerender } = render(list([arranged, untouched], boundaries));
    expect(screen.getByTestId("songset-intro")).toBeInTheDocument();
    expect(screen.queryByTestId("songset-outro")).toBeNull();
    rerender(list([untouched, arranged], boundaries));
    expect(screen.queryByTestId("songset-intro")).toBeNull();
    expect(screen.getByTestId("songset-outro")).toBeInTheDocument();
    rerender(list([untouched, { ...arranged, arrangementSteps: null }], boundaries));
    expect(screen.queryByTestId("songset-outro")).toBeNull();
    rerender(list([arranged], boundaries));
    expect(screen.getByTestId("songset-intro")).toBeInTheDocument();
    expect(screen.getByTestId("songset-outro")).toBeInTheDocument();
    rerender(list([], boundaries));
    expect(screen.queryByTestId("songset-intro")).toBeNull();
    expect(screen.queryByTestId("songset-outro")).toBeNull();
  });

  it.each([
    ["intro", 0, 6],
    ["outro", 10, 16],
  ] as const)("labels and restores versions and previews the %s with one bar", async (target, start, end) => {
    const startAtSeconds = vi.fn().mockResolvedValue(undefined);
    createSession.mockReturnValue({ startAtSeconds, onStateChange: vi.fn(), destroy: vi.fn() });
    const resolved = boundary(target, { ...ready, availableTakes: [...ready.availableTakes] });
    const { rerender } = render(list([arranged], [resolved]));
    const row = within(screen.getByTestId(`songset-${target}`));
    const versions = row.getByLabelText("Previous versions");
    expect(versions).toBeEnabled();
    expect(versions).toHaveValue(saved.id);
    expect(row.getByRole("option", { name: "Version 2 · 8 beats" })).toBeInTheDocument();
    expect(row.getByRole("option", { name: "Version 1", exact: true })).toBeInTheDocument();
    fireEvent.change(versions, { target: { value: legacy.id } });
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(target, { takeId: legacy.id }));

    rerender(list([arranged], [{ ...resolved, selectedTake: legacy }]));
    expect(versions).toHaveValue(legacy.id);
    fireEvent.click(row.getByRole("button", { name: "Preview" }));
    expect(createSession).toHaveBeenCalledWith(
      [expect.objectContaining({ [target]: legacy })],
      expect.objectContaining({ endAtSeconds: end }),
    );
    expect(startAtSeconds).toHaveBeenCalledWith(start);
  });
});
