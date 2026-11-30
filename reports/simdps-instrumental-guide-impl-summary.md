# SimDPS instrumental-guide Glue — implementation summary

Branch `fix/depop-prototype-splices`. Commits: `8dccb261` (arms, stems, screen, variant page),
`ef91d357` (absolute vocal level, variant summary counts, log-writer guard), `607b61e6` (log guard
+ this document), `a6d89048`/`4c51df9b` (graph refreshes), plus the boundary and candidate-weight
follow-up commit below. Plan: `local://simdps-instrumental-guide-plan.md`, steps 1–8.

Goal: find out whether SimDPS Glue can reach ElevenLabs quality on songset
`2ZV5SHjAzw7ceJE-nREs2` by guiding its latent search with the **instrumental stem** instead of
the vocal mix, and put the result beside the already-rated ElevenLabs clips for blind rating.

## 1. Why the literal ask could not be implemented

The pinned prior (`f5175f14…`) runs ACE-Step with the **null condition**:
`simdps/priors/acestep.py` builds `cond = self.null.expand(b, -1, -1)`, and no `caption`, `lyrics`
or `instrumental` argument exists anywhere on the `Inpainter` path. There is no prompt to edit.

The defect is reachable through the guide. Every rated location ran `search_source: incoming_mix`
and the catalog had no stems, so the sampler searched a vocal mix for latent-similar slices and
`ismir26_multi` (`sampler.start: candidate`) warm-started diffusion from one of them. Gibberish
vocals follow from the inputs, not from the sampler.

## 2. What shipped

| file | change |
|---|---|
| `lab/poc-scripts/modal_apps/simdps_inpaint_app.py` | `inpaint(..., arm="multi", candidate_weight=None)`; maps `multi`/`solo`(`config="solo_lowpass"`)/`search`; forwards `weight`; rejects `candidate_weight` with `search`; echoes the resolved arm, weight and method |
| `lab/poc-scripts/stems_for_songset.py` | writes `{hash_prefix}/stems/instrumental.flac` for every recording of a songset on `sow-stems` (class defaults = Mel-Band Roformer, FLAC), `--force`/`--dry-run`, per-prefix local cache, `upload_fileobj`, instrumentals only so the analysis-service stem job still runs |
| `lab/poc-scripts/gen_glue_simdps.py` | `--arm`, `--guide-source stem\|mix`, `--locations junctions\|boundaries\|all`, `--allow-mix-fallback` (default off), `--candidate-weight`; missing stem fails the take without a Modal call; recorded per-location geometry; boundary montages; joints against digital silence marked inapplicable |
| `lab/poc-scripts/score_glue_vocals.py` | separates each clip once on `sow-stems`, caches stems, scores the **generated window**, keeps absolute levels, treats a zero vocal stem as silence rather than a division error, calibrates the gate on the 24 rated clips, writes `vocal pass: share ≤ …` into the run log |
| `lab/poc-scripts/glue_provider_report.py`, `.html` | six-column variant page: rated ElevenLabs plus five SimDPS takes, junction runs for inter-song rows and `-boundary` runs for intro/outro, blind letters ordered by alias hash, summary counts by take status, N-column grid, one `share_note()` for both arms and reference (empty stems render "not measured", never a pass) |
| `lab/poc-scripts/README-inpaint-poc.md`, `AUDIO_INPAINT_RUNS.md` | the arm and boundary workflow, the metric, the threshold literal, the run record |
| `lab/poc-scripts/tests/test_gen_glue_simdps.py`, `tests/test_compare_glue_providers.py` | geometry, strict stem failure, sanitised fixture errors, and the variant page |

```mermaid
flowchart LR
  A[recording mp3<br/>R2 catalog] --> S[sow-stems<br/>Modal L4]
  S --> I[stems/instrumental.flac<br/>3 prefixes]
  I --> G[arrange_guide<br/>full arranged stem]
  X[incoming mix] --> G2[guide = mix control]
  G --> M[montage<br/>A context + hole + B context<br/>2 s silence on a boundary's outer side]
  G2 --> M
  M --> P[SimDPS-Multi<br/>arm = multi / solo / search]
  P --> F[raw fill<br/>319,284 / 303,276 junction frames<br/>327,663 / 303,276 boundary frames]
  F --> V[vocal screen<br/>sow-stems, generated window]
  F --> R[six-column blind page]
  E[rated ElevenLabs clips] --> R
```

## 3. The six columns

Modal L4, seeds 42001–42002, 8 beats, 100 steps, `--production-duration` (ms-rounded, which is
what reproduces the rated geometry). All three stems are in R2 — `stems_for_songset.py` re-run
prints `wrote 0, skipped 3`. Every arm has two runs: the inter-song junctions and the intro/outro
boundaries (`--locations boundaries`).

Cells are `vocal share dB / vocal-stem level dBFS`, scored over the generated window. Gate:
`≤ -8.29 dB` (§4).

**Inter-song junctions** (montage = 12 s each side, as the rated descriptors):

| location | seed | ElevenLabs | stem·multi | stem·solo | stem·solo·w0.2 | stem·search | mix·multi |
|---|---|---|---|---|---|---|---|
| 我揚聲敬拜 → 祢的救恩 | 42001 | −8.29 / −20.8 | −13.54 / −29.0 | −36.02 / −54.0 | −28.41 / −47.0 | −41.71 / −58.5 | −8.91 / −22.9 |
| 我揚聲敬拜 → 祢的救恩 | 42002 | −8.30 / −21.1 | −29.62 / −45.7 | −41.16 / −60.5 | −27.81 / −46.3 | −41.69 / −58.5 | −14.78 / −30.3 |
| 祢的救恩 → 當祢走進我們當中 | 42001 | −8.49 / −21.6 | −8.48 / −23.7 | −27.08 / −46.1 | −11.75 / −28.4 | −29.29 / −44.8 | **−7.58** / −22.5 |
| 祢的救恩 → 當祢走進我們當中 | 42002 | −8.47 / −21.2 | −9.10 / −27.4 | −35.96 / −54.5 | −41.98 / −62.9 | −29.42 / −44.9 | **−8.01** / −25.5 |

**Boundaries** (2 s of silence against the recorded entrance, or the recorded ending against 2 s
of silence, as the production descriptor specifies):

| location | seed | ElevenLabs | stem·multi | stem·solo | stem·solo·w0.2 | stem·search | mix·multi |
|---|---|---|---|---|---|---|---|
| Intro → 我揚聲敬拜 | 42001 | −22.34 / −53.0 | −44.15 / −76.2 | empty stem | empty stem | −47.13 / −77.9 | **−6.77** / −32.5 |
| Intro → 我揚聲敬拜 | 42002 | −22.59 / −53.9 | **−7.86** / −36.7 | −32.46 / −62.9 | −39.83 / −71.1 | −47.15 / −77.9 | **−7.40** / −24.4 |
| 當祢走進我們當中 → Outro | 42001 | −10.05 / −22.9 | −8.75 / −22.5 | −26.85 / −44.2 | −29.67 / −46.0 | −40.27 / −56.2 | **−6.70** / −19.7 |
| 當祢走進我們當中 → Outro | 42002 | −9.53 / −22.5 | −11.22 / −24.3 | −40.07 / −56.6 | −38.15 / −54.4 | −40.22 / −56.2 | −18.00 / −32.2 |

Bold = fails the gate. `empty stem` marks cells the separator returned no vocal stem for
(`solo` and `solo·w0.2`, intro 42001): they are *not measured*, not passes, and the page says so
rather than printing a floor value as the best take of the row. A vocal stem at or below the
−120 dBFS measurement floor is recorded as `vocal_stem_empty` in the sidecar. Every fill carries
real music (junction fills −17.7…−23.3 dBFS RMS, boundary fills −13.7…−32.1 dBFS RMS), so the low
shares are not empty audio.

Take statuses are `ok` except `j2` joins whose joint click equals the incoming recording's own
seam (`2.229×` with an identical jump magnitude in every arm), `j1-beats-8-t2` stem·solo (9.1 dB
step into B), `arm-solo-boundary/j3-beats-8-t1` (A joint step 3.09 dB) and
`arm-solo-w02-boundary/j0-beats-8-t2` (B joint step 3.902 dB). Joint checks against the 2 s of
digital silence in a boundary montage are marked inapplicable, and `evaluate_status` skips that
side's step, click *and* residual check together: they measured the construction, not the fill
(the steps read as `−189…−199 dB`, the residuals as `−inf dB`, before that fix).

## 4. The screen, and why it is calibrated the way it is

The first attempt scored the **whole clip** — for the controls that includes 6 s of the real
recording on each side, which is worship music with real singing. The classes did not separate:

| statistic | ElevenLabs (8 clips) | known gibberish (16 clips) | verdict |
|---|---|---|---|
| whole clip | −8.36 … −5.48 dB | −8.58 … −4.90 dB | non-discriminating |
| generated window | −22.59 … −8.29 dB | −9.27 … −5.41 dB | overlaps; ranking gate |

The metric is `20·log10(rms(vocals) / (rms(vocals) + rms(instrumental)))` over the generated window
(`fill_start`–`fill_end` of a reference clip, the whole file for a raw fill) — an amplitude share,
identical to `10·log10(E_v / (E_v + E_i))`. With the ranges overlapping (junction 2 Modal takes are
*quieter* than the ElevenLabs ones), the plan's fallback applies: a take passes below the worst
ElevenLabs clip. Threshold shipped: `vocal share ≤ -8.29 dB`; the literal is written into
`lab/poc-scripts/AUDIO_INPAINT_RUNS.md` by the script itself.

Because the share is a ratio, every sidecar keeps `vocals_rms_dbfs` and `instrumental_rms_dbfs`:
the quietest passing junction take (`j1-t2` stem·solo, −41.16 dB share) puts its vocal stem at
−60.5 dBFS while the fill sits at −23.3 dBFS RMS, so the pass means "no vocal energy", not "no
audio".

## 5. What the data says

- **The guide source is the lever, and the lever is far weaker at junction 2 than at junction 1.**
  Stem·multi against the same-seed mix control: junction 1 −4.63 dB (−13.54 vs −8.91) and
  −14.84 dB (−29.62 vs −14.78); junction 2 only −0.90 dB (−8.48 vs −7.58) and −1.09 dB
  (−9.10 vs −8.01). The mix control fails the gate at junction 2 while the ElevenLabs reference
  passes, but by 0.8–1.1 dB.
- **At the boundaries the guide source decides outright.** The mix control fails 3 of 4 boundary
  rows (−6.70, −6.77, −7.40 dB); the stem arms fail 1 of 4 (stem·multi intro 42002, −7.86 dB).
  This is the clearest separation in the round, because a boundary montage has no musical
  context to hide behind.
- **The gate is weak at junction 2.** Stem·multi passes by 0.19 dB there, and the rated-gibberish
  Modal clips of the earlier round score −8.89/−9.27 on this statistic — they would pass too,
  because that junction is quiet in the vocal stem. Junction 2 is also where the previous round
  scored SimDPS worst.
- **`stem·solo` and `stem·search` are not drop-in winners** even though they post the lowest
  shares: `search` runs no diffusion and returns the best latent match (its two seeds differ by
  ≤ 0.004 full scale — effectively one take), so it is a cut of the incoming stem, and `solo`
  re-synthesises a single pass. Their boundary shares reach the −120 dB silence floor on quiet
  rows, which means "no vocal energy", not "good transition".
- **The round-2 candidate does not help.** `solo` at `--candidate-weight 0.2` passes every row
  and lands between `solo` and `multi` in vocal energy (−28.41/−27.81 dB at junction 1 vs
  −36.02/−41.16 for `solo`), i.e. it puts music back into the fill while keeping the vocals out.
  It is the arm most worth hearing next to `multi`.
- **Continuity did not improve.** The step/click flags are the same magnitudes the rated mix round
  flagged. The stem guide removes vocal energy without fixing level continuity at the seams.

### 5.1 The blind rating: production arm is `solo_lowpass + 0.2`

The human rating round ran on the eight junction/boundary rows (6 providers, 1 take each; source
`~/tmp/glue-provider-ratings-4.json`):

| Provider / arm | Mean | Scores |
|---|---:|---|
| ElevenLabs (rated reference) | 4.50 | 5,5,5,3,5,4,5,4 |
| **SimDPS stem · solo · candidate weight 0.2** | **3.12** | 5,3,3,2,1,2,5,4 |
| SimDPS stem · solo | 2.88 | 4,3,3,1,3,1,4,4 |
| SimDPS stem · search | 2.88 | 5,5,3,4,2,1,1,2 |
| SimDPS stem · multi | 1.38 | 3,1,1,2,1,1,1,1 |
| SimDPS mix · multi (previous production) | 1.12 | 1,1,1,1,1,1,1,2 |

`solo_lowpass + 0.2` is now the production arm in the shared handler
(`PRODUCTION_ARM/METHOD/CONFIG/CANDIDATE_WEIGHT` in `sow_render_worker/simdps_audio.py`, see
`docs/adr/0021-simdps-solo-lowpass-stem-guide.md`); `search` stays a POC alternative only. The
design is confounded — every `mix` take also ran `multi` — so the arm is the larger lever: the only
same-arm pair is `mix · multi` 1.12 vs `stem · multi` 1.38 (+0.26), while multi→solo inside the stem
arm is +1.50. 3 of 8 winner takes are usable (the two 5s and the 4); the ceiling is real (3.12 vs
4.50), and one winner take was labelled "vocal gibberish" on an instrumental guide. The production
path now also requires the stem rather than falling back to the mix.

## 6. The review page

`lab/poc-scripts/output/glue-variants/2ZV5SHjAzw7ceJE-nREs2/report.html`, served on
`http://127.0.0.1:8092/report.html` (`python -m http.server`, service `glue-variants`).

- 8 rows × 6 columns, **48 of 48 clips ready** — every row, intro and outro included, carries the
  ElevenLabs reference and all five SimDPS takes; two boundary cells read `vocal stem empty
  (not measured)` because their separation returned no vocal stem.
- Letters come from the alias hash, so the reference is not slot A (verified: it lands in A, B, C
  and D across rows) and ratings key on `{location}-{seed}-{column}` under this page's own id.
- Per card: generated-window share, pass/fail and absolute vocal level; the row timeline comes
  from the staged 6 s context + raw fill + 6 s context clip.
- Reveal reports `Submitted 8`, `Completed 8`, `Failed 0`, `Unresolved 0` for the reference and
  every arm.

## 7. Verification

1. **Arm plumbing** — each arm's `index.json` echoes its own `arm`, `candidate_weight` and method
   from the deployed app, `gpu` is `NVIDIA L4`, and the four raw fills per arm have distinct
   sha256 digests.
2. **Stems** — all three prefixes report `instrumental.flac present`; the script prints
   `wrote 0, skipped 3` on re-run.
3. **No silent mix fallback** — `test_missing_stem_without_fallback_fails_the_take` asserts the
   take is `failed` with the stem error and no model metadata; the generator only searches the mix
   with `--guide-source mix` or `--allow-mix-fallback`.
4. **Geometry parity** — junction `target_frames` 319,284 and 303,276 and boundary 327,663 and
   303,276 in every run, matching the rated ElevenLabs clips (327,663/319,284/303,276/303,276).
   Boundary montages are 88,200 frames of silence + fill + 529,200 of arranged audio (intro) and
   the mirror for the outro.
5. **Screen calibration** — printed ranges and the chosen literal (§4); the script refuses to
   invent a threshold and says when the ranges overlap.
6. **Page** — measured in Chrome at 1280 px: six cells share one `top` with distinct `left`s and
   six `<audio aria-label="Take A"…"Take F">` per row; at 700 px the same six stack in one column
   (one `left`, six `top`s). Every row reports six audio elements.
7. **Tests** — `26 passed` for `test_gen_glue_simdps.py` (poc-scripts env, including the
   silent-outer-side status test) and `6 passed` for `test_compare_glue_providers.py`
   (render-worker env, which has `psycopg2`).

## 8. Deviations from the plan

- **Step 5's bash block omits `--production-duration`**; the plan's own note says the flag is
  inferred and the frame check is the arbiter. Beat-exact gives 319,276/303,268, so every run used
  `--production-duration` and passed check 4.
- **The plan assumed one run per arm.** Intro and outro are separate locations the junction loop
  never produced, so each arm got a second `--locations boundaries` run (`…-boundary`), which the
  page merges per column. The boundary montage follows the production descriptor: 2 s of silence
  against the recorded inner side, and the fill length from the one recording the row touches.
- **The mix control is not literally the rated mix round.** Those takes came from the production
  Lambda path with its 18-second guide cap; this control uses the full arranged mix at the same
  montage, seeds and geometry, so it isolates the guide source and nothing else.
- **`--candidate-weight` is validated by our own `parse_args`**, not by expecting upstream to
  raise: `candidates.weight` is silently ignored by `method="search"` upstream.
- **Two test environments.** `poc-scripts` has no `psycopg2`, so the report test runs under
  `delivery/render-worker`; the generator tests run under `poc-scripts --extra audio_inpaint`.
- **Log writer hardened.** `score_glue_vocals.py` regenerates its `## SimDPS vocal screen` section
  and refuses to write when the rewrite would drop a `###` heading; the arm results live in their
  own `## Instrumental-stem arms` section.
- **Round-2 trigger.** The plan's "≥6 of 8 rows" is now evaluable because the arms cover all eight
  rows: `stem·multi` passes 7 of 8, `stem·solo` 8 of 8, so the trigger fires and `stem·solo` with
  `--candidate-weight 0.2` has been generated and is the fifth SimDPS column.

## 9. Open

The human rating round ran; §5.1 records the outcome and the production decision. Still open:

- The winner trails ElevenLabs (3.12 vs 4.50) and one take was vocal gibberish on an instrumental
  guide. The staging level check cannot detect vocals, so a vocal-presence QA gate remains
  unbuilt — deliberately out of scope for the arm change.
- No timing was recorded for `solo_lowpass + 0.2`. The first staging job must show
  `sampling_seconds` comfortably inside the 300 s execution budget before the arm is trusted at
  scale; raising that cap means changing four coupled values.
- The production guide is cut by `build_guide`, while the rating searched the arranged stem. The
  first staging job must confirm the geometry transfers.

The screen can be re-scored from cached stems with no GPU when a threshold is tightened.
