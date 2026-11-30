# SimDPS production arm: solo_lowpass on the instrumental stem

The Glue Standard path ran `inpaint(method="multi")` guided by the incoming
song's **full mix**. A blind rating of eight junction/boundary locations put
that configuration last. This ADR records the arm the production handler runs
instead, and the input the arm requires.

The sampler has no text condition (`simdps/priors/acestep.py` builds
`cond = self.null.expand(...)`), so the only lever is the guide and the sampling
arm. The rating varied both, confounded: every `mix` take also ran `multi`.

## Evidence (mean score, n = 8 each)

| Provider / arm | Mean | Scores |
|---|---:|---|
| ElevenLabs (rated reference) | 4.50 | 5,5,5,3,5,4,5,4 |
| **SimDPS stem · solo · candidate weight 0.2** | **3.12** | 5,3,3,2,1,2,5,4 |
| SimDPS stem · solo | 2.88 | 4,3,3,1,3,1,4,4 |
| SimDPS stem · search | 2.88 | 5,5,3,4,2,1,1,2 |
| SimDPS stem · multi | 1.38 | 3,1,1,2,1,1,1,1 |
| SimDPS mix · multi (previous production) | 1.12 | 1,1,1,1,1,1,1,2 |

Reading, with the confound kept in view:

- The arm is the larger lever. The one same-arm pair is `mix · multi` 1.12 vs
  `stem · multi` 1.38 (+0.26); multi → solo inside the stem arm is +1.50.
- `solo_lowpass + 0.2` wins on mean with 3/8 usable takes (5, 5, 4). `search`
  ties on mean with four takes at ≤ 2, so it stays a POC alternative only.
- The ceiling is real: 3.12 vs 4.50. This narrows the gap; it does not claim
  parity. One winner take was labelled "vocal gibberish" on an instrumental
  guide, and the staging level check cannot detect vocals. No vocal-presence QA
  gate is added here.

## Decisions

**One global arm, pinned in the shared module.** `PRODUCTION_ARM`,
`PRODUCTION_METHOD = "solo"`, `PRODUCTION_CONFIG = "solo_lowpass"` and
`PRODUCTION_CANDIDATE_WEIGHT = 0.2` live in
`delivery/render-worker/src/sow_render_worker/simdps_audio.py`, which the SimDPS
image copies in. The four travel together because upstream `method="solo"`
alone resolves to the `ismir26_solo` defaults, which were not what was rated. The
image reports `arm` and `candidate_weight` in its completion output so an
operator can confirm the running arm, but the arm is not selectable per job:
eight rows do not justify boundary/junction branching, and a per-job switch
would make a staging take unreproducible. Steps stay at the shared `STEPS = 100`
the rating used; the weight is untested at other values.

**The instrumental stem is a required input, not a fallback.** `prepare_audio`
downloads `{recording_hash_prefix}/stems/instrumental.flac` and raises
`GlueJobError(GLUE_STEM_UNAVAILABLE, "free", "instrumental-stem-missing")` when
it is absent. There is no mix fallback and no silent arm change. A stem whose
arrangement excerpt is too short keeps the existing `GLUE_EXCERPT_TOO_SHORT`
vocabulary, and a complete stem whose excerpt cannot fill the requested window
keeps `insufficient-search-source`: those are arrangement outcomes, not missing
catalog assets. The failure is free — no provider is contacted, no attempt is
consumed, and the reserved paid attempt is released.

**Catalog invariant, maintained offline.** The stem is a one-time catalog
operation, not runtime infrastructure. Only
`POST /api/v1/jobs/stem-separation` writes that object;
`audio analyze --analysis-tier full` writes the allin1 Demucs
`bass/drums/other/vocals.wav` set and is not a remedy. `sow-admin audio stems
audit` (read-only, exit 1 on gaps) is the deploy gate and `sow-admin audio stems
backfill` submits the job for each gap. The analysis service stays private;
nothing in AWS calls it. The rated instrumentals came from the same worker
(MVSEP primary, `sow-stems` fallback); do not substitute allin1 Demucs stems or
another separator when reproducing the rated artifact.

**Rollback is the previous image digest.** Both consumers — the RunPod endpoint
and Modal `glue-production` — must carry the same digest before strict traffic,
or a job can land on the old `multi` handler. Redeploying the previous digest
restores the old arm; the worker strictness has no schema impact and reverting
it restores the mix fallback. Do not revert mid-stage.

## Risks

- **Runtime.** `solo_lowpass + 0.2` runs searched candidates and no timing was
  recorded in the rating. The 300 s cap is one coupled contract across
  `modal_app.EXECUTION_SECONDS`, the RunPod endpoint's
  `executionTimeout = 300000`, and the derived `STALE_SECONDS = 2700`. If
  `sampling_seconds` on the first staging job approaches ~240 s, stop; raising
  the cap is a separate change to all four values.
- **Geometry transfer.** The rating harness searched the arranged stem while
  production cuts the guide with `build_guide`. The first staging job must be
  checked as a geometry result (`search_source: "instrumental_stem"`) and as an
  arm result, not only as one of them.
- **Coverage.** The strict path turns an unbackfilled stem into a free failure.
  The audit gate is load-bearing, not a nicety.

## References

- Rating input: `~/tmp/glue-provider-ratings-4.json` (8 rows, 6 providers).
- `docs/glue-operator-runbook.md` — image publish, audit gate, staging checks.
- `docs/glue-deployment.md` — preconditions.
- `reports/simdps-instrumental-guide-impl-summary.md` — POC arms and harness.
