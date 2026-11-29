# Async Generated Transitions with three slots

## Context

The "glue" AI transition (user-facing **Generated Transition**) is currently one durable job per user, with a single 5-per-24 h quota, permanent takes chosen from a dropdown, and a synchronous cascade that waits inside one 900 s Lambda (RunPod 300 s → Modal 300 s → ElevenLabs 60 s), so a long GPU queue fails the request. The request is to make generation asynchronous and visible as three slots per Junction (plus three each for Intro and Outro), let each slot carry its own length, let the user run several requests at once, audition/choose/delete versions, and offer a limited Fast path (ElevenLabs first, 2/day) alongside a Standard path (Modal → RunPod → ElevenLabs, 10/day). Quota is consumed only when a ready version exists; deleting a slot never refunds.

## Domain model (write these into `CONTEXT.md`)

- **Glue Slot**: one of at most three positions at a Junction, Songset Intro, or Songset Outro, each holding one generation request or one ready version. A failed request keeps its slot until dismissed; a ready version keeps its slot until purged.
- **In-use version**: the one version at a target that the render uses. Only `Use` sets it (there is no separate enable switch); `Turn off` clears it. A version that finishes generating does **not** replace the in-use version; the user auditions it and clicks `Use`. `Use` also sets the target's length from that version.
- **Generated Transition Version** (user-facing "Version N"): one ready Glue Take shown in a slot. Its length is the slot's length. A version is usable only while its stored descriptor still matches the current recordings and arrangements at that length. Version numbers are per Junction/Intro/Outro and never reused.
- **Fast Generation** / **Standard Generation**: the two provider orders. Fast: ElevenLabs → Modal → RunPod. Standard: Modal → RunPod → ElevenLabs. A Fast request that ElevenLabs cannot serve becomes Standard.
- Revise **Glue Take** (no longer retained forever; a ready take is a version and is deleted with its slot) and **Glue Job** (terminal failure keeps its slot until dismissed; quota is consumed only on `ready`).
- Terminology conflict to resolve in `CONTEXT.md`: the **Songset Item** entry currently lists "slot" under `_Avoid_`. Remove it there; "slot" now means a Glue Slot only. User-facing copy still says "Version N" and "Empty", never "slot".

## Approach

The wrapper object is always the `glue_jobs` row: a slot is a non-dismissed job for a target, ordered by `version_number`; the ready take is reached through `resulting_take_id`. No new `glue_slots` table.

### 1. Schema and migration `delivery/webapp/drizzle/0032_async_glue_slots.sql`

Add to `glue_jobs`:

- `mode text` — backfill `'standard'` for every existing row, then `NOT NULL`; `CHECK (mode IN ('fast','standard'))`.
- `version_number integer` — backfill with `row_number() over (partition by songset_id, coalesce(from_item_id,''), coalesce(boundary_item_id,'') order by created_at, id)`, then `NOT NULL`; `CHECK (version_number >= 1)`; unique index `uq_glue_jobs_version` on `(songset_id, coalesce(from_item_id,''), coalesce(boundary_item_id,''), version_number)`.
- `dismissed_at timestamptz` — `CHECK (dismissed_at IS NULL OR active = false)`.
- Drop `uq_glue_jobs_active_per_user`; add `idx_glue_jobs_user_inflight` on `(user_id) WHERE active`, and `idx_glue_jobs_slots` on `(songset_id, from_item_id, boundary_item_id, created_at DESC)`.
- Drop column `take_mode` and check `glue_jobs_take_mode_check`.

Add to `glue_paid_attempts`: `mode text NOT NULL DEFAULT 'standard'` with `CHECK (mode IN ('fast','standard'))`; backfill all existing rows `'standard'`.

Add to `user`: `glue_fast_enabled boolean NOT NULL DEFAULT true`.

Mirror all of it in `src/db/schema.ts` and regenerate the Drizzle snapshot (`cd delivery/webapp && npx drizzle-kit generate`; keep the hand-written CHECKs in the SQL file). `src/test/db/schema.test.ts` must be updated to assert the new columns, checks, dropped index, and journal entry 32.

### 2. Quota by mode and admission (`src/lib/glue/quota.ts`, `src/lib/glue/jobs.ts`)

Replace the single limit with:

```ts
export type GlueMode = "fast" | "standard";
export const GLUE_FAST_DAILY_LIMIT = 2 as const;
export const GLUE_STANDARD_DAILY_LIMIT = 10 as const;
export interface GlueModeQuota { limit: number; used: number; remaining: number; resetAt: string | null }
export interface GlueQuota { fast: GlueModeQuota; standard: GlueModeQuota }
```

Count a mode's window as **consumed rows with `consumed_at` in the last 24 h plus reserved rows with `created_at` in the last 24 h**, so in-flight requests cannot oversubscribe. `resetAt` is the oldest counted timestamp + 24 h, non-null only when `remaining === 0`. Keep `GLUE_QUOTA_EXEMPT_USER_IDS` (id 15) applying to both modes.

In `createJobAtomically` (already serializable, already `FOR UPDATE` on `users`):

1. For a junction, also `SELECT id FROM songset_items WHERE id = input.fromItemId FOR UPDATE`; for intro/outro, `SELECT id FROM songsets WHERE id = input.songsetId FOR UPDATE`. These locks serialize concurrent creates for one target.
2. Recompute the descriptor from the requested `beats` (not from saved `glue_beats`); return `inputs-changed` on any snapshot mismatch.
3. Count non-dismissed jobs for the target; `>= 3` → `{kind:"slots-full"}`.
4. Count `active = true` jobs for the user; `>= 6` → `{kind:"in-flight-limit"}`.
5. `mode === "fast"` and `user.glue_fast_enabled === false` → `{kind:"fast-disabled"}`. Mode quota remaining `<= 0` → `{kind:"quota", mode, resetAt}`.
6. Allocate `version_number = coalesce(max(version_number), 0) + 1` for the target (include dismissed rows so numbers never repeat), keep the existing per-descriptor `take_ordinal` allocation for the take unique key, insert the job with `mode`, `version_number`, `phase='queued'`, `active=true`, and a reservation row for that mode.

Delete the `active-job` classification and the free "initial take" resolution (`takeMode`); every request creates a version unless it is an idempotent replay of `(userId, clientRequestId)`.

### 3. Slot resolver (`src/lib/glue/resolve.ts`)

Add:

```ts
export interface ResolvedGlueSlotTake {
  id: string; seconds: number; createdAt: string; status: "ready" | "check"; stale: boolean;
}
export interface ResolvedGlueSlot {
  jobId: string; versionNumber: number; mode: GlueMode; beats: GlueBeats;
  phase: GlueJobPhase; active: boolean; elapsedSeconds: number;
  provider: "modal" | "runpod" | "elevenlabs" | null;
  createdAt: string; errorCode: string | null; errorDetail: string | null;
  take: ResolvedGlueSlotTake | null; inUse: boolean;
}
```

`ResolvedGlueJunction` gains `slots: ResolvedGlueSlot[]` and keeps `glueEnabled` (derived: an in-use take exists), `glueBeats` (the in-use take's length; null when off), `selectedTake`, `state`, `unavailableReason`. Remove `availableTakes`, `staleTake`, `activeJob`, and the embedded `quote`. The in-use take id, not the `glue_enabled` column, is authoritative for enablement.

Selection rule: load all non-dismissed jobs for the target joined to their resulting takes; order by `version_number`; expose the newest three plus the in-use job if it is older. For each take, recompute the descriptor from **that take's beats** plus the current recordings/steps and compare `descriptorKey`/`descriptorJson`; a mismatch marks only that take `stale`. `provider` is the last entry of `provider_context_json.attempts`. `state` is `disabled` when the item/boundary is off, `ready` when the in-use take is ready and not stale, `stale` when it is not, otherwise the phase of any active job, otherwise `failed` if the newest version failed, otherwise `needs-generation`.

Keep `glueTakeSelectionError` as the single selection gate, but compare against the take's own beats (a length difference is not a selection error). Update `loadGlueItemRows` to select `mode`, `versionNumber`, `dismissedAt`, `providerContextJson`, `resultingTakeId`, and `elapsed` inputs.

### 4. Routes

New `GET /api/songsets/[id]/glue-slots?fromItemId=<id>&target=junction|intro|outro` (default `junction`), auth like the other glue routes, returning:

```ts
{
  target, fromItemId, toItemId,
  enabled: boolean, inUseTakeId: string | null,
  slots: ResolvedGlueSlot[],
  quota: GlueQuota,
  unavailableReason: GlueUnavailableReason | null,
}
```

`GET /api/songsets/[id]/glue-quote` changes: query `fromItemId`, optional `target`, **`beats` (required)**. It no longer requires `glueEnabled`. Response replaces the old credit fields with:

```ts
{ target?, fromItemId, toItemId, expectedFromUpdatedAt, expectedToUpdatedAt,
  descriptorKey, beats, seconds, blockedSides,
  fast:     { available, reason: "quota"|"entitlement"|"not-configured"|null, remaining, limit, resetAt },
  standard: { available, reason: "quota"|"not-configured"|null, remaining, limit, resetAt } }
```

`blockedSides` (`GLUE_COPYRIGHT_REJECTED` / `GLUE_EXCERPT_TOO_SHORT`) is a **hint only** for Fast: the UI keeps Fast enabled when quota remains (round 3 decision) and shows "this recording usually finishes on Standard". `not-configured` is set from `SOW_ELEVENLABS_API_KEY` for Fast and from `RUNPOD_ENDPOINT_ID`/Modal token presence for Standard; `entitlement` from `user.glue_fast_enabled`.

`POST /api/songsets/[id]/glue-jobs` body becomes `.strict()`:

```ts
{ fromItemId, target?, beats: 2|4|8|16, mode: "fast"|"standard",
  clientRequestId, expectedFromUpdatedAt, expectedToUpdatedAt, expectedDescriptorKey? }
```

Remove `takeMode`. Outcomes: `202 {jobId, status}`; idempotent replay of a terminal ready job returns `200 {status:"ready", jobId, takeId}`; new errors `GLUE_SLOTS_FULL` 409, `GLUE_IN_FLIGHT_LIMIT` 429, `GLUE_FAST_DISABLED` 403, `GLUE_DAILY_LIMIT` 429 with `detail: "fast"|"standard"`.

`PATCH /api/songsets/[id]/items` (`src/app/api/songsets/[id]/items/route.ts`): remove `glueBeats` and `glueEnabled` from the schema; `glueActiveTakeId: string | null` is the whole enablement contract. A string atomically sets `glue_enabled=true`, `glue_beats=<the take's descriptor beats>`, `glue_active_take_id=<take>`; `null` sets `glue_enabled=false`, `glue_active_take_id=null` (the version stays in its slot and becomes deletable). Validate the take is owner, ready, has audio, and not stale against the current inputs at its own beats.

`PATCH /api/songsets/[id]` boundary object: remove `beats`; `takeId: string` sets `{enabled:true, beats:<take beats>, takeId, revision}`; `takeId: null` sets `{enabled:false, takeId:null, revision}` (keeps the last `beats` value as an inert default) and removes `selections` entries pointing at that take.

New `DELETE /api/glue-jobs/[id]`:

- 404 when not owner; 409 `GLUE_JOB_ACTIVE` while any active phase (cancel first).
- 409 `GLUE_VERSION_IN_USE` when any of the user's `songset_items.glue_active_take_id`, any `songsets.boundary_settings` `takeId`/`selections` entry, or any `glue_jobs.active_take_id` still points at the take (check across all songsets: a legacy selection can be cross-songset).
- Ready: delete the take row and delete these R2 keys (deduplicated) with a new `deleteR2Objects(keys)` in `src/lib/r2/client.ts` using `DeleteObjectCommand`: `take.r2Key`, `take.rawResponseR2Key`, `job.rawResponseR2Key`. Return 502 on an R2 failure and change nothing.
- Failed: no R2 work.
- In both cases set `dismissed_at = now()` on the job (keep the row for audit) and return `{jobId, purged: true}`.

`POST /api/glue-jobs/[id]/cancel`: allowed in any non-terminal phase; set `phase='cancelled'`, `active=false`, `finished_at=now()`, release the reservation if it is still `reserved`; return 200 `{jobId, status:"cancelled"}`. Provider work may finish into an unread R2 object; accept it (bounded by the provider's own timeout).

Delete `POST …/redispatch`, `POST …/resume`, `POST …/retry-processing`, `GET /api/glue-jobs/[id]`, and `GET /api/glue-jobs/[id]/events`. The self-scheduling poll (step 5) replaces recovery: the create message stays the anchor until a poll message is successfully sent, so a stranded job is re-delivered and resumes. A failed slot offers "Retry", which the UI implements as `DELETE` then `POST` with the same `mode` and `beats`.

### 5. Asynchronous worker delivery

The entrypoint stays `glue_jobs.execute_glue_job(job_id, user_id, conn, lambda_context=None, mode="generate", …)`; `mode` there is the **delivery** mode and is extended to `"poll"`. Name the job's `fast`/`standard` value `generation_mode` inside the worker so the two never shadow. Replace `glue_cascade.py` with `glue_delivery.py` (order/deadline/poll logic); keep `glue_jobs.py` as the claim/heartbeat/staging shell, and keep `glue_runpod.py`, `glue_modal.py`, `glue_provider.py`, `glue_staging.py` as provider plumbing, refactored as below. `lambda_handler._process_record` must accept `mode` in `{"poll"}` (absent = generate) alongside the existing `"staging"`.

Provider orders and timing:

```python
PROVIDER_ORDERS = {
    "standard": ("modal", "runpod", "elevenlabs"),
    "fast": ("elevenlabs", "modal", "runpod"),
}
PROVIDER_SECONDS = int(os.environ.get("SOW_GLUE_PROVIDER_SECONDS", "1800"))  # 30 min per GPU
POLL_DELAYS = (10, 20, 30, 60)  # seconds, by elapsed wait
```

Remove `Timing`, `GPU_ORDER`, `LAMBDA_SECONDS` window arithmetic, and the `SOW_GLUE_SIMDPS_SECONDS` / `SOW_GLUE_ELEVENLABS_SECONDS` / `SOW_GLUE_MODAL_HEDGE_SECONDS` / `SOW_GLUE_PROVIDER` knobs.

Persist route version 4 on `glue_jobs.provider_context_json` before any provider submission:

```json
{"v": 4, "mode": "standard", "policy": "async-providers-v1",
 "providers": ["modal", "runpod", "elevenlabs"], "seed": 123,
 "attempts": [{"provider": "modal", "submitted_epoch": 0.0, "deadline_epoch": 0.0,
   "remote_id": "...", "result_key": "...", "input_prefix": "...",
   "montage_key": "...", "montage_sha256": "...", "a_frames": 0, "fill_frames": 0,
   "b_frames": 0, "guide_sha256": "...", "search_source": "...", "policy": {}}],
 "fast": {"refused_at": 0.0, "refunded": true}}
```

Delivery modes added to `execute_glue_job` / `lambda_handler` (message `{kind:"glue.generate", jobId, songsetId, userId, mode:"poll"}`):

- **generate**: claim, revalidate inputs; if a saved route v4 already exists (the previous invocation died after submitting), behave as **poll** instead of resubmitting. Otherwise start the mode's first provider.
  - ElevenLabs first (Fast): prepare excerpts and run the existing provider stage synchronously (uploads cached, compose ≤ 90 s). Success → storing-response → staging → ready. Any ElevenLabs non-success (copyright, plan, entitlement, ambiguous, timeout): release the Fast reservation and switch the job to Standard (`switch_to_standard`, below), then submit Modal in the same invocation and schedule a poll.
  - GPU first (Standard): prepare inputs, submit (Modal `.spawn()` → call id; RunPod `POST run` → id), persist `remote_id`, `deadline_epoch = submitted + PROVIDER_SECONDS`, the presigned result key and geometry, then send one delayed poll message and return **without waiting**.
- **poll** (saved route v4): claim, read the last attempt; check the R2 result key first. If a valid result exists → verify geometry/levels, promote to the canonical raw key, phase `storing-response`, `_after_provider_stage` staging, `ready`. If the provider reports terminal failure or `now >= deadline_epoch` → cancel the remote call best-effort, record the attempt failure, and start the next provider from the route order; if that provider is ElevenLabs, run it synchronously in this invocation; otherwise submit and schedule the next poll. If still pending → schedule the next poll with the elapsed-based delay and return. Never resubmit a provider that already has a persisted attempt; when a submission intent exists but no `remote_id`, fail the job `GLUE_PROVIDER_UNKNOWN` (free, no quota) instead of resubmitting.
- **duplicate deliveries are no-ops**: `_handle_redelivery` currently fails the job with `_finish_terminal` when it finds an in-flight phase. Delete that call; a redelivered generate/poll message, or a second poll already queued, must log `glue.job.redelivered` and return so the single owner finishes. A worker that dies mid-poll leaves `heartbeat_at` stale after `GLUE_CLAIM_STALE_SECONDS = 210`, so the redelivered poll (SQS visibility 900 s) takes the claim and continues.
- **v3 route encountered after deploy**: salvage only — promote a persisted raw response, otherwise fail `GLUE_PROVIDER_UNKNOWN` free.

New `_send_poll(job, delay_seconds)` in the worker (module-level so tests can monkeypatch it): boto3 SQS `send_message(QueueUrl=os.environ["SOW_GLUE_SQS_QUEUE_URL"], DelaySeconds=delay, MessageBody=json.dumps({...,"mode":"poll"}))`. Raise on failure so the current delivery is redelivered.

`db.py` changes:

- `record_provider_contact` stops consuming quota; rename to `record_provider_submission(conn, job, route, *, phase, claim_heartbeat)` with the existing CAS guards (`active`, matching heartbeat, junction snapshot).
- New `switch_to_standard(conn, job, route)`: one serializable transaction that locks the user row, releases the Fast `glue_paid_attempts` row, counts the Standard window, inserts a new reserved Standard row (or returns False when exhausted), and updates the job's `mode`, `paid_reservation_id`, `paid_reservation_state`, and route fields.
- `finish_glue_job_ready` additionally flips the current reservation to `consumed` with `consumed_at=now()` in the same transaction as the take insert/selection.
- `_finish_terminal` releases the reservation for every failure and sets `retry_kind='free'` for audit; no failure consumes quota.
- `cancel`/`markDispatchFailed` continue to release.
- `set_glue_phase` writes the `provider` derived from the route for the UI; no new phase strings are needed (`queued`, `preparing`, `uploading`, `composing`, `storing-response`, `staging`, `ready`, `failed`, `cancelled`).

Refactor `glue_runpod.wait_for_result` into `lookup_result(deadline)`, `read_status(deadline)` and `cancel_remote(deadline)`; submission uses `stage_inputs`/`sign_request` with `window_seconds=PROVIDER_SECONDS` (TTL becomes `PROVIDER_SECONDS + 180 + 60 = 2040 s`, inside the 3600 s presigned URL life). `glue_modal.ModalSampler.poll` already recovers a call across processes via `modal.FunctionCall.from_id` and is reused with a short deadline. ElevenLabs stage keeps the existing 20 s upload / 90 s compose reserves.

Failure policy: every terminal failure is free (no quota), including queue deadlines, refusals, unusable audio, and missing remote ids. A Standard job whose last ElevenLabs attempt refuses fails `GLUE_COPYRIGHT_REJECTED`; a Fast job that was switched to Standard charges the Standard mode only if it becomes ready there.

### 6. Infrastructure and deployment (`delivery/render-worker/deploy/`, `.github/workflows/deploy.yml`)

- Add an inline role policy `sow-glue-self-poll` on `sow-render-worker-role` in `aws-up-glue.sh`: `sqs:SendMessage` and `sqs:GetQueueUrl` on the glue queue ARN (idempotent `put-role-policy`).
- Environment: add `SOW_GLUE_PROVIDER_SECONDS=1800`; remove `SOW_GLUE_SIMDPS_SECONDS`, `SOW_GLUE_ELEVENLABS_SECONDS`, `SOW_GLUE_MODAL_HEDGE_SECONDS`, `SOW_GLUE_PROVIDER`; require `RUNPOD_API_KEY`, `RUNPOD_ENDPOINT_ID`, `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`, `SOW_ELEVENLABS_API_KEY`; validate `60 <= SOW_GLUE_PROVIDER_SECONDS <= 3600`.
- Modal deploy: set `SIMDPS_STARTUP_TIMEOUT_SECONDS=1800` so a queued call is not killed at 5 minutes.
- `src/sow_render_worker/simdps_audio.py`: `STALE_SECONDS = 2100` (the SimDPS handler rejects `submitted_epoch` older than this; 900 would reject a request that queued past 15 min).
- `glue-observability.sh`: add a metric filter for `glue.provider.queued` and an alarm when an active job's `heartbeat_at` is older than 20 minutes (poll chain broken).

### 7. UI: slot table (`ArrangementEditorSheet`, `SongsetBoundaryRows`, new `GlueSlotTable.tsx`)

Create `src/components/songset/GlueSlotTable.tsx` with props `{songsetId, target, fromItemId, toItemId, disabled, onSelectionChange}`. It:

- fetches `glue-slots` on mount/target change and polls every 5 s while any returned slot has `active=true`; pauses on `visibilitychange` hidden; cancels in flight with `AbortController`.
- renders a real `<table>` captioned "Generated Transition" with three rows (empty rows say "Empty"), plus one extra row labelled "In use (older)" when the in-use version is older than the three newest. Columns: Version (`Version {versionNumber} · {beats} beats{ · Fast|Standard}`), Status, Actions.
- status text: `queued` "Waiting to start", provider attempt "Waiting for a GPU ({Modal|RunPod}) · {n} min", `preparing` "Preparing", `uploading` "Uploading song excerpts", `composing` "Creating the Generated Transition", `storing-response`/`staging` "Finishing", `ready` "Ready", `failed` with its error copy, `cancelled` "Cancelled". Include a line "You can leave this page; generation continues in the background."
- actions: ready → Play/Pause (`/api/glues/{takeId}/audio`), `Use` (disabled when already in use or stale), `Delete` (confirmation; disabled with a tooltip when in use); active → `Cancel`; failed → `Retry` (DELETE then POST with the same mode/beats), `Dismiss`.
- generate bar above the table: 2/4/8/16-beat buttons, then `Generate · Fast` and `Generate · Standard` with remaining counts (`Fast 2 left`, `Standard 10 left`), disabled by quota/entitlement/config or when all three slots are occupied. Selecting a length fetches the quote for that length and shows the seconds; Fast shows the "usually finishes on Standard for this recording" hint when `blockedSides` is non-empty but stays enabled.
- header action `Turn off` when a version is in use: PATCH `{glueActiveTakeId: null}` / boundary `{boundary: {target, takeId: null}}`.
- a newly `ready` row never changes the in-use version; it only becomes in use when the user clicks `Use`.

Wire it into `ArrangementEditorSheet.tsx`: replace the whole glue rail section (`data-testid="arrangement-glue"`, toggle, beats group, takes `<select>`, stale card, preview, Generate/Try another, confirm block, job panel, retry blocks) with the table; delete the glue quote loop, `useGlueJob`, and the local job state. Wire it into `SongsetBoundaryRows.tsx`: replace the switch, beats `<select>`, versions `<select>`, status line, and confirm dialog with the table (`target` set, `fromItemId` = first/last item). Remove the sheet's `?glueItem` deep-link? Keep it: it opens the Junction's editor, which now hosts the table.

`SongsetEditorClient.tsx`: keep `handleUpdateGlue` but accept only `glueActiveTakeId: string | null`; drop `glueBeats`/`glueEnabled`; boundary `updateBoundary` accepts `takeId: string | null` only; the table's `onSelectionChange` calls the parent refresh so the render button and duration update.

Completion notice: add `glueActiveCount` to the dashboard/songset list DTO in `src/lib/db/songsets.ts` and render "N generating" on `DashboardSongsetCard` and `SongsetRow`. No email, no browser notifications.

i18n (`src/lib/i18n/messages/glue.ts`, both locales): add the slot/status/action/mode/quota/error keys above, remove `glue.takes.*`, `glue.job.*`, `glue.state.*` obsolete keys, and keep the existing no-jargon test passing (no "glue", "take", "job", "descriptor", "provider", "prompt" in user strings).

### 8. Render preflight and snapshot

`buildGlueRenderPreflight` (`src/lib/db/songsets.ts`) keeps its contract: block any Junction/Intro/Outro with a live in-use take that is missing, not ready, or stale. Source the values from the new `selectedTake` (including its per-take staleness) and delete the `GLUE_RETRY_PAID`, `GLUE_RETRY_PROCESSING_FREE`, `GLUE_WORKER_FAILED`, `GLUE_ACTIVE_JOB`, and `GLUE_QUOTA_EXHAUSTED` reason paths and their copy: an active or failed request no longer affects rendering, and a target with no in-use version simply has no Generated Transition. Keep only the reasons still reachable (`GLUE_STALE_SNAPSHOT`, `GLUE_NOT_READY`, unsaved-draft), and delete any tempo/analysis/arrangement reason whose path becomes unreachable with its tests. The frozen `glue_transitions` snapshot is unchanged (take id, R2 key, seconds). `RenderForm` loses the free/paid retry buttons; its links to the Junction editor stay.

### 9. Clean cutover (delete, do not alias)

Delete `src/hooks/useGlueJob.ts`, `watchGlueJob` and the SSE-related client helpers in `src/lib/glue/client.ts`, `src/app/api/glue-jobs/[id]/events/route.ts`, the six old rail handler tests, `FakeEventSource` helpers, `glueTakeVersionLabel` (replaced by `version_number`), `takeMode`/`GlueTakeMode`, `isGpuFallbackEnabled`, `gpuFallback` quote branching, the deprecated `credits`/`estimate` fields, `glue_CASCADE` timing constants, and the dead `db.insert_glue_take`. Worker: delete `glue_cascade.py` (`_run_cascade`, v2/v3 route handling, `Timing`, `GPU_ORDER`, hedge logic) and its tests, `SOW_GLUE_PROVIDER`, `_run_contacted_simdps`, and the `take_mode` field in `db.GlueJob`. Update `vercel.json` and `deployment/vercel-glue-routes.test.ts` for the removed/added routes.

### 10. Docs

Add `docs/adr/0019-async-generated-transitions.md` (submit-and-poll, per-provider 30 min, quota on success), `0020-three-slot-generated-transitions.md` (slot scope/cap, per-slot length, purge, failed-slot retention, version numbering), `0021-fast-and-standard-generation.md` (orders, 2/10 quotas, flag, Fast→Standard switch). Add a supersession note to `0017` and update `0014`'s retention consequence. Update `CONTEXT.md` per the domain section and `docs/glue-operator-runbook.md` (poll chain, attempt trail, new failure policy).

## Critical files & anchors

- `delivery/webapp/src/lib/glue/jobs.ts` — every job transition, admission locks, quota claim/release, dispatch; the only writer of job rows.
- `delivery/webapp/src/lib/glue/resolve.ts` — the single readiness/slot projection consumed by the editor, quote, and render preflight.
- `delivery/webapp/src/db/schema.ts` — glue tables and migration-only CHECKs; must match `0032` exactly.
- `delivery/render-worker/src/sow_render_worker/glue_jobs.py` + new `glue_delivery.py` — `execute_glue_job` claim/heartbeat/staging shell and the `generate`/`poll` split; `glue_delivery.py` replaces `glue_cascade.py` with provider order, 30-minute deadlines, poll scheduling, attempt trail.
- `delivery/render-worker/src/sow_render_worker/db.py` — claim/heartbeat CAS, provider submission, mode switch, quota-on-ready.

## Verification

Prerequisites: `cd delivery/webapp`, `pnpm install` already done; worker tests use `uv run`; Postgres smoke needs the test database from `vitest.postgres-smoke.config.ts`.

1. Worker, new behavior proof: `cd delivery/render-worker && uv run --extra dev pytest tests/test_glue_delivery.py -v`. Cases and expected observables:
   - `test_generate_returns_after_scheduling_poll`: fake Modal that never completes → `execute_glue_job` returns with phase `composing`, one `_send_poll` call, and no `ready`.
   - `test_poll_success_consumes_quota_once`: fake result in R2 → one `ready` write, reservation `consumed`, exactly one take insert.
   - `test_poll_deadline_advances_and_cancels`: clock past 1800 s → Modal cancelled, RunPod submitted, poll scheduled.
   - `test_fast_refusal_switches_to_standard`: ElevenLabs copyright → fast reservation `released`, a `standard` reservation inserted, next provider Modal.
   - `test_fast_refusal_with_no_standard_quota_fails_free`: failure code `GLUE_DAILY_LIMIT`, no consumed quota.
   - `test_redelivery_never_resubmits`: persisted attempt without `remote_id` → `GLUE_PROVIDER_UNKNOWN`, no provider call.
2. Worker regression: `cd delivery/render-worker && uv run --extra dev pytest tests/ -v`.
3. Webapp unit/API: `cd delivery/webapp && pnpm test`. New/updated tests:
   - `src/test/lib/glue/quota-mode.test.ts`: reserved rows reduce remaining; modes independent; exemption.
   - `src/test/api/glue-slots.route.test.ts`: payload shape, auth, 404.
   - `src/test/api/glue-jobs.create.route.test.ts`: `beats`/`mode` accepted, `takeMode` rejected, 409 `GLUE_SLOTS_FULL`, 429 `GLUE_IN_FLIGHT_LIMIT`, 403 `GLUE_FAST_DISABLED`.
   - `src/test/api/glue-jobs.purge.route.test.ts`: in-use 409, active 409, R2 deletes the three keys, failed dismiss.
   - `src/test/components/songset/GlueSlotTable.test.tsx`: three rows, two concurrent in-flight versions at 4 and 8 beats, quota labels, `Use` PATCH sets `glueActiveTakeId`, delete disabled in use, retry replays mode+beats.
   - `src/test/db/schema.test.ts` and `src/test/lib/i18n/glue.test.ts` updated.
4. Postgres smoke: `cd delivery/webapp && npx vitest --config vitest.postgres-smoke.config.ts`. Expected: reserved+consumed windows, 3-slot cap under concurrent creates, version numbers monotonic per Junction.
5. Manual UI (follow `AGENTS.md` test-user recipe; server on 8080): open a two-item Songset editor, choose 4 beats → `Generate · Standard`, then 8 beats → `Generate · Standard`, confirm two rows show `Waiting for a GPU` and the editor remains usable; after completion both rows show `Ready`; play each; `Use` one and confirm the duration and render button update; delete the non-used version; attempt to delete the used version and see it blocked; enable render and confirm `GLUE_NOT_READY` disappears only when a version is in use.
6. Async proof against the real stack: query `select phase, provider_context_json from glue_jobs where id=...` immediately after the POST; `provider_context_json.attempts[0].provider` is `modal`, the Standard invocation's CloudWatch duration is under 60 s, and the phase advances on a later poll invocation.
7. `graphify update .` after code changes.

## Assumptions & contingencies

- Modal call handles are recoverable from a later invocation (`FunctionCall.from_id`; confirmed in Modal docs). If a Modal call id is missing or unreadable, the attempt is recorded failed and the next provider starts; no resubmission.
- RunPod's request TTL (`executionTimeout=180 s`, `ttl = PROVIDER_SECONDS + 240 s`) accepts a 30-minute queue wait. If RunPod caps queue time below 30 minutes, the attempt ends early and the next provider starts; that is acceptable.
- `SIMDPS_STARTUP_TIMEOUT_SECONDS` accepts up to 3600 s; deploy sets 1800. If Modal rejects the value, set 3600 as the fallback.
- Deployment order: apply migration `0032` → deploy worker/Lambda env+IAM → deploy webapp. A request from the old webapp bundle during that window is rejected (`GLUE_INVALID_REQUEST`); this is accepted at single-operator scale.
- A Fast job whose ElevenLabs attempt fails for any reason is switched to Standard at that moment; if the Standard window is already full the job fails `GLUE_DAILY_LIMIT` free and the Fast reservation is released.
- Deleting a slot deletes its audio from R2; an R2 failure returns 502 and leaves the row intact so the action can be retried.
- Deleting a version after a render was enqueued but before it starts will fail that render (the frozen snapshot still names the deleted take's key). Delete does not scan render snapshots; the user re-runs the render. Accepted as a rare, self-inflicted, recoverable action.
- Cancel is allowed in any non-terminal phase and is free; the provider call may complete after cancellation and its unread object stays under the `glue-simdps-tmp/` prefix, which the runbook's one-day lifecycle rule clears (no charge to the user).
- The QA account (user id 15) remains exempt from both quotas.
- Legacy data may already hold more than three non-dismissed jobs for one target. The table shows the newest three plus the in-use version; generation stays blocked (`GLUE_SLOTS_FULL`) until the user purges down to three. Version numbers continue from the backfilled maximum.
