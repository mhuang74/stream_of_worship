"""Shared constants mirroring the webapp's constants.ts.

NOTE: these duplicate ``delivery/webapp/src/lib/constants.ts:1-2``. When a shared
config source lands, prefer that and remove this module.
"""

SONGSET_MAX_SONGS = 5
SONGSET_MAX_DURATION_SECONDS = 1500  # 25 minutes

# Mirrors the analysis service's SOW_FORCED_ALIGN_MAX_TOTAL_SECONDS. Recordings
# longer than this cannot be aligned; 300-900 s recordings are chunked service-side.
FORCED_ALIGN_MAX_DURATION_SECONDS = 900.0

# ---- CLI job-wait budgets (client-side polling limits) ----
# Default budget for waiting on one analysis-service job (20 minutes).
JOB_WAIT_TIMEOUT_SECONDS = 1200.0
# `audio stems backfill` submits GPU separations on Modal; a cold start plus two
# stages routinely exceeds the generic 20-minute budget (observed at 1203s), and the
# client then abandons a job that is still healthy server-side. The worst healthy case
# is the client's own retry ladder: SOW_MODAL_STEM_MAX_ATTEMPTS=2 x the Modal class
# timeout (1800s) = 3600s before the MVSEP fallback even starts, so 2700s was still too
# short; 4200s leaves ~10 minutes of MVSEP headroom on top of that ladder.
STEM_JOB_WAIT_TIMEOUT_SECONDS = 4200.0
# `audio analyze --analysis-tier full` (allin1 structure + stems) needs more (30 minutes).
ANALYZE_JOB_WAIT_TIMEOUT_SECONDS = 1800.0
# `audio components --compute-all-fields` adds per-component audio metadata + LLM
# classification and routinely exceeds 10 minutes (30 minutes).
COMPONENT_JOB_WAIT_TIMEOUT_SECONDS = 1800.0
