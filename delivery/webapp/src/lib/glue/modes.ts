import "server-only";

import { isElevenLabsConfigured } from "@/lib/glue/elevenlabs-config";
import type { GlueMode } from "@/lib/glue/quota";

// Provider eligibility for the two immutable Glue modes (spec:
// specs/async_ai_transition_with_slots_v2.md §3). Presence-only checks: no
// credential is ever returned, logged, or forwarded.

export function isFastConfigured(): boolean {
  return isElevenLabsConfigured();
}

export function isStandardConfigured(): boolean {
  return process.env.SOW_GLUE_STANDARD_ENABLED === "1" &&
    Boolean(process.env.SOW_GLUE_SQS_QUEUE_URL);
}

export function isGlueModeConfigured(mode: GlueMode): boolean {
  return mode === "fast" ? isFastConfigured() : isStandardConfigured();
}
