import { describe, it, expect, beforeEach, vi } from "vitest";
import {
  computeRenderState,
  getSongset,
  createSongset,
  updateSongset,
  deleteSongset,
  addSongsetItem,
  deleteSongsetItem,
  reorderSongsetItems,
  SongsetRenderValidationError,
  listSongsetSummaries,
  getSongsetEditorData,
  getRenderPageData,
  mapRenderStateFromSnapshot,
} from "@/lib/db/songsets";
import { db } from "@/db";
import { mutationDb } from "@/db/mutation-db";
import { recordings, songsetItems, songsets } from "@/db/schema";

/* eslint-disable @typescript-eslint/no-explicit-any */

// The real songsets module imports the Pool-backed mutation client; stub it so
// these tests never require a database URL.
vi.mock("@/db/mutation-db", () => ({ mutationDb: { transaction: vi.fn() } }));

vi.mock("@/db", () => ({
  db: {
    query: {
      songsets: {
        findFirst: vi.fn(),
        findMany: vi.fn(),
      },
      renderJobs: {
        findFirst: vi.fn(),
        findMany: vi.fn(),
      },
      songsetItems: {
        findFirst: vi.fn(),
        findMany: vi.fn(),
      },
      userSettings: {
        findFirst: vi.fn(),
      },
    },
    select: vi.fn(),
    selectDistinct: vi.fn(),
    insert: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    batch: vi.fn(),
  },
}));

vi.mock("drizzle-orm", async (importOriginal) => {
  const actual = await importOriginal<typeof import("drizzle-orm")>();
  return {
    ...actual,
    eq: vi.fn(),
    and: vi.fn(),
    desc: vi.fn(),
    gt: vi.fn(),
    sql: vi.fn((str: string) => str),
    asc: vi.fn(),
  };
});

vi.mock("nanoid", () => ({
  nanoid: vi.fn(() => "test-id"),
}));

function createSelectChain(rows: any[]) {
  const promise = Promise.resolve(rows);

  const chain: any = {};
  const terminalMethods = {
    groupBy: () => chain,
    orderBy: () => chain,
    limit: () => chain,
    offset: () => chain,
    then: (cb: any) => promise.then(cb),
  };

  Object.assign(chain, terminalMethods, {
    from: () => chain,
    innerJoin: () => chain,
    leftJoin: () => chain,
    where: () => chain,
  });

  for (const method of [
    "from",
    "innerJoin",
    "leftJoin",
    "where",
    "groupBy",
    "orderBy",
    "limit",
    "offset",
  ]) {
    chain[method] = vi.fn().mockReturnValue(chain);
  }
  chain.then = (cb: any) => promise.then(cb);

  return { from: vi.fn().mockReturnValue(chain) };
}

describe("mapRenderStateFromSnapshot", () => {
  it("returns unrendered when no latestRenderJobId", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: null,
        lastFailedRenderJobId: null,
        latestJobStatus: null,
        latestJobCompletedAt: null,
      })
    ).toBe("unrendered");
  });

  it("returns unrendered when no latestJobStatus", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: null,
        latestJobCompletedAt: null,
      })
    ).toBe("unrendered");
  });

  it("returns rendering when status is queued", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: "queued",
        latestJobCompletedAt: null,
      })
    ).toBe("rendering");
  });

  it("returns rendering when status is running", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: "running",
        latestJobCompletedAt: null,
      })
    ).toBe("rendering");
  });

  it("returns failed when status is failed", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: "failed",
        latestJobCompletedAt: null,
      })
    ).toBe("failed");
  });

  it("returns failed when lastFailedRenderJobId matches latestRenderJobId", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: "job-1",
        latestJobStatus: "completed",
        latestJobCompletedAt: new Date(),
      })
    ).toBe("failed");
  });

  it("returns stale when latestItemUpdatedAt > latestJobCompletedAt", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: "completed",
        latestJobCompletedAt: new Date("2024-01-01"),
        latestItemUpdatedAt: new Date("2024-01-02"),
      })
    ).toBe("stale");
  });

  it("returns fresh when completed and no newer items", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: "completed",
        latestJobCompletedAt: new Date("2024-01-02"),
        latestItemUpdatedAt: new Date("2024-01-01"),
      })
    ).toBe("fresh");
  });

  it("returns fresh when completed and no latestItemUpdatedAt", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: "completed",
        latestJobCompletedAt: new Date("2024-01-01"),
        latestItemUpdatedAt: null,
      })
    ).toBe("fresh");
  });

  it("returns unrendered for unknown status", () => {
    expect(
      mapRenderStateFromSnapshot({
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        latestJobStatus: "unknown",
        latestJobCompletedAt: null,
      })
    ).toBe("unrendered");
  });
});

describe("listSongsetSummaries", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns songsets with aggregated itemCount, durationSeconds, renderState", async () => {
    const mockRows = [
      {
        id: "ss-1",
        name: "Test",
        description: null,
        createdAt: new Date("2024-01-01"),
        updatedAt: new Date("2024-01-02"),
        latestRenderJobId: null,
        lastFailedRenderJobId: null,
        lastCompletedRenderJobId: null,
        itemCount: 3,
        itemDurationInputs: [
          { arrangementSteps: null, durationSeconds: 40, gapBeats: 2, crossfadeEnabled: 0, crossfadeDurationSeconds: null, tempoBpm: 120 },
          { arrangementSteps: null, durationSeconds: 40, gapBeats: 2, crossfadeEnabled: 0, crossfadeDurationSeconds: null, tempoBpm: 120 },
          { arrangementSteps: null, durationSeconds: 40, gapBeats: 2, crossfadeEnabled: 0, crossfadeDurationSeconds: null, tempoBpm: 120 },
        ],
        latestItemUpdatedAt: null,
        latestJobStatus: null,
        latestJobCompletedAt: null,
      },
    ];

    const chain = createSelectChain(mockRows);
    vi.mocked(db.select).mockReturnValue(chain as any);

    const countChain = createSelectChain([{ count: 1 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.songsets).toHaveLength(1);
    expect(result.songsets[0].itemCount).toBe(3);
    // Arranged total is computed in TypeScript from the JSON aggregate:
    // 40 + 1s gap + 40 + 1s gap + 40 at 120 BPM (2 beats = 1s).
    expect(result.songsets[0].durationSeconds).toBeCloseTo(122);
    expect(result.songsets[0].renderState).toBe("unrendered");
  });

  it("sums repeated arrangement Steps and returns null for invalid JSON", async () => {
    const arrangedSteps = JSON.stringify({
      version: 1,
      steps: [
        { sectionIndex: 0, label: "intro", startSeconds: 0, endSeconds: 5 },
        { sectionIndex: 0, label: "intro", startSeconds: 0, endSeconds: 5 },
      ],
    });
    const mockRows = [
      {
        id: "ss-arranged",
        name: "Arranged",
        description: null,
        createdAt: new Date(),
        updatedAt: new Date(),
        latestRenderJobId: null,
        lastFailedRenderJobId: null,
        lastCompletedRenderJobId: null,
        itemCount: 1,
        itemDurationInputs: [
          { arrangementSteps: arrangedSteps, durationSeconds: 300, gapBeats: 2, crossfadeEnabled: 0, crossfadeDurationSeconds: null, tempoBpm: 120 },
        ],
        latestItemUpdatedAt: null,
        latestJobStatus: null,
        latestJobCompletedAt: null,
      },
      {
        id: "ss-invalid",
        name: "Invalid",
        description: null,
        createdAt: new Date(),
        updatedAt: new Date(),
        latestRenderJobId: null,
        lastFailedRenderJobId: null,
        lastCompletedRenderJobId: null,
        itemCount: 1,
        itemDurationInputs: [
          { arrangementSteps: "{not json", durationSeconds: 300, gapBeats: 2, crossfadeEnabled: 0, crossfadeDurationSeconds: null, tempoBpm: 120 },
        ],
        latestItemUpdatedAt: null,
        latestJobStatus: null,
        latestJobCompletedAt: null,
      },
    ];

    const chain = createSelectChain(mockRows);
    const countChain = createSelectChain([{ count: 2 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.songsets[0].durationSeconds).toBe(10);
    expect(result.songsets[1].durationSeconds).toBeNull();
  });

  it("returns total count from separate count query", async () => {
    const chain = createSelectChain([]);
    const countChain = createSelectChain([{ count: 42 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.total).toBe(42);
  });

  it("applies limit and offset", async () => {
    const chain = createSelectChain([]);
    const countChain = createSelectChain([{ count: 0 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    await listSongsetSummaries(1, 10, 5);

    expect(db.select).toHaveBeenCalled();
  });

  it("maps renderState via mapRenderStateFromSnapshot", async () => {
    const mockRows = [
      {
        id: "ss-1",
        name: "Rendering",
        description: null,
        createdAt: new Date(),
        updatedAt: new Date(),
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: null,
        lastCompletedRenderJobId: null,
        itemCount: 1,
        durationSeconds: null,
        latestItemUpdatedAt: null,
        latestJobStatus: "running",
        latestJobCompletedAt: null,
      },
    ];

    const chain = createSelectChain(mockRows);
    const countChain = createSelectChain([{ count: 1 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.songsets[0].renderState).toBe("rendering");
  });

  it("filters out deleted recordings in aggregation", async () => {
    const mockRows = [
      {
        id: "ss-1",
        name: "Test",
        description: null,
        createdAt: new Date(),
        updatedAt: new Date(),
        latestRenderJobId: null,
        lastFailedRenderJobId: null,
        lastCompletedRenderJobId: null,
        itemCount: 2,
        durationSeconds: 60,
        latestItemUpdatedAt: null,
        latestJobStatus: null,
        latestJobCompletedAt: null,
        renderErrorMessage: null,
        latestJobStartedAt: null,
        latestJobCreatedAt: null,
      },
    ];

    const chain = createSelectChain(mockRows);
    const countChain = createSelectChain([{ count: 1 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.songsets[0].itemCount).toBe(2);
  });

  it("returns sanitized failure fields for a latest failed job", async () => {
    const startedAt = new Date("2024-06-15T10:30:00Z");
    const mockRows = [
      {
        id: "ss-1",
        name: "Failed Songset",
        description: null,
        createdAt: new Date(),
        updatedAt: new Date(),
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: "job-1",
        lastCompletedRenderJobId: null,
        itemCount: 1,
        durationSeconds: 120,
        latestItemUpdatedAt: null,
        latestJobStatus: "failed",
        latestJobCompletedAt: null,
        renderErrorMessage: "FFmpeg crashed",
        latestJobStartedAt: startedAt,
        latestJobCreatedAt: new Date("2024-06-15T10:00:00Z"),
      },
    ];

    const chain = createSelectChain(mockRows);
    const countChain = createSelectChain([{ count: 1 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.songsets[0].renderState).toBe("failed");
    expect(result.songsets[0].renderErrorMessage).toBe("FFmpeg crashed");
    expect(result.songsets[0].failedAt).toEqual(startedAt);
  });

  it("returns failedAt from createdAt when startedAt is null", async () => {
    const createdAt = new Date("2024-06-15T10:00:00Z");
    const mockRows = [
      {
        id: "ss-1",
        name: "Failed Songset",
        description: null,
        createdAt: new Date(),
        updatedAt: new Date(),
        latestRenderJobId: "job-1",
        lastFailedRenderJobId: "job-1",
        lastCompletedRenderJobId: null,
        itemCount: 1,
        durationSeconds: 120,
        latestItemUpdatedAt: null,
        latestJobStatus: "failed",
        latestJobCompletedAt: null,
        renderErrorMessage: "Error",
        latestJobStartedAt: null,
        latestJobCreatedAt: createdAt,
      },
    ];

    const chain = createSelectChain(mockRows);
    const countChain = createSelectChain([{ count: 1 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.songsets[0].failedAt).toEqual(createdAt);
  });

  it("returns null failure fields for non-failed states even when prior failures exist", async () => {
    const mockRows = [
      {
        id: "ss-1",
        name: "Fresh Songset",
        description: null,
        createdAt: new Date(),
        updatedAt: new Date(),
        latestRenderJobId: "job-2",
        lastFailedRenderJobId: "job-1",
        lastCompletedRenderJobId: "job-2",
        itemCount: 1,
        durationSeconds: 120,
        latestItemUpdatedAt: null,
        latestJobStatus: "completed",
        latestJobCompletedAt: new Date("2024-06-16T10:30:00Z"),
        renderErrorMessage: "Old error from job-1",
        latestJobStartedAt: new Date("2024-06-16T10:00:00Z"),
        latestJobCreatedAt: new Date("2024-06-16T09:00:00Z"),
      },
    ];

    const chain = createSelectChain(mockRows);
    const countChain = createSelectChain([{ count: 1 }]);
    vi.mocked(db.select)
      .mockReturnValueOnce(chain as any)
      .mockReturnValueOnce(countChain as any);

    const result = await listSongsetSummaries(1, 50, 0);

    expect(result.songsets[0].renderState).toBe("fresh");
    expect(result.songsets[0].renderErrorMessage).toBeNull();
    expect(result.songsets[0].failedAt).toBeNull();
  });
});

describe("getSongsetEditorData", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns songset with items including markedLineCount", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      latestJobStatus: null,
      latestJobCompletedAt: null,
    };

    const itemRows = [
      {
        id: "item-1",
        songId: "song-1",
        recordingHashPrefix: "abc",
        position: 0,
        gapBeats: null,
        crossfadeEnabled: null,
        crossfadeDurationSeconds: null,
        keyShiftSemitones: null,
        tempoRatio: null,
        updatedAt: new Date(),
        songTitle: "Song A",
        composer: null,
        lyricist: null,
        albumName: null,
        songMusicalKey: null,
        recordingContentHash: "hash1",
        durationSeconds: 180,
        tempoBpm: 100,
        recordingMusicalKey: "C",
        r2AudioUrl: "https://r2.example.com/audio",
        recordingDeletedAt: null,
        markedLineCount: 5,
      },
    ];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    const result = await getSongsetEditorData("ss-1", 1);

    expect(result).not.toBeNull();
    expect(result!.items).toHaveLength(1);
    expect(result!.items[0].markedLineCount).toBe(5);
  });

  it("returns null when songset not found", async () => {
    const songsetChain = createSelectChain([]);
    vi.mocked(db.select).mockReturnValue(songsetChain as any);

    const result = await getSongsetEditorData("nonexistent", 1);

    expect(result).toBeNull();
  });

  it("filters out items with deleted recordings", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      latestJobStatus: null,
      latestJobCompletedAt: null,
    };

    const itemRows = [
      {
        id: "item-1",
        songId: "song-1",
        recordingHashPrefix: "abc",
        position: 0,
        gapBeats: null,
        crossfadeEnabled: null,
        crossfadeDurationSeconds: null,
        keyShiftSemitones: null,
        tempoRatio: null,
        updatedAt: new Date(),
        songTitle: "Song A",
        composer: null,
        lyricist: null,
        albumName: null,
        songMusicalKey: null,
        recordingContentHash: "hash1",
        durationSeconds: 180,
        tempoBpm: 100,
        recordingMusicalKey: "C",
        r2AudioUrl: "https://r2.example.com/audio",
        recordingDeletedAt: new Date(),
        markedLineCount: 0,
      },
    ];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    const result = await getSongsetEditorData("ss-1", 1);

    expect(result).not.toBeNull();
    expect(result!.items).toHaveLength(0);
    expect(result!.deletedItemCount).toBe(1);
  });

  it("computes renderState from snapshot fields", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: "job-1",
      latestJobStatus: "completed",
      latestJobCompletedAt: new Date("2024-01-02"),
    };

    const itemRows = [
      {
        id: "item-1",
        songId: "song-1",
        recordingHashPrefix: null,
        position: 0,
        gapBeats: null,
        crossfadeEnabled: null,
        crossfadeDurationSeconds: null,
        keyShiftSemitones: null,
        tempoRatio: null,
        updatedAt: new Date("2024-01-01"),
        songTitle: "Song A",
        composer: null,
        lyricist: null,
        albumName: null,
        songMusicalKey: null,
        recordingContentHash: null,
        durationSeconds: null,
        tempoBpm: null,
        recordingMusicalKey: null,
        r2AudioUrl: null,
        recordingDeletedAt: null,
        markedLineCount: 0,
      },
    ];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    const result = await getSongsetEditorData("ss-1", 1);

    expect(result!.renderState).toBe("fresh");
  });

  it("durationSeconds sums only visible items", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      latestJobStatus: null,
      latestJobCompletedAt: null,
    };

    const itemRows = [
      {
        id: "item-1",
        songId: "song-1",
        recordingHashPrefix: "abc",
        position: 0,
        gapBeats: null,
        crossfadeEnabled: null,
        crossfadeDurationSeconds: null,
        keyShiftSemitones: null,
        tempoRatio: null,
        updatedAt: new Date(),
        songTitle: "Song A",
        composer: null,
        lyricist: null,
        albumName: null,
        songMusicalKey: null,
        recordingContentHash: "hash1",
        durationSeconds: 100,
        tempoBpm: null,
        recordingMusicalKey: null,
        r2AudioUrl: null,
        recordingDeletedAt: null,
        markedLineCount: 0,
      },
      {
        id: "item-2",
        songId: "song-2",
        recordingHashPrefix: "def",
        position: 1,
        gapBeats: null,
        crossfadeEnabled: null,
        crossfadeDurationSeconds: null,
        keyShiftSemitones: null,
        tempoRatio: null,
        updatedAt: new Date(),
        songTitle: "Song B",
        composer: null,
        lyricist: null,
        albumName: null,
        songMusicalKey: null,
        recordingContentHash: "hash2",
        durationSeconds: 200,
        tempoBpm: null,
        recordingMusicalKey: null,
        r2AudioUrl: null,
        recordingDeletedAt: new Date(),
        markedLineCount: 0,
      },
    ];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    const result = await getSongsetEditorData("ss-1", 1);

    expect(result!.durationSeconds).toBe(100);
  });

  it("returns sanitized failure fields for a latest failed job", async () => {
    const startedAt = new Date("2024-06-15T10:30:00Z");
    const songsetRow = {
      id: "ss-1",
      name: "Failed Songset",
      description: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: "job-1",
      lastCompletedRenderJobId: null,
      latestJobStatus: "failed",
      latestJobCompletedAt: null,
      renderErrorMessage: "FFmpeg crashed",
      latestJobStartedAt: startedAt,
      latestJobCreatedAt: new Date("2024-06-15T10:00:00Z"),
    };

    const itemRows: any[] = [];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    const result = await getSongsetEditorData("ss-1", 1);

    expect(result!.renderState).toBe("failed");
    expect(result!.renderErrorMessage).toBe("FFmpeg crashed");
    expect(result!.failedAt).toEqual(startedAt);
  });

  it("returns null failure fields for non-failed states", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Fresh Songset",
      description: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: "job-2",
      lastFailedRenderJobId: "job-1",
      lastCompletedRenderJobId: "job-2",
      latestJobStatus: "completed",
      latestJobCompletedAt: new Date("2024-06-16T10:30:00Z"),
      renderErrorMessage: "Old error from job-1",
      latestJobStartedAt: new Date("2024-06-16T10:00:00Z"),
      latestJobCreatedAt: new Date("2024-06-16T09:00:00Z"),
    };

    const itemRows: any[] = [];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    const result = await getSongsetEditorData("ss-1", 1);

    expect(result!.renderState).toBe("fresh");
    expect(result!.renderErrorMessage).toBeNull();
    expect(result!.failedAt).toBeNull();
  });
});

describe("getRenderPageData", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns songset summary, userSettings, latestJob, previousCompletedJob", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: "desc",
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: "job-2",
      latestJobStatus: "completed",
      latestJobCompletedAt: new Date("2024-01-02"),
    };

    const itemRows = [
      {
        id: "item-1",
        songId: "song-a",
        songTitle: "Song A",
        markedLineCount: 3,
        recordingDeletedAt: null,
        recordingDurationSeconds: 180,
        updatedAt: new Date("2024-01-01"),
      },
    ];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    vi.mocked(db.query.userSettings.findFirst).mockResolvedValue({
      defaultVideoTemplate: "midnight",
      defaultResolution: "720p",
      defaultFontSizePreset: "M",
      defaultFontFamily: "noto_serif_tc",
    } as any);

    vi.mocked(db.query.renderJobs.findFirst)
      .mockResolvedValueOnce({
        id: "job-1",
        status: "completed",
        createdAt: new Date(),
        elapsedSeconds: 10,
        estimatedTotalSeconds: 20,
        template: "midnight",
        resolution: "720p",
        audioEnabled: true,
        videoEnabled: true,
        fontFamily: "noto_serif_tc",
        fontSizePreset: "M",
        includeTitleCard: false,
        titleCardDurationSeconds: null,
        titleCardLines: null,
        mp3R2Key: null,
        mp4R2Key: null,
        chaptersR2Key: null,
      } as any)
      .mockResolvedValueOnce({
        id: "job-2",
        status: "completed",
        createdAt: new Date(),
        elapsedSeconds: 10,
        estimatedTotalSeconds: 20,
        template: "midnight",
        resolution: "720p",
        audioEnabled: true,
        videoEnabled: true,
        fontFamily: "noto_serif_tc",
        fontSizePreset: "M",
        includeTitleCard: false,
        titleCardDurationSeconds: null,
        titleCardLines: null,
        mp3R2Key: null,
        mp4R2Key: null,
        chaptersR2Key: null,
      } as any);

    const result = await getRenderPageData("ss-1", 1);

    expect(result).not.toBeNull();
    expect(result!.songset.id).toBe("ss-1");
    expect(result!.songset.markedLineCount).toBe(3);
    expect(result!.songset.songs).toEqual([{ id: "song-a", title: "Song A" }]);
    expect(result!.songset.renderState).toBe("fresh");
    expect(result!.userSettings).not.toBeNull();
    expect(result!.userSettings!.defaultVideoTemplate).toBe("midnight");
    expect(result!.latestJob).not.toBeNull();
    expect(result!.latestJob!.id).toBe("job-1");
    expect(result!.previousCompletedJob).not.toBeNull();
    expect(result!.previousCompletedJob!.id).toBe("job-2");
    expect(result!.songset.durationSeconds).toBe(180);

    const itemQueryChain = itemChain.from.mock.results[0]?.value;
    expect(itemQueryChain.groupBy.mock.calls[0]).toContain(recordings.durationSeconds);
  });

  it("returns null when songset not found", async () => {
    const songsetChain = createSelectChain([]);
    vi.mocked(db.select).mockReturnValue(songsetChain as any);

    const result = await getRenderPageData("nonexistent", 1);

    expect(result).toBeNull();
  });

  it("handles null userSettings", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      latestJobStatus: null,
      latestJobCompletedAt: null,
    };

    const itemRows: any[] = [];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    vi.mocked(db.query.userSettings.findFirst).mockResolvedValue(null);

    const result = await getRenderPageData("ss-1", 1);

    expect(result).not.toBeNull();
    expect(result!.userSettings).toBeNull();
  });

  it("handles null latestJob when latestRenderJobId is null", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      latestJobStatus: null,
      latestJobCompletedAt: null,
    };

    const itemRows: any[] = [];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    vi.mocked(db.query.userSettings.findFirst).mockResolvedValue(null);

    const result = await getRenderPageData("ss-1", 1);

    expect(result).not.toBeNull();
    expect(result!.latestJob).toBeNull();
    expect(result!.previousCompletedJob).toBeNull();
  });

  it("markedLineCount is sum across items", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      latestJobStatus: null,
      latestJobCompletedAt: null,
    };

    const itemRows = [
      { id: "item-1", songId: "song-a", songTitle: "A", markedLineCount: 3, recordingDeletedAt: null, recordingDurationSeconds: 200, updatedAt: new Date() },
      { id: "item-2", songId: "song-b", songTitle: "B", markedLineCount: 5, recordingDeletedAt: null, recordingDurationSeconds: 300, updatedAt: new Date() },
    ];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    vi.mocked(db.query.userSettings.findFirst).mockResolvedValue(null);

    const result = await getRenderPageData("ss-1", 1);

    expect(result!.songset.markedLineCount).toBe(8);
  });

  it("songs carry the Song id and title per visible item", async () => {
    const songsetRow = {
      id: "ss-1",
      name: "Test",
      description: null,
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      latestJobStatus: null,
      latestJobCompletedAt: null,
    };

    const itemRows = [
      { id: "item-1", songId: "song-a", songTitle: "Song A", markedLineCount: 0, recordingDeletedAt: null, recordingDurationSeconds: 250, updatedAt: new Date() },
      { id: "item-2", songId: "song-b", songTitle: null, markedLineCount: 0, recordingDeletedAt: null, recordingDurationSeconds: null, updatedAt: new Date() },
      { id: "item-3", songId: "song-a", songTitle: "Song A", markedLineCount: 0, recordingDeletedAt: new Date(), recordingDurationSeconds: 250, updatedAt: new Date() },
    ];

    const songsetChain = createSelectChain([songsetRow]);
    const itemChain = createSelectChain(itemRows);
    vi.mocked(db.select)
      .mockReturnValueOnce(songsetChain as any)
      .mockReturnValueOnce(itemChain as any);

    vi.mocked(db.query.userSettings.findFirst).mockResolvedValue(null);

    const result = await getRenderPageData("ss-1", 1);

    // Hidden recordings are absent; occurrences of one Song stay separate here
    // and the form dedupes them by id.
    expect(result!.songset.songs).toEqual([
      { id: "song-a", title: "Song A" },
      { id: "song-b", title: "Unknown Song" },
    ]);
  });
});

describe("computeRenderState", () => {
  it("returns unrendered when no latest render job", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue({
      id: "songset-1",
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
    } as any);

    const state = await computeRenderState("songset-1");
    expect(state).toBe("unrendered");
  });

  it("returns fresh when latest job completed successfully", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue({
      id: "songset-1",
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: "job-1",
    } as any);

    vi.mocked(db.query.renderJobs.findFirst).mockResolvedValue({
      id: "job-1",
      status: "completed",
    } as any);

    const state = await computeRenderState("songset-1");
    expect(state).toBe("fresh");
  });

  it("returns failed when latest job failed", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue({
      id: "songset-1",
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: "job-1",
      lastCompletedRenderJobId: null,
    } as any);

    vi.mocked(db.query.renderJobs.findFirst).mockResolvedValue({
      id: "job-1",
      status: "failed",
    } as any);

    const state = await computeRenderState("songset-1");
    expect(state).toBe("failed");
  });

  it("returns rendering when job is queued", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue({
      id: "songset-1",
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
    } as any);

    vi.mocked(db.query.renderJobs.findFirst).mockResolvedValue({
      id: "job-1",
      status: "queued",
    } as any);

    const state = await computeRenderState("songset-1");
    expect(state).toBe("rendering");
  });

  it("returns rendering when job is running", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue({
      id: "songset-1",
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
    } as any);

    vi.mocked(db.query.renderJobs.findFirst).mockResolvedValue({
      id: "job-1",
      status: "running",
    } as any);

    const state = await computeRenderState("songset-1");
    expect(state).toBe("rendering");
  });

  it("throws error when songset not found", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(null);

    await expect(computeRenderState("songset-1")).rejects.toThrow(
      "Songset not found"
    );
  });

  it("returns stale when a newer songset item was created after render", async () => {
    const completedAt = new Date("2024-01-01");
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue({
      id: "songset-1",
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: "job-1",
      updatedAt: completedAt,
    } as any);

    vi.mocked(db.query.renderJobs.findFirst).mockResolvedValue({
      id: "job-1",
      status: "completed",
      completedAt,
    } as any);

    vi.mocked(db.query.songsetItems.findFirst).mockResolvedValue({
      id: "item-1",
      createdAt: new Date("2024-01-02"),
    } as any);

    const state = await computeRenderState("songset-1");
    expect(state).toBe("stale");
  });

  it("returns stale when songset was updated after render completed", async () => {
    const completedAt = new Date("2024-01-01");
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue({
      id: "songset-1",
      latestRenderJobId: "job-1",
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: "job-1",
      updatedAt: new Date("2024-01-02"),
    } as any);

    vi.mocked(db.query.renderJobs.findFirst).mockResolvedValue({
      id: "job-1",
      status: "completed",
      completedAt,
    } as any);

    vi.mocked(db.query.songsetItems.findFirst).mockResolvedValue(null);

    const state = await computeRenderState("songset-1");
    expect(state).toBe("stale");
  });
});

describe("getSongset", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns songset with items", async () => {
    const mockSongset = {
      id: "songset-1",
      name: "Test Songset",
      description: "Test description",
      createdAt: new Date("2024-01-01"),
      updatedAt: new Date("2024-01-02"),
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
      items: [
        {
          id: "item-1",
          songId: "song-1",
          recordingHashPrefix: null,
          position: 0,
          gapBeats: 2.0,
          crossfadeEnabled: 0,
          crossfadeDurationSeconds: null,
          keyShiftSemitones: 0,
          tempoRatio: 1.0,
          updatedAt: new Date("2024-01-02"),
          glueEnabled: false,
          glueBeats: 4,
          glueActiveTakeId: null,
          song: {
            id: "song-1",
            title: "Test Song",
            composer: null,
            lyricist: null,
            albumName: null,
            musicalKey: null,
          },
          recording: null,
        },
      ],
    };

    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(mockSongset as any);

    const result = await getSongset("songset-1", 1);

    expect(result).not.toBeNull();
    expect(result?.name).toBe("Test Songset");
    expect(result?.items).toHaveLength(1);
  });

  it("returns null when songset not found", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(null);

    const result = await getSongset("songset-1", 1);

    expect(result).toBeNull();
  });

  it("returns null when songset belongs to different user", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(null);

    const result = await getSongset("songset-1", 999);

    expect(result).toBeNull();
  });
});

describe("createSongset", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("creates songset with name and description", async () => {
    const mockSongset = {
      id: "songset-1",
      name: "New Songset",
      description: "Test description",
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
    };

    vi.mocked(db.insert).mockReturnValue({
      values: vi.fn().mockReturnValue({
        returning: vi.fn().mockResolvedValue([mockSongset]),
      }),
    } as any);

    // Mock db.query.songsets.findFirst to return the songset when computeRenderState is called
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(mockSongset as any);

    const result = await createSongset(1, {
      name: "New Songset",
      description: "Test description",
    });

    expect(result.name).toBe("New Songset");
    expect(result.description).toBe("Test description");
    expect(result.renderState).toBe("unrendered");
  });

  it("creates songset with only name", async () => {
    const mockSongset = {
      id: "songset-1",
      name: "New Songset",
      description: null,
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
    };

    vi.mocked(db.insert).mockReturnValue({
      values: vi.fn().mockReturnValue({
        returning: vi.fn().mockResolvedValue([mockSongset]),
      }),
    } as any);

    // Mock db.query.songsets.findFirst to return the songset when computeRenderState is called
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(mockSongset as any);

    const result = await createSongset(1, {
      name: "New Songset",
    });

    expect(result.name).toBe("New Songset");
    expect(result.description).toBeNull();
  });

  it("rejects unknown songId with a 400 result before inserting", async () => {
    const promise = Promise.resolve([]);
    const chain = vi.fn().mockReturnValue({
      innerJoin: vi.fn().mockReturnThis(),
      leftJoin: vi.fn().mockReturnThis(),
      where: vi.fn().mockReturnValue(promise),
      then: promise.then.bind(promise),
    });
    vi.mocked(db.select).mockReturnValue({
      from: chain,
    } as never);

    const result = await createSongset(1, {
      name: "New Songset",
      songIds: ["song-missing"],
    });

    expect(result).toEqual({
      error: "Unknown song id(s): song-missing",
      status: 400,
    });
    expect(db.insert).not.toHaveBeenCalled();
  });

  it("inserts songset and items atomically in songIds order via db.batch", async () => {
    // Chain shape: select(...).from(x).where(...) for the existence + visible
    // checks, and select(...).from(x).where(...).orderBy(...) for the hash pick.
    const existRows = [{ id: "song-a" }, { id: "song-b" }];
    const visibleRows = [{ songId: "song-a" }, { songId: "song-b" }];
    const recordingRows = [
      { songId: "song-a", hashPrefix: "hash-a" },
      { songId: "song-b", hashPrefix: "hash-b" },
    ];
    let calls = 0;
    vi.mocked(db.select).mockImplementation(() => {
      calls += 1;
      const rows =
        calls === 1 ? existRows : calls === 2 ? visibleRows : recordingRows;
      const promise = Promise.resolve(rows);
      return {
        from: vi.fn().mockReturnValue({
          innerJoin: vi.fn().mockReturnThis(),
          leftJoin: vi.fn().mockReturnThis(),
          where: vi.fn().mockReturnValue({
            orderBy: vi.fn().mockReturnValue(promise),
            then: promise.then.bind(promise),
          }),
          then: promise.then.bind(promise),
        }),
      } as never;
    });
    vi.mocked(db.selectDistinct).mockImplementation(
      () =>
        ({
          from: vi.fn().mockReturnValue({
            where: vi.fn().mockReturnValue(Promise.resolve(visibleRows)),
          }),
        }) as never
    );

    vi.mocked(db.batch).mockResolvedValue([] as never);

    const result = await createSongset(1, {
      name: "New Songset",
      songIds: ["song-a", "song-b"],
    });

    expect(result).toMatchObject({ name: "New Songset", itemCount: 2 });
    // One batch: songset insert + items insert.
    expect(db.batch).toHaveBeenCalledTimes(1);
    const batchOps = vi.mocked(db.batch).mock.calls[0][0] as unknown[];
    expect(batchOps).toHaveLength(2);
  });
});

describe("updateSongset", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("updates songset name and description", async () => {
    const mockSongset = {
      id: "songset-1",
      name: "Updated Songset",
      description: "Updated description",
      createdAt: new Date(),
      updatedAt: new Date(),
      latestRenderJobId: null,
      lastFailedRenderJobId: null,
      lastCompletedRenderJobId: null,
    };

    // First call: ownership check; second call: post-update re-fetch with items
    vi.mocked(db.query.songsets.findFirst)
      .mockResolvedValueOnce(mockSongset as any)
      .mockResolvedValueOnce({ ...mockSongset, items: [] } as any);

    vi.mocked(db.update).mockReturnValue({
      set: vi.fn().mockReturnValue({
        where: vi.fn().mockReturnValue({
          returning: vi.fn().mockResolvedValue([mockSongset]),
        }),
      }),
    } as any);

    const result = await updateSongset("songset-1", 1, {
      name: "Updated Songset",
      description: "Updated description",
    });

    expect(result).not.toBeNull();
    expect(result?.name).toBe("Updated Songset");
  });

  it("returns null when songset not found", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(null);

    const result = await updateSongset("songset-1", 1, {
      name: "Updated Songset",
    });

    expect(result).toBeNull();
  });
});

describe("deleteSongset", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("deletes existing songset", async () => {
    const mockSongset = {
      id: "songset-1",
      name: "Test Songset",
    };

    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(mockSongset as any);
    vi.mocked(db.delete).mockReturnValue({
      where: vi.fn().mockResolvedValue(undefined),
    } as any);

    const result = await deleteSongset("songset-1", 1);

    expect(result).toBe(true);
  });

  it("returns false when songset not found", async () => {
    vi.mocked(db.query.songsets.findFirst).mockResolvedValue(null);

    const result = await deleteSongset("songset-1", 1);

    expect(result).toBe(false);
  });
});

interface ItemTransactionWrite {
  kind: "insert" | "update" | "delete";
  table: unknown;
  values?: Record<string, unknown>;
}

/**
 * Transaction double for the locked Item mutations: `select` resolves
 * `rowSets` in call order, and insert/update/delete record their writes.
 */
function installItemTransaction(...rowSets: unknown[][]) {
  const writes: ItemTransactionWrite[] = [];
  const lockCalls: unknown[] = [];
  let callIndex = 0;
  const select = vi.fn(() => {
    const rows = rowSets[callIndex] ?? [];
    callIndex += 1;
    const promise = Promise.resolve(rows);
    const chain: any = {};
    for (const method of ["from", "where", "limit", "orderBy"]) {
      chain[method] = vi.fn(() => chain);
    }
    chain.for = vi.fn((mode: unknown) => {
      lockCalls.push(mode);
      return chain;
    });
    chain.then = (resolve: (value: unknown[]) => unknown) => promise.then(resolve);
    return chain;
  });
  const update = vi.fn((table: unknown) => ({
    set: (values: Record<string, unknown>) => {
      writes.push({ kind: "update", table, values });
      return { where: () => Promise.resolve(undefined) };
    },
  }));
  const insert = vi.fn((table: unknown) => ({
    values: (values: Record<string, unknown>) => {
      writes.push({ kind: "insert", table, values });
      return {
        returning: vi.fn().mockResolvedValue([]),
        then: (resolve: (value: unknown) => unknown) => Promise.resolve(undefined).then(resolve),
      };
    },
  }));
  const remove = vi.fn((table: unknown) => {
    writes.push({ kind: "delete", table });
    return { where: () => Promise.resolve(undefined) };
  });
  vi.mocked(mutationDb.transaction).mockImplementation(((callback: any) =>
    callback({ select, update, insert, delete: remove })) as any);
  return { writes, lockCalls };
}

function persistedItemRow(extra: Record<string, unknown> = {}) {
  return {
    id: "test-id",
    songsetId: "songset-1",
    songId: "song-1",
    recordingHashPrefix: null,
    position: 0,
    gapBeats: 0,
    crossfadeEnabled: 0,
    crossfadeDurationSeconds: null,
    keyShiftSemitones: 0,
    tempoRatio: 1,
    arrangementSteps: null,
    updatedAt: new Date("2024-01-02"),
    glueEnabled: 0,
    glueBeats: 4,
    song: null,
    recording: null,
    ...extra,
  };
}

describe("addSongsetItem", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(db.select).mockReturnValue(createSelectChain([]) as never);
  });

  it("appends at max(position) + 1 after a gap left by a delete", async () => {
    vi.mocked(db.query.songsetItems.findFirst).mockResolvedValue(
      persistedItemRow({ position: 5 }) as any
    );
    const { writes, lockCalls } = installItemTransaction(
      [{ id: "songset-1" }],
      [
        { id: "item-1", position: 0 },
        { id: "item-3", position: 4 },
      ]
    );

    const result = await addSongsetItem("songset-1", 1, { songId: "song-1" });

    // The cap/count read happens under the shared parent-row lock.
    expect(lockCalls).toEqual(["update"]);
    const insert = writes.find((write) => write.kind === "insert" && write.table === songsetItems);
    expect(insert?.values?.position).toBe(5);
    expect(writes.some((write) => write.kind === "update" && write.table === songsets)).toBe(true);
    expect(result?.songId).toBe("song-1");
  });

  it("locks the owned Songset before counting the cap", async () => {
    const { writes, lockCalls } = installItemTransaction(
      [{ id: "songset-1" }],
      [0, 1, 2, 3, 4].map((position) => ({ id: `item-${position}`, position }))
    );

    const error = await addSongsetItem("songset-1", 1, { songId: "song-1" }).catch((err) => err);

    expect(error).toBeInstanceOf(SongsetRenderValidationError);
    expect(error.code).toBe("SONGSET_FULL");
    expect(lockCalls).toEqual(["update"]);
    // Rejection precedes the insert: a sixth row is never written.
    expect(writes).toHaveLength(0);
  });

  it("returns null when the Songset is not owned", async () => {
    const { writes } = installItemTransaction([]);

    await expect(addSongsetItem("songset-1", 1, { songId: "song-1" })).resolves.toBeNull();
    expect(writes).toHaveLength(0);
  });
});

describe("deleteSongsetItem", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("deletes the item inside the parent lock", async () => {
    const { writes, lockCalls } = installItemTransaction(
      [{ id: "songset-1" }],
      [{ id: "item-1" }]
    );

    const result = await deleteSongsetItem("item-1", "songset-1", 1);

    expect(result).toBe(true);
    expect(lockCalls).toEqual(["update"]);
    expect(writes.some((write) => write.kind === "delete" && write.table === songsetItems)).toBe(
      true
    );
    expect(writes.some((write) => write.kind === "update" && write.table === songsets)).toBe(true);
  });

  it("returns false for an item outside the Songset", async () => {
    const { writes } = installItemTransaction([{ id: "songset-1" }], []);

    await expect(deleteSongsetItem("item-9", "songset-1", 1)).resolves.toBe(false);
    expect(writes.some((write) => write.kind === "delete")).toBe(false);
  });

  it("returns false when the Songset is not owned", async () => {
    const { writes } = installItemTransaction([]);

    await expect(deleteSongsetItem("item-1", "songset-1", 1)).resolves.toBe(false);
    expect(writes).toHaveLength(0);
  });
});

describe("reorderSongsetItems", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("applies every position inside one transaction", async () => {
    const { writes, lockCalls } = installItemTransaction(
      [{ id: "songset-1" }],
      [{ id: "item-1" }, { id: "item-2" }]
    );

    const result = await reorderSongsetItems("songset-1", 1, [
      { itemId: "item-1", position: 1 },
      { itemId: "item-2", position: 0 },
    ]);

    expect(result).toBe("ok");
    expect(lockCalls).toEqual(["update"]);
    expect(writes.filter((write) => write.kind === "update" && write.table === songsetItems)).toHaveLength(2);
    expect(writes.some((write) => write.kind === "update" && write.table === songsets)).toBe(true);
  });

  it("rejects an item outside the Songset without writing positions", async () => {
    const { writes } = installItemTransaction(
      [{ id: "songset-1" }],
      [{ id: "item-1" }]
    );

    const result = await reorderSongsetItems("songset-1", 1, [
      { itemId: "item-1", position: 1 },
      { itemId: "item-foreign", position: 0 },
    ]);

    expect(result).toBe("item-not-found");
    expect(writes.filter((write) => write.kind === "update" && write.table === songsetItems)).toHaveLength(0);
  });

  it("returns songset-not-found for an unowned Songset", async () => {
    const { writes } = installItemTransaction([]);

    await expect(
      reorderSongsetItems("songset-1", 1, [{ itemId: "item-1", position: 0 }])
    ).resolves.toBe("songset-not-found");
    expect(writes).toHaveLength(0);
  });
});
