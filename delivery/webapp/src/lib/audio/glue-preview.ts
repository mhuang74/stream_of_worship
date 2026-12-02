import { secondsPerBeat } from "@/lib/musical-time";

// The one-shot "listen to this Generated Transition" window: song context, the
// transition, and the incoming song's context. Pure and client-safe.

export const GLUE_PREVIEW_BEATS_PER_BAR = 4;

export interface GluePreviewClip {
  startSeconds: number;
  endSeconds: number;
  leadInSeconds: number;
  leadOutSeconds: number;
}

/** One four-beat bar at the neighboring song's tempo, with a 60 BPM fallback. */
export function contextSecondsForTempo(tempoBpm: number | null): number {
  return GLUE_PREVIEW_BEATS_PER_BAR * secondsPerBeat(tempoBpm);
}

/**
 * Clamps the context window to the two songs that actually own it, so the
 * preview never leaks into a third song, and to `limitSeconds` (the transport's
 * total) so a clip that reaches the Songset end still ends. Null when the clamp
 * leaves no audio.
 */
export function buildGluePreviewWindow(args: {
  glue: { startSeconds: number; endSeconds: number };
  outgoing: { startSeconds: number; endSeconds: number; tempoBpm: number | null };
  incoming: { startSeconds: number; endSeconds: number; tempoBpm: number | null };
  limitSeconds?: number;
}): GluePreviewClip | null {
  const leadInSeconds = contextSecondsForTempo(
    args.outgoing.tempoBpm ?? args.incoming.tempoBpm
  );
  const leadOutSeconds = contextSecondsForTempo(
    args.incoming.tempoBpm ?? args.outgoing.tempoBpm
  );
  const startSeconds = Math.max(
    args.outgoing.startSeconds,
    Math.min(args.glue.startSeconds, args.outgoing.endSeconds - leadInSeconds)
  );
  const endSeconds = Math.min(
    args.incoming.endSeconds,
    Math.max(args.glue.endSeconds, args.incoming.startSeconds + leadOutSeconds),
    args.limitSeconds ?? Number.POSITIVE_INFINITY
  );
  if (!(endSeconds > startSeconds)) return null;
  return { startSeconds, endSeconds, leadInSeconds, leadOutSeconds };
}
