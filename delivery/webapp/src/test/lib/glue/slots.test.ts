import { describe, expect, it, vi } from "vitest";

vi.mock("@/db", () => ({ db: {} }));
vi.mock("@/db/mutation-db", () => ({ mutationDb: {} }));

import { deriveGlueTarget, type GlueResolverItem } from "@/lib/glue/quote";
import {
  resolveGlueTargetSlots,
  type GlueJobRow,
  type GlueTakeRow,
} from "@/lib/glue/resolve";
import type { SongsetBoundarySettings } from "@/lib/glue/boundary-types";

const HASH_A = "a".repeat(64);
const HASH_B = "b".repeat(64);
const NOW = new Date("2026-11-22T12:00:00.000Z");

function item(id: string, position: number, hash: string, overrides: Partial<GlueResolverItem> = {}): GlueResolverItem {
  return {
    itemId: id,
    position,
    userId: 1,
    glueEnabled: false,
    glueBeats: 4,
    glueActiveTakeId: null,
    updatedAt: "2026-11-22T10:00:00.000Z",
    arrangementSteps: null,
    recording: {
      contentHash: hash,
      durationSeconds: 180,
      tempoBpm: 120,
      sections: [{ label: "Verse", start: 0, end: 180 }],
      beats: [0, 1, 2, 3],
    },
    ...overrides,
  };
}

const ITEMS = [item("a", 0, HASH_A), item("b", 1, HASH_B)];
const AB = deriveGlueTarget("junction", { ...ITEMS[0], glueEnabled: true, glueBeats: 4 }, ITEMS[1]);
const AB8 = deriveGlueTarget("junction", { ...ITEMS[0], glueEnabled: true, glueBeats: 8 }, ITEMS[1]);
if (!AB.ok || !AB8.ok) throw new Error("fixtures must derive");

function take(overrides: Partial<GlueTakeRow> = {}): GlueTakeRow {
  return {
    id: "take-1",
    userId: 1,
    descriptorKey: AB.descriptorKey,
    descriptorJson: AB.descriptorJson,
    ordinal: 1,
    status: "ready",
    r2Key: "glues/1/take-1.wav",
    seconds: 4,
    audioSha256: "c".repeat(64),
    metricsJson: JSON.stringify({ audioSha256: "c".repeat(64) }),
    reasonsJson: "[]",
    createdAt: "2026-11-22T10:00:00.000Z",
    purgedAt: null,
    audioBytes: 100,
    ...overrides,
  };
}

function job(overrides: Partial<GlueJobRow> = {}): GlueJobRow {
  return {
    id: "job-1",
    userId: 1,
    songsetId: "set",
    fromItemId: "a",
    toItemId: "b",
    target: "junction",
    mode: "standard",
    versionNumber: 1,
    dismissedAt: null,
    descriptorKey: AB.descriptorKey,
    descriptorJson: AB.descriptorJson,
    phase: "ready",
    active: false,
    attemptId: "attempt",
    providerContacted: true,
    resultingTakeId: "take-1",
    activeTakeId: null,
    errorCode: null,
    errorDetail: null,
    retryKind: null,
    createdAt: "2026-11-22T10:00:00.000Z",
    startedAt: null,
    finishedAt: "2026-11-22T10:01:00.000Z",
    heartbeatAt: null,
    ...overrides,
  } as GlueJobRow;
}

function resolve(takes: GlueTakeRow[], jobs: GlueJobRow[], settings?: SongsetBoundarySettings) {
  return resolveGlueTargetSlots({
    items: ITEMS,
    takes,
    jobs,
    ...(settings === undefined ? {} : { settings }),
    now: NOW,
  });
}

describe("resolveGlueTargetSlots", () => {
  it("returns every Junction plus Intro and Outro", () => {
    const targets = resolve([], []);
    expect(targets.map((target) => target.target)).toEqual([
      "junction",
      "junction",
      "intro",
      "outro",
    ]);
    expect(targets[0]).toMatchObject({ fromItemId: "a", toItemId: "b" });
    expect(targets[1]).toMatchObject({ fromItemId: "b", toItemId: null, unavailableReason: "no-next" });
  });

  it("pins the in-use ready take first and exposes independent staleness", () => {
    const takes = [
      take({ id: "take-8", ordinal: 2, descriptorKey: AB8.descriptorKey, descriptorJson: AB8.descriptorJson }),
      take({ id: "take-4", ordinal: 1 }),
    ];
    const jobs = [
      job({ id: "job-8", resultingTakeId: "take-8", createdAt: "2026-11-22T11:00:00.000Z" }),
      job({ id: "job-4", resultingTakeId: "take-4" }),
    ];
    const items = [{ ...ITEMS[0], glueActiveTakeId: "take-4" }, ITEMS[1]];
    const [first] = resolveGlueTargetSlots({ items, takes, jobs, now: NOW });
    expect(first.inUseTakeId).toBe("take-4");
    expect(first.versions.map((slot) => slot.jobId)).toEqual(["job-4", "job-8"]);
    expect(first.versions[0].take).toMatchObject({ id: "take-4", stale: false, status: "ready" });
    expect(first.versions[1].take).toMatchObject({ id: "take-8", stale: false });
  });

  it("marks a take stale when current inputs no longer derive its own descriptor", () => {
    const stale = take({
      id: "take-old",
      descriptorJson: AB.descriptorJson.replace(HASH_A, "d".repeat(64)),
    });
    const [first] = resolve([stale], [job({ resultingTakeId: "take-old" })]);
    expect(first.versions[0].take?.stale).toBe(true);
  });

  it("shows active versions and the newest unsuccessful non-ready history only", () => {
    const jobs = [
      job({
        id: "job-active",
        phase: "preparing",
        active: true,
        resultingTakeId: null,
        createdAt: "2026-11-22T11:00:00.000Z",
      }),
      job({
        id: "job-failed-new",
        phase: "failed",
        active: false,
        resultingTakeId: null,
        createdAt: "2026-11-22T10:30:00.000Z",
      }),
      job({
        id: "job-failed-old",
        phase: "failed",
        active: false,
        resultingTakeId: null,
        createdAt: "2026-11-22T10:00:00.000Z",
      }),
      job({
        id: "job-cancelled",
        phase: "cancelled",
        active: false,
        resultingTakeId: null,
        createdAt: "2026-11-22T09:00:00.000Z",
      }),
    ];
    const [first] = resolve([], jobs);
    expect(first.versions.map((slot) => slot.jobId)).toEqual(["job-active"]);
    expect(first.history?.jobId).toBe("job-failed-new");
    expect(first.history?.phase).toBe("failed");
  });

  it("does not count dismissed history or purged takes as versions", () => {
    const jobs = [
      job({ id: "job-dismissed", dismissedAt: "2026-11-22T11:00:00.000Z", resultingTakeId: null, phase: "failed" }),
      job({ id: "job-purged", resultingTakeId: "take-1" }),
    ];
    const [first] = resolve([take({ purgedAt: "2026-11-22T11:30:00.000Z" })], jobs);
    expect(first.versions).toEqual([]);
    expect(first.history).toBeNull();
  });

  it("uses the boundary settings selection for Intro and Outro identity", () => {
    const settings: SongsetBoundarySettings = {
      intro: { enabled: true, beats: 8, takeId: "take-intro" },
    };
    const takes = [
      take({
        id: "take-intro",
        descriptorKey: "0".repeat(64),
        descriptorJson: "{}",
      }),
    ];
    const jobs = [
      job({
        id: "job-intro",
        target: "intro",
        fromItemId: "a",
        toItemId: null,
        resultingTakeId: "take-intro",
      }),
    ];
    const targets = resolve(takes, jobs, settings);
    const intro = targets.find((target) => target.target === "intro")!;
    expect(intro.inUseTakeId).toBe("take-intro");
    expect(intro.versions[0].take?.id).toBe("take-intro");
  });
});
