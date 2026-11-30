# Handover — real-credential verification of the SimDPS stem-guide change

Written 2026-11-30 11:15 UTC; PR **#370 merged** at
`a890237e55b6e665f71b5783436d69c5470ec69b`. Branch `fix/depop-prototype-splices` still exists and is
level with `origin/fix/depop-prototype-splices` at `f9c2cc8b`; `main` is at `a890237e`. All seven PR
checks were `SUCCESS` at `30817015`, the branch's last code commit. Everything below the
"Live environment state at handover" heading predates the continuation log at the end of this file.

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

**Superseded.** This section records the state when the handover was first written. The continuation
log at the end of this file has the current state: RunPod release v8 and Modal v6 both run
`sha256:93a691f6…`, the stem backfill closed all gaps, and claims A, B2 and C all pass. Read the
paragraphs below only as history.

Read directly from the RunPod API and Docker on this host:

**RunPod endpoint** `sow-simdps-glue`, id `ry7hkdvvq7cvj7`, `gpu.pools=["AMPERE_24"]`,
`gpu.count=1`, `timeout=300000`, `scaling={queueDelay: 4, type: "QUEUE_DELAY"}`. (The console shows a
2-worker cap; this API's GET response has no `workers`/`idleTimeout` block to read it from.)

- **`timeout` is already 300000 ms** — the 300 s budget the runbook asks for. No change needed there.
- ~~**The deployed image is stale.**~~ **Fixed since:** RunPod release v8 and Modal `sow-glue-simdps`
  v6 both run `sha256:93a691f6501e…`, built by workflow run `46442802093` at `30817015`. At the time of
  writing the endpoint ran `sha256:064167a1ab2c…` (run `46278537137`, commit `b52c98b6db`), whose
  `delivery/simdps-worker/handler.py` still called `method="multi"` and emitted no `arm` field — which
  is what produced `Worker reported arm None weight None` in
  `lab/poc-scripts/gen_glue_simdps.py`. After the pin, claim A passes with `arm=solo_lowpass`.

**Analysis service** `config.analysis_url` is `http://100.121.214.94:8000`.

- A container from this repo's `ops/analysis-service/docker-compose.yml` (`analysis-dev`) briefly ran at
  11:06–11:11 UTC and answered `GET /` and `/openapi.json` with 200. **Since then it has been up for
  hours and ran the whole ~102-separation backfill** (restarted once with `SOW_MVSEP_ENABLED=false` to
  skip the MVSEP retry burn); `/api/v1/health` returns 200.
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
  unless you pass `--allow-production-bucket`. Before the pin, the next failure was the stale image
  (`Worker reported arm None weight None`); with `sha256:93a691f6…` deployed the arm check now passes.
  Diagnose in that order.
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

## Session log (2026-11-30, continuation): image, pins, and proof A/B2

**Published digest.** `ghcr.io/mhuang74/stream_of_worship-simdps-worker@sha256:93a691f6501e9ee8fec2786d44cc09a2fad365715f83d19d5bc235f347de598e`,
built by `build-simdps-worker.yml` run 46442802093 at commit `30817015` (triggered by
`gh workflow run --ref fix/depop-prototype-splices`; the token does have `workflow` scope, so the
dispatch did not 403 as the plan predicted). The local `docker push` path is unavailable — the `gh`
token carries only `gist, read:org, repo`, so neither `write:packages` (push) nor `read:packages`
(inspect the package or its versions) works. The workflow's own build-push log is the authoritative
digest source.

**Both providers pinned to that digest.**
- Modal `glue-production` / `sow-glue-simdps`: version **v6**, deployed 2026-11-30 23:01 CST from commit
  `3081701` (`modal app history sow-glue-simdps --env glue-production`); previous was v5 at `4a32a34`.
- RunPod `ry7hkdvvq7cvj7`: `PATCH /v2/serverless/…` returned 200; GET shows the new digest and release
  **v8** records exactly `template.imageName` moving `064167a1ab2c…` → `93a691f6501e…`. A full snapshot
  diff of GET before/after shows **only** `version 7→8`. Everything else in that GET is byte-identical:
  `env` (`SIMDPS_R2_BUCKET`, `SIMDPS_R2_HOST`), the whole `gpu` block (`pools=["AMPERE_24"]`,
  `count=1`, `minCudaVersion`, `excludedTypes`), `timeout=300000`, and `scaling`
  (`{queueDelay: 4, type: "QUEUE_DELAY"}`). The endpoint's GET has no `workers.max`/`min`/`idle` block
  at all, so the spec's `scaling.workers.max=2`/`min=0`/idle-10 assertions are **not** verifiable
  through this API shape — the release's `workerCount: 1` is what it does expose.

**Claim A proven** on songset `TmfbxfN_P-uvgXw7XMZ0S`, junction 0, job `81827f4d-27cb-4e4e-bb36-4aefc6ab6a82`
(`clientRequestId 54f4f2a2-…`, accepted 202):
- `glue_jobs`: `phase=ready`, `provider_contacted=true`, `resultingTakeId=139c9672-d3af-4776-87e8-21bfcc05cfa6`.
- Modal log `glue.sampler.completed` for `submission_id c9af01fa-7450-4228-a72f-50338efff7ed` (the job's
  attempt): `arm=solo_lowpass`, `candidate_weight=0.2`, `steps=100`, `gpu=NVIDIA L4`,
  `sampling_seconds=22.744570737`, `model_load_seconds=9.27`, seed 304182108, revisions
  `f5175f14…`/`e432212f…`.
- `glue_takes` for the job's descriptor: the new take is `status=ready`, `provider=modal`,
  `searchSource=instrumental_stem`, `audioSha256` present, `purged_at is null`. Note `glue_jobs` reached
  `phase=ready` with `resulting_take_id` set, so the resolve path is proven, not just the take row.
- UI: the junction 0 `Generated Transition to 美好的創造` panel reads **2 of 3 versions used** and lists
  `Standard · 4 beats · 2 minutes ago` with Preview/Use/Delete; Preview plays (transport shows pause,
  preview timer advances).

**Claim B2 proven** on songset `2ZV5SHjAzw7ceJE-nREs2`, junction 0: `POST` → **409**,
`{"code":"GLUE_SLOTS_FULL","message":"Three versions already exist here. Delete one before generating another.","detail":"versions 3/3"}`;
`glue_jobs` count for that junction stayed at 5 (3 non-dismissed), i.e. no row and no provider contact.
UI: the junction's `Generate · Fast` and `Generate · Standard` are `disabled=true`, header reads
`In use · Standard · 8 beats — 3 of 3 versions used`.

**Claim C was attempted too early and is re-queued.** A first run submitted `ebee7974-…` against the
pre-merge Lambda; that build has no stem gate, so it went `composing`/`provider_contacted=true`/
reservation `reserved` instead of failing free, and cancel returned `GLUE_PAID_NOT_CANCELLABLE` (409).
Cost: one paid GPU attempt. Cleanup done: the `glue_jobs` row, the two orphaned R2 objects
(`glue-simdps-tmp/15/ebee7974…/{guide,montage}.flac`), and the staging songset
`1ck-v3g4_9qiACwGpwTty` are all gone (`songsets`/`songset_items` counts 0, R2 prefix listing 0). C must be
re-run only after `deploy.yml` ships `glue_runpod.py`'s `GLUE_STEM_UNAVAILABLE` path to the Standard Lambda.

**Backfill.** MVSEP was disabled for the session (`SOW_MVSEP_ENABLED=false docker compose up -d
analysis-dev`): every job was spending six retries on a remote single-slot queue before failing over to
Modal, which dominated wall time. With the failover skipped, Modal (`sow-stems`, `max_containers=2`)
sustains ~1 separation/80 s. Gaps fell 102 → 25 as of 23:41 CST and → 0 at 00:07 CST with no duplicate paid runs (batches of 10–15, each
polled to terminal before the next audit/submit; the pre-existing `backfill` has no in-flight dedupe).

## Closeout (after merge + deploy)

- **Backfill gate passes (songset scope only).** `sow-admin audio stems audit --songsets-only` (unpiped,
  own `$?`) → `All 150 recording(s) have an instrumental stem.`, exit 0 — run twice, before and after
  the claim-C cleanup. This is the **`--songsets-only`** gate, not whole-catalog coverage: a plain
  `stems audit` still reports gaps for recordings no songset references (including claim C's
  `0059761b1734`, deliberately left stem-less).
- **Merged.** PR #370 → merge commit `a890237e55b6e665f71b5783436d69c5470ec69b`
  (`gh pr merge 370 --merge`). `deploy.yml` run 46458405296 on `a890237e` → **success**, all jobs:
  Detect Changes, Run DB Migrations, Deploy Render Worker to Lambda, Deploy Glue Worker to Standard
  Lambda, Trigger Vercel Deploy. `sow-glue-worker-standard` reports `LastModified 2026-11-30T16:15:11Z`,
  `Timeout 900`, `SOW_GLUE_MODAL_ENVIRONMENT=glue-production`.
- **Claim C proven on the deployed strict worker.** Staging songset `ygc1PhQumUnTV0LEOfDZ9` (position 0
  `XvP54FAoFYpHITzU7L_ef` → position 1 `kolvklj3RahZSwZbf_SNp`, whose only visible recording
  `0059761b1734` has `audio.mp3` 5,500,844 B and **no** `stems/instrumental.flac`). `POST …/glue-jobs`
  → 202, job `ee12c64d-1635-4813-97ce-5f994e617656`. Terminal row:
  `phase=failed`, `error_code=GLUE_STEM_UNAVAILABLE`, `error_detail=instrumental-stem-missing`,
  `retry_kind=free`, `provider_contacted=false`, `paid_reservation_state=released`; zero `glue_takes`
  for that descriptor; zero objects under `glue-simdps-tmp/15/ee12c64d-…/`. The paid reservation was
  released, so this attempt cost nothing.
- **Claim C UI.** Song 1's arrangement sheet shows `Generated Transition to 我是天父的孩子 — 0 of 3
  versions used` (a free failure does not consume a version slot), the row `Standard · 4 beats · 2
  minutes ago · The last attempt did not finish`, and the exact copy
  `This transition needs the incoming song's instrumental track, which isn't available yet.` with
  `Finish` / `Dismiss`.
- **Cleanup.** Staging songset deleted (`DELETE … → 200`; `songsets` and `glue_jobs` counts 0), no R2
  objects left behind. The earlier cancelled attempt's rows/objects were removed the same way.
- **Paid-spend observations.** One wasted Standard attempt on the pre-merge Lambda (claim C run too
  early; provider contacted, reservation consumed, not cancellable — `GLUE_PAID_NOT_CANCELLABLE`).
  One paid Standard attempt for claim A (Modal, 22.7 s sampling). The backfill itself was ~102 paid
  Modal separations. No other paid provider contact occurred: B2 refused before contact, and the final
  C attempt failed free.
- **Rollback digest** unchanged: `sha256:064167a1ab2c827efe1f2abbcf03a74cd8e7bd0181f1c889d5565c59d415a89b`.
