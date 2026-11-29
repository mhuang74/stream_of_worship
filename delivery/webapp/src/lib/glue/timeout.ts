import "server-only";

// Async provider windows shared with the render worker
// (spec: specs/async_ai_transition_with_slots_v2.md §7).
export const PROVIDER_SECONDS = 1800 as const;
export const POLL_INTERVAL_SECONDS = 60 as const;
export const RUNPOD_EXECUTION_SECONDS = 300 as const;
export const MODAL_STARTUP_SECONDS = 600 as const;
export const RUNPOD_STARTUP_SECONDS = 600 as const;
export const PRESIGN_SECONDS = 3600 as const;
export const SIMDPS_STALE_SECONDS =
  PROVIDER_SECONDS + MODAL_STARTUP_SECONDS + 300;
export const GLUE_JOB_HEARTBEAT_STALE_SECONDS = 210 as const;
