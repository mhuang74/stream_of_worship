# Vocal Stem Audit & Backfill

## Context

`audio stems audit` is the Glue deploy gate, but it only checks the canonical instrumental file. The audit must now report any Recording that is missing **either** the canonical instrumental stem or the canonical vocal stem: bare `sow-admin audio stems audit` defaults to `--stem all`, and `--stem instrumental` / `--stem vocals` narrow the check. `audio stems backfill` must target the union of those gaps and verify both kinds after the job, and `audio stems sync-urls` already fills the vocal, instrumental, and dry-vocal URL columns, so it keeps that behavior and gains a regression test.

Measured catalog state on 2026-12-02 (active, non-deleted Recordings): 515 total; 449 have all three canonical stem files (`instrumental.flac`, `vocals.flac`, `vocals_dry.flac`); 66 have none; no Recording has a partial canonical set. Only one prefix (`51208e342a41`) has legacy files (`instrumental_clean.flac`, `vocals_clean.flac`), and it also has all canonical files. The DB records canonical URLs for 447 rows, NULL for 68, and zero legacy URLs. All 150 songset-referenced Recordings have all three canonical stems. Therefore the audit's canonical-only rule reports the same 66 gaps for instrumental and vocals, and legacy auto-forcing is a safety net that triggers zero times today.

The analysis service returns legacy URLs only through its R2 cache short-circuit (`check_stem_exists` tries canonical then legacy per stem). A cached job can therefore complete without regenerating a canonical file. Local-cache hits migrate legacy files and upload canonical keys; fresh or `force=True` separations upload canonical keys. One job produces both vocal stems and the instrumental stem.

## Approach

All production edits are in `ops/admin-cli/src/stream_of_worship/admin/commands/audio.py`, in the stems section that starts at `INSTRUMENTAL_STEM_KEY`, plus one new method on the admin `R2Client` and the companion SQL fix below.

### Step 0 — Companion data-loss fix (landed)

The columns this spec fills were previously wiped by any same-hash re-import: the recordings upsert in `ops/admin-cli/src/stream_of_worship/admin/db/client.py` (`_insert_recording_with_cursor`) assigned `r2_stems_url`, `r2_vocals_url`, `r2_vocals_dry_url`, and `r2_instrumental_url` from `EXCLUDED`, while `audio download`/`audio import` build `Recording` without stem URLs. The audit reads R2 only, so it stayed green over NULL columns.

Changed those four assignments to `COALESCE(EXCLUDED.<col>, recordings.<col>)`, matching the existing `duration_seconds` treatment. Regression test: `test_insert_recording_preserves_existing_stem_urls` in `ops/admin-cli/tests/db/test_postgres_clients.py` (integration, needs Docker).


### Step 1 — Replace the single-stem gap rule with a canonical multi-stem model

Delete `INSTRUMENTAL_STEM_KEY`, `_instrumental_stem_key`, and `_missing_instrumental_stems`. Their only callsites are in `audio.py` and its test file (verify with `grep -rn '_missing_instrumental_stems\|_instrumental_stem_key\|INSTRUMENTAL_STEM_KEY' ops/admin-cli`).

Keep `STEM_FILENAME_CANDIDATES` unchanged for `sync-urls`. Add near it:

```python
STEM_KINDS: Tuple[str, ...] = ("instrumental", "vocals")
STEM_AUDIT_VALUES = {"instrumental", "vocals", "all"}
# The audit reports missing canonical assets. Legacy names are not "present":
# backfill re-generates them rather than blessing them.
STEM_PRESENCE_FILES = {
    "instrumental": ("instrumental.flac",),
    "vocals": ("vocals.flac", "vocals_dry.flac"),
}
# Result URLs produced by the analysis-service R2 cache short-circuit.
LEGACY_STEM_FILENAMES = (
    "instrumental_clean.flac",
    "vocals_reverb.flac",
    "vocals_clean.flac",
)
_STEM_LABELS = {"instrumental": "instrumental", "vocals": "vocal"}
```

`LEGACY_STEM_FILENAMES` has one consumer: naming a legacy result in the backfill retry warning. `_is_legacy_stem_url` (kept in Step 3) uses it; no audit or retry decision reads it.

Backfill needs to judge job results by filename, not by URL string equality: the analysis service builds result URLs from **its own** `SOW_R2_BUCKET`, which need not equal the CLI's `r2.bucket` (defaults: `stream-of-worship` vs `sow-audio`). Add these result-inspection helpers:

```python
def _canonical_stem_url(hash_prefix: str, bucket: str, filename: str) -> str:
    """S3 URL of a canonical stem under the CLI's configured bucket."""
    return f"s3://{bucket}/{hash_prefix}/stems/{filename}"


def _result_stem_filename(url: Optional[str], hash_prefix: str) -> Optional[str]:
    """Filename when ``url`` is ``s3://<bucket>/{hash_prefix}/stems/<file>``.

    Bucket-agnostic on purpose: the analysis service reports URLs built from
    its own ``SOW_R2_BUCKET``, which need not match the CLI's ``r2.bucket``.
    """
    if not url or not url.startswith("s3://"):
        return None
    key = url[len("s3://"):].split("/", 1)[-1]
    parent, _, filename = key.rpartition("/")
    return filename if parent == f"{hash_prefix}/stems" else None


def _required_stems(missing: Sequence[str]) -> Tuple[str, ...]:
    """Stems a completed job must supply: instrumental always, plus each gap."""
    return ("instrumental",) + tuple(stem for stem in missing if stem != "instrumental")


def _result_stem_filenames(result: AnalysisResult, hash_prefix: str) -> Dict[str, Optional[str]]:
    return {
        "instrumental": _result_stem_filename(result.instrumental_url, hash_prefix),
        "vocals": _result_stem_filename(result.vocals_url, hash_prefix),
        "vocals_dry": _result_stem_filename(result.vocals_dry_url, hash_prefix),
    }


def _unsatisfied_stems(
    result: AnalysisResult, hash_prefix: str, missing: Sequence[str]
) -> List[str]:
    """Required stems whose canonical file the result does not report."""
    filenames = _result_stem_filenames(result, hash_prefix)
    unsatisfied: List[str] = []
    for stem in _required_stems(missing):
        if stem == "instrumental":
            ok = filenames["instrumental"] == "instrumental.flac"
        else:
            # Either canonical vocal file satisfies the gap, matching
            # STEM_PRESENCE_FILES: the worker can upload vocals_dry.flac with
            # vocals_url=None when Stage 1 generates no vocals file
            # (stem_separation.py:650-654), and the audit calls that present.
            ok = (
                filenames["vocals"] == "vocals.flac"
                or filenames["vocals_dry"] == "vocals_dry.flac"
            )
        if not ok:
            unsatisfied.append(stem)
    return unsatisfied


def _retryable_stems(
    result: AnalysisResult, hash_prefix: str, missing: Sequence[str]
) -> List[str]:
    """Unsatisfied required stems that returned a file under a non-canonical name.

    This is the analysis service's R2 cache short-circuit: it reports a legacy
    filename instead of regenerating. A result with no file at all for a stem
    is a job failure, not a cache artifact, and never spends a forced retry.
    """
    filenames = _result_stem_filenames(result, hash_prefix)
    retryable: List[str] = []
    for stem in _required_stems(missing):
        if stem == "instrumental":
            if filenames["instrumental"] not in (None, "instrumental.flac"):
                retryable.append(stem)
        elif (
            filenames["vocals"] != "vocals.flac"
            and filenames["vocals_dry"] != "vocals_dry.flac"
            and (filenames["vocals"] is not None or filenames["vocals_dry"] is not None)
        ):
            retryable.append(stem)
    return retryable
```

Add helpers with these exact contracts:

```python
def _selected_stems(stem: str) -> Tuple[str, ...]:
    """Map the CLI value to an ordered tuple of stem kinds."""
    return STEM_KINDS if stem == "all" else (stem,)


def _stems_phrase(stems: Sequence[str]) -> str:
    """'instrumental', 'vocal', or 'instrumental and vocal' for messages."""
    return " and ".join(_STEM_LABELS[stem] for stem in stems)


def _stem_present(hash_prefix: str, stem: str, exists: Callable[[str], bool]) -> bool:
    """True when any canonical filename accepted for ``stem`` exists."""
    return any(
        exists(f"{hash_prefix}/stems/{filename}")
        for filename in STEM_PRESENCE_FILES[stem]
    )


def _missing_stems(
    recordings: Sequence[Recording],
    exists: Callable[[str], bool],
    stems: Sequence[str],
    limit: Optional[int] = None,
) -> List[Tuple[Recording, List[str]]]:
    """Recordings missing at least one of ``stems``, with the missing kinds.

    Recordings with no ``{prefix}/audio.mp3`` are skipped: there is nothing to
    separate. ``limit`` caps the number of recordings, not the number of stems.
    """
```

Loop body: skip when `not exists(f"{recording.hash_prefix}/audio.mp3")`; compute `missing = [stem for stem in stems if not _stem_present(...)]`; append `(recording, missing)` when non-empty; break when `limit` is reached.

Do not reuse `_resolve_stem_url` for presence: it accepts legacy names, which `sync-urls` needs but the audit must not.

### Step 2 — Rewrite `stems_audit`

Add the optional option after `format_` (default, not required):

```python
stem: str = typer.Option(
    "all",
    "--stem",
    help="Stem asset to audit: instrumental, vocals (canonical only), or all (default)",
),
```

Command-body order:

1. `_validate_choice(stem, STEM_AUDIT_VALUES, "--stem")` — before `_load_stem_settings`, so an invalid value fails without reading config.
2. Keep the existing `--by-visibility` incompatibility checks.
3. `selected = _selected_stems(stem)`; replace the `_missing_instrumental_stems(...)` call with `missing_rows = _missing_stems(recordings, r2_client.file_exists, selected, limit)`; derive `missing = [recording for recording, _ in missing_rows]` for by-visibility totals.

Output contracts:

- `--format ids`: print each missing Recording's `hash_prefix` once (union), regardless of how many stems it misses.
- `--format json` (list form): append `"missing_stems": missing` to each row, e.g.
  `{"song_id": "song_001", "hash_prefix": "bbb", "original_filename": "bbb.mp3", "missing_stems": ["vocals"]}`.
- `--format json --by-visibility`: extend the existing object to:

```json
{
  "stems": ["instrumental", "vocals"],
  "missing_total": 2,
  "recordings_total": 4,
  "missing_by_stem": {"instrumental": 2, "vocals": 1},
  "by_visibility": [
    {
      "visibility": "published",
      "missing_count": 1,
      "recording_count": 1,
      "missing_by_stem": {"instrumental": 1, "vocals": 0},
      "hash_prefixes": ["ccc"]
    }
  ]
}
```

`missing_total` and `missing_count` count Recordings with at least one missing selected stem; `missing_by_stem` counts Recordings per stem and may sum higher than `missing_total`. `stems` always echoes the selected kinds in `STEM_KINDS` order.

Change `_missing_by_visibility` to accept `missing_rows: Sequence[Tuple[Recording, List[str]]]` plus `stems: Sequence[str]`, and return `List[Tuple[str, List[str], int, Dict[str, int]]]` = `(visibility, gap_hash_prefixes, recording_count, missing_by_stem)`. Initialize every selected stem's counter to `0`; preserve the existing bucket ordering (`STEM_VISIBILITY_ORDER`, then sorted unknown buckets).

Table forms:

- List table columns: `Song`, `Hash`, `File`, `Missing`; `Missing` is `", ".join(missing)` in `STEM_KINDS` order. Title: `f"Recordings missing {_stems_phrase(selected)} stems"`.
- By-visibility table columns: `Visibility`, one column per selected stem (`Instrumental`, `Vocal`), then `Recordings`; Total row sums each stem and the recording total. Title: `"Stem gaps by visibility"`.
- Clean message: `f"[green]All {len(recordings)} recording(s) have {_stems_phrase(selected)} stems.[/green]"`.
- Gap message: `f"[yellow]{len(missing)} of {len(recordings)} recording(s) are missing {_stems_phrase(selected)} stems.[/yellow]"`, followed by the unchanged remedy line `sow-admin audio stems backfill <hash_prefix>`.
- Keep exit 1 when `missing` is non-empty, 0 otherwise.

Rewrite the command docstring: `--stem` defaults to `all`; `instrumental` checks only `instrumental.flac`; `vocals` accepts canonical `vocals.flac` or `vocals_dry.flac`; legacy filenames do not satisfy either check; `--format ids` prints the union.

### Step 3 — Make `stems_backfill` target and verify both canonical stems

#### Targeting

- `targets: List[Tuple[Recording, List[str]]]`; each list is the missing stem kinds in `STEM_KINDS` order.
- Scan path (`--visibility`, `--songsets-only`, plain) and `--stdin` path: `_missing_stems(..., STEM_KINDS, limit)`. `_missing_stems` keeps skipping recordings without `{prefix}/audio.mp3`.
- Explicit `hash_prefix` path — the current code builds `[recording]` with no existence check, which leaves the submission loop with nothing to validate and makes `--force` meaningless:
  - Unknown prefix: unchanged `f"[red]No recording with hash prefix {hash_prefix}.[/red]"` + exit 1.
  - `not r2_client.file_exists(f"{hash_prefix}/audio.mp3")`: print `f"[red]{hash_prefix}: no audio.mp3 in R2; upload the audio before backfilling stems.[/red]"`, exit 1. (Without this, an audio-less recording is reported as "already has stems".)
  - `missing = [stem for stem in STEM_KINDS if not _stem_present(hash_prefix, stem, r2_client.file_exists)]`.
  - `missing` empty and `force` false: print `f"[green]Nothing to backfill: {hash_prefix} already has instrumental and vocal stems.[/green]"` and `return` (exit code 0). Behavior change: a complete recording named explicitly is now a no-op instead of a paid resubmission.
  - `missing` empty and `force` true: `missing = list(STEM_KINDS)`. `--force` remains the regeneration path.

#### Messages and submission

- Nothing-to-backfill (stdin): `"[green]Nothing to backfill: the supplied recordings already have instrumental and vocal stems, or have no audio.mp3 in R2.[/green]"`.
- Nothing-to-backfill (scan): `"[green]Nothing to backfill: every recording with audio.mp3 has instrumental and vocal stems.[/green]"`.
- Submission line: `f"  [cyan]{recording.hash_prefix}: stem-separation job {job.job_id} (missing: {', '.join(missing)})[/cyan]"`.
- `submitted: List[Tuple[Recording, List[str], str]]`; the `--no-wait` line becomes
  `console.print(f"Job IDs: {', '.join(job_id for _, _, job_id in submitted)}")`.
- Leave the confirmation prompt text, failure counting, and DB-write loop shape unchanged.

#### Backup before any submission

The separation worker re-uploads `instrumental.flac` / `vocals.flac` / `vocals_dry.flac` unconditionally (`ops/analysis-service/src/sow_analysis/storage/r2.py:273-336`), and there is no bucket versioning. So every submission — including the automatic forced retry below, `--no-wait`, and an explicit `--force` — can destroy a canonical stem that the Glue path downloads (`glue_runpod.py:254-266`), while the audit stays green because it only HEADs filenames. Copy existing canonical stems aside first.

Add next to the backfill command:

```python
BACKUP_STEM_FILENAMES = ("instrumental.flac", "vocals.flac", "vocals_dry.flac")


def _backup_existing_stems(
    recording: Recording, bucket: str, r2_client: R2Client
) -> List[str]:
    """Server-side copy canonical stems to {prefix}/stems/backup/ before a job.

    The separation worker overwrites canonical keys unconditionally, so a job
    that regenerates a stem destroys the previous derivation. Copies are
    first-write-wins: an existing backup is never replaced, so a later run
    cannot bury the pre-regeneration copy. Returns the destination keys.
    """
```

Body: for each filename in `BACKUP_STEM_FILENAMES`, source key `f"{prefix}/stems/{filename}"`; skip when `not r2_client.file_exists(source)`; destination key `f"{prefix}/stems/backup/{filename}"`; skip when the destination already exists; else
`r2_client.copy_object(f"s3://{bucket}/{source}", f"s3://{bucket}/{dest}")`.

Add to `ops/admin-cli/src/stream_of_worship/admin/services/r2.py` (no admin equivalent exists today), mirroring `ops/analysis-service/src/sow_analysis/storage/r2.py:338-356`:

```python
def copy_object(self, source_s3_url: str, dest_s3_url: str) -> None:
    """Copy an object within R2."""
    src_bucket, src_key = self.parse_s3_url(source_s3_url)
    dest_bucket, dest_key = self.parse_s3_url(dest_s3_url)
    self._client.copy_object(
        CopySource={"Bucket": src_bucket, "Key": src_key},
        Bucket=dest_bucket,
        Key=dest_key,
    )
```

Call it in the submission loop **before** `submit_stem_separation`, for every target. If the backup raises, do not submit: print
`f"  [red]{recording.hash_prefix}: could not back up existing stems: {e}[/red]"`, add the prefix to `submission_failures`, `continue`. When at least one copy is made, print
`f"  [dim]{recording.hash_prefix}: backed up {n} existing stem file(s) to s3://{bucket}/{recording.hash_prefix}/stems/backup/[/dim]"`.

Accepted residual: a first attempt on a full-gap recording has nothing to back up; a retry after a first attempt created new canonical files replaces those new files, which the retry exists to replace. Backup files are not pruned — `stems/backup/` is outside the three canonical filenames the audit, the service cache, and the Glue download read, and `purge-r2-waste --stems-only` is blocked while the recording row exists (`ops/admin-cli/src/stream_of_worship/admin/commands/maintenance.py:684-697`).

#### Post-completion: retry, validation, persistence (wait path only)

`--no-wait` writes nothing and never retries.

1. After `wait_for_completion`, require `status == "completed"` and an `AnalysisResult`; otherwise count one completion failure (unchanged).
2. `unsatisfied = _unsatisfied_stems(stem_result, recording.hash_prefix, missing)`; `retryable = _retryable_stems(stem_result, recording.hash_prefix, missing)`. If `retryable` is non-empty and the submission used `force=False`, submit exactly one retry with `force=True`, the same audio URL and content hash, wait with the same timeout, and replace `stem_result` with the retry result. Print
   `f"  [yellow]{recording.hash_prefix}: cached legacy stem {', '.join(legacy_urls)}; resubmitting with force=True[/yellow]"`
   where `legacy_urls` is the subset of the three result URLs satisfying `_is_legacy_stem_url`. If the retry submit/wait/completion fails, count one completion failure and do not write the row.
3. Recompute `unsatisfied` on the (possibly retried) result. If non-empty, print
   `f"  [red]{recording.hash_prefix}: job completed without {', '.join(unsatisfied)}; recording row not updated.[/red]"`
   and count one completion failure. `--no-wait` submissions and `force=True` submissions never retry; they fail this check instead. A required stem whose result URL is `None` never triggers a retry — that is a job failure, not a cache artifact — and a legacy `vocals_dry`/`vocals_clean` returned next to an existing canonical vocal is not a gap and does not spend a retry. A dry-only canonical vocal (`vocals_url=None` with canonical `vocals_dry.flac`) satisfies a vocal gap, exactly as `STEM_PRESENCE_FILES` treats it in the audit; `_unsatisfied_stems` therefore accepts either canonical vocal filename.
4. Only satisfied results reach the DB. Persist canonical columns only, rebuilt from the CLI bucket:
   - `r2_stems_url=f"s3://{config.r2_bucket}/{recording.hash_prefix}/stems/"`
   - `r2_instrumental_url=_canonical_stem_url(prefix, config.r2_bucket, "instrumental.flac")` when `_result_stem_filename(result.instrumental_url, prefix) == "instrumental.flac"`, else `None`
   - same pattern for `r2_vocals_url`/`vocals.flac` and `r2_vocals_dry_url`/`vocals_dry.flac`

   `update_recording_stem_urls` COALESCEs NULLs (`db/client.py:2232-2237`), so a `None` never clears an existing value and no legacy or foreign-bucket URL is ever written. State in the docstring that `sync-urls` remains the only command that may write legacy URLs.

Keep `_is_legacy_stem_url` beside the backfill command for the warning only; delete `_is_canonical_vocal_url` and `_stem_result_satisfies` (Step 1's helpers replace them).

#### Docstring

Rewrite it to say: it targets Recordings missing the canonical instrumental or canonical vocal stem; one paid job produces both; each submission first copies any existing canonical stem to `{prefix}/stems/backup/`; a completion that leaves a required stem non-canonical triggers one automatic `force=True` re-separation, so a legacy cache hit adds at most one forced re-separation per target; rows are written only when the instrumental and every targeted stem are canonical.


### Step 4 — `stems_sync_urls`

No behavior change. It already resolves and writes `r2_stems_url`, `r2_instrumental_url`, `r2_vocals_url`, and `r2_vocals_dry_url` via `_resolve_stem_urls` and `update_recording_stem_urls`; do not add a `--stem` filter and keep its legacy-name fallback. Extend the docstring with one sentence: "Fills the instrumental, vocals, and dry-vocals columns from the same HEAD pass, accepting canonical or legacy filenames."

### Step 5 — Update and add tests in `ops/admin-cli/tests/admin/test_audio_commands.py`

Update every existing `stems audit` invocation to pass `--stem instrumental` so its current expectations stay meaningful:

- `TestStemsAudit.test_command_exits_one_on_a_gap`, `test_command_exits_zero_when_every_recording_is_stemmed`, `test_json_format_lists_the_gaps`, `test_format_ids_prints_gap_hash_prefixes`, `test_format_ids_rejects_by_visibility`, `_invoke_by_visibility`, `test_by_visibility_rejects_limit`, `test_by_visibility_table_shows_a_clean_catalog`, `test_songsets_only_scopes_the_audit`.
- `test_json_format_lists_the_gaps`: expected row gains `"missing_stems": ["instrumental"]`.
- `test_by_visibility_json_is_a_summary_object`: expected object gains `"stems": ["instrumental"]`, `"missing_by_stem": {"instrumental": 2}`, and `"missing_by_stem": {"instrumental": n}` per bucket.
- `test_missing_by_visibility_groups_in_canonical_order`: call `_missing_by_visibility(recordings, [(recordings[0], ["instrumental"]), (recordings[2], ["instrumental"])], ("instrumental",))` and expect `[("published", ["ccc"], 2, {"instrumental": 1}), ("review", ["aaa"], 1, {"instrumental": 1}), ("none", [], 1, {"instrumental": 0})]`.
- Rename the helper tests to `test_missing_stems_rule_skips_present_stems_and_missing_audio` and `test_limit_caps_the_reported_gaps`; import `_missing_stems`; use `stems=("instrumental",)` and expect `[(recording_bbb, ["instrumental"])]` and the same ordering/limit behavior.
- Update the `TestStemsAudit` class docstring to "audits instrumental and vocal stem gaps".

Three existing tests need changes the earlier draft missed:

- `test_completed_job_without_instrumental_url_exits_one_and_skips_db` asserts `"no instrumental_url"`, but the new failure message is `job completed without instrumental`. Update the assertion and keep its exit-1 / no-DB-write checks.
- `TestStemsBackfill`'s class docstring ("submits the only instrumental-stem writer") is out of date: `"""`sow-admin audio stems backfill` targets both canonical stems."""`.
- `_invoke_by_visibility(self, *args)` hard-codes `--stem instrumental`, which collides with a caller-supplied `--stem`. Change it to `_invoke_by_visibility(self, *args, stem: str = "instrumental")` and pass `"--stem", stem`; `test_by_visibility_reports_per_stem_counts` calls `self._invoke_by_visibility("--format", "json", stem="all")`.

Add audit tests:

1. `test_default_stem_is_all`: R2 contains `bbb/audio.mp3` + `bbb/stems/instrumental.flac`; invoke `["stems", "audit", "--format", "json"]` with no `--stem`; exit 1; row has `"missing_stems": ["vocals"]`.
2. `test_stem_rejects_unknown_value`: `--stem bogus`; exit 1; stdout contains `--stem must be one of: all, instrumental, vocals`.
3. `test_vocal_presence_accepts_each_canonical_file` (parametrize `vocals.flac`, `vocals_dry.flac`): R2 contains `bbb/audio.mp3`, `bbb/stems/instrumental.flac`, and the param file; `stems audit --stem vocals --format ids` exits 0 and prints nothing.
4. `test_legacy_vocal_only_is_a_gap`: R2 contains `bbb/audio.mp3`, `bbb/stems/instrumental.flac`, `bbb/stems/vocals_reverb.flac`; `stems audit --stem vocals --format ids` exits 1 and prints `bbb`.
5. `test_stem_all_json_reports_each_missing_kind`: one Recording with only audio yields `["instrumental", "vocals"]`; one with audio + instrumental yields `["vocals"]`.
6. `test_by_visibility_reports_per_stem_counts`: `--stem all --by-visibility --format json` asserts the exact `stems`, top-level `missing_by_stem`, and per-bucket `missing_by_stem` values.
7. `test_format_ids_with_stem_all_prints_each_prefix_once`: one Recording missing both stems appears as a single line.

Add backfill tests in `TestStemsBackfill`:

1. `test_targets_vocals_only_gap_and_persists_both`: R2 contains `bbb/audio.mp3` and `bbb/stems/instrumental.flac`; job result has canonical instrumental plus `vocals`/`vocals_dry`; assert one submission and the unchanged four-column `update_recording_stem_urls` call.
2. `test_auto_forces_when_completion_returns_legacy_instrumental`: `wait_for_completion.side_effect` returns (a) completed with `instrumental_url="s3://bucket/bbb/stems/instrumental_clean.flac"`, then (b) completed with the canonical URL and vocal URLs; assert `submit_stem_separation.call_args_list` is `[call(audio_url, hash, force=False), call(audio_url, hash, force=True)]`, exit 0, DB written once with the canonical URL.
3. `test_auto_forces_on_legacy_vocals`: vocals gap; first completion returns canonical instrumental + `vocals_url=".../vocals_reverb.flac"`; retry returns canonical vocal URLs; assert two submissions with the second `force=True`, exit 0, DB written with canonical vocals.
4. `test_auto_force_retry_still_legacy_exits_one_and_skips_db`: retry still returns legacy; exit 1; no DB write.
5. `test_missing_targeted_vocals_after_completion_exits_one`: only a vocals gap; completed result has canonical instrumental and both vocal URLs `None`; exit 1; no DB write; stdout contains `without vocals`; assert exactly one `submit_stem_separation` call — a `None` result must not trigger the forced retry.
6. `test_forced_submission_does_not_retry`: invoke `["stems", "backfill", "bbb", "--force"]` with both canonical stems present in R2; completion returns the legacy instrumental URL; assert one submission, exit 1, no DB write.
7. `test_explicit_hash_prefix_complete_recording_is_a_noop`: both canonical stems present, no `--force`; exit 0, zero submissions, stdout names the prefix and "already has instrumental and vocal stems".
8. `test_explicit_hash_prefix_without_audio_exits_one`: no `bbb/audio.mp3` in R2; exit 1, zero submissions.
9. `test_backs_up_existing_stem_before_submitting`: R2 has `bbb/audio.mp3` + `bbb/stems/instrumental.flac`, vocals missing; assert `r2_client.copy_object` called with `s3://bucket/bbb/stems/instrumental.flac` → `s3://bucket/bbb/stems/backup/instrumental.flac`, and the job still submits.
10. `test_existing_backup_is_not_overwritten`: backup key `bbb/stems/backup/instrumental.flac` already present; no `copy_object` call for it.
11. `test_dry_only_canonical_vocals_satisfies_the_gap`: vocals gap; completed result has canonical instrumental, `vocals_url=None`, canonical `vocals_dry_url`; exit 0, exactly one submission, no forced retry, and `update_recording_stem_urls` receives `r2_vocals_url=None`, the canonical `r2_vocals_dry_url`, and the canonical `r2_instrumental_url`.

Add sync test in `TestStemsSyncUrls`:

1. `test_sync_fills_vocals_when_only_vocals_exist`: objects `{"bbb/stems/vocals.flac"}`; assert `update_recording_stem_urls` receives `r2_stems_url="s3://bucket/bbb/stems/"`, `r2_vocals_url="s3://bucket/bbb/stems/vocals.flac"`, `r2_vocals_dry_url=None`, `r2_instrumental_url=None`.

### Step 6 — Docs and glossary

- `stems_app = typer.Typer(help="Stem audit and backfill")`.
- `docs/glue-deployment.md`: change the gate to `sow-admin audio stems audit --stem instrumental --songsets-only` (the default `all` would also fail on vocal gaps and unnecessarily block the Glue deploy).
- `docs/glue-operator-runbook.md`: add `--stem instrumental` to the gate lines and the pipe example (`stems audit --stem instrumental --format ids`). Add after the gate block: "`--stem` defaults to `all`, so a bare audit reports a Recording missing either canonical stem; `instrumental` is the Glue gate, and `vocals` accepts canonical `vocals.flac` or `vocals_dry.flac`. Legacy filenames are not counted as present. `stems backfill` targets recordings missing either canonical stem, auto-forces one re-separation when a job result contains a legacy filename, and writes all stem URL columns. A backfill submission first copies any existing canonical stem to `{prefix}/stems/backup/`." Add: "After any backfill run — including `--no-wait`, an abort, and failures — run the free `sow-admin audio stems sync-urls` to reconcile the stem URL columns; the audit only reads R2, so it passes even when the columns are NULL." Add: "Do not run two backfills concurrently for the same scope; the command does not detect already-queued jobs, so both would be paid." Update the `--format json` row description at `docs/glue-operator-runbook.md:604-606` to list `song_id`, `hash_prefix`, `original_filename`, and `missing_stems`.
- Leave dated `reports/*.md`, `specs/*.md`, and lab POC scripts unchanged; they are historical records, not runnable gates.
- `CONTEXT.md`, under `### Catalog` after `Recording`, add:

```markdown
**Instrumental Stem**:
The vocal-free separation of a Recording's audio. The Standard Glue path requires it; a Recording without one cannot generate a Glue.
_Avoid_: backing track, karaoke track

**Vocal Stem**:
The isolated vocal separation of a Recording's audio, with or without its de-reverbed variant. Used by lyrics extraction and alignment.
_Avoid_: acapella, vocals track
```

## Critical files & anchors

- `ops/admin-cli/src/stream_of_worship/admin/commands/audio.py` — `STEM_FILENAME_CANDIDATES`, `_resolve_stem_urls`, `stems_app`, `stems_audit`, `stems_backfill`, `stems_sync_urls`; all production changes.
- `ops/admin-cli/src/stream_of_worship/admin/services/r2.py` — new `copy_object` method (Step 3 backup).
- `ops/admin-cli/src/stream_of_worship/admin/db/client.py` — `_insert_recording_with_cursor` stem URL `COALESCE` fix (Step 0, landed); `update_recording_stem_urls` COALESCE keeps NULL writes non-destructive.
- `ops/admin-cli/tests/admin/test_audio_commands.py` — `TestStemsAudit`, `TestStemsBackfill`, `TestStemsSyncUrls` (start ~line 6362); every audit invocation needs `--stem instrumental` unless the test is about the default.
- `ops/admin-cli/tests/db/test_postgres_clients.py` — `test_insert_recording_preserves_existing_stem_urls` (integration, Docker).
- `delivery/render-worker/src/sow_render_worker/glue_runpod.py` — line ~256 downloads exactly `{prefix}/stems/instrumental.flac`; read-only rationale for canonical-only instrumental.
- `ops/analysis-service/src/sow_analysis/workers/stem_separation.py` — cache check lines ~516-545 returns legacy URLs without regenerating; read-only rationale for the auto-force retry.
- `docs/glue-operator-runbook.md`, `docs/glue-deployment.md` — commands that would otherwise fail on vocal gaps or omit the new flag.

## Verification

From `/home/mhuang/Development/sow_backfill_vocal_stems`:

```bash
uv run --project ops/admin-cli --python 3.11 --extra admin --extra test \
  pytest ops/admin-cli/tests/admin/test_audio_commands.py -k stems -v
```

New-behavior proof (deterministic, mocked R2): `test_default_stem_is_all` supplies `bbb/audio.mp3` + `bbb/stems/instrumental.flac`, invokes bare `stems audit --format json`, and must return exit 1 with `"missing_stems": ["vocals"]`. `test_legacy_vocal_only_is_a_gap` supplies `vocals_reverb.flac` and must still print `bbb` for `--stem vocals --format ids`. `test_backs_up_existing_stem_before_submitting` proves the pre-submission copy to `{prefix}/stems/backup/`, and `test_explicit_hash_prefix_complete_recording_is_a_noop` proves a complete prefix costs no job.

Companion fix proof (testcontainers, needs Docker):

```bash
uv run --project ops/admin-cli --python 3.11 --extra admin --extra test \
  pytest ops/admin-cli/tests/db/test_postgres_clients.py -k "stem_urls" -m integration -v
```

CLI surface proof:

```bash
uv run --project ops/admin-cli --python 3.11 --extra admin sow-admin audio stems audit --help
# shows --stem with default all and the three values

uv run --project ops/admin-cli --python 3.11 --extra admin sow-admin audio stems audit --stem bogus; echo $?
# expect 1 and the choices message, no config read
```

Read-only live spot check when the workstation config and R2 credentials are available (snapshot from 2026-12-02):

```bash
uv run --project ops/admin-cli --python 3.11 --extra admin sow-admin audio stems audit --songsets-only
# expect exit 0: all 150 songset recordings have both canonical stems

uv run --project ops/admin-cli --python 3.11 --extra admin sow-admin audio stems audit --format ids | wc -l
# expect 66: catalog recordings with no canonical stems

uv run --project ops/admin-cli --python 3.11 --extra admin sow-admin audio stems audit --stem vocals --format ids | wc -l
# expect 66 (same set)
```

These counts are a snapshot, not a test contract; if R2 changed, report the new counts rather than treating a drift as a failure. Do not run `backfill` for acceptance: it spends GPU jobs.

## Assumptions & contingencies

- `--stem` is optional with default `all`; this supersedes the earlier request for a mandatory flag because a bare audit must report a Recording missing either stem.
- Audit presence is canonical-only for both kinds; legacy filenames are not "present". `sync-urls` still records legacy URLs because that command is a URL repair, not a quality gate.
- The auto-force retry is exactly one attempt, only when the first submission used `force=False`, and never in `--no-wait` mode. If the retry still fails to produce canonical targeted stems, the Recording is reported as failed.
- Every submission is preceded by a first-write-wins server-side copy of existing canonical stems to `{prefix}/stems/backup/`. If that copy fails, the Recording is not submitted (no silent overwrite); if the owner rejects backups, drop the automatic retry instead of keeping an overwriting one.
- An explicitly named complete prefix is a no-op (exit 0, no job); `--force` remains the regeneration path.
- Result URLs are judged by filename, not by bucket, because the analysis service reports URLs built from its own `SOW_R2_BUCKET`. A bucket mismatch no longer turns a completed job into a failure, and a foreign-bucket URL is never persisted.
- If the installed Typer renders the `--stem` default in `--help` differently, assert the actual help text; do not change the default.
- If a real environment is unavailable, the mocked unit tests plus `--help`/invalid-value checks are the acceptance proof; report the live spot check as not run.
