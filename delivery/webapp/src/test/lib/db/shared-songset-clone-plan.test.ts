import { describe, it, expect } from "vitest";

import type { ResolvedGlueJunction } from "@/lib/glue/resolve";
import type { glueTakes } from "@/db/schema";
import {
  buildSharedSongsetClone,
  type BuildSharedSongsetCloneInput,
  type VisibleSourceItem,
} from "@/lib/db/shared-songset-clone-plan";

const NOW = new Date("2026-03-01T10:00:00Z");
const NEW_SONGSET_ID = "new-songset";
const RECIPIENT = 77;
const SOURCE_HASH_A = "a".repeat(64);
const SOURCE_HASH_B = "b".repeat(64);

function item(overrides: Partial<VisibleSourceItem> & { id: string }): VisibleSourceItem {
  return {
    songId: `song-${overrides.id}`,
    recordingHashPrefix: SOURCE_HASH_A,
    position: 0,
    gapBeats: 2,
    crossfadeEnabled: 1,
    crossfadeDurationSeconds: 1.5,
    keyShiftSemitones: 0,
    tempoRatio: 1,
    arrangementSteps: null,
    glueEnabled: false,
    glueBeats: 4,
    ...overrides,
  };
}

function take(overrides: Partial<typeof glueTakes.$inferSelect> & { id: string }): typeof glueTakes.$inferSelect {
  return {
    userId: 1,
    descriptorKey: "descriptor-a",
    descriptorJson: '{"v":2}',
    ordinal: 1,
    seed: 1234,
    status: "ready",
    r2Key: `glues/1/descriptor-a/take-${overrides.id}.wav`,
    seconds: 4.5,
    rawResponseR2Key: "glues/1/jobs/j/response.pcm",
    rawResponseSha256: "sha",
    rawResponseBytes: 100,
    metricsJson: "{}",
    reasonsJson: "[]",
    errorCode: null,
    purgedAt: null,
    audioBytes: 720_000,
    createdAt: NOW,
    updatedAt: NOW,
    ...overrides,
  };
}

function junction(
  overrides: Partial<ResolvedGlueJunction> & { fromItemId: string },
): ResolvedGlueJunction {
  return {
    toItemId: null,
    glueEnabled: false,
    glueBeats: 4,
    descriptorKey: null,
    state: "disabled",
    selectedTake: null,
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
    ...overrides,
  };
}

function selectedTake(id: string, descriptorKey: string) {
  return {
    id,
    ordinal: 1,
    seconds: 4.5,
    beats: 4,
    r2Key: `glues/1/${descriptorKey}/take-${id}.wav`,
    descriptorKey,
    status: "ok" as const,
    reasons: [],
  };
}

function baseInput(
  overrides: Partial<BuildSharedSongsetCloneInput> = {},
): BuildSharedSongsetCloneInput {
  return {
    now: NOW,
    newSongsetId: NEW_SONGSET_ID,
    newUserId: RECIPIENT,
    source: {
      name: "Sunday Morning",
      description: "Easter set",
      boundarySettings: {},
      edgeCrossfades: {},
    },
    items: [],
    junctions: [],
    boundaries: [],
    takes: [],
    sourceJobs: new Map(),
    copiedSourceTakeIds: new Set(),
    newTakeIdBySourceTakeId: new Map(),
    takeOrdinalBySourceTakeId: new Map(),
    ...overrides,
  };
}

describe("buildSharedSongsetClone", () => {
  it("copies items, arrangements, transition parameters, and remaps in-use transitions", () => {
    const items = [
      item({
        id: "src-a",
        position: 0,
        gapBeats: 3,
        crossfadeEnabled: 1,
        crossfadeDurationSeconds: 2.25,
        keyShiftSemitones: -2,
        tempoRatio: 1.05,
        arrangementSteps: '[{"section":"verse","repeats":2}]',
        glueEnabled: true,
        glueBeats: 8,
      }),
      item({ id: "src-b", position: 1, recordingHashPrefix: SOURCE_HASH_B }),
    ];
    const sourceTake = take({ id: "src-take-junction", descriptorKey: "descriptor-j" });
    const introTake = take({ id: "src-take-intro", descriptorKey: "descriptor-intro" });
    const junctionTakeIdBySource = new Map([
      ["src-take-junction", "new-take-junction"],
      ["src-take-intro", "new-take-intro"],
    ]);

    const built = buildSharedSongsetClone(
      baseInput({
        source: {
          name: "Sunday Morning",
          description: "Easter set",
          boundarySettings: {
            intro: { enabled: true, beats: 8, takeId: "src-take-intro" },
          },
          edgeCrossfades: {
            intro: 120,
            "junction:src-a:entrance": 120,
            "junction:src-a:exit": 30,
            "junction:src-b:entrance": 120,
          },
        },
        items,
        junctions: [
          junction({
            fromItemId: "src-a",
            toItemId: "src-b",
            glueEnabled: true,
            glueBeats: 8,
            descriptorKey: "descriptor-j",
            state: "ready",
            selectedTake: selectedTake("src-take-junction", "descriptor-j"),
          }),
          junction({ fromItemId: "src-b", toItemId: null }),
        ],
        boundaries: [
          junction({
            target: "intro",
            fromItemId: "src-a",
            toItemId: "src-a",
            glueEnabled: true,
            glueBeats: 8,
            descriptorKey: "descriptor-intro",
            state: "ready",
            selectedTake: selectedTake("src-take-intro", "descriptor-intro"),
          }),
        ],
        takes: [sourceTake, introTake],
        sourceJobs: new Map([
          [
            "src-take-junction",
            [
              {
                id: "job-1",
                userId: 1,
                songsetId: "src-songset",
                fromItemId: "src-a",
                toItemId: "src-b",
                target: "junction",
                boundaryItemId: null,
                boundaryRevision: null,
                clientRequestId: "cr",
                mode: "fast",
                versionNumber: 1,
                descriptorKey: "descriptor-j",
                descriptorJson: "{}",
                expectedFromUpdatedAt: NOW,
                expectedToUpdatedAt: NOW,
                phase: "ready",
                active: false,
                dispatchState: "dispatched",
                dispatchAttempt: 1,
                attemptId: "attempt",
                pendingTakeId: null,
                takeOrdinal: 1,
                seed: 99,
                paidReservationId: null,
                paidReservationState: null,
                providerContacted: true,
                providerPhase: null,
                providerStatus: null,
                providerContextJson: null,
                retryKind: null,
                resultingTakeId: "src-take-junction",
                activeTakeId: "src-take-junction",
                rawResponseR2Key: null,
                rawResponseSha256: null,
                rawResponseBytes: null,
                errorCode: null,
                errorDetail: null,
                heartbeatAt: null,
                nextPollAt: null,
                dismissedAt: null,
                createdAt: NOW,
                startedAt: NOW,
                finishedAt: NOW,
                updatedAt: NOW,
              },
            ],
          ],
        ]),
        copiedSourceTakeIds: new Set(["src-take-junction", "src-take-intro"]),
        newTakeIdBySourceTakeId: junctionTakeIdBySource,
        takeOrdinalBySourceTakeId: new Map([
          ["src-take-junction", 5],
          ["src-take-intro", 2],
        ]),
      }),
    );

    expect(built.skippedGeneratedTransitions).toBe(0);
    expect(built.songsetValues.name).toBe("Sunday Morning");
    expect(built.songsetValues.description).toBe("Easter set");
    expect(built.songsetValues.userId).toBe(RECIPIENT);
    expect(built.songsetValues.boundaryUpdatedAt).toEqual(NOW);

    // Items: renumbered 0..n-1, everything else verbatim.
    expect(built.itemValues).toHaveLength(2);
    const [first, second] = built.itemValues;
    expect(first.position).toBe(0);
    expect(second.position).toBe(1);
    expect(first.gapBeats).toBe(3);
    expect(first.crossfadeDurationSeconds).toBe(2.25);
    expect(first.keyShiftSemitones).toBe(-2);
    expect(first.tempoRatio).toBe(1.05);
    expect(first.arrangementSteps).toBe('[{"section":"verse","repeats":2}]');
    expect(second.arrangementSteps).toBeNull();
    expect(first.glueBeats).toBe(8);
    expect(first.glueEnabled).toBe(true);
    expect(first.glueActiveTakeId).toBe("new-take-junction");
    // Last item has no Junction.
    expect(second.glueEnabled).toBe(false);
    expect(second.glueActiveTakeId).toBeNull();

    // Takes: recipient-owned, new ids, destination keys, no raw response.
    expect(built.takeValues).toHaveLength(2);
    const junctionTake = built.takeValues.find((row) => row.id === "new-take-junction");
    const introTakeRow = built.takeValues.find((row) => row.id === "new-take-intro");
    expect(junctionTake).toMatchObject({
      userId: RECIPIENT,
      descriptorKey: "descriptor-j",
      status: "ready",
      ordinal: 5,
      purgedAt: null,
      r2Key: `glues/${RECIPIENT}/descriptor-j/take-new-take-junction.wav`,
      rawResponseR2Key: null,
      rawResponseSha256: null,
      rawResponseBytes: null,
      audioBytes: 720_000,
    });
    expect(introTakeRow?.ordinal).toBe(2);

    // Boundary settings remap the intro take and keep the fresh revision.
    const intro = built.songsetValues.boundarySettings?.intro;
    expect(intro).toMatchObject({ enabled: true, beats: 8, takeId: "new-take-intro" });
    expect(intro?.selections).toEqual({ "descriptor-intro": "new-take-intro" });
    expect(intro?.revision).toBeTruthy();

    // Edge crossfades: junction keys remapped, trailing item's key dropped.
    expect(built.songsetValues.edgeCrossfades).toEqual({
      intro: 120,
      [`junction:${first.id}:entrance`]: 120,
      [`junction:${first.id}:exit`]: 30,
    });

    // Synthetic jobs mirror the copied usages.
    expect(built.jobValues).toHaveLength(2);
    const junctionJob = built.jobValues.find((job) => job.target === "junction");
    expect(junctionJob).toMatchObject({
      userId: RECIPIENT,
      songsetId: NEW_SONGSET_ID,
      fromItemId: first.id,
      toItemId: second.id,
      boundaryItemId: null,
      boundaryRevision: null,
      phase: "ready",
      active: false,
      versionNumber: 1,
      mode: "fast",
      seed: 99,
      dispatchState: "dispatched",
      dispatchAttempt: 1,
      resultingTakeId: "new-take-junction",
      activeTakeId: "new-take-junction",
      takeOrdinal: 5,
      paidReservationId: null,
      paidReservationState: null,
      providerContacted: true,
      pendingTakeId: null,
      dismissedAt: null,
    });
    const introJob = built.jobValues.find((job) => job.target === "intro");
    expect(introJob).toMatchObject({
      fromItemId: null,
      toItemId: null,
      boundaryItemId: first.id,
      boundaryRevision: intro?.revision,
      resultingTakeId: "new-take-intro",
      activeTakeId: "new-take-intro",
    });
  });

  it("copies an empty source into an empty Songset", () => {
    const built = buildSharedSongsetClone(baseInput());

    expect(built.itemValues).toEqual([]);
    expect(built.takeValues).toEqual([]);
    expect(built.jobValues).toEqual([]);
    expect(built.skippedGeneratedTransitions).toBe(0);
    expect(built.songsetValues.name).toBe("Sunday Morning");
    expect(built.songsetValues.description).toBe("Easter set");
    expect(built.songsetValues.boundarySettings).toEqual({});
    expect(built.songsetValues.edgeCrossfades).toEqual({});
    expect(built.songsetValues.boundaryUpdatedAt).toBeUndefined();
  });

  it("preserves generation intent and counts a skipped transition when audio was not copied", () => {
    const items = [item({ id: "src-a", glueEnabled: true, glueBeats: 16 }), item({ id: "src-b" })];

    const built = buildSharedSongsetClone(
      baseInput({
        source: {
          name: "Sunday Morning",
          description: null,
          boundarySettings: { intro: { enabled: true, beats: 8, takeId: "src-intro" } },
          edgeCrossfades: { intro: 120, "junction:src-a:entrance": 120 },
        },
        items,
        junctions: [
          junction({
            fromItemId: "src-a",
            toItemId: "src-b",
            glueEnabled: true,
            glueBeats: 16,
            state: "ready",
            selectedTake: selectedTake("src-take-junction", "descriptor-j"),
          }),
        ],
        boundaries: [
          junction({
            target: "intro",
            fromItemId: "src-a",
            toItemId: "src-a",
            glueEnabled: true,
            state: "ready",
            selectedTake: selectedTake("src-intro", "descriptor-intro"),
          }),
        ],
        takes: [
          take({ id: "src-take-junction", descriptorKey: "descriptor-j" }),
          take({ id: "src-intro", descriptorKey: "descriptor-intro" }),
        ],
        // Audio copy failed for every take.
        copiedSourceTakeIds: new Set(),
        newTakeIdBySourceTakeId: new Map([
          ["src-take-junction", "new-take-junction"],
          ["src-intro", "new-take-intro"],
        ]),
      }),
    );

    expect(built.skippedGeneratedTransitions).toBe(2);
    expect(built.takeValues).toEqual([]);
    expect(built.jobValues).toEqual([]);
    // Intent survives so the editor shows "needs generation".
    expect(built.itemValues[0].glueEnabled).toBe(true);
    expect(built.itemValues[0].glueBeats).toBe(16);
    expect(built.itemValues[0].glueActiveTakeId).toBeNull();
    expect(built.songsetValues.boundarySettings?.intro).toMatchObject({
      enabled: true,
      beats: 8,
      takeId: null,
    });
    expect(built.songsetValues.boundarySettings?.intro?.selections).toBeUndefined();
  });

  it("drops glue state from an item whose next item was omitted", () => {
    // src-b was soft-deleted, so src-a becomes the copy's last item.
    const items = [item({ id: "src-a", glueEnabled: true }), item({ id: "src-c" })];

    const built = buildSharedSongsetClone(
      baseInput({
        items,
        junctions: [
          junction({
            fromItemId: "src-a",
            toItemId: "src-b",
            glueEnabled: true,
            state: "ready",
            selectedTake: selectedTake("src-take", "descriptor-j"),
          }),
          junction({ fromItemId: "src-b", toItemId: "src-c", glueEnabled: true }),
        ],
        takes: [take({ id: "src-take" })],
        copiedSourceTakeIds: new Set(["src-take"]),
        newTakeIdBySourceTakeId: new Map([["src-take", "new-take"]]),
      }),
    );

    expect(built.itemValues).toHaveLength(2);
    expect(built.itemValues[0].glueEnabled).toBe(false);
    expect(built.itemValues[0].glueActiveTakeId).toBeNull();
    expect(built.itemValues[1].glueEnabled).toBe(false);
    expect(built.jobValues).toEqual([]);
    // The dropped usage is not "skipped": its Junction no longer exists.
    expect(built.skippedGeneratedTransitions).toBe(0);
  });

  it("normalizes unsupported beat counts to 4", () => {
    const built = buildSharedSongsetClone(
      baseInput({
        source: {
          name: "Sunday Morning",
          description: null,
          boundarySettings: { outro: { enabled: false, beats: 7 as never, takeId: null } },
          edgeCrossfades: {},
        },
        items: [item({ id: "src-a", glueBeats: 5 })],
      }),
    );

    expect(built.itemValues[0].glueBeats).toBe(4);
    expect(built.songsetValues.boundarySettings?.outro?.beats).toBe(4);
  });
});
