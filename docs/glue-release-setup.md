# Standard Glue release workflow setup

Operator guide for taking the production account from "workflow committed, nothing configured"
to a seeded, auto-reconciling Standard Glue target.

The production Lambda (`sow-glue-worker-standard`), queue (`sow-glue-jobs`) and sweep rule
(`sow-glue-sweep`) already exist; seed binds them to a `live` alias. Do **not** run
`delivery/render-worker/deploy/aws-up-glue.sh` for production — it refuses with
`Use release-standard-glue to bind, deploy, or recover the production function.` and only exists
for staging.

Background: [glue-deployment.md](glue-deployment.md), [glue-operator-runbook.md](glue-operator-runbook.md).

## 0. Prerequisites

- Owner-level `psql` DSN for the production Neon branch (direct, unpooled endpoint).
- `aws` CLI profile holding the coordinator permissions in [§5](#5-aws-coordinator-credentials).
- `gh` authenticated to `mhuang74/stream_of_worship`.
- `modal` CLI authenticated to environment `glue-production`.

## 1. Confirm the migration

```bash
sha256sum delivery/webapp/drizzle/0035_standard_glue_releases.sql
psql "$OWNER_DSN" -c "SELECT hash FROM drizzle.__drizzle_migrations ORDER BY created_at DESC LIMIT 1;"
```

The printed hash must equal `sha256sum` of the file, and the workflow only runs from
`refs/heads/main`, so `main` must already carry migration 0035 (`Journal.migrated()` requires the
sha256 of every drizzle entry with `idx >= 35`). If it does not, stop and deploy `main` first.

## 2. Create and verify `sow_glue_release`

Connect as the database owner and run:

```sql
\set ON_ERROR_STOP on
BEGIN;
CREATE ROLE sow_glue_release LOGIN NOINHERIT NOCREATEDB NOCREATEROLE;
SELECT format('GRANT CONNECT ON DATABASE %I TO sow_glue_release', current_database()) \gexec
GRANT USAGE ON SCHEMA public, drizzle TO sow_glue_release;
GRANT SELECT (active, mode) ON public.glue_jobs TO sow_glue_release;
GRANT SELECT, UPDATE (closed, verified, pending_release_id)
ON public.glue_standard_admission TO sow_glue_release;
GRANT SELECT,
      INSERT (candidate, previous, fingerprint, status),
      UPDATE (candidate, status, intents, finished_at)
ON public.glue_standard_releases TO sow_glue_release;
GRANT SELECT (hash) ON drizzle.__drizzle_migrations TO sow_glue_release;
COMMIT;
\password sow_glue_release
```

`CREATE ROLE` is not idempotent — skip that one line if the role already exists. Reuse the
password already recorded for the role: `\password sow_glue_release` (or `ALTER ROLE … PASSWORD`)
*rotates* it, which invalidates any `database_url` already built from the previous one.

The grants cover every statement the coordinator issues: table-level `SELECT` covers
`SELECT *` from `glue_standard_admission`, `RETURNING id`, and the `fingerprint`/`status`
predicates; the column `UPDATE` list covers the gate, phase and `intents` writes in
`delivery/render-worker/deploy/standard_glue_release.py`.

Verify immediately, before storing the secret:

```bash
python3 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$PASSWORD"
psql 'postgresql://sow_glue_release:<URL-ENCODED-PASSWORD>@<DIRECT_HOST>/<DB>?sslmode=require' \
  -c 'SELECT * FROM glue_standard_admission;'
```

The `glue_standard_admission` read must return the singleton row (`id = 1`). Also confirm the role
cannot write catalog tables (`can_write` must be `false` for `public.songs`, `public.recordings`).

`<DIRECT_HOST>` is the Lambda's `SOW_DATABASE_URL` host with `-pooler` removed; database name and
port must match it. Print the host without leaking the DSN:

```bash
aws lambda get-function-configuration --function-name sow-glue-worker-standard \
  --query 'Environment.Variables.SOW_DATABASE_URL' --output text \
  | python3 -c 'import sys,urllib.parse as u; p=u.urlsplit(sys.stdin.read().strip()); print(p.hostname, p.port, p.path)'
```

Two failure modes to know:

- A `-pooler` host is rejected by `target_settings()` with
  `The release journal advisory lock requires a direct database connection`.
- The webapp/Lambda role (not this one) executes the `glue_standard_admission` trigger
  (`delivery/webapp/drizzle/0035_standard_glue_releases.sql`), which runs
  `SELECT closed … FOR SHARE`. If the app runs as a non-owner role without
  `SELECT ON glue_standard_admission`, every Standard insert raises `permission denied`. Check
  `SELECT current_user;` from the app's DSN and grant table `SELECT` if it is not the owner.

## 3. Align the production Lambda environment

`desired_config()` requires `MODAL_ENVIRONMENT` to equal `SOW_GLUE_MODAL_ENVIRONMENT` and the
configured `modal_environment`. A Lambda created by the legacy deploy path carries only
`SOW_GLUE_MODAL_ENVIRONMENT`, and seed then dies inside `desired_config()` with
`KeyError: 'MODAL_ENVIRONMENT'` before journaling anything.

This is a setup stop, not a live outage: `glue_modal.resolve_environment()` falls back to
`SOW_GLUE_MODAL_ENVIRONMENT` when `MODAL_ENVIRONMENT` is absent, so the worker keeps spawning into
`glue-production`; only the coordinator's equality check needs the variable present.
`lambda_overrides` cannot supply it — `PROVIDER_ENV` does not include the name.

Add the missing variable **preserving every existing one** — `update-function-configuration`
replaces the whole map:

```bash
umask 077
aws lambda get-function-configuration --function-name sow-glue-worker-standard \
  --query 'Environment.Variables' --output json > glue-lambda-vars.json
python3 - <<'PY'
import json, pathlib
variables = json.loads(pathlib.Path("glue-lambda-vars.json").read_text())
variables["MODAL_ENVIRONMENT"] = variables["SOW_GLUE_MODAL_ENVIRONMENT"]
pathlib.Path("glue-lambda-input.json").write_text(json.dumps({
    "FunctionName": "sow-glue-worker-standard",
    "Environment": {"Variables": variables},
}))
PY
aws lambda update-function-configuration --cli-input-json file://glue-lambda-input.json
aws lambda wait function-updated --function-name sow-glue-worker-standard
shred -u glue-lambda-vars.json glue-lambda-input.json
```

The coordinator's `lambda:UpdateFunctionConfiguration` grant covers this, so it can also be done
with the credentials from [§5](#5-aws-coordinator-credentials).

Verify:

```bash
aws lambda get-function-configuration --function-name sow-glue-worker-standard \
  --query '{Timeout:Timeout,Memory:MemorySize,Ephemeral:EphemeralStorage.Size,
            Modal:Environment.Variables.MODAL_ENVIRONMENT,
            GlueModal:Environment.Variables.SOW_GLUE_MODAL_ENVIRONMENT}' --output json
```

`Timeout` must be `900`, `MemorySize` `3008`, `EphemeralStorage.Size` `2048`, and the two Modal
values equal. This only rewrites `$LATEST` configuration; seed publishes the immutable version
afterwards.

## 4. Store `GLUE_PRODUCTION_CONFIG`

Create `glue-production.json` **outside the repo**:

```json
{
  "lambda": "sow-glue-worker-standard",
  "sweep": "sow-glue-sweep",
  "queue_url": "https://sqs.us-west-2.amazonaws.com/762288208920/sow-glue-jobs",
  "database_url": "postgresql://sow_glue_release:PERCENT_ENCODED_PASSWORD@DIRECT_HOST/DATABASE?sslmode=require",
  "modal_environment": "glue-production",
  "modal_registry_secret": "",
  "modal_token_id": "SERVICE_USER_TOKEN_ID",
  "modal_token_secret": "SERVICE_USER_TOKEN_SECRET",
  "runpod_endpoint": "ry7hkdvvq7cvj7",
  "runpod_deploy_key": "RUNPOD_DEPLOY_KEY",
  "runpod_runtime_key": "RUNPOD_RUNTIME_KEY",
  "aws_credentials": {
    "aws_access_key_id": "COORDINATOR_ACCESS_KEY_ID",
    "aws_secret_access_key": "COORDINATOR_SECRET_ACCESS_KEY"
  },
  "alert_topic": "arn:aws:sns:us-west-2:762288208920:sow-glue-alarms",
  "lambda_overrides": {}
}
```

```bash
umask 077
gh secret set GLUE_PRODUCTION_CONFIG --env glue-release-production < glue-production.json
shred -u glue-production.json
```

Do **not** set `GLUE_STAGING_CONFIG` while staging is absent. The repository already carries
`GLUE_UNSTAGED_RELEASES=true`, which is what allows promotion without staging verification;
promoted release rows record `"staging": {"verified": false, "reason": "not-configured"}`.

## 5. AWS coordinator credentials

Create a dedicated IAM user (access key pair) — do **not** reuse
`SOW_AWS_ACCESS_KEY_ID`/`SOW_AWS_SECRET_ACCESS_KEY`. The coordinator takes `aws_credentials` from
the config JSON, and the release identity must stay separate from the legacy render-deploy
identity. Attach only:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow",
     "Action": ["lambda:GetFunction", "lambda:GetFunctionConfiguration",
                "lambda:ListVersionsByFunction", "lambda:GetAlias", "lambda:CreateAlias",
                "lambda:UpdateAlias", "lambda:UpdateFunctionCode",
                "lambda:UpdateFunctionConfiguration", "lambda:PublishVersion",
                "lambda:AddPermission", "lambda:GetPolicy", "lambda:InvokeFunction"],
     "Resource": ["arn:aws:lambda:us-west-2:762288208920:function:sow-glue-worker-standard",
                  "arn:aws:lambda:us-west-2:762288208920:function:sow-glue-worker-standard:*"]},
    {"Effect": "Allow",
     "Action": ["lambda:ListEventSourceMappings", "lambda:GetEventSourceMapping",
                "lambda:UpdateEventSourceMapping"],
     "Resource": "*"},
    {"Effect": "Allow", "Action": ["sqs:GetQueueUrl", "sqs:GetQueueAttributes"],
     "Resource": "arn:aws:sqs:us-west-2:762288208920:sow-glue-jobs"},
    {"Effect": "Allow",
     "Action": ["events:DescribeRule", "events:ListTargetsByRule", "events:PutTargets"],
     "Resource": "arn:aws:events:us-west-2:762288208920:rule/sow-glue-sweep"},
    {"Effect": "Allow", "Action": ["sns:Publish"],
     "Resource": "arn:aws:sns:us-west-2:762288208920:sow-glue-alarms"}
  ]
}
```

The three event-source-mapping calls authorize against `*`, not against the function ARNs or the
mapping ARN, which is why they sit in their own statement. Everything else stays scoped to the one
function, queue, rule and topic.

IAM changes can take several minutes to reach the Lambda service: a freshly attached grant may
still deny, and a removed one may still allow. Re-probe with one live read before dispatching
`seed` rather than editing the policy again.

`events:PutRule`, `iam:PutRolePolicy` and `events:TagResource` from the older
[glue-deployment.md](glue-deployment.md) precondition list are **not** used by the coordinator —
the rule, alias permission and queue policy already exist. Do not add them.
`lambda:InvokeFunction` is only exercised by staging `verify_staging`; keep it for a future
staging target. `sns:Publish` covers failure alerts.

## 6. Modal and RunPod credentials

- **Modal:** create a service-user token pair scoped to environment `glue-production` with rights
  to read app history, deploy `sow-glue-simdps` and spawn/inspect `GlueSampler`. Store as
  `modal_token_id` / `modal_token_secret`. `modal app rollback` needs a plan that supports app
  rollbacks; without it `ModalTarget.restore()` cannot run and recovery stops with a
  `ReleaseError` naming that limit. Set `modal_registry_secret` to `""` — the GHCR
  package is public, the `glue-production` environment has no GHCR registry secret, and
  `ModalTarget.deploy()` passes the empty override through to
  `Image.from_registry(..., secret=None)`.
- **RunPod:** `runpod_deploy_key` (GET/PATCH `https://api.runpod.io/v2/serverless/ry7hkdvvq7cvj7`
  and `/workers`) and `runpod_runtime_key` (GET
  `https://api.runpod.ai/v2/ry7hkdvvq7cvj7/health`, job submit). The endpoint id `ry7hkdvvq7cvj7`
  is fixed.

## 7. Build `GLUE_RELEASE_SEED`

Every revision must be a full 40-char commit that is an ancestor of `main`. Recompute them:

```bash
git fetch origin main
git rev-parse origin/main
git log -1 --format=%H -- \
  delivery/render-worker/{Dockerfile,.dockerignore,requirements.txt,fonts,scripts/download-ffmpeg.sh,src}
git log -1 --format=%H -- delivery/simdps-worker \
  ':!delivery/simdps-worker/modal_app.py' \
  delivery/render-worker/src/sow_render_worker/simdps_audio.py
git log -1 --format=%H -- delivery/simdps-worker/modal_app.py
```

The first two are `lambda_source` (render) and `gpu_source` (simdps) respectively; the third is
`modal_source`.

Because no `live` alias exists yet, use `"$LATEST"`: the coordinator publishes an immutable
version of the code and configuration already serving unqualified traffic.

Confirm the Modal and RunPod values still match the live deployments:

```bash
modal app history --json --env glue-production sow-glue-simdps | jq -r '.[0].version'
modal secret list --env glue-production | grep sow-glue-simdps-r2
```

```bash
uv run --project delivery/render-worker --python 3.13 --no-dev python - <<'PY'
import modal
cls = modal.Cls.from_name("sow-glue-simdps", "GlueSampler", environment_name="glue-production")
print(cls().sample.info().image_info.image_id)
PY
```

```bash
curl -fsS -H "Authorization: Bearer $RUNPOD_DEPLOY_KEY" \
  "https://api.runpod.io/v2/serverless/ry7hkdvvq7cvj7" | jq -r .image
```

`runpod_deploy_key` (manage endpoint) and `runpod_runtime_key` (run endpoint) may be the same
endpoint API key — one key authorized the `/v2/serverless/<id>` read and the `/v2/<id>/runsync`
call in this deployment. Verify both before assuming it: a key scoped to runs only fails the read
with 401.

Seed JSON:

```json
{
  "checkout": "<git rev-parse origin/main>",
  "lambda_source": "<lambda revision>",
  "lambda_version": "$LATEST",
  "modal_source": "<modal revision>",
  "modal_version": "<modal app history version>",
  "modal_image_id": "<GlueSampler image id>",
  "gpu_source": "<gpu revision>",
  "gpu_image": "<RunPod endpoint image>"
}
```

`GLUE_RELEASE_SEED` must be a **variable** — the workflow reads `vars.GLUE_RELEASE_SEED`; a secret
of that name resolves to empty and fails with `KeyError`.

```bash
gh variable set GLUE_RELEASE_SEED --env glue-release-production < seed-production.json
```

### What `seed` asserts before it writes

`seed` inspects the live target and refuses to journal a candidate unless all of this holds
(`LambdaTarget.desired_config()`, `LambdaTarget.bindings()`, `validate_seed_bindings()`):

- Lambda: `Timeout` 900, `MemorySize` 3008, `EphemeralStorage.Size` 2048, no
  `CapacityProviderConfig`, `SOW_GLUE_SQS_QUEUE_URL` equal to `queue_url`,
  `MODAL_ENVIRONMENT` = `SOW_GLUE_MODAL_ENVIRONMENT` = `modal_environment`,
  `RUNPOD_ENDPOINT_ID` equal to `runpod_endpoint`, and a database identity (host without
  `-pooler`, port, path) equal to `database_url`'s.
- Queue: `VisibilityTimeout` ≥ 5400, and exactly one event source mapping for the queue with
  `BatchSize` 1, `ScalingConfig.MaximumConcurrency` 2 and
  `FunctionResponseTypes == ["ReportBatchItemFailures"]`.
- Sweep: rule `ENABLED` on `rate(1 minute)` with exactly one target whose `Id` is `glue-sweep`
  and whose input is `{"kind":"glue.sweep"}`.
- Bindings: the mapping and the sweep target point at the unqualified function or at `…:live`; an
  unqualified binding must match `$LATEST`'s image and configuration exactly.

Check these with the coordinator credentials before dispatching — any mismatch fails before a
provider is touched.

## 8. Run the seed

```bash
gh workflow run release-standard-glue.yml --ref main -f target=PRODUCTION -f action=seed
gh run list --workflow=release-standard-glue.yml --limit 1
```

Expected: the run succeeds; `sow-glue-worker-standard:live` exists; the sweep target and SQS
mapping now point at `…:live`; `glue_standard_admission.verified` is non-null. Verify:

```bash
aws lambda get-alias --function-name sow-glue-worker-standard --name live --query FunctionVersion --output text
aws lambda list-event-source-mappings --event-source-arn "$(aws sqs get-queue-attributes \
  --queue-url https://sqs.us-west-2.amazonaws.com/762288208920/sow-glue-jobs \
  --attribute-names QueueArn --query Attributes.QueueArn --output text)" \
  --query 'EventSourceMappings[].[FunctionArn,State]' --output text
aws events list-targets-by-rule --rule sow-glue-sweep --query 'Targets[].[Arn,Input]' --output text
psql "$RELEASE_DSN" -c 'SELECT id, closed, verified IS NOT NULL AS verified, pending_release_id FROM glue_standard_admission;'
```

Failure semantics:

- A failure **before** the candidate is journaled (bad revision, revision not an ancestor of
  `main`, provider mismatch, unqualified Lambda drift) is fixed by editing `GLUE_RELEASE_SEED` and
  re-dispatching.
- A failure **inside** `finish_seed` (after the candidate row is journaled) resumes from the
  stored candidate on the next run, so editing the seed then has no effect. Fix the underlying
  condition and re-dispatch, or abandon the seed as described below.
- Re-running `seed` after success is a silent no-op: `main()` calls `coordinator.seed` only while
  `verified` is null, so nothing is written and no error is raised. Leave the target alone.

If a seed must be abandoned, reopen the gate as database owner: mark the `pending_release_id` row
`failed`, clear `pending_release_id`, set `closed = false` (same block as
[glue-deployment.md](glue-deployment.md)).

## 9. Enable automatic reconciliation

```bash
gh variable set GLUE_STANDARD_RELEASE_ENABLED --body true
gh workflow run release-standard-glue.yml --ref main -f target=PRODUCTION -f action=recovery-only
```

While the flag is absent or false the 15-minute schedule still runs `recovery-only`, which only
re-verifies the recorded baseline; a drift it cannot explain closes admission again.

After enabling, a reconcile redeploys Modal only when the Modal source commit or the GPU image
digest differs from the verified baseline; otherwise it drains, smokes and re-verifies. The Modal
release identity is the deployment `--tag` — a checksum of the Modal source, the GPU image and the
600 s startup timeout. Do not compare `modal app history`'s `version`, the sampler's `image_id`, or
the `GlueSampler.sample` handle's `startup_timeout`: Modal assigns a new version and image id on
every deploy, and the method handle reports `startup_timeout=0` whatever the class deploys with.

`ModalTarget.restore()` shells out to `modal app rollback`, which needs a Modal plan that supports
app rollbacks. On a plan without them a failed promotion stops with
`Modal rollback to <version> is unavailable` and leaves admission closed — redeploy the previous
version with `modal deploy`, then confirm `recovery-only` before forwarding traffic again.

## 10. Post-setup checks

```bash
gh secret list --env glue-release-production     # GLUE_PRODUCTION_CONFIG only
gh variable list                                  # GLUE_STANDARD_RELEASE_ENABLED, GLUE_UNSTAGED_RELEASES
gh run list --workflow=release-standard-glue.yml --limit 5
```

Automatic promotion then runs on any `main` change under `delivery/render-worker/**` or
`delivery/simdps-worker/**`, and on the 15-minute schedule. Without staging,
`rehearse`/`rehearse-rollback` remain unusable.

If staging is provisioned later: create its role and `GLUE_STAGING_CONFIG`, seed
`-f target=STAGING`, then `gh variable delete GLUE_UNSTAGED_RELEASES`.

If the GHCR package is later made private, `modal_registry_secret` must become a real Modal secret
name and the coordinator's next Modal deploy must carry it; otherwise the image pull fails and
reconciliation rolls back.
