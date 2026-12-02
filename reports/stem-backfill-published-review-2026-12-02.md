# Stem backfill: Published + Review buckets (2026-12-02)

Scope: eliminate every missing canonical Glue-path stem (`{hash_prefix}/stems/instrumental.flac`)
for recordings with `visibility_status IN ('published','review')`, using
`sow-admin audio stems backfill` (paid Modal separation) in batches and
`sow-admin audio stems sync-urls` (free HEAD-only URL repair). `hold` was explicitly out of scope.

## 1. Result

| Bucket | Baseline gaps | Final gaps | Recordings | `sync-urls`: recorded / without stem files |
|---|---|---|---|---|
| `published` | 16 | **0** | 106 | 106 / 0 |
| `review` | 182 | **0** | 340 | 340 / 0 |
| `hold` | 66 | 66 (untouched) | 69 | not run (out of scope) |

- `sow-admin audio stems audit --by-visibility --format json` →
  `published 0, review 0, hold 66`; the assertion
  `([.by_visibility[] | select(.visibility=="published" or .visibility=="review") | .missing_count] | add) == 0`
  evaluates `true`.
- The audit still exits non-zero because `hold` has gaps; that exit code is **not** the success signal.
- `hold` was never submitted to and its 66 gap prefixes are byte-identical to the baseline snapshot
  (`hold-prefixes-baseline.txt` vs `hold-prefixes-final.txt`, `diff` clean).

## 2. Baseline (audit taken before any submission)

| Bucket | Gaps | Recordings |
|---|---|---|
| published | 16 | 106 |
| review | 182 | 340 |
| hold | 66 | 69 |

In scope: **198**. R2 classification of those 198: 197 had no instrumental file at all, 1
(`51208e342a41`, review) had only legacy `stems/instrumental_clean.flac`.

## 3. Execution

### 3.1 Preflight

- `GET /api/v1/health` → `stem_separation = {backend:"modal", app:"sow-stems", status:"configured"}`;
  container worker contains `_separate_stems_with_fallback` (2 occurrences).
- Modal app idempotent redeploy from `ops/analysis-service` → `✓ App deployed in 2.527s`.
- Stem job fleet in flight at start: **0**.

### 3.2 Step 1 — free URL repair (before any paid job)

| Bucket | Result |
|---|---|
| published | `Nothing to sync: 90 already recorded, 16 without stem files.` |
| review | `Recorded stem URLs for 19 recording(s). 140 already recorded, 181 without stem files.` |

The 19 repaired rows were DB-column repairs only; they remained audit gaps because the canonical
`instrumental.flac` object was absent (audit is a HEAD on the canonical name).

### 3.3 Phase A — drain at 20 prefixes per call (`drain.sh`)

| Batch | Succeeded | Failed |
|---|---|---|
| published b1 (16) | 13 | 3 |
| review b1 | 19 | 1 |
| review b2 | 20 | 0 |
| review b3 | 9 | 11 |
| review b4 | 7 | 13 |
| review b5 | 5 | 15 |
| review b6 (submitted, client stopped) | — | — |

116 prefixes submitted; 73 reported `stems ready`, 43 failed. The loop was then stopped and the
residue re-audited after the fleet drained.

### 3.4 Phase B — residue drain at 10 prefixes per call (`drain2.sh`)

Audit at pass start: `published 3, review 102` (total 105) — the 20 jobs orphaned by the Phase A
client kill had completed service-side.

| Batch | Succeeded | Failed |
|---|---|---|
| published b1 (3) | 3 | 0 |
| review b1–b10 (10 each) | 100 | 0 |
| review b11 (2) | 2 | 0 |
| **total** | **105** | **0** |

`== pass 2: published gaps=0 review gaps=0 total=0` → `CLEAN`.
`FINAL: published=0 review=0 total=0`.

Zero failures across the whole 10-prefix phase, versus ~50% failure at 20 prefixes.

## 4. Root cause of the Phase A churn (measured, not inferred)

Three client-side configurations compound; none is network or R2 capacity.

| Layer | Setting | Location |
|---|---|---|
| R2 client | `boto3.client("s3", …)` with **no `Config`** ⇒ `max_pool_connections=10` per host | `ops/analysis-service/src/sow_analysis/storage/r2.py:131` |
| Transfer | `upload_file`/`download_file` ⇒ S3Transfer `max_concurrency=10`, 8.4 MB multipart threshold/chunk (botocore 1.44.15) | botocore defaults |
| Job fan-out | `STEM_SEPARATION` has **no client semaphore** — every queued job starts immediately | `ops/analysis-service/src/sow_analysis/workers/queue.py` |
| Shared client | one `R2Client` for the worker ⇒ all jobs share the same 10 sockets | `queue.py:237` |

`upload_clean_stems()` awaits each `upload_file` before starting the next, so a job keeps exactly one
FLAC transfer in flight at a time. At the old defaults that is at most 10 sockets per job (one
transfer × 10 threads), not 30 — the three stem files never overlap. A 20-prefix batch can still
present up to 200 concurrent sockets (20 concurrent jobs × 10 threads), because the jobs are
concurrent even though each job's files are not. urllib3 keeps 10 and discards the rest on release,
destroying keep-alive and forcing a fresh TCP+TLS handshake per request. Observed consequences:

- `urllib3.connectionpool WARNING - Connection pool is full, discarding connection: …r2.cloudflarestorage.com. Connection pool size: 10` — **124** occurrences, bursting exactly when batches started uploading (counts 16, 23 and 35 in minute buckets 16:2x, 17:3x and 22:0x).
- Job errors: `SSL: UNEXPECTED_EOF_WHILE_READING` and `Connection was closed before we received a valid response` on `?uploadId=…&partNumber=N` (upload side); `Could not connect to the endpoint URL: …/audio.mp3` (download side).
- Post-Modal time per job up to ~2500 s (largest job total 3917 s vs largest `Modal elapsed` 1380 s), because `Uploading stems to R2...` → `completed successfully` gaps of 8–36 min carry no log lines (botocore retries silently).

Throughput measured from inside the container:

| Probe | Result |
|---|---|
| upload 20 MB, 1 stream | 33.7 s = 4.7 Mbps |
| upload 4 × 20 MB concurrent | 80 MB in 11.6 s = 55 Mbps aggregate (~11 s/stream) |
| download 7.8 MB | 2.0 s = 31 Mbps |
| payload per recording | ~65 MB (instrumental ~24 MB + vocals ~20 + vocals_dry ~20) |

Bandwidth accounts for ~40 s per recording; the remainder was connection churn plus retry backoff.

Modal-side latency is a second, independent limit: per job
`Stem separation total Modal elapsed time: 790–1379 s (attempts=1/2; includes cold start and stem
download)` with `max_containers=4` (`modal_apps/stem_separator_app.py:46`) and
`startup_timeout=1800` (first cold start pulls ~1.1 GB of weights). With 4 L4 containers, one
20-prefix batch is 5 sequential waves; a 10-prefix batch is 2.5 waves, so batch size does not change
per-prefix GPU throughput — only the failure rate.

## 5. Failure taxonomy and cost

| Class | Example | Paid GPU on the failed attempt? | Retry cost |
|---|---|---|---|
| Upload-side R2 TLS EOF / connection closed | `02065c066909`, `114a498df8bb`, 30 more | Yes (separation already ran) | **Free** — stems are in `/cache/stems/<hash32>/`, so the retry takes the `cache_complete` branch (upload only) |
| Download-side R2 outage | 11 prefixes incl. `6843288844a9`, `fc773871709e` | No — the download precedes separation (`stem_separation.py:600-611`) | Paid re-separation (no cache entry existed) |
| Modal **and** MVSEP both failed | `3d4b3374eeff`, `5654db5a9189` | Attempted, both backends failed | Paid re-separation |

The download-side failures were a ~90-second burst: all 11 clustered at 19:14–19:15Z against 49
successful downloads in the same 130-minute window; an authenticated `get_object` re-probe from
inside the container afterwards succeeded.

All Phase A failures were retried at most once each in Phase B and none failed twice. No prefix was
submitted while its previous job was still queued/processing (`drain2.sh` waits for the fleet to
reach 0 before each audit, hard cap 2 h, then refuses to submit).

## 6. Verification

1. **Audit** — `published 0, review 0` with `hold 66` unchanged (prefix sets diff clean).
2. **Free URL repair after new stems** — `published: 106 already recorded, 0 without stem files`;
   `review: 340 already recorded, 0 without stem files`.
3. **Job end-to-end** — `job_03660dffe1e0` (`c81c3ec66cec`): `status=completed`, `stage=complete`,
   `progress=1.0`, with canonical
   `vocals_dry_url` / `vocals_url` / `instrumental_url` = `s3://stream-of-worship/c81c3ec66cec/stems/*.flac`.
   Latest verification job (published residue `89aa957729b7`) shows the same shape.
4. **Recording rows updated by the CLI** —
   - published: `0059761b1734` → `r2_stems_url=…/stems/`, `r2_instrumental_url=…/stems/instrumental.flac`;
     likewise `f01b197d1028`, `45b1b705623d`, `c81c3ec66cec`, `114a498df8bb`, `376be72a9f12`, `89aa957729b7`.
   - review: `b664a6fa900e`, `a69092f0fde0`, `ffa2413333d0`, `cd5bb2cd8b21` → canonical URLs.
5. **Legacy-only row** — `51208e342a41` needed **no** `--force`: a normal backfill re-separated it
   (its stage-1 vocals stem was absent, so the cache short-circuit could not fire) and wrote
   `stems/instrumental.flac` (20.7 MB), `stems/vocals.flac` (17.3 MB), `stems/vocals_dry.flac`
   (16.4 MB); the legacy `instrumental_clean.flac` is left in place.

## 7. Operating notes for the next drain

- `sow-admin audio stems audit` exits 1 whenever **any** bucket (including `hold`) has gaps — judge
  success by the JSON, never by exit code.
- `modal app logs` defaults to the **last 100 entries**; this app's stream is dominated by tqdm
  progress bars, so the default lands tens of minutes in the past. Use
  `modal app logs sow-stems --since 2h --tail 5000 | grep 'separate done'`, or `-f`.
  Absence of Modal log lines is normal while the service is doing R2 work or cache-hit completions
  (`Stem separation completed (cached)` — no Modal call at all).
- `Modal elapsed time` counts queue wait + cold start + stem download, not GPU seconds.
- Client death ≠ job failure: jobs continue service-side (`modal_separation` → `uploading` →
  `completed`) and the rows are repaired by `sync-urls`.

## 8. Follow-ups (shipped in PR #384, with this concurrency model)

1. `storage/r2.py` — pass `Config(max_pool_connections=64, retries={"mode": "standard", "total_max_attempts": 3})`
   so concurrent transfer threads stop thrashing a 10-socket pool. Shipped as
   `SOW_R2_MAX_POOL_CONNECTIONS=64`, which is 4× the 16-socket stem floor (4 jobs × 1 transfer ×
   4 threads) plus headroom for other job types and burst overlap — it is not a multiple of any
   per-job 3-file figure.
2. `storage/r2.py` — `TransferConfig(max_concurrency=4)` (`SOW_R2_TRANSFER_MAX_CONCURRENCY`). A job
   transfers one file at a time (`upload_clean_stems` awaits each `upload_file`), so the boto3 default
   of 10 threads never provided intra-job parallelism — it only multiplied socket demand across jobs.
   The stem FLACs are 17–24 MB, i.e. 3 × 8 MiB parts, so 4 threads already covers every part of one
   file.
3. `workers/queue.py` — add a `STEM_SEPARATION` gate of 4 (`SOW_STEM_SEPARATION_MAX_CONCURRENT`),
   matching `sow-stems` `max_containers=4`. Without it a 20-prefix submit runs 20 jobs at once, each
   holding one transfer of up to 10 sockets (200 pool requests) against a 10-socket pool; even with
   4-thread transfers that is 80 against the shipped 64-socket pool. Gated at 4, the stem
   contribution is 4 × 4 = 16, leaving the rest of the pool for HEAD/list and other job types.
4. Optional: raise `max_containers` above 4 if wall-clock matters; per-prefix GPU time is ~15 min
   including cold start, so 198 prefixes at 4 containers is ~8 h of pure queue.

## 9. Artifacts

Work directory (not committed): `/tmp/stem-backfill/` (Phase A logs, `notes.md`, verification
scripts `verify.sh`, `residue.sh`, `audit-verified.json`, `hold-prefixes-baseline.txt` and
`hold-prefixes-final.txt`) and `/tmp/stem-backfill2/` (Phase B logs, `drain2.sh`,
`audit-pass1.json`, `audit-pass2.json`, `audit-final.json`). All are regenerable: the audits with
`sow-admin audio stems audit --by-visibility --format json`, the prefixes with `jq` over their
`hash_prefixes`.
