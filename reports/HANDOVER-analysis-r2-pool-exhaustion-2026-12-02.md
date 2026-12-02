# Handover — Analysis Service R2 connection-pool exhaustion in stem separation

Written 2026-12-02. Branch **`fix_analysis_urllib_connection_pool`**, rebased onto `origin/main` at
`7dd54df2`. Two code commits and a graph refresh, all pushed, plus this handover commit on top:

| Commit | Subject |
|---|---|
| `83094424` | `fix(analysis): bound R2 connection pool use during stem separation` |
| `7a8a8d0b` | `fix(analysis): release the stem gate while parked on MVSEP quota` |
| `b117a2d6` | `chore(graphify): refresh the knowledge graph` |

Branch worktree (use **this** path — see "Worktree trap" below):

```
/home/mhuang/Development/sow_fix_analysis_urllib_connection_pool
```

**No PR is open yet.** `gh pr list --head fix_analysis_urllib_connection_pool` returns `[]`.

## Read this first

- **The code fix is complete and pushed.** Both suites pass on the rebased branch:
  full analysis-service suite **1123 passed, 8 skipped**; targeted subset **116 passed**.
- **What remains is a PR plus live verification** the host cannot run (needs real R2 + Modal).
- **Worktree trap — read before editing anything.** The session's cwd is
  `/home/mhuang/Development/stream_of_worship` (branch `main`, a *different* worktree). The `read`/`edit`/
  `write` tools resolve **relative** paths against that cwd, so `edit ops/analysis-service/...` silently
  modifies **`main`**, not this branch. This bit twice during the session and both times the edits had to be
  reverted from `main` and re-applied here.
  - Always pass **absolute** paths to `edit`/`write`/`read`, or `cd` into the branch worktree in `bash`.
  - After any editing round: `git -C /home/mhuang/Development/stream_of_worship status --short` **must be
    empty**. If it is not, the edit landed in the wrong worktree.
  - `commit.draft()` is likewise bound to the session cwd. Pass
    `commit.draft(repo="/home/mhuang/Development/sow_fix_analysis_urllib_connection_pool")` and confirm the
    printed header says `on fix_analysis_urllib_connection_pool` before committing.
  - Edits applied via a patch file (`git apply`) are attributed to `pre-existing` by `commit.draft`; that is
    expected, not a problem — `d.take("**")` then `d.commit(...)`.

- **Rebase trap — `git pull --rebase` with no arguments is wrong on this branch.** It rebased onto the
  branch's *own* upstream (`origin/fix_analysis_urllib_connection_pool`), which replayed `main`'s #382/#383
  reports commits **as duplicates** and left `origin/main` no longer an ancestor of the branch. The PR would
  have shown phantom commits. Repaired by rebuilding: `git checkout -b rebuild-tmp origin/main`, then
  `git cherry-pick 83094424 7a8a8d0b`, restore the handover file, and force-push the branch. The mangled
  history is preserved locally as a `backup/pre-rebuild-*` branch.
  - Use `git pull --rebase origin main` (explicit remote+branch), or `git fetch origin && git rebase
    origin/main`. Never bare `git pull --rebase` here.
  - Sanity check after any rebase: `git merge-base --is-ancestor origin/main HEAD && echo OK` must print
    `OK`, and `git log --oneline origin/main..HEAD` must list **only** your own commits.

## The bug

Stem-separation jobs fanned out unbounded (`_process_job_with_semaphore` started every queued
`STEM_SEPARATION` job at once) and all of them shared **one** `R2Client`. Two defaults compounded:

- boto3/urllib3 pool: **10 sockets per host**.
- `S3Transfer` `max_concurrency`: **10 threads per transfer**.

Each job uploads three FLACs sequentially, so it holds one 10-thread transfer at a time; a 10–20 job
batch could still present up to 100–200 sockets to a 10-socket pool because the jobs run concurrently.
urllib3 closed the overflow connections as they were released, killing keep-alive and
producing TLS resets, truncated responses and `Could not connect to the endpoint URL`. Botocore's **legacy
5-attempt retry ladder** then turned each failure into minutes of silent waiting.

## The fix (what the two commits do)

### `83094424` — bound the fan-out and size the client

| Knob | Default | Meaning |
|---|---|---|
| `SOW_STEM_SEPARATION_MAX_CONCURRENT` | 4 | Caps *executing* stem jobs; matches `modal_apps/stem_separator_app.py` `max_containers=4`, so no GPU throughput is lost |
| `SOW_R2_MAX_POOL_CONNECTIONS` | 64 | Shared boto3/urllib3 pool (was 10) |
| `SOW_R2_TRANSFER_MAX_CONCURRENCY` | 4 | S3Transfer threads per file (was 10) |

- All three are `Settings` fields with `>= 1` validators in
  `ops/analysis-service/src/sow_analysis/config.py`.
- `storage/r2.py` now builds the client with `botocore.config.Config(...)`: pool size, `connect_timeout=10`,
  `read_timeout=300`, and `retries={"mode": "standard", "total_max_attempts": 3}` (replacing the legacy
  ladder). Module constants `R2_RETRY_MAX_ATTEMPTS` / `R2_CONNECT_TIMEOUT_SECONDS` /
  `R2_READ_TIMEOUT_SECONDS` live just above `class R2Client`.
- **All 13** `upload_file`/`download_file` executor calls were rerouted through new
  `_upload_file` / `_download_file` methods, because `run_in_executor` cannot pass kwargs and therefore could
  not otherwise carry the shared `TransferConfig`. `head_object`, `list_objects`, `copy_object` and
  `delete_object` stay single-request client calls.
- Wired into `docker-compose.yml` (`x-common-env`), `main.py` `_CATEGORY_FIELDS` (R2 + Processing tuples),
  `.env.example`, `DEVELOPER.md`, `README.md`, `DEPLOYMENT.md`. The repo enforces this:
  `tests/test_compose_env.py` and `tests/test_startup_config_table.py` fail when a `Settings` field is
  missing from compose or from the startup table.

### `7a8a8d0b` — the liveness hole the gate introduced

Review caught this and it was real: the new gate is held for the **whole** job, but a stem job that fails on
Modal and falls back to MVSEP can park in `QuotaWaiter` until the **UTC-midnight** free-tier reset — hours
during which it performs **zero** R2 transfers. With a default of 4 slots, four quota-blocked jobs starved
stem work that Modal could still serve, and stalled LRC/forced-alignment parents waiting on their child
stem job. Before the gate existed, quota waiters blocked nobody.

`_wait_for_mvsep_quota` in `workers/stem_separation.py` now:

- releases the gate for the duration of the wait, and
- reacquires it in a `finally` block.

Reacquiring is not cosmetic: a bare `release()` with no matching `acquire()` inflates the semaphore counter
and silently admits extra concurrent jobs forever after. The new parameter `quota_wait_semaphore` is threaded
through `process_stem_separation` → `_separate_stems_with_fallback` → `_separate_via_mvsep`, and the queue
passes `self._stem_separation_semaphore` (`workers/queue.py`, in `_process_stem_separation_job`).

Cancellation here is **cooperative** — `qw.wait` is passed `lambda: job.status == JobStatus.CANCELLED` and
returns `False`, so the `finally` reacquire is not interrupted. This is documented in a comment at the
reacquire site. A *hard* `task.cancel()` landing inside that `await` while every slot is taken would leak one
slot; the service never cancels jobs that way (it sets status), so this is an accepted, documented
assumption. **If a future change adds `task.cancel()`-based job cancellation, revisit this.**

### Verified, with the commands

Run from `/home/mhuang/Development/sow_fix_analysis_urllib_connection_pool/ops/analysis-service`:

```bash
# Targeted subset — 116 passed
uv run --extra dev pytest tests/integration/test_r2.py tests/integration/test_queue.py \
  tests/integration/test_config.py tests/test_queue_stem_concurrency.py \
  tests/test_compose_env.py tests/test_startup_config_table.py tests/test_mvsep_fallback.py -q

# Full suite — 1123 passed, 8 skipped
uv run --extra dev pytest tests/ -q
```

Runtime introspection of the **real** boto3 client (no credentials needed to construct it):

```bash
SOW_R2_ACCESS_KEY_ID=x SOW_R2_SECRET_ACCESS_KEY=y uv run --extra dev python -c '
from sow_analysis.storage.r2 import R2Client
c = R2Client("b", "https://r2.example.com")
pool = c.s3._endpoint.http_session._manager.connection_pool_kw
print(pool["maxsize"], c.s3.meta.config.retries, c._transfer_config.max_concurrency,
      c.s3.meta.config.connect_timeout, c.s3.meta.config.read_timeout)'
```

Observed output, exactly:

```
64 {'mode': 'standard', 'total_max_attempts': 3} 4 10 300
```

The 74 pytest warnings include `PytestUnhandledThreadExceptionWarning` /
`RuntimeError: Event loop is closed` from `aiosqlite` worker threads at interpreter teardown. **Pre-existing
and unrelated** — present on `main` before these commits; do not chase it here.

### Tests added / changed

- `tests/test_queue_stem_concurrency.py` (new, 80 lines) — semaphore sized from settings, and a real
  concurrency test: `limit + 2` stem jobs, peak `active` never exceeds `limit`, extras stay parked.
- `tests/integration/test_r2.py` — mocked transfer side effects gained `**kwargs` (the helpers now pass
  `Config=`); new `TestR2ClientTransport` class pins pool size, timeouts, retry dict, and that upload and
  download share **one** `TransferConfig` object with the configured `max_concurrency`.
- `tests/integration/test_config.py` — defaults `64/4/4`; `0` rejected for each of the three names.
- `tests/test_mvsep_fallback.py::test_quota_wait_releases_stem_gate_slot` — asserts the slot is free while
  parked **and** restored to the held state afterwards. Verified as a genuine regression guard: with
  `quota_wait_semaphore=gate` removed it fails with `assert ([0] and 0 == 1)`; with the fix it passes.

Additional invariant checks run ad hoc (not committed as tests): peak *uploading* concurrency never exceeds
the limit when half the jobs park and resume (`limit=4, peak_uploading=4, final=4`), and a cancel while
parked restores the counter (`4 → 4`).

## What the next agent should do

1. **Open the PR.** Body to a temp file, then `gh pr create --body-file` (repo convention — never inline
   `--body` with markdown):

   ```bash
   cd /home/mhuang/Development/sow_fix_analysis_urllib_connection_pool
   gh pr create --base main --head fix_analysis_urllib_connection_pool \
     --title "fix(analysis): stop stem separation exhausting the shared R2 connection pool" \
     --body-file /tmp/pr-body.md
   gh pr view --json number,url,state
   gh pr checks
   ```

   Summarize: the 10-socket pool vs 10-thread-per-transfer demand, the three knobs and their defaults, the
   retry/timeout change, the gate, and the quota-wait release in `7a8a8d0b`.

2. **Live end-to-end verification — not runnable on this host.** It needs real R2 credentials plus Modal.
   The plan for it:
   - `set -a && . /opt/sow/.env && set +a` (R2, database, analysis, MVSEP keys live there; see
     `reports/HANDOVER-simdps-stem-verification-2026-11-30.md` for the env/CLI prerequisites — note
     `sow-admin` reads `~/.config/stream-of-worship-admin/config.toml`, and `AnalysisClient()` raises at
     construction if `SOW_ANALYSIS_API_KEY` is unset).
   - Submit a stem batch of **more than 4** songs in one go (the old failure needed 10–20 to show up, but
     >4 already proves the gate).
   - Expect: at most 4 jobs in the `processing`/stem stage at a time, no `Could not connect to the endpoint
     URL`, no TLS reset, no truncated response in `docker compose logs analysis`, and no multi-minute silent
     gaps per job.
   - Watch for the old symptom specifically: botocore legacy retries made each failure take minutes. With
     `total_max_attempts=3` a persistent failure should surface in seconds.

3. **If R2 throttles the account**, lower `SOW_R2_MAX_POOL_CONNECTIONS`. Keep it ≥
   `SOW_STEM_SEPARATION_MAX_CONCURRENT × SOW_R2_TRANSFER_MAX_CONCURRENCY` (= 16 at defaults) plus headroom
   for other job types. If `sow-stems` `max_containers` is ever resized, raise the stem gate **and** the pool
   together.

4. **`graphify update .` is done** — commit `b117a2d6` (`chore(graphify): refresh the knowledge graph`),
   AST-only, run in the branch worktree after the code edits, following the `9325b1ee` precedent (it commits
   both the top-level graph files and the dated `graphify-out/2026-12-02/` snapshot). Two non-fatal warnings
   were emitted and are expected, not blockers:
   - 7 `pyproject.toml` files produced zero nodes (graphify re-tries them; upstream issue #1666).
   - 38 `.sql` files are skipped because `tree_sitter_sql` is not installed (`pip install "graphifyy[sql]"`)
     — irrelevant to this change.

5. **Nothing is left uncommitted and nothing is broken.** Once this handover is committed and pushed,
   both worktrees must be clean. Confirm with:

   ```bash
   git -C /home/mhuang/Development/sow_fix_analysis_urllib_connection_pool status --short   # empty
   git -C /home/mhuang/Development/stream_of_worship status --short                          # empty (was reverted)
   ```

## Deployment notes

- **No protocol or payload change.** All three knobs are client-side boto3 configuration, so the fix is
  backward compatible and safe to roll back by restoring the image.
- `docker-compose.yml` forwards all three with `${VAR:-default}`; an operator who already exports a legacy
  value gets it forwarded, and the `>= 1` validators reject non-positive values **at startup**, loudly.
- Default pool 64 assumes this deployment can hold 64 idle keep-alive sockets to R2. That is the one
  assumption in the change that a live environment could falsify.
