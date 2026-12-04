import { randomUUID } from "node:crypto";
import { eq } from "drizzle-orm";
import { afterAll, describe, expect, it, vi } from "vitest";
import { closePostgresSmokeDb, db, schema } from "@/db";
import { copySongsetFromShare } from "@/lib/db/shared-songset-clone";
import { deriveGlueJunction, loadGlueItemRows } from "@/lib/glue/quote";

// vi.mock factories must be async-loaded: the smoke config swaps "@/db" for the
// TCP client, so a static import here would bind the real Neon client instead.
vi.mock("@/db/mutation-db", async () => ({ mutationDb: (await import("@/db")).db }));
vi.mock("@/lib/r2/client", () => ({
  createR2ClientFromEnv: () => ({
    copyObject: async () => undefined,
    deleteObjects: async () => undefined,
  }),
}));

afterAll(closePostgresSmokeDb);

describe("clone inserts against real Postgres", () => {
  it("persists songset, items, takes, and a synthetic ready job", async () => {
    const [{ id: ownerId }] = await db.insert(schema.users).values({
      name: "clone owner", email: `clone-owner-${randomUUID()}@test.com`,
    }).returning({ id: schema.users.id });
    const [{ id: recipientId }] = await db.insert(schema.users).values({
      name: "clone recipient", email: `clone-recipient-${randomUUID()}@test.com`,
    }).returning({ id: schema.users.id });

    const songId = randomUUID();
    await db.insert(schema.songs).values({
      id: songId, title: "Clone smoke", sourceUrl: "https://example.com/clone", scrapedAt: "2026-12-05",
    });
    // A Junction descriptor only derives from a real Recording + Arrangement.
    const hash = randomUUID();
    await db.insert(schema.recordings).values({
      contentHash: hash, hashPrefix: hash, songId, originalFilename: "clone.mp3",
      fileSizeBytes: 100, importedAt: "2026-12-05T00:00:00Z", durationSeconds: 12,
      tempoBpm: 120, beats: "[0,0.5,1,11.5]", sections: '[{"label":"Verse","start":0,"end":12}]',
    });
    const arrangement = JSON.stringify({
      version: 1,
      steps: [{ sectionIndex: 0, label: "Verse", startSeconds: 0, endSeconds: 12, manualBounds: true }],
    });

    const songsetId = randomUUID();
    const itemA = randomUUID();
    const itemB = randomUUID();
    await db.insert(schema.songsets).values({ id: songsetId, userId: ownerId, name: "Source set", description: "desc" });
    await db.insert(schema.songsetItems).values([
      { id: itemA, songsetId, songId, recordingHashPrefix: hash, position: 0, glueEnabled: true, glueBeats: 8, arrangementSteps: arrangement },
      { id: itemB, songsetId, songId, recordingHashPrefix: hash, position: 1, arrangementSteps: arrangement },
    ]);

    // Derive the real descriptor the resolver compares against, then store a
    // ready take at that descriptor and select it on item A's Junction.
    const rows = (await loadGlueItemRows([songsetId], ownerId)).get(songsetId) ?? [];
    const derived = deriveGlueJunction(rows[0], rows[1]);
    expect(derived.ok).toBe(true);
    if (!derived.ok) throw new Error(`descriptor derivation failed: ${derived.reason}`);
    const { descriptorKey, descriptorJson } = derived;
    const takeId = randomUUID();
    await db.insert(schema.glueTakes).values({
      id: takeId, userId: ownerId, descriptorKey, descriptorJson, ordinal: 1,
      seed: 7, status: "ready", r2Key: `glues/${ownerId}/${descriptorKey}/take-${takeId}.wav`,
      seconds: 4, metricsJson: "{}", reasonsJson: "[]", audioBytes: 1000,
    });
    await db.insert(schema.glueJobs).values({
      id: randomUUID(), userId: ownerId, songsetId, fromItemId: itemA, toItemId: itemB,
      target: "junction", clientRequestId: randomUUID(), mode: "fast", versionNumber: 1,
      descriptorKey, descriptorJson,
      expectedFromUpdatedAt: new Date(), expectedToUpdatedAt: new Date(),
      phase: "ready", active: false, dispatchState: "dispatched", dispatchAttempt: 1,
      attemptId: randomUUID(), pendingTakeId: null, takeOrdinal: 1, seed: 7,
      providerContacted: true, resultingTakeId: takeId, activeTakeId: takeId,
    });
    await db.update(schema.songsetItems)
      .set({ glueActiveTakeId: takeId })
      .where(eq(schema.songsetItems.id, itemA));

    const result = await copySongsetFromShare(songsetId, recipientId);
    expect(result).not.toBeNull();

    const copied = await db.query.songsets.findFirst({ where: eq(schema.songsets.id, result!.id) });
    expect(copied?.userId).toBe(recipientId);
    expect(copied?.name).toBe("Source set");

    const items = await db.select().from(schema.songsetItems)
      .where(eq(schema.songsetItems.songsetId, result!.id));
    expect(items).toHaveLength(2);
    expect(items.map((row) => row.position).sort()).toEqual([0, 1]);

    const takes = await db.select().from(schema.glueTakes)
      .where(eq(schema.glueTakes.userId, recipientId));
    const jobs = await db.select().from(schema.glueJobs)
      .where(eq(schema.glueJobs.songsetId, result!.id));

    // The source has exactly one in-use junction take, so the copy must carry
    // exactly one take and one synthetic job — and the DB's own CHECK
    // constraints must accept that row shape.
    expect(takes).toHaveLength(1);
    expect(jobs).toHaveLength(1);
    expect(takes[0].userId).toBe(recipientId);
    expect(takes[0].r2Key).toBe(
      `glues/${recipientId}/${takes[0].descriptorKey}/take-${takes[0].id}.wav`,
    );
    for (const job of jobs) {
      expect(job.phase).toBe("ready");
      expect(job.active).toBe(false);
      expect(takes.some((take) => take.id === job.resultingTakeId)).toBe(true);
    }

    // Cleanup keeps the DB usable for repeat runs.
    await db.delete(schema.songsets).where(eq(schema.songsets.id, result!.id));
    await db.delete(schema.glueTakes).where(eq(schema.glueTakes.userId, recipientId));
    await db.delete(schema.songsets).where(eq(schema.songsets.id, songsetId));
    await db.delete(schema.glueTakes).where(eq(schema.glueTakes.userId, ownerId));
    await db.delete(schema.songsetItems).where(eq(schema.songsetItems.songsetId, songsetId));
    await db.delete(schema.recordings).where(eq(schema.recordings.contentHash, hash));
    await db.delete(schema.songs).where(eq(schema.songs.id, songId));
    await db.delete(schema.users).where(eq(schema.users.id, recipientId));
    await db.delete(schema.users).where(eq(schema.users.id, ownerId));
  });
});
