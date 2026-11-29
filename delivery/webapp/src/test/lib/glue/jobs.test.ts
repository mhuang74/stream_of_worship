import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/db", () => ({ db: {} }));
vi.mock("@/db/mutation-db", () => ({ mutationDb: {} }));
vi.mock("@/lib/glue/dispatch", () => ({ dispatchGlueMessage: vi.fn() }));
vi.mock("@/lib/db/songsets", () => ({ selectGlueTake: vi.fn() }));

import {
  buildActiveGlueJobsPayload,
  createGlueJob,
  createGlueJobDeps,
  evaluateQuotaClaim,
  getGlueJobStatus,
  redispatchGlueJob,
  retryGlueJob,
  toGlueJobStatus,
  type CreateJobAtomicInput,
  type GlueJobRecord,
  type GlueJobRepository,
} from "@/lib/glue/jobs";
import { glueErrorMessageKey, isGlueErrorCode } from "@/lib/glue/errors";
import { deriveGlueJunction, type GlueResolverItem } from "@/lib/glue/quote";
import type { GlueQuota } from "@/lib/glue/quota";

const ISO = "2026-11-22T10:00:00.000Z";
const ISO_TO = "2026-11-22T10:05:00.000Z";
const HASH_A = "a".repeat(64);
const HASH_B = "b".repeat(64);
const QUOTA: GlueQuota = {
  fast: { limit: 2, used: 0, remaining: 2, resetAt: null },
  standard: { limit: 10, used: 1, remaining: 9, resetAt: null },
};

function item(overrides: Partial<GlueResolverItem> = {}): GlueResolverItem {
  return {
    itemId: "item-a",
    position: 0,
    userId: 1,
    glueEnabled: false,
    glueBeats: 4,
    glueActiveTakeId: null,
    updatedAt: ISO,
    arrangementSteps: null,
    recording: {
      contentHash: HASH_A,
      durationSeconds: 200,
      tempoBpm: 120,
      sections: [{ label: "Verse", start: 0, end: 200 }],
      beats: [0, 1, 2, 3],
    },
    ...overrides,
  };
}

function successor(overrides: Partial<GlueResolverItem> = {}): GlueResolverItem {
  return item({
    itemId: "item-b",
    position: 1,
    updatedAt: ISO_TO,
    recording: {
      contentHash: HASH_B,
      durationSeconds: 180,
      tempoBpm: 120,
      sections: [{ label: "Chorus", start: 0, end: 180 }],
      beats: [0, 1, 2, 3],
    },
    ...overrides,
  });
}

const DERIVATION = (() => {
  const derived = deriveGlueJunction(
    { ...item(), glueEnabled: true, glueBeats: 4 },
    successor()
  );
  if (!derived.ok) throw new Error("fixture must derive");
  return derived;
})();

function record(overrides: Partial<GlueJobRecord> = {}): GlueJobRecord {
  return {
    id: "job-1",
    userId: 1,
    songsetId: "songset-1",
    fromItemId: "item-a",
    toItemId: "item-b",
    boundaryItemId: null,
    target: "junction",
    boundaryRevision: null,
    clientRequestId: "11111111-1111-4111-8111-111111111111",
    mode: "standard",
    versionNumber: 1,
    descriptorKey: DERIVATION.descriptorKey,
    descriptorJson: DERIVATION.descriptorJson,
    expectedFromUpdatedAt: new Date(ISO),
    expectedToUpdatedAt: new Date(ISO_TO),
    phase: "queued",
    active: true,
    dispatchState: "pending",
    dispatchAttempt: 0,
    attemptId: "attempt-1",
    pendingTakeId: "22222222-2222-4222-8222-222222222222",
    takeOrdinal: 1,
    seed: 12345,
    paidReservationId: "33333333-3333-4333-8333-333333333333",
    paidReservationState: "reserved",
    providerContacted: false,
    providerPhase: null,
    providerStatus: null,
    providerContextJson: null,
    retryKind: null,
    resultingTakeId: null,
    activeTakeId: null,
    rawResponseR2Key: null,
    rawResponseSha256: null,
    rawResponseBytes: null,
    errorCode: null,
    errorDetail: null,
    heartbeatAt: null,
    nextPollAt: new Date("2026-11-22T10:01:00Z"),
    dismissedAt: null,
    createdAt: new Date(ISO),
    startedAt: null,
    updatedAt: new Date(ISO),
    finishedAt: null,
    ...overrides,
  } as GlueJobRecord;
}

interface FakeRepo extends GlueJobRepository {
  createCalls: CreateJobAtomicInput[];
  markDispatchFailedCalls: string[];
}

function fakeRepo(seed: GlueJobRecord[] = []): FakeRepo {
  const jobs = [...seed];
  const createCalls: CreateJobAtomicInput[] = [];
  const markDispatchFailedCalls: string[] = [];
  const repo: FakeRepo = {
    createCalls,
    markDispatchFailedCalls,
    findJobByClientRequestId: vi.fn(async (userId, clientRequestId) =>
      jobs.find((job) => job.userId === userId && job.clientRequestId === clientRequestId) ?? null
    ),
    findJob: vi.fn(async (jobId, userId) =>
      jobs.find((job) => job.id === jobId && job.userId === userId) ?? null
    ),
    listJobsForSongset: vi.fn(async (songsetId, userId) =>
      jobs.filter((job) => job.songsetId === songsetId && job.userId === userId)
    ),
    createJobAtomically: vi.fn(async (input: CreateJobAtomicInput) => {
      createCalls.push(input);
      const created = record({
        id: input.jobId,
        userId: input.userId,
        songsetId: input.songsetId,
        fromItemId: input.fromItemId,
        toItemId: input.toItemId,
        clientRequestId: input.clientRequestId,
        mode: input.mode,
        descriptorKey: input.descriptorKey,
        descriptorJson: input.descriptorJson,
      });
      jobs.push(created);
      return { kind: "created" as const, job: created };
    }),
    markDispatchFailed: vi.fn(async (jobId) => {
      markDispatchFailedCalls.push(jobId);
      return null;
    }),
    cancelJob: vi.fn(async () => ({ kind: "not-found" as const })),
    prepareRedispatch: vi.fn(async (jobId, userId) => {
      const job = jobs.find((row) => row.id === jobId && row.userId === userId);
      if (!job) return { kind: "not-found" as const };
      if (job.providerContacted) return { kind: "provider-contacted" as const };
      if (job.phase !== "dispatch-failed") {
        return { kind: "not-redispatchable" as const, phase: job.phase };
      }
      const updated = { ...job, phase: "queued", active: true, dismissedAt: null };
      Object.assign(job, updated);
      return { kind: "prepared" as const, job: updated };
    }),
    prepareRetryProcessing: vi.fn(async () => ({ kind: "not-found" as const })),
    prepareResume: vi.fn(async () => ({ kind: "not-found" as const })),
    markRetryDispatchFailed: vi.fn(async () => undefined),
    dismissJob: vi.fn(async () => ({ kind: "dismissed" as const, jobId: "job-1" })),
    deleteReadyVersion: vi.fn(async () => ({ kind: "purged" as const, jobId: "job-1" })),
  };
  return repo;
}

function deps(repo: GlueJobRepository, extra: Record<string, unknown> = {}) {
  return createGlueJobDeps({
    repository: repo,
    loadItems: vi.fn(async () =>
      new Map([["songset-1", [item(), successor()]]])
    ),
    isConfigured: () => true,
    dispatch: vi.fn(async () => undefined),
    readQuota: vi.fn(async () => QUOTA),
    now: () => new Date("2026-11-22T10:00:00.000Z"),
    randomId: (() => {
      let n = 0;
      return () => `00000000-0000-4000-8000-${String(++n).padStart(12, "0")}`;
    })(),
    ...extra,
  });
}

const CREATE = {
  songsetId: "songset-1",
  userId: 1,
  fromItemId: "item-a",
  beats: 4 as const,
  mode: "standard" as const,
  clientRequestId: "11111111-1111-4111-8111-111111111111",
};

describe("createGlueJob (v2 slots)", () => {
  it("admits with mode and beats and dispatches one generate delivery", async () => {
    const repo = fakeRepo();
    const dispatch = vi.fn(async () => undefined);
    const result = await createGlueJob(CREATE, deps(repo, { dispatch }));

    expect(result.kind).toBe("job");
    expect(repo.createCalls).toHaveLength(1);
    expect(repo.createCalls[0]).toMatchObject({
      userId: 1,
      mode: "standard",
      beats: 4,
      descriptorKey: DERIVATION.descriptorKey,
    });
    expect(dispatch).toHaveBeenCalledOnce();
    expect(dispatch.mock.calls[0][0]).toMatchObject({
      kind: "glue.generate",
      jobId: "00000000-0000-4000-8000-000000000001",
      songsetId: "songset-1",
      userId: 1,
    });
  });

  it("does not require or trust an existing in-use take", async () => {
    const repo = fakeRepo();
    await createGlueJob(
      { ...CREATE, expectedDescriptorKey: DERIVATION.descriptorKey },
      deps(repo, {
        // No selection exists; generation is admitted at the requested beats.
        loadItems: vi.fn(async () => new Map([["songset-1", [item(), successor()]]])),
      })
    );
    expect(repo.createCalls).toHaveLength(1);
  });

  it("rejects a supplied descriptor that no longer matches", async () => {
    await expect(
      createGlueJob({ ...CREATE, expectedDescriptorKey: "f".repeat(64) }, deps(fakeRepo()))
    ).rejects.toMatchObject({ code: "GLUE_INPUTS_CHANGED" });
  });

  it("maps slot capacity, in-flight, and mode quota outcomes to typed errors", async () => {
    for (const [kind, code, status] of [
      [{ kind: "slots-full", count: 3, jobId: "" }, "GLUE_SLOTS_FULL", 409],
      [{ kind: "in-flight-limit", used: 6, limit: 6 }, "GLUE_IN_FLIGHT_LIMIT", 429],
      [
        { kind: "quota", mode: "standard", used: 10, limit: 10, resetAt: null },
        "GLUE_DAILY_LIMIT",
        429,
      ],
      [{ kind: "inputs-changed" }, "GLUE_INPUTS_CHANGED", 409],
    ] as const) {
      const repo = fakeRepo();
      repo.createJobAtomically = vi.fn(async () => kind as never);
      await expect(createGlueJob(CREATE, deps(repo))).rejects.toMatchObject({
        code,
        status,
      });
    }
  });

  it("replays the stored request without admitting or dispatching again", async () => {
    const existing = record({ phase: "composing" });
    const repo = fakeRepo([existing]);
    const dispatch = vi.fn(async () => undefined);
    const result = await createGlueJob(CREATE, deps(repo, { dispatch }));
    expect(result.kind).toBe("job");
    expect(result.kind === "job" && result.job.id).toBe(existing.id);
    expect(repo.createCalls).toHaveLength(0);
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("marks a failed dispatch terminal and reports GLUE_DISPATCH_FAILED", async () => {
    const repo = fakeRepo();
    await expect(
      createGlueJob(CREATE, deps(repo, { dispatch: vi.fn(async () => { throw new Error("sqs"); }) }))
    ).rejects.toMatchObject({ code: "GLUE_DISPATCH_FAILED" });
    expect(repo.markDispatchFailedCalls).toHaveLength(1);
  });

  it("redispatches the same dispatch-failed job without a new admission", async () => {
    const failed = record({ phase: "dispatch-failed", active: false });
    const repo = fakeRepo([failed]);
    const dispatch = vi.fn(async () => undefined);
    const status = await redispatchGlueJob(
      { jobId: failed.id, userId: 1 },
      deps(repo, { dispatch })
    );
    expect(status.id).toBe(failed.id);
    expect(status.phase).toBe("queued");
    expect(repo.createCalls).toHaveLength(0);
    expect(dispatch).toHaveBeenCalledOnce();
  });
});

describe("retryGlueJob", () => {
  it("inserts a fresh job and dismisses the old history in the same admission", async () => {
    const previous = record({
      id: "job-old",
      phase: "failed",
      active: false,
      resultingTakeId: null,
      retryKind: "paid",
      finishedAt: new Date(ISO),
    });
    const repo = fakeRepo([previous]);
    const dispatch = vi.fn(async () => undefined);
    const result = await retryGlueJob(
      {
        jobId: previous.id,
        userId: 1,
        clientRequestId: "44444444-4444-4444-8444-444444444444",
      },
      deps(repo, { dispatch })
    );
    expect(result.kind).toBe("job");
    expect(repo.createCalls).toHaveLength(1);
    expect(repo.createCalls[0]).toMatchObject({
      mode: "standard",
      beats: 4,
      dismissJobId: "job-old",
    });
    expect(dispatch).toHaveBeenCalledOnce();
  });

  it("refuses free-recoverable raw responses and ready/active jobs", async () => {
    await expect(
      retryGlueJob(
        {
          jobId: "job-old",
          userId: 1,
          clientRequestId: "44444444-4444-4444-8444-444444444444",
        },
        deps(
          fakeRepo([
            record({
              id: "job-old",
              phase: "failed",
              active: false,
              retryKind: "free",
              rawResponseR2Key: "raw",
              rawResponseSha256: "a".repeat(64),
              rawResponseBytes: 10,
            }),
          ])
        )
      )
    ).rejects.toMatchObject({ code: "GLUE_RETRY_PROCESSING_FREE" });
  });
});

describe("status projection", () => {
  it("emits the mode's quota slice, integer elapsed seconds, and no percent", () => {
    const status = toGlueJobStatus(
      record({ phase: "ready", active: false, finishedAt: new Date("2026-11-22T10:00:07Z"), createdAt: new Date("2026-11-22T10:00:00Z") }),
      QUOTA,
      new Date("2026-11-22T10:10:00Z")
    );
    expect(status.quota).toEqual(QUOTA.standard);
    expect(status.elapsedSeconds).toBe(7);
    expect(status).not.toHaveProperty("percent");
    expect(status.beats).toBe(4);
  });

  it("pins the latest job per junction in discovery", () => {
    const newer = record({ id: "job-new", createdAt: new Date("2026-11-22T11:00:00Z") });
    const older = record({ id: "job-old", createdAt: new Date("2026-11-22T10:00:00Z") });
    const payload = buildActiveGlueJobsPayload([newer, older], QUOTA);
    expect(payload.latestByFromItemId["item-a"].id).toBe("job-new");
  });

  it("never leaks a raw unknown error code through copy lookup", () => {
    expect(isGlueErrorCode("GLUE_BRAND_NEW")).toBe(false);
    expect(glueErrorMessageKey("GLUE_BRAND_NEW")).toBe("glue.error.unknown");
  });
});

describe("quota claim", () => {
  it("counts only the rolling window and reports reset when full", () => {
    const now = new Date("2026-11-22T12:00:00Z");
    const hour = 60 * 60 * 1000;
    expect(
      evaluateQuotaClaim([new Date(now.getTime() - hour)], now, 10)
    ).toEqual({ allowed: true, used: 1 });
    const full = Array.from({ length: 10 }, (_, index) =>
      new Date(now.getTime() - (index + 1) * hour)
    );
    const claim = evaluateQuotaClaim(full, now, 10);
    expect(claim.allowed).toBe(false);
    expect(claim.allowed === false && claim.resetAt).toBe(
      new Date(now.getTime() - 10 * hour + 24 * hour).toISOString()
    );
  });

  it("exempts the QA account", () => {
    expect(evaluateQuotaClaim([], new Date(), 10, true)).toEqual({ allowed: true, used: 0 });
  });
});

describe("getGlueJobStatus", () => {
  it("returns GLUE_NOT_FOUND for a foreign id", async () => {
    await expect(
      getGlueJobStatus("missing", 99, deps(fakeRepo()))
    ).rejects.toMatchObject({ code: "GLUE_NOT_FOUND" });
  });
});

beforeEach(() => {
  vi.clearAllMocks();
});
