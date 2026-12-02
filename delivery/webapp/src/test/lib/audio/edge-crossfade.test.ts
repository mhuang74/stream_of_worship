import { expect, it } from "vitest";
import { buildArrangementTimeline, glueVisualWindow, type TimelineItemSource } from "@/lib/arrangements";
import { toSongsetLyricLines } from "@/lib/arrangements-listen";
import { mixEdge, planEdge, type EdgeCrossfadeMs, type Stereo } from "@/lib/glue/edge-crossfade";
import { chapterLineHeadings } from "@/lib/render/chapter-sections";
import fixture from "../../fixtures/edge-crossfade.cross_language.json";

it.each(fixture.pcm)("$name", (test) => {
  const rate = fixture.sampleRate;
  const plan = planEdge(test.ms as EdgeCrossfadeMs, test.leftFrames / rate / 2, test.rightFrames / rate / 2)!;
  const overlap = Math.round(plan.overlapSeconds * rate);
  expect(overlap).toBe(test.overlapFrames);
  function pcm([left, right]: number[], frames: number): Stereo {
    return [new Float32Array(frames).fill(left), new Float32Array(frames).fill(right)];
  }
  const patch = mixEdge(
    pcm(test.left, test.leftFrames), pcm(test.right, test.rightFrames), rate, overlap,
    Math.round(plan.leftSeconds * rate), Math.round(plan.rightSeconds * rate),
  );
  expect(patch[0]).toHaveLength(test.patchFrames);
  for (const [index, left, right] of test.probes) {
    expect(patch[0][index]).toBeCloseTo(left, 5);
    expect(patch[1][index]).toBeCloseTo(right, 5);
  }
});

it("shifts lyric and chapter positions using the same Intro, Junction and Outro layout", () => {
  const test = fixture.timeline;
  const take = (id: string, edgeMs: number) => ({ id, seconds: test.takeSeconds, edgeMs: edgeMs as EdgeCrossfadeMs });
  const source = (itemId: string): TimelineItemSource => ({
    itemId, recordingHashPrefix: itemId, recordingDurationSeconds: test.recordingSeconds,
    recordingSections: [{ label: "verse", start: 0, end: test.recordingSeconds }],
  });
  const items = [
    { ...source("a"), intro: take("intro", test.introMs), glueTakeId: "junction",
      glueSeconds: test.takeSeconds,
      glueEdgeMs: { entrance: test.entranceMs as EdgeCrossfadeMs, exit: test.exitMs as EdgeCrossfadeMs } },
    source("b"),
    { ...source("c"), crossfadeEnabled: true, crossfadeDurationSeconds: test.ordinaryFadeSeconds,
      outro: take("outro", test.outroMs) },
  ];
  const timeline = buildArrangementTimeline(items);
  expect(timeline.totalSeconds).toBeCloseTo(test.totalSeconds, 9);
  const chapters = timeline.items.map((item, index) => {
    expect(item.startSeconds).toBeCloseTo(test.starts[index], 9);
    const [line] = toSongsetLyricLines(item.clips, [{ text: "Lyrics", timeSeconds: 0.25 }], null);
    expect(line.globalTimeSeconds).toBeCloseTo(test.starts[index] + 0.25, 9);
    return {
      position: index + 1, songTitle: item.itemId, startSeconds: item.startSeconds,
      endSeconds: item.startSeconds + item.durationSeconds,
      lines: [{ startSeconds: line.globalTimeSeconds, text: line.text }],
    };
  });
  const windows = timeline.items.flatMap((item) => [item.glueWindowBefore, item.glueWindowAfter])
    .filter((window) => window != null).map(glueVisualWindow);
  windows.forEach(({ startSeconds, endSeconds }, index) => {
    expect(startSeconds).toBeCloseTo(test.visualWindows[index][0], 9);
    expect(endSeconds).toBeCloseTo(test.visualWindows[index][1], 9);
  });
  expect(chapterLineHeadings(chapters, items)?.map((row) => row.length)).toEqual([1, 1, 1]);
  expect(timeline.items[2].crossfadeSeconds).toBe(1);
});

it("reserves the existing ordinary fade before planning a Generated Transition edge", () => {
  const items: TimelineItemSource[] = [
    { itemId: "a", recordingHashPrefix: "a", recordingDurationSeconds: 4,
      intro: { id: "intro", seconds: 1, edgeMs: 120 } },
    { itemId: "b", recordingHashPrefix: "b", recordingDurationSeconds: 6,
      crossfadeEnabled: true, crossfadeDurationSeconds: 3.95 },
  ];
  const timeline = buildArrangementTimeline(items);
  expect(timeline.items[0].glueWindowBefore?.exit).toMatchObject({ overlapSeconds: 0 });
  expect(timeline.items[0].glueWindowBefore?.exit?.rightSeconds).toBeCloseTo(0.05, 9);
  expect(timeline.items[1].crossfadeSeconds).toBe(3.95);
});
