import { describe, it, expect, beforeEach, vi } from "vitest";

/* eslint-disable @typescript-eslint/no-explicit-any */

const state = vi.hoisted(() => ({
  source: { id: "src-songset", userId: 1, name: "Sunday", description: "Set", boundarySettings: {}, edgeCrossfades: {} } as any,
  itemRows: [] as any[],
  takeRows: [] as any[],
  jobRows: [] as any[],
  dbSelectResults: [] as any[][],
  /** max(takeOrdinal, jobOrdinal) every ordinal query answers. */
  txMaxOrdinal: 0,
  txSelectCalls: 0,
  r2Client: null as { copyObject: any; deleteObjects: any } | null,
  r2ConstructionError: null as Error | null,
  inserts: [] as { table: unknown; rows: any[] }[],
  transactionError: null as Error | null,
  resolvedJunctions: [] as any[],
  resolvedBoundaries: [] as any[],
  dbSelect: null as any,
  txSelect: null as any,
  txInsert: null as any,
}));

function queryBuilder(result: unknown[]) {
  const self: any = {
    from: () => self,
    leftJoin: () => self,
    where: () => self,
    orderBy: () => self,
    limit: () => self,
    for: () => self,
    then: (resolve: any, reject: any) => Promise.resolve(result).then(resolve, reject),
  };
  return self;
}

state.dbSelect = vi.fn(() => queryBuilder(state.dbSelectResults.shift() ?? []));
// The user lock is the transaction's first select; every later select is an
// ordinal-probe (`max(glue_takes.ordinal)` / `max(glue_jobs.takeOrdinal)`).
state.txSelect = vi.fn(() => {
  state.txSelectCalls += 1;
  return state.txSelectCalls === 1
    ? queryBuilder([{ id: 77 }])
    : queryBuilder([{ value: state.txMaxOrdinal }]);
});
state.txInsert = vi.fn((table: unknown) => ({
  values: async (rows: any) => {
    // Drizzle accepts one object or an array; normalize so assertions read rows.
    state.inserts.push({ table, rows: Array.isArray(rows) ? rows : [rows] });
  },
}));

vi.mock("@/db", () => ({
  db: {
    query: { songsets: { findFirst: vi.fn(async () => state.source) } },
    select: (...args: any[]) => state.dbSelect(...args),
  },
}));

vi.mock("@/db/mutation-db", () => ({
  mutationDb: {
    transaction: vi.fn(async (fn: any) => {
      if (state.transactionError) throw state.transactionError;
      return fn({ select: (...args: any[]) => state.txSelect(...args), insert: (...args: any[]) => state.txInsert(...args) });
    }),
  },
}));

vi.mock("@/lib/glue/resolve", () => ({
  loadResolvedGlueJunctions: vi.fn(async () => state.resolvedJunctions),
}));
vi.mock("@/lib/glue/boundaries", () => ({
  loadSongsetBoundaries: vi.fn(async () => state.resolvedBoundaries),
}));
vi.mock("@/lib/r2/client", () => ({
  createR2ClientFromEnv: () => {
    if (state.r2ConstructionError) throw state.r2ConstructionError;
    return state.r2Client;
  },
}));

import { copySongsetFromShare } from "@/lib/db/shared-songset-clone";
/** Drizzle tables are proxies, so match the captured insert by SQL name. */
function insertFor(name: string): { rows: any[] } | undefined {
  return state.inserts.find(
    (entry) => (entry.table as any)?.[Symbol.for("drizzle:Name")] === name,
  );
}

const NOW = new Date("2026-03-01T10:00:00Z");

function sourceItemRow(id: string, position: number, recordingHashPrefix: string, deletedAt: Date | null) {
  return {
    id,
    songId: `song-${id}`,
    recordingHashPrefix,
    position,
    gapBeats: 2,
    crossfadeEnabled: 1,
    crossfadeDurationSeconds: 1.5,
    keyShiftSemitones: 0,
    tempoRatio: 1,
    arrangementSteps: null,
    glueEnabled: true,
    glueBeats: 8,
    recordingDeletedAt: deletedAt,
  };
}

function takeRow(id: string) {
  return {
    id,
    userId: 1,
    descriptorKey: "descriptor-c",
    descriptorJson: "{}",
    ordinal: 7,
    seed: 5,
    status: "ready",
    r2Key: `glues/1/descriptor-c/take-${id}.wav`,
    seconds: 4,
    rawResponseR2Key: null,
    rawResponseSha256: null,
    rawResponseBytes: null,
    metricsJson: "{}",
    reasonsJson: "[]",
    errorCode: null,
    purgedAt: null,
    audioBytes: 1000,
    createdAt: NOW,
    updatedAt: NOW,
  };
}

function junction(fromItemId: string, toItemId: string | null, takeId: string | null) {
  return {
    fromItemId,
    toItemId,
    glueEnabled: takeId !== null,
    glueBeats: 8,
    descriptorKey: takeId ? "descriptor-c" : null,
    state: takeId ? "ready" : "disabled",
    selectedTake: takeId
      ? { id: takeId, ordinal: 7, seconds: 4, beats: 8, r2Key: "x", descriptorKey: "descriptor-c", status: "ok", reasons: [] }
      : null,
    staleChange: null,
    staleTake: null,
    availableTakes: [],
    activeJob: null,
    quote: null,
    quotaLimit: 10,
    quotaUsed: 0,
    quotaRemaining: 10,
    quotaResetAt: null,
    expectedFromUpdatedAt: null,
    expectedToUpdatedAt: null,
    unavailableReason: null,
  } as any;
}

describe("copySongsetFromShare", () => {
  beforeEach(() => {
    state.dbSelectResults = [];
    state.inserts = [];
    state.transactionError = null;
    state.jobRows = [];
    state.resolvedJunctions = [];
    state.resolvedBoundaries = [];
    state.txMaxOrdinal = 3;
    state.txSelectCalls = 0;
    state.r2Client = null;
    state.r2ConstructionError = null;
  });

  it("omits soft-deleted recordings, renumbers positions, and skips a failed audio copy", async () => {
    // A visible, B soft-deleted, C visible, D visible.
    state.itemRows = [
      sourceItemRow("a", 0, "hash-a", null),
      sourceItemRow("b", 1, "hash-b", new Date("2026-02-01")),
      sourceItemRow("c", 2, "hash-c", null),
      sourceItemRow("d", 3, "hash-d", null),
    ];
    state.takeRows = [takeRow("take-cd")];
    state.resolvedJunctions = [
      junction("a", "b", "take-ab"),
      junction("b", "c", "take-bc"),
      junction("c", "d", "take-cd"),
      junction("d", null, null),
    ];
    state.dbSelectResults = [state.itemRows, state.takeRows, state.jobRows];

    const copyObject = vi.fn(async () => {
      throw new Error("R2 unavailable");
    });
    const deleteObjects = vi.fn(async () => {});

    const result = await copySongsetFromShare("src-songset", 77, { copyObject, deleteObjects });

    expect(result).toEqual({ id: expect.any(String), name: "Sunday", skippedGeneratedTransitions: 1 });
    // Only the single in-use take whose Junction survived was attempted.
    expect(copyObject).toHaveBeenCalledOnce();
    expect(copyObject).toHaveBeenCalledWith(
      "glues/1/descriptor-c/take-take-cd.wav",
      expect.stringMatching(/^glues\/77\/descriptor-c\/take-.*\.wav$/),
    );
    expect(deleteObjects).not.toHaveBeenCalled();

    const songsetInsert = insertFor("songsets");
    expect(songsetInsert?.rows[0]).toMatchObject({ userId: 77, name: "Sunday", description: "Set" });

    const itemInsert = insertFor("songset_items");
    expect(itemInsert?.rows.map((row) => row.position)).toEqual([0, 1, 2]);
    expect(itemInsert?.rows.map((row) => row.songId)).toEqual(["song-a", "song-c", "song-d"]);
    // Junction A -> B no longer exists: A lost its glue state instead of
    // inheriting the omitted item's take.
    expect(itemInsert?.rows[0].glueEnabled).toBe(false);
    expect(itemInsert?.rows[0].glueActiveTakeId).toBeNull();
    expect(itemInsert?.rows[1].glueEnabled).toBe(true);
    expect(itemInsert?.rows[1].glueActiveTakeId).toBeNull();

    // The failed audio copy produced no take or job rows.
    expect(insertFor("glue_takes")).toBeUndefined();
    expect(insertFor("glue_jobs")).toBeUndefined();
  });

  it("creates the Songset with copied takes and synthetic ready jobs", async () => {
    state.itemRows = [
      sourceItemRow("a", 0, "hash-a", null),
      sourceItemRow("b", 1, "hash-b", null),
    ];
    state.takeRows = [takeRow("take-ab")];
    state.jobRows = [
      {
        id: "job-1", userId: 1, songsetId: "src-songset", fromItemId: "a", toItemId: "b",
        target: "junction", boundaryItemId: null, boundaryRevision: null,
        clientRequestId: "cr", mode: "fast", versionNumber: 1,
        descriptorKey: "descriptor-c", descriptorJson: "{}",
        expectedFromUpdatedAt: NOW, expectedToUpdatedAt: NOW,
        phase: "ready", active: false, dispatchState: "dispatched", dispatchAttempt: 1,
        attemptId: "attempt", pendingTakeId: null, takeOrdinal: 7, seed: 42,
        paidReservationId: "res", paidReservationState: "reserved",
        providerContacted: true, providerPhase: null, providerStatus: null,
        providerContextJson: null, retryKind: null,
        resultingTakeId: "take-ab", activeTakeId: "take-ab",
        rawResponseR2Key: null, rawResponseSha256: null, rawResponseBytes: null,
        errorCode: null, errorDetail: null, heartbeatAt: null, nextPollAt: null,
        dismissedAt: null, createdAt: NOW, startedAt: NOW, finishedAt: NOW, updatedAt: NOW,
      },
    ];
    state.resolvedJunctions = [junction("a", "b", "take-ab"), junction("b", null, null)];
    state.dbSelectResults = [state.itemRows, state.takeRows, state.jobRows];

    const copyObject = vi.fn(async () => {});
    const result = await copySongsetFromShare("src-songset", 77, {
      copyObject,
      deleteObjects: vi.fn(async () => {}),
    });

    expect(result?.skippedGeneratedTransitions).toBe(0);

    const takeInsert = insertFor("glue_takes");
    expect(takeInsert?.rows).toHaveLength(1);
    const newTakeId = takeInsert!.rows[0].id;
    expect(takeInsert?.rows[0]).toMatchObject({
      userId: 77,
      status: "ready",
      descriptorKey: "descriptor-c",
      // max(3) + 1, allocated under the recipient's row lock.
      ordinal: 4,
      r2Key: `glues/77/descriptor-c/take-${newTakeId}.wav`,
    });

    const jobInsert = insertFor("glue_jobs");
    expect(jobInsert?.rows).toHaveLength(1);
    expect(jobInsert?.rows[0]).toMatchObject({
      userId: 77,
      phase: "ready",
      active: false,
      mode: "fast",
      seed: 42,
      versionNumber: 1,
      resultingTakeId: newTakeId,
      activeTakeId: newTakeId,
      paidReservationId: null,
      paidReservationState: null,
    });
  });

  it("still creates the Songset when every audio copy fails", async () => {
    state.itemRows = [
      sourceItemRow("a", 0, "hash-a", null),
      sourceItemRow("b", 1, "hash-b", null),
    ];
    state.takeRows = [takeRow("take-ab")];
    state.resolvedJunctions = [junction("a", "b", "take-ab"), junction("b", null, null)];
    state.dbSelectResults = [state.itemRows, state.takeRows, []];

    const result = await copySongsetFromShare("src-songset", 77, {
      copyObject: vi.fn(async () => {
        throw new Error("nope");
      }),
      deleteObjects: vi.fn(async () => {}),
    });

    expect(result?.id).toBeTruthy();
    expect(result?.skippedGeneratedTransitions).toBe(1);
    expect(insertFor("songsets")).toBeTruthy();
    expect(insertFor("glue_takes")).toBeUndefined();
  });

  it("falls back to an arrangements-only copy when the R2 client cannot be constructed", async () => {
    state.itemRows = [
      sourceItemRow("a", 0, "hash-a", null),
      sourceItemRow("b", 1, "hash-b", null),
    ];
    state.takeRows = [takeRow("take-ab")];
    state.resolvedJunctions = [junction("a", "b", "take-ab"), junction("b", null, null)];
    state.dbSelectResults = [state.itemRows, state.takeRows, []];
    state.r2ConstructionError = new Error("missing R2 credentials");

    // No injected storage: the orchestrator must build its own client here.
    const result = await copySongsetFromShare("src-songset", 77);

    expect(result?.id).toBeTruthy();
    expect(result?.skippedGeneratedTransitions).toBe(1);
    expect(insertFor("songsets")).toBeTruthy();
    expect(insertFor("songset_items")?.rows).toHaveLength(2);
    expect(insertFor("glue_takes")).toBeUndefined();
    expect(insertFor("glue_jobs")).toBeUndefined();
  });

  it("uses the environment R2 client when none is injected", async () => {
    state.itemRows = [
      sourceItemRow("a", 0, "hash-a", null),
      sourceItemRow("b", 1, "hash-b", null),
    ];
    state.takeRows = [takeRow("take-ab")];
    state.resolvedJunctions = [junction("a", "b", "take-ab"), junction("b", null, null)];
    state.dbSelectResults = [state.itemRows, state.takeRows, []];
    const copyObject = vi.fn(async () => {});
    const deleteObjects = vi.fn(async () => {});
    state.r2Client = { copyObject, deleteObjects };

    const result = await copySongsetFromShare("src-songset", 77);

    expect(copyObject).toHaveBeenCalledOnce();
    expect(result?.skippedGeneratedTransitions).toBe(0);
    expect(insertFor("glue_takes")?.rows).toHaveLength(1);
    expect(insertFor("glue_jobs")?.rows).toHaveLength(1);
  });

  it("deletes copied objects and rethrows when the transaction fails", async () => {
    state.itemRows = [
      sourceItemRow("a", 0, "hash-a", null),
      sourceItemRow("b", 1, "hash-b", null),
    ];
    state.takeRows = [takeRow("take-ab")];
    state.resolvedJunctions = [junction("a", "b", "take-ab"), junction("b", null, null)];
    state.dbSelectResults = [state.itemRows, state.takeRows, []];
    state.transactionError = new Error("insert failed");

    const deleteObjects = vi.fn<(_keys: ReadonlyArray<string | null | undefined>) => Promise<void>>(
      async () => {},
    );
    await expect(
      copySongsetFromShare("src-songset", 77, { copyObject: vi.fn(async () => {}), deleteObjects }),
    ).rejects.toThrow("insert failed");

    expect(deleteObjects).toHaveBeenCalledOnce();
    const deleted = deleteObjects.mock.calls[0][0];
    expect(deleted).toHaveLength(1);
    expect(deleted[0]).toMatch(/^glues\/77\/descriptor-c\/take-.*\.wav$/);
  });

  it("returns null for an unknown source Songset", async () => {
    state.source = null as any;
    const result = await copySongsetFromShare("missing", 77, {
      copyObject: vi.fn(),
      deleteObjects: vi.fn(),
    });
    expect(result).toBeNull();
    state.source = { id: "src-songset", userId: 1, name: "Sunday", description: "Set", boundarySettings: {}, edgeCrossfades: {} };
  });
});
