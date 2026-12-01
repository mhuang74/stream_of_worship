# Modal auto-deploy on merge to main

## Context

Two deployment gaps exist today:

1. `ops/analysis-service/modal_apps/*_app.py` (`sow-stems`, `sow-analyzer`, `sow-downbeats`, `sow-whisper`, `sow-forced-aligner`) are deployed only by an operator running `modal deploy` by hand. `.github/workflows/deploy.yml` never touches Modal.
2. `delivery/simdps-worker/modal_app.py` (`sow-glue-simdps`) is deployed by hand to Modal env `glue-production` from a digest published by `.github/workflows/build-simdps-worker.yml`. That workflow already builds/pushes the image and prints the digest, but stops at the registry.

Goal: push-to-main deploys the changed analysis Modal app(s), and a published SimDPS image is promoted to Modal `glue-production` automatically. RunPod digest promotion stays manual (no RunPod write API in scope). No Python/Kotlin/TypeScript source changes.

Reuse the change-detection pattern already in `.github/workflows/deploy.yml` (`github.event.before` vs `github.sha`, all-zero `before` = deploy everything). Do **not** add Modal paths to `deploy.yml`: that would couple Modal deploys to the DB-migration/Vercel pipeline.

## Approach

The two workflows are independent; implement Step 1 and Step 2 in either order.

### Step 1 — New workflow `.github/workflows/deploy-modal-apps.yml`

Create the file with exactly this content:

```yaml
name: Deploy Modal Apps

on:
  push:
    branches: [main]
    paths:
      - "ops/analysis-service/modal_apps/*_app.py"
      - ".github/workflows/deploy-modal-apps.yml"
  workflow_dispatch:
    inputs:
      app:
        description: "App file to deploy (or all)"
        type: choice
        required: true
        default: all
        options:
          - all
          - stem_separator_app.py
          - analyzer_app.py
          - downbeats_app.py
          - whisper_app.py
          - forced_aligner_app.py

permissions:
  contents: read

concurrency:
  group: deploy-modal-apps-${{ github.ref }}
  cancel-in-progress: false

jobs:
  deploy:
    name: Deploy ${{ matrix.app }}
    runs-on: ubuntu-latest
    timeout-minutes: 90
    strategy:
      fail-fast: false
      matrix:
        include:
          - app: sow-stems
            file: stem_separator_app.py
          - app: sow-analyzer
            file: analyzer_app.py
          - app: sow-downbeats
            file: downbeats_app.py
          - app: sow-whisper
            file: whisper_app.py
          - app: sow-forced-aligner
            file: forced_aligner_app.py

    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - name: Determine whether ${{ matrix.app }} changed
        id: changed
        env:
          APP_FILE: ${{ matrix.file }}
        run: |
          set -euo pipefail
          path="ops/analysis-service/modal_apps/$APP_FILE"
          if [ "${{ github.event_name }}" = "workflow_dispatch" ]; then
            if [ "${{ inputs.app }}" = "all" ] || [ "${{ inputs.app }}" = "$APP_FILE" ]; then
              echo "deploy=true" >> "$GITHUB_OUTPUT"
            else
              echo "deploy=false" >> "$GITHUB_OUTPUT"
            fi
            exit 0
          fi
          before="${{ github.event.before }}"
          if [ "$before" = "0000000000000000000000000000000000000000" ]; then
            echo "deploy=true" >> "$GITHUB_OUTPUT"
            exit 0
          fi
          changed="$(git diff --name-only "$before" "${{ github.sha }}")" || {
            echo "::error::Cannot diff $before..${{ github.sha }}"
            exit 1
          }
          if grep -qxF "$path" <<<"$changed"; then
            echo "deploy=true" >> "$GITHUB_OUTPUT"
          else
            echo "deploy=false" >> "$GITHUB_OUTPUT"
          fi

      - uses: astral-sh/setup-uv@v5
        if: steps.changed.outputs.deploy == 'true'

      - name: Deploy ${{ matrix.app }}
        if: steps.changed.outputs.deploy == 'true'
        working-directory: ops/analysis-service
        env:
          APP_FILE: ${{ matrix.file }}
          MODAL_TOKEN_ID: ${{ secrets.MODAL_TOKEN_ID }}
          MODAL_TOKEN_SECRET: ${{ secrets.MODAL_TOKEN_SECRET }}
        run: |
          set -euo pipefail
          [ -n "$MODAL_TOKEN_ID" ] || { echo "::error::MODAL_TOKEN_ID is not configured"; exit 1; }
          [ -n "$MODAL_TOKEN_SECRET" ] || { echo "::error::MODAL_TOKEN_SECRET is not configured"; exit 1; }
          uv run --no-project --with 'modal>=1.2.6,<2' modal deploy "modal_apps/$APP_FILE"
```

Behavior this fixes:

- Only the app file(s) touched by the push deploy. A push touching `stem_separator_app.py` runs `sow-stems` and marks the other four matrix jobs' steps skipped. A `workflow_dispatch` with `app=all` deploys all five; with a specific file deploys one.
- `modal deploy` imports the app before replacing the remote one, so a syntax/import error fails the job and leaves the previous app version serving.
- No `--env` flag: these apps live in Modal's default `main` environment, matching the clients' `modal.Cls.from_name(app_name, class_name)` calls, which pass no environment (`ops/analysis-service/src/sow_analysis/services/modal_stem_separator_client.py:91` and siblings).

### Step 2 — Promote the SimDPS digest in `.github/workflows/build-simdps-worker.yml`

Edit the existing workflow; keep its triggers, permissions, and build step unchanged.

2a. Add `outputs` to the `publish` job, directly under `runs-on: ubuntu-latest`:

```yaml
  publish:
    runs-on: ubuntu-latest
    outputs:
      image: ${{ steps.image.outputs.name }}
      digest: ${{ steps.digest.outputs.digest }}
```

2b. Replace the entire `Report image digest` step with a step that resolves the digest in both the freshly-built and already-exists cases:

```yaml
      - name: Resolve image digest
        id: digest
        env:
          IMAGE: ${{ steps.image.outputs.name }}
        run: |
          set -euo pipefail
          digest="$(docker buildx imagetools inspect "$IMAGE:$GITHUB_SHA" --format '{{.Manifest.Digest}}')"
          if ! [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]; then
            echo "::error::Unexpected digest from imagetools: '$digest'"
            exit 1
          fi
          echo "`$IMAGE@$digest`" >> "$GITHUB_STEP_SUMMARY"
          echo "digest=$digest" >> "$GITHUB_OUTPUT"
```

This step has no `if:`. When `Enforce immutable commit tags` found the tag, the image is already pushed and `imagetools` reads its digest; when the build ran, it reads the pushed manifest. Do not keep the old `steps.build.outputs.digest` expression: it is empty on the already-exists path.

2c. Append a new job after `publish`:

```yaml
  promote-modal:
    name: Promote SimDPS digest to Modal
    needs: publish
    if: github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    timeout-minutes: 30
    concurrency:
      group: simdps-promote-modal
      cancel-in-progress: false
    steps:
      - uses: actions/checkout@v4

      - uses: astral-sh/setup-uv@v5

      - name: Deploy the published digest to glue-production
        env:
          MODAL_TOKEN_ID: ${{ secrets.MODAL_TOKEN_ID }}
          MODAL_TOKEN_SECRET: ${{ secrets.MODAL_TOKEN_SECRET }}
          SIMDPS_IMAGE: ${{ needs.publish.outputs.image }}@${{ needs.publish.outputs.digest }}
          SIMDPS_MODAL_REGISTRY_SECRET: ${{ secrets.SIMDPS_MODAL_REGISTRY_SECRET }}
        run: |
          set -euo pipefail
          for name in MODAL_TOKEN_ID MODAL_TOKEN_SECRET SIMDPS_IMAGE; do
            [ -n "${!name}" ] || { echo "::error::$name is not configured"; exit 1; }
          done
          uv run --project delivery/render-worker modal deploy \
            --env glue-production delivery/simdps-worker/modal_app.py
          {
            echo "Promoted \`$SIMDPS_IMAGE\` to Modal \`glue-production\`."
            echo ""
            echo "RunPod must carry the same digest before strict traffic. Promote it manually:"
            echo '`PATCH https://api.runpod.io/v2/serverless/$RUNPOD_ENDPOINT_ID` with `{"image":"'"$SIMDPS_IMAGE"'"}`'
          } >> "$GITHUB_STEP_SUMMARY"
```

Behavior this fixes:

- `if: github.ref == 'refs/heads/main'` preserves the documented branch-dispatch use (`gh workflow run build-simdps-worker.yml --ref <branch>`) as build-only; it never promotes branch code to production.
- Promotion is unconditional after a successful publish, including the tag-already-exists path, so re-running a workflow repairs a previously failed promotion. Deploying the same digest twice is idempotent for the app version.
- `uv run --project delivery/render-worker` is the command already documented in `docs/glue-operator-runbook.md:633` and uses the worker's pinned `modal==1.6.4`; it invokes `delivery/simdps-worker/modal_app.py`, which validates `SIMDPS_IMAGE` against `<ref>@sha256:<64 hex>` itself.
- `SIMDPS_MODAL_REGISTRY_SECRET` is forwarded when the repo secret exists; when absent the env var is the empty string, which `modal_app.py:33-36` treats as "public image, no registry secret".

## Critical files & anchors

- `.github/workflows/deploy-modal-apps.yml` — new file; entire content above.
- `.github/workflows/build-simdps-worker.yml` — `publish` job (add `outputs`), the `Report image digest` step (replace), append `promote-modal`.
- `delivery/simdps-worker/modal_app.py:24-40` — `modal.App("sow-glue-simdps")`, immutable-digest validation, optional registry secret; the deploy contract.
- `ops/analysis-service/modal_apps/stem_separator_app.py:18` and siblings — `APP_NAME` values must match the matrix `app` labels; class names are irrelevant to deployment.
- `.github/workflows/deploy.yml` — copy its `before`/`sha` detection style; leave its `on.push.paths` untouched.

## Verification

Run from the repo root.

1. YAML parses:

```bash
uv run --no-project --with pyyaml python - <<'PY'
import pathlib, yaml
for p in (".github/workflows/deploy-modal-apps.yml", ".github/workflows/build-simdps-worker.yml"):
    yaml.safe_load(pathlib.Path(p).read_text())
    print("ok", p)
PY
```

2. Change-detection logic, without GitHub: on a branch with a commit touching only `ops/analysis-service/modal_apps/stem_separator_app.py`, run the step body with `BEFORE=$(git rev-parse HEAD~1)`, `SHA=$(git rev-parse HEAD)`, `APP_FILE=stem_separator_app.py` and assert it writes `deploy=true`; repeat with `APP_FILE=analyzer_app.py` and assert `deploy=false`; repeat with a commit touching both and assert both `true`.

3. Digest-expression check (needs Docker and network):

```bash
docker buildx imagetools inspect alpine:3 --format '{{.Manifest.Digest}}'
```

Expected: a single `sha256:<64 hex>` line. If it prints empty (multi-arch/attestation index), replace the expression with `docker buildx imagetools inspect "$IMAGE:$GITHUB_SHA" --raw | sha256sum | awk '{print "sha256:"$1}'` and re-run this check.

4. End-to-end, after pushing to `main`:

```bash
gh run list --workflow=deploy-modal-apps.yml --limit 1
gh run view <run-id> --log
uv run --no-project --with 'modal>=1.2.6,<2' modal app history sow-stems
```

Expected: one green run with exactly one `modal deploy` step executed (the changed app), four skipped, and a new deployment recorded for that app in Modal's `main` environment. For a no-change workflow-file edit, every deploy step is skipped and the run is green.

5. SimDPS promotion end-to-end on the next merge touching `delivery/simdps-worker/**`:

```bash
gh run list --workflow=build-simdps-worker.yml --limit 1
gh run view <run-id> --log
uv run --project delivery/render-worker modal app history sow-glue-simdps --env glue-production
```

Expected: `publish` green, `promote-modal` green, the run summary shows `ghcr.io/...@sha256:<digest>`, and `app history` records a new deployment in `glue-production`. The first Standard Glue job after promotion starts a container whose `modal_app.py` `load()` asserts the image's `STALE_SECONDS == 2700`; a pull/auth failure appears there, not in the deploy job.

## Assumptions & contingencies

- `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` already exist as repo-scoped secrets (`.github/workflows/deploy.yml:276-277` consumes them) and can write to both Modal `main` and `glue-production`. If they are environment-scoped instead, the new jobs fail at `modal deploy`; add the same `environment:` key the secrets require.
- Analysis apps belong to Modal's default `main` environment; no client passes `environment_name`. If the analysis service sets `MODAL_ENVIRONMENT` in its deployment env (not in this repo), add `--env <that value>` to Step 1's deploy command.
- The GHCR package is either public or a Modal registry secret exists and is named by the repo secret `SIMDPS_MODAL_REGISTRY_SECRET`. If the first promoted container fails with an image-pull/401 error, create the Modal registry secret in `glue-production`, set `SIMDPS_MODAL_REGISTRY_SECRET` to its name, and re-run the workflow.
- RunPod promotion remains manual. Because Modal now leads RunPod after each simdps change, do not enable or maintain strict traffic that requires identical digests until the RunPod endpoint is PATCHed to the digest printed in the run summary. Rollback Modal alone with `SIMDPS_IMAGE=<previous digest> uv run --project delivery/render-worker modal deploy --env glue-production delivery/simdps-worker/modal_app.py`.
- If `uv run --project delivery/render-worker` cannot resolve its Python pin on a future runner image, replace that line with `uv run --no-project --with 'modal==1.6.4' modal deploy --env glue-production delivery/simdps-worker/modal_app.py`.
