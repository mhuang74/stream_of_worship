# Async AI Transitions v2 — Architecture, Plain-English Flow, and Lambda Cost Impact

**Scope.** Analysis of `specs/async_ai_transition_with_slots_v2.md` (the approved v2 plan), answering six questions: the architecture for AI-transition generation, the flow in plain English, which layer waits for provider responses, what changes in the Lambda, how many Lambda functions exist before/after, and the AWS Lambda cost reduction from shorter runs.

**Status of the feature: designed, not implemented.** At the time of writing the repo still contains `glue_cascade.py` (669 lines), no `glue_delivery.py`, no `/api/songsets/[id]/glue-slots` route, and no `glue_notifications` table. The reusable spine the plan builds on does exist: `GlueJobPhase`, `GlueJobRepository` serializable transactions, `resolve.ts`, `glue_jobs.py` claim/heartbeat/staging, the Modal/RunPod/ElevenLabs adapters, and the contextual preview machinery (`previewItems`, `gluePreviewWindow`, `startJunctionBandPreview`, `createSongsetAudioSession`).

**Facts read from the repo for this report**

| Fact | Source |
|---|---|
| Glue Lambda: 3008 MB, 900 s timeout, 2048 MB ephemeral, batch size 1 | `delivery/render-worker/deploy/aws-up-glue.sh` (`--query 'Timeout == 900 && MemorySize == 3008 ...'`) |
| Two Lambda functions: `sow-render-worker`, `sow-glue-worker-standard` | `deploy/aws-up.sh`, `deploy/aws-up-glue.sh` |
| Current cascade order RunPod → Modal, ElevenLabs as a third stage | `glue_cascade.py` (`GPU_ORDER = ("runpod", "modal")`, `_simdps_pipeline` → `_elevenlabs`) |
| Current in-invocation polling at 3 s, budget `2×simdps + elevenlabs + 3×40 + 60` | `glue_cascade.py` (`POLL_SECONDS = 3`, `Timing.total_seconds`) |
| Current provider windows 300 s / 60 s | `SOW_GLUE_SIMDPS_SECONDS=300`, `SOW_GLUE_ELEVENLABS_SECONDS=60` in `aws-up-glue.sh` |
| Handler accepts `kind` = `render`, `glue.generate`; `mode` = null or `staging` | `lambda_handler.py` |
| Job phases | `GLUE_ACTIVE_PHASES` / `GLUE_TERMINAL_PHASES` in `src/lib/glue/jobs.ts` |

---

## 1. Architecture for AI-transition generation

### 1.1 Target and version model

There is no `glue_slots` table. The job row is both the request and the version wrapper; `resulting_take_id` reaches the ready audio. A "version" is a job whose phase is active or whose take is ready and unpurged.

Generation targets have stable identity, independent of musical validity. Reordering or replacing a song does **not** renumber or hide history — it only makes descriptors stale:

| Target | Identity |
|---|---|
| Junction | `(songset_id, target='junction', from_item_id)` |
| Songset Intro | `(songset_id, target='intro')` + `boundary_item_id` (a stale-able input, not identity) |
| Songset Outro | `(songset_id, target='outro')` + `boundary_item_id` |

Capacity is at most **three** active/ready versions per stable target. Failed, cancelled, and dispatch-failed requests are dismissible history outside that cap. Legacy over-cap targets stay visible and deletable but admit nothing until below three.

### 1.2 Admission: one user lock, mode-aware quota

Every per-user mutation — create, select, retry, delete, songset/item delete — takes the same user-row lock inside a serializable transaction, so version allocation, cap checks, JSON selection pointers, and deletion are mutually exclusive without cross-user blocking.

```mermaid
flowchart LR
  A["POST /glue-jobs<br/>target, beats, mode,<br/>clientRequestId, expectedDescriptorKey"] --> B["createJobAtomically<br/>user lock"]
  B --> C{"descriptor recompute<br/>+ target capacity"}
  C -->|"inputs-changed / slots-full"| X["4xx, no rows written"]
  C --> D{"mode admission"}
  D -->|"standard: Modal+RunPod configured,<br/>6 in flight, 10 per 24h"| E["job row queued<br/>version_number = max+1<br/>next_poll_at = now+60s"]
  D -->|"fast: ElevenLabs key,<br/>excerpt eligible, 2 per 24h"| E
  E --> F["one quota row reserved<br/>UNIQUE glue_job_id = immutable mode"]
  F --> G["immediate SQS generate"]
```

Quota is **reserved** at admission, **consumed only when a take becomes ready**, and **released** on terminal failure. Windows are rolling 24 h per mode; `resetAt` is recomputed rather than persisted.

| Limit | Value |
|---|---|
| Fast allowance | 2 per rolling 24 h |
| Standard allowance | 10 per rolling 24 h |
| Standard in flight | 6 active jobs per user |
| Versions per target | 3 active/ready |

Existing consumed history counts as Standard, so it eats up to five of the new ten slots until it ages out. User 15 is exempt from both modes.

### 1.3 Provider routes are strict — no cross-mode fallback

| Mode | Order | On failure |
|---|---|---|
| `standard` | Modal (spawn) → RunPod, sequential, at most one submission each | ends failed/free; ElevenLabs is never contacted |
| `fast` | ElevenLabs only, one synchronous upload + compose | terminal and free; the UI offers a separate Standard request |

`glue_paid_attempts` is `UNIQUE(glue_job_id)`, so a job's mode is immutable. Retry creates a **new** job with a new reservation; it is never implemented as DELETE-then-POST.

### 1.4 Async delivery: the row is the memory

`execute_glue_job(job_id, user_id, conn, lambda_context=None, mode=...)` where delivery `mode` is `generate`, `poll`, or legacy `staging`. `glue_delivery.py` replaces `glue_cascade.py`; `glue_jobs.py` keeps claim/heartbeat/staging orchestration.

- **generate** — claim a queued job immediately (heartbeat null or older than 210 s), revalidate the descriptor at the *job's* beats, upload canonical inputs, persist a complete v4 route, `Modal.spawn()`, persist the `remote_id`, then set `next_poll_at = now+60s, heartbeat_at = NULL` and return. A lost acknowledgement is recovered by polling the deterministic R2 result key — never by resubmitting.
- **poll** — claim only `active AND next_poll_at <= now AND (heartbeat IS NULL OR stale)`, atomically `heartbeat_at = now, next_poll_at = NULL`. Result-first via R2; transport errors keep the attempt pending. Terminal or expired provider: best-effort cancel, record the attempt, inspect the result once, then submit the next configured provider. Every pending path ends with one heartbeat-guarded `next_poll_at = now+60, heartbeat_at = NULL`.
- **staging** — free re-staging from a durable raw response; also the salvage path for Fast and for legacy v2/v3 routes (salvage only, never another provider).

Persisted route (v4) carries `providers`, `seed`, and per-attempt `remote_id`, `submitted_epoch`, `deadline_epoch`, `result_key`, guide/montage keys and hashes, frame counts, model/checkpoint revisions, `modal_environment`, and policy — so polling and staging need no process memory.

| Constant | Value |
|---|---|
| `PROVIDER_SECONDS` | 1800 |
| `POLL_INTERVAL_SECONDS` | 60 |
| `MODAL_STARTUP_SECONDS` / `RUNPOD_STARTUP_SECONDS` | 600 / 600 |
| `RUNPOD_EXECUTION_SECONDS` | 300 |
| RunPod TTL | `(1800+600+300+360)×1000 = 3,060,000 ms` |
| `PRESIGN_SECONDS` | 3600 |
| `SIMDPS_STALE_SECONDS` | `1800+600+300 = 2700` |
| Lambda timeout / SQS visibility | 900 s / 5400 s (unchanged) |

`MODAL_ENVIRONMENT` must equal `SOW_GLUE_MODAL_ENVIRONMENT` (`glue-production`); `FunctionCall.from_id` uses `Client.from_env()`, so without that alignment every non-default-environment poll fails.

### 1.5 Sweeper: the only crash-recovery mechanism

One EventBridge `rate(1 minute)` rule targets the same Glue Lambda with `{kind:"glue.sweep"}`. The sweep takes a transaction-scoped advisory lock, selects up to 100 due jobs, commits, then sends SQS messages outside DB locks, and repairs rows that are `next_poll_at IS NULL` with a stale heartbeat. It sends `generate` for queued/uncontacted work, `poll` only for an active Standard v4 route, and `staging` when a raw response awaits free recovery. No second queue, no delayed-message chain, no outbox table, no reliance on visibility expiry.

### 1.6 Storage: derivable keys make finalization idempotent

`pending_take_id` is persisted *before* upload, so every retry derives the same keys:

| Artifact | Key |
|---|---|
| Staged WAV (1-day lifecycle) | `glue-simdps-tmp/staged/{userId}/jobs/{jobId}/{pendingTakeId}.wav` |
| Raw provider response (1-day) | `glue-simdps-tmp/raw/{userId}/jobs/{jobId}/response.pcm` |
| Canonical take | `glues/{userId}/.../take-{pendingTakeId}.wav` |

Finalization is one transaction: verify active ownership and descriptor, `CopyObject` staged → canonical, verify byte length, consume quota, link `resulting_take_id`, mark `ready`, insert one notification, clear `pending_take_id`. A refused or terminally failed finalization deletes both derivable keys, so a hard crash cannot orphan an invisible object.

### 1.7 Selection is explicit; completion never selects

`select_glue_take_for_junction` / `select_glue_take_for_boundary` are never called from finalization, free recovery, or legacy drain. `Use` means `PATCH .../items {glueActiveTakeId}` or `PATCH /songsets/[id] {boundary:{target,takeId}}`: user lock, take `FOR SHARE`, require ready + non-purged + staged key + positive seconds + `audioSha256`, recompute the descriptor at the take's own beats and byte-compare. `Turn off` nulls the pointer, retains `glue_beats` as an inert default, and invalidates no active job. Musical identity is descriptor equality + current adjacency/boundary item + the job's own beats; item `updated_at`, boundary `enabled`/`beats`, and selection `revision` are removed from worker guards.

### 1.8 Render isolation: render-owned snapshots

A Render must not depend on the library take surviving. At render creation, under the same user lock: validate each selected take, `copyObject` to `renders/{renderJobId}/glue/{takeId}.wav`, `HeadObject` and compare length, store `{r2_key, take_id, seconds, sha256, audio_bytes}`. The worker validates the snapshot (full SHA-256) and never looks up live takes; a failed copy means no Render and `GLUE_SNAPSHOT_COPY_FAILED` (503). Render `glue/` prefixes are deleted on cancel/failure. A version can therefore be deleted and replaced before the worker starts and the Render still completes.

### 1.9 Read surface and UI

`GET /api/songsets/[id]/glue-slots` (owner, `no-store`, no target parameter) returns `{songsetId, targets[], quota}` for every current Junction plus Intro and Outro:

```ts
ResolvedGlueTargetSlots {
  target; fromItemId; toItemId;
  inUseTakeId; versions: ResolvedGlueSlot[]; history: ResolvedGlueSlot | null;
  unavailableReason;
}
```

Each slot is `{jobId, mode, beats, phase, active, elapsedSeconds, createdAt, take{status, stale}, inUse}`. Staleness is per take, recomputed from that take's own descriptor. Enablement derives from `inUseTakeId` alone; no provider names, signed URLs, prompts, descriptors, or remote ids are exposed.

Supporting surface: `glue-quote` (per-mode `{available, reason: quota|not-configured|recording-blocked, remaining, limit, resetAt}`), strict `POST /glue-jobs` (202 with replay), `POST /api/glue-jobs/[id]/retry`, `DELETE /api/glue-jobs/[id]` (dismiss history vs purge ready; in-use ⇒ `GLUE_VERSION_IN_USE` 409).

UI: `useGlueSlots` mounted once in `SongsetEditorClient` — immediate fetch on mount/visibility/mutation, poll every 10 s only while something is active, backoff 10→20→40→60 s after read failures, `AbortController` cancels obsolete reads. `GlueVersionList` renders stacked cards with per-phase actions (`Preview | Use | Delete`, `Finish | Dismiss`, `Retry | Dismiss`). Notifications: one `glue_notifications` row per terminal job, capped at the newest 50 per user, polled by `Header` every 60 s, deleted on open or when the source version is purged/dismissed. Songset lists gain `glueCounts{active, ready, failed}`.

### 1.10 Rollout shape

Two deploy commits around expand/contract migrations: `0033_async_glue_slots_expand.sql` (mode, version number + unique index, `dismissed_at`, `next_poll_at`, `pending_take_id`, `purged_at`/`audio_bytes`, notifications table, phantom-reservation release, boundary CHECK/FK; keeps `take_mode` with a default) then `0034_async_glue_slots_contract.sql` (backfill `version_number NOT NULL`, drop the one-active index, drop `take_mode`). The new webapp omits `take_mode` from day one; the compatible worker ignores it; the UI gate lifts only after 0034. The new SimDPS digest (300 s execution, 2700 s stale) must be on both providers before 30-minute Standard windows are enabled.

### 1.11 Invariants worth carrying into implementation

1. Completion creates a ready version; only an explicit `Use` changes what plays or renders.
2. One immutable mode and one reservation per job; no automatic mode switch.
3. Quota is consumed on ready, released on failure — never at admission.
4. Same `pending_take_id` ⇒ same keys ⇒ idempotent finalize/copy/cleanup.
5. Every per-user invariant mutation holds the user lock; every take selection holds `FOR SHARE`.
6. The sweeper only touches `active=true`; due time + heartbeat is the entire recovery protocol.
7. A Render reads only its own `renders/{id}/glue/` copies.

---

## 2. The flow in plain English

Think of a restaurant with pagers. You order, get a pager, and walk away. The kitchen writes a ticket; someone checks the ticket rail every minute and moves each order along. When the food is ready, the pager buzzes.

Here the "ticket rail" is a Postgres row, the "pager" is the notification bell, and the "someone checking every minute" is a scheduled job.

1. **You click Generate.** The editor sends one request: which Junction (or Intro/Outro), how many beats, Fast or Standard, plus a `clientRequestId` so a double-click cannot order twice.
2. **The web app takes the order.** Within ~100 ms it checks: are the songs unchanged? Is there room (max 3 versions here)? Are you under your allowance? Are providers configured? If yes it writes a job row with `phase='queued'` and "check again in 60 s", puts a hold on one quota unit, drops an SQS message, and replies `202 {jobId}`. Then it forgets.
3. **The Glue Lambda does the first half only.** It confirms the inputs still match, uploads the audio pieces to R2, writes the complete plan into the job row, tells Modal to start, then returns. Seconds, not minutes. It does not wait for the GPU.
4. **The clock ticks.** Every minute EventBridge calls the same Lambda with `{kind:"glue.sweep"}`. It asks Postgres "which jobs are due now?" and sends one small message per due job to SQS. That message becomes a `poll`.
5. **Each poll is one quick peek.** Is the audio file there yet? No → push the check time forward 60 s and return. Yes → verify, copy to permanent storage, save the take, spend one quota unit, mark ready, add a bell notification. Provider crashed or out of time → cancel it, record the attempt, hand over to RunPod. Either way: set the next check time, clear the heartbeat, return.
6. **The browser never waits either.** While anything is generating, the editor re-reads one summary endpoint every 10 s and stops when nothing is active. The bell polls every 60 s. Leave the page and generation continues.
7. **Choosing is a separate act.** Finishing creates a candidate; nothing changes what the songset plays until `Use` is pressed.

### 2.1 One cycle, end to end

```mermaid
sequenceDiagram
  participant B as Browser
  participant W as Webapp API
  participant DB as Postgres
  participant Q as SQS
  participant L as Glue Lambda
  participant P as Modal / RunPod
  participant R2 as R2 storage
  B->>W: POST /glue-jobs
  W->>DB: job row queued, check again in 60s, quota hold
  W->>Q: "generate this job"
  W-->>B: 202 {jobId}, done in ~100ms
  Q->>L: generate
  L->>R2: upload audio pieces
  L->>P: start job (returns immediately)
  L->>DB: save provider job id, check again in 60s
  Note over L: invocation ends after seconds
  loop every minute, EventBridge sweep
    Q->>L: poll (only jobs whose time is due)
    L->>R2: is the result file there yet?
    alt not yet
      L->>DB: check again in 60s
    else finished
      L->>DB: take ready, quota spent, notification added
    end
  end
```

### 2.2 Who waits for the provider

| | Standard (`Modal → RunPod`) | Fast (`ElevenLabs`) |
|---|---|---|
| Waiting mechanism | **Nobody waits.** Postgres `next_poll_at` + the 1-minute sweep + SQS | **The Glue Lambda invocation itself waits**, synchronously, on one upload + one compose |
| Duration | minutes up to the 1800 s provider window, spread across many short invocations | 20 s upload + 90 s compose internal budgets, well inside the 900 s limit |
| Orchestration owner | `glue_delivery.py`, one step per invocation | the same file's `generate` path, whole sequence inline |
| What the timestamp is for | the actual clock | only a crash-recovery anchor |
| Crash mid-flight | poll the deterministic R2 result key; never resubmit | decided by two recorded facts (below) |

Fast's crash recovery, since there is no remote id to poll:

- crashed **before** `provider_contacted` → safe to resume preparation and try once;
- crashed **after** contact with **no** durable raw response → fail free, never call ElevenLabs twice;
- crashed **after** contact **with** a durable raw response → resume free staging.

The sweeper sends Fast recovery down `generate`/`staging`, never Standard's `poll` route. Any Fast failure is terminal and free; the UI offers a separate Standard request and never silently falls back to a GPU.

---

## 3. What changes in the Glue Lambda

Today `lambda_handler.py` reads SQS `Records` only, and for `kind:"glue.generate"` calls `execute_glue_job` → `glue_cascade.py`, one long invocation that tries **RunPod → Modal** with `time.sleep(3)` polling, budgeted to ~840 s against the 900 s timeout, with ElevenLabs as a third stage. The Lambda *is* the waiting. Five changes:

1. **A second front door.** `handler` checks for `{kind:"glue.sweep"}` before `Records` handling and treats it as the minute janitor, not a queued job. SQS messages also gain a `poll` kind alongside `generate`/`staging`. No new queue, no new function.
2. **The 669-line cascade becomes a short step-runner.** `glue_cascade.py` is deleted; `glue_delivery.py` keeps the same entrypoint and reuses provider/storage primitives.

   | Mode | What it does | Runtime |
   |---|---|---|
   | `generate` | claim → revalidate → upload pieces → persist full plan → Modal spawn → save remote id → set next check → return | seconds |
   | `poll` | one look for the finished file; finalize / advance / re-check; return | seconds |
   | `staging` | free recovery from a saved raw response (also Fast and legacy) | seconds |
   | Fast `generate` | upload + compose inline with ElevenLabs | ~1–2 min |

   The `time.sleep` loop, the invocation-budget arithmetic (`LAMBDA_SECONDS`, `MIN_PREPARATION_SECONDS`, `IO_SECONDS`, `POLL_SECONDS`, `Timing`), and "sleep until the GPU finishes" all disappear for Standard.
3. **Provider order and eligibility change.** Standard becomes Modal → RunPod (reverse of today's `GPU_ORDER = ("runpod", "modal")`). ElevenLabs is unreachable from Standard, with no "GPU failed, try ElevenLabs" rung. Fast never touches a GPU. Mode is fixed at creation.
4. **The Lambda stops remembering.** Before any provider call it persists a complete v4 route into `glue_jobs`, so any later invocation — or a replacement after a crash — knows exactly what to do next, and can check the predictable result key rather than resubmitting.
5. **The sweep routine is new.** Advisory lock, select ≤100 due jobs, commit that read, send SQS outside DB locks, repair stranded rows, emit metrics. A send failure simply leaves the row due next minute. Deployment needs `lambda:InvokeFunction` for EventBridge and `sqs:SendMessage`/`GetQueueUrl` for the function role.

Unchanged: 900 s timeout, 5400 s SQS visibility, `glue_jobs.py` as claim/heartbeat/staging orchestration, the Render path (`execute_render_pipeline`), and cancellation behavior.

Risk to watch: sweep and poll handling are load-bearing new paths and must be idempotent per row — a duplicate delivery, slow sweep, and re-invoked poll can all target the same job. The claim predicate (`active`, due, heartbeat null-or-stale, clearing `next_poll_at` in the same UPDATE) is what makes second attempts see nothing to claim.

---

## 4. How many Lambda functions

**Two before, two after.** No new function, no new queue.

| Function | Today's triggers | After the plan |
|---|---|---|
| `sow-render-worker` (`aws-up.sh`) | SQS render queue (`kind:"render"`) | unchanged |
| `sow-glue-worker-standard` (`aws-up-glue.sh`) | SQS `sow-glue-jobs` (`kind:"glue.generate"`) | same SQS mapping **plus** EventBridge `rate(1 minute)` sending `{kind:"glue.sweep"}` |

Staging re-parameterizes existing names (`GLUE_FUNCTION_NAME`, `GLUE_QUEUE_NAME`), so per environment it is still one Glue function. Changes are configuration, not topology: an extra inbound event shape, two IAM additions, and many more but much shorter invocations. LocalStack (`deploy/localstack-up.sh`) mirrors the same two functions. Not counted: the Modal app and RunPod workers (containers) and the webapp's Vercel serverless routes.

---

## 5. AWS Lambda cost reduction from shorter runs

Prices used: **$0.0000166667 per GB-second**, $0.20 per million requests, 1 GB = 1024 MB, so 3008 MB = **2.9375 GB**.

Today a job occupies one invocation for the whole provider wait (`_sleep(3)` inside the invocation), so the function rents 3 GB of Lambda while a GPU works. After the change, `generate` is ~25 s and each subsequent poll is ~5 s once a minute.

### 5.1 Per job, by total provider wait `T`

| `T` | Today: `T` s in one invocation | New: 25 s + 5 s/poll | GB-s saved | $ saved/job | % of GB-s |
|---|---|---|---|---|---|
| 120 s | 352.5 GB-s → $0.005875 | 35 s → 102.8 GB-s → $0.001714 | 249.7 | $0.004162 | **71%** |
| 300 s | 881.25 GB-s → $0.014688 | 50 s → 146.9 GB-s → $0.002448 | 734.4 | **$0.012240** | **83%** |
| 600 s | 1,762.5 GB-s → $0.029375 | 75 s → 220.3 GB-s → $0.003672 | 1,542.2 | $0.025703 | **87%** |
| 900 s (times out today) | 2,643.75 GB-s → $0.044063 | 100 s → 293.75 GB-s → $0.004896 | 2,350.0 | **$0.039167** | **89%** |

Request charges are irrelevant in both designs (`1 → ~6` invocations per job ≈ $0.0000012). The saving is almost entirely GB-seconds: **you stop paying Lambda to poll.** At `T = 300 s` per 1,000 jobs: **$14.69 → $2.45, saving $12.24 (83%)**.

### 5.2 Formula

$$\text{saved}_\Lambda(N,T)\approx N\times 2.9375\times1.6667\times10^{-5}\left(0.9167\,T-25\right)-2.12$$

`N` = jobs/month, `T` = mean provider wait in seconds; `ceil(T/60)×5 ≈ T/12`, and the trailing `−2.12` is the new fixed sweep cost below.

### 5.3 The new fixed cost: the minute sweep

The EventBridge rule invokes the same 3008 MB function 43,200×/month even when idle. At roughly 1 s per sweep (advisory lock, one query, a few SQS sends):

- 43,200 × 1 s × 2.9375 GB ≈ 126,900 GB-s ≈ **$2.12/month**, plus ~$0.04 EventBridge and ~$0.01 requests.
- **Break-even ≈ 173 jobs/month** at `T = 300 s`. Below that the sweep costs more Lambda money than the shorter runs save; above it, savings grow linearly.

### 5.4 Where the saving is biggest and smallest

- **Biggest:** deep-queue and fallback paths. Today a job that tries both GPUs holds ~600–840 s in a single invocation, and a timeout burns the full 900 s ($0.044) before dying. Those become ~$0.003–0.005 each.
- **Unaffected:** `sow-render-worker` still runs `execute_render_pipeline` inline; if video is rendered, that function dominates total Lambda spend. This plan only changes the Glue function.
- **Neutral:** Fast still calls ElevenLabs synchronously (~110 s) in one invocation, so its Lambda duration is unchanged. Only Standard gets the poll conversion.
- **Not counted here:** CloudWatch Logs ($0.50/GB ingested) roughly washes — fewer long-running log lines per job, but new per-sweep and per-poll lines. Provisioned concurrency, if ever bought, is needed far less: 3008 MB held for ~300 s becomes 3008 MB held for seconds, so the same concurrency ceiling serves far more jobs.

**Bottom line (Lambda only): ~71–89% fewer Glue GB-seconds per Standard job**, i.e. cents per job and low-double-digit dollars per thousand jobs, minus a ~$2/month fixed sweep. Material only when Glue job volume is in the thousands per month; negligible at hundreds.

---

## 6. Assumptions and confidence

| Item | Status |
|---|---|
| 3008 MB, 900 s, batch size 1, two functions, 300 s/60 s windows, 3 s poll, RunPod→Modal order | measured in repo |
| Prices $0.0000166667/GB-s and $0.20/M requests | AWS on-demand list price |
| Mean provider wait `T` | **inferred** — no metrics in repo; table spans 120–900 s instead |
| ~25 s generate, ~5 s per poll, ~1 s per sweep | **inferred** from the operations each performs (asset prep + upload + spawn; claim + R2 HEAD + UPDATE; advisory lock + query + sends) |
| No provisioned concurrency | assumed (not present in the deploy scripts) |
| GPU/provider spend | deliberately excluded — the plan does not change GPU work per successful job, and the primary provider flips RunPod→Modal, which can move unit price either way depending on their rates |

## 7. Corrections applied during review

- Shorter-run percentages are **71–89%** of GB-seconds across plausible waits, not the 79–93% stated in an earlier draft: 249.7/352.5 = 71%, 1,542.2/1,762.5 = 87.5%, and the 900 s row was miscomputed.
- The 900 s row's new cost is **$0.0049** (100 s × 2.9375 GB), not $0.0029, so that job saves $0.0392 and 89% — the conclusion is unchanged.
- The "nobody waits" statement applies to **Standard only**. Fast waits inline in the Lambda by design; the earlier draft stated it unconditionally.
- The cost analysis is scoped to **AWS Lambda**; total system spend most likely *rises* because the plan increases the number of generations a user may request (6 concurrent, 10/day, 3 versions per target versus one active job today).
