export type EdgeCrossfadeMs = 30 | 120;
export type EdgeSide = "entrance" | "exit";
export type EdgeLocation =
  | { target: "intro"; side: "exit" }
  | { target: "outro"; side: "entrance" }
  | { target: "junction"; itemId: string; side: EdgeSide };
export type EdgeCrossfadeEdit = EdgeLocation & { milliseconds: EdgeCrossfadeMs };
export type EdgeCrossfades = Partial<Record<string, EdgeCrossfadeMs>>;

export function edgeKey(location: EdgeLocation): string {
  return location.target === "junction"
    ? `junction:${location.itemId}:${location.side}`
    : location.target;
}

export function crossfadeLength(settings: EdgeCrossfades | undefined, location: EdgeLocation): EdgeCrossfadeMs {
  return settings?.[edgeKey(location)] === 120 ? 120 : 30;
}

export function junctionCrossfades(settings: EdgeCrossfades | undefined, itemId: string) {
  return {
    entrance: crossfadeLength(settings, { target: "junction", itemId, side: "entrance" }),
    exit: crossfadeLength(settings, { target: "junction", itemId, side: "exit" }),
  };
}

export function boundaryCrossfade(settings: EdgeCrossfades | undefined, target: "intro" | "outro") {
  return crossfadeLength(settings, target === "intro" ? { target, side: "exit" } : { target, side: "entrance" });
}

export function resolvedEdgeCrossfades(settings: EdgeCrossfades | undefined, itemIds: string[]): EdgeCrossfades {
  const result: EdgeCrossfades = {
    intro: boundaryCrossfade(settings, "intro"),
    outro: boundaryCrossfade(settings, "outro"),
  };
  for (const itemId of itemIds.slice(0, -1)) {
    const lengths = junctionCrossfades(settings, itemId);
    result[edgeKey({ target: "junction", itemId, side: "entrance" })] = lengths.entrance;
    result[edgeKey({ target: "junction", itemId, side: "exit" })] = lengths.exit;
  }
  return result;
}

export interface EdgePlan {
  leftSeconds: number;
  rightSeconds: number;
  overlapSeconds: number;
}

export function planEdge(ms: EdgeCrossfadeMs | undefined, left: number, right: number): EdgePlan | undefined {
  if (ms === undefined || left <= 0 || right <= 0) return undefined;
  const overlap = ms / 1000;
  return {
    leftSeconds: Math.min(0.75, left),
    rightSeconds: Math.min(0.75, right),
    overlapSeconds: Math.min(left, right) + 1e-9 >= overlap ? overlap : 0,
  };
}

/** Channel-major stereo PCM, with the left tail and right head in playback order. */
export type Stereo = [Float32Array, Float32Array];

function rmsDb(samples: Stereo, start: number, end: number): number {
  let sum = 0;
  for (const channel of samples) {
    for (let i = start; i < end; i++) sum += channel[i] ** 2;
  }
  return 10 * Math.log10(sum / (2 * (end - start)));
}

/** Patch in playback order: left taper, shared overlap, right taper. */
export function mixEdge(
  left: Stereo, right: Stereo, rate: number, overlap: number,
  l = left[0].length, r = right[0].length,
): Stereo {
  const leftStart = left[0].length - l;
  const measure = Math.round(0.2 * rate);
  const a = rmsDb(left, Math.max(0, left[0].length - measure), left[0].length);
  const b = rmsDb(right, 0, Math.min(right[0].length, measure));
  const db = Math.min(a, b) < -50 ? 0 : Math.max(-6, Math.min(6, (b - a) / 2));
  const ramp = overlap === 0 ? Math.min(l, r, Math.round(0.01 * rate)) : 0;
  const patch: Stereo = [new Float32Array(l + r - overlap), new Float32Array(l + r - overlap)];
  // A constant multiplier per frame is linear in dB. Calculate the
  // multiplier once so the browser's hot loop stays small.
  const leftStep = 10 ** (db / (20 * Math.max(1, l - 1)));
  const rightStep = 10 ** (db / (20 * Math.max(1, r - 1)));
  let level = 1;
  for (let i = 0; i < l; i++) {
    const distance = l - 1 - i;
    const gain = level
      * (ramp > 1 ? Math.min(1, distance / (ramp - 1)) : 1)
      * (distance < overlap ? Math.cos((overlap - 1 - distance) * Math.PI / (2 * Math.max(1, overlap - 1))) : 1);
    patch[0][i] = left[0][leftStart + i] * gain;
    patch[1][i] = left[1][leftStart + i] * gain;
    level *= leftStep;
  }
  level = r > 1 ? 10 ** (-db / 20) : 1;
  for (let i = 0; i < r; i++) {
    const gain = level
      * (ramp > 1 ? Math.min(1, i / (ramp - 1)) : 1)
      * (i < overlap ? Math.sin(i * Math.PI / (2 * Math.max(1, overlap - 1))) : 1);
    patch[0][l - overlap + i] += right[0][i] * gain;
    patch[1][l - overlap + i] += right[1][i] * gain;
    level *= rightStep;
  }
  for (let i = 0; i < patch[0].length; i++) {
    const peak = Math.max(Math.abs(patch[0][i]), Math.abs(patch[1][i]));
    if (peak <= 0.99) continue;
    patch[0][i] *= 0.99 / peak;
    patch[1][i] *= 0.99 / peak;
  }
  return patch;
}
