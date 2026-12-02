import { describe, expect, it } from "vitest";

import {
  buildGluePreviewWindow,
  contextSecondsForTempo,
} from "@/lib/audio/glue-preview";

describe("contextSecondsForTempo", () => {
  it("returns exactly four beats at the song's tempo", () => {
    expect(contextSecondsForTempo(120)).toBe(2);
    expect(contextSecondsForTempo(72)).toBeCloseTo(3.3333, 4);
  });

  it("falls back to 1 s per beat when the tempo is unusable", () => {
    expect(contextSecondsForTempo(null)).toBe(4);
    expect(contextSecondsForTempo(0)).toBe(4);
  });
});

describe("buildGluePreviewWindow", () => {
  it("surrounds the transition with one bar of context on each side", () => {
    const clip = buildGluePreviewWindow({
      glue: { startSeconds: 100, endSeconds: 104 },
      outgoing: { startSeconds: 40, endSeconds: 100, tempoBpm: 120 },
      incoming: { startSeconds: 104, endSeconds: 200, tempoBpm: 100 },
    });
    expect(clip?.startSeconds).toBe(98);
    expect(clip?.endSeconds).toBeCloseTo(106.4, 4);
    expect(clip?.leadInSeconds).toBe(2);
  });

  it("keeps the Recording context fixed as the overlap length changes", () => {
    const outgoing = { startSeconds: 40, endSeconds: 100, tempoBpm: 120 };
    for (const overlap of [0.03, 0.12]) {
      const incoming = { startSeconds: 104 - 2 * overlap, endSeconds: 200, tempoBpm: 120 };
      const clip = buildGluePreviewWindow({
        glue: { startSeconds: 100 - overlap, endSeconds: 104 - overlap },
        outgoing,
        incoming,
      });
      expect(clip?.startSeconds).toBe(98);
      expect(clip!.endSeconds - incoming.startSeconds).toBe(2);
    }
  });

  it("clamps to the two songs that own the junction", () => {
    const clip = buildGluePreviewWindow({
      glue: { startSeconds: 45, endSeconds: 49 },
      outgoing: { startSeconds: 44, endSeconds: 45, tempoBpm: 120 },
      incoming: { startSeconds: 49, endSeconds: 50, tempoBpm: 120 },
    });
    expect(clip?.startSeconds).toBe(44);
    expect(clip?.endSeconds).toBe(50);
  });

  it("clamps the lead-out to the transport total", () => {
    // A junction at the very end of the Songset: the lead-out would run past the
    // transport, where the boundary could never fire.
    const clip = buildGluePreviewWindow({
      glue: { startSeconds: 100, endSeconds: 104 },
      outgoing: { startSeconds: 40, endSeconds: 100, tempoBpm: 120 },
      incoming: { startSeconds: 104, endSeconds: 105, tempoBpm: 100 },
      limitSeconds: 104.5,
    });
    expect(clip?.endSeconds).toBe(104.5);
  });

  it("returns null when the clamp leaves no audio", () => {
    expect(
      buildGluePreviewWindow({
        glue: { startSeconds: 100, endSeconds: 100 },
        outgoing: { startSeconds: 100, endSeconds: 100, tempoBpm: 120 },
        incoming: { startSeconds: 100, endSeconds: 100, tempoBpm: 120 },
      })
    ).toBeNull();
  });
});
