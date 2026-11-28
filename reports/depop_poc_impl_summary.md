# De-pop songset seams — POC implementation summary

Branch `sow_remove_audio_pop_on_transitions`, pushed to `origin`. Commits: `f8babec7`
(POC + review page), `17462ef2` (zero-snap gate fix + hand-off surface), `0e279cfb`
(graph refresh), `e747042a` (`--host`), `47b1226e` (navigable URLs + AF_INET6),
`33d64e18` (enumerate every interface address).

Scope of this pass: **Phase 1 only** — a local harness that renders several de-pop strategies
from production data and a review page to judge them by ear. `delivery/render-worker` is
untouched, no Lambda deploy happened. The port into `audio_engine.py` (Phase 2) is gated on a
listening verdict that has not been given yet.

## 1. The defect

`build_ffmpeg_filter_complex` emits `afade` only when a crossfade is configured, so every
other splice is a hard cut at an arbitrary waveform phase. Two further defects compound it: a
fade-out is sized from the *successor's* crossfade without clamping to the outgoing item
(truncated ramp → non-zero cut), and fades are anchored to `duration_ms`, so a stored duration
longer than the decoded stream makes `afade` a no-op.

Case study `oQLbFBCtkoeWRMewz5cja` ("Monday Worship - Arranged", 3 items, all
`crossfade_enabled = 0`, 2-beat gaps, Glue at both junctions, AI intro + outro). Reproduced
locally with the current engine graph at `pcm_f32le` (no MP3 smearing), total
`619.898004 s` — matching production to the millisecond.

| seam class | t (s) | pre-fix step `max abs(dx)` |
|---|---|---|
| intro → song0 | 20.829 | 0.29788 |
| song0 → Glue1 / Glue1 → song1 | 229.989 / 237.048 | 0.06717 / 0.03193 |
| song1 → Glue2 / Glue2 → song2 | 499.958 / 507.198 | 0.07174 / 0.09334 |
| song2 → outro | 605.418 | 0.14129 |
| non-contiguous arrangement join (worst) | 204.109 | **1.02297** |
| non-contiguous joins | 178.229 / 439.088 / 539.938 / 572.678 | 0.08697 / 0.26937 / 0.04257 / 0.04257 |
| contiguous joins (s0) | 47.129 / 86.579 / 112.459 / 138.769 | 0.06118 / 0.13325 / 0.02068 / 0.03429 |
| contiguous joins (s1) | 268.828 / 349.988 / 378.218 | 0.04125 / 0.10987 / 0.08499 |

**Contiguity decides whether a seam is a defect at all.** Where clip *k*'s
`source_end_seconds` equals clip *k+1*'s `source_start_seconds` on the same file the mix is
bit-identical to the recording — verified: `max abs(mix − source) = 0.000e+00` over ±0.5 s at
86.579 s against the recording at 79.62 s, and the source's own `max abs(dx)` there is
0.133254, identical to the mix's. Those numbers are the music. Any de-pop ramp must therefore
be gated: ramps only at true splices, never at contiguous joins.

## 2. What was built

`lab/poc-scripts/depop_render.py` — single file, no package. It reuses the real engine timeline
and swaps only the FFmpeg graph, so no layout math is duplicated and seam seconds come from
`ExportResult`:

```mermaid
flowchart LR
  DB[(Neon<br/>songset_items, glue_takes,<br/>songsets.boundary_settings)] --> L[load_songset<br/>SongsetItem + GlueClip]
  R2[(R2<br/>recordings, glue WAV, shipped mp3)] --> C[CachedAssets<br/>hash-keyed cache]
  L --> E[generate_songset_audio<br/>real timeline]
  C --> E
  E -->|concatenate_audio_files<br/>patched| G[build_depop_filter_complex<br/>per strategy]
  G --> F[ffmpeg -filter_complex]
  F --> V[variant.mp3 + .filter.txt]
  V --> M[seam measurement<br/>peak / median abs dx]
  M --> P[review.html + manifest.json]
```

`generate_songset_audio` is called with `lead_in_resolver`, `glue_clips`, `intro`, `outro` and
`concatenate_audio_files` temporarily replaced by a stub that captures the finished payload,
builds the strategy graph, writes `<variant>.filter.txt` and runs `ffmpeg`.

Junction keying mirrors production: `glue_active_take_id` on item *k* is the junction after it,
and Glue clips are keyed by the **incoming** item id. Glue rows are rejected (exit 1, naming the
item and take) when missing, not `ready`, or NULL `seconds`/`r2_key` — never silently replaced
by an ordinary gap.

### Strategies

| variant | mechanism | reaches which seams | totals |
|---|---|---|---|
| `baseline` | production graph verbatim, asserted byte-identical | none (reference) | unchanged |
| `ramp` | gated 10 ms `afade` in/out at true splices; contiguous joins untouched | item edges, non-contiguous arrangement joins, Glue edges | unchanged |
| `crossfade` | 15 ms half-overlap equal-power pair; extends the outgoing clip past the seam and pulls the incoming clip back, shifting `start_ms` | item↔item junctions with material on both sides only | unchanged |
| `zero-snap` | moves each hard cut onto the nearest waveform zero crossing via `atrim` + `adelay` + `apad` + `atrim=end`, keeping the nominal clip length; the trimmed sliver becomes digital silence, so a snapped edge starts 0.2–2.3 ms late inside its slot (the residual at 237.048) | every hard clip edge (arrangement joins, Glue edges, item starts) | unchanged |

Two graph-level fixes are common to all non-baseline variants and belong in the port:

- `apad=whole_dur=<clip_len>` on every clip chain, so every clip delivers exactly its nominal
  length and a fade anchored at `item_len` lands on real samples. Measured on these assets: the
  four staged Glue WAVs match their stored `glue_takes.seconds` to the sample (4.829002 /
   7.059002 / 7.240000 / 14.480000 s), and the three recordings decode 5e-6–4.9e-5 s *shorter*
  than `recordings.duration_seconds` (268.678095 vs 268.6781, 454.542229 vs 454.54227,
  261.305771 vs 261.30582) — sub-sample, so this songset does not exhibit the stored-duration
  defect the plan describes; `apad` is insurance against it plus the fade anchor.
- the outgoing fade-out is clamped to the item's own length
  (`fade_out_dur = min(next_crossfade_ms/1000, item_len)`), so a crossfade longer than the
  outgoing item no longer truncates the ramp into a non-zero cut.

`_declick` ramp emission and `_contiguous` gating are shared by every strategy; the
`ramp`/`zero-snap` variants only differ in *which* edges get a ramp and whether a snapped edge
suppresses it.

## 3. Measured results (delivered mp3 set, `--lead-in 16`)

All variants total `619.898004 s`. `peak` is `max abs(dx)` within ±8 samples of the seam,
`median` is the median `abs(dx)` in ±50 ms.

| seam (s) | kind | contiguous | baseline | ramp | zero-snap |
|---|---|---|---|---|---|
| 16.000 | intro-start | no | 0.00023 | 0.00000 | 0.00019 |
| 20.829 | intro→song | no | 0.36659 | **0.00239** | 0.00118 |
| 47.129 | arrangement-join | yes | 0.06681 | 0.06572 | 0.06700 |
| 86.579 | arrangement-join | yes | 0.11476 | 0.11476 | 0.11476 |
| 112.459 | arrangement-join | yes | 0.01696 | 0.01690 | 0.01696 |
| 138.769 | arrangement-join | yes | 0.02778 | 0.02778 | 0.02778 |
| 178.229 | arrangement-join | no | 0.07738 | **0.00424** | 0.00652 |
| 204.109 | arrangement-join | no | 0.73949 | **0.00166** | 0.00366 |
| 229.989 | song→glue | no | 0.04866 | **0.00027** | 0.00140 |
| 237.048 | glue→song | no | 0.03433 | **0.00041** | 0.01502 |
| 268.828 | arrangement-join | yes | 0.03355 | 0.03351 | 0.03345 |
| 349.988 | arrangement-join | yes | 0.09405 | 0.09405 | 0.09403 |
| 378.218 | arrangement-join | yes | 0.07065 | 0.06668 | 0.07064 |
| 439.088 | arrangement-join | no | 0.19935 | 0.00195 | **0.00089** |
| 499.958 | song→glue | no | 0.04404 | **0.00149** | 0.00172 |
| 507.198 | glue→song | no | 0.10186 | **0.00026** | 0.00048 |
| 539.938 | arrangement-join | no | 0.03239 | **0.00056** | 0.00127 |
| 572.678 | arrangement-join | no | 0.03169 | **0.00051** | 0.00128 |
| 605.418 | song→outro | no | 0.09820 | **0.00051** | 0.00130 |

`ramp` is the most uniform: ≤0.0042 at every true splice. `zero-snap` wins at 20.829 and
439.088 but leaves 237.048 at 0.01502 and needs an `adelay`/`atrim` pair per edge; its
dispositions show the 499.958 Glue edge falling back to a ramp because no crossing exists
within the 20 ms window.

## 4. Verification actually run

1. **Harness equals production.** The `baseline` graph is asserted byte-identical to
   `audio_engine.build_ffmpeg_filter_complex`; a mismatch aborts the run. The check caught a
   real bug: the builder named the mix stage `[amix_mid]` where production emits `[amix_out]`
   when normalizing, so the assertion fired every run until fixed.
2. **`baseline` reproduces the pre-fix table in the lossless domain.** `--format wav
   --no-normalize` baseline: 1.02297 @ 204.109, 0.29788 @ 20.829, 0.08697 @ 178.229, 0.26937
   @ 439.088, 0.06717 / 0.03193 at the Glue edges — the same numbers as the original
   measurement basis.
3. **Gate proof, both directions.** In the WAV domain `ramp`'s six contiguous joins are
   *exactly* equal to `baseline`'s (0.06118 / 0.13325 / 0.02068 / 0.03429 / 0.04125 / 0.10987 /
   0.08499), and a scratch `--ramp-contiguous` run collapses them to 0.00125 / 0.00366 /
   0.00035 / 0.00065 / 0.00072 / 0.00166 / 0.00215 — proving the gate, not the material, keeps
   them untouched. Scratch dir deleted. (The ±3e-5 `ramp` vs `baseline` differences in the MP3
   set are encoder state: in `pcm_f32le` they vanish exactly.)
4. **Contiguous join is bit-exact continuation.** Mix at 86.579 s vs recording 689ad50aaebf at
   79.62 s: source `max abs(dx)` 0.133254, mix 0.133254, `max abs(mix − source)` over ±0.5 s
   `0.000e+00`.
5. **`zero-snap` graph and totals.** `atrim` starts move later (13.870000 → 13.872109,
   79.620000 → 79.622313), `adelay` compensates, `apad=whole_dur` + `atrim=end` restore the
   nominal length; every variant totals 619.898004 s and the review page's seam seconds are
   unchanged.
6. **Review page in a real browser (headless Chrome over CDP).** Playing a variant sets the
   single `PLAYING` badge and the header "Last played: … (Ns ago)"; scores on three selects plus
   notes survive a reload under `sow-depop:v1:scores:<id>`; `LAST PLAYED` survives under
   `sow-depop:v1:lastPlayed:<id>` on one card; `sow-depop:v1:renders:<id>` records the stamp and
   variant list; a seam chip seeks to `second − 0.4` and plays (438.688 → 440.68 s after 2 s of
   playback); `Export scores` fills the readonly textarea with the full JSON and reports
   "Copied ✓".

### Two bugs the verification found

- **Seam chips could not seek.** Two causes, both fixed: `python3 -m http.server` sends no
  `Accept-Ranges`, so Chrome reports `audio.seekable = [0, 0]` and drops every `currentTime`
  assignment (hence `--serve-only`, a dependency-free `SimpleHTTPRequestHandler` subclass
  answering `Range`/`206`); and with `preload="none"` the assignment lands before metadata, so
  the page now seeks on `loadedmetadata` when `readyState < 1`.
- **`zero-snap` suppressed a ramp on the wrong side.** Gating a clip's fade-out on its
  *partner's* snap turned a one-sided snap into a full-amplitude cut: 439.088 measured 0.04735
  against `ramp`'s 0.00195. Each side is now gated on its own edge; the seam measures 0.00089.

## 5. Deviations from the approved plan

- **Serving.** The plan's `python3 -m http.server` hint cannot support the page's main
  affordance; replaced by `--serve-only [--host] [--port]` with byte-range support, verified by
  the `206` responses and the successful seek above. `--host 0.0.0.0` prints every interface
  address (loopback, LAN, tailscale, docker bridges), since the bind address itself is not a
  navigable URL.
- **`crossfade` is degenerate on this songset.** Every junction has a Glue take on at least one
  side, and a Glue WAV has no material outside `[0, seconds]`, so no pair can be extended. The
  variant is numerically identical to `ramp` here; the run prints a note and the card
  description says so. Verification step 4's `curve=qsin` expectation can never pass on this
  songset. Arrangement joins — where the loudest pops are — cannot be crossfaded without either
  overlapping `concat` inputs or shifting lyric offsets, so `ramp`/`zero-snap` are the only
  strategies that reach them.
- **`apad` without a trailing `atrim` (residual risk, not triggered here).** `atrim` rounds each
  bound to samples independently, so `end_sample − start_sample` can be one sample short of
  `whole_dur`, and `apad` would then append one zero sample mid-item. Every clip in this songset
  is a 10 ms multiple, so no misalignment occurs (proved by the bit-exact check). Non-aligned
  trims in production would need `apad` paired with `atrim=end`, which changes the plan's pinned
  test literal.
- **Two full-length fades on one short item are left alone.** On a 0.5 s item with both sides
  crossfading, the result is a triangle that starts and ends at zero — click-free. Capping the
  fade-out to `item_len − fade_in_dur` would restore a full-amplitude cut at the item's end.

## 6. How to run it

```bash
cd <repo>
export DATABASE_URL="$(neonctl connection-string --project-id tiny-feather-38432620 \
  --org-id org-polished-hill-46155238 --role-name neondb_owner)"

# render every variant (mp3 for listening, seam table measured from the decode)
uv run --project delivery/render-worker python lab/poc-scripts/depop_render.py \
    oQLbFBCtkoeWRMewz5cja --lead-in 16

# serve the finished set (byte ranges are required for the seam chips)
uv run --project delivery/render-worker python lab/poc-scripts/depop_render.py \
    --serve-only --host 0.0.0.0 --port 8081 --out-dir /tmp/sow-depop/<songset>-<stamp>
```

Flags: `--variants {baseline,ramp,crossfade,zero-snap}` (default all four, plus `shipped` when
`last_completed_render_job_id` resolves to an `mp3_r2_key`), `--depop-ms 10`, `--curve
{tri,qsin,esin,exp}`, `--splice-crossfade-ms 15`, `--snap-window-ms 20`, `--ramp-contiguous`
(A/B only), `--dc-remove`, `--normalize/--no-normalize`, `--format {mp3,wav}`,
`--lead-in 16`, `--no-intro/--no-outro`, `--out-dir`, `--cache-dir`, `--measure/--no-measure`,
`--open`, `--serve-only`, `--host`, `--port`.

Output per run: `<variant>.<ext>` + `<variant>.filter.txt` for each variant, `manifest.json`,
`review.html`. The page orders cards `shipped, baseline, ramp, crossfade, zero-snap`, gives each
variant three 1–5 selects (artifacts / smoothness / overall) plus notes, one chip per seam
(`mm:ss.mmm · kind · disposition`, gated on the card's own dispositions), and the measured seam
table with peak, median and their ratio. An existing `--out-dir` with a `manifest.json` is
refused (it names the render stamp it would replace) so a completed review set is never
silently downgraded.

Errors: exit 2 for a missing `DATABASE_URL`/R2 env, a missing `ffmpeg`/`ffprobe`, an unknown
variant, a busy port, or a missing `songset_id`; exit 1 for an unknown songset, zero items, an
item without `recording_hash_prefix`, malformed arrangement JSON, a Glue take that is missing /
not `ready` / NULL, an R2 download failure, an ffmpeg failure, or a baseline graph mismatch.

## 7. Remaining work (Phase 2, after the verdict)

Port exactly one strategy into `delivery/render-worker/src/sow_render_worker/audio_engine.py`
and delete the other prototypes with the POC's private builder:

- common: `DECLICK_SECONDS = 0.010` + `_declick_filters`, `apad=whole_dur` in the clip chain,
  the clamped outgoing fade-out, the `_contiguous` gate importing
  `VALIDATION_TOLERANCE_SECONDS`, and the stale clip-join comment replaced;
- `ramp` (if chosen): item-edge ramps with the `tri` curve;
- `crossfade` (if chosen): `_apply_splice_crossfades(audio_files) -> list[dict]` called at the
  top of `build_ffmpeg_filter_complex`, with the ramp fallback for Glue edges, recording
  boundaries and `start_ms` underflow;
- `zero-snap` (if chosen): `_snap_source_bounds(audio_files) -> dict` with the ffmpeg slice
  decoder and module cache, every decode failure falling back to nominal bounds;
- tests: the six updated literals in `tests/test_audio_engine.py`, the new hard-splice /
  contiguous / short-item / `apad` cases, the real-ffmpeg ratio regression (peak within ±8
  samples ≤ 3× the ±50 ms median, plus a bit-exact contiguous-join assertion), `"apad"` added to
  `tests/test_docker.py`'s expected filters and `specs/static-ffmpeg-migration.md`;
- then the POC collapses onto the production builder with `--variants {engine,shipped}` and the
  review page keeps working as an A/B harness.
