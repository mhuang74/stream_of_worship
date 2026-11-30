# Handover — real-credential verification of the SimDPS stem-guide change

Written 2026-11-30 11:15 UTC. Branch `fix/depop-prototype-splices`, HEAD `98e74aac`, level with
`origin/fix/depop-prototype-splices` (0 ahead, 0 behind), working tree clean.
PR **[#370](https://github.com/mhuang74/stream_of_worship/pull/370)** — `MERGEABLE` / `CLEAN`, all seven
checks `SUCCESS` at `98e74aac`.

## Read this first

- **Nothing is broken and nothing is uncommitted.** All code, tests and docs for the change are pushed.
  This document describes only what still needs a live environment.
- **No credential value appears in this file, by design.** Everything is referred to by file path and
  variable name. `reports/` is committed and pushed; a pasted DSN or API key would be a permanent leak.
  The values live in `/opt/sow/.env` (R2, database, analysis, MVSEP, RunPod, Modal, ElevenLabs) and in
  `~/.config/stream-of-worship-admin/config.toml` (a plaintext Neon owner DSN in the uncommented `url =`
  line — note it is committed nowhere but is world-readable on this host).
- The tree may have advanced. `git log`, `git status` and `gh pr view 370` are the source of truth; this
  document is the map.

## Prerequisites — get these right or the first command fails for the wrong reason

```bash
set -a && . /opt/sow/.env && set +a
```

- **`sow-admin` reads `~/.config/stream-of-worship-admin/config.toml`** — *not* `~/.config/sow/config.toml`
  (that is the TUI/lab app). Its `[service] analysis_url` is the tailnet `http://100.121.214.94:8000`.
  Confirm with `sow-admin config show` before blaming the network.
- All R2 and database access comes from `SOW_R2_*` and `SOW_DATABASE_URL` in `/opt/sow/.env`.
- **`AnalysisClient()` raises at construction**, not at first request, if `SOW_ANALYSIS_API_KEY` is unset
  (`ops/admin-cli/.../services/analysis.py:210-213`). A failure there means the env did not load; it is
  not a service problem.
- `AnalysisClient.health_check()` calls `/api/v1/health` with **no** `Authorization` header, so it is a
  reachability probe only. If it refuses, the service is down or not listening on the bound IP — check
  `ss -ltnp | grep 8000` on the host before restarting anything.

## What the change is

Pinned production SimDPS arm to the 2026-11-30 blind-rating winner (`solo_lowpass`, `candidate_weight`
0.2) and made the incoming **instrumental stem** a required catalog input instead of silently falling
back to the vocal mix. Decision record: `docs/adr/0021-simdps-solo-lowpass-stem-guide.md`. Operator
procedure: `docs/glue-operator-runbook.md` §"SimDPS image and execution budget".

Three things are proven only against fakes and need a live environment:

| # | Claim | Proven where |
|---|---|---|
| A | The image runs `method="solo"`, `config="solo_lowpass"`, `weight=0.2`, `steps=100` and reports `arm`/`candidate_weight` | `delivery/render-worker/tests/test_simdps_handler.py` (fake inpainter) |
| B | `sampling_seconds` fits the 300 s execution budget | **not measured anywhere** |
| C | A missing stem fails the job terminal `failed`, `retry_kind=free`, no provider contact, corrected webapp copy | `tests/test_glue_runpod.py`, `tests/test_glue_jobs.py` (fakes) |

## Verified with real credentials (do not redo)

Run against the real catalog R2 bucket and the real Postgres, 2026-11-30:

| Command | Result |
|---|---|
| `sow-admin audio stems audit --format json` | exit 1, **388** catalog gaps |
| `sow-admin audio stems audit --songsets-only --format json` | exit 1, **102** songset gaps |
| `sow-admin audio stems backfill e2e348684622 --no-wait` | exit 1, one clean line, nothing submitted |

`102` is the deploy gate; `388` was the old whole-catalog number and is inflated by 286 recordings no
songset references. Both counts were independently confirmed with a direct SQL join against
`songset_items`, and `db.client.list_recordings_in_songsets()` returns the same 150 rows.

Suites green at `98e74aac`: render-worker 1275, webapp 3634, admin-cli 1667, POC 40, ruff `F821,F841`
clean. These are not affected by anything below.

## Live environment state at handover

Read directly from the RunPod API and Docker on this host:

**RunPod endpoint** `sow-simdps-glue`, id `ry7hkdvvq7cvj7`, pools `AMPERE_24`, `workers.max=2`,
`min=0`, `idleTimeout=10`, `initTimeout=900`, `timeout=300000`.

- **`timeout` is already 300000 ms** — the 300 s budget the runbook asks for. No change needed there.
- **The deployed image is stale.** It is
  `ghcr.io/mhuang74/stream_of_worship-simdps-worker@sha256:064167a1ab2c…`, published by workflow run
  `46278537137` from commit `b52c98b6db` (2026-11-29, "Merge pull request #364"). That commit's
  `delivery/simdps-worker/handler.py` still calls `method="multi"` and emits no `arm` field. So claim
  **A** cannot pass against the current endpoint, and `lab/poc-scripts/gen_glue_simdps.py` will now
  deliberately fail a RunPod take with `Worker reported arm None weight None` — that is the stale
  image, **not a code bug**.

**Analysis service** `config.analysis_url` is `http://100.121.214.94:8000`.

- A container from this repo's `ops/analysis-service/docker-compose.yml` (`analysis-dev`) briefly ran at
  11:06–11:11 UTC and answered `GET /` and `/openapi.json` with 200; `/api/v1/health` and
  `/api/v1/jobs/stem-separation` are both in its schema. It exited 137 (killed) with no job activity —
  it logged only its startup config table and the 30 s queue-start delay, then `Queue processing
  starting`. **No stem job ran and no GPU spend occurred.**
- A rebuild attempt failed on `COPY --from=ghcr.io/astral-sh/uv:latest` with a DNS timeout
  (`lookup ghcr.io … i/o timeout`). DNS resolves again now, so it was transient.
- **`docker images` shows `analysis-service-analysis-dev:latest` (`b72f38a6f5ab`, 3.64 GB) already
  built.** Unless `ops/analysis-service/src` changed, `docker compose up -d analysis-dev` should start
  it without rebuilding and without needing `ghcr.io`.

## The work, in order

Order is load-bearing: the backfill must finish before the strict worker ships, and both provider
consumers must get the same digest before strict traffic.

### Step 1 — Publish the image (needed for claim A and B)

`build-simdps-worker.yml` has `workflow_dispatch`, so this works from the PR branch without merging:

```bash
gh workflow run build-simdps-worker.yml --ref fix/depop-prototype-splices
gh run watch "$(gh run list --workflow build-simdps-worker.yml --limit 1 --json databaseId -q '.[0].databaseId')"
```

Read the digest from the run summary. **The docker build needs `ghcr.io` reachable**; if DNS flakes
again, wait and retry rather than editing the Dockerfile.

### Step 2 — Repoint the endpoint (this touches live Glue traffic)

The endpoint is the shared one, `workers.max=2`, and it is the only RunPod consumer this repo knows
about. Repointing it means real Glue jobs land on the new arm. Confirm with the owner that this endpoint
is the intended target before changing it.

**Route caveat.** `poc_staging.py:58` and `check-simdps-capacity.yml:30` only ever `GET`
`https://api.runpod.io/v2/serverless/{id}`, and RunPod's documented update API is
`rest.runpod.io/v1/endpoints/{id}` — which **does not resolve from this host** (DNS returns nothing), so
that route is unverified here. What *is* verified: `PATCH` on `api.runpod.io/v2/serverless/{id}` returns
200 for a no-op body with the configured key, while `POST` returns 405. So the `PATCH` below is the
route that responded — treat it as the working one, and verify the image actually changed afterwards
(`GET` the endpoint and compare `image`) rather than trusting the status code alone:

```bash
curl -X PATCH "https://api.runpod.io/v2/serverless/$RUNPOD_ENDPOINT_ID" \
  -H "Authorization: Bearer $RUNPOD_API_KEY" -H "Content-Type: application/json" \
  -d '{"image":"ghcr.io/mhuang74/stream_of_worship-simdps-worker@sha256:<NEW>"}'

curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
  "https://api.runpod.io/v2/serverless/$RUNPOD_ENDPOINT_ID" | python3 -c 'import json,sys;print(json.load(sys.stdin)["image"])'
```

If the PATCH silently ignores `image`, use the RunPod console for this endpoint instead. Either way,
finish by confirming the digest.

Do **not** lower `timeout` from 300000; it already matches the runbook. Also deploy the same digest to
Modal (`SIMDPS_IMAGE=<digest> modal deploy --env glue-production delivery/simdps-worker/modal_app.py`),
per the runbook, so both consumers agree.

### Step 3 — Bring up the analysis service

`tmux` session `sow_analysis` already exists at the repo root. Then:

```bash
cd ops/analysis-service
set -a && . /opt/sow/.env && set +a
docker compose up -d analysis-dev        # no --build; the 3.64 GB image is cached
docker compose logs -f analysis-dev      # wait for "Queue processing starting"
```

Verify without spending anything:

```bash
curl -s http://100.121.214.94:8000/openapi.json | grep -o '/api/v1/jobs/stem-separation'
```

Note the mapped port follows `SOW_BIND_IP` from `/opt/sow/.env`, which is why the app answers on
`100.121.214.94:8000` and not on `localhost:8000`. Use the `config.analysis_url` value, not `localhost`.

**Fallback if the container keeps dying.** `lab/poc-scripts/stems_for_songset.py --songset <id> --force`
calls the same `sow-stems` Modal app and writes the same `{prefix}/stems/instrumental.flac`
(`INSTRUMENTAL_KEY` at line 32), so it can create the 102 songset stems without the analysis service at
all. It is still paid Modal GPU work, and it writes only `instrumental` — it never marks the
analysis-service stem job complete.

**Do not trust a short-lived container as proof.** `analysis-dev` bind-mounts
`./src:/workspace/src:ro`, so it runs the working tree, not a released image. A backfill against it
proves the CLI, not the deployed service. At handover the container was `Exited (137)`: `docker events`
shows `start` at 11:06:45 and `kill` at 11:11:38 (293 s later), and during its life `GET /` and
`/openapi.json` returned 200 while `/api/v1/health` returned 000. Its liveness is therefore **unconfirmed**;
treat "the app answered once" as not the same as "it is up". First check on any restart:
`curl -s -m 5 -o /dev/null -w '%{http_code}\n' http://100.121.214.94:8000/api/v1/health`.

### Step 4 — Backfill the 102 songset gaps (paid GPU work)

Each submission is a **paid** MVSEP/`sow-stems` separation. `backfill` now refuses to bulk-submit
without `--yes`, and `--limit` caps a batch. Start small and watch one:

```bash
sow-admin audio stems audit --songsets-only --format json > /tmp/songset-gaps.json
sow-admin audio stems backfill "$(python3 -c 'import json;print(json.load(open("/tmp/songset-gaps.json"))[0]["hash_prefix"])')"
sow-admin audio stems audit --songsets-only --limit 5     # confirm the count fell by one
```

Then loop in batches. A `--no-wait` run prints job IDs and exits; poll them with
`sow-admin audio status <job_id>`. `wait_for_completion` defaults to `JOB_WAIT_TIMEOUT_SECONDS = 1200`
(20 min) per job, sequential — a bare bulk run would sit for hours, which is exactly what the
confirmation guard exists to prevent.

Re-run `sow-admin audio stems audit --songsets-only` until it exits 0. The first few gaps, for sanity
checking that the right recordings are selected:

```
a161921cc6cd  zai_mi_tong_zai_li_d23a1255
fedafbf5c8de  quan_xin_de_ni_6617981c
7d299ce2f355  shen_shen_ai_mu_mi_48f295ef
0afc34c7fcb1  geng_duo_chong_man_ce2eb531
c60b92a819b8  wo_xin_wei_yi_ai_mu_037fb020
```

### Step 5 — Deploy the worker strictness

`deploy.yml` runs on push to `main`, so this needs PR #370 merged. It deploys the render-worker Lambda
and the Glue Standard Lambda, and raises the SQS visibility timeout before the Lambda timeout.

### Step 6 — Prove A, B and C on staging

One Standard Glue job for a stemmed pair. From the provider log line `glue.sampler.completed`:

- `"arm": "solo_lowpass"` and `"candidate_weight": 0.2` → **claim A**;
- `"sampling_seconds"` inside 300 s → **claim B**. At ~240 s stop and escalate: raising the cap means
  changing `EXECUTION_SECONDS`, the endpoint `executionTimeout`, the TTL and `STALE_SECONDS` together.

For A and B, check **which provider served the job**. The production constants live in the shipped
handler, which only the RunPod image and the Modal *deployment* run — the POC Modal app under
`lab/poc-scripts/modal_apps/` is a different program that takes the arm as an argument. If the job was
served by RunPod, `glue.sampler.completed` must carry both fields; confirm the endpoint digest first
(Step 2), otherwise an `arm` field cannot appear at all.

Then confirm the attempt's `search_source` is `instrumental_stem` (never `incoming_mix`). For **claim C**,
use a staging-only pair and remove its stem — **do not delete a real catalog stem**, since rebuilding
one costs a paid separation. A cheaper equivalent: point a throwaway row or prefix at a nonexistent
stem. Expect terminal `failed`, `GLUE_STEM_UNAVAILABLE`, `retry_kind=free`, the reserved attempt
released with no paid spend, and the webapp copy
`This transition needs the incoming song's instrumental track, which isn't available yet.`

## Gotchas that cost time already

- **A pipe hides the exit code.** `sow-admin … | tail` reports `tail`'s status. `backfill` exits 1 when
  nothing was submitted; measure with `>/tmp/x.log 2>&1; echo $?`.
- **The tmux session is `sow_analysis`.** Not `soul_analysis`.
- **Two different gap numbers.** 102 (songset, the gate) and 388 (whole catalog). Anything quoting 388
  as the deploy requirement is the pre-change doc text.
- **`analysis_url` is a tailnet IP, not localhost.** `localhost:8000` refuses even when the service is
  healthy, because the published port binds `SOW_BIND_IP`.
- **The RunPod arm check is deliberate, but "arm None" is not the first failure you will hit.**
  `/opt/sow/.env` sets `SIMDPS_POC_R2_BUCKET=sow-simdps`, while the live endpoint reports
  `SIMDPS_R2_BUCKET=stream-of-worship`. `runpod_glue_fixture.py` therefore exits **20**
  ("Endpoint SIMDPS_R2_BUCKET=… does not match staging bucket …") before it ever reaches the arm check,
  unless you pass `--allow-production-bucket`. Only after that does the stale image surface as
  `Worker reported arm None weight None`. Diagnose in that order.
- **Prove the production arm through `--provider runpod`, not `--provider modal`.**
  `gen_glue_simdps.py --provider modal` calls the POC app
  `lab/poc-scripts/modal_apps/simdps_inpaint_app.py`, which takes `arm`/`candidate_weight` as arguments
  and **never imports `delivery/simdps-worker/handler.py`**. A POC Modal take therefore proves nothing
  about the production constants. Only the RunPod path drives the shipped handler, via
  `runpod_glue_fixture.py`.

## Rollback

Redeploy the previous digest (`sha256:064167a1ab2c827efe1f2abbcf03a74cd8e7bd0181f1c889d5565c59d415a89b`)
to RunPod and Modal. Reverting the worker strictness restores the old fallback and has no schema impact.
Do not revert while a Glue job is mid-stage.
