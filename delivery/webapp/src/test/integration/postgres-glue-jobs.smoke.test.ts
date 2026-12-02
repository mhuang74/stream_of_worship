import { randomUUID } from "node:crypto";
import { eq, sql } from "drizzle-orm";
import postgres from "postgres";
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { closePostgresSmokeDb, db, schema } from "@/db";
import { deleteSongset, deleteSongsetItem, listSongsetSummaries } from "@/lib/db/songsets";
import { createGlueJobDeps, deleteGlueVersion, describeGlueError, dismissGlueJob, glueJobRepository } from "@/lib/glue/jobs";
import { readGlueQuota } from "@/lib/glue/quota";
import { getGlueQuote } from "@/lib/glue/quote";
import { loadSongsetBoundaries, updateSongsetBoundary } from "@/lib/glue/boundaries";
import { computeRenderState, createRenderGlueSnapshot, updateSongsetEdgeCrossfade } from "@/lib/db/songsets";
import { deleteSongsetItemWithGlue } from "@/lib/glue/cleanup";
import { repairBorrowedTakes } from "@/lib/glue/repair-borrowed-takes";
import { preciseTimestamp } from "@/lib/db/timestamps";

vi.mock("@/db/mutation-db", async () => ({ mutationDb: (await import("@/db")).db }));

const now = new Date("2026-11-23T00:00:00Z");
let userId: number;
let songId: string;
let songsetId: string;
let fromItemId: string;
let toItemId: string;

const snapshotStorage = {
  headObject: async () => ({ contentLength: 1000, eTag: null }),
  copyObject: async () => undefined,
  deleteObjects: async () => undefined,
};

beforeEach(async () => {
  const [{ id }] = await db.insert(schema.users).values({
    name: "Glue smoke user",
    email: `glue-smoke-${randomUUID()}@test.com`,
  }).returning({ id: schema.users.id });
  userId = id;
  songId = randomUUID();
  songsetId = randomUUID();
  fromItemId = randomUUID();
  toItemId = randomUUID();
  await db.insert(schema.songs).values({
    id: songId,
    title: "Glue smoke song",
    sourceUrl: "https://example.com/glue-smoke",
    scrapedAt: "2026-11-23",
  });
  await db.insert(schema.songsets).values({ id: songsetId, userId, name: "Glue smoke songset" });
  await db.insert(schema.songsetItems).values([
    { id: fromItemId, songsetId, songId, position: 0 },
    { id: toItemId, songsetId, songId, position: 1 },
  ]);
});

afterEach(async () => {
  await db.delete(schema.users).where(eq(schema.users.id, userId));
  await db.delete(schema.songs).where(eq(schema.songs.id, songId));
});

afterAll(closePostgresSmokeDb);

function jobInput() {
  return {
    userId,
    songsetId,
    fromItemId,
    toItemId,
    jobId: randomUUID(),
    clientRequestId: randomUUID(),
    attemptId: randomUUID(),
    pendingTakeId: randomUUID(),
    reservationId: randomUUID(),
    mode: "standard" as const,
    beats: 4 as const,
    descriptorKey: "d".repeat(64),
    descriptorJson: "{}",
    expectedFromUpdatedAt: now,
    expectedToUpdatedAt: now,
    seed: 12345,
    now,
  } as const;
}

async function insertFailedJob(takeOrdinal: number) {
  const { jobId, reservationId, now: failedAt, ...fields } = jobInput();
  await db.insert(schema.glueJobs).values({
    ...fields,
    id: jobId,
    takeOrdinal,
    versionNumber: takeOrdinal,
    active: false,
    phase: "failed",
    dispatchState: "dispatched",
    providerContacted: true,
    paidReservationId: reservationId,
    paidReservationState: "consumed",
    retryKind: "free",
    heartbeatAt: failedAt,
    finishedAt: failedAt,
  });
  await db.insert(schema.gluePaidAttempts).values({
    id: reservationId,
    userId,
    glueJobId: jobId,
    mode: "standard",
    state: "consumed",
    consumedAt: failedAt,
  });
  return jobId;
}

describe("Glue jobs on Postgres", () => {
  it("pins a boundary take and preserves its job when the boundary item is deleted", async () => {
    const hash = randomUUID();
    await db.insert(schema.recordings).values({
      contentHash: hash, hashPrefix: hash, songId, originalFilename: "test.mp3",
      fileSizeBytes: 100, importedAt: now.toISOString(), durationSeconds: 12,
      tempoBpm: 120, beats: "[0,0.5,1,11.5]", sections: '[{"label":"Verse","start":0,"end":12}]',
    });
    try {
      await db.update(schema.songsetItems).set({
        recordingHashPrefix: hash,
        updatedAt: sql`${now.toISOString()}::timestamptz + interval '99 microseconds'`,
        arrangementSteps: JSON.stringify({
          version: 1,
          steps: [{ sectionIndex: 0, label: "Verse", startSeconds: 0, endSeconds: 12, manualBounds: true }],
        }),
      }).where(eq(schema.songsetItems.id, fromItemId));
      await db.update(schema.songsetItems).set({ recordingHashPrefix: hash, updatedAt: now })
        .where(eq(schema.songsetItems.id, toItemId));
      const quote = await getGlueQuote({ songsetId, userId, target: "intro", beats: 8 });
      expect(quote).toMatchObject({ fromItemId, toItemId: fromItemId, seconds: 4 });
      const [{ boundarySettings }] = await db.select().from(schema.songsets)
        .where(eq(schema.songsets.id, songsetId));
      const [boundary] = await loadSongsetBoundaries(songsetId, userId, boundarySettings);
      const input = jobInput();
      const descriptorJson = JSON.stringify({
        v: 1, target: "intro", model: "music_v2_5", promptVersion: 1, excerptSeconds: 12,
        simdps: { model: "acestep-v15-base", steps: 100, outerContextSeconds: 2 },
        beats: 8, toTempoBpm: 120, recording: { contentHash: hash, steps: [[0, 12]] },
      });
      expect(await glueJobRepository.createJobAtomically({
        ...input, target: "intro", toItemId: fromItemId, beats: 8,
        descriptorKey: quote!.descriptorKey, descriptorJson,
      })).toMatchObject({ kind: "created", job: { target: "intro", boundaryItemId: fromItemId } });
      const [stored] = await db.select({
        expected: preciseTimestamp(schema.glueJobs.expectedFromUpdatedAt),
      }).from(schema.glueJobs).where(eq(schema.glueJobs.id, input.jobId));
      expect(stored.expected).toBe("2026-11-23T00:00:00.000099Z");
      expect(await db.transaction((tx) => createRenderGlueSnapshot(
        tx, songsetId, userId, randomUUID(), snapshotStorage
      )))
        .toMatchObject({ preflight: null, snapshot: [] });
      const takeId = randomUUID();
      await db.insert(schema.glueTakes).values({
        id: takeId, userId, descriptorKey: boundary.descriptorKey!, descriptorJson, ordinal: 1,
        seed: 123, status: "ready", r2Key: "glues/ready.wav", seconds: 4,
        metricsJson: JSON.stringify({ audioSha256: "a".repeat(64) }),
      });
      await db.update(schema.glueJobs).set({ active: false, phase: "ready", resultingTakeId: takeId, activeTakeId: takeId })
        .where(eq(schema.glueJobs.id, input.jobId));
      expect(await updateSongsetBoundary(songsetId, userId, "intro", { takeId })).toBe("saved");
      const renderId = randomUUID();
      const pinned = await db.transaction((tx) => createRenderGlueSnapshot(
        tx, songsetId, userId, renderId, snapshotStorage
      ));
      expect(pinned).toMatchObject({
        preflight: null,
        snapshot: [{
          target: "intro", take_id: takeId, seconds: 4, edge_treatment_version: 1,
          exit_crossfade_ms: 30,
          from_updated_at: stored.expected, to_updated_at: stored.expected,
        }],
      });
      const queued = JSON.stringify(pinned.snapshot);
      await db.insert(schema.renderJobs).values({
        id: renderId, songsetId, userId, glueTransitions: queued,
      });
      await db.update(schema.songsets).set({ latestRenderJobId: renderId })
        .where(eq(schema.songsets.id, songsetId));
      const edit = { target: "intro", side: "exit", milliseconds: 120 } as const;
      expect(await updateSongsetEdgeCrossfade(songsetId, userId + 1000, edit)).toBe(false);
      expect(await updateSongsetEdgeCrossfade(songsetId, userId, edit)).toBe(true);
      expect(await computeRenderState(songsetId)).toBe("rendering");
      const [persisted] = await db.select().from(schema.renderJobs)
        .where(eq(schema.renderJobs.id, renderId));
      expect(persisted.glueTransitions).toBe(queued);
      await db.update(schema.renderJobs).set({
        status: "completed", completedAt: new Date(), mp3R2Key: "already-rendered.mp3",
      }).where(eq(schema.renderJobs.id, renderId));
      expect(await computeRenderState(songsetId)).toBe("stale");

      const next = await db.transaction((tx) => createRenderGlueSnapshot(
        tx, songsetId, userId, randomUUID(), snapshotStorage
      ));
      expect(next.snapshot[0]).toMatchObject({
        exit_crossfade_ms: 120, take_id: takeId,
        from_updated_at: stored.expected, to_updated_at: stored.expected,
      });
      expect(pinned.durationSeconds! - next.durationSeconds!).toBeCloseTo(0.09);
      await db.update(schema.songsets).set({
        boundarySettings: {
          intro: { enabled: true, beats: 8, takeId: null, selections: { [quote!.descriptorKey]: takeId } },
        },
      }).where(eq(schema.songsets.id, songsetId));
      expect(await updateSongsetBoundary(songsetId, userId, "intro", { takeId: null })).toBe("saved");
      const [turnedOff] = await db.select().from(schema.songsets).where(eq(schema.songsets.id, songsetId));
      expect(turnedOff.boundarySettings.intro).toMatchObject({
        enabled: false, beats: 8, takeId: null, selections: {},
      });
      const copiedId = randomUUID();
      await db.insert(schema.songsets).values({
        id: copiedId,
        userId,
        name: "Borrowed intro fixture",
        boundarySettings: {
          intro: { enabled: true, beats: 8, takeId, selections: { [quote!.descriptorKey]: takeId } },
        },
      });
      const [sourceItem] = await db.select().from(schema.songsetItems)
        .where(eq(schema.songsetItems.id, fromItemId));
      await db.insert(schema.songsetItems).values({
        id: randomUUID(), songsetId: copiedId, songId, position: 0,
        recordingHashPrefix: sourceItem.recordingHashPrefix,
        arrangementSteps: sourceItem.arrangementSteps,
      });
      expect(await updateSongsetBoundary(copiedId, userId, "intro", { takeId })).toBe("stale");
      const deps = createGlueJobDeps({ deleteObjects: vi.fn(async () => undefined) });
      await expect(deleteGlueVersion({ jobId: input.jobId, userId }, deps).catch(describeGlueError))
        .resolves.toMatchObject({ status: 409, body: { code: "GLUE_VERSION_IN_USE" } });
      expect(await repairBorrowedTakes(userId, false)).toEqual({ junctions: 0, boundaries: 1 });
      expect(await repairBorrowedTakes(userId, true)).toEqual({ junctions: 0, boundaries: 1 });
      expect(await repairBorrowedTakes(userId, true)).toEqual({ junctions: 0, boundaries: 0 });
      const [copy] = await db.select().from(schema.songsets).where(eq(schema.songsets.id, copiedId));
      expect(copy.boundarySettings.intro).toMatchObject({ enabled: false, takeId: null, selections: {} });

      expect(await updateSongsetBoundary(songsetId, userId, "intro", { takeId })).toBe("saved");
      await expect(deleteGlueVersion({ jobId: input.jobId, userId }, deps).catch(describeGlueError))
        .resolves.toMatchObject({ status: 409, body: { code: "GLUE_VERSION_IN_USE" } });
      expect(await updateSongsetBoundary(songsetId, userId, "intro", { takeId: null })).toBe("saved");
      await db.update(schema.songsets).set({
        boundarySettings: { intro: { enabled: false, beats: 8, takeId: null, selections: { remembered: takeId } } },
      }).where(eq(schema.songsets.id, songsetId));
      await expect(deleteGlueVersion({ jobId: input.jobId, userId }, deps))
        .resolves.toMatchObject({ purged: true });
      expect(deps.deleteObjects).toHaveBeenCalledTimes(1);
      expect(await deleteSongsetItem(fromItemId, songsetId, userId)).toBe(true);
      expect(await glueJobRepository.findJob(input.jobId, userId)).toMatchObject({ target: "intro" });
      expect(await db.transaction((tx) => createRenderGlueSnapshot(
        tx, songsetId, userId, randomUUID(), snapshotStorage
      )))
        .toEqual({ preflight: null, snapshot: [] });
    } finally {
      await db.delete(schema.recordings).where(eq(schema.recordings.contentHash, hash));
    }
  });

  it("serializes a Standard reactivation against closing admission", async () => {
    const jobId = await insertFailedJob(1);
    const closer = postgres(process.env.SOW_DATABASE_URL!, { max: 1 });
    const writer = postgres(process.env.SOW_DATABASE_URL!, { max: 1 });
    let closing: Promise<unknown> | undefined;
    try {
      const [{ pid }] = await closer`SELECT pg_backend_pid() AS pid`;
      await writer.begin(async (tx) => {
        await tx`UPDATE glue_jobs SET active = true, phase = 'queued' WHERE id = ${jobId}`;
        closing = closer`UPDATE glue_standard_admission SET closed = true WHERE id = 1`.execute();
        // The closer must wait on the row share lock taken by the insert/update trigger.
        for (let tries = 0; tries < 100; tries++) {
          const [{ blocked }] = await tx`
            SELECT pg_backend_pid() = ANY(pg_blocking_pids(${pid})) AS blocked
          `;
          if (blocked) return;
          await new Promise((resolve) => setTimeout(resolve, 10));
        }
        throw new Error("Admission closure did not wait for the writer");
      });
      await closing;
      const [row] = await closer`SELECT active FROM glue_jobs WHERE id = ${jobId}`;
      expect(row.active).toBe(true);
      const blocked = await glueJobRepository.createJobAtomically(jobInput()).catch(describeGlueError);
      expect(blocked).toMatchObject({ status: 503, body: { code: "GLUE_STANDARD_PAUSED" } });
    } finally {
      await closing?.catch(() => undefined);
      await closer`UPDATE glue_standard_admission SET closed = false WHERE id = 1`;
      await Promise.all([writer.end(), closer.end()]);
    }
  });

  it("blocks paid Standard retries and redispatch without reserving quota, while allowing Fast and staging", async () => {
    const redispatchId = await insertFailedJob(1);
    const stagingId = await insertFailedJob(2);
    const retryId = await insertFailedJob(3);
    const fastId = await insertFailedJob(4);
    await db.update(schema.glueJobs).set({
      mode: "fast", providerContacted: false, phase: "dispatch-failed", paidReservationState: "released",
    }).where(eq(schema.glueJobs.id, fastId));
    await db.update(schema.gluePaidAttempts).set({ mode: "fast", state: "released" })
      .where(eq(schema.gluePaidAttempts.glueJobId, fastId));
    await db.update(schema.glueJobs).set({
      providerContacted: false, phase: "dispatch-failed", paidReservationState: "released",
    }).where(eq(schema.glueJobs.id, redispatchId));
    await db.update(schema.gluePaidAttempts).set({ state: "released" })
      .where(eq(schema.gluePaidAttempts.glueJobId, redispatchId));
    await db.update(schema.glueJobs).set({
      rawResponseR2Key: "test/response.pcm", rawResponseSha256: "1".repeat(64), rawResponseBytes: 42,
    }).where(eq(schema.glueJobs.id, stagingId));
    await db.update(schema.glueStandardAdmission).set({ closed: true });
    try {
      const paused = { status: 503, body: { code: "GLUE_STANDARD_PAUSED" } };
      await expect(glueJobRepository.createJobAtomically({ ...jobInput(), dismissJobId: retryId })
        .catch(describeGlueError)).resolves.toMatchObject(paused);
      await expect(glueJobRepository.prepareRedispatch(redispatchId, userId, randomUUID(), now)
        .catch(describeGlueError)).resolves.toMatchObject(paused);
      await expect(glueJobRepository.prepareResume(retryId, userId, randomUUID(), now)
        .catch(describeGlueError)).resolves.toMatchObject(paused);
      expect(await db.select().from(schema.gluePaidAttempts)
        .where(eq(schema.gluePaidAttempts.glueJobId, redispatchId))).toMatchObject([{ state: "released" }]);
      expect(await glueJobRepository.findJob(retryId, userId)).toMatchObject({ dismissedAt: null });
      await expect(glueJobRepository.prepareRetryProcessing(stagingId, userId, randomUUID(), now))
        .resolves.toMatchObject({ kind: "prepared", job: { phase: "staging", active: true } });
      await expect(glueJobRepository.prepareRedispatch(fastId, userId, randomUUID(), now))
        .resolves.toMatchObject({ kind: "prepared", job: { mode: "fast", active: true } });
    } finally {
      await db.update(schema.glueStandardAdmission).set({ closed: false });
    }
  });

  it("clears a recent heartbeat when re-queuing a free failure", async () => {
    const jobId = await insertFailedJob(1);
    const attemptId = randomUUID();
    const resumedAt = new Date(now.getTime() + 1_000);

    await expect(glueJobRepository.prepareResume(jobId, userId, attemptId, resumedAt))
      .resolves.toMatchObject({
        kind: "prepared",
        phase: "queued",
        job: { attemptId, heartbeatAt: null, active: true },
      });
  });

  it.each([
    ["outgoing junction item", () => deleteSongsetItem(fromItemId, songsetId, userId)],
    ["incoming junction item", () => deleteSongsetItem(toItemId, songsetId, userId)],
    ["songset", () => deleteSongset(songsetId, userId)],
  ])("keeps quota consumed after deleting the %s", async (_, remove) => {
    for (let ordinal = 1; ordinal <= 10; ordinal++) {
      await insertFailedJob(ordinal);
    }

    expect(await remove()).toBe(true);
    expect(await glueJobRepository.listJobsForSongset(songsetId, userId)).toEqual([]);
    const resetAt = new Date(now.getTime() + 24 * 60 * 60 * 1000).toISOString();
    expect(await readGlueQuota(userId, now)).toMatchObject({
      standard: { used: 10, remaining: 0, resetAt },
      fast: { used: 0, remaining: 2, resetAt: null },
    });
    expect(await glueJobRepository.createJobAtomically(jobInput())).toEqual({
      kind: "quota",
      mode: "standard",
      used: 10,
      limit: 10,
      resetAt,
    });
  });
});

describe("Glue deletion cleanup", () => {
  async function insertActiveJob(versionNumber: number) {
    const input = jobInput();
    await db.insert(schema.glueJobs).values({
      ...input,
      id: input.jobId,
      versionNumber,
      takeOrdinal: versionNumber,
      active: true,
      phase: "queued",
      dispatchState: "pending",
      paidReservationState: "reserved",
      heartbeatAt: null,
      nextPollAt: new Date(now.getTime() + 60_000),
      rawResponseR2Key: `glues/${userId}/jobs/${input.jobId}/response.pcm`,
    });
    await db.insert(schema.gluePaidAttempts).values({
      id: input.reservationId,
      userId,
      glueJobId: input.jobId,
      mode: "standard",
      state: "reserved",
    });
    return input;
  }

  it("cancels, releases, and deletes pending keys before the item cascade", async () => {
    const input = await insertActiveJob(20);
    const deleted: string[] = [];
    expect(
      await deleteSongsetItemWithGlue(fromItemId, songsetId, userId, async (keys) => {
        deleted.push(...keys);
      })
    ).toBe(true);
    expect(deleted).toContain(
      `glue-simdps-tmp/staged/${userId}/jobs/${input.jobId}/${input.pendingTakeId}.wav`
    );
    expect(deleted).toContain(`glues/${userId}/jobs/${input.jobId}/response.pcm`);
    expect(await glueJobRepository.findJob(input.jobId, userId)).toBeNull();
    const attempts = await db
      .select()
      .from(schema.gluePaidAttempts)
      .where(eq(schema.gluePaidAttempts.id, input.reservationId));
    expect(attempts[0]).toMatchObject({ state: "released", glueJobId: null });
  });

  it("rolls back and keeps the job when R2 deletion fails", async () => {
    const input = await insertActiveJob(21);
    await expect(
      deleteSongsetItemWithGlue(fromItemId, songsetId, userId, async () => {
        throw new Error("r2 unavailable");
      })
    ).rejects.toMatchObject({ code: "GLUE_DELETE_FAILED" });
    expect(await glueJobRepository.findJob(input.jobId, userId)).toMatchObject({
      active: true,
      phase: "queued",
    });
    expect(
      await db.select().from(schema.songsetItems).where(eq(schema.songsetItems.id, fromItemId))
    ).toHaveLength(1);
  });

  it("keeps boundary versions and their notifications when the source item is deleted", async () => {
    const input = jobInput();
    const descriptorJson = JSON.stringify({
      v: 1, target: "intro", model: "music_v2_5", promptVersion: 1, excerptSeconds: 12,
      simdps: { model: "acestep-v15-base", steps: 100, outerContextSeconds: 2 },
      beats: 4, toTempoBpm: 120, recording: { contentHash: "a".repeat(64), steps: [[0, 12]] },
    });
    const takeId = randomUUID();
    await db.insert(schema.glueTakes).values({
      id: takeId, userId, descriptorKey: "boundary-descriptor", descriptorJson, ordinal: 40,
      seed: 1, status: "ready", r2Key: "glues/boundary.wav", seconds: 4,
      metricsJson: JSON.stringify({ audioSha256: "a".repeat(64) }),
    });
    await db.insert(schema.glueJobs).values({
      ...input, id: input.jobId, target: "intro", fromItemId: null, toItemId: null,
      boundaryItemId: fromItemId, versionNumber: 30, takeOrdinal: 30,
      active: false, phase: "ready",
      dispatchState: "dispatched", resultingTakeId: takeId, finishedAt: now,
      descriptorKey: "boundary-descriptor", descriptorJson,
    });
    await db.insert(schema.glueNotifications).values({
      id: randomUUID(), userId, songsetId, jobId: input.jobId, kind: "ready",
    });
    const deleted: string[] = [];
    expect(
      await deleteSongsetItemWithGlue(fromItemId, songsetId, userId, async (keys) => {
        deleted.push(...keys);
      })
    ).toBe(true);
    expect(deleted).toEqual([]);
    expect(await db.select().from(schema.glueTakes).where(eq(schema.glueTakes.id, takeId)))
      .toMatchObject([{ purgedAt: null, r2Key: "glues/boundary.wav" }]);
    expect(await glueJobRepository.findJob(input.jobId, userId)).toMatchObject({
      target: "intro", boundaryItemId: null, resultingTakeId: takeId, dismissedAt: null,
    });
    expect(await db.select().from(schema.glueNotifications)
      .where(eq(schema.glueNotifications.jobId, input.jobId))).toHaveLength(1);
  });

  it("retries a failed R2 purge and deletes unrecorded staging keys on dismissal", async () => {
    const jobId = await insertFailedJob(1);
    const job = await glueJobRepository.findJob(jobId, userId);
    const deleteObjects = vi.fn<(keys: readonly string[]) => Promise<void>>()
      .mockRejectedValueOnce(new Error("R2 unavailable"))
      .mockResolvedValue(undefined);
    const deps = { ...createGlueJobDeps(), deleteObjects };
    await expect(dismissGlueJob({ jobId, userId }, deps).catch(describeGlueError))
      .resolves.toMatchObject({ status: 502, body: { code: "GLUE_DELETE_FAILED" } });
    expect(await glueJobRepository.findJob(jobId, userId)).toMatchObject({ dismissedAt: null });
    await expect(dismissGlueJob({ jobId, userId }, deps)).resolves.toEqual({ jobId, dismissed: true });
    expect(deleteObjects).toHaveBeenLastCalledWith(expect.arrayContaining([
      `glue-simdps-tmp/staged/${userId}/jobs/${jobId}/${job?.pendingTakeId}.wav`,
      `glues/${userId}/${job?.descriptorKey}/take-${job?.pendingTakeId}.wav`,
    ]));
  });

  it("counts active, auditionable and failed versions, excluding all saved selections", async () => {
    const selectedItem = randomUUID();
    const selectedBoundary = randomUUID();
    const selectedByDescriptor = randomUUID();
    const auditionable = randomUUID();
    const purged = randomUUID();
    const readyIds = [selectedItem, selectedBoundary, selectedByDescriptor, auditionable, purged];
    for (const [index, takeId] of readyIds.entries()) {
      const input = jobInput();
      await db.insert(schema.glueTakes).values({
        id: takeId, userId, descriptorKey: input.descriptorKey, descriptorJson: "{}",
        ordinal: index + 1, seed: 1, status: "ready", seconds: 4,
        r2Key: takeId === purged ? null : `glues/${takeId}.wav`,
        purgedAt: takeId === purged ? now : null,
      });
      await db.insert(schema.glueJobs).values({
        ...input, id: input.jobId, versionNumber: index + 1, takeOrdinal: index + 1,
        pendingTakeId: null, active: false, phase: "ready", dispatchState: "dispatched",
        resultingTakeId: takeId, finishedAt: now,
      });
    }
    await db.update(schema.songsetItems).set({ glueActiveTakeId: selectedItem })
      .where(eq(schema.songsetItems.id, fromItemId));
    await db.update(schema.songsets).set({
      boundarySettings: {
        intro: { enabled: true, beats: 4, takeId: selectedBoundary },
        outro: {
          enabled: true, beats: 4, takeId: null, selections: { descriptor: selectedByDescriptor },
        },
      },
    }).where(eq(schema.songsets.id, songsetId));
    await insertActiveJob(20);
    const failed = await insertFailedJob(21);
    const dismissed = await insertFailedJob(22);
    await db.update(schema.glueJobs).set({ dismissedAt: now })
      .where(eq(schema.glueJobs.id, dismissed));

    expect(await listSongsetSummaries(userId, 10, 0)).toMatchObject({
      songsets: [{ id: songsetId, glueCounts: { active: 1, ready: 1, failed: 1 } }],
    });
    await expect(glueJobRepository.prepareResume(failed, userId, randomUUID(), now))
      .rejects.toMatchObject({ code: "GLUE_SLOTS_FULL" });

    const [{ id: readyJobId }] = await db.select({ id: schema.glueJobs.id }).from(schema.glueJobs)
      .where(eq(schema.glueJobs.resultingTakeId, auditionable));
    const deleteObjects = vi.fn().mockRejectedValue(new Error("R2 unavailable"));
    const deps = { ...createGlueJobDeps(), deleteObjects };
    await expect(deleteGlueVersion({ jobId: readyJobId, userId }, deps).catch(describeGlueError))
      .resolves.toMatchObject({ status: 502, body: { code: "GLUE_DELETE_FAILED" } });
    expect(await db.select().from(schema.glueTakes).where(eq(schema.glueTakes.id, auditionable)))
      .toMatchObject([{ purgedAt: null, r2Key: `glues/${auditionable}.wav` }]);
  });
});
