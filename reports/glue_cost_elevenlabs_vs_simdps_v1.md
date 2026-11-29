# Glue cost: ElevenLabs vs SimDPS on RunPod and Modal

Reconciliation of provider compute for Songset `2ZV5SHjAzw7ceJE-nREs2` ("Friday Worship -
Arranged"): 3 Songs and 4 Glue Jobs (Songset Intro, Junction 1→2, Junction 2→3, Songset Outro).
ElevenLabs credits are modeled from the quote rules and cross-checked against a paid bill; SimDPS
GPU seconds are measured on Modal today and taken from a recorded on-endpoint RunPod run. Every
dollar figure states its formula. Anything not directly measured is marked `[modeled]`.

## 1. Scope and vocabulary

This report uses the project's canonical terms (`CONTEXT.md:63-92`): a **Glue Job** is one
confirmed request to generate a Glue Take for a Junction, Songset Intro, or Songset Outro; a **Glue
Take** is one immutable generated-and-staged result; a **Provider Attempt** is one service's work
toward a Glue Job. The deprecated term "AI Transition" means Glue Take in this report.

Perimeter is provider compute only: ElevenLabs credits and GPU seconds. AWS Lambda, SQS, and R2 are
outside it by operator decision.

|Item|Status|
|---|---|
|ElevenLabs credit counts|Modeled from `delivery/webapp/src/lib/glue/quote.ts` and re-derived below; two independent calibrations match measured bills|
|Modal GPU seconds|Measured 2026-11-29 on the deployed POC app (`sow-simdps-poc`), 2 real takes|
|RunPod GPU seconds|Secondary source: recorded on-endpoint measurement, 2026-11-25, endpoint `ry7hkdvvq7cvj7` (see §7). The 2026-11-29 metered RunPod attempt returned no timings|
|Effective takes and Provider Attempt history|Read from production `glue_jobs` / `glue_takes` / `glue_excerpts`, no spend|

## 2. Geometry and ElevenLabs cost

Geometry read from production (2026-11-29): items at BPM 64.6 / 66.3 / 69.8; `glue_beats = 8` on
both Junction-bearing items; `boundary_settings` Intro `beats = 8` and Outro `beats = 8`, both
enabled with a selected take. Paid fill length comes only from `generation_duration_ms(beats,
to_tempo_bpm, boundary)` (`delivery/render-worker/src/sow_render_worker/glue_descriptor.py:164-176`,
half-up milliseconds, 3 s floor on Junctions). Uploaded context is `min(12, arranged)` per side,
with Intro sending only side B and Outro only side A (`quote.ts:299-305`). Credits are
`180 × uploaded_sides + round(15 × fill_seconds)` (`quote.ts:140-144,286-340`).

|Transition|Beats @ BPM|`generation_duration_ms`|Fill s|Upload sides × s|Credits|USD @ Creator|
|---|---|---|---|---|---|---|
|Intro|8 @ 64.6|7430|7.430|1 × 12|180 + 111 = **291**|`291 × 0.0001818182 = $0.0529`|
|Song 1→2|8 @ 66.3|7240|7.240|2 × 12|360 + 109 = **469**|`469 × 0.0001818182 = $0.0853`|
|Song 2→3|8 @ 69.8|6877|6.877|2 × 12|360 + 103 = **463**|`463 × 0.0001818182 = $0.0842`|
|Outro|8 @ 69.8|6877|6.877|1 × 12|180 + 103 = **283**|`283 × 0.0001818182 = $0.0515`|
|**Total**|||28.424|72|**1,506**|`1506 × 0.0001818182 = $0.2738`|

Two independent calibrations:

1. Junction 1 at 8 beats quotes **469** credits live, in the same set as 405 / 414 / 577 for 2 / 4
   / 16 beats (`docs/glue-phase-a-evidence.md:35`). Re-deriving those four values from
   `generation_duration_ms` + `round(15 × s)` reproduces the set exactly.
2. The paid POC bill was **701 credits = 360 upload + 341 generation**, i.e. exactly 15 credits per
   second of the 24 s of upload and 22.72 s of generation (`reports/elevenlabs_glue_poc_v1_results.md:25`).

Cached-excerpt repeat: once `glue_excerpts` holds a side, its 180 credits are not re-spent.

|Case|Credits|USD|
|---|---|---|
|Uncached (fresh Songset, all four Glue Jobs)|1,506|`1506 × 0.0001818182 = $0.2738`|
|Same Songset regenerated with a warm excerpt cache|111 + 109 + 103 + 103 = **426**|`426 × 0.0001818182 = $0.0775`|

## 3. SimDPS GPU cost

Sampling compute is constant per take: `latent_window()` always selects `WINDOW_LATENTS = 375`
latents, i.e. 15 s at 48 kHz, regardless of fill length
(`delivery/render-worker/src/sow_render_worker/simdps_audio.py:10,29`), and
`search_candidates()` depends only on the guide length, capped at 18 s on RunPod
(`simdps_audio.py:44`, `lab/poc-scripts/gen_glue_simdps.py:42`). The four transitions of this
Songset therefore differ only by montage/transport bytes, which is why two measured takes stand in
for four.

Measured takes:

|Provider|Take|GPU|Model load s|Sampling s|Processing s|Wall s|Source|
|---|---|---|---|---|---|---|---|
|Modal|`j1-beats-8` (7.240 s fill)|NVIDIA L4|8.824|30.792|31.180|86.040|`lab/poc-scripts/output/simdps-glue/cost-2026-11-29-modal/index.json`|
|Modal|`j2-beats-8` (6.877 s fill)|NVIDIA L4|8.824|25.201|25.438|38.944|same run (same container, warm)|
|RunPod|production-duration take (3 s floor), endpoint `ry7hkdvvq7cvj7`|NVIDIA L4|9.055|18.694|22.607|50.380|`lab/poc-scripts/README-inpaint-poc.md:415` — secondary source, 2026-11-25, image `sha256:23fbb0f5…` (pre-`f56d7206`)|

The Modal pair is one cold start plus one warm take on the same container, so the warm take's
38.944 s wall is the measured burst per take and the 47.1 s gap to j1's 86.040 s wall is the
container start. `model_load_seconds` is a per-container constant in both handlers, so the warm take
still reports the original 8.824 s; it is counted once per job, never again per warm take.

`processing_seconds` **contains** `sampling_seconds`: both handlers start the clock before decode and
take `processing = monotonic() - started` around the sampling block
(`delivery/simdps-worker/handler.py:182-224`, `lab/poc-scripts/modal_apps/simdps_inpaint_app.py:78-115`).
The sanity gate `processing ≥ sampling` holds on every row above, which is the containment proof.
GPU seconds therefore are `model_load + processing + tail`, never `load + sampling + processing`.

Billed shapes, using the formulas in §7:

|Provider|Shape|GPU s|USD|
|---|---|---|---|
|RunPod|4-take burst: `9.055 + 4 × 22.607 + 10`|109.483|`109.483 × 0.000208333 = $0.02281`|
|RunPod|independent Glue Job (cold): `9.055 + 22.607 + 10`|41.662|`41.662 × 0.000208333 = $0.00868`|
|Modal|4-take burst: `8.824 + 4 × 28.309 + 60`|182.060|`182.060 × 0.000222 = $0.04042`|
|Modal|independent Glue Job (cold): `8.824 + 28.309 + 60`|97.133|`97.133 × 0.000222 = $0.02156`|

Modal's 28.309 s is the mean of the two measured `processing_seconds` (31.180 and 25.438). Using the
cold take alone: burst 193.544 s = `$0.04297`, independent 100.004 s = `$0.02220`; the two measured
takes differ 18 % on identical 720,000-frame model windows, so the mean is the honest per-take
figure and the tails are billing models, not invoices. RunPod's 16 GB class sensitivity
(`$0.58/hr = 0.000161111/s`) gives burst `109.483 × 0.000161111 = $0.01764` and independent
`41.662 × 0.000161111 = $0.00671`.

## 4. Comparison

Four Glue Takes for one Songset:

Ratio column is one direction throughout: ElevenLabs-uncached USD ÷ this row's USD, so **higher
means cheaper**.

|Provider / mode|4-take burst USD|Per-take USD|ElevenLabs uncached ÷ this row|
|---|---|---|---|
|ElevenLabs, uncached|`1506 × 0.0001818182 = $0.2738`|$0.0685|1.00×|
|ElevenLabs, cached excerpts|`426 × 0.0001818182 = $0.0775`|$0.0194|`0.273818 / 0.077455 = 3.54×`|
|SimDPS on RunPod|`109.483 × 0.000208333 = $0.0228`|$0.0057|`0.273818 / 0.022809 = 12.00×`|
|SimDPS on Modal|`182.060 × 0.000222 = $0.0404`|$0.0101|`0.273818 / 0.040417 = 6.77×`|

Independent Glue Jobs (each pays its own cold start): RunPod `$0.0347` per four jobs
(`0.273818 / 0.034718 = 7.89×` cheaper than ElevenLabs uncached), Modal `$0.0863`
(`0.273818 / 0.086254 = 3.17×`). Modal's independent shape is close to ElevenLabs-with-cache parity
(`0.0775`) and about a third of ElevenLabs uncached. The GPU advantage is largest when a Songset's
four Glue Jobs run back to back on one warm worker.

## 5. Observed production falls-through

All 9 Glue Jobs recorded for this Songset (production DB, 2026-11-24 → 2026-11-28). Windows are
epoch deltas from `provider_context_json` (`submitted_epoch`, `finished_epoch`,
`winner.verified_epoch`), not invoices.

|Glue Job|Target|Phase|Wall s|Provider Attempts (window s)|Winner|
|---|---|---|---|---|---|
|`d7f2bdb5`|Junction|failed|39.6|none recorded (pre-provider-context)|—|
|`1c0f1362`|Junction|ready|21.1|none recorded|ElevenLabs take `d3bf130e` (3.62 s)|
|`a9d5f573`|Junction|ready|17.7|none recorded|ElevenLabs take `215700b1` (7.24 s)|
|`edbe5c10`|Junction|ready|242.2|Modal `submission-rejected` 0.8 · RunPod verified at 203.8 · ElevenLabs `GLUE_PROVIDER_PLAN` 5.4|RunPod `85d91979` (3.438 s)|
|`3dd17d33`|Junction|ready|22.3|ElevenLabs 4.2|ElevenLabs `e589e357` (6.877 s)|
|`ae2bbc1c`|Junction|failed|13.5|ElevenLabs `GLUE_PROVIDER_PLAN` 1.0|—|
|`29f2a631`|Junction|ready|22.2|ElevenLabs 4.1|ElevenLabs `e189a7a5` (7.24 s)|
|`418c1075`|Intro|ready|638.1|RunPod `timeout` 300.1 · Modal `timeout` 300.1 · ElevenLabs 6.2|ElevenLabs `7b954f20` (7.43 s)|
|`cd5377ba`|Outro|ready|351.6|RunPod `remote-failed` 19.1 · Modal `timeout` 300.2 · ElevenLabs 4.9|ElevenLabs `a05530eb` (6.877 s)|

The history paid for **six ElevenLabs generations**, not four: every one is a ready take, and two —
`d3bf130e` (3.62 s at 4 beats) and `215700b1` (7.24 s at 8 beats) — were superseded. The excerpt
uploads are recorded too: six 12 s sides at 180 credits each in `glue_excerpts`. Two pairs were paid
by jobs `d7f2bdb5` and `edbe5c10`, which uploaded their excerpts and then failed at
`GLUE_PROVIDER_PLAN`; the other two were paid by the Intro and Outro jobs whose takes they served.
Every remaining job reused a cached side. Credits are therefore read off production rows, not the
ideal table: `180 × uploaded_sides_paid_by_job + round(15 × generated_seconds)`.

|Glue Job|Target|Outcome|Upload credits|Generation credits|Credits|USD @ Creator|
|---|---|---|---|---|---|---|
|`d7f2bdb5`|Junction|failed at `GLUE_PROVIDER_PLAN`; uploaded excerpt A of song 1 and B of song 2|360|0|360|`360 × 0.0001818182 = $0.0655`|
|`1c0f1362`|Junction|ready `d3bf130e` 3.62 s; cache warm|0|54|54|`54 × 0.0001818182 = $0.0098`|
|`a9d5f573`|Junction|ready `215700b1` 7.24 s; cache warm|0|109|109|`109 × 0.0001818182 = $0.0198`|
|`edbe5c10`|Junction|ready `85d91979` on RunPod; its ElevenLabs attempt uploaded excerpt A of song 2 and B of song 3, then failed at compose|360|0|360|`360 × 0.0001818182 = $0.0655`|
|`3dd17d33`|Junction|ready `e589e357` 6.877 s; cache warm|0|103|103|`103 × 0.0001818182 = $0.0187`|
|`ae2bbc1c`|Junction|failed at `GLUE_PROVIDER_PLAN`; cache warm, no upload|0|0|0|`$0`|
|`29f2a631`|Junction|ready `e189a7a5` 7.24 s; cache warm|0|109|109|`109 × 0.0001818182 = $0.0198`|
|`418c1075`|Intro|ready `7b954f20` 7.43 s; uploaded excerpt B of song 1|180|111|291|`291 × 0.0001818182 = $0.0529`|
|`cd5377ba`|Outro|ready `a05530eb` 6.877 s; uploaded excerpt A of song 3|180|103|283|`283 × 0.0001818182 = $0.0515`|
|**Total**|||||**1,669**|`1669 × 0.0001818182 = $0.3035`|

This is the ideal 1,506 credits plus 163 credits for the two superseded generations; the superseded
uploads were reused, so they cost nothing extra. The GPU side of the same nine jobs:

|Provider|Window-derived GPU s|USD|
|---|---|---|
|RunPod|203.8 + 300.1 + 19.1 = 523.0|`523.0 × 0.000208333 = $0.1090`|
|Modal|0.8 + 300.1 + 300.2 = 601.1|`601.1 × 0.000222 = $0.1334`|

Both providers now cover the identical nine-job history: `$0.3035 + $0.2424 = $0.5459`, i.e.
**$0.1365 per selected take — 1.99× the ideal $0.0685**. The gap is dominated by the three 300 s
timeout windows and the 204 s RunPod window, which are job-window upper bounds, not measured GPU
seconds: the RunPod endpoint's per-job duration is not readable from this host (RunPod `/status`
returns 404 for those ids) and the Render Worker Lambda's CloudWatch logs are not readable by
`sow-render-worker-deployment-ci` (`logs:FilterLogEvents` denied). ElevenLabs credits are
reconstructed from recorded rows because the key lacks `user_read`; the only unobservable term is a
charge for the three compose requests rejected by `GLUE_PROVIDER_PLAN`, none of which produced a
take.

## 6. 500 Glue Jobs per month

Per-Glue-Job figures are this Songset's four-job mix divided by 4 — the mean of 291 / 469 / 463 /
283 credits = 376.5 credits. Intro and Outro are single-side and cheaper; a Junction-only workload
averages 466 credits (469 and 463) per Glue Job, i.e. `466 × 500 × 0.0001818182 = $42.36` a month
uncached, not $34.23. GPU-only modes assume every Glue Job is served by that provider with
`min_workers = 0`, so each pays a cold start; the cascade mode is RunPod first with the listed
fraction of Glue Jobs falling through to ElevenLabs after a GPU failure.

|Mode|Monthly credits|Monthly USD|
|---|---|---|
|ElevenLabs, uncached|500 × 376.5 = **188,250**|`500 × 0.068455 = $34.23`|
|ElevenLabs, cached excerpts|500 × 106.5 = **53,250**|`500 × 0.019364 = $9.68`|
|RunPod only|0|`500 × 0.00868 = $4.34`|
|Modal only|0|`500 × 0.021564 = $10.78`|
|Cascade, RunPod first, 0 % fall-through|0|`500 × 0.00868 = $4.34`|
|Cascade, 25 % fall-through|125 × 376.5 = 47,063|`4.34 + 125 × 0.068455 = $12.90`|
|Cascade, 50 % fall-through|250 × 376.5 = 94,125|`4.34 + 250 × 0.068455 = $21.45`|

Plan fit: 188,250 credits/month at 500 uncached Glue Jobs exceeds the Creator plan's 121,000
credits; the cached figure of 53,250 fits. At 50 % GPU fall-through the cascade still fits Creator
(94,125 credits), but at 100 % fall-through it does not.

## 7. Method, sources and limits

Rate cards, read 2026-11-29:

|Item|Rate|Source|
|---|---|---|
|ElevenLabs Creator|`$22 / 121,000 = 0.0001818182` per credit|https://elevenlabs.io/pricing|
|Modal L4|`$0.000222/s` (`$0.80/hr`)|https://modal.com/pricing|
|RunPod serverless, 24 GB class|`$0.75/hr = 0.000208333/s`|https://www.runpod.io/pricing|
|RunPod serverless, 16 GB class (sensitivity only)|`$0.58/hr = 0.000161111/s`|https://www.runpod.io/pricing|

The repository's older `$0.40/hr` RunPod figure (`specs/migrate_glue_sampler_to_runpod.md:245`) is
outdated and unused. The live RunPod page enumerates per-class hourly prices that move with
availability; the operator-fixed `$0.75/hr` for the 24 GB class is the headline rate.

Formulas, applied verbatim:

```
ElevenLabs  credits = 180 × uploaded_sides + round(15 × fill_seconds)   # quote.ts:140-144,286-340
            usd     = credits × 0.0001818182                             # Creator, $22/121k

RunPod      cold_job_s = model_load + processing + 10        # claimed 10 s idleTimeout; unconfirmed (§7)
            burst4_s   = model_load + 4 × processing + 10    # one warm worker serves 4 takes
            usd        = s × 0.000208333                     # $0.75/hr, 24 GB class

Modal       cold_job_s = model_load + processing + 60        # Modal default scaledown, billed
            burst4_s   = model_load + 4 × processing + 60    # production modal_app.py sets none
            usd        = s × 0.000222                        # $0.000222/s L4
```

Correction against the first draft of this model: it used `model_load + sampling + processing +
tail`, which double-counts sampling because `processing_seconds` already contains it (proof in §3).
All figures here use the corrected formulas.

Limits:

- Language-model-free arithmetic is not evidence of invoices. Modal bills container start, image
  pull, and volume mount time that the handler's timings do not cover; the 60 s scaledown tail is a
  model of Modal's default, confirmable only against a Modal invoice. Production
  `delivery/simdps-worker/modal_app.py` sets no `scaledown_window`, so the default applies; the POC
  app's 120 s is POC-only and is not used.
- The RunPod row is a secondary source (2026-11-25, same endpoint and L4, production-duration
  toggle, image digest `sha256:23fbb0f5…`, i.e. pre-`f56d7206`). No fresh RunPod timing was
  obtainable on 2026-11-29. Both metered runs (`cost-2026-11-29-runpod`, `cost-2026-11-29-runpod-b`)
  failed every take, and a direct fixture invocation returned exit 23 in 8.02 s. A manual `POST /run`
  plus `status/{id}` poll on the same montage surfaced the worker's own mask: `SimDPS job failed
  (ValueError)` with `executionTime` 227 ms — the job dies inside `validate()`
  (`delivery/simdps-worker/handler.py:63-110`) before any sampling, so this is a rejected contract,
  not slow or broken inference. Re-signing at `X-Amz-Expires=600` (the pre-`f56d7206` window) also
  failed, in 10.5 s. Host-side R2 is fine: `head_bucket`, `put_object`, `get_object` and
  `delete_object` on the scratch bucket `sow-simdps` all pass. The remaining difference is that
  every POC attempt stages into `sow-simdps` while the endpoint's worker is deployed against the
  catalog bucket — the same endpoint returned a verified RunPod result for production Glue Job
  `edbe5c10` on 2026-11-27, staged into `stream-of-worship`. Confirming that needs an endpoint
  reconfiguration (or an image roll) that is a deployment action, not a cost measurement, so it is
  left open here rather than debugged; the report keeps the recorded on-endpoint figure.
- The RunPod cold-start model is **modeled**, not observed. `/health` held `workers.ready = 2` with
  `workers.idle = 2` across ~40 minutes of quiet, which contradicts an `idleTimeout`-driven scale to
  zero; `rest.runpod.io/v1/endpoints/{id}` is unreachable from this host (curl HTTP 000), so
  `workersMin` and `idleTimeout` cannot be confirmed. If the endpoint holds a minimum of one worker,
  the first take of any burst is warm and the per-job GPU cost is closer to the burst/per-take
  figure than to `cold_job_s`, and 500 jobs/month would be priced partly by uptime rather than per
  job.
- Modal measurement provenance: `sow-simdps-poc` had `Tasks: "0"` before the run; the first take
  paid a real cold load (8.824 s) and both takes report `NVIDIA L4`, exactly 319,284 and 303,276
  fill frames at 44.1 kHz — the production geometry. Reproduce with
  `uv run --project lab/poc-scripts --python 3.11 --extra audio_inpaint python lab/poc-scripts/gen_glue_simdps.py --provider modal --production-duration --songset 2ZV5SHjAzw7ceJE-nREs2 --junctions 1,2 --beats 8 --takes 1 --seed-base 0 --steps 100 --run-name cost-2026-11-29-modal`.
- Provider compute only. AWS Lambda, SQS, and R2 are outside the perimeter by decision; a full
  per-render bill must add them separately.
- Commit at write time: `2d69945c958792195fc0d1422de0d598bcfa817c`.

## 8. Appendix: raw measurements

Measured, `lab/poc-scripts/output/simdps-glue/cost-2026-11-29-modal/index.json`:

```json
{"junction":"j1","take":"j1-beats-8","status":"ok","target_seconds":7.24,"target_frames":319284,"guide_frames":9160893,"search_source":"incoming_mix","wall_seconds":86.04,"model":{"model_id":"acestep-v15-base","upstream_revision":"f5175f14b3be67e28ffc7c95874265a0390a9ada","method":"multi","gpu":"NVIDIA L4","seed":0,"steps":100,"sample_rate":44100,"fill_frames":319284,"model_sample_rate":48000,"model_window_frames":[389760,1109760],"model_gap_frames":[576000,923520],"model_load_seconds":8.824,"sampling_seconds":30.792,"processing_seconds":31.18}}
{"junction":"j2","take":"j2-beats-8","status":"check","target_seconds":6.877006802721088,"target_frames":303276,"guide_frames":4835124,"search_source":"incoming_mix","wall_seconds":38.944,"model":{"model_id":"acestep-v15-base","upstream_revision":"f5175f14b3be67e28ffc7c95874265a0390a9ada","method":"multi","gpu":"NVIDIA L4","seed":0,"steps":100,"sample_rate":44100,"fill_frames":303276,"model_sample_rate":48000,"model_window_frames":[380160,1100160],"model_gap_frames":[576000,906096],"model_load_seconds":8.824,"sampling_seconds":25.201,"processing_seconds":25.438}}
```

`j2` status `check` is an automated joint-click flag ("A joint click 2.229x local 99.99th
percentile"), not a provider failure; its fill is the exact production length.

RunPod, secondary source (`lab/poc-scripts/README-inpaint-poc.md:415`), recorded worker output
fields, no `index.json` because both 2026-11-29 runs failed:

```
{"gpu": "NVIDIA L4", "model_load_seconds": 9.055, "sampling_seconds": 18.694, "processing_seconds": 22.607, "wall_seconds": 50.38}
```

Failed runs, for the record: `cost-2026-11-29-runpod` (j1 `RunPod finished without verified audio`,
j2 `Could not stage RunPod inputs`) and `cost-2026-11-29-runpod-b` (both junctions `RunPod finished
without verified audio`); neither wrote a `model` object.

RunPod diagnostic submission, `status/{id}` reply for the j2 montage (seed 0, `a_frames` 529200,
`fill_frames` 303276):

```
{"status": "FAILED", "delayTime": 103, "executionTime": 227, "output": null,
 "error": "{\"error_type\": \"<class 'RuntimeError'>\", \"error_message\": \"SimDPS job failed (ValueError)\", \"error_traceback\": \"... File \\\"/worker/handler.py\\\", line 205, in handler ...\"}"}
```

`executionTime` 227 ms places the failure in contract validation, not inference; the worker masks the
underlying `ValueError` (`handler.py:205` raises `from None`).
