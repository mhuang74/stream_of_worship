# Async Generated Transitions: submit, poll, and sweep

ADR 0017's cascade ran every provider wait inside one Lambda invocation. A
30-minute Standard generation therefore needed a 900-second function, a
5,400-second queue visibility, and a long-lived process that could still crash
after a paid submission. Users had no durable way to leave the editor, and a
completion could change the in-use transition without an explicit choice.

This ADR records the v2 model implemented from
`specs/async_ai_transition_with_slots_v2.md`. It supersedes the synchronous
provider-wait, provider-order, quota-timing, automatic-selection, and live-take
render decisions in ADRs 0014–0018 where they conflict. ADR 0019 is unrelated.

## Decisions

**Submit-and-poll, with a durable sweep.** A Glue Job row is the workflow.
`next_poll_at` is the crash-recovery due time, not a heartbeat: the initial SQS
`generate` delivery is immediate, and the scheduler is the backstop for a crash
between commit and send. The generate invocation validates inputs, persists the
complete provider route and submission intent, submits Modal with `.spawn()`,
persists `remote_id`, then returns without waiting for the GPU. Each later
`poll` is one short lookup: claim a due row (`heartbeat_at` null or older than
210 seconds), read the deterministic result key, then stage/finalize or advance
to the next provider. Every pending response commits
`next_poll_at = now() + 60s, heartbeat_at = NULL` before returning.

One EventBridge `rate(1 minute)` rule invokes the existing Glue Lambda with
`{kind:"glue.sweep"}`. The sweep takes a transaction-scoped Postgres advisory
lock, selects at most 100 due rows ordered by due time, commits that read, and
sends SQS messages without holding database locks. It sends `generate` for
queued/uncontacted work, `poll` only for an active Standard v4 route, and
`staging` when a durable raw response awaits free recovery. It also repairs an
active provider row whose `next_poll_at` is null but whose heartbeat is stale.
A second concurrent sweep exits successfully. Send failure leaves the row due
for the next minute; terminal rows make duplicate deliveries no-ops. No second
queue, delayed-message chain, or outbox table exists.

**Strict provider modes.** Standard is Modal then RunPod, sequentially, with at
most one submission to each and no ElevenLabs call. Fast is ElevenLabs-only and
never submits Modal or RunPod. A job's mode and its one quota reservation are
immutable; there is no automatic Fast-to-Standard switch. A recovered invocation
that crashed before provider contact may resume preparation (and Fast may
resume staging from a durable raw response); after contact with no durable
result, the job fails free rather than repeating a paid request. Legacy v2/v3
routes are salvage-only.

The timing invariants are `PROVIDER_SECONDS = 1800`,
`RUNPOD_EXECUTION_SECONDS = 300`, `RUNPOD_STARTUP_SECONDS = 600`,
`PRESIGN_SECONDS = 3600`, and
`STALE_SECONDS = PROVIDER_SECONDS + RUNPOD_STARTUP_SECONDS + 300 = 2700`.
RunPod's TTL is `(1800 + 600 + 300 + 360) * 1000 = 3_060_000 ms`; the 3,600 s
presign exceeds it. The SimDPS image must carry the 300-second execution budget
and the derived 2,700-second staleness check, and the same immutable digest must
run on both Modal and RunPod before 30-minute Standard windows are enabled.

**Three versions per stable target.** Capacity is three active-or-ready
versions at a stable target: Junction `(songset_id, 'junction', from_item_id)`,
Intro `(songset_id, 'intro')`, Outro `(songset_id, 'outro')`. `boundary_item_id`
records the item an Intro/Outro version was generated against but is not
identity; reordering makes versions stale, not invisible. Failed, cancelled,
and dispatch-failed requests are dismissible history outside the cap. Legacy
targets already above three remain visible and deletable but admit no new work.
`version_number` is allocated across all target history and never reused; it is
audit/order data, not user-facing copy.

**Quota is consumed only on ready.** Admission reserves exactly one
mode-specific `glue_paid_attempts` row after the descriptor, capacity, and
provider-configuration checks. Two reservations (Fast) or ten (Standard) count
per rolling 24 hours, and six active Standard jobs are allowed per user. The
row becomes `consumed` only when the take is finalized ready; a terminal
failure releases a still-`reserved` row regardless of `provider_contacted`.
Consumed rows are immutable, so a free recovery or an explicit retry cannot
double-charge. User 15 remains exempt.

**Tombstone deletion and ephemeral notices.** Deleting a ready version first
takes the user lock, rejects an active job with `GLUE_ACTIVE_JOB` and any
in-use reference with `GLUE_VERSION_IN_USE`, and deletes every related R2
object with a per-key error-aware, idempotent `DeleteObjects` call. Only then
does the transaction set `take.purged_at` and `job.dismissed_at`, keeping
job/take rows for audit. A partial R2 failure rolls back the DB and is safe to
retry. Dismissing history
deletes retained raw/staged objects in the same way. Both paths delete the
job's unread `glue_notifications` row; notices are unread-only, deleted when
opened, and capped at the newest 50 per user. A notice is never a permanent
history log — the target holds the durable state.

**Renders own their audio snapshots.** Render creation validates every selected
take under the user lock and copies its staged WAV to
`renders/{renderJobId}/glue/{takeId}.wav` before inserting the render. The
render job stores the copy key plus `seconds`, `sha256`, and `audio_bytes`;
neither the worker nor a later playback path looks up the live take. A copy or
metadata failure creates no render and returns `GLUE_SNAPSHOT_COPY_FAILED`; the
render worker verifies length and SHA-256 before mixing. Deleting the library
version after render creation is therefore safe. Cancelled/failed renders
best-effort delete only their exact `renders/{renderJobId}/glue/` prefix.

## Considered options

- **Keep synchronous provider waits** — rejected: no request budget can host a
  30-minute GPU wait, and process memory is not a durable workflow.
- **Auto-select a completed version** — rejected: completion would silently
  change what plays and renders; only an explicit `Use` may do that.
- **Retry a paid failure by creating a new job automatically** — rejected: a
  new reservation must be an explicit user action, and a failed job must remain
  as dismissible history.
- **Add a `glue_slots` table** — rejected: the job row already is the
  request/version wrapper; a second table would duplicate state and locking.
- **Let renders keep reading the live take** — rejected: deleting a library
  version would corrupt or change an already-created render.
- **Let Fast fall back to Standard providers** — rejected: a user choosing the
  two-per-day Fast mode must not spend a Standard GPU job implicitly.

## Consequences

- Rollout is two deploy commits around the expand/contract migrations. Commit A
  ships `0033`, the compatible worker/providers/scheduler, and the new
  server/API with the version UI not exposed to users; the old one-active index
  still limits creation until Commit B. Commit B ships `0034` and the final
  legacy cleanup, and only then may the version UI reach users.
- Operators watch a new sweep rule and structured events
  (`glue.provider.queued`, `glue.provider.poll`, `glue.provider.fallback`,
  `glue.job.recovered`, `glue.job.stalled`) rather than querying Postgres from
  CloudWatch. Scheduler invocation failure is its own alarm.
- The R2 temporary prefix needs a verified one-day lifecycle rule. The webapp
  credential needs read/copy rights for render snapshots and delete rights for
  Glue objects; a missing capability blocks enabling deletion, not the copy
  contract.
- A stale in-use version remains listenable but cannot be rendered or used by
  Audition; `Turn off` clears the pointer without deleting versions.
