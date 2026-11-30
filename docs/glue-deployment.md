# Async Generated Transitions — Deployment and Rollout

Authoritative design: `specs/async_ai_transition_with_slots_v2.md`. Decisions:
[ADR 0020](adr/0020-async-generated-transition-versions.md). Routine recovery:
[Glue operator runbook](glue-operator-runbook.md).

This document covers the two deploy commits that expand and then contract the
Glue schema, the compatible worker/scheduler, and the SimDPS image invariants.
It does not authorize a paid provider call.

## What ships

| Surface | Commit A | Commit B |
| --- | --- | --- |
| Migration | `0033_async_glue_slots_expand.sql` | `0034_async_glue_slots_contract.sql` |
| Webapp | New slots/jobs/quote/notification API + version UI code, gated from users | Remove the old events route and allow the version UI to reach users |
| Worker | Async submit/poll, v4 route, due-time sweep handler, free salvage | Final legacy cleanup; no new delivery contract |
| Infrastructure | EventBridge `rate(1 minute)` sweep rule, queue send permission, alarms, SimDPS digest | None new |
| Schema compatibility | Old readers/writers still work; `take_mode` retained with a default; one-active index retained | `version_number NOT NULL`, drop one-active index and `take_mode` |

The new webapp **omits `take_mode` from inserts** from Commit A onward; 0033
supplies its default and the compatible worker ignores it. Old servers continue
writing it until they drain. Do not ship a webapp that still writes `take_mode`
with a worker that expects only the new contract, or vice versa.

### Schema facts

`0033` is additive/backward-compatible:

- `glue_jobs.mode` (`fast|standard`, default `standard`), `version_number`
  (nullable, backfilled by `row_number()` per stable target), `dismissed_at`,
  `next_poll_at` with `idx_glue_jobs_poll_due ... WHERE active`.
- `uq_glue_jobs_version` on `(songset_id,target,coalesce(from_item_id,''),
  version_number)`; version numbers include dismissed history and never repeat.
- `glue_takes.purged_at`, `glue_takes.audio_bytes` backfilled from
  `metrics_json.audioBytes`.
- `glue_paid_attempts.mode` plus
  `idx_glue_paid_attempts_user_mode_window`; phantom `reserved` rows with no
  active job are released.
- `glue_notifications` (one row per terminal job, unread-only, retention 50 per
  user), with user/songset/job foreign keys.
- The target CHECK is replaced so Intro/Outro may have a null
  `boundary_item_id`; the nullable FK to `songset_items.id` is `ON DELETE SET
  NULL`.
- `pending_take_id` already existed from `0028`; 0033 relies on it and does not
  recreate it. 0033 makes it nullable so finalization can clear it when a
  take is linked. `take_mode` and `uq_glue_jobs_active_per_user` remain during
  expansion.

`0034` is the contract step:

- backfills null `version_number` rows, asserts no null remains, then sets
  `NOT NULL` and restores `CHECK (version_number >= 1)`;
- drops `uq_glue_jobs_active_per_user` (the six-Standard-request check uses the
  existing `(user_id,active,created_at)` index);
- drops `take_mode` and `glue_jobs_take_mode_check` only after the compatible
  worker and new webapp have drained;
- does **not** drop `expected_from_updated_at`, `expected_to_updated_at`, or
  `boundary_revision`; new writes keep them for legacy compatibility.

Migration/journal entries `0033` and `0034` and both Drizzle snapshots exist in
`delivery/webapp/drizzle/`. The repo's normal deploy applies only the pending
migrations in the commit being deployed. Do not create a bespoke migration
selector.

## Preconditions

1. Webapp tests and the narrow Glue tests pass on the deploy commit.
2. Postgres has no unexpected target whose `version_number` is null in
   **every** row before 0034. The migration is defensive: `target_max`
   coalesces each target's maximum to `0` and the backfill orders null versions
   `NULLS LAST`, so an all-null expansion-window target backfills from 1
   instead of tripping the assertion. Keep this check as a deploy sanity signal;
   an all-null target usually means an old server created it during the 0033
   window, so inspect it before Commit B.
3. The SimDPS image is published and verified on both providers:
   `PROVIDER_SECONDS=1800`, `RUNPOD_EXECUTION_SECONDS=300`,
   `RUNPOD_STARTUP_SECONDS=600`, TTL `3_060_000 ms`,
   `STALE_SECONDS=2700`, `PRESIGN_SECONDS=3600`. `modal_app.py` uses
   `EXECUTION_SECONDS=300` and its container entry asserts the image's
   `STALE_SECONDS` equals the derived 2,700. The image runs the production arm
   `solo_lowpass + 0.2` from `docs/adr/0021-simdps-solo-lowpass-stem-guide.md`;
   both consumers must carry the same digest.
4. No songset recording is missing an instrumental stem —
   `sow-admin audio stems audit --songsets-only` exits 0. That scope is the
   deploy gate because only songs in a songset can reach the Glue path; the
   unscoped audit also covers catalog recordings no songset references. The
   Standard path requires
   `{hash_prefix}/stems/instrumental.flac` and fails free with
   `GLUE_STEM_UNAVAILABLE` otherwise; `sow-admin audio stems backfill` creates
   the gaps. `audio analyze --analysis-tier full` does not.
5. `MODAL_ENVIRONMENT = SOW_GLUE_MODAL_ENVIRONMENT = glue-production` on the
   Glue function; do not assume `main`.
6. The one-day R2 lifecycle rule for `glue-simdps-tmp/` is configured and
   verified in Cloudflare. AWS deploy scripts cannot create it.
7. The Vercel R2 credential can read/copy render sources and delete Glue
   objects. If not, provision a least-privilege token for those exact actions;
   do not weaken render isolation or accept a live-take render dependency.
8. `GLUE_ALARM_SNS_TOPIC_ARN` is available for alarm notifications.

The deployment principal additionally needs `events:PutRule`,
`events:PutTargets`, `events:DescribeRule`, `events:ListTargetsByRule`,
`events:TagResource`, `lambda:AddPermission`, `lambda:GetPolicy`,
`iam:PutRolePolicy`, and `iam:GetRolePolicy` for the sweep provisioning.

## Commit A — expand, compatible worker, scheduler, gate closed

Contents: `0033`, expand `schema.ts` + generated snapshot/journal, new webapp
server/API/UI code, compatible worker plus `glue_delivery`/sweep handling
(including `glue.poll` and `{kind:"glue.sweep"}`), SimDPS image, scheduler
wiring, alarms, and the two-commit rollout documentation.

1. **Apply 0033.** Let the normal deploy `migrate-db` job run
   `npx tsx scripts/migrate.ts`; 0034 is not in this commit, so only 0033 is
   pending. Do not run 0034 manually to “finish” the schema.
2. **Deploy the compatible worker.** The worker must accept the old
   `take_mode` column (ignoring it), write `version_number`, and understand
   `generate`, `poll`, `staging`, v2/v3 salvage, a missing `remote_id`, and the
   direct `{kind:"glue.sweep"}` event. Confirm the Glue Lambda image and mapping
   are updated before the webapp is promoted.
3. **Provision the scheduler once the compatible worker is live:**
   `delivery/render-worker/deploy/aws-up-glue.sh`. It creates/updates
   `sow-glue-sweep` (`rate(1 minute)`, input `{"kind":"glue.sweep"}`), adds the
   least-privilege rule invoke permission, and adds the inline queue policy with
   only `sqs:SendMessage`/`sqs:GetQueueUrl`. Until this runs, due rows are only
   recovered by an explicit/manual delivery. Failure to send leaves the row due
   for the next sweep.
4. **Deploy the webapp with `SOW_GLUE_VERSION_UI_ENABLED=0`.** The gate
   keeps the version controls, list and dashboard counts, and notification
   bell hidden and stops their browser polling. During the expansion window,
   the editor temporarily has no generation controls. Existing selections
   remain available to render and the old status, recovery and SSE endpoints
   remain readable. For staging API checks, set
   `SOW_GLUE_STANDARD_ENABLED=1` once the Lambda and GPU providers are ready.
   This flag and `SOW_GLUE_SQS_QUEUE_URL` are sufficient for Standard on the
   webapp. Modal and RunPod credentials belong on the worker.
5. **Run the observability script** after the rule exists:
   `delivery/render-worker/deploy/glue-observability.sh`. Verify
   `sow-glue-sweep-failed`, `sow-glue-job-stalled`,
   `sow-glue-provider-fallback`, `sow-glue-job-recovered`, and the `SOW/Glue`
   metric filters exist.
6. **Staging verification with the UI gate closed:** start a Standard job and
   confirm Lambda returns after submission rather than sleeping; the next
   minute's sweep polls the same Modal call id. Disable the sweep and confirm
   the due row is recovered when re-enabled without another provider
   submission. Force an initial SQS send failure and confirm the row stays due.
   Exercise a job queued beyond 900 seconds. Reconcile provider logs so one job
   has at most one Modal and one RunPod submission. Verify Fast refusal ends the
   job free and never submits Modal/RunPod.

Do not lift the version UI in Commit A. The old one-active unique index makes an
old-server create return its existing active-job error until 0034 removes it.

## Drain between A and B

Before Commit B:

- Stop old webapp instances/server bundles. Confirm no pre-Commit-A bundle is
  still creating jobs; old bundles that send removed create fields get a free
  `GLUE_INVALID_REQUEST`, and no in-flight v2/v3 job is resubmitted.
- Keep the compatible worker image and both GPU endpoints available for v2/v3
  salvage. Do not retire provider credentials or the temporary prefix.
- Verify no active/queued row is in a pre-async delivery shape that only the old
  worker understands. Due rows may be waiting for the next sweep; a delayed or
  duplicate delivery must be a no-op.
- Let Commit A's migration and worker soak while scheduler alarms are quiet.
  Confirm the sweep is enabled and sending only `generate`/`poll`/`staging`
  for the correct row states.
- Freeze paid provider work during the Commit B migration window if a failed
  0034 would otherwise leave new requests half-deployed.

## Commit B — contract, final cleanup, UI enablement

Contents: `0034`, contract `schema.ts` + generated snapshot/journal, final
legacy cleanup, and removal of the one-active index. This is when the version UI
may reach users.

1. **Apply 0034 through the normal migration job.** It backfills any null
   versions from the expansion window, asserts none remain, sets `NOT NULL`,
   drops `uq_glue_jobs_active_per_user` and `take_mode`. If the assertion fails,
   stop: do not force `NOT NULL` or drop the index. Repair the null versions
   under the user/target lock and re-run.
2. **Deploy the final worker/webapp.** The webapp may now write only the new
   contract; the worker no longer reads `take_mode`.
3. **Verify the one-active index is gone** and that concurrent creates at one
   target are capped at three active/ready versions, not one active job:
   `\d glue_jobs` / `SELECT indexname FROM pg_indexes WHERE tablename =
   'glue_jobs' AND indexname = 'uq_glue_jobs_active_per_user';` must return no
   row.
4. **Enable the version UI for users** with
   `SOW_GLUE_VERSION_UI_ENABLED=1` on the webapp deployment. Set
   `SOW_GLUE_STANDARD_ENABLED=1` after verifying the providers. Enable
   `SOW_SONGSET_BOUNDARIES_ENABLED=1` to expose the Intro and Outro controls.
5. **Run the manual UX and real-stack checks** from the spec: two Standard
   versions at different lengths, 390 CSS-pixel mobile, no auto-selection,
   leave/reopen, notification open, audition without PATCH, `Use`, delete
   blocked while in use, `Turn off`, and a known ElevenLabs-ineligible input
   disabling only Fast.
6. **Verify render data-loss protection:** create a render with version A,
   assert its snapshot is `renders/{renderJobId}/glue/A.wav`, `Use` B, delete A
   before the worker runs, and confirm the render completes from its frozen
   checksum. Deleting render artifacts must remove its `glue/` prefix without
   affecting B.

After Commit B, `take_mode`, `uq_glue_jobs_active_per_user`, and the legacy
UI controls are gone. `expected_from_updated_at`, `expected_to_updated_at`, and
`boundary_revision` remain for compatibility and are not safe to drop in this
revision.

## Rollback

- **During Commit A, before 0034:** rolling back the webapp/worker is safe;
  0033 is additive and the old worker still writes `take_mode`. Keep the sweep
  rule disabled (`aws events disable-rule --name sow-glue-sweep`) if the new
  worker is rolled back, so the old handler does not receive sweep events.
  Do not drop 0033 columns to force a rollback.
- **After 0034:** rollback to pre-Commit-A code is not supported because
  `take_mode` is dropped and the one-active index is gone. Stop, fix forward, or
  restore a database backup plus the matching old image. Never re-create
  `take_mode` with a different value than the old worker expects.
- **Provider incident:** keep the compatible worker and both endpoints for
  v2/v3 salvage; set the legacy selector only for draining old contexts. New
  jobs keep their chosen mode. See the runbook's legacy section.
- **Scheduler incident:** disable the rule, then recover due rows manually with
  `poll`/`staging` (or free `Finish`/redispatch). Do not recreate jobs or
  reservations. Re-enable and verify one sweep recovers the backlog in ≤100-row
  batches.

## Deploy sequencing

Deploy the two commits separately. On `main`, the workflow applies the
migrations from the pushed commit, updates the workers when their source
changes, and then triggers Vercel. Complete the checks and drain for Commit A
before merging or pushing Commit B to `main`.

## Narrow verification commands

```bash
# Worker deploy script and runbook assertions (source-only; no AWS calls)
(cd delivery/render-worker && uv run --extra dev pytest tests/test_deploy_glue.py -v)

# Shell/JSON syntax for the provisioning scripts
bash -n delivery/render-worker/deploy/aws-up-glue.sh
bash -n delivery/render-worker/deploy/glue-observability.sh

# Modal entrypoint compiles with the new execution budget
python3 -m py_compile delivery/simdps-worker/modal_app.py

# Postgres concurrency smoke (webapp slice)
(cd delivery/webapp && npx vitest --config vitest.postgres-smoke.config.ts)
```

Real-stack verification (staging only): disable/re-enable the sweep, force an
initial SQS send failure, crash a poll after claim, simulate a transient R2
failure, exhaust RunPod, trigger a Fast copyright refusal, and confirm each
produces the specified free/quota/notification state and an alarm. Verify the
R2 temporary-prefix lifecycle and the Vercel copy/delete permissions directly.
