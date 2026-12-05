import type { GlueBeats } from "./descriptor";

export const GLUE_BEAT_CHOICES = [2, 4, 8, 16] as const;
export const MIN_JUNCTION_GENERATION_SECONDS = 3;

/** Coerce a persisted beat count to a supported choice; anything else is 4. */
export function normalizeGlueBeats(value: number): GlueBeats {
  return value === 2 || value === 4 || value === 8 || value === 16 ? value : 4;
}

