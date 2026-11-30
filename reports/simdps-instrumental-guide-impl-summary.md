# SimDPS instrumental-guide Glue — implementation summary

Branch `fix/depop-prototype-splices`. Commits: `8dccb261` (arms, stems, screen, variant page),
`ef91d357` (absolute vocal level, variant summary counts, log-writer guard), `a6d89048`
(graph refresh). Plan: `local://simdps-instrumental-guide-plan.md`, steps 1–8.

Goal: find out whether SimDPS Glue can reach ElevenLabs quality on songset
`2ZV5SHjAzw7ceJE-nREs2` by guiding its latent search with the **instrumental stem** instead of
the vocal mix, and put the result next to the already-rated ElevenLabs clips for blind rating.

## 1. Why the literal ask could not be implemented

The pinned prior (`f5175f14…`) runs ACE-Step with the **null condition**: `simdps/priors/acestep.py`
builds `cond = self.null.expand(b, -1, -1)` and no `caption`, `lyrics` or `instrumental` argument
exists anywhere on the `Inpainter` path. There is no prompt string to edit.

The defect is reachable through the guide. Every rated location ran
`search_source: incoming_mix` and the catalog had no stems, so the sampler searched a vocal mix
for latent-similar slices and `ismir26_multi` (`sampler.start: candidate`) warm-started diffusion
from one of them. Gibberish vocals follow from the inputs, not from the sampler.

## 2. What shipped

| file | change |
|---|---|
| `lab/poc-scripts/modal_apps/simdps_inpaint_app.py` | `inpaint(..., arm="multi", candidate_weight=None)`; maps `multi`/`solo`(`config="solo_lowpass"`)/`search`; forwards `weight`; rejects `candidate_weight` with `search`; echoes the resolved `arm`, `candidate_weight` and method |
| `lab/poc-scripts/stems_for_songset.py` | writes `{hash_prefix}/stems/instrumental.flac` for every recording of a songset on `sow-stems` (class defaults = Mel-Band Roformer, FLAC), `--force`/`--dry-run`, per-prefix local FLAC cache, `upload_fileobj`, instrumentals only so the analysis-service stem job still runs |
| `lab/poc-scripts/gen_glue_simdps.py` | `--arm`, `--guide-source stem\|mix`, `--allow-mix-fallback` (default off), `--candidate-weight`; missing stem fails the take without a Modal call; guide-length preflight; `index["arm"]`/`guide_source`; metadata cross-check |
| `lab/poc-scripts/score_glue_vocals.py` | separates each clip once on `sow-stems`, caches stems, scores the **generated window**, keeps absolute levels, calibrates the gate on the 24 rated clips, writes `vocal pass: share ≤ …` into the run log |
| `lab/poc-scripts/glue_provider_report.py`, `.html` | five-column variant page with the rated ElevenLabs control, blind letters ordered by alias hash, summary counts by take status, N-column grid |
| `lab/poc-scripts/README-inpaint-poc.md`, `AUDIO_INPAINT_RUNS.md` | the arm workflow, the metric, the threshold literal, the run record |
| `lab/poc-scripts/tests/test_gen_glue_simdps.py`, `tests/test_compare_glue_providers.py` | property tests for geometry, strict stem failure, sanitised fixture errors, and the variant page |

```mermaid
flowchart LR
  A[recording mp3<br/>R2 catalog] --> S[sow-stems<br/>Modal L4]
  S --> I[stems/instrumental.flac<br/>3 prefixes]
  I --> G[arrange_guide<br/>full arranged stem]
  X[incoming mix] --> G2[guide = mix control]
  G --> M[montage<br/>A + hole + B]
  G2 --> M
  M --> P[SimDPS-Multi<br/>arm = multi / solo / search]
  P --> F[raw fill<br/>319,284 / 303,276 frames]
  F --> V[vocal screen<br/>sow-stems, generated window]
  F --> R[five-column blind page]
  E[rated ElevenLabs clips] --> R
```

## 3. The four arms

Modal L4, seeds 42001–42002, 8 beats, 100 steps, `--production-duration` (ms-rounded, which is what
reproduces the rated geometry: 319,284 frames at junction 1 and 303,276 at junction 2). All three
stems are in R2 — `stems_for_songset.py` re-run prints `wrote 0, skipped 3`.

Cells are `vocal share dB / vocal-stem level dBFS`, scored over the generated window. Gate:
`≤ -8.29 dB` (§4).

| location | seed | ElevenLabs | stem·multi | stem·solo | stem·search | mix·multi |
|---|---|---|---|---|---|---|
| 我揚聲敬拜 → 祢的救恩 | 42001 | −8.29 / −20.8 | −13.54 / −29.0 | −36.02 / −54.0 | −41.71 / −58.5 | −8.91 / −22.9 |
| 我揚聲敬拜 → 祢的救恩 | 42002 | −8.30 / −21.1 | −29.62 / −45.7 | −41.16 / −60.5 | −41.69 / −58.5 | −14.78 / −30.3 |
| 祢的救恩 → 當祢走進我們當中 | 42001 | −8.49 / −21.6 | −8.48 / −23.7 | −27.08 / −46.1 | −29.29 / −44.8 | **−7.58** / −22.5 |
| 祢的救恩 → 當祢走進我們當中 | 42002 | −8.47 / −21.2 | −9.10 / −27.4 | −35.96 / −54.5 | −29.42 / −44.9 | **−8.01** / −25.5 |

Bold = fails the gate. Every arm take carries real music (fills −17.7…−23.3 dBFS RMS, peaks
0.50–0.99), so the low shares are not silence.

Arm statuses were `ok` except the takes below; the flagged quantity is the joint check, and the
`2.229×` ratio recurs with an identical jump magnitude (0.324951) in every arm at junction 2,
so it does not distinguish between methods.

| take | joint flag |
|---|---|
| `j1-beats-8-t1` stem·multi | B step 4.801 dB |
| `j1-beats-8-t2` stem·solo | A step −14.593 dB, B step 9.101 dB |
| `j2-beats-8-t1` stem·multi / stem·solo / stem·search | A jump 2.229× local p99.99 |
| `j2-beats-8-t2` stem·multi / stem·solo / stem·search / mix·multi | A jump 2.229× / 2.229× / 2.229× / 2.16× |

## 4. The screen, and why it is calibrated the way it is

First attempt scored the **whole clip** — for the controls that includes 6 s of the real recording
on each side, which is worship music with real singing. The classes did not separate, and the
ElevenLabs and gibberish ranges pointed the wrong way:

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

Because the share is a ratio, every sidecar now also keeps `vocals_rms_dbfs` and
`instrumental_rms_dbfs`: the quietest passing take (`j1-t2` stem·solo, −41.16 dB share) puts its
vocal stem at −60.5 dBFS while the fill itself sits at −23.3 dBFS RMS, so the pass means "no vocal
energy", not "no audio".

## 5. What the data says

- **The guide source is the lever.** At junction 1 the stem-guided multi take is 4.6–14.8 dB below
  the mix-guided control on the same seeds; the mix control fails the gate at junction 2 while the
  ElevenLabs reference at that location passes.
- **But 8.29 dB is a weak gate at junction 2.** The stem·multi take passes by 0.19 dB there, and the
  rated-gibberish Modal clips of the earlier round scored −8.89/−9.27 on this statistic — i.e. they
  would also pass, because that junction's source material is quiet in the vocal stem. Junction 2
  was also where the previous round scored SimDPS worst.
- **`stem·solo` and `stem·search` are not drop-in winners** even though they post the lowest shares:
  `search` runs no diffusion and returns the best latent match (its two seeds differ by ≤ 0.004 full
  scale — effectively one take), so it is a cut of the incoming stem, and `solo` re-synthesises a
  single pass. Neither trades the gibberish for continuity: `j1-t2` stem·solo carries a 9.1 dB level
  step into B.
- **Continuity did not improve.** The step/click flags are the same magnitudes the rated mix round
  flagged. The stem guide removes vocal energy without fixing level continuity at the seams.

## 6. The review page

`lab/poc-scripts/output/glue-variants/2ZV5SHjAzw7ceJE-nREs2/report.html`, served on
`http://127.0.0.1:8092/report.html` (`python -m http.server`, service `glue-variants`).

- 8 rows × 5 columns, 24 of 40 clips ready: intro and outro rows carry the ElevenLabs reference
  only, because this generator produces inter-song junctions and not boundary targets.
- Letters come from the alias hash, so the reference is not slot A (verified: it lands in A, B, D
  and E across rows) and ratings key on `{location}-{seed}-{column}` under this page's own id.
- Per card: generated-window share, pass/fail and absolute vocal level; the row timeline comes from
  the staged 6 s context + raw fill + 6 s context clip.
- Reveal now reports `Submitted 8/4/4/4/4`, `Completed` the same, `Failed 0`, `Unresolved 4` per arm
  (the intro/outro rows the arms do not generate), instead of 0/0/8.

## 7. Verification

1. **Arm plumbing** — each arm's `index.json` echoes its own `arm` and method (`multi`/`solo`/
   `search`) from the deployed app, `gpu` is `NVIDIA L4`, and the four raw fills per arm have
   distinct sha256 digests.
2. **Stems** — all three prefixes report `instrumental.flac present`; the script prints
   `wrote 0, skipped 3` on re-run.
3. **No silent mix fallback** — `test_missing_stem_without_fallback_fails_the_take` asserts the take
   is `failed` with the stem error and no model metadata; the generator only searches the mix with
   `--guide-source mix` or `--allow-mix-fallback`.
4. **Geometry parity** — `target_frames` 319,284 and 303,276 for junctions 1 and 2 in all four runs,
   matching the rated ElevenLabs clips.
5. **Screen calibration** — printed ranges and the chosen literal (§4); the script refuses to invent
   a threshold and says when the ranges overlap.
6. **Page** — measured in Chrome at 1280 px: five cells share one `top` with distinct `left`s
   (65, 297, 529, 761, 993) and five `<audio aria-label="Take A"…"Take E">`; at 700 px the same five
   cells stack in one column (one `left`, five `top`s). Reveal re-labels all five.
7. **Tests** — `25 passed` for `test_gen_glue_simdps.py` (poc-scripts env) and `6 passed` for
   `test_compare_glue_providers.py` (render-worker env, which has `psycopg2`).

## 8. Deviations from the plan

- **Step 5's bash block omits `--production-duration`**; the plan's own note says the flag is
  inferred and the frame check is the arbiter. Beat-exact gives 319,276/303,268, so all four runs used
  `--production-duration` and passed check 4.
- **The four arms cover 2 of the 4 rated locations** (`j1`, `j2`). Intro/outro are boundary targets
  the generator never emits, so the page shows them with the ElevenLabs reference only rather than
  pretending the arms reach them. Round-2 rule "≥6 of 8 rows" therefore cannot be evaluated as
  written; the arms have 4 junction rows each, all of which pass.
- **The mix control is not literally the rated mix round.** Those takes came from the production
  Lambda path with its 18-second guide cap; this control uses the full arranged mix at the same
  montage, seeds and geometry, so it isolates the guide source and nothing else.
- **`--candidate-weight` is validated by our own `parse_args`**, not by expecting upstream to raise:
  `candidates.weight` is silently ignored by `method="search"` upstream.
- **Two test environments.** `poc-scripts` has no `psycopg2`, so the report test runs under
  `delivery/render-worker`; the generator tests run under `poc-scripts --extra audio_inpaint`.
- **Log writer hardened.** `score_glue_vocals.py` regenerates its `## SimDPS vocal screen` section,
  and the first version silently deleted a trailing `###` subsection. The arm results now live in
  their own `## Instrumental-stem arms` section and `write_log` refuses to write when the rewrite
  would drop a `###` heading.

## 9. Open

The human rating round has not happened yet — that is the stopping condition in plan step 8, not
code. The page is up for it. Mechanism plumbed for a possible round 2: `--candidate-weight`, and
the screen can be re-scored from cached stems with no GPU when the threshold is tightened.
