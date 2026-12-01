# Stem backfill handover (Modal-first stem separation)

Scope: **stem backfill only** — continue the catalog drain and prove jobs are progressing and
completing, with the analysis service and the Modal app on the right version. Nothing else.

Branch: `stem_backfill_1201`. Commits: `f74622f0e4` (backend inversion + docs + tests),
`ac11decb21` (graphify refresh).

## 1. State at handover (facts, not plans)

| Item | State |
|---|---|
| Code | Committed and pushed on `stem_backfill_1201` |
| Modal app `sow-stems` | Deployed 2026-12-01 ~00:52Z with `max_containers=4` (`App deployed in 2.951s`, https://modal.com/apps/mhuang74/main/deployed/sow-stems) |
| Analysis service container | **RUNNING** — restarted with `docker start analysis-service-analysis-dev-1` at ~01:00Z after an unexplained `Exited (137)` (`OOMKilled=false`, host had ~13 GB free); `modal_token_configured True`, `Application startup complete` 01:02:48Z |
| Endpoint | `http://100.121.214.94:8000/api/v1/health` → 200, `stem_separation = {backend: "modal", app: "sow-stems", status: "configured"}` |
| Job store (`/cache/jobs.db`, volume `analysis-service_analysis-cache`) | `stem_separation`: 117 completed, 13 cancelled, **13 requeued** (12 distinct recordings — `f44bf4bd11f3` was submitted twice) |
| Catalog gaps remaining | **277** (`sow-admin audio stems audit --format ids \| wc -l`; audit exits 1 while gaps exist) |
| Last client run | `sow-admin audio stems backfill f44bf4bd11f3` → job `job_702d6083d079` submitted OK, then `Connection refused`: the *client* died with the container, the job did not fail. It is one of the 13 now requeued |

Proven live before the kill (post-restart, new code):

- Container log shows the new entry line: `Starting stem separation (Modal with MVSEP fallback)...` (43 occurrences).
- Every processing job's `stage` was `modal_separation`; **zero** occurrences of
  `waiting_for_mvsep_quota_reset`, `MVSEP stage:`, or `Modal stem separation failed` in that window.
- 4 jobs completed through the Modal path; two verified with all three stems
  (`d82c45ff6c32`, `155ff348c7af` → `vocals_dry.flac`, `vocals.flac`, `instrumental.flac` in R2).
- `GET /api/v1/health` reported `services.stem_separation = {backend: "modal", app: "sow-stems", status: "configured"}`.

## 2. Verify the Modal app is the right version (do this first)

```bash
cd ops/analysis-service
grep -n "max_containers" modal_apps/stem_separator_app.py        # must show max_containers=4
export MODAL_TOKEN_ID="$(grep -m1 '^MODAL_TOKEN_ID=' /opt/sow/.env | cut -d= -f2- | tr -d '\"')"
export MODAL_TOKEN_SECRET="$(grep -m1 '^MODAL_TOKEN_SECRET=' /opt/sow/.env | cut -d= -f2- | tr -d '\"')"
uv run --no-project --with 'modal>=1.2.6,<2' modal deploy modal_apps/stem_separator_app.py
uv run --no-project --with 'modal>=1.2.6,<2' modal app list | grep -i sow-stems   # state: deployed
```

`modal app list` only shows the app's *creation* date, so it is **not** a version check — the
authoritative check is re-running `modal deploy` (idempotent, ~3 s when the image is cached) and
reading the `✓ App deployed` line. Concurrency proof afterwards:
`modal app logs sow-stems` should show up to 4 container ids working at once.

Mismatch symptom to watch for: all jobs sit on `modal_separation` while `modal app logs sow-stems`
shows a single container — that means the deployed app is still the 2-container build.

## 3. Start the service on the new code

```bash
cd ops/analysis-service
docker start analysis-service-analysis-dev-1        # preserves the container's env (Modal + MVSEP tokens)
```

Do **not** use `docker compose up -d analysis-dev` without `--env-file /opt/sow/.env` — that
recreates the container from shell interpolation and drops `MODAL_TOKEN_*`, `SOW_MVSEP_API_KEY`,
`SOW_ANALYSIS_API_KEY`. `docker start` and `docker compose restart analysis-dev` both keep the
existing container env; `docker start` also works on a container that was recreated earlier (but
then it revives whatever env that recreation baked in). After any start, confirm the startup config
table shows `MODAL_TOKEN_ID (set)`, `modal_token_configured True`, `MVSEP SOW_MVSEP_API_KEY (set)`.

The service mounts `./src` read-only at `/workspace/src` (`DEV_MODE=true`), so a restart is enough
to pick up the new worker. Definitive version check on the running container:

```bash
docker exec analysis-service-analysis-dev-1 \
  grep -c "_separate_stems_with_fallback" /workspace/src/sow_analysis/workers/stem_separation.py   # expect >=2
curl -s http://100.121.214.94:8000/api/v1/health | python3 -m json.tool | grep -A3 stem_separation
```

Startup takes 1–3 minutes before `Application startup complete` (health probes to R2/LLM/DashScope).
On startup the queue prints `Recovered N interrupted jobs` and requeues every PROCESSING job as
`queued`/stage `requeued` (`workers/queue.py:296-311`). **Do not re-submit those recordings through
`stems backfill`** — they are already in the queue and a duplicate submission separates the same
audio twice (the R2 `checking_cache` short-circuit only helps once the first pass has written the
stems). Those Modal calls may already have finished before the kill, in which case the requeued job
completes in seconds at no GPU cost.

Job-store inspection without starting the service:

```bash
docker cp analysis-service-analysis-dev-1:/cache/jobs.db /tmp/jobs.db
python3 -c "import sqlite3;c=sqlite3.connect('/tmp/jobs.db');[print(r) for r in c.execute(\"select status,stage,count(*) from jobs where type='stem_separation' group by status,stage\")]"
python3 -c "import sqlite3;c=sqlite3.connect('/tmp/jobs.db');[print(r) for r in c.execute(\"select id,substr(content_hash,1,12),status,stage from jobs where type='stem_separation' and status in ('queued','processing')\")]"
```

## 4. Drive the backfill

```bash
cd /home/mhuang/Development/stream_of_worship
# how many gaps remain (exit 1 while gaps exist; --songsets-only is the deploy gate)
uv run --project ops/admin-cli --extra admin sow-admin audio stems audit --format ids --limit 200 | tee /tmp/stem-gaps.txt | wc -l

# drain in batches of ~20; 4 Modal L4 containers => ~4 concurrent separations
head -20 /tmp/stem-gaps.txt | uv run --project ops/admin-cli --extra admin sow-admin audio stems backfill --stdin --yes
```

Notes:

- The client wait budget per job is now `STEM_JOB_WAIT_TIMEOUT_SECONDS = 4200` s
  (`ops/admin-cli/src/stream_of_worship/admin/constants.py`), up from the generic 1200 s that
  abandoned a healthy job at 1203 s. The 4200 s covers the client's own retry ladder
  (`SOW_MODAL_STEM_MAX_ATTEMPTS=2` × the Modal class `timeout=1800` = 3600 s) plus ~10 min of MVSEP
  headroom. A budget below 3600 s still abandons a live job whenever Modal hits its kill switch.
- Backlog math observed in this session: 13 queued jobs against `max_containers=4` produced queue
  waits of ~1800 s per job. Drain in **small batches (≤20)** so a batch cannot outlive the per-job
  budget, or use `--no-wait` and verify via the API.
- `--no-wait` submits and exits; use it for a large batch, then verify via the API (§5) instead of
  holding a terminal for hours.
- A client-side `Connection refused`/timeout does **not** mean the job failed. Re-check the job via
  the API before resubmitting; a resubmit of an already-separated recording is cheap anyway
  (`checking_cache` short-circuit).

## 5. Verify progress and completion

API key and base URL come from `/opt/sow/.env` (`SOW_ANALYSIS_API_KEY`) and the admin CLI config
(the service answers on `http://100.121.214.94:8000`).

```bash
KEY=$(grep -m1 '^SOW_ANALYSIS_API_KEY=' /opt/sow/.env | cut -d= -f2- | tr -d '"')
# per-job stage (watch modal_separation -> complete; fallback_mvsep means MVSEP ran)
curl -s -H "Authorization: Bearer $KEY" http://100.121.214.94:8000/api/v1/jobs/job_XXXX | python3 -m json.tool | grep -E '"status"|"stage"|"progress"'
# fleet view
curl -s -H "Authorization: Bearer $KEY" "http://100.121.214.94:8000/api/v1/jobs?job_type=stem_separation" \
  | python3 -c "import json,sys,collections; d=json.load(sys.stdin); print(collections.Counter((j['status'],j['stage']) for j in d).most_common())"
```

Stage vocabulary (persisted in the DB `stage` column):

- `modal_separation` — Modal call in flight (primary backend; set before the call).
- `fallback_mvsep` — Modal raised; the whole pipeline is now running on MVSEP.
- `waiting_for_mvsep_quota_reset` — **only** reachable on the MVSEP fallback path.
- `requeued` — restart recovery picked the job up again.
- `complete` — finished; `result.vocals_dry_url` / `vocals_url` / `instrumental_url` populated.

`mvsep_stage1_*` / `mvsep_stage2_*` only appear in the container log (`MVSEP stage: ...`), never in
the DB: `stage_callback` writes them in memory only. On a healthy Modal-first run that log line is
absent.

Per-job completion proof (three S3 URLs, no `null`):

```bash
curl -s -H "Authorization: Bearer $KEY" http://100.121.214.94:8000/api/v1/jobs/job_XXXX \
  | python3 -c "import json,sys; r=json.load(sys.stdin)['result']; print(r['vocals_dry_url'], r['vocals_url'], r['instrumental_url'])"
```

Catalog-side proof (row updated by `stems backfill`, not by the job): `sow-admin audio show <SONG_ID>`
prints Stems/Instrumental/Vocals/Vocals(dry). `audio show` takes a **SONG_ID**, not a hash prefix —
get it from `sow-admin audio list` or by grepping the recording row for the hash prefix.

Fleet math: `audit --format ids | wc -l` before vs after a batch is the authoritative drain measure;
`audio stems audit` exits 1 while any gap exists and 0 when the catalog is clean.

## 6. Known failure modes seen in this session

1. **Container killed mid-run (exit 137, `OOMKilled=false`).** Host had ~13 GB free, so this was not
   a memory limit; cause unknown (external stop/kill). Symptom seen by the client: the CLI's
   `wait_for_completion` poll raises `Max retries exceeded ... Connection refused` and the batch
   reports failures. Recovery: `docker start` → the 13 stranded jobs requeue automatically.
2. **Unbounded stem fan-out (design question, not the crash cause).** `JobType.STEM_SEPARATION`
   dispatch in `workers/queue.py:505-510` has no semaphore: every queued/recovered stem job calls
   Modal at once (13 concurrent client calls observed), each downloading the audio and reading it
   into memory before the Modal call. Modal itself caps execution at `max_containers=4`, so the
   excess waits inside Modal and shows up as long queue waits (~1800 s at 13 deep). The exit 137
   was **not** memory pressure (`OOMKilled=false`, ~13 GB free, death 13 s after startup), so do not
   add a semaphore as a crash fix. If you want the bound anyway, size it to the Modal cap
   (`SOW_STEM_MAX_CONCURRENT=4`) around `_process_stem_separation_job`; do **not** raise
   `max_containers` to compensate — that multiplies paid L4 containers.
3. **MVSEP is now the fallback only.** `SOW_MVSEP_ENABLED=true` + `SOW_MVSEP_API_KEY` set in the
   running container keep the secondary path alive; a `fallback_mvsep` stage means Modal failed
   (inspect `modal app logs sow-stems` for that request id). If MVSEP is disabled/absent and Modal
   fails, the job fails with `Stem separation failed on Modal and MVSEP` — that is expected, not a
   backfill bug.

## 7. Baseline verification already run (do not repeat)

- `cd ops/analysis-service && uv run --extra dev pytest tests/ -q` → 1114 passed, 8 skipped.
- `uv run --project ops/admin-cli --python 3.11 --extra admin --extra test pytest ops/admin-cli/tests -q`
  → 1716 passed, 303 deselected.
- `tests/test_mvsep_fallback.py` (29 tests) covers Modal-first ordering, MVSEP fallback, and the
  "both failed" raise path.

Re-run only the narrow check if you touch the worker: `uv run --extra dev pytest
tests/test_mvsep_fallback.py -q`.

## 8. Open item at handover

`audio stems backfill` has not yet been proven end-to-end from the CLI on this branch: the one
attempt died because the service went down mid-wait. The proof still owed is a clean
`Done: N succeeded, 0 failed` from `backfill` (or `--no-wait` plus API verification) together with
the stage sequence showing `modal_separation` before `complete` and no `MVSEP stage:` log lines.
