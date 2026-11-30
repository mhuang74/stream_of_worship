# Audio-inpaint POC runs

Usage for every inpaint script: [README-inpaint-poc.md](README-inpaint-poc.md).

Listening pages for the seam inpainting proof of concept, under `output/audio-inpaint/`
(that directory is git-ignored: the runs are local artifacts, this file is the record).
Each run directory holds
`index.json` (every prompt, seed, parameter and measurement), `clips/` (the listenable
splices), `bridges/` (the generated region only), `montages/` (what was uploaded),
`fills/` (gap mode: the raw model fill), `reference/`, `context/` and `report.html`.

Serve a page (the audio `src`s are relative, so open it over HTTP, not `file://`):

```bash
cd lab/poc-scripts/output/audio-inpaint/run5-arranged && python -m http.server 8090
# then http://localhost:8090/report.html
```

Each take is scored 0–10 on five weighted criteria in the run's own `report.html`; the
guide at the top of every report lists the measured proxy for each criterion.

`build_inpaint_review_index.py` writes the page above all of them — `output/audio-inpaint/index.html`
(same server, `/index.html`): one row per run, every bridge variant with both engines side by
side, and every gap take with `raw`/`trim`/`grid` plus the measured reason a take was refused.
It reads each run's `index.json` and its `clips/`/`bridges/` files, so it only works on a machine
holding the runs: the page is a view over those git-ignored artifacts, not something a clone can
rebuild.

```bash
uv run --project lab/poc-scripts --extra audio_inpaint \
  python lab/poc-scripts/build_inpaint_review_index.py --root lab/poc-scripts/output/audio-inpaint
```

## Runs

| run | mode | engine | model | records | wall | GPU | what it is |
|---|---|---|---|---|---|---|---|
| `run1` | bridge | base | `acestep-v15-base` | 15 (15 ok) | 542.7 s | — | the original 2-pass half-hole run; kept as the defect reference |
| `run2` | gap | sa3 | `sa3-small-music` | 14 (14 ok) | — | — | Stable Audio 3 on the 1.393 s production gap |
| `run3` | gap | sa3 | `sa3-small-music` | 21 (20 ok) | — | — | run2 plus onset-based `trim`/`grid` timing correction |
| `run5-arranged` | bridge | base | `acestep-v15-base` | 45 (45 ok) | 801.0 s | 378.3 s | boundary 8 s and 16 s bridges (15 s context), intra 8 s bridges (8 s context) |
| `run5-arranged-sa3` | bridge | sa3 | `sa3-medium` | 45 (45 ok) | 376.0 s | 42.0 s | same geometry on Stable Audio 3 medium |
| `run6-full-arranged` | bridge | base | `acestep-v15-base` | 45 (45 ok) | 3404.7 s | 2674.8 s | whole arranged-song input (146.51 s + 177.31 s); boundary 8/16 s + intra 8 s |
| `run6-full-arranged-sa3` | bridge | sa3 | `sa3-medium` | 45 (45 ok) | 787.1 s | 147.6 s | same whole-song input on SA3 medium; a dead head on 24 of the 36 boundary takes, head pad 0.15–3.0 s |
| `run5-gap` | gap | base | `acestep-v15-base` | 18 (13 ok) | 117.0 s | 45.0 s | the 2-beat gap, `raw`/`trim`/`grid` per take |
| `run5-gap-sa3` | gap | sa3 | `sa3-medium` | 14 (2 ok) | 98.8 s | 5.6 s | same, on SA3 medium |

A gap take makes one model call and writes up to three records (`raw`, `trim`, `grid`);
a take that fails at the raw stage writes one, which is why `run5-gap-sa3` has 14
records for 6 takes.

Reproduce (all four in parallel, ~15 min wall, ~470 s GPU — one model call per take:
378 s base bridge + 42 s SA3 bridge + 45 s base gap + 6 s SA3 gap):

```bash
uv run --project lab/poc-scripts --extra audio_inpaint \
  python lab/poc-scripts/gen_seam_inpaint_acestep.py --songset hbWfCccGxN_JLQGBEqmdu \
  --out lab/poc-scripts/output/audio-inpaint/rerun-bridge
# ... --engine sa3 for the SA3 bridge; --mode gap [--engine sa3] for the gap runs
```

A take whose clip and sidecar exist is skipped, so a re-run into the same `--out`
resumes; `--force` regenerates every take. `--lengths` defaults to `8,16`, `--takes` to 3.

`--mode gap` forces `align=incoming`; the gap is two beats at B's 86.13281 BPM
(1.393 s = 61,431 frames). `--context-seconds N` sets how much arranged audio is
uploaded each side (default 0: the whole arranged audio on each side). The intra seam
has only 8 s of arranged audio per side, so its montages record 8 s even at the
whole-song default.

## Bridges: 45 takes each (boundary 8 s and 16 s holes at 15 s context, intra 8 s at 8 s)

| measured | ACE-Step base | SA3 medium | run1 reference |
|---|---|---|---|
| join RMS step, left | 2.22 dB (0.64–3.74) | 2.27 dB (1.90–4.95) | — |
| join RMS step, right (after the 0.5 s handoff) | −3.84 dB | −3.99 dB | — |
| raw right splice (what the handoff replaced) | 0.43 dB, up to 6.9 | 4.87 dB, up to 16.2 | — |
| chroma vs real A / B | 0.37 / 0.40 | 0.65 / 0.45 | 0.12–0.16 |
| stereo L/R coherence | 0.84 (0.50–0.99) | 0.60 (0.01–0.84) | 0.00–0.23 |
| A audio borrowed for the head | 0.17 s | 0.75 s (0.15–2.40) | — |
| GPU per take | 8.4 s | 0.9 s | 2–5 s (17 s montage) |

Both engines now land on the real audio at both joins: the head is A's own recording
(only where the model fades in), the tail is B's first 0.5 s sample for sample, and
nothing in the uploaded contexts is generated. Base wins on stereo coherence and raw
tail behaviour; SA3 wins on key/harmony agreement with A and is ~9× faster.

## Gap: the 1.393 s production gap

ACE-Step base fills it; SA3 medium does not.

| | ok / refused | beat-two peak error | trailing dead air |
|---|---|---|---|
| base `raw` | 6 / 0 | −26.8 … +44.1 ms | 0–0.02 ms |
| base `trim` | 5 / 1 | −45.7 … +44.2 ms | 23–46 ms |
| base `grid` | 2 / 4 | +13.4, +36.4 ms | 0.02 ms (ok); 68–90 ms (refused) |
| SA3, all corrections | 2 / 12 | +16.6, +39.8 ms | 0–0.02 ms (ok); 58 ms (refused) |

For a gap the right join is expected to be *positive*: the fill's last hit decays into
B's downbeat, so `join_rms_jump_db.right` reads −0.4 … +23.9 dB on the ok rows (SA3's
single ok `grid` row is the −0.4) and that is the transition, not a defect. The gate
here is trailing dead air (refused above 50 ms) and unstaged residue, not the step: a
fill that stops 90 ms before the downbeat leaves a hole in the music, while a fill
whose tail rings 20 dB under a downbeat is a drum fill.

SA3's refusals are its own output: 2 fills came back as −66 dB RMS silence and 9 could
not be staged (residual 17–42 dB after an 18 dB edge ramp). The `grid` refusals are the
stretch-then-pad shape: `grid` stretches the fill and zero-pads the remainder, which run3
shipped as reported dead air and this run refuses above 50 ms.

## What changed to get here

In short: one repaint pass with a mask around the hole, recordings-sourced key/tempo, a
30 s style reference, a context cap per side — 15 s in run5, lifted in run6 once A's own
post-seam audio was measured to cover SA3's fade-in (see below) — level staging anchored on
the joints instead of means, real-audio handoffs at both ends, and model failures
refused rather than spliced.

`run6` lifts that cap and its table rows and report links carry the measured long-input
behaviour: ACE-Step base gains nothing and stays clean (head pad 0.15 s — the bare lead, no
dead head — on every boundary take), while SA3 opens the hole from digital silence on 24 of
the 36 boundary takes: 0.55–1.05 s on 6 of the 18 8 s holes, and 1.3–2.85 s on all 18 16 s
holes. The head pad replaces that head with A's own post-seam continuation (dead head plus a
0.15 s lead), so `dead edge 0.0` describes the padded head. Six 16 s takes sit at the 3.0 s
`HEAD_PAD_MAX_SECONDS` ceiling — A's audio runs out there — so any residue past 3.0 s is not
measured; the per-take `head pad` and `dead edge` numbers in each report are that finding.

## Implementation summary

What changed and why, the measured results, the review surfaces and the verification:
`reports/audio_inpaint_poc_impl_summary.md`.

## SimDPS vocal screen

`vocal pass: share ≤ -6.96 dB` (worst-control; ElevenLabs -86.45 … -6.96 dB, gibberish -16.40 … -5.17 dB; the ranges overlap — ranking gate).

Measured by `score_glue_vocals.py`: `sow-stems` separates each clip, and the share is
`20·log10(rms(vocals) / (rms(vocals) + rms(instrumental)))` over the generated window
(`fill_start`–`fill_end` of a reference clip, the whole file for a raw fill). The recorded
context column is the same statistic over the clip's real audio, whose singing is why the
whole-clip share cannot separate the classes. The vocals column is the absolute level of the
vocal stem over the same window: the share is a ratio, so a silent vocal stem passes without
the take carrying any music either.

| clip | generated window (dB) | recorded context (dB) | vocals (dBFS) | pass |
|---|---|---|---|---|
| `0-42001-elevenlabs` | -23.31 | -5.86 | -54.1 | yes |
| `0-42001-modal` | -5.17 | -5.87 | -31.0 | no |
| `0-42001-runpod` | -5.70 | -5.88 | -32.1 | no |
| `0-42002-elevenlabs` | -22.80 | -5.86 | -54.1 | yes |
| `0-42002-modal` | -5.85 | -5.86 | -31.5 | no |
| `0-42002-runpod` | -6.02 | -5.91 | -31.6 | no |
| `1-42001-elevenlabs` | -86.45 | -7.47 | -107.9 | yes |
| `1-42001-modal` | -11.73 | -7.45 | -28.3 | yes |
| `1-42001-runpod` | -16.40 | -7.47 | -34.1 | yes |
| `1-42002-elevenlabs` | -66.64 | -7.46 | -91.9 | yes |
| `1-42002-modal` | -12.68 | -7.46 | -31.0 | yes |
| `1-42002-runpod` | -11.16 | -7.45 | -28.4 | yes |
| `2-42001-elevenlabs` | -7.44 | -7.84 | -25.1 | yes |
| `2-42001-modal` | -8.74 | -7.95 | -28.0 | yes |
| `2-42001-runpod` | -11.01 | -7.89 | -30.8 | yes |
| `2-42002-elevenlabs` | -6.96 | -8.01 | -26.5 | yes |
| `2-42002-modal` | -9.52 | -7.97 | -28.0 | yes |
| `2-42002-runpod` | -6.20 | -8.03 | -26.4 | no |
| `3-42001-elevenlabs` | -23.08 | -7.25 | -48.5 | yes |
| `3-42001-modal` | -8.57 | -7.35 | -20.5 | yes |
| `3-42001-runpod` | -7.88 | -7.23 | -19.2 | yes |
| `3-42002-elevenlabs` | -22.17 | -7.28 | -47.2 | yes |
| `3-42002-modal` | -7.44 | -6.96 | -18.6 | yes |
| `3-42002-runpod` | -7.54 | -7.20 | -18.6 | yes |

## Instrumental-stem arms

Five arms on songset `2ZV5SHjAzw7ceJE-nREs2`, Modal L4, seeds 42001-42002, 8 beats, 100 steps,
`--production-duration` (319,284 frames at junction 1, 303,276 at junction 2, 327,663 and
303,276 at the boundaries — the rated ElevenLabs geometry). Every arm searched the catalog
instrumental stem except `mix-multi`, which searched the incoming mix with the same montage as
the rated round. Each arm ran twice: `--locations junctions` and `--locations boundaries`.
The screen above passes at `≤ -6.96 dB`; lower is less vocal. That threshold is the
worst ElevenLabs control, so it separates nothing the classes did not already: the
regenerated ElevenLabs controls span `-86.45 … -6.96 dB` and the gibberish controls
`-16.40 … -5.17 dB`, and they interleave. The screen ranks a take against the control
material; it does not certify that a passing take is free of vocals.

Junctions (12 s of arranged audio each side):

| location | seed | ElevenLabs | stem · multi | stem · solo | stem · solo · w0.2 | stem · search | mix · multi |
|---|---|---|---|---|---|---|---|
| 我揚聲敬拜 → 祢的救恩 | 42001 | -86.45 | -13.54 | -36.02 | -28.41 | -41.71 | -8.91 |
| 我揚聲敬拜 → 祢的救恩 | 42002 | -66.64 | -29.62 | -41.16 | -27.81 | -41.69 | -14.78 |
| 祢的救恩 → 當祢走進我們當中 | 42001 | -7.44 | -8.48 | -27.08 | -11.75 | -29.29 | -7.58 |
| 祢的救恩 → 當祢走進我們當中 | 42002 | -6.96 | -9.10 | -35.96 | -41.98 | -29.42 | -8.01 |

Intro and outro (2 s of digital silence on the outer side, as the production descriptor):

| location | seed | ElevenLabs | stem · multi | stem · solo | stem · solo · w0.2 | stem · search | mix · multi |
|---|---|---|---|---|---|---|---|
| Intro → 我揚聲敬拜 | 42001 | -23.31 | -44.15 | empty | empty | -47.13 | **-6.77** |
| Intro → 我揚聲敬拜 | 42002 | -22.80 | -7.86 | -32.46 | -39.83 | -47.15 | **-7.40** |
| 當祢走進我們當中 → Outro | 42001 | -23.08 | -8.75 | -26.85 | -29.67 | -40.27 | **-6.70** |
| 當祢走進我們當中 → Outro | 42002 | -22.17 | -11.22 | -40.07 | -38.15 | -40.22 | -18.00 |

Bold fails the gate. All sixteen junction takes pass; the boundary rows are where the guide
source decides — the mix control fails three of four and every stem-arm cell passes. Those
three failures sit at `-6.77`, `-7.40` and `-6.70 dB` against a `-6.96 dB` threshold, so the
boundary margin is under `0.5 dB`: this is a ranking, not a separation, and the same run
would rank two of them differently on a `0.4 dB` shift. `empty` means the separator returned
no vocal stem (`stem · solo` and `stem · solo · w0.2`, intro 42001): those cells are not
measurements and the page renders them as such instead of as the row's best take. Every fill carries music, boundary
fills at -13.7 to -32.1 dBFS RMS. The quietest passing junction take (`j1-beats-8-t2`, stem · solo) puts its
vocal stem at -60.5 dBFS while that fill stays at -23.3 dBFS RMS, so a pass means no vocal
energy rather than no audio. `search` runs no diffusion and returns the best latent match, so
its two seeds differ by at most `0.004` full scale and are effectively one take; `solo` runs
the packaged single-step config; `solo · w0.2` (the plan's round-2 candidate) sits between
`solo` and `multi`, restoring music while keeping the vocal stem out. The mix-guided control
is not literally the rated mix round, which came from the production Lambda path with its
18-second guide cap.

Vocal share is not the whole verdict. The joint checks flagged a level step of `4.801 dB`
on `j1-beats-8-t1` (stem · multi), `9.101 dB` on `j1-beats-8-t2` (stem · solo), `3.09 dB` on
`arm-solo-boundary/j3-beats-8-t1`, `3.902 dB` on `arm-solo-w02-boundary/j0-beats-8-t2`, and
joint jumps above the local 99.99th percentile on both `j2` takes (2.229x). The same
magnitudes appeared in the rated round, so the stem guide removes the vocal energy without
fixing level continuity or joint clicks. Joints measured against a boundary montage's 2 s of
digital silence are recorded as inapplicable, and the status check skips that side's step,
click and residual together: they read as `-189` to `-199 dB` steps and `-inf dB` residuals,
which describe the montage rather than the fill.

The six-column blind page for these arms plus the rated ElevenLabs clips is
`lab/poc-scripts/output/glue-variants/2ZV5SHjAzw7ceJE-nREs2/report.html` (48 of 48 takes).

### Blind rating outcome — production arm

The 2026-11-30 blind rating scored the eight junction/boundary rows across six providers, one
take each (`~/tmp/glue-provider-ratings-4.json`):

| Provider / arm | Mean | Scores |
|---|---:|---|
| ElevenLabs (rated reference) | 4.50 | 5,5,5,3,5,4,5,4 |
| **SimDPS stem · solo · candidate weight 0.2** | **3.12** | 5,3,3,2,1,2,5,4 |
| SimDPS stem · solo | 2.88 | 4,3,3,1,3,1,4,4 |
| SimDPS stem · search | 2.88 | 5,5,3,4,2,1,1,2 |
| SimDPS stem · multi | 1.38 | 3,1,1,2,1,1,1,1 |
| SimDPS mix · multi (previous production) | 1.12 | 1,1,1,1,1,1,1,2 |

`lab/poc-scripts/modal_apps/simdps_inpaint_app.py` keeps every arm for experiments. The
**production** arm is `solo_lowpass` with `candidate_weight = 0.2`, pinned in
`delivery/render-worker/src/sow_render_worker/simdps_audio.py` and run by
`delivery/simdps-worker/handler.py`; `search` remains the POC alternative. The production path
also requires the incoming instrumental stem and fails free with `GLUE_STEM_UNAVAILABLE` when it
is absent — see `docs/adr/0021-simdps-solo-lowpass-stem-guide.md`.
