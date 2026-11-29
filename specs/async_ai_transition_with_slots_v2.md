# Async Generated Transitions with three version slots — v2

## Context

Revise `specs/async_ai_transition_with_slots.md` without modifying it. Deliver this document as `specs/async_ai_transition_with_slots_v2.md`; do not implement the feature or change any other existing plan.

Generated Transitions become asynchronous, with at most three active/ready versions per Junction, Songset Intro, or Songset Outro. Standard is Modal → RunPod only; Fast is ElevenLabs-only and never silently falls back. Users can leave the editor, discover completion from songset summaries or unread notifications, audition a candidate in context without selecting it, explicitly `Use` it, and permanently remove unwanted audio without invalidating an already-created Render.

The original plan's unsafe render deletion, selection-driven invalidation, unstable Intro/Outro identity, non-atomic retry, synchronous GPU waits, and unrecoverable initial-dispatch gap are removed. Cancellation behavior is unchanged in this revision.

## Approach

### 1. Domain model and terminology

Write these decisions into `CONTEXT.md` during implementation; keep the glossary free of schema and delivery details:

- **Glue Slot**: one of at most three positions at a stable generation target, occupied by an active request or retained ready Generated Transition Version. Failed, cancelled, and dispatch-failed requests are dismissible history and do not consume a slot. User-facing copy says “versions”, never “slots”.
- **Generated Transition Version**: one active request or ready Glue Take at a Junction, Songset Intro, or Songset Outro. A ready version has its own beats/length and becomes effective only through `Use`; completion never changes the in-use version.
- **In-use Version**: the ready, non-stale version used by Audition and Render. `Turn off` clears the selection without deleting the version. A stale in-use version remains listenable but cannot be rendered.
- **Fast Generation**: ElevenLabs only. Failure ends the request without consuming its daily allowance; it never submits Modal or RunPod work.
- **Standard Generation**: Modal followed by RunPod only, sequentially, with at most one submission to each. ElevenLabs is never a Standard provider.
- **Glue Take**: the immutable staged result of a Glue Job. User deletion tombstones the take and deletes its library audio; it no longer implies indefinite audio retention.
- **Glue Job**: one generation request with one immutable generation mode, one quota reservation, one seed, and at most one resulting Glue Take. Quota is consumed only when the take becomes ready.
- **Glue Completion Notice**: an ephemeral unread ready/failed notice linking to its target. Opening it removes the notice; durable state remains on the target.
- Merge the duplicate **Songset Item** glossary entries and remove `slot` from its `_Avoid_` list. “Slot” is reserved for Glue Slot internally; UI copy still avoids it.

Target identity is stable and independent of musical validity:

```text
Junction:    (songset_id, target='junction', from_item_id)
Songset Intro: (songset_id, target='intro')
Songset Outro: (songset_id, target='outro')
```

`boundary_item_id` records which item an Intro/Outro version was generated against; it is not identity. Reordering or replacing that item makes affected versions stale, not invisible or renumbered.

### 2. Expand/contract schema and migration

Use the next free ordinals, `0033_async_glue_slots_expand.sql` and `0034_async_glue_slots_contract.sql`; `0032_rename_video_templates.sql` already exists. Mirror changes in `delivery/webapp/src/db/schema.ts`, Drizzle snapshots/journal entries 33/34, and `src/test/db/schema.test.ts`.

Implement expand schema changes in `schema.ts`, run `cd delivery/webapp && npx drizzle-kit generate`, and rename its generated SQL to `0033_async_glue_slots_expand.sql` while retaining the generated journal/snapshot. Apply any SQL-only CHECK/partial/expression indexes by editing that generated file before testing it. After the first deploy commit and provider/worker drain, implement the 0034 contract changes in `schema.ts`, run the same generate command again in the second deploy commit, and rename that generated SQL to `0034_async_glue_slots_contract.sql`; this yields distinct snapshots/journal entries 33 and 34 while the existing workflow applies only each commit’s pending migration.

**0033 — expand, backfill, and preserve old readers/writers:**

- `glue_jobs.mode text NOT NULL DEFAULT 'standard'`, `CHECK (mode IN ('fast','standard'))`.
- `glue_jobs.version_number integer`, backfilled with `row_number() over (partition by songset_id, target, coalesce(from_item_id,'') order by created_at,id)`; `CHECK (version_number >= 1)`. New code always writes it. Its NOT NULL constraint arrives in 0034 after old servers drain.
- Unique index `uq_glue_jobs_version` on `(songset_id,target,coalesce(from_item_id,''),version_number)`. Version numbers include dismissed history and never repeat; they are internal ordering/audit values, not displayed as “Version 14”.
- `glue_jobs.dismissed_at timestamptz NULL`, with `CHECK (dismissed_at IS NULL OR active=false)`. Dismissal hides history or a purged ready version; it does not rewrite terminal phase.
- `glue_jobs.next_poll_at timestamptz NULL`, indexed partially with `idx_glue_jobs_poll_due ON (next_poll_at) WHERE active`. This is the durable polling schedule, not a heartbeat substitute.
- `glue_jobs.pending_take_id uuid NULL`. Persist this once, before uploading staging audio, so every retry derives the same temporary key, canonical take key, and take id. It is cleared only after the take is linked, or retained for terminal cleanup/audit.
- `glue_takes.purged_at timestamptz NULL` and `glue_takes.audio_bytes bigint NULL`, backfilled from `metrics_json.audioBytes` where present; keep the take row as a tombstone so audit metadata and legacy foreign keys survive. New staging persists both byte length and SHA-256 before a take can become ready.
- `glue_paid_attempts.mode text NOT NULL DEFAULT 'standard'` with the same mode check. Keep `UNIQUE(glue_job_id)`: one immutable-mode reservation per job; there is no Fast→Standard switch.
- Add `idx_glue_paid_attempts_user_mode_window ON (user_id,mode,state,created_at DESC,consumed_at DESC)`.
- Release phantom reservations before reservations enter quota accounting: set `state='released',released_at=now()` where state is `reserved` and `glue_job_id` is null or no matching active job exists.
- Replace `glue_jobs_target_items_check` in the same migration so Intro/Outro rows allow `boundary_item_id IS NULL` while still requiring Junction `from_item_id`/`to_item_id`; then add the nullable FK from `glue_jobs.boundary_item_id` to `songset_items.id ON DELETE SET NULL`. The old CHECK would otherwise reject the FK’s null. A missing boundary item is stale input, not a target rename, and blocks all new generation/staging until a new current-boundary job is created.
- Create `glue_notifications`: `id uuid PRIMARY KEY`, `job_id uuid NOT NULL UNIQUE REFERENCES glue_jobs(id) ON DELETE CASCADE`, `user_id bigint NOT NULL REFERENCES "user"(id) ON DELETE CASCADE`, `songset_id text NOT NULL REFERENCES songsets(id) ON DELETE CASCADE`, `kind text NOT NULL CHECK (kind IN ('ready','failed'))`, `created_at timestamptz NOT NULL DEFAULT now()`, and an index on `(user_id,created_at DESC)`. There is no read/history column: opening a notice deletes it.
- Keep `take_mode` and `uq_glue_jobs_active_per_user` during expansion so old code remains functional, but `ALTER glue_jobs.take_mode SET DEFAULT 'new-take'` so the new webapp can omit that column safely. Old servers continue writing it explicitly; the compatible worker ignores it.

**0034 — contract after the compatible worker and new webapp server are deployed:**

- Backfill any `version_number IS NULL` rows created by old servers during the expansion window: per stable target, add each row’s `row_number() OVER (ORDER BY created_at,id)` to the maximum already-assigned version, ordered with null versions last. Never renumber an existing version. Then set `version_number NOT NULL` and assert no nulls remain.
- Drop `uq_glue_jobs_active_per_user`; retain the existing `(user_id,active,created_at)` index for the six-Standard-request check rather than adding a duplicate partial index.
- Drop `take_mode` and `glue_jobs_take_mode_check` only after the worker no longer reads them and the webapp no longer writes them.
- Do not drop `expected_from_updated_at`, `expected_to_updated_at`, or `boundary_revision` in this revision. New writes populate them for legacy compatibility, but generation guards no longer use selection timestamps/revisions as musical identity.

No `glue_slots` table: the job row remains the request/version wrapper and `resulting_take_id` reaches its ready take.

### 3. Mode-aware quota and admission

In `src/lib/glue/quota.ts`, export:

```ts
export type GlueMode = "fast" | "standard";
export const GLUE_FAST_DAILY_LIMIT = 2 as const;
export const GLUE_STANDARD_DAILY_LIMIT = 10 as const;
export const GLUE_STANDARD_IN_FLIGHT_LIMIT = 6 as const;
export interface GlueModeQuota { limit: number; used: number; remaining: number; resetAt: string | null }
export interface GlueQuota { fast: GlueModeQuota; standard: GlueModeQuota }
```

For each mode, count consumed rows by `consumed_at` and reserved rows by `created_at` in the rolling last 24 hours. `resetAt` is the earliest counted timestamp +24 h, present only at zero remaining; recompute it after reserve/consume/release rather than persisting it. Existing consumed history backfilled as Standard therefore consumes up to five of the new ten Standard slots until it ages out. User 15 remains exempt from both modes.

Rework `createJobAtomically` in `src/lib/glue/jobs.ts`:

1. Use the existing serializable transaction and lock the user row first. All per-user generation creation, selection, retry, deletion, and Songset/Item deletion paths acquire this same lock, making version allocation, cap checks, JSON selection pointers, and deletion mutually exclusive without cross-user blocking.
2. Recompute the descriptor from current recordings, arrangements, adjacency/boundary eligibility, incoming tempo, and the requested `beats`. Do not require an existing in-use version. If the caller supplied `expectedDescriptorKey`, mismatch returns `inputs-changed`.
3. Count non-dismissed jobs at the stable target whose phase is active or whose resulting take is ready and unpurged. `>=3` returns `{kind:"slots-full"}`. Failed, cancelled, and dispatch-failed history do not count. Legacy targets already above three remain visible and deletable but admit nothing until below three.
4. For Standard only, count active Standard jobs for the user; `>=6` returns `{kind:"in-flight-limit",used:6,limit:6}`. Fast is bounded by its own reservations and target capacity.
5. Check configuration for the selected mode and its remaining quota; reserve exactly one row of that mode. Standard requires configured Modal and RunPod credentials; Fast requires the ElevenLabs key and no known ElevenLabs-blocked excerpt.
6. Allocate `version_number=max(version_number)+1` across all target history, retain the independent per-descriptor `take_ordinal`, and insert `phase='queued',active=true,heartbeat_at=NULL,next_poll_at=now()+60 seconds`. The normal initial SQS generate delivery is immediate; `next_poll_at` is its recovery deadline, not a reason to delay that delivery. The durable due time allows the sweeper to recover a crash between job commit and initial SQS send.

Remove the free “initial take” path, `takeMode`, and the `active-job` admission classification. Idempotent replay remains keyed by `(userId,clientRequestId)`; it returns the persisted outcome and never creates another reservation. A deleted ready take is a purged tombstone, so replay never fabricates a new take.

Keep the existing dispatch-failed/redispatch path for a proven-uncontacted initial delivery. The sweeper also redelivers due queued jobs automatically; no transactional outbox table is needed.

### 4. One songset-level slot projection and API

Refactor `src/lib/glue/resolve.ts` around the following wire types:

```ts
export interface ResolvedGlueSlotTake {
  id: string; seconds: number; createdAt: string;
  status: "ready" | "check"; stale: boolean;
}
export interface ResolvedGlueSlot {
  jobId: string; mode: GlueMode; beats: GlueBeats;
  phase: GlueJobPhase; active: boolean; elapsedSeconds: number;
  createdAt: string; errorCode: string | null; errorDetail: string | null;
  take: ResolvedGlueSlotTake | null; inUse: boolean;
}
export interface ResolvedGlueTargetSlots {
  target: GlueTarget; fromItemId: string; toItemId: string | null;
  inUseTakeId: string | null;
  versions: ResolvedGlueSlot[];
  history: ResolvedGlueSlot | null;
  unavailableReason: GlueUnavailableReason | null;
}
```

`GET /api/songsets/[id]/glue-slots` is owner-authenticated, `no-store`, and takes no target query. It returns `{songsetId,targets:ResolvedGlueTargetSlots[],quota:GlueQuota}` for every current Junction plus Intro and Outro. One read eliminates three independent pollers and contradictory quota snapshots.

For each target:

- Query active/ready versions by stable target identity, not the current `boundary_item_id`. Include every retained legacy version if migration left more than three; pin the in-use version first, then order newest first.
- Return only the newest non-dismissed unsuccessful (`failed`, `cancelled`, or `dispatch-failed`) job as `history`. Dismissal of older history remains supported by id but does not clutter the UI.
- Recompute each take’s descriptor using that take’s own `descriptor_json.beats`. `take.stale` is independent of other versions. `selectedTake` in the existing Junction/Render projection remains null when stale; expose the stale in-use row separately through `inUseTakeId` and its slot so stale audio cannot leak into Audition or Render.
- Derive enablement solely from `inUseTakeId`; do not add a parallel `enabled` response field. Keep `glue_enabled` only as a server-maintained compatibility cache.
- Remove embedded quote, `availableTakes`, `staleTake`, and `activeJob` from `ResolvedGlueJunction`; use this target projection for the editor and the selected-take projection for duration/preflight.
- Do not expose provider names, signed URLs, prompts, descriptors, or remote ids in this API. Operator provider attribution reads the persisted route.

`GET /api/songsets/[id]/glue-quote` requires `fromItemId`, `target`, and `beats`; it no longer requires `glueEnabled` or selection timestamps. Return target identity, descriptor key, seconds, and per-mode availability:

```ts
{ target, fromItemId, toItemId, descriptorKey, beats, seconds,
  fast: { available, reason: "quota"|"not-configured"|"recording-blocked"|null,
          remaining, limit, resetAt },
  standard: { available, reason: "quota"|"not-configured"|null,
              remaining, limit, resetAt } }
```

`blockedSides` is resolved into `fast.reason='recording-blocked'`; Fast is disabled for a known copyright/too-short rejection. It never blocks Standard.

`POST /api/songsets/[id]/glue-jobs` uses this strict body:

```ts
{ fromItemId, target?: "junction"|"intro"|"outro", beats: 2|4|8|16,
  mode: "fast"|"standard", clientRequestId: string,
  expectedDescriptorKey?: string }
```

Remove `takeMode`, `expectedFromUpdatedAt`, and `expectedToUpdatedAt`. Return `202 {jobId,status}` for an accepted new request and the persisted status for a replay. Extend the closed `GLUE_ERROR_CODES` and `GLUE_ERROR_MESSAGE_KEYS` maps together with their HTTP status map, English and Traditional Chinese copy, and tests for every emitted code: `GLUE_SLOTS_FULL` 409, `GLUE_IN_FLIGHT_LIMIT` 429 with `{used,limit}`, mode-specific `GLUE_DAILY_LIMIT` 429, `GLUE_VERSION_IN_USE` 409, `GLUE_SNAPSHOT_COPY_FAILED` 503, and `GLUE_SNAPSHOT_METADATA_MISSING` 409. Reuse the existing `GLUE_ACTIVE_JOB` instead of introducing `GLUE_JOB_ACTIVE`. Assert that every code in the union has a non-generic message key and expected status. There is no `glue_fast_enabled`, entitlement flag, or `GLUE_FAST_DISABLED`.

### 5. Explicit selection, retry, dismissal, and deletion

**Selection.** In `PATCH /api/songsets/[id]/items`, remove client writes to `glueEnabled` and `glueBeats`; accept `glueActiveTakeId:string|null` as the complete Generated Transition patch. Under the user lock, lock the take `FOR SHARE`, require owner, `status='ready'`, `purged_at IS NULL`, staged key, positive seconds, and `metrics_json.audioSha256`. Recompute and byte-compare its descriptor at its own beats against current inputs.

- A take id writes `glue_enabled=true`, `glue_beats=<take beats>`, and `glue_active_take_id=<take id>`.
- Null writes `glue_enabled=false,glue_active_take_id=null` and retains `glue_beats` as an inert default.
- Refresh the editor’s full duration/render state after the PATCH; the current item-only echo is insufficient.

For `PATCH /api/songsets/[id]`, boundary input is `{boundary:{target,takeId:string|null}}`; accept null in the Zod schema. A take id validates the same readiness tuple and writes enabled/beats/takeId plus its descriptor selection. Null clears enabled/takeId and every `selections` value equal to that take while retaining inert beats. Update `src/lib/glue/boundaries.ts` so null is not skipped.

Selection and `Turn off` must not invalidate other active jobs. Remove item `updated_at`, boundary `enabled`, boundary `beats`, and selection `revision` from worker submission/revalidation guards. Musical identity is descriptor equality + current adjacency/boundary item + the job’s own beats. Worker `_rebuild_junction` and `_rebuild_boundary` must read beats from `job.descriptor_json`, never `songset_items.glue_beats` or selected boundary settings.

**Free recovery before Retry.** A terminal unsuccessful job with `retry_kind='free'` and a durable raw response keeps the existing free recovery path: expose `Finish` in the UI, backed by the existing `retryGlueProcessing`/`resumeGlueJob` behavior. It reuses the same job identity, consumes no reservation or quota, rechecks active staging ownership and current descriptor, and either stages the persisted response or remains failed with an actionable stale-input message. Do not hide this behind a new paid Retry.

**Retry.** Add `POST /api/glue-jobs/[id]/retry` with strict body `{clientRequestId}` only for a failed or cancelled owner job that has no free-recoverable raw response, or when the user explicitly requests a fresh generation. In one admission transaction, derive current inputs at the old job’s mode/beats, perform quota/cap/configuration checks, insert the new job with a fresh version number and reservation, and mark only the old history row dismissed. If validation, admission, or insert fails, the old row and its mode/beats context remain. Never implement Retry as DELETE followed by POST. Dispatch-failed uses the existing same-job redispatch route because no provider outcome exists.

**Dismiss.** `DELETE /api/glue-jobs/[id]` on failed/cancelled/dispatch-failed history with no resulting take and no retained raw/staged object sets `dismissed_at=now()` and returns `{jobId,dismissed:true}`. If a terminal unsuccessful job has a durable raw response or pending staged object, the same endpoint first deletes those idempotently under the user lock, then dismisses the history and returns `{jobId,purged:true}`; the UI labels this case `Delete` rather than pretending it is only hidden. Dismissal deletes that job’s unopened notification in the same transaction. Cancelled history never consumes one of the three slots. Existing cancellation rules and provider behavior are otherwise untouched.

**Delete a ready version.** Keep this on `DELETE /api/glue-jobs/[id]`:

1. Under the user lock, lock job/take rows and reject active jobs with the existing `GLUE_ACTIVE_JOB` 409. Reject any reference from the user’s `songset_items.glue_active_take_id`, any Songset boundary `takeId`/`selections`, or legacy `glue_jobs.active_take_id` with 409 `GLUE_VERSION_IN_USE`. The UI explains “Turn off this version before deleting it”; do not use a tooltip-only disabled control.
2. Add `R2Client.deleteObjects(keys)` with `DeleteObjectsCommand` in `src/lib/r2/client.ts`; deduplicate null/empty keys. Delete `take.r2_key`, take raw-response key, and job raw-response key, plus any result key recorded on the job’s winning attempt. Treat both thrown errors and every per-key `DeleteObjects.Errors` entry as failure even when HTTP succeeds. S3/R2 deletion is idempotent, so retry after partial deletion is safe.
3. On R2 failure, roll back DB changes and return 502 with retryable copy. Do not claim multi-key atomicity: some objects may already be absent, but the take/job remain and retry completes the purge.
4. On success, set `take.purged_at=now()`, `job.dismissed_at=now()`, and delete that job’s `glue_notifications` row in the same transaction; keep job/take rows for audit. Return `{jobId,purged:true}`. Selection, playback, resolver, and render-source validation reject purged takes.

Fix staging before enabling deletion. Before uploading audio, allocate and persist `glue_jobs.pending_take_id`. Upload the staged WAV to `glue-simdps-tmp/staged/{userId}/jobs/{jobId}/{pendingTakeId}.wav`, which is inside the one-day lifecycle prefix. When the provider result is verified, `record_staged_take` checks active staging ownership and descriptor validity, uses that same take id, copies the temporary WAV to the canonical `glues/{userId}/.../take-{pendingTakeId}.wav` with a same-bucket `CopyObjectCommand`, verifies byte length, consumes quota, links `resulting_take_id`, marks ready, inserts the notice, and clears `pending_take_id` in one transaction. Every crash-retry reuses the same pending id and keys, so insertion and copy are idempotent. If ownership is refused or finalization fails terminally, delete both the temporary and derivable canonical keys; active recovery repeats or cleans the same keys after a crash. A hard crash therefore cannot orphan an unseen staging object: the temporary key is lifecycle-bounded and the canonical key is derivable from the job’s persisted pending id until ready commit. Songset/Item deletion includes both keys for jobs it cancels.

Finalization, free recovery, and any legacy drain path must not call `select_glue_take_for_junction` or `select_glue_take_for_boundary`; completing a job creates a ready version but never changes the in-use pointer. Existing in-use pointers from before rollout remain untouched, and only an explicit `Use` changes selection. Every terminal failure releases only `paid_reservation_id` where state is `reserved`, regardless of `provider_contacted`; consumed rows are immutable.

For Songset/Item deletion, acquire the user lock and collect every affected job/take/raw/pending key before any cascade. Set every affected active job to `cancelled,active=false,next_poll_at=NULL,heartbeat_at=NULL,dismissed_at=now()` and release its reservation by id. Do not add provider cancellation to this revision; remote work may finish, but the worker’s active/ownership checks reject late finalization. Delete the collected unreferenced R2 objects first using the same per-key-error-aware idempotent protocol; on any R2 failure roll back DB changes, return 502, and retain all rows/keys needed to retry. Then dismiss other Junction history, delete their notifications, purge only takes not referenced elsewhere, mark reservations released, and perform the existing FK cascades in the same transaction. Consumed `glue_paid_attempts` rows survive with `glue_job_id=NULL` as immutable quota history; no row may remain `state='reserved'`. Existing Render jobs are safe because their Glue audio is render-owned, and concurrent Render creation is serialized by the user lock, so deletion need not be refused merely because a Render references the Songset. For Intro/Outro, deleting/replacing a boundary item leaves its stable-target jobs visible and stale rather than dismissing or renumbering them. Never delete a shared take still referenced by another target. The sweeper selects only `active=true`, so detached/dismissed jobs cannot be redelivered.

Duplicating a Songset Item copies an in-use take only when its descriptor is valid for the copied Junction at the take’s beats. Otherwise copy with no in-use take rather than creating a stale selection the user did not choose.

### 6. Render-owned audio snapshots

A frozen Render must not depend on the later existence of a library take row or object.

In `createRenderJob`/`createRenderGlueSnapshot` (`src/lib/render/job-manager.ts`, `src/lib/db/songsets.ts`):

1. Validate every selected take at its own beats under the user lock and take `FOR SHARE` locks, using the same ready/non-purged/checksum contract as `Use`. If `audio_bytes` is null on a legacy ready take, `HeadObject` its current staged WAV, require a positive length, and persist that value under the same lock before continuing; missing/invalid audio returns `GLUE_SNAPSHOT_METADATA_MISSING`. Existing valid takes therefore need no regeneration.
2. Add same-bucket `R2Client.copyObject(sourceKey,destinationKey)` using `CopyObjectCommand`. For each selected take, copy its staged WAV to `renders/{renderJobId}/glue/{takeId}.wav` before inserting the Render. `HeadObjectCommand` must confirm destination byte length equals the validated source `audio_bytes`; if S3/R2 returns a checksum/ETag, require it to agree with the known SHA-256/MD5 as applicable, and never interpret an arbitrary multipart ETag as SHA-256. The render worker’s download remains the definitive full-SHA-256 verification before mixing.
3. Store the render-owned key in `render_jobs.glue_transitions.r2_key`. Keep `take_id` as audit identity and include `seconds`, `sha256`, and `audio_bytes`; no live take lookup is required afterward.
4. If any copy/verification fails, create no Render, roll back the DB transaction, best-effort delete copies already made for that uncommitted render id, and return 503 `GLUE_SNAPSHOT_COPY_FAILED`. Deletion of the source waits on the user/take locks until this transaction ends; afterward it is safe because the snapshot names only the copy.

In `delivery/render-worker/src/sow_render_worker/pipeline.py`, `load_render_glue_clips` validates the self-contained snapshot, current item order/timestamps, byte length, and SHA-256, then downloads `entry.r2_key`. Remove `get_glue_take_by_id` and all comparisons against current take status, descriptor, staged key, or seconds from the render path. Never silently substitute an ordinary transition.

Add `R2Uploader.delete_render_glue_artifacts(render_job_id)` in the worker: list only the exact prefix `renders/{renderJobId}/glue/`, then delete the returned keys through the existing bounded R2 client. In `execute_render_pipeline`, call it on the already-cancelled/start-claim early-return path and from cancellation/failure handlers (including `MemoryError`) after terminal DB handling; log cleanup failure without masking the original result. Add equivalent prefix-scoped deletion to the webapp’s initial render-dispatch failure handler after `failRenderJob`. Do not delete successful Render outputs, and do not claim an existing deletion path that is not present. A source version may be deleted immediately after successful Render creation, including before the worker starts.

Preflight uses the in-use selected take, not quota, active jobs, or the legacy `glue_enabled` flag. Keep only reachable stale/not-ready/unsaved-draft reasons. In `RenderForm`, remove paid/free provider retry controls and rewrite Disable to `{glueActiveTakeId:null}` or `{boundary:{target,takeId:null}}`; otherwise the new strict schemas leave Render permanently blocked.

### 7. Durable asynchronous provider delivery

Replace `glue_cascade.py` with `glue_delivery.py`; keep `glue_jobs.py` as claim/heartbeat/staging orchestration and reuse provider/storage primitives. The entrypoint remains:

```python
execute_glue_job(job_id, user_id, conn, lambda_context=None, mode="generate", ...)
```

where delivery `mode` is `generate`, `poll`, or legacy `staging`; call the job’s persisted mode `generation_mode` internally. `lambda_handler` accepts `poll` and a new direct scheduler event described below.

```python
PROVIDER_ORDERS = {
    "standard": ("modal", "runpod"),
    "fast": ("elevenlabs",),
}
PROVIDER_SECONDS = 1800
POLL_INTERVAL_SECONDS = 60
RUNPOD_EXECUTION_SECONDS = 300
MODAL_STARTUP_SECONDS = 600
RUNPOD_STARTUP_SECONDS = 600
PRESIGN_SECONDS = 3600
SIMDPS_STALE_SECONDS = PROVIDER_SECONDS + MODAL_STARTUP_SECONDS + 300  # 2700
```

No ElevenLabs call is reachable from Standard. Fast runs the existing synchronous ElevenLabs upload/compose/staging path once; its 20 s upload and 90 s compose values are internal budgets, not provider guarantees. Any Fast failure is terminal and free; the UI offers a separate Standard generation. If a recovered invocation crashed before `provider_contacted`, it may safely resume preparation; after provider contact with no durable raw response, mark failed/free rather than retrying ElevenLabs. A durable raw response resumes free staging. The sweeper sends Fast recovery through `generate`/`staging`, never Standard’s `poll` route.

For Standard `generate`:

1. Claim a queued job immediately regardless of its future recovery `next_poll_at`, provided `heartbeat_at` is null or older than 210 seconds; the initial SQS message must not wait for the recovery deadline. Set `heartbeat_at=now()` but leave `next_poll_at` as the crash-recovery anchor until provider intent is persisted. Then revalidate descriptor/adjacency at the job’s beats and prepare/upload canonical inputs using existing excerpt/geometry code.
2. Persist a complete v4 route and submission intent with `next_poll_at=now()+60` before the provider HTTP call. Use Modal `.spawn()` only. Keep the generate heartbeat until the submission outcome is persisted, so the sweeper cannot poll an actively submitting job. If a route already exists after a crash, poll/salvage it rather than submitting again.
3. Submit Modal and persist its `remote_id`. If an id is returned, atomically set `next_poll_at=now()+60,heartbeat_at=NULL`; if the acknowledgement is lost, leave the route’s due time and let the later poll check the deterministic R2 result key until deadline rather than failing early or resubmitting. Return after this state is durable; never sleep waiting for GPU completion.

For `poll`, replace the generate-oriented `claim_glue_job` branch with an explicit scheduled-poll claim:

1. An idle between-poll job has `heartbeat_at IS NULL` and a future `next_poll_at`; a completed invocation therefore cannot be mistaken for a crashed owner. Claim requires `active=true`, `next_poll_at IS NOT NULL AND next_poll_at<=now()`, and `(heartbeat_at IS NULL OR heartbeat_at<now()-210 seconds)`. In one UPDATE, set `heartbeat_at=now()` and `next_poll_at=NULL`, then return the claimed row. A future-due idle job, fresh running owner, terminal row, and duplicate message all return without side effects.
2. Check the deterministic R2 result first. A transient R2/provider transport error leaves the attempt pending; it does not advance providers. A valid result is geometry/level-verified, promoted to the canonical raw key, staged, linked as the one resulting take, and marked ready with quota consumed and a ready notice in one finalization transaction. If inputs became stale, finish failed/free with no ready notice and retain the canonical raw response for 24 hours before lifecycle cleanup; if finalization fails after a durable raw response, leave `storing-response`/`staging` due for the existing free staging recovery instead of resubmitting or consuming quota. For every new Fast/Standard job, store that canonical raw response at `glue-simdps-tmp/raw/{userId}/jobs/{jobId}/response.pcm`, inside the configured one-day lifecycle prefix; keep legacy raw keys readable/deletable for pre-change rows.
3. If the provider reports terminal failure, its result is missing/invalid at completion, or `now>=deadline_epoch`, best-effort cancel the remote id, record the attempt outcome, inspect the result key one final time, then submit the next configured provider. Modal expiry maps to a failed attempt; RunPod status 404 after retention is handled through the result-first path and then failed-attempt fallback.
4. Every pending response, including a next-provider submission, ends with one heartbeat-guarded UPDATE that sets `next_poll_at=now()+60,heartbeat_at=NULL`. Commit that idle schedule before returning. Never resubmit a provider with a persisted intent. A Standard RunPod failure ends the job failed/free; no ElevenLabs stage follows.

Persist this complete v4 shape so polling and staging need no lost process memory:

```json
{
  "v": 4,
  "mode": "standard",
  "policy": "async-providers-v2",
  "providers": ["modal", "runpod"],
  "seed": 123,
  "attempts": [{
    "provider": "modal", "status": "submitted",
    "submission_id": "...", "remote_id": "...",
    "submitted_epoch": 0.0, "deadline_epoch": 0.0,
    "result_key": "...", "input_prefix": "...",
    "guide_key": "...", "guide_sha256": "...", "guide_frames": 0,
    "montage_key": "...", "montage_sha256": "...",
    "a_frames": 0, "fill_frames": 0, "b_frames": 0,
    "model": "acestep-v15-base", "upstream_revision": "...",
    "checkpoint_revision": "...", "search_source": "...",
    "modal_environment": "glue-production", "policy": {}
  }]
}
```

Update `glue_staging` provider attribution/metrics to read the winning attempt, and `src/lib/glue/observability.ts` to understand v4. Add same-bucket `R2Uploader.copy_object` and idempotent `delete_objects` helpers so staging can promote the lifecycle-managed pending WAV and compensate failed finalization; do not re-upload audio bytes. Refactor RunPod’s wait loop into nonblocking `lookup_result`, `read_status`, and `cancel_remote`; retain `policy_for_window` as the single TTL source. RunPod TTL is `(PROVIDER_SECONDS + RUNPOD_STARTUP_SECONDS + RUNPOD_EXECUTION_SECONDS + 360) * 1000 = 3060000 ms`, using the same 600-second startup budget as Modal and a 360-second margin; execution timeout is 300000 ms. Assert at deploy time that TTL remains below the 3600-second R2 presign lifetime. Carry the same startup term into the SimDPS stale invariant. Official RunPod documentation confirms TTL covers queue + startup + execution and results expire 30 minutes after completion, so every active result is polled at 60-second intervals and R2 remains authoritative.

Set `MODAL_ENVIRONMENT` equal to `SOW_GLUE_MODAL_ENVIRONMENT` in Lambda. `ModalSampler.submit` names an explicit environment while `FunctionCall.from_id` uses `Client.from_env()`; without this alignment every non-default-environment poll fails. Add a startup assertion for equality and a two-invocation production-environment test.

Keep the existing 900-second Lambda timeout and 5400-second SQS visibility. Provider waits no longer occupy Lambda, and crash recovery does not rely on visibility expiry. Modal `timeout`/`startup_timeout` exclude queue scheduling; the 600-second startup budget is for image/model startup and preemption restart, while `deadline_epoch` bounds total provider wait.

Legacy v2/v3 routes are salvage-only: promote a persisted verified raw result or fail free; never submit another provider. Keep the existing `retryGlueProcessing`/`resumeGlueJob` and dispatch-failed redispatch behavior as first-class free recovery for the new UI, not merely legacy endpoints; remove only redundant paid/free retry controls from `RenderForm`. Delete SSE `watchGlueJob`, `useGlueJob`, and the events route after the shared slot hook is live.

### 8. Scheduled recovery and operational controls

Use one EventBridge rule, `rate(1 minute)`, targeting the existing Glue Lambda with `{kind:"glue.sweep"}`. Add only the rule/target invoke permission and the Lambda role’s existing-queue `sqs:SendMessage`/`GetQueueUrl` permission in `aws-up-glue.sh`; no second queue or per-job delayed-message chain exists.

`lambda_handler.handler` recognizes a direct event `{kind:"glue.sweep"}` before SQS `Records` handling and calls the new sweep routine; it does not treat this as an SQS record. The sweep opens a short transaction to acquire a transaction-scoped Postgres advisory lock and select due ids, commits that read, sends messages without holding database locks, then emits its aggregate metrics in a separate statement. A second sweep seeing no advisory lock exits successfully. It selects, ordered by due time and capped at 100 per run:

- active queued jobs whose `next_poll_at` is due, including a job stranded before its first SQS send;
- active provider jobs whose `next_poll_at` is due and whose heartbeat is null or stale;
- active provider jobs with `next_poll_at IS NULL` and a stale heartbeat: repair these to `next_poll_at=now()` so a crash after claim or during pending-state persistence cannot strand the job.

It sends `generate` for queued/uncontacted work, `poll` only for an active Standard v4 route, and `staging` when a durable raw response awaits free recovery. An active Fast contacted job without a raw response receives `generate`, whose recovery branch finishes failed/free without another ElevenLabs request. Send/log failure leaves the row due for the next minute. Successful poll finalization clears `next_poll_at`; terminal rows make delayed/duplicate deliveries no-ops. More than 100 due jobs roll into subsequent sweeps rather than extending one invocation.

Emit structured `glue.provider.queued`, `glue.provider.poll`, `glue.provider.fallback`, `glue.job.recovered`, and `glue.job.stalled` events. A job is stalled when its due time is more than 10 minutes overdue or its heartbeat is stale for more than 20 minutes. `glue-observability.sh` creates a metric filter/alarm from that emitted event; CloudWatch does not query Postgres directly. Keep DLQ, queue-age, Lambda-error, provider-capacity, and spend alarms. Alert on scheduler invocation failure as well.

Publish a new SimDPS image containing the derived `STALE_SECONDS=PROVIDER_SECONDS+RUNPOD_STARTUP_SECONDS+300=2700` invariant and 300-second execution budget. Also change `delivery/simdps-worker/modal_app.py` from its current `timeout=180` to the shared 300-second execution budget; an image publish alone cannot change that decorator. Deploy the immutable digest to both RunPod and the production Modal app before enabling 30-minute Standard windows. `PRESIGN_SECONDS=3600` must exceed both this threshold and RunPod’s 3060-second TTL. The existing 900-second handler would otherwise reject every job queued beyond 15 minutes. Verify the production Modal environment explicitly (`glue-production`, not an assumed `main`). Keep RunPod scaled to zero at idle, maximum two workers, sequential failover, and six active Standard requests per user; these bound burst GPU exposure without overlapping providers.

Configure and verify the one-day R2 lifecycle rule for `glue-simdps-tmp/` through Cloudflare’s R2 configuration; the AWS deploy script cannot create an R2 lifecycle rule. Also best-effort delete temporary attempt objects after promotion/terminal fallback. Verify in staging that the Vercel R2 credential can read/copy render sources and delete Glue objects; if it cannot, use a least-privilege token allowing those exact operations rather than weakening render isolation.

Update `docs/glue-operator-runbook.md` with due-time recovery, attempt salvage, the free-on-failure/user-quota distinction, ephemeral notices, and render-owned copy behavior. Add one ADR `docs/adr/0020-async-generated-transition-versions.md` covering submit-and-poll plus durable sweep, strict provider modes, three-version capacity, quota-on-ready, tombstone deletion, and render-owned snapshots. Mark only the superseded portions of ADRs 0014–0018; 0019 is already the Lyrics Video safe-area ADR and must not be overwritten.

### 9. UX: generate, wait, audition, use, remove

Create presentational `src/components/songset/GlueVersionList.tsx`, not a three-column table inside the existing 19rem rail. Use stacked semantic version cards at every width, with a heading, “N of 3 versions used”, and one generate region. Do not render three meaningless Empty rows. Pin the in-use card first and label cards by beats, mode, and relative creation time; permanent version numbers stay out of copy.

Create `src/hooks/useGlueSlots.ts`, mounted once by `SongsetEditorClient`, and pass target data/actions to the Junction sheet and both boundary rows:

- Immediate fetch on mount, visibility return, and every mutation; `AbortController` cancels obsolete reads.
- Poll every 10 seconds only while any target is active; stop when all are terminal. After consecutive read failures back off 10→20→40→60 seconds and expose manual Refresh after three failures.
- Toast on active→ready/failed transitions and notify the header’s unread-count refresh. Do not announce every polling render; one `aria-live='polite'` summary communicates “N generating · N ready”.
- Disable the whole generate region while its POST is pending and reuse one `clientRequestId` for retries of that network request. Prepend the accepted queued version and resume polling.

Generate controls:

- A `radiogroup` for 2/4/8/16 beats. Fetch the selected length’s quote once with abort/debounce; show actual seconds.
- `Generate · Fast` and `Generate · Standard` show their remaining rolling-24 h allowances. Fast is disabled for quota, missing configuration, or known recording ineligibility. Standard shows “Busy: 6 of 6 active requests” when capped and otherwise remains independent of ElevenLabs eligibility.
- Copy distinguishes “Fast · limited to 2 per 24 hours” from “Standard · can take an hour or longer”. Status shows real elapsed time, never a fabricated percent or ETA. Persistent copy: “You can leave this page; generation continues in the background.”

Version actions:

- Active: existing `Cancel` behavior only; no cancellation redesign.
- Ready/current: `Preview`, `Use`, and `Delete`. `Use` is hidden/disabled with an “In use” badge for the selected card. Delete is explained as unavailable until Turn off.
- Ready/stale: bare-audio `Listen`, `Delete`, and an explanation that it no longer matches current settings; no `Use`.
- Failed with `retryKind='free'`: `Finish` resumes the same job from its durable response, free of quota; `Dismiss` deletes its retained objects/history. Failed with no free-recoverable response: `Retry` through the atomic paid retry endpoint and `Dismiss`; dispatch-failed uses same-job redispatch.
- Cancelled: `Dismiss`/`Delete`; it does not consume capacity.
- Header `Turn off` clears the in-use selection while retaining the version.

Preserve the existing contextual audition implementation in `ArrangementEditorSheet`: `previewItems`, `gluePreviewWindow`, `startGluePreview`, `startJunctionBandPreview`, the blue timeline band, and `glueAudioUrl`. Add local `previewTakeId` to the preview timeline so Preview auditions the candidate with the outgoing/incoming arrangement before any PATCH. `Use` alone persists selection, updates duration, and can stale an existing Render. Preserve `SongsetBoundaryRows.preview()` and its `createSongsetAudioSession` lifecycle for Intro/Outro candidates.

Replace only the old toggle/beats/takes/job rail controls, not the preview machinery. Deep links `?glueItem=<id>` scroll/focus the Junction version list on mobile as well as desktop. Add `?glueTarget=intro|outro` to scroll/focus the corresponding boundary list. Update `SongsetEditorClient.handleUpdateGlue`/`updateBoundary` and call `refreshItemLayout()` after selection changes.

Add `glueCounts:{active,ready,failed}` to songset list/dashboard DTOs using one grouped query for the page’s songset ids. `ready` counts retained ready versions awaiting audition, excluding the in-use version; `failed` counts non-dismissed failed/dispatch-failed history. `DashboardSongsetCard` and `SongsetRow` show concise “N generating”, “N ready to audition”, and “N need attention” links. Lists refresh every 30 seconds only while visible and an active count is nonzero.

### 10. Unread completion notifications

Add a bell with an unread badge to the existing authenticated `Header`, using `src/components/ui/popover.tsx`; it is available on mobile and desktop without adding a fifth BottomNav destination. No email, OS push, or permanent notification center is introduced.

Worker terminal ready/failed transactions insert one `glue_notifications` row keyed by job id, then prune that user’s notices beyond the newest 50. Cancellation and legacy already-terminal jobs do not create backfilled notices. The ready-notice insert runs only after the job/take transaction confirms its descriptor still matches; a stale-input completion finishes failed/free with a failed notice and no ready notice. `GET /api/glue-notifications` returns unread rows newest first with songset name, kind, beats, and target link. A stale ready notice remains visible because the version is still listenable and the target explains staleness; a purged/dismissed version deletes its notice in the same transaction, so no invisible unread row can remain:

```text
Junction: /songsets/{songsetId}?glueItem={fromItemId}
Intro/Outro: /songsets/{songsetId}?glueTarget={target}
```

The Header polls this single aggregate endpoint every 60 seconds while visible, immediately on visibility return, and when the editor signals a settlement. Opening a notice calls `POST /api/glue-notifications/[id]/read`, which owner-checks and deletes the row, then navigates and focuses the target. Once opened it disappears permanently. Purging a ready version, dismissing failed/cancelled history, or deleting its Songset deletes the corresponding unopened notice in that same transaction; notices for other versions are unaffected. Ready/failed copy names the Songset and never exposes provider, GPU, job, take, descriptor, or prompt jargon.

Update `src/lib/i18n/messages/glue.ts` in English and Traditional Chinese for every new state/action/error/notification. Keep provider names and “GPU” out of user strings and extend the no-jargon test accordingly. Remove obsolete takes/job/state keys only after `RenderForm` and both editor hosts stop referencing them.

## Critical files & anchors

- `delivery/webapp/src/lib/glue/jobs.ts` — admission user lock, stable target identity, version allocation, quota reservation, idempotency, retry, and initial-dispatch recovery.
- `delivery/webapp/src/lib/glue/resolve.ts` — per-take staleness, stable Intro/Outro identity, in-use versus selected-take semantics, and the one-songset slot projection.
- `delivery/webapp/src/lib/db/songsets.ts` plus `delivery/render-worker/src/sow_render_worker/pipeline.py` — selection validation, preflight, and the cutover from live-take render dependencies to render-owned snapshot audio.
- `delivery/render-worker/src/sow_render_worker/glue_jobs.py` plus new `glue_delivery.py` — claim/due-time state machine, strict provider orders, no-resubmit salvage, and staging finalization without auto-selection.
- `delivery/webapp/src/components/songset/ArrangementEditorSheet.tsx` and `src/app/songsets/[id]/SongsetEditorClient.tsx` — shared polling coordinator and preservation of contextual candidate audition while replacing only legacy rail controls.

## Verification

Prerequisites for the future implementation: webapp dependencies installed; worker tests run with `uv run`; Postgres smoke uses `vitest.postgres-smoke.config.ts`; real UI follows the repository’s authenticated browser recipe; staging has distinct SQS/Lambda/Modal/RunPod/R2 resources.

1. **Worker behavior:** `cd delivery/render-worker && uv run --extra dev pytest tests/test_glue_delivery.py -v`, then `uv run --extra dev pytest tests/ -v`.
   - Modal generate persists route + remote id + due time and returns without waiting; no ElevenLabs call occurs in Standard.
   - A successful poll inserts exactly one take, consumes exactly one reservation, inserts one unread notice, and never changes the in-use selection.
   - Modal deadline cancels best-effort and advances to RunPod; RunPod exhaustion fails free with no ElevenLabs attempt.
   - Fast refusal ends the job and never submits Modal/RunPod; its reservation is released. A recovered Fast crash before contact resumes preparation, after contact without raw audio fails free without another compose, and with raw audio resumes staging.
   - Lost remote id polls the deterministic R2 result until deadline and never resubmits; transient provider/R2 errors schedule another due poll.
   - Duplicate/late polls cannot claim the same due slot or finalize twice; a stale active job and a queued-never-dispatched job are both recovered by the next sweep.
   - Selecting/turning off another ready version does not invalidate an active Junction, Intro, or Outro job; non-default job beats revalidate correctly.
   - Cancelled/stale staging creates no unlinked ready take; a simulated crash after upload or canonical copy reuses `pending_take_id` and leaves no undeletable object; failure after contact releases a still-reserved quota row.
   - A v2/v3 job finishing during rollout and an ordinary v4 completion both leave the in-use selection unchanged; only an explicit selection call changes it.
2. **Webapp unit/API:** `cd delivery/webapp && pnpm test`.
   - Reserved and consumed windows are independent by mode; reservation expiry and ready consumption recompute reset time; user 15 is exempt.
   - Stable target cap counts active/ready but not failed/cancelled history; legacy >3 remains visible; the sixth concurrent Standard request is accepted and seventh rejected with visible counts.
   - Free `Finish` resumes a `retryKind='free'` job without a new reservation or quota; paid Retry failure leaves the old row intact, and accepted Retry atomically dismisses it and creates a fresh idempotent request/version.
   - `Use` accepts a valid take at its own beats, requires checksum/readiness, updates duration/render state, and stale selected takes never enter Audition/Render.
   - Deletion locks/rejects in-use references, tombstones only after idempotent R2 deletion, and retry succeeds after a simulated partial R2 failure.
   - Songset/Item deletion cancels active jobs, preserves consumed quota rows, removes notifications, and leaves existing render snapshots renderable.
   - Every new error code has an explicit status and non-generic English/Traditional Chinese message; active deletion reuses `GLUE_ACTIVE_JOB`.
   - The shared hook has one poller for Junction + Intro + Outro, aborts/backoffs correctly, and stops when terminal.
   - Preview of a non-selected ready candidate emits no selection PATCH; Play/Use/Delete/Turn off/Retry/Dismiss follow the full phase matrix; cancelled history cannot block capacity.
   - RenderForm Disable works with both new PATCH contracts; ready completion alone does not change the render selection.
   - Opening a ready/failed notice deletes it, navigates to the correct target, and does not delete the underlying version. Purging/dismissing the source deletes its unread notice, per-user retention stays at 50, and cross-user reads/deletes return 404.
3. **Postgres concurrency:** `cd delivery/webapp && npx vitest --config vitest.postgres-smoke.config.ts`.
   - Concurrent creates cannot exceed three active/ready per target or six active Standard per user, and version numbers never repeat after dismissal.
   - Moving the first/last item keeps Intro/Outro version history visible but marks old descriptors stale; version numbering continues.
   - Concurrent Use/Delete cannot produce dangling JSON/FK selections or silently clear an in-use pointer.
4. **Render data-loss proof:** create a Render with version A, assert its snapshot key is `renders/{jobId}/glue/A.wav`, then Use B and delete A before allowing the worker to run. The Render must complete from its copy with the frozen checksum. Delete the Render artifacts and assert its `glue/` copies are removed without affecting B. Simulated copy failure creates no Render and permits a retry.
5. **Manual UX:** on desktop and 390 CSS-pixel mobile, start two Standard versions at different lengths at one Junction. Confirm no horizontal overflow, one shared status summary, elapsed waiting copy, editable arrangements while running, and no auto-selection. Leave the editor; observe the songset badge and unread bell. Open the ready notice, audition the candidate in context without changing duration, then Use it and observe duration/render state change. Delete the unused version; verify in-use deletion is blocked until Turn off. Verify known ElevenLabs-ineligible input disables only Fast.
6. **Real asynchronous stack:** deploy the new SimDPS digest to both providers first, with `MODAL_ENVIRONMENT=SOW_GLUE_MODAL_ENVIRONMENT=glue-production`. Start Standard in staging and verify Lambda returns after submission rather than sleeping; the next minute’s sweep polls the same Modal call id. Disable the sweeper temporarily and confirm the persisted due row is recovered when re-enabled without another provider submission. Exercise a >900-second queued input to prove the new image accepts it. Reconcile provider logs/billing so one job has at most one Modal and one RunPod submission, sequential only.
7. **Operational proof:** force initial SQS send failure, a poll-invocation crash, transient R2 failure, RunPod terminal failure, and Fast copyright refusal. Each produces the specified free/quota/notification state; stalled and scheduler failures emit alarms. Verify the R2 temporary-prefix lifecycle and the Vercel copy/delete permissions directly in staging.

## Assumptions & contingencies

- Three is the cap on active plus retained ready versions per stable target. Failed/cancelled/dispatch-failed requests remain dismissible history outside that cap. Legacy over-cap targets block new generation until below three.
- Fast is strict ElevenLabs-only; users explicitly choose Standard after a Fast failure. Standard requires Modal → RunPod, never ElevenLabs. No entitlement flag or automatic mode switch is added.
- Six active Standard requests per user are allowed; the UI exposes the cap whenever it blocks generation. Fast remains governed by its two-per-24 h reservation window.
- Render creation copies selected WAVs to render-owned keys. If the current webapp R2 credential lacks copy/delete rights, supply the least-privilege credential described above before enabling deletion; never accept a render that still depends on the library source.
- Completion notices are unread-only, capped at the newest 50 per user, and deleted on open or when their source version is purged/dismissed. Songset summaries are the persistent at-a-glance status; the version list is the durable detail.
- Completion never auto-selects a version, including a v2/v3 job finishing during the rollout drain. Pre-existing in-use pointers are preserved as legacy state; only an explicit `Use` changes selection.
- Cancellation is out of scope. Existing cancellation may leave provider-created temporary objects, cleared by the verified lifecycle rule; cancelled history does not occupy version capacity.
- Modal’s official invocation documentation supports recovering spawned calls by id across processes; Modal and RunPod official documentation supports the timing/TTL design as of 2026-11-29. If the deployed Modal SDK rejects the 600-second startup value, deployment stops before enabling Standard; do not silently revert to synchronous GPU waits or add ElevenLabs to Standard.
- The implementation lands in two deploy commits so the existing workflow can preserve migration order. Commit A contains 0033, compatible worker/providers/scheduler, and the new webapp server/API/UI with a temporary server feature gate off; its ordinary deploy runs 0033 before the worker and then deploys the gated webapp. The new webapp already omits `take_mode` and the compatible worker already ignores it. Drain old servers, perform provider/scheduler staging verification, then deploy Commit B containing 0034 and final legacy cleanup; its ordinary deploy runs 0034 before the final webapp/worker. Enable the UI only after Commit B removes the one-active index. No bespoke migration selector is needed because each commit exposes only its own pending migration.
- During expansion, the new webapp omits `take_mode` so 0033 supplies its default, and the compatible worker ignores it; the old one-active unique index makes an old-server create return its existing active-job error until 0034 removes that index. Old browser bundles using removed create fields receive a free `GLUE_INVALID_REQUEST`; no in-flight v2/v3 job is resubmitted. The old `GET /glue-jobs`, recovery endpoints, and SSE remain readable during the drain even though the new UI no longer uses them.
