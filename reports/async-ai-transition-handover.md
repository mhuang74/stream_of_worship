# Handover - Async Generated Transitions v2

Date: 2026-11-29  
Branch: `async_ai_transitions`  
Spec: `specs/async_ai_transition_with_slots_v2.md`  
Worktree: **83 changed/untracked files, ~6,233 insertions / 8,948 deletions, no commit, not pushed.**

User stopped active implementation and asked for this handover. Do not assume the feature is complete. The previous handover was outdated; this document records the state at the stop point.

## 1. Immediate state

The last full webapp suite before the latest fixes reported:

- `Test Files 6 failed | 216 passed | 1 skipped (223)`
- `Tests 42 failed | 3620 passed | 3 skipped | 10 todo (3675)`

Those 42 failures were then addressed as follows:

| Area | Action | Targeted result |
|---|---|---|
| `src/test/lib/i18n/glue.test.ts` | Allowed the approved phrase "can take an hour or longer" before jargon scanning | 3 passed |
| `src/test/journey/glue-tc-journey.test.ts` | Ported quote call/assertions to `beats` and new `GlueQuoteFields`; Standard daily limit is 10 | 7 passed |
| `src/test/components/render/RenderFormGluePreflight.test.tsx` | Removed stale free-retry and paid-link expectations; RenderForm deliberately has neither | 4 passed |
| `src/test/components/songset/SongsetEditorClient.test.tsx` | No code change required at this point | 14 passed |
| `src/test/components/arrangement-editor-glue*.test.tsx` | Deleted both obsolete v1 suites (33 tests) | n/a |
| `src/test/components/songset/GlueVersionList.test.tsx` | Added 7 replacement tests for preview/use/turn-off/delete/dismiss/free-finish/paid-retry/version cap/in-flight cap/generate/error | 7 passed |

**Not verified after the latest edits:** no webapp typecheck, lint, build, or full suite has run. The glue-count work described below was still in progress. Run these first:

```bash
cd delivery/webapp
pnpm typecheck
pnpm vitest run src/test/lib/glue src/test/api src/test/hooks src/test/components
pnpm test
```

Also run the worker suite if any worker file changes during follow-up:

```bash
cd delivery/render-worker
uv run --extra dev pytest tests/ -v
```

Last recorded worker result before the stop point: **1251 passed**.

## 2. Completed implementation

### Database and backend

- Migrations:
  - `delivery/webapp/drizzle/0033_async_glue_slots_expand.sql`
  - `delivery/webapp/drizzle/0034_async_glue_slots_contract.sql`
  - Drizzle snapshots/journal updated.
- `0033` includes mode/version columns, notification table, pending poll fields, take purge/audio metadata, orphan `boundary_item_id` cleanup, FKs, unique version index, due-poll index, and quota/version checks.
- `0034` includes `coalesce(max(version_number), 0)` backfill, NOT NULL assertion, old one-active index removal, `take_mode` removal, and final version check.
- Migration validation already done:
  - Fresh apply succeeds.
  - `0034` handles mixed NULL/non-NULL targets and all-NULL targets.
  - Local Postgres scratch DB used `SOW_DATABASE_URL=postgresql://sow:sow@127.0.0.1:55432/...`.
- Core modules:
  - `src/lib/glue/jobs.ts`: create/admission, exact retries, free recovery, dismissal/delete, cancellation, retry processing.
  - `src/lib/glue/quota.ts`: mode-separated Fast (2/24h) and Standard (10/24h, 6 in flight).
  - `src/lib/glue/resolve.ts`: stable target slot projection, stale take detection, history, version ordering.
  - `src/lib/glue/cleanup.ts`: user-row lock, R2 deletes, take tombstones, notification cleanup.
  - `src/lib/glue/storage-keys.ts`: pending/canonical/raw/attempt key collection.
  - `src/lib/glue/notifications.ts`, `modes.ts`, `timeout.ts`.
  - `src/lib/db/songsets.ts`: selection updates, render snapshot copy/validation, delete/songset cleanup.
  - `src/lib/render/job-manager.ts`: render-owned Glue snapshot.
  - `src/lib/r2/client.ts`: `headObject`, `copyObject`, `deleteObjects`.
- API:
  - `GET /api/songsets/[id]/glue-slots`
  - `GET|POST /api/songsets/[id]/glue-jobs`
  - `GET /api/songsets/[id]/glue-quote`
  - `GET|PATCH|DELETE /api/glue-jobs/[id]`
  - `POST /api/glue-jobs/[id]/retry`
  - notifications list/open routes
  - item PATCH accepts explicit take selection only
  - songset PATCH accepts boundary selection
- Postgres integration smoke was recorded as 8 passed, including reservation/consumption and cleanup paths.

### Worker

- `glue_delivery.py` added: durable router, submit-and-return, poll, provider fallback, terminal handling, sweep support.
- `lambda_handler.py`: direct `{kind:"glue.sweep"}` handling.
- `aws-up-glue.sh`: EventBridge one-minute rule and invoke/SQS permissions.
- `glue_jobs.py`: async claim/poll/staging recovery.
- `glue_staging.py`: pending identity reuse, canonical copy, cleanup, ready finalization, notices.
- `glue_modal.py`, `glue_runpod.py`, `simdps_audio.py`, `db.py`, `uploader.py`, `pipeline.py`: async/API/helper support and render-owned key use.
- Removed `glue_cascade.py` and its test.
- Docs/deploy:
  - `docs/adr/0020-async-generated-transition-versions.md`
  - `docs/glue-deployment.md`
  - `docs/glue-operator-runbook.md`
  - ADRs 0014-0018 marked superseded only where applicable.
  - `delivery/simdps-worker/modal_app.py` execution timeout changes.

### UI

- `GlueVersionList.tsx`: stacked version cards, version cap, generate modes, quote, statuses, active actions, stale listen, free finish/paid retry/redispatch, dismiss/delete.
- `useGlueSlots.ts`: immediate/visibility/mutation refresh, 10-second active polling, backoff, shared targets.
- `SongsetEditorClient`, `ArrangementEditorSheet`, `SongsetBoundaryRows`, `RenderForm`: selection, explicit take PATCHes, preview candidate without PATCH, boundary support, no redundant retry controls.
- `GlueNotificationsBell.tsx` integrated into `Header`.
- Removed `useGlueJob` and its test.
- Old SSE/event hook deletion has not been exhaustively re-audited; confirm no live imports remain.

## 3. In-progress work at the stop point

### List/dashboard Glue counts (partially implemented, unverified)

Added:

- `src/lib/db/songsets.ts`:
  - `GlueCounts {active, ready, failed}`
  - `loadGlueCountsForSongsets(ids)` using one grouped query over `glue_jobs` left-joined to `glue_takes`
  - `SongsetListSummary.glueCounts`
  - list mapping populates counts with zero defaults
- `SongsetRow.tsx` and `SongsetList.tsx`: count links and type.
- `SongsetsClient.tsx`: API type/transform passes counts.
- `DashboardSongsetCard.tsx`: count links.
- `glue.ts` i18n en/zh:
  - `glue.counts.generating`
  - `glue.counts.ready`
  - `glue.counts.failed`

Not done / unverified:

- No API-route or DB tests for the grouped count query.
- No component tests for list/dashboard count copy.
- No SQL/integration proof that `ready` correctly excludes item-selected and boundary-selected takes. The query uses correlated `NOT EXISTS` against `songset_items.glue_active_take_id` and `songsets.boundary_settings->'intro'/'outro'->>'takeId'`.
- **Required:** 30-second list refresh while the tab is visible and any page row has `active > 0`. Not implemented.
- **Required:** equivalent dashboard refresh for recent songsets. Not implemented.
- The new `SongsetRow` / `DashboardSongsetCard` type-only imports from `@/lib/db/songsets` should be checked by `pnpm build`; if client bundling objects, move `GlueCounts` to a DB-free shared type module.

### Test-suite cleanup

Deleted obsolete tests:

- `src/test/components/arrangement-editor-glue-jobs.test.tsx`
- `src/test/components/arrangement-editor-glue.test.tsx`

Replacement is only `src/test/components/songset/GlueVersionList.test.tsx` (7 tests). It covers the version action matrix but not every old edge case. Add coverage if needed for:

- stale candidate listen/no Use,
- preview loading/pause in context,
- boundary `Turn off`,
- free `Finish` calling the correct endpoint through the host (current test asserts callback only),
- paid retry request shape.

## 4. Review findings still actionable

These were collected from reviewer advisories and checked against current code where possible. Act on valid ones; skip outdated ones.

1. **Standard availability is wrong in production.** `src/lib/glue/modes.ts` derives `isStandardConfigured()` from `MODAL_*`/`RUNPOD_*` env vars, but production Vercel has only `SOW_GLUE_SQS_QUEUE_URL` (`.env.example`). Result: Standard may always report `not-configured`. Gate on a webapp-side flag such as `SOW_GLUE_STANDARD_ENABLED` (default after 0034) or on `SOW_GLUE_PROVIDER` matching `simdps|cascade`. Do not require worker credentials on Vercel.

2. **`GLUE_IN_FLIGHT_LIMIT` body lacks structured `{used, limit}`.** Spec §3 requires the UI to expose the cap. Check `jobs.ts` throw and `GlueErrorBody`; add numeric fields and assert in API test. Current detail is human-readable only.

3. **Dismiss cleanup may be gated on a key-count heuristic.** Ensure `deleteObjects` is always called for the collected keys and only the `purged` classification depends on recorded evidence. Otherwise a staged-only crashed job can report `dismissed` while its object survives until lifecycle expiry. R2 delete is idempotent and small.

4. **Boundary-item-delete integration test misnamed/wrong path.** The test reported as “keeps a boundary job when its item is deleted but tombstones its take” used `deleteSongsetWithGlue`, which cascades the whole songset. Rewrite with `deleteSongsetItemWithGlue` and assert:
   - boundary job still exists with `boundaryItemId: null`,
   - take `purgedAt` set / `r2Key` null,
   - `glue_notifications` row for that job is gone.

5. **`pending_take_id` nullability mismatch.** Spec §10/§18 says `pending_take_id uuid NULL` and cleared after the take is linked. Current `schema.ts` still declares `.notNull().unique()` and `0033` does not alter it; worker code appears not to clear it. Decide and align migration/schema/worker. If retained intentionally for terminal audit, document the deviation and remove the spec mismatch; otherwise add nullable migration, schema change, worker clear, and tests.

6. **Rollout feature gate missing.** Spec Assumptions requires Commit A to ship the new webapp UI with a temporary server feature gate off, enabled only after 0034 drops the one-active index. No gate exists. Add a server-side flag around the new version UI/polling and document the deployment sequence. Determine whether a safe old UI fallback remains; if not, this needs an explicit rollout decision.

7. **Legacy 0033/0034 backfill proof is incomplete.** Previous validation applied through 0033 before inserting legacy rows, so 0033's own `version_number` backfill and unique index were not exercised against old rows. Required test:
   - fresh DB apply through `0032`;
   - insert legacy junction + intro/outro jobs with NULL from/to and duplicate `created_at`;
   - insert historical orphan `boundary_item_id`;
   - run `0033`, then `0034`;
   - assert contiguous per-target versions, orphan nulled, unique index created, all version numbers non-null.

8. **`dismissJob`/`deleteReadyVersion` R2 errors** should surface the specified retryable 502 path, not generic 500. Check `describeGlueError` fallthrough and add a test that mocks `deleteObjects` rejection.

9. **Notifications on boundary item deletion.** Code reportedly deletes notices in cleanup, but only an item-delete test proves the path. See item 4.

10. **No commit/push.** All changes are uncommitted. AGENTS.md requires `git pull --rebase`, `git push`, and a final clean status before calling work complete.

11. **Dashboard count guard renders a literal `0`.** `DashboardSongsetCard` uses `(a || b || c) && <div>`; with all-zero counts (the normal case) React renders the number `0`. Change to explicit `> 0` comparisons like `SongsetRow`.

12. **Ready count must exclude boundary `selections`, not just `takeId`.** `resolve.ts` uses `config.selections?.[descriptorKey] ?? config.takeId` as `inUseTakeId`; preflight, boundaries, cleanup, and duplicate checks treat all `selections` values as selected. The grouped `ready` count currently checks only `boundary_settings->'intro'/'outro'->>'takeId'`, so descriptor-selected boundary takes are miscounted as ready to audition. Exclude values of `selections` for enabled boundaries too.

13. **Preflight reason copy advertises actions that no longer exist.** `RenderForm` renders only `Open editor` and `Disable`, but `render.gluePreflight.reason.providerUnknown` says “Try another (paid) or open the editor”; `retryPaid` and `retryFree` copy are unused. Reword the reason strings (English + Traditional Chinese) to match the rendered actions, or restore the link. Also re-check whether `providerUnknown`, `jobId`, and `retryKind` belong in the preflight shape under spec §201 (only stale/not-ready/unsaved-draft reasons should block).

Findings judged outdated/incorrect at current code state:

- `slotTakeStaleness` now receives resolved `from`/`to`.
- `quota.ts` raw timestamp SQL currently works in the local smoke; do not switch back to `gte(Date)` without reproving the postgres.js binding error.
- R2 error details in `GlueJobRequestError` are sanitized by its constructor; verify before changing.
- `0033` already nulls orphan `boundary_item_id` before adding the FK.
- `0034` already uses `coalesce(max(version_number), 0)`.
- Boundary/item deletion lock/cleanup paths exist in `cleanup.ts`; verify API coverage rather than adding a second path.

## 5. Files most likely to need next edits

- `delivery/webapp/src/lib/glue/modes.ts` (Standard config)
- `delivery/webapp/src/lib/glue/jobs.ts` (in-flight body, dismiss keys/classification)
- `delivery/webapp/src/lib/glue/errors.ts` (error body fields)
- `delivery/webapp/src/lib/db/songsets.ts` (counts query + tests)
- `delivery/webapp/src/app/songsets/SongsetsClient.tsx` (30s active refresh)
- `delivery/webapp/src/app/HomePageClient.tsx` / dashboard refresh
- `delivery/webapp/src/test/api/glue-jobs.mutations.route.test.ts`
- `delivery/webapp/src/test/integration/postgres-glue-jobs.smoke.test.ts`
- `delivery/webapp/drizzle/0033_async_glue_slots_expand.sql`, `src/db/schema.ts`, worker staging (pending id)
- Feature-gate files: `SongsetEditorClient`, `useGlueSlots`, `GlueVersionList`, server page data

## 6. Verification commands

```bash
# Webapp
cd delivery/webapp
pnpm typecheck
pnpm lint
npx vitest run src/test/lib/i18n/glue.test.ts \
  src/test/journey/glue-tc-journey.test.ts \
  src/test/components/render/RenderFormGluePreflight.test.tsx \
  src/test/components/songset/SongsetEditorClient.test.tsx \
  src/test/components/songset/GlueVersionList.test.tsx
pnpm test
pnpm build

# Worker
cd delivery/render-worker
uv run --extra dev pytest tests/test_glue_delivery.py -v
uv run --extra dev pytest tests/ -v

# Postgres smoke/migrations
docker exec sow-test-pg psql -U sow -d postgres -c 'DROP DATABASE IF EXISTS sow_smoke; CREATE DATABASE sow_smoke;'
cd delivery/webapp
SOW_DATABASE_URL=postgresql://sow:sow@127.0.0.1:55432/sow_smoke npx drizzle-kit migrate
SOW_DATABASE_URL=postgresql://sow:sow@127.0.0.1:55432/sow_smoke npx vitest run src/test/integration/postgres-glue-jobs.smoke.test.ts
```

## 7. Suggested order to resume

1. Run `pnpm typecheck` and the five targeted webapp test files to catch the unverified count edits.
2. Finish list/dashboard counts with one DB/integration test and component assertions; add the 30-second visible/active refresh.
3. Fix Standard availability and `GLUE_IN_FLIGHT_LIMIT` structured body with tests.
4. Fix dismiss cleanup/classification and R2-error mapping with tests.
5. Correct the boundary-item-delete integration test and assert notification cleanup.
6. Resolve `pending_take_id` nullability and worker clearing.
7. Add the 0032→legacy→0033→0034 migration proof.
8. Add or explicitly decide the rollout feature gate; update `docs/glue-deployment.md`.
9. Full webapp suite, build, worker suite.
10. Commit and push using the project’s `commit` namespace; do not stop before `git push` succeeds.
