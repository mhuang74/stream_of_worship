# Plan — close PR #370 review findings and finish the live SimDPS stem verification

## 0. Starting facts (verified 2026-11-30, production data)

- Branch `fix/depop-prototype-splices`, HEAD `01a420d2` (two commits past the handover: the analysis-service Dockerfile fix and the corrected handover). Working tree clean. PR **#370** open, `MERGEABLE/CLEAN`, all checks green at `01a420d2`. Two unresolved Codex review threads:
  - `lab/poc-scripts/score_glue_vocals.py:232` — thread `PRRT_kwDOQw4Vb869dA6B`, comment `4737745766`: `control_pairs` applies the staged clip's `fill_start/fill_end` to the raw `.pcm`, and the sidecar cache keys only on `window_frames`, so the committed calibration reused mixes plus a shifted modal window and may make `vocal-threshold.json` (and the tracked `AUDIO_INPAINT_RUNS.md` section) wrong.
  - `ops/admin-cli/.../commands/audio.py:10426` — thread `PRRT_kwDOQw4Vb869dA6K`, comment `4737745778`: a `submit_stem_separation` failure is only `continue`d; the `wait` path exits 0 when every *queued* job succeeded, and `--no-wait` always exits 0.
- **Production DB only**: `/opt/sow/.env`'s `SOW_DATABASE_URL` resolves to `ep-calm-mode-b33utavj.c-4.ap-southeast-1.aws.neon.tech/neondb` (same as the ambient value). `~/.config/stream-of-worship-admin/config.toml` also has the production host and `analysis_url = http://100.121.214.94:8000`. Every DB/CLI step starts with `set -a && . /opt/sow/.env && set +a` and prints only the parsed host/db (never the URL or password).
- Test user id **15** (`tester@streamofworship.com`). Smoke pair songset `TmfbxfN_P-uvgXw7XMZ0S` ("Async Glue release smoke - eligible input"): positions 0/1/2 = `2889fbb03e37`, `196669aa37bd`, `2889fbb03e37`; junction item 0 has one occupied version. `t8KyKEhBgDu5v6FMyu0j-` is the failed smoke job's songset. A songset owned by the earlier temp user 82 disappeared between checks; treat as owner activity and re-read state before touching it.
- Junctions already at the 3-version limit (a `POST` there proves `GLUE_SLOTS_FULL` with **no job/cost**): `2ZV5SHjAzw7ceJE-nREs2` / `VwEji7gQxQoIFGQrO15xG` (3), `hbWfCccGxN_JLQGBEqmdu` / `pHRmxfMIYrOwUX0Go7PrZ` (3), `oQLbFBCtkoeWRMewz5cja` / `j2TpEr6aBYiwsqdc9zCsr` (3), `oQL…` / `GSCytRNUZTvzQrG6V_1wj` (5).
- Analysis service `analysis-service-analysis-dev-1` is up (28+ min, no restart), `/api/v1/health` 200, `/api/v1/jobs/stem-separation` present. It binds `100.121.214.94:8000` (not localhost).
- RunPod endpoint `ry7hkdvvq7cvj7` still runs digest `064167a1ab2c…` (stale, `method=multi`); `timeout=300000`. Modal production env is `glue-production`, app `sow-glue-simdps`; `modal_app.py` requires an immutable digest in `SIMDPS_IMAGE`.
- Candidate for claim C: analyzed catalog-only gap `0059761b1734` (`wo_shi_tian_fu_de_hai_zi_73c3756b`, published, only visible recording, tempo 64.6/E, no songset uses it). Re-verify at execution; if it gained a stem, pick another analyzed catalog gap (SQL + catalog audit intersection, not in `songset_items`).

## 1. Code-review fixes (land first, then push)

### 1.1 `stems_backfill` — count submission failures

File `ops/admin-cli/src/stream_of_worship/admin/commands/audio.py`, function `stems_backfill`:

- Add `submission_failures: List[str] = []`; on `AnalysisServiceError`, append `recording.hash_prefix` and `continue` (per-recording red line stays).
- If `not submitted`: message `No stem-separation jobs were submitted ({n} submission(s) failed).`, exit 1.
- `--no-wait`: after printing the job IDs and the "Not waiting" line, if `submission_failures`, print `[red]{n} of {len(targets)} submissions failed: {', '.join(...)}[/red]` and `raise typer.Exit(1)`; otherwise return 0.
- Wait path: `completion_failures` counter separate from submission failures; `failed = len(submission_failures) + completion_failures`; summary `Done: {len(submitted) - completion_failures} succeeded, {failed} failed`; exit 1 on any failed.
- Docstring: "Exit 1 when any submission or queued job fails."

Tests in `ops/admin-cli/tests/admin/test_audio_commands.py`, class `TestStemsBackfill` (reuse `_recording`, two gap recordings, `r2_client.file_exists` selecting `*/audio.mp3`):

- `test_partial_submission_failure_exits_one`: two gaps, `submit_stem_separation.side_effect = [AnalysisServiceError("rejected"), JobInfo(job-1, queued)]`, `wait_for_completion` returns completed for job-1. Assert exit 1, `"1 succeeded, 1 failed"` in stdout, both submit calls attempted.
- `test_no_wait_partial_submission_failure_exits_one`: same side_effect with `--yes --no-wait`. Assert exit 1, submitted job id printed, `"1 of 2 submissions failed"` and the failed prefix printed, `wait_for_completion` not called.
- Existing all-fail/decline/success tests must still pass.

### 1.2 `score_glue_vocals` — score the staged clip; invalidate its cache

File `lab/poc-scripts/score_glue_vocals.py`:

- `control_pairs`: for each `*-{provider}.pcm`, read the sidecar; the clip that owns `fill_start/fill_end` is `directory / attempt["clip"]` when `attempt.get("clip")` is set, else the `.pcm` (raw fills). Raise `SystemExit(f"{clip}: the staged clip named by its sidecar is missing")` if the named file is absent. Keep the `.pcm` glob ordering and the window tuple unchanged.
- `measure`: compute `clip_sha = digest(clip.read_bytes())` before the cache check. Load `cached` only if the sidecar exists. Define `same_clip = cached.get("clip_sha256") == clip_sha` and `stems_present = vocals_path.is_file() and instrumental_path.is_file()`.
  - Return cached only when not `force`, `same_clip`, `stems_present`, `cached.get("window_frames") == key`, and `"vocals_rms_dbfs" in cached`.
  - Re-separate when `force or not same_clip or not stems_present` (this is the key change: pre-fix sidecars have no `clip_sha256`, so the old `.pcm`-derived stems are never reused).
  - If `same_clip and stems_present` but the window changed, reuse the stems and recompute the measurement.
  - Add `"clip_sha256": clip_sha` to the record.
- The `score()` key stays `sidecar_name(clip)`; the staged `.wav` has the same stem as the `.pcm`, so the calibration table keys do not change.
- New `lab/poc-scripts/tests/test_score_glue_vocals.py` (POC conftest puts the script dir on `sys.path`; `score_glue_vocals` only needs numpy/soundfile, no `sow_render_worker`):
  - `test_control_pairs_uses_the_staged_clip`: tmp dir with `j1-x-runpod.pcm`, `j1-x-runpod.wav`, JSON `{status:completed, clip:"j1-x-runpod.wav", fill_start:1, fill_end:2}`; assert `control_pairs(dir, "runpod") == [(wav, (1,2))]`. This fails pre-fix (returns the `.pcm`).
  - `test_measure_recomputes_when_the_staged_clip_changes`: write a 1 s 44.1 kHz WAV; pre-create `vocals/j1-x-runpod.json` with the same `window_frames` and `clip_sha256="0"*64` plus valid `vocals/j1-x-runpod.vocals.flac` / `.instrumental.flac`; monkeypatch `score_glue_vocals.separator` with a fake returning two WAV byte payloads; call `measure`; assert the fake ran, the record's `clip_sha256` equals the digest, and the sidecar was rewritten. A second `measure` with the same inputs must not call the fake (cache hit).

### 1.3 Regenerate the vocal calibration (paid Modal GPU, ~24 separations)

The committed `AUDIO_INPAINT_RUNS.md` SimDPS vocal section was produced from the wrong clip/window. After 1.2:

```bash
set -a && . /opt/sow/.env && set +a
uv run --project lab/poc-scripts --extra audio_inpaint \
  python lab/poc-scripts/score_glue_vocals.py --calibrate
```

- The 24 control sidecars (`lab/poc-scripts/output/glue-provider-quality/2ZV5SHjAzw7ceJE-nREs2`, gitignored) all have `clip` + offsets; the fix forces a re-separation because their sidecars lack `clip_sha256`.
- The script rewrites `vocal-threshold.json` and the tracked `AUDIO_INPAINT_RUNS.md` section via `write_log`. Confirm all 24 rows recomputed, the new threshold/ranges, and that the log section changed; if the corrected ranges overlap, the screen remains a ranking gate (worst-control threshold) and the wording stays; if the class ordering flips, stop and report before publishing. Record the old/new threshold delta in the commit message and the PR reply. The ADR's stem-arm rating is a separate artifact and is not recomputed here.
- Do not hand-edit the generated section.

### 1.4 Verify, commit, push

```bash
set -a && . /opt/sow/.env && set +a
uv run --project ops/admin-cli --python 3.11 --extra admin --extra test \
  pytest ops/admin-cli/tests/admin/test_audio_commands.py -k stems -v
uv run --project lab/poc-scripts --extra audio_inpaint --extra test \
  pytest lab/poc-scripts/tests/test_score_glue_vocals.py -v
uv run --project ops/admin-cli --extra admin ruff check ops/admin-cli/src/stream_of_worship/admin/commands/audio.py
uv run --project lab/poc-scripts black --check lab/poc-scripts/score_glue_vocals.py lab/poc-scripts/tests/test_score_glue_vocals.py
graphify update .
```

Commit the two fixes + tests + regenerated log section (+ graph refresh) as one commit; `git pull --rebase`, `git push`, then confirm `gh pr checks 370` is green at the new HEAD.

## 2. Reply in-line and resolve the two review threads

After the push, get the new commit SHA (`git rev-parse --short HEAD`; thread IDs are fixed above):

```bash
gh api repos/mhuang74/stream_of_worship/pulls/370/comments/4737745766/replies \
  -f body='Fixed in <sha>: control_pairs now scores the staged listening clip named by attempt["clip"] (the clip its fill_start/fill_end index) instead of the raw .pcm, and measure now requires a matching clip_sha256 so the pre-fix sidecars/stems cannot be reused. Re-ran --calibrate; the regenerated table/threshold is in the commit. Added tests/test_score_glue_vocals.py for the staged-clip selection and the digest cache miss. Verified with the targeted POC test.'
gh api repos/mhuang74/stream_of_worship/pulls/370/comments/4737745778/replies \
  -f body='Fixed in <sha>: stems backfill now records a submit_stem_separation failure as a failed recording — the batch continues, the summary counts it, and both --no-wait and the wait path exit 1 when any submission or queued job failed. Added partial-submission tests for both paths. Verified with pytest tests/admin/test_audio_commands.py -k stems.'
```

Then resolve both threads:

```bash
gh api graphql -f query='mutation { resolveReviewThread(input:{threadId:"PRRT_kwDOQw4Vb869dA6B"}) { thread { isResolved } } }'
gh api graphql -f query='mutation { resolveReviewThread(input:{threadId:"PRRT_kwDOQw4Vb869dA6K"}) { thread { isResolved } } }'
```

Confirm `isResolved: true` for both. (Replies are made before resolving.)

## 3. Publish the SimDPS image (no traffic change)

```bash
gh workflow run build-simdps-worker.yml --ref fix/depop-prototype-splices
gh run list --workflow build-simdps-worker.yml --limit 1 --json databaseId,status,conclusion,headSha
```

Watch the run; read the immutable `ghcr.io/mhuang74/stream_of_worship-simdps-worker@sha256:<digest>` digest from the run summary. If dispatch is forbidden, trigger the workflow from the Actions UI and read the digest. Start this before the backfill; it does not affect live traffic.

## 4. Backfill the songset gaps (paid; the deploy gate)

All commands source `/opt/sow/.env` and print only the parsed DB host/db (`ep-calm-mode…` / `neondb`) before the first write. Confirm `sow-admin config show` reports `analysis_url = http://100.121.214.94:8000`.

1. Snapshot:
   ```bash
   sow-admin audio stems audit --songsets-only --format json > /tmp/songset-gaps.json; echo $?
   jq 'length' /tmp/songset-gaps.json
   ```
   Expect exit 1 and ~102 (re-read now; do not trust the handover if the owner changed songsets). Record the IDs and the R2/DB check (`db.list_recordings_in_songsets()` = 150 rows) once.
2. One paid smoke submission, waiting:
   `sow-admin audio stems backfill "$(jq -r '.[0].hash_prefix' /tmp/songset-gaps.json)"`
   Confirm `stems ready`, then `sow-admin audio stems audit --songsets-only --limit 5` shows one fewer gap.
3. Submit the rest with `--no-wait` in batches of 12–15 (the service runs `SOW_MVSEP_MAX_CONCURRENT=3`; a waiting bulk run blocks up to 1200 s per job), capture the job IDs, and poll with `sow-admin audio status <id>` until **all** are terminal before auditing and submitting the next batch. The audit/backfill only HEAD R2; they have no in-flight dedupe, so re-running backfill while a batch is still processing re-submits the same gap and pays twice. Never re-run backfill after `--no-wait` until the recorded IDs are terminal.
4. Repeat until `sow-admin audio stems audit --songsets-only` exits 0. This is the deploy gate; the strict worker must not ship before it passes.
   - Expected paid GPU time: ~102 separations; run in the background and poll the service queue. If the analysis service dies, restart `docker compose up -d analysis-dev`; persistent failure fallback is `lab/poc-scripts/stems_for_songset.py --songset <id> --force` (same Modal app, same R2 key, still paid; it processes one songset per call, so loop every songset id that contributes a gap; it does not mark the service job complete, but the audit checks R2 objects).

## 5. Deploy the same digest to both providers (after step 4 passes)

1. **Modal** (`glue-production`, digest only):
   ```bash
   SIMDPS_IMAGE=ghcr.io/mhuang74/stream_of_worship-simdps-worker@sha256:<digest> \
   SIMDPS_STARTUP_TIMEOUT_SECONDS=600 \
     uv run --project delivery/render-worker \
     modal deploy --env glue-production delivery/simdps-worker/modal_app.py
   ```
   Verify the deployed app `sow-glue-simdps` in `modal app list --env glue-production` and its image reference.
2. **RunPod** (the user has authorized completing the task, including this endpoint):
   ```bash
   curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
     "https://api.runpod.io/v2/serverless/$RUNPOD_ENDPOINT_ID" > /tmp/runpod-endpoint-before.json
   curl -X PATCH "https://api.runpod.io/v2/serverless/$RUNPOD_ENDPOINT_ID" \
     -H "Authorization: Bearer $RUNPOD_API_KEY" -H "Content-Type: application/json" \
     -d '{"image":"ghcr.io/…@sha256:<digest>"}'
   curl -s -H "Authorization: Bearer $RUNPOD_API_KEY" \
     "https://api.runpod.io/v2/serverless/$RUNPOD_ENDPOINT_ID" > /tmp/runpod-endpoint-after.json
   jq -r '.image' /tmp/runpod-endpoint-after.json
   ```
   The GET must show the new digest. Diff the snapshots and assert nothing else drifted: `env.SIMDPS_R2_BUCKET=stream-of-worship`, `env.SIMDPS_R2_HOST` unchanged, `gpu.pools=["AMPERE_24"]`, `scaling.workers.max=2`/`min=0`/idle 10, `timeout=300000`. A partial PATCH that resets scaling/env would break live Glue traffic. If PATCH ignores `image`, change it in the RunPod console. Optionally confirm the release diff with `GET /v2/serverless/{id}/releases` (`diff[].field == "image"`, `rollout.workersOnLatest`).

## 6. Merge and deploy the worker strictness

- `gh pr merge 370 --merge` (record the merge SHA). `deploy.yml` runs on `main`: it deploys the render-worker Lambda and the Glue Standard Lambda and raises the SQS visibility timeout. Verify the `deploy.yml` run is `success`.
- Check PR #369 (async slots); if open, merge it and let `deploy.yml` run again, then confirm the deployed webapp build contains both (deployment run success).
- The Statement/Standard UI flag (`SOW_GLUE_STANDARD_ENABLED=1` + `SOW_GLUE_SQS_QUEUE_URL`) must be present on the deployment the dev server uses; the existing Standard jobs prove it is.

## 7. Prove A, B, C against the live stack

Use the test-user session (`tester@streamofworship.com`, id 15) in the dev webapp (`https://localhost:8080`, cert-tolerant Chrome recipe in `AGENTS.md`). Perform real API calls with the session cookie; do not fabricate UI state. All DB reads source `/opt/sow/.env`.

### A + B1 — one Standard job on a stemmed pair (`TmfbxfN_P-uvgXw7XMZ0S`)

1. Get the item id: `select id, position from songset_items where songset_id='TmfbxfN_P-uvgXw7XMZ0S' order by position;` (the from item is position 0). `POST /api/songsets/TmfbxfN_P-uvgXw7XMZ0S/glue-jobs` body
   `{"fromItemId":"<item0>","beats":4,"mode":"standard","clientRequestId":"<uuid4>"}` → **202** with `jobId`; no `GLUE_IN_FLIGHT_LIMIT` (0 active Standard jobs now).
2. Poll `glue_jobs.phase` / the resolve API. Expected ready within the Standard window. Cost ~one GPU attempt.
3. Evidence:
   - `glue_takes.metrics_json->>'provider'` = `modal` or `runpod`; `->>'searchSource'` = `instrumental_stem`; `->>'audioSha256'` present; take `status=ready`, `purged_at is null`.
   - The shipped handler's `glue.sampler.completed` output is **not** in Postgres and **not** in `raw_response_r2_key` (that object is the seam PCM). Read it at the provider:
     - Modal-served (`provider=modal`, Standard's first provider): `modal app logs sow-glue-simdps --env glue-production` (optionally `--since`), find the `glue.sampler.completed` JSON for the `remote_id` in `glue_jobs.provider_context_json`; assert `arm=="solo_lowpass"`, `candidate_weight==0.2`, `0 < sampling_seconds <= 300`, `steps==100`.
     - RunPod-served fallback: `GET https://api.runpod.ai/v2/$RUNPOD_ENDPOINT_ID/status/<remote_id>` with the API key and read `.output` (the handler's return dict) for the same fields. If neither log nor output is retained, treat claim A as unproven and re-run the job after checking the deployment, rather than claiming it from the seam bytes.
   - UI: open the songset editor at junction 0; the new take appears and plays. Do not submit a render.
4. Do not widen `EXECUTION_SECONDS`/`timeout`/TTL if `sampling_seconds` ≈240 s; stop and escalate.

### B2 — slots full without a new job

`POST /api/songsets/2ZV5SHjAzw7ceJE-nREs2/glue-jobs` with
`{"fromItemId":"VwEji7gQxQoIFGQrO15xG","beats":4,"mode":"standard","clientRequestId":"<uuid4>"}`.
Assert HTTP 409, body `code == "GLUE_SLOTS_FULL"`, and the songset's `glue_jobs` count is unchanged (no paid provider contact). UI: the same junction's Generate control surfaces the slots-full copy. (Alternative three-version junction: `hbWf…/pHRm…`.)

### C — missing incoming stem fails free, new webapp copy

1. Re-verify the candidate gap now: `0059761b1734` has `audio.mp3`, no `stems/instrumental.flac`, is `analysis_status in (partial, completed)` with `tempo_bpm=64.6`, `musical_key=E` (the quote/descriptor gate requires a positive incoming tempo/key, so the unanalyzed `f44bf4bd11f3` is **not** usable), its song has no other visible recording, and no `songset_items` row references it. Otherwise select another analyzed catalog gap the same way (catalog audit JSON ∩ SQL, not in any songset).
2. Create a staging songset via `POST /api/songsets` body
   `{"name":"Stem gate staging (delete me)","songIds":["lai_huan_hu_lai_zan_mei_213de04b","wo_shi_tian_fu_de_hai_zi_73c3756b"]}`
   (first song `2889fbb03e37`, analyzed; second resolves to the only visible recording `0059761b1734`). Confirm the created items by SQL, then `POST …/glue-jobs` with the position-0 item id, `beats:4`, `mode:"standard"`, fresh `clientRequestId` → 202.
3. Poll to terminal. Assert: `phase='failed'`, `error_code='GLUE_STEM_UNAVAILABLE'`, `retry_kind='free'`, `provider_contacted=false`, `paid_reservation_state='released'` (or the reservation row released), no ready take, no provider charge. The failure must happen in the Lambda; the strict check is the deployed Lambda code from step 6.
4. UI: open the staging songset editor, junction 0; the failed version shows the exact copy
   `This transition needs the incoming song's instrumental track, which isn't available yet.`
5. Delete the staging songset (`DELETE /api/songsets/<id>`) and confirm no rows/objects remain. Re-run `sow-admin audio stems audit --songsets-only` → exit 0.

## 8. Closeout

- Re-run the narrowed checks only if code changed after 1.4 (it should not). `graphify update .` already committed.
- Final `git pull --rebase && git push`; `git status` must show up to date with origin. If the branch was merged and deleted, check out `main`, pull, and confirm clean/up-to-date (no local commits left behind).
- Report: the fix commit SHA, the two resolved threads, the image digest, the backfill count/zero audit, the deployed endpoint/Modal digests, the deploy runs, and the A/B/C evidence (DB fields + log/raw-response fields + UI observations). Include the paid-spend observations and any rollback digest.

## Verification matrix

| Claim | Evidence |
|---|---|
| Backfill exit codes | New admin-cli tests; one live submit-failure case if one occurs |
| Calibration correct | New POC tests; 24 recomputed rows, regenerated tracked section, threshold delta |
| Review threads closed | Replies with SHA + GraphQL `isResolved: true` |
| Image published | Workflow run + `@sha256` digest |
| 102 gaps closed | `sow-admin audio stems audit --songsets-only` exits 0; DB/R2 spot checks |
| Both providers pinned | RunPod GET image = Modal app image = published digest |
| Strictness deployed | `deploy.yml` success on `main` |
| A | Take ready; raw response/log `arm=solo_lowpass`, `candidate_weight=0.2`, `steps=100`; UI take |
| B1 | `sampling_seconds <= 300` from the same response |
| B2 | 409 `GLUE_SLOTS_FULL`, unchanged job count |
| C | failed/free/`GLUE_STEM_UNAVAILABLE`/released/no provider contact; `searchSource=instrumental_stem` on the success; exact UI copy; audit 0 after cleanup |

## Risks / contingencies

- **Paid spend**: 102 separations + one Standard GPU attempt + 24 calibration separations. Run the backfill batches only after the smoke submission; stop if the service returns systematic failures rather than retrying paid jobs blindly.
- **Endpoint PATCH** may ignore `image`; use the console and verify by GET, never trust the status code.
- **Modal** needs the digest and `--env glue-production`; a tag is rejected.
- **Backfill duration**: the service may serialize jobs; the run can take hours. Poll with `--no-wait`/`status`; do not raise the CLI wait timeout per job.
- **Dev webapp** uses the production DB and dispatches real SQS jobs; create only the A/C jobs and the no-op B request.
- **C candidate** may gain a stem; re-select an analyzed catalog-only gap at execution.
- **Rollback**: previous RunPod/Modal digest `sha256:064167a1ab2c…`; reverting the strict worker restores the old fallback with no schema impact; do not revert mid-stage.
