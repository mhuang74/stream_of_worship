# Glue Operator Runbook

Operator recovery for durable Glue (AI transition) jobs, keyed by
`glue_jobs.id`. Current async model:
`specs/async_ai_transition_with_slots_v2.md` §7–8 and
[ADR 0020](adr/0020-async-generated-transition-versions.md). The numbered
ElevenLabs sections retain the original v1/v2 references
(`specs/inpaint-transition-elevenlabs-v2.md` §2.4, §3.2, §4.2, §6.4) for legacy
drains. This runbook is about infrastructure recovery; it never authorizes a
paid provider call.

## Safety rules

- Never print or paste API keys, signed URLs, raw provider responses, Lyrics,
  or unrestricted prompt text into a ticket, chat, or shell transcript.
- A DLQ arrival does **not** authorize a provider retry. It only says a delivery
  failed three times.
- Never repeat a paid upload or compose whose outcome is ambiguous. Only the
  user's explicit, confirmed new paid attempt can do that.
- Recovery is free when durable state proves the provider was never contacted,
  or when a complete/checksummed raw response already exists.
- Keep terminal jobs (`ready`, `failed`, `cancelled`, `dispatch-failed`) outside
  the active index. A stale queued record stays recoverable by id; age alone
  does not make it spent.

## Async Generated Transitions (v2) — current model

The numbered ElevenLabs recovery sections below remain valid for legacy jobs
during the rollout drain. New Junction/Intro/Outro generations use this durable
submit-and-poll model and the same job id.

### Due-time recovery

`glue_jobs.next_poll_at` is the scheduler's due time; `heartbeat_at` says an
invocation is actively working. A job can be claimed for `generate` while idle
regardless of a future recovery deadline (the initial SQS send is immediate).
A `poll` claim requires `active = true`, `next_poll_at <= now()`, and
`heartbeat_at` null or older than 210 seconds; the claim clears `next_poll_at`
in the same UPDATE. A future-due idle row, a fresh owner, a terminal row, and a
duplicate message all become no-ops.

Every minute EventBridge invokes the Glue Lambda with `{kind:"glue.sweep"}`.
The sweep:

1. takes a transaction-scoped advisory lock; a second concurrent sweep exits;
2. selects at most 100 due rows ordered by due time: queued jobs, provider jobs
   whose due time has arrived and whose heartbeat is idle/stale, and active
   provider jobs with `next_poll_at IS NULL` and a stale heartbeat (repaired to
   `next_poll_at = now()`);
3. commits that read, then sends SQS without holding database locks;
4. emits aggregate metrics in a separate statement.

It sends `generate` for queued/uncontacted work, `poll` only for an active
Standard v4 route, and `staging` when a durable raw response awaits free
recovery. A Fast job that was contacted without a durable raw response gets
`generate`, whose recovery branch finishes failed/free without another
ElevenLabs request. A send or log failure leaves the row due for the next
minute; more than 100 due jobs roll into later sweeps rather than extending one
invocation. Successful finalization clears `next_poll_at`; terminal rows make
late deliveries no-ops.

Recovery steps:

1. Inspect `next_poll_at`, `heartbeat_at`, `active`, `phase`, `mode`, and
   `provider_context_json` for the job id.
2. If the row is due and idle, wait for the next sweep. Do not change its due
   time just to clear an alert.
3. If EventBridge or the sweep is suspect, invoke the function directly with
   `{"kind":"glue.sweep"}`. This is not an SQS record and never authorizes a
   provider submission.
4. If the user needs the result sooner, use the documented free actions
   (`Finish`/`retry-processing`, redispatch) or `poll` delivery for the same
   job. Never send `generate` for a job whose provider intent is already
   persisted.
5. Confirm the due row was claimed, the result was read, and exactly one take
   was finalized.

### Attempt salvage

The v4 provider route is complete in `provider_context_json`: mode, policy,
seed, each attempt's `provider`, `status`, `submission_id`, `remote_id`,
`submitted_epoch`, `deadline_epoch`, `result_key`, input prefix, and the
geometry/guide/montage metadata.

1. Read the deterministic `result_key` first. A verified result is promoted and
   staged; a transient R2/provider transport error leaves the attempt pending
   and due for another poll. It never advances providers.
2. Never resubmit a provider that already has a persisted intent. A lost
   `remote_id` acknowledgement is resolved by polling the deterministic result
   key until `deadline_epoch`; the job must not fail early or submit again.
3. A terminal provider failure, missing/invalid result at completion, or an
   expired deadline best-effort cancels the remote id, records the attempt
   outcome, inspects the result key once more, then submits the next configured
   provider (Modal → RunPod for Standard). RunPod exhaustion fails the job
   free; no ElevenLabs stage follows.
4. Legacy v2/v3 routes are salvage-only: promote an already persisted verified
   result or fail free; never submit another provider. A durable raw response
   awaiting free staging uses the existing staging/free-recovery path.
5. Cancelled, stale, or unowned finalization is rejected by the worker's
   active-ownership and descriptor checks; a late GPU result is not linked.
6. Temporary attempt inputs/outputs live under `glue-simdps-tmp/`, covered by
   the verified one-day lifecycle rule. Promotion copies to the canonical key;
   best-effort deletes clean up temporary attempt objects after promotion or a
   terminal fallback, but the lifecycle rule is the backstop.

### Free on failure versus user quota

- Admission **reserves** one `glue_paid_attempts` row in the job's immutable
  mode. A row becomes **consumed** only when the take is finalized ready.
- A terminal failure releases only the job's still-`reserved` row, regardless
  of `provider_contacted`. Consumed rows are immutable; do not release them
  manually.
- A free recovery (`Finish`/`retry-processing`, redispatch, staging from a
  durable raw response) reuses the same job and creates no new reservation.
  When it finalizes a take ready, it consumes the job's original row only if it
  is still `reserved`; a row already released is never recreated or charged.
- An explicit paid `Retry` creates a fresh job/version/reservation and dismisses
  the old history only if admission and insert succeed. It is never implemented
  as DELETE followed by POST. Dispatch-failed work uses same-job redispatch.
- Fast failure is terminal and free; the user must explicitly start a separate
  Standard request. Standard never calls ElevenLabs. Quota windows are rolling
  24 hours per mode; never mark a job paid merely because it contacted a
  provider.

### Ephemeral completion notices

`glue_notifications` holds one unread row per terminal job (`ready` or
`failed`). Opening a notice via `POST /api/glue-notifications/<id>/read`
owner-checks and deletes it; the durable version and its state remain on the
target. Purging a ready version, dismissing failed/cancelled history, or
deleting the Songset deletes the corresponding unopened notice in the same
transaction. Retention is the newest 50 per user. Cancelled and legacy
already-terminal jobs do not get backfilled notices. A stale ready notice stays
until opened because the version is still listenable; the target explains
staleness.

```sql
SELECT id, job_id, user_id, songset_id, kind, created_at
FROM glue_notifications
WHERE job_id = '<glue_jobs.id>';
```

If the row is absent, the notice was opened or its version was purged/dismissed;
the durable job/take state is the source of truth.

### Render-owned copies

A Render never reads the library take after creation. Creation validates each
selected take under the user lock and copies its staged WAV to
`renders/{renderJobId}/glue/{takeId}.wav`, recording `seconds`, `sha256`, and
`audio_bytes`. The copy must preserve byte length and checksum; missing metadata
returns `GLUE_SNAPSHOT_METADATA_MISSING`, copy/verification failure returns
`GLUE_SNAPSHOT_COPY_FAILED` and creates no Render.

- The render worker verifies the snapshot prefix, byte length, and SHA-256
  before mixing; it does not compare live take status, descriptor, or seconds.
- Deleting the source version after successful Render creation is safe because
  the snapshot names only the render-owned copy.
- On cancellation or terminal failure, the worker best-effort deletes only
  `renders/{renderJobId}/glue/`; never delete successful Render outputs or
  another render's prefix. A cleanup failure is logged without masking the
  original result.
- The webapp credential needs read/copy rights for snapshot creation and delete
  rights for Glue objects. If a capability is missing, supply a least-privilege
  token; do not weaken render isolation or accept a live-take dependency.

### Stalled jobs and scheduler alarms

A job is stalled when its due time is more than 10 minutes overdue or its
heartbeat is stale for more than 20 minutes. The sweep emits
`glue.provider.queued`, `glue.provider.poll`, `glue.provider.fallback`,
`glue.job.recovered`, and `glue.job.stalled` as structured JSON events.
`deploy/glue-observability.sh` turns those into `SOW/Glue` metrics and alarms:

- `sow-glue-job-stalled` — inspect the due time, heartbeat, and provider route.
- `sow-glue-provider-fallback` — inspect the attempt outcome; do not resubmit.
- `sow-glue-job-recovered` — the sweep rescued a strand; find the dispatch or
  claim crash before it recurs.
- `sow-glue-sweep-failed` — EventBridge could not invoke the Lambda; due jobs
  are not being recovered.
- existing `sow-glue-dlq-arrival`, `sow-glue-queue-age`, and
  `sow-glue-lambda-errors` remain.

CloudWatch never queries Postgres. Reconcile a stalled job by its id and the
structured log events, then let the next sweep or the documented free action
move it.

## 1. Inspect the job by id

Start here for every alert. Use the job id, never a title or item name.

```sql
SELECT j.id,
       j.songset_id,
       j.from_item_id,
       j.to_item_id,
       j.boundary_item_id,
       j.mode,
       j.version_number,
       j.descriptor_key,
       j.descriptor_json,
       j.phase,
       j.active,
       j.dispatch_state,
       j.dispatch_attempt,
       j.attempt_id,
       j.heartbeat_at,
       j.next_poll_at,
       j.dismissed_at,
       j.provider_contacted,
       j.provider_phase,
       j.provider_status,
       j.paid_reservation_id,
       j.paid_reservation_state,
       j.retry_kind,
       j.pending_take_id,
       j.take_ordinal,
       j.seed,
       j.resulting_take_id,
       j.active_take_id,
       j.raw_response_r2_key,
       j.raw_response_sha256,
       j.raw_response_bytes,
       j.error_code,
       j.error_detail,
       j.created_at,
       j.started_at,
       j.updated_at,
       j.finished_at
FROM glue_jobs j
WHERE j.id = '<glue_jobs.id>';
```

Before the Commit B migration (`0034_async_glue_slots_contract`) the legacy
`take_mode` column still exists and may be added to the select list. After 0034
it is gone; querying it fails. The new webapp omits it from inserts and 0033's
default covers the expansion window.

Then inspect the paid attempt and any persisted upload ids:

```sql
SELECT id, glue_job_id, mode, state, consumed_at, released_at, created_at
FROM glue_paid_attempts
WHERE glue_job_id = '<glue_jobs.id>';

SELECT user_id, logical_key, side, phase, elevenlabs_song_id,
       audio_sha256, rejection_code, safe_failure_detail, updated_at
FROM glue_excerpts
WHERE user_id = <user_id>;
```

Checklist for the inspection:

- descriptor key and the stable target identity (`from_item_id`; or
  `target`/`boundary_item_id` for Intro/Outro)
- current `phase` and whether `active` agrees with it
- `mode`, `version_number`, `next_poll_at`, `dismissed_at`
- `attempt_id`, `dispatch_state`, `dispatch_attempt`
- `heartbeat_at` (check the 210 s claim expiry)
- `provider_contacted`, `provider_phase`, `provider_status`
- paid reservation id/state and the `glue_paid_attempts` row
- persisted successful upload `elevenlabs_song_id` values
- raw-response key, SHA-256, and byte count
- resulting/active take, `retry_kind`
- structured logs for the same job id

```bash
aws logs filter-log-events \
  --log-group-name /aws/lambda/sow-glue-worker-standard \
  --filter-pattern '"<glue_jobs.id>"' \
  --limit 100
```

Stable events include `glue.job.created`, `glue.dispatch.failed`,
`glue.job.claimed`, `glue.provider.queued`, `glue.provider.poll`,
`glue.provider.fallback`, `glue.job.recovered`, `glue.job.stalled`,
`glue.provider.upload.succeeded`, `glue.provider.ambiguous`,
`glue.response.persisted`, `glue.staging.recovered`, `glue.take.selected`,
`glue.job.failed`, and `glue.render.preflight.failed`. Never copy a field named
`key`, `url`, `signedUrl`, or a raw provider body from a log line.

Classify the job before acting:

| Evidence | Class |
|---|---|
| `active = true`, `phase = queued`, `next_poll_at` due or null, no provider contact | Free dispatch / next sweep |
| `active = true`, `next_poll_at <= now()`, heartbeat null or >210 s old, v4 route | Due poll |
| `next_poll_at IS NULL`, heartbeat >210 s old, `active = true` | Stranded; sweep repairs it |
| `provider_contacted = false`, phase `queued`/`dispatch-failed`, or heartbeat older than the budget | Free dispatch |
| `provider_contacted = true`, raw response key/SHA/bytes verified, phase `storing-response`/`staging` | Free staging recovery |
| Persisted upload `elevenlabs_song_id` exists, no compose was sent, descriptor/cancellation still valid | Conditional resume |
| Phase `uploading`/`composing`, request may have been sent, no durable success record | Ambiguous paid outcome |
| Staged object exists but the take/selection transaction did not commit | Reconcile finalization |
| Terminal phase | Recovered-by-id/terminal; no active-index action |

**What the user sees while you inspect:** the persisted phase and elapsed time,
never a fabricated percent completion. Do not change the job just to clear an
alert.

## 2. Free fresh dispatch (queued / no heartbeat, no provider contact)

Use when the job is `queued` (or `dispatch-failed`) and `provider_contacted =
false`. The user may have waited past the operation budget, but the paid
attempt was never consumed.

1. Confirm `active`/`phase` and that `glue_paid_attempts.state` is still
   `reserved` (or no attempt row exists).
2. Prefer the user-facing free action
   `POST /api/glue-jobs/<id>/redispatch`, which reuses the same job and
   idempotency identity. The minute sweep is the automatic equivalent when
   `next_poll_at` is due; it sends `generate` for queued/uncontacted work.
3. If the API is unavailable, enqueue the same `<jobId, songsetId, userId>`
   message to `sow-glue-jobs`; do not create a new job, take, seed, or
   reservation.
4. Re-inspect `dispatch_attempt`, `phase`, `next_poll_at`, and the active row
   afterward.

This recovery is **free** and consumes no quota. Do not mark the job spent.

**What the user sees:** the existing job resumes with its real phase/elapsed
time; no new charge, and Preview/Listen keep using the ordinary transition or
any previously selected ready take.

## 3. Staging-recovery only (verified raw response)

Use when a compose succeeded and the raw response was stored and checksummed,
but decode/QA/staging/R2 metadata/DB finalization failed. The job is at
`storing-response` or `staging` with a raw-response key, SHA-256, and byte
count.

1. Verify the raw object exists and matches its recorded byte count and SHA-256.
   Do not offer signed URLs or object contents in chat/tickets.
2. Confirm the descriptor still matches the persisted descriptor key/JSON and
   the job is not cancelled.
3. Use `POST /api/glue-jobs/<id>/retry-processing`, or invoke the worker in
   `staging` delivery mode for this same job id. It must not compose again.
4. Confirm exactly one take is created, one reservation is consumed only on
   ready, and one unread notice is inserted. Completion must **not** change the
   in-use version; only an explicit `Use` does that.
5. Confirm one `glue.staging.recovered` event is emitted.

This recovery is **free** of any new provider call or new reservation. If the
job's original attempt is still `reserved`, ready finalization consumes that
one row; if it was already released, no quota is taken. It must never call
upload or compose or create a replacement reservation.

**What the user sees:** “Processing can be retried for free” — the existing
take becomes ready without another charge or another take, and the in-use
version is unchanged until the user presses `Use`.

## 4. Conditional resume after a persisted upload (legacy ElevenLabs)

Use only for a legacy ElevenLabs v2/v3 route when durable state proves exactly
which provider requests completed: a successful upload `elevenlabs_song_id` is
persisted, compose was definitely not sent, the descriptor still matches, and
cancellation did not win. New Fast jobs resume only before provider contact or
from a durable raw response.

1. Verify the upload row belongs to this user/job and its excerpt identity still
   matches the current descriptor.
2. Confirm `record_provider_contact` did not leave the job
   `uploading`/`composing` with an unknown request.
3. Resume the same job; skip the completed upload and continue from the first
   not-yet-sent request only.
4. Never repeat the persisted upload automatically.

**What the user sees:** the job continues from where it safely stopped; no
duplicate upload charge and no duplicated take.

## 5. Never blindly requeue an ambiguous paid request

Use for a legacy ElevenLabs context when the phase is `uploading` or `composing`
and a request may have left the machine, and there is no complete durable
success record. This includes DLQ arrivals for such jobs. For a new Fast job
that crashed after contact with no durable raw response, the worker marks it
failed/free and never repeats ElevenLabs; a new Standard request is the user's
separate choice. Standard GPU routes never take this path.

1. Do not call upload or compose again, and do not enqueue another provider
   attempt.
2. Retain/record the unknown outcome with `GLUE_PROVIDER_UNKNOWN` and
   `retry_kind = "paid"` if it is not already terminal.
3. The user must explicitly confirm a new paid attempt (a fresh take, seed, and
   paid quota slot). DLQ arrival is not that confirmation.
4. Preserve every existing take and raw object.

**What the user sees:** “The provider outcome is unknown; another attempt may
be charged.” The job id is shown inline and the previous selected take remains
usable.

## 6. Reconcile a staging success whose final DB write failed

Use when the immutable staged R2 object exists and its metadata is valid, but
the take/quota/notice finalization transaction did not commit.

1. Verify the staged object’s key, length, and checksum against the recorded
   staging metrics and `pending_take_id`.
2. Re-run only the finalization transaction for the same job, descriptor,
   pending take id/ordinal/seed, and quota reservation.
3. Commit the take, consume the one reservation, and insert the unread notice
   only if the descriptor still matches and the job is not cancelled. Never
   create another take, mutate the staged object, or change the in-use
   selection.
4. Mark the job terminal and clear `next_poll_at`/`pending_take_id`.

**What the user sees:** the take appears as a ready version (not automatically
selected), with no second take and no extra provider charge.

## 7. Terminal jobs and stale queue records

- `ready`, `failed`, `cancelled`, and `dispatch-failed` are terminal for the
  job. They must not appear as active work.
- A queued or provider record with an old heartbeat is **not** automatically a
  spent paid attempt. The sweep repairs a null due time and redelivers due work;
  recover it by job id using §2 (free dispatch), §3 (verified raw response), or
  the due-poll path as its durable state allows.
- Never delete takes or cache objects during recovery. User-initiated deletion
  is different: it tombstones a take only after idempotent R2 deletion and
  never changes another version. A reverted arrangement/order can make an
  earlier retained take current again.
- Terminal rows make late SQS/EventBridge deliveries no-ops; do not requeue
  them to clear an alert.

**What the user sees:** terminal jobs stop showing as active; a recovered
queued job resumes with its real phase rather than a fabricated percent.

## Standard Lambda operation

Production Standard releases use the **Release Standard Glue** GitHub Actions workflow for the
Lambda and both GPU providers. SQS and the one-minute EventBridge sweep invoke
`sow-glue-worker-standard:live`. The release preserves a 900-second timeout, 3,008 MB of memory,
2,048 MB of temporary storage, queue visibility of at least 5,400 seconds, and an SQS mapping
with batch size 1, maximum concurrency 2, and `ReportBatchItemFailures`.
[AWS Lambda aliases](https://docs.aws.amazon.com/lambda/latest/dg/using-aliases.html)

### Initial rollout

1. Apply migration `0035_standard_glue_releases` through the existing database migration workflow.
   Deploy the matching webapp for the retryable `GLUE_STANDARD_PAUSED` response. The singleton gate
   starts open. The admission trigger also covers older writers during deployment.
2. Configure the main-only `glue-release-production` and `glue-release-staging` GitHub environments.
   Scope the coordinator's AWS credentials to their designated Glue Lambda, queue, sweep rule and
   alert topic. Scope the Modal service user to the target Modal environment and RunPod deploy key
   to endpoint inspection and image updates. Remove permission to update production Standard from
   the legacy render-deploy identity so historical workflow reruns cannot change it.
   [Modal environment permissions](https://modal.com/docs/guide/rbac)
   [RunPod endpoint API](https://docs.runpod.io/api-reference-v2/serverless/update-a-serverless-endpoint)
3. When staging is provisioned (recommended): create it with
   `delivery/render-worker/deploy/aws-up-glue.sh`. Set distinct
   `GLUE_QUEUE_NAME`, `GLUE_FUNCTION_NAME`, `GLUE_SWEEP_RULE_NAME` and execution role, use the
   staging database and R2 bucket, and enable the staged queue mapping after verifying it.
   Use a distinct Modal environment and RunPod endpoint with zero minimum workers. Give both GPU
   providers access to the staging R2 bucket. Apply migration 0035 in staging as well.
4. Seed each target with the workflow's `seed` action. In its GitHub environment, set
   `GLUE_RELEASE_SEED` to the JSON below using the deployed release's recorded source revisions,
   current published Lambda version, and verified shared GPU digest. Use Modal deployment history
   and image build provenance to record the existing Modal version and image ID. The coordinator
   checks those values against the live app. If an unqualified AWS target is still in use, the
   chosen published version must resolve to the same image and configuration as the live
   unqualified function. If there is no matching published version, set `lambda_version` to
   `"$LATEST"` to publish the unchanged settings and code already serving traffic.
   Seeding moves the queue mapping and sweep permission and target to `live`, tests both
   providers and records the verified release.
5. On staging, dispatch `rehearse-rollback` with a candidate that changes the Lambda, then
   `rehearse` to exercise successful promotion. Inspect the journal and alias after each run.
   The candidate smokes use synthetic audio. The fallback fixture deletes only its own verified
   Modal result and exercises the worker's production missing-result fallback to RunPod.
6. Set the **repository** variable `GLUE_STANDARD_RELEASE_ENABLED=true` once both targets are
   seeded, staging checks pass, and release artifacts are retained. This enables automatic
   promotion after migrations or image publication and on the 15-minute reconciliation schedule.

Store the production configuration JSON as `GLUE_PRODUCTION_CONFIG` in `glue-release-production`.
Store the staging equivalent as `GLUE_STAGING_CONFIG` in both release environments so the production
coordinator can test candidates there. Give staging credentials access to the disposable fixture
rows and R2 objects. Use a direct Postgres DSN for each coordinator connection because the lock is
session-scoped. The Lambda can continue using its existing connection string for the same database.
Keep the verified and previous published Lambda versions, ECR and GHCR digests, and Modal deployment
history and source revisions available across releases.

Exact database-login, secret, variable, and seed commands: [GitHub Standard Glue release setup](glue-deployment.md#github-standard-glue-release-setup).

Without staging, set the repository variable `GLUE_UNSTAGED_RELEASES=true`. Each promotion then
records `"staging": {"verified": false, "reason": "not-configured"}` in the release row and skips
`verify_candidate_in_staging`: the candidate's first provider smoke runs against production after
the deploy, and any failure runs the normal restore path. Remove the variable (or set it to
`false`) once staging exists. `rehearse` and `rehearse-rollback` still require staging.

```json
{
  "lambda": "sow-glue-worker-standard",
  "sweep": "sow-glue-sweep",
  "queue_url": "https://sqs.us-west-2.amazonaws.com/ACCOUNT/sow-glue-jobs",
  "database_url": "postgresql://RELEASE_ROLE@DIRECT_HOST/DATABASE",
  "modal_environment": "glue-production",
  "modal_registry_secret": "GHCR_REGISTRY_SECRET_NAME",
  "modal_token_id": "MODAL_DEPLOY_ID",
  "modal_token_secret": "MODAL_DEPLOY_SECRET",
  "runpod_endpoint": "ENDPOINT_ID",
  "runpod_deploy_key": "RUNPOD_DEPLOY_KEY",
  "runpod_runtime_key": "RUNPOD_JOB_KEY",
  "aws_credentials": {
    "aws_access_key_id": "RELEASE_ACCESS_KEY_ID",
    "aws_secret_access_key": "RELEASE_ACCESS_KEY"
  },
  "alert_topic": "arn:aws:sns:us-west-2:ACCOUNT:TOPIC",
  "lambda_overrides": {}
}
```

The provisioned role needs to read the function, versions and alias, update function code and
environment, publish versions, update the alias with its revision ID, read SQS attributes and verify
the mapping and EventBridge target. Seeding also needs permission to create the alias, update the
mapping and sweep target, and grant the alias-scoped EventBridge invoke permission.
The staged role needs permission to invoke published versions. The production role needs
`sns:Publish` for the configured alert topic. Manage optional provider credentials and legacy timing
variables via `lambda_overrides`. The coordinator preserves queue, database, storage and routing
configuration, and rejects invalid timing or resource settings.

```json
{
  "checkout": "FULL_RELEASE_COMMIT",
  "lambda_source": "FULL_ECR_SOURCE_COMMIT",
  "lambda_version": "42",
  "modal_source": "FULL_MODAL_SOURCE_COMMIT",
  "modal_version": "v12",
  "modal_image_id": "im-DEPLOYED_IMAGE_ID",
  "gpu_source": "FULL_GHCR_SOURCE_COMMIT",
  "gpu_image": "ghcr.io/OWNER/REPOSITORY-simdps-worker@sha256:DIGEST"
}
```

### Promotion and recovery

The coordinator holds the release lock while it verifies the candidate in staging, checks that its
checkout is still current, and closes Standard admission. Existing jobs and the sweep continue
running. Fast and processing-only retries stay available. If the drain reaches 90 minutes,
the coordinator verifies the previous release and reopens. Once drained, it journals each
production write, updates the providers that changed, runs their smokes, and switches the
Lambda alias if needed. It verifies the three live components before reopening.

On failure, inspect the workflow summary and `glue_standard_admission` and
`glue_standard_releases`. A pending release with closed admission means recovery is in progress.
Use **recovery-only** to retry before the next scheduled run. The coordinator inspects all three
targets, restores the verified set as needed, and reopens after verification. If any target
remains uncertain, the gate stays closed and the workflow raises an alert. A candidate that
fails three times with the same Lambda image and configuration, Modal source, and GPU image is
quarantined. Fix or revert the input on `main` to make a new candidate. Keep the queue and sweep
running during recovery.

### Admin Modal deployments

Drain work submitted through the Admin CLI and Analysis Service and hold new submissions until
**Deploy admin Modal apps** finishes. Dispatch from `main` with one app or `all`. Store
`MODAL_ADMIN_TOKEN_ID` and `MODAL_ADMIN_TOKEN_SECRET` in the main-only `modal-admin-main` GitHub
environment, using a dedicated Modal identity limited to Modal `main`. The job reports the
result for each selected app. To roll back, revert on `main`, drain and dispatch again.

### SimDPS image publish for async Standard

The async Standard window needs an image whose execution and staleness budgets
match the Lambda route contract. The source invariants are:

```text
PROVIDER_SECONDS = 1800
RUNPOD_EXECUTION_SECONDS = 300        # executionTimeout = 300000 ms
RUNPOD_STARTUP_SECONDS = 600
RUNPOD TTL = (1800 + 600 + 300 + 360) * 1000 = 3_060_000 ms
STALE_SECONDS = PROVIDER_SECONDS + RUNPOD_STARTUP_SECONDS + 300 = 2700
PRESIGN_SECONDS = 3600                # > 3060 s TTL and > 2700 s stale
```

`delivery/simdps-worker/modal_app.py` uses the shared 300-second execution
budget (`EXECUTION_SECONDS = 300`), not the old 180-second decorator. A Modal
decorator change requires redeploying the app; publishing an image alone does
not alter it. `sow_render_worker/simdps_audio.py` supplies `STALE_SECONDS` to
the image's handler; both the worker and the image must derive 2,700, or the
handler rejects every job queued beyond 15 minutes.

The image also runs the production arm from
`docs/adr/0021-simdps-solo-lowpass-stem-guide.md`: `method="solo"`,
`config="solo_lowpass"`, `weight=0.2`, `steps=100`, guided by the incoming
song's instrumental stem. The arm is hardcoded in the shared handler; there is
no per-job arm field.

**The instrumental stem is a required catalog asset.** The worker downloads
`{recording_hash_prefix}/stems/instrumental.flac` and fails the job free with
`GLUE_STEM_UNAVAILABLE` when it is missing — no provider contact, no paid
attempt, no quota spend, webapp copy
`This transition needs the incoming song's instrumental track, which isn't available yet.`
There is no mix fallback. Only `POST /api/v1/jobs/stem-separation` writes that
object; `sow-admin audio analyze --analysis-tier full` writes the allin1 Demucs
`bass/drums/other/vocals.wav` set and is not a remedy.

1. **Gate the deploy on the stem audit** (read-only, exits 1 on any gap):

   ```bash
   sow-admin audio stems audit --stem instrumental --songsets-only   # exit 0 required before step 5
   sow-admin audio stems backfill --songsets-only --limit 20   # paid; see below
   sow-admin audio stems audit --stem instrumental --songsets-only   # re-run until it exits 0
   ```

   The gate is songs a user can actually pick into a songset, so scope both
   commands with `--songsets-only`. Without it the audit covers every catalog
   recording and the gap count is much larger than the deploy needs (on
   2026-11-30: 102 of 150 songset recordings vs 388 of 515 catalog recordings).

   `--stem` defaults to `all`, so a bare audit reports a Recording missing
   either canonical stem; `instrumental` is the Glue gate, and `vocals` accepts
   canonical `vocals.flac` or `vocals_dry.flac`. Legacy filenames are not
   counted as present. `stems backfill` targets recordings missing either
   canonical stem, auto-forces one re-separation when a job result contains a
   legacy filename, and writes all stem URL columns. A backfill submission
   first copies any existing canonical stem to `{prefix}/stems/backup/`. A row
   is written only when the canonical objects exist in the CLI's configured
   bucket, so a job that reports success while the analysis service's
   `SOW_R2_BUCKET` points elsewhere fails with
   `job completed without <stems> in s3://<bucket>` and leaves the row
   untouched; fix the bucket mismatch rather than re-running the paid job.

   After any backfill run — including `--no-wait`, an abort, and failures — run
   the free `sow-admin audio stems sync-urls` to reconcile the stem URL
   columns; the audit only reads R2, so it passes even when the columns are
   NULL.

   Do not run two backfills concurrently for the same scope; the command does
   not detect already-queued jobs, so both would be paid.

   `--format json` lists `song_id`, `hash_prefix`, `original_filename`, and
   `missing_stems` for scripts. Add `--by-visibility` to either output format
   to group the gaps by
   `visibility_status` (`none` = unset) instead of listing recordings; the
   summary's JSON form also lists each bucket's `hash_prefixes`, which
   `stems backfill --visibility <bucket>` (or `--songsets-only --visibility`)
   reproduces as a batch. `--by-visibility` cannot be combined with `--limit`,
   and `--visibility` cannot be combined with a single hash prefix. Each
   `backfill` submission is a paid GPU separation, so a run with
   more than one target asks for confirmation; pass `--limit` to keep batches
   small, `--yes` to skip the prompt, and `--no-wait` to print job IDs instead
   of polling. It runs from the workstation against `config.analysis_url`;
   nothing in AWS calls the analysis
   service.

   `--format ids` prints one hash prefix per gap, so the audit drives the
   batch directly:

   ```bash
   sow-admin audio stems audit --stem instrumental --format ids \
     | sow-admin audio stems backfill --stdin --yes
   ```

   `--stdin` accepts song IDs or hash prefixes and re-applies the gap rule, so
   piping a full `audio list --format ids` never spends a job on an already
   stemmed recording. Each completed `backfill` job writes `r2_stems_url`,
   `r2_instrumental_url`, `r2_vocals_url` and `r2_vocals_dry_url` to the
   recording row; `--no-wait` writes nothing. Separation stems already in R2
   without recorded rows are filled for free by
   `sow-admin audio stems sync-urls` (R2 HEADs only, no jobs, `--dry-run` to
   review; a rerun is a no-op). It covers the stem-separation FLACs, not the
   full-tier Demucs `.wav` set — that `r2_stems_url` comes from the
   `audio analyze --analysis-tier full` writeback.
2. Publish with `.github/workflows/build-simdps-worker.yml` (manual dispatch or
   a push under `delivery/simdps-worker/**`). The workflow builds linux/amd64,
   tags the commit SHA, and prints the immutable `@sha256:` digest. Record the
   digest in the rollout ticket.
3. On an isolated GPU host, verify the image:
   `docker run --gpus all --network none <image@sha256:...> --check-model`.
4. Check the production RunPod endpoint uses one L4 per worker, scales to zero at idle, has
   an execution timeout of 300 seconds and a TTL of 3,060,000 ms, and accepts the Glue R2 host and
   bucket. Confirm the Modal environment is `glue-production` and its registry secret can pull
   the same immutable digest.
5. Let **Release Standard Glue** stage and promote the matching Modal and RunPod digest. It deploys
   with Modal 1.6.4 and a 600-second startup timeout.
6. Verify a staging job queued beyond 900 seconds is accepted and
   that one job produces at most one Modal and one RunPod submission. Reconcile
   provider logs and billing before widening concurrency.

Post-deploy check on one Standard job for a stemmed pair:

- `glue.sampler.completed` carries `"arm": "solo_lowpass"` and
  `"candidate_weight": 0.2`, and `sampling_seconds` sits inside the 300 s
  execution budget. At ~240 s, stop: raising the cap means changing
  `EXECUTION_SECONDS`, `executionTimeout`, the TTL and `STALE_SECONDS` together.
- The attempt's `search_source` is `instrumental_stem` (DB route or resolve
  API), never `incoming_mix`.
- Removing the stem for a staging-only pair fails the job terminal `failed`
  with `GLUE_STEM_UNAVAILABLE`, `retry_kind=free`, releases the reserved
  attempt, and shows the new webapp copy.

Rollback: redeploy the previous digest to both RunPod and Modal. Reverting the
worker strictness restores the mix fallback; it has no schema impact. Do not
revert while a job is mid-stage.


## Alerts and spend

Run `deploy/glue-observability.sh` with `GLUE_ALARM_SNS_TOPIC_ARN` for notifications. It keeps 14 days of structured logs and creates the native `sow-glue-dlq-arrival`, `sow-glue-queue-age`, and `sow-glue-lambda-errors` alarms, plus the async recovery alarms `sow-glue-job-stalled`, `sow-glue-provider-fallback`, `sow-glue-job-recovered`, and `sow-glue-sweep-failed` (EventBridge `FailedInvocations` for `sow-glue-sweep`). It also installs `SOW/Glue` metric filters for `glue.provider.queued`, `glue.provider.poll`, `glue.provider.fallback`, `glue.job.recovered`, and `glue.job.stalled`; CloudWatch never queries Postgres. DLQ arrival does **not** authorize a provider retry.

Three budgets guard spend, all notifying `mhuang74@gmail.com`:

- `Glue EC2 Backstop` — COST, MONTHLY, $1 limit, `Service = Amazon Elastic Compute Cloud - Compute`, alarm above $1 actual. Tag-independent: this account runs no EC2 compute (Glue is standard on-demand Lambda), so any alarm means something is provisioning instances again. It also works when tag ingestion is broken, which is why it is the primary tripwire; it reports the EC2 spend recorded before the cutover until November 2026 rolls over.
- `Monthly Glue Infrastructure` — COST, MONTHLY, $5 limit, filter `user:project$Glue`, notices above $3 actual or $5 forecast. The `project` cost allocation tag is active, and the Glue function and both queues are tagged `project=Glue`. The key must stay lowercase: cost allocation keys are case-sensitive, so `Project` and `project` are distinct and only the activated key reports spend — the budget reads `$0` if either side drifts.
- `Daily Budget` — COST, DAILY, $2 limit, whole account, notice above 100%. Recent whole-account days exceed $2, so it alarms continuously; treat it as a coarse ceiling, never as a Glue-specific signal.

Use per-function billed duration, SQS requests, CloudWatch ingestion, transfer, and the Glue R2 prefix to reconcile the first week and billing month. AWS free allowances are account-wide. Retained Glue Takes remain available and accrue storage as the catalog grows.


## Provider cascade (legacy v2/v3 drain only)

**Legacy only.** New jobs carry an immutable `fast` or `standard` mode and
never read `SOW_GLUE_PROVIDER` to choose providers: Standard is Modal → RunPod,
Fast is ElevenLabs-only. This section remains for draining v2/v3 provider
contexts and for emergency rollback of the compatible worker; do not use it to
enable the v2 UI.

`SOW_GLUE_PROVIDER=cascade` selects the cascade for fresh legacy jobs. The cascade's policy is `cascade-simdps`: RunPod first, Modal second, ElevenLabs last. Version 3 provider context records `policy`, the per-job windows and the deadlines; version 2 contexts stay readable so a deploy does not strand in-flight jobs. The worker continues reading the static ElevenLabs and SimDPS contexts. [Architecture decision](adr/0017-cascade-simdps-sequential-failover.md)

- RunPod is submitted first and gets `SOW_GLUE_SIMDPS_SECONDS` (default 300) from its own submission. That window covers provider queue time — no available worker, L4 provisioning — as well as execution and status polling; the providers' own execution limits do not count queue time. A timeout marks the attempt `timeout` and requests cancellation before Modal is submitted; nothing overlaps, so at most one GPU call bills per moment.
- Modal gets the same window from its own submission, and only runs when RunPod produced no verified result. A terminal RunPod status, a rejected submission or a `timeout` advances immediately.
- ElevenLabs gets `SOW_GLUE_ELEVENLABS_SECONDS` (default 60) from its first provider operation, including uploads. Cached copyright rejections skip it. A possibly billed compose goes out at most once.
- Timing is reserved per stage, not as one global sum: each of RunPod, Modal and ElevenLabs keeps its own 40-second minimum preparation window in front of its provider window. So both GPU windows, the ElevenLabs window and three 40-second preparation windows, plus 60 seconds of verification and finalization, must fit inside the 900-second function — `2 x SOW_GLUE_SIMDPS_SECONDS + SOW_GLUE_ELEVENLABS_SECONDS + 180 <= 900`. The defaults need 780 of the 840 seconds available to stages (`900 - 60` outcome reserve), leaving 60 seconds for container init. The algebraic maximum is `SOW_GLUE_SIMDPS_SECONDS` 330, but `Cascade`'s strict init guard (`available > total`, where `available = min(900, remaining) - 60`) rejects 330 at runtime, so the usable ceiling is 329 and the default 300 leaves 60 seconds of init slack. RunPod's execution limit stays 180 seconds because it counts running time only, while the job TTL is `max(330, window + 240)` seconds because TTL also covers queue time — a job queued for the whole window still needs its full execution afterwards. Modal keeps `timeout=180` for execution, while `startup_timeout` is an explicit `SIMDPS_STARTUP_TIMEOUT_SECONDS` (default 300) fixed at `modal deploy`; Modal's scheduling and queue wait counts against neither budget, so the stage window covers it. [RunPod operations](https://docs.runpod.io/serverless/endpoints/operation-reference)
- A stage that runs out of budget logs `glue.provider.fallback` and advances to the next one rather than failing a job that may already have paid for an earlier stage. ElevenLabs preparation is bounded by `deadline - SOW_GLUE_ELEVENLABS_SECONDS`, so excerpt preparation can never consume its own compose window.
- Redelivery is salvage-only: the worker promotes an already verified stored result from any backend and never restarts a stage. An unresolvable GPU-only attempt fails paid; a verified-result lookup error defers to SQS redrive.
- `deploy/aws-up-glue.sh` writes and validates `SOW_GLUE_SIMDPS_SECONDS` (default 300) alongside the legacy `SOW_GLUE_ELEVENLABS_SECONDS`/`SOW_GLUE_MODAL_HEDGE_SECONDS` pair, which it still validates though the worker no longer reads `SOW_GLUE_MODAL_HEDGE_SECONDS`; CI validates the window against the 900-second budget too. Raising it above 330 requires lowering `SOW_GLUE_ELEVENLABS_SECONDS` because the GPU window appears twice in the inequality. The coordinator preserves the existing value and validates overrides before publishing a version.
- The editor shows the longer-running message after three minutes from creation, including SQS queue time. The job continues in the background and can be reopened for the take or retry.

### Compatibility deployment and staging (pre-v2 history)

The steps below record the migration-0030 cascade rollout. They are not the v2
rollout; use [docs/glue-deployment.md](glue-deployment.md) for the two-commit
async rollout.

1. Deploy migration `0030_glue_provider_context`, the compatible worker and editor with `SOW_GLUE_PROVIDER=elevenlabs` in production. Keep deprecated credit response fields while previous browser bundles drain.
2. Verify catalog clearance for sending excerpts and the guide to **both** GPU services. Staging writes under `glue-simdps-tmp/` in the worker's own `SOW_R2_BUCKET` (`stream-of-worship` in production), so both GPU services must read that bucket. Add a one-day lifecycle rule scoped to `glue-simdps-tmp/` there. Preserve adjacent rules and canonical audio retention.
3. Use the SimDPS image workflow to publish the Linux amd64 image. Run `docker run --gpus all --network none <image@digest> --check-model` on an isolated GPU host. Deploy that digest to the private RunPod queue endpoint with one L4 per worker, min 0, max 2, 10-second idle timeout and queue-delay scaling. Set `SIMDPS_R2_HOST` and `SIMDPS_R2_BUCKET` on the endpoint: the host must match `[a-f0-9]{32}.r2.cloudflarestorage.com` and the bucket must be **the same bucket the Glue worker stages into** (`SOW_R2_BUCKET`). The worker rejects a signed URL whose path bucket differs, and reports that as `remote-failed` with no further detail.

   **Image input:** the pre-async digest recorded here
   (`@sha256:e49444…f75c4c`, run `46096954501`, commit `f56d7206`) predates the
   300-second execution budget and the 2,700-second staleness check. Do not
   deploy it for async Standard. Publish and verify a new digest per
   [SimDPS image publish for async Standard](#simdps-image-publish-for-async-standard),
   then roll that digest to both providers before enabling 30-minute Standard
   windows. Production Modal runs in the `glue-production` environment; the
   default `main` environment holds only the POC app `sow-simdps-poc`.

   **Registry:** the image publishes to GHCR, not ECR. Both consumers pull the digest directly — the RunPod endpoint through its registry credentials, Modal through `Image.from_registry(...)` — so no AWS IAM or ECR pull policy is involved. Full registry/compute matrix: [DEVELOPER.md § Deployment Topology](../DEVELOPER.md#deployment-topology).
4. Create a Modal secret named `sow-glue-simdps-r2` holding the same R2 host and bucket variables. For a private image, also configure a Modal registry secret and set `SIMDPS_MODAL_REGISTRY_SECRET` to its name. From the repository root deploy the same immutable image digest with:

   ```bash
   SIMDPS_IMAGE="$SIMDPS_IMAGE_DIGEST" uv run --project delivery/render-worker \
     modal deploy --env "$SOW_GLUE_MODAL_ENVIRONMENT" delivery/simdps-worker/modal_app.py
   ```

   The app uses one L4 and one input per container, scales to zero, and caps at two containers. [Modal invocation methods](https://modal.com/docs/guide/function-invocation-methods)
5. Supply `SOW_ELEVENLABS_API_KEY`, `RUNPOD_API_KEY`, `RUNPOD_ENDPOINT_ID`, `MODAL_TOKEN_ID`, and `MODAL_TOKEN_SECRET` to the Glue Lambda through its deployment environment. Set `SOW_GLUE_MODAL_ENVIRONMENT=glue-production` explicitly; do not assume `main`. Keep GPU credentials off the render Lambda and webapp. For legacy v2/v3 jobs only, keep `SOW_GLUE_PROVIDER=cascade` on the isolated worker and in the isolated webapp server environment; new Fast/Standard jobs ignore that selector.
6. Run saved Junctions through the editor and render on staging. Include ElevenLabs success, fresh and cached copyright rejection, shared GPU ineligibility, cold Modal and RunPod runs, cancellation, and redelivery from lost submit acknowledgements and delayed status. Verify both services report an L4, pinned ACE-Step base and VAE revisions, 100 steps, the saved seed and precise frame geometry. Compare the preserved A/B PCM with the montage. Verify a repeat signed PUT returns 412, an expired URL fails, and the rendered take passes a blinded listening check.
7. Record at least 100 representative attempts, including 20 confirmed cold starts and ordinary two-job bursts. Report acceptance-to-ready percentiles, queue and startup time, sampling time, fallback and overlap rates, and cost per ready take. Split ordinary ElevenLabs and cold GPU fallbacks. Review both against the existing gates of at least 99% ready, zero duplicate paid submissions or lost durable results, and p95 at most 60 seconds. A slower cold cohort needs an explicit operator decision before activation. Reconcile billed ElevenLabs calls, both GPU services, Lambda, R2 and SQS, and compare the fallback-adjusted 500-attempt monthly projection with ElevenLabs-only billing. Record fixture IDs, render and listening results, and the operator's approval.
8. Verify the scheduled RunPod capacity check using a separate `RUNPOD_MONITOR_API_KEY` with `serverless:read`. Zero live workers is expected at idle. A configured maximum of zero requires restoring capacity and running a staging job. [RunPod endpoint settings](https://docs.runpod.io/serverless/endpoints/endpoint-configurations)

Enable production only after the staging review and operator approval. Set the worker selector to `cascade` first, then deploy the webapp with the matching server-side selector. A legacy copyright failure becomes eligible once the cascade quote is active.

### Redrive and rollback

An abrupt crash can delay recovery until the queue makes the message visible again. Inspect the active Job's provider context, including each intent, its remote ID if available, signed-contract result key, and the winner's checksum and byte count. Redrive the original SQS message within the temporary objects' retention period. Recovery is salvage-only: the worker reads every persisted result key — RunPod, Modal, then a possibly billed ElevenLabs compose — including attempts already marked `timeout`, since a GPU can write its result just after the stage's last lookup, and promotes the first verified one. It never resubmits, never restarts a GPU window and never repeats an ElevenLabs operation, so a redrive salvages a result written after the saved deadline or fails the Job paid without spending again.

A Job with canonical raw metadata has a free processing retry. An exhausted contacted Job without verified audio can offer a new paid confirmation. A Job whose excerpts or shared GPU geometry are incompatible requires an edit. Preserve the contact record and the original message identity. Late objects on terminal Jobs remain available for inspection within retention. Record unresolved Jobs and any manual recovery decisions with the billing review.

For provider rollback, set the webapp and worker selector to `elevenlabs` for fresh Jobs. Keep the compatible worker image, both GPU endpoints and credentials, queue visibility, and temporary objects available until version 2 and version 3 contexts drain. Check active contexts with `provider_context_json->>'provider' IN ('cascade', 'simdps')` and inspect the DLQ before retiring an endpoint. Keep the compatible worker in place for recovery even when fresh Jobs use ElevenLabs.
