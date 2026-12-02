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
   `sow-admin audio stems audit --stem instrumental --songsets-only` exits 0.
   That scope is the deploy gate because only songs in a songset can reach the
   Glue path; the unscoped audit also covers catalog recordings no songset
   references. `--stem instrumental` is required: the bare audit defaults to
   `--stem all` and also fails on missing vocal stems, which the Glue path does
   not read. The Standard path requires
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

## Production Standard Glue database permissions

After applying [migration 0035](../delivery/webapp/drizzle/0035_standard_glue_releases.sql),
connect to the production Neon database in `psql` as the database owner. Create
the release coordinator login with SQL. Neon Console and API roles receive
administrative privileges by default. [Neon role management](https://neon.com/docs/manage/roles)

```sql
\set ON_ERROR_STOP on

BEGIN;

CREATE ROLE sow_glue_release
    LOGIN NOINHERIT NOCREATEDB NOCREATEROLE;

SELECT format(
    'GRANT CONNECT ON DATABASE %I TO sow_glue_release',
    current_database()
) \gexec

GRANT USAGE ON SCHEMA public, drizzle TO sow_glue_release;

GRANT SELECT (active, mode)
ON public.glue_jobs TO sow_glue_release;

GRANT SELECT, UPDATE (closed, verified, pending_release_id)
ON public.glue_standard_admission TO sow_glue_release;

GRANT SELECT,
      INSERT (candidate, previous, fingerprint, status),
      UPDATE (candidate, status, intents, finished_at)
ON public.glue_standard_releases TO sow_glue_release;

GRANT SELECT (hash)
ON drizzle.__drizzle_migrations TO sow_glue_release;

COMMIT;

\password sow_glue_release
```

Check the role's effective catalog permissions, including grants to `PUBLIC`.
Both rows should return `false` for `can_write`.

```sql
SELECT table_name,
       has_any_column_privilege(
           'sow_glue_release', table_name, 'INSERT, UPDATE'
       ) OR has_table_privilege(
           'sow_glue_release', table_name, 'DELETE, TRUNCATE'
       ) AS can_write
FROM (VALUES ('public.songs'), ('public.recordings')) AS catalog(table_name);
```

Set `database_url` in the `GLUE_PRODUCTION_CONFIG` JSON secret in the
`glue-release-production` GitHub environment to this role's direct, unpooled
connection string. Use a direct connection because the coordinator holds a
session-level advisory lock. Scope the environment to the `main` branch.
[Neon connection pooling](https://neon.com/docs/connect/connection-pooling)
· [GitHub deployment environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)

When staging is provisioned, use a separate credential and database branch for `GLUE_STAGING_CONFIG`.
The staging smoke test creates and removes synthetic catalog rows. The
`migrate-db` job uses its own `SOW_DATABASE_URL`. To keep catalog write access
outside GitHub Actions, use an application-scoped credential for automated
migrations and run catalog migrations with the catalog owner through an
operator-controlled path. Production application and worker credentials also
need catalog permissions scoped to their runtime queries.

## GitHub Standard Glue release setup

`Release Standard Glue` reads only the settings in this table. The
coordinator's AWS, Modal, RunPod, and Postgres credentials are fields inside the
target JSON. These workflows do not read `SOW_AWS_ACCESS_KEY_ID`,
`SOW_AWS_SECRET_ACCESS_KEY`, `RUNPOD_API_KEY`, `MODAL_TOKEN_ID`, or
`MODAL_TOKEN_SECRET` from repository secrets; do not add them for this
workflow.

|Name|Kind|Scope|When required|
|---|---|---|---|
|`GLUE_PRODUCTION_CONFIG`|secret|`glue-release-production` environment|seed, reconcile, recovery|
|`GLUE_STAGING_CONFIG`|secret|`glue-release-production` and `glue-release-staging` environments|only when isolated staging exists|
|`GLUE_RELEASE_SEED`|variable|the target's release environment|one-time `seed`|
|`GLUE_UNSTAGED_RELEASES`|variable|repository|`true` only while staging is absent|
|`GLUE_STANDARD_RELEASE_ENABLED`|variable|repository|`true` after every target is seeded|

`GLUE_RELEASE_SEED` must be a **variable**. The workflow reads
`vars.GLUE_RELEASE_SEED`; a secret of that name resolves to an empty string and
the seed fails with `KeyError`.

Both release environments must allow only `main`:

```bash
for env in glue-release-production glue-release-staging; do
  gh api --method PUT "repos/{owner}/{repo}/environments/$env"
  gh api --method PUT "repos/{owner}/{repo}/environments/$env" \
    -F 'deployment_branch_policy[protected_branches]=false' \
    -F 'deployment_branch_policy[custom_branch_policies]=true'
  gh api --method POST "repos/{owner}/{repo}/environments/$env/deployment-branch-policies" \
    -f name=main -f type=branch
done
```

The `POST` returns an error if the `main` policy already exists; that is safe
to ignore.

### 1. Create the release database logins

Connect to the production Neon branch as the database owner and run the SQL in
[Production Standard Glue database permissions](#production-standard-glue-database-permissions).
The coordinator logs in as `sow_glue_release`. Set its password with
`\password sow_glue_release` inside that `psql` session. If the role already
exists, skip its `CREATE ROLE` line; `CREATE ROLE` is not idempotent.

Use a direct, unpooled Neon endpoint for the coordinator:

```text
postgresql://sow_glue_release:PERCENT_ENCODED_PASSWORD@DIRECT_HOST/DATABASE?sslmode=require
```

- `DIRECT_HOST` is the branch host from **Connect** with connection pooling
  disabled. It must not contain `-pooler`; the coordinator rejects pooled
  hosts.
- Percent-encode the password:
  `python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$PASSWORD"`
- The direct connection is required because the coordinator holds a
  session-level advisory lock.
- The host, port, and database path must match the production Lambda's
  `SOW_DATABASE_URL` after `standard_glue_targets.database_identity` removes
  `-pooler` from that host. A different database name fails validation.
- `sslmode=require` is required by Neon.

When staging exists, create a **separate** login on the staging branch. Neon
roles are project-wide, so use a different role name and password:

```sql
\set ON_ERROR_STOP on

BEGIN;

CREATE ROLE sow_glue_release_staging
    LOGIN NOINHERIT NOCREATEDB NOCREATEROLE;

SELECT format(
    'GRANT CONNECT ON DATABASE %I TO sow_glue_release_staging',
    current_database()
) \gexec

GRANT USAGE ON SCHEMA public, drizzle TO sow_glue_release_staging;

-- The staging smoke creates and removes these disposable fixture rows.
GRANT SELECT, INSERT, UPDATE, DELETE ON
    public."user",
    public.songs,
    public.songsets,
    public.songset_items,
    public.recordings,
    public.glue_jobs,
    public.glue_paid_attempts,
    public.glue_takes
TO sow_glue_release_staging;

GRANT SELECT, UPDATE (closed, verified, pending_release_id)
ON public.glue_standard_admission TO sow_glue_release_staging;

GRANT SELECT,
      INSERT (candidate, previous, fingerprint, status),
      UPDATE (candidate, status, intents, finished_at)
ON public.glue_standard_releases TO sow_glue_release_staging;

GRANT SELECT (hash)
ON drizzle.__drizzle_migrations TO sow_glue_release_staging;

COMMIT;

\password sow_glue_release_staging
```

The staging `database_url` must point at the staging branch and share the
host/port/database identity of the staging Lambda's `SOW_DATABASE_URL`. The
staging Lambda must already have migration 0035 applied and access to the
staging R2 bucket. Identity columns need no separate sequence grant.

Verify both logins before creating GitHub secrets:

```bash
psql 'postgresql://sow_glue_release:...@.../...?sslmode=require' \
  -c 'SELECT * FROM glue_standard_admission;'
```

Expected: the singleton row. Both catalog rows must remain `can_write = false`:

```sql
SELECT table_name,
       has_any_column_privilege(
           'sow_glue_release', table_name, 'INSERT, UPDATE'
       ) OR has_table_privilege(
           'sow_glue_release', table_name, 'DELETE, TRUNCATE'
       ) AS can_write
FROM (VALUES ('public.songs'), ('public.recordings')) AS catalog(table_name);
```

### 2. Store the target JSON secrets

Create the JSON outside the repository with mode `0600`, and delete it after
uploading. The coordinator validates every required field before using any
credential.

Production (`glue-production.json`):

```json
{
  "lambda": "sow-glue-worker-standard",
  "sweep": "sow-glue-sweep",
  "queue_url": "https://sqs.us-west-2.amazonaws.com/762288208920/sow-glue-jobs",
  "database_url": "postgresql://sow_glue_release:PERCENT_ENCODED_PASSWORD@DIRECT_HOST/DATABASE?sslmode=require",
  "modal_environment": "glue-production",
  "modal_registry_secret": "GHCR_REGISTRY_SECRET_NAME",
  "modal_token_id": "MODAL_DEPLOY_TOKEN_ID",
  "modal_token_secret": "MODAL_DEPLOY_TOKEN_SECRET",
  "runpod_endpoint": "RUNPOD_ENDPOINT_ID",
  "runpod_deploy_key": "RUNPOD_DEPLOY_KEY",
  "runpod_runtime_key": "RUNPOD_RUNTIME_KEY",
  "aws_credentials": {
    "aws_access_key_id": "COORDINATOR_ACCESS_KEY_ID",
    "aws_secret_access_key": "COORDINATOR_SECRET_ACCESS_KEY"
  },
  "alert_topic": "arn:aws:sns:us-west-2:762288208920:ALERT_TOPIC",
  "lambda_overrides": {}
}
```

Staging (`glue-staging.json`) uses the names passed to
`delivery/render-worker/deploy/aws-up-glue.sh`. The coordinator only requires
that every name differs from production and that `modal_environment` is
neither `glue-production` nor `main`:

```json
{
  "lambda": "sow-glue-worker-standard-staging",
  "sweep": "sow-glue-sweep-staging",
  "queue_url": "https://sqs.us-west-2.amazonaws.com/762288208920/sow-glue-jobs-staging",
  "database_url": "postgresql://sow_glue_release_staging:PERCENT_ENCODED_PASSWORD@STAGING_DIRECT_HOST/DATABASE?sslmode=require",
  "modal_environment": "glue-staging",
  "modal_registry_secret": "GHCR_REGISTRY_SECRET_NAME",
  "modal_token_id": "STAGING_MODAL_DEPLOY_TOKEN_ID",
  "modal_token_secret": "STAGING_MODAL_DEPLOY_TOKEN_SECRET",
  "runpod_endpoint": "STAGING_RUNPOD_ENDPOINT_ID",
  "runpod_deploy_key": "STAGING_RUNPOD_DEPLOY_KEY",
  "runpod_runtime_key": "STAGING_RUNPOD_RUNTIME_KEY",
  "aws_credentials": {
    "aws_access_key_id": "STAGING_COORDINATOR_ACCESS_KEY_ID",
    "aws_secret_access_key": "STAGING_COORDINATOR_SECRET_ACCESS_KEY"
  },
  "lambda_overrides": {}
}
```

Omit `alert_topic` for staging if no SNS topic exists; staging failures then do
not publish. Production requires a non-empty `alert_topic`, the exact Lambda
name `sow-glue-worker-standard`, the exact sweep name `sow-glue-sweep`, a queue
whose basename is `sow-glue-jobs`, and Modal environment `glue-production`.

Store the secrets from the repository root:

```bash
umask 077
gh secret set GLUE_PRODUCTION_CONFIG --env glue-release-production < glue-production.json
gh secret set GLUE_STAGING_CONFIG --env glue-release-production < glue-staging.json
gh secret set GLUE_STAGING_CONFIG --env glue-release-staging < glue-staging.json
```

The second and third commands are only for the staged path. With no staging,
leave `GLUE_UNSTAGED_RELEASES=true` as a repository variable and do not create
`GLUE_STAGING_CONFIG`.

### 3. Seed each target

Seeding records the currently deployed Lambda, Modal, and RunPod components as
the verified baseline. Fill `GLUE_RELEASE_SEED` with full 40-character commits
that are ancestors of `main`:

```json
{
  "checkout": "FULL_MAIN_COMMIT",
  "lambda_source": "LAST_RENDER_WORKER_SOURCE_COMMIT",
  "lambda_version": "PUBLISHED_LAMBDA_VERSION_OR_$LATEST",
  "modal_source": "LAST_MODAL_APP_SOURCE_COMMIT",
  "modal_version": "MODAL_APP_VERSION",
  "modal_image_id": "im-DEPLOYED_MODAL_IMAGE_ID",
  "gpu_source": "LAST_SIMDPS_IMAGE_SOURCE_COMMIT",
  "gpu_image": "ghcr.io/mhuang74/stream_of_worship-simdps-worker@sha256:DIGEST"
}
```

Read the revisions and deployed identities:

```bash
git rev-parse main
git log -1 --format=%H -- \
  delivery/render-worker/{Dockerfile,.dockerignore,requirements.txt,fonts,scripts/download-ffmpeg.sh,src}
git log -1 --format=%H -- delivery/simdps-worker \
  ':!delivery/simdps-worker/modal_app.py' \
  delivery/render-worker/src/sow_render_worker/simdps_audio.py
git log -1 --format=%H -- delivery/simdps-worker/modal_app.py

aws lambda get-alias --function-name sow-glue-worker-standard --name live \
  --query FunctionVersion --output text
# If the alias does not exist yet, use "$LATEST".

modal app history --json --env glue-production sow-glue-simdps | jq -r '.[0].version'

MODAL_TOKEN_ID="$MODAL_DEPLOY_TOKEN_ID" \
MODAL_TOKEN_SECRET="$MODAL_DEPLOY_TOKEN_SECRET" \
uv run --project delivery/render-worker --python 3.13 --no-dev python - <<'PY'
import modal

sampler = modal.Cls.from_name(
    "sow-glue-simdps", "GlueSampler", environment_name="glue-production"
)().sample
print(sampler.info().image_info.image_id)
PY

curl -fsS -H "Authorization: Bearer $RUNPOD_DEPLOY_KEY" \
  "https://api.runpod.io/v2/serverless/$RUNPOD_ENDPOINT" | jq -r .image
```

Store the seed per environment, then dispatch the seed action:

```bash
gh variable set GLUE_RELEASE_SEED --env glue-release-production < seed-production.json
gh variable set GLUE_RELEASE_SEED --env glue-release-staging < seed-staging.json

gh workflow run release-standard-glue.yml --ref main \
  -f target=PRODUCTION -f action=seed
gh run list --workflow=release-standard-glue.yml --limit 1
```

For staging, use `-f target=STAGING`. Expected result: the run succeeds,
`glue_standard_admission.verified` is non-null, and
`sow-glue-worker-standard:live` exists. The action re-attests only while
`verified` is null; once it is non-null, re-running `seed` is a silent no-op —
it writes nothing and reports no error.

How a failed seed recovers depends on when it failed:

- Before the candidate is journaled — `Invalid seed source revision`, the
  `git merge-base` ancestor check, or a Modal/RunPod/Lambda mismatch — nothing
  was written. Edit `GLUE_RELEASE_SEED` and dispatch `seed` again.
- Inside `finish_seed` (`seed_bindings`, `verify`, or a provider smoke) the
  baseline is already stored in `glue_standard_releases` with admission closed.
  Every later dispatch first runs `recover`, which resumes `finish_seed` from
  that stored candidate; `GLUE_RELEASE_SEED` is not re-read, so editing it has
  no effect. This is intended for a lost publish response or a transient
  provider failure, not for revising the baseline.

To abandon a bad pending seed, connect as the database owner and reopen the
gate. Nothing promotes while `verified` is null: `reconcile` stops with `Seed
and verify the current Standard Glue release first`.

```sql
BEGIN;
UPDATE glue_standard_releases
SET status = 'failed', finished_at = now()
WHERE id = (SELECT pending_release_id FROM glue_standard_admission
            WHERE id = 1 AND pending_release_id IS NOT NULL);
UPDATE glue_standard_admission
SET pending_release_id = NULL, closed = false
WHERE id = 1;
COMMIT;
```

### 4. Enable automatic reconciliation

After every target is seeded:

```bash
gh variable set GLUE_STANDARD_RELEASE_ENABLED --body true
```

If staging is provisioned, remove the unstaged fallback:

```bash
gh variable delete GLUE_UNSTAGED_RELEASES
```

While `GLUE_STANDARD_RELEASE_ENABLED` is unset or `false`, the 15-minute
schedule still runs `recovery-only`; it does not build or promote images.
Manual production `reconcile` also stays in recovery-only mode.

A reconcile redeploys Modal only when its source commit or the GPU image digest changed. The
verified Modal identity is the deployment tag (checksum of Modal source, GPU image and the 600 s
startup timeout); `modal app history` versions, sampler image ids and the method handle's
`startup_timeout` are not compared because they change on every deploy or are not reported.
`ModalTarget.restore()` needs a Modal plan with app rollbacks; without one, a failed promotion
stops with `Modal rollback to <version> is unavailable` and keeps admission closed.

### 5. Verify the wiring

```bash
gh secret list --env glue-release-production
gh secret list --env glue-release-staging
gh variable list --env glue-release-production
gh variable list --env glue-release-staging
gh variable list

gh workflow run release-standard-glue.yml --ref main \
  -f target=PRODUCTION -f action=recovery-only
```

Expected: `recovery-only` succeeds using the production JSON and direct DSN.
`GLUE_PRODUCTION_CONFIG is required` means the secret is missing from
`glue-release-production`. `The release journal advisory lock requires a direct
database connection` means `database_url` contains `-pooler`. The automatic
15-minute path prints `Standard Glue release credentials are not provisioned`
and exits successfully while the secret is absent.
