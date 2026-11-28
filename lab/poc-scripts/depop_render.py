#!/usr/bin/env python3
"""Render a songset locally with de-pop splice strategies and build a review page.

Production renders click at every hard splice: ``build_ffmpeg_filter_complex``
only emits ``afade`` when a crossfade is configured, so every other seam is a
hard cut at an arbitrary waveform phase. This POC reuses the *real* engine
timeline (``generate_songset_audio``) and swaps only the FFmpeg graph, so
several candidate de-pop strategies can be rendered in seconds and judged by
ear:

    uv run --project delivery/render-worker \\
        python lab/poc-scripts/depop_render.py oQLbFBCtkoeWRMewz5cja --lead-in 16

Then serve the output directory and score it in the browser:

    uv run --project delivery/render-worker \\
        python lab/poc-scripts/depop_render.py --serve-only --out-dir <out-dir>

Use that server rather than ``python3 -m http.server``: it answers byte ranges,
and without ``Accept-Ranges: bytes`` Chrome reports ``audio.seekable`` as
``[0, 0]``, so every seam chip silently fails. ``file://`` seeks but Chrome
partitions ``localStorage`` per file, which breaks the scoring UI.

Environment:

    SOW_DATABASE_URL, SOW_R2_ENDPOINT_URL, SOW_R2_BUCKET,
    SOW_R2_ACCESS_KEY_ID, SOW_R2_SECRET_ACCESS_KEY

Each is read from the process environment; any that are unset are filled from
/opt/sow/.env (SOW_-prefixed keys only, existing values never overridden, values
never printed). That file is never written by this script.

Requires ``ffmpeg`` and ``ffprobe`` on PATH.
"""

from __future__ import annotations

import argparse
import array
import copy
import http.server
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import psycopg2
from sow_render_worker import audio_engine
from sow_render_worker.arrangements import (
    VALIDATION_TOLERANCE_SECONDS,
    parse_song_arrangement,
)
from sow_render_worker.audio_engine import GlueClip, SongsetItem, get_audio_info
from sow_render_worker.r2_client import create_r2_client_from_env

SAMPLE_RATE = 44100

# Analysis window for the seam metrics, in samples.
PEAK_HALF_WINDOW = 8
SLOPE_HALF_WINDOW = round(0.050 * SAMPLE_RATE)

DEFAULT_VARIANTS = "ramp,crossfade,zero-snap,baseline"
ALL_VARIANTS = ("baseline", "ramp", "crossfade", "zero-snap")

VARIANTS_META: dict[str, dict[str, str]] = {
    "baseline": {
        "label": "Baseline — production graph",
        "description": "The graph the Lambda renders today: afade only where a crossfade is configured.",
    },
    "ramp": {
        "label": "Gated ramp",
        "description": "Short fade at true splices; contiguous arrangement joins are left untouched.",
    },
    "crossfade": {
        "label": "Splice crossfade",
        "description": "Half-overlap equal-power crossfade at hard junctions, gated ramp where no material exists.",
    },
    "zero-snap": {
        "label": "Zero-crossing snap",
        "description": "Move each hard cut onto the nearest waveform zero crossing, gated ramp when none is within the window.",
    },
    "shipped": {
        "label": "Shipped render (reference; seam timings may differ by the title-card lead-in)",
        "description": "The MP3 the Lambda produced. No graph here; its seam timings may be shifted.",
    },
}

ENV_FILE = Path("/opt/sow/.env")
ENV_KEYS = (
    "SOW_DATABASE_URL",
    "SOW_R2_BUCKET",
    "SOW_R2_ENDPOINT_URL",
    "SOW_R2_ACCESS_KEY_ID",
    "SOW_R2_SECRET_ACCESS_KEY",
)

DB_HINT = (
    f"set SOW_DATABASE_URL in the environment or in {ENV_FILE}, e.g.\n"
    'export SOW_DATABASE_URL="$(neonctl connection-string --project-id tiny-feather-38432620 '
    '--org-id org-polished-hill-46155238 --role-name neondb_owner)"'
)


def load_env_file(path: Path = ENV_FILE, *, keys: Sequence[str] = ENV_KEYS) -> None:
    """Fill missing environment variables from `path`; never print a value."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key not in keys:
            continue
        os.environ.setdefault(key, value.strip().strip("'\""))


_ZERO_CROSSING_CACHE: dict[tuple[str, float, str], float | None] = {}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def die(code: int, message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(code)


def _clip_length(clip: dict[str, Any]) -> float:
    return clip["source_end_seconds"] - clip["source_start_seconds"]


def _contiguous(prev_clip: dict[str, Any], clip: dict[str, Any]) -> bool:
    """True when the two clip uses are one unbroken stretch of the same file."""
    return (
        prev_clip["path"] == clip["path"]
        and abs(prev_clip["source_end_seconds"] - clip["source_start_seconds"])
        <= VALIDATION_TOLERANCE_SECONDS
    )


def _item_length(entry: dict[str, Any]) -> float:
    return sum(_clip_length(clip) for clip in entry["clips"])


def _fade_in(seconds: float, curve: str, length: float) -> str | None:
    fade = min(seconds, length)
    if fade <= 0:
        return None
    curve_arg = "" if curve == "tri" else f":curve={curve}"
    return f"afade=t=in:st=0:d={fade:.3f}{curve_arg}"


def _fade_out(seconds: float, curve: str, length: float) -> str | None:
    fade = min(seconds, length)
    if fade <= 0:
        return None
    curve_arg = "" if curve == "tri" else f":curve={curve}"
    return f"afade=t=out:st={length - fade:.3f}:d={fade:.3f}{curve_arg}"


def _is_snapped(
    snap_bounds: dict[tuple[int, int, str], tuple[float, float | None]],
    key: tuple[int, int, str],
) -> bool:
    """True when the zero-snap strategy moved this edge onto a zero crossing."""
    bounds = snap_bounds.get(key)
    return bounds is not None and bounds[1] is not None


def _declick(
    length: float, *, fade_in: bool, fade_out: bool, curve: str, seconds: float
) -> list[str]:
    """Declick ramp pair for one clip/item of ``length`` seconds."""
    if length <= 0:
        return []
    filters: list[str] = []
    if fade_in:
        emitted = _fade_in(seconds, curve, length)
        if emitted:
            filters.append(emitted)
    if fade_out:
        emitted = _fade_out(seconds, curve, length)
        if emitted:
            filters.append(emitted)
    return filters


# ---------------------------------------------------------------------------
# Strategy pre-passes
# ---------------------------------------------------------------------------


def _apply_splice_crossfades(
    audio_files: list[dict[str, Any]], splice_crossfade_seconds: float
) -> tuple[list[dict[str, Any]], dict[int, float]]:
    """Extend both sides of hard junctions into one equal-power crossfade.

    Returns ``(mutated_copy, overlaps)`` where ``overlaps[i]`` is the overlap
    length for the junction between entries ``i`` and ``i + 1``. The seam
    second itself does not move: both ramps span the same window around it.
    """
    work = copy.deepcopy(audio_files)
    overlaps: dict[int, float] = {}
    half = splice_crossfade_seconds / 2.0
    for i in range(len(work) - 1):
        outgoing, incoming = work[i], work[i + 1]
        if outgoing["crossfade_ms"] > 0 or incoming["crossfade_ms"] > 0:
            continue
        if outgoing.get("item") is None or incoming.get("item") is None:
            continue
        if not outgoing["clips"] or not incoming["clips"]:
            continue
        last = outgoing["clips"][-1]
        first = incoming["clips"][0]

        ext_out = half
        info = get_audio_info(last["path"])
        if info is not None:
            available = info["duration_seconds"] - last["source_end_seconds"]
            ext_out = min(half, max(0.0, available))
        ext_in = min(half, max(0.0, first["source_start_seconds"]))
        if ext_out <= 0 or ext_in <= 0:
            continue
        if incoming["start_ms"] - ext_in * 1000.0 < 0:
            continue

        last["source_end_seconds"] += ext_out
        outgoing["duration_ms"] += ext_out * 1000.0
        first["source_start_seconds"] -= ext_in
        incoming["start_ms"] -= ext_in * 1000.0
        for clip in incoming["clips"]:
            clip["start_time_seconds"] -= ext_in
        overlaps[i] = ext_out + ext_in
    return work, overlaps


def _zero_crossing(path: str, nominal: float, window: float, kind: str) -> float | None:
    """Nearest usable waveform zero crossing for a hard cut at ``nominal``."""
    key = (path, round(nominal, 3), kind)
    if key in _ZERO_CROSSING_CACHE:
        return _ZERO_CROSSING_CACHE[key]

    start = max(0.0, nominal - window)
    result: float | None = None
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{start:.6f}",
            "-t",
            f"{2 * window:.6f}",
            "-i",
            path,
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-",
        ],
        capture_output=True,
    )
    if proc.returncode == 0 and proc.stdout:
        samples = array.array("f")
        samples.frombytes(proc.stdout[: len(proc.stdout) - len(proc.stdout) % 4])
        crossings: list[float] = []
        previous = samples[0]
        for index in range(1, len(samples)):
            current = samples[index]
            if (previous < 0 <= current) or (previous >= 0 > current):
                crossings.append(start + index / SAMPLE_RATE)
            previous = current
        if crossings:
            if kind == "start":
                candidates = [t for t in crossings if t >= nominal - 1e-9]
                result = candidates[0] if candidates else None
            else:
                candidates = [t for t in crossings if t <= nominal + 1e-9]
                result = candidates[-1] if candidates else None
    _ZERO_CROSSING_CACHE[key] = result
    return result


def _snap_source_bounds(
    audio_files: list[dict[str, Any]], window: float, ramp_contiguous: bool
) -> dict[tuple[int, int, str], tuple[float, float | None]]:
    """Zero-crossing bounds for every hard clip edge, keyed ``(entry, clip, side)``."""
    bounds: dict[tuple[int, int, str], tuple[float, float | None]] = {}
    last_entry = len(audio_files) - 1
    for i, entry in enumerate(audio_files):
        clips = entry["clips"]
        for k, clip in enumerate(clips):
            hard_start = (
                entry["crossfade_ms"] == 0
                if k == 0
                else ramp_contiguous or not _contiguous(clips[k - 1], clip)
            )
            if hard_start:
                nominal = clip["source_start_seconds"]
                bounds[(i, k, "start")] = (
                    nominal,
                    _zero_crossing(clip["path"], nominal, window, "start"),
                )
            if k == len(clips) - 1:
                hard_end = i != last_entry
            else:
                hard_end = ramp_contiguous or not _contiguous(clip, clips[k + 1])
            if hard_end:
                nominal = clip["source_end_seconds"]
                bounds[(i, k, "end")] = (
                    nominal,
                    _zero_crossing(clip["path"], nominal, window, "end"),
                )
    return bounds


# ---------------------------------------------------------------------------
# Graph builder (mirrors audio_engine.build_ffmpeg_filter_complex)
# ---------------------------------------------------------------------------


def build_depop_filter_complex(
    audio_files: list[dict[str, Any]],
    *,
    normalize: bool,
    target_lufs: float = -14.0,
    strategy: str = "ramp",
    depop_seconds: float = 0.010,
    curve: str = "tri",
    splice_crossfade_seconds: float = 0.015,
    snap_window_seconds: float = 0.020,
    ramp_contiguous: bool = False,
    dc_remove: bool = False,
    dispositions: dict[tuple[int, int, str], str] | None = None,
    report: dict[str, Any] | None = None,
) -> str:
    if strategy not in ALL_VARIANTS:
        raise ValueError(f"unknown strategy: {strategy}")
    disp = dispositions if dispositions is not None else {}

    work = audio_files
    overlaps: dict[int, float] = {}
    snap_bounds: dict[tuple[int, int, str], tuple[float, float | None]] = {}
    if strategy == "crossfade":
        work, overlaps = _apply_splice_crossfades(audio_files, splice_crossfade_seconds)
        if report is not None:
            report["spliceCrossfadableJunctions"] = len(overlaps)
    elif strategy == "zero-snap":
        snap_bounds = _snap_source_bounds(audio_files, snap_window_seconds, ramp_contiguous)
    decorated = strategy != "baseline"

    input_paths = audio_engine._ordered_distinct_paths(work)
    input_index = {path: index for index, path in enumerate(input_paths)}

    uses_per_input = {path: 0 for path in input_paths}
    for audio_file in work:
        for clip in audio_file["clips"]:
            uses_per_input[clip["path"]] += 1

    filter_parts: list[str] = []

    branches: dict[str, list[str]] = {path: [] for path in input_paths}
    for path in input_paths:
        index = input_index[path]
        uses = uses_per_input[path]
        if uses == 1:
            branches[path].append(f"[{index}:a]")
        else:
            labels = [f"[s{index}_{k}]" for k in range(uses)]
            filter_parts.append(f"[{index}:a]asplit={uses}{''.join(labels)}")
            branches[path].extend(labels)

    clip_index = 0
    clip_labels: list[list[str]] = []
    for i, entry in enumerate(work):
        clips = entry["clips"]
        item_labels: list[str] = []
        for k, clip in enumerate(clips):
            branch = branches[clip["path"]].pop(0)
            label = f"[c{clip_index}]"
            length = _clip_length(clip)
            nominal_start = clip["source_start_seconds"]
            nominal_end = clip["source_end_seconds"]

            snapped_start = snap_bounds.get((i, k, "start"))
            snapped_end = snap_bounds.get((i, k, "end"))
            start_value = (
                snapped_start[1]
                if snapped_start is not None and snapped_start[1] is not None
                else None
            )
            end_value = (
                snapped_end[1] if snapped_end is not None and snapped_end[1] is not None else None
            )
            snapped = start_value is not None or end_value is not None

            if snapped:
                source_start = start_value if start_value is not None else nominal_start
                source_end = end_value if end_value is not None else nominal_end
                head_pad = source_start - nominal_start
                filters = [
                    f"atrim=start={source_start:.6f}:end={source_end:.6f}",
                    "asetpts=PTS-STARTPTS",
                ]
                if head_pad > 0:
                    filters.append(f"adelay={head_pad * 1000.0:.3f}|{head_pad * 1000.0:.3f}")
                if length > 0:
                    filters.append(f"apad=whole_dur={length:.6f}")
                    filters.append(f"atrim=end={length:.6f}")
                disp[(i, k, "start")] = "zero-snap"
                if end_value is not None:
                    disp[(i, k, "end")] = "zero-snap"
                    if k + 1 < len(clips):
                        disp[(i, k + 1, "start")] = "zero-snap"
                if start_value is not None and k > 0:
                    disp[(i, k - 1, "end")] = "zero-snap"
            else:
                filters = [
                    f"atrim=start={nominal_start:.6f}:end={nominal_end:.6f}",
                    "asetpts=PTS-STARTPTS",
                ]
                if decorated and length > 0:
                    filters.append(f"apad=whole_dur={length:.6f}")
                if decorated:
                    # Each side is gated on its own edge: a snapped edge already
                    # lands on a zero crossing, an unsnapped one still steps and
                    # needs the ramp. Keying on the partner edge would leave a
                    # one-sided snap as a full-amplitude cut.
                    fade_in_clip = (
                        k > 0
                        and (ramp_contiguous or not _contiguous(clips[k - 1], clip))
                        and not _is_snapped(snap_bounds, (i, k, "start"))
                    )
                    fade_out_clip = (
                        k < len(clips) - 1
                        and (ramp_contiguous or not _contiguous(clip, clips[k + 1]))
                        and not _is_snapped(snap_bounds, (i, k, "end"))
                    )
                    filters.extend(
                        _declick(
                            length,
                            fade_in=fade_in_clip,
                            fade_out=fade_out_clip,
                            curve=curve,
                            seconds=depop_seconds,
                        )
                    )
                    if fade_in_clip:
                        disp[(i, k, "start")] = f"ramp {depop_seconds * 1000:.0f}ms"
                    if fade_out_clip:
                        disp[(i, k, "end")] = f"ramp {depop_seconds * 1000:.0f}ms"

            filter_parts.append(f"{branch}{','.join(filters)}{label}")
            item_labels.append(label)
            clip_index += 1
        clip_labels.append(item_labels)

    output_labels: list[str] = []
    for i, entry in enumerate(work):
        labels = clip_labels[i]
        if len(labels) == 1:
            item_label = labels[0]
        else:
            item_label = f"[i{i}]"
            filter_parts.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1{item_label}")

        next_crossfade_ms = work[i + 1]["crossfade_ms"] if i + 1 < len(work) else 0
        filters: list[str] = []
        last_clip = len(entry["clips"]) - 1

        if strategy == "baseline":
            if entry["crossfade_ms"] > 0:
                fade_in_dur = entry["crossfade_ms"] / 1000
                filters.append(f"afade=t=in:st=0:d={fade_in_dur:.3f}")
                disp[(i, 0, "start")] = f"crossfade {fade_in_dur:.3f}s"
            if next_crossfade_ms > 0:
                fade_out_start = max(0, (entry["duration_ms"] - next_crossfade_ms) / 1000)
                fade_out_dur = next_crossfade_ms / 1000
                filters.append(f"afade=t=out:st={fade_out_start:.3f}:d={fade_out_dur:.3f}")
                disp[(i, last_clip, "end")] = f"crossfade {fade_out_dur:.3f}s"
            if entry["start_ms"] > 0:
                delay = f"{entry['start_ms']:.6f}".rstrip("0").rstrip(".")
                filters.append(f"adelay={delay}|{delay}")
            disp.setdefault((i, 0, "start"), "hard-cut")
            disp.setdefault((i, last_clip, "end"), "hard-cut")
        else:
            item_len = _item_length(entry)
            incoming_overlap = overlaps.get(i - 1)
            outgoing_overlap = overlaps.get(i)

            if entry["crossfade_ms"] > 0:
                fade_in_dur = min(entry["crossfade_ms"] / 1000, item_len)
                emitted = _fade_in(fade_in_dur, "tri", item_len)
                if emitted:
                    filters.append(emitted)
                disp[(i, 0, "start")] = f"crossfade {fade_in_dur:.3f}s"
            elif incoming_overlap is not None:
                filters.append(f"afade=t=in:st=0:d={incoming_overlap:.6f}:curve=qsin")
                disp[(i, 0, "start")] = f"splice-crossfade {incoming_overlap * 1000:.1f}ms"
            else:
                if _is_snapped(snap_bounds, (i, 0, "start")):
                    disp[(i, 0, "start")] = "zero-snap"
                else:
                    emitted = _fade_in(depop_seconds, curve, item_len)
                    if emitted:
                        filters.append(emitted)
                    disp[(i, 0, "start")] = (
                        f"ramp {depop_seconds * 1000:.0f}ms" if item_len > 0 else "no material"
                    )

            if next_crossfade_ms > 0:
                fade_out_dur = min(next_crossfade_ms / 1000, item_len)
                emitted = _fade_out(fade_out_dur, "tri", item_len)
                if emitted:
                    filters.append(emitted)
                disp[(i, last_clip, "end")] = f"crossfade {fade_out_dur:.3f}s"
            elif outgoing_overlap is not None:
                fade_out_start = max(0.0, item_len - outgoing_overlap)
                filters.append(
                    f"afade=t=out:st={fade_out_start:.6f}:d={outgoing_overlap:.6f}:curve=qsin"
                )
                disp[(i, last_clip, "end")] = f"splice-crossfade {outgoing_overlap * 1000:.1f}ms"
            else:
                if _is_snapped(snap_bounds, (i, last_clip, "end")):
                    disp[(i, last_clip, "end")] = "zero-snap"
                else:
                    emitted = _fade_out(depop_seconds, curve, item_len)
                    if emitted:
                        filters.append(emitted)
                    disp[(i, last_clip, "end")] = (
                        f"ramp {depop_seconds * 1000:.0f}ms" if item_len > 0 else "no material"
                    )

            if entry["start_ms"] > 0:
                delay = f"{entry['start_ms']:.6f}".rstrip("0").rstrip(".")
                filters.append(f"adelay={delay}|{delay}")

        output_label = f"a{i}"
        filter_parts.append(f"{item_label}{','.join(filters) or 'anull'}[{output_label}]")
        output_labels.append(f"[{output_label}]")

    # Match the production label exactly ("[amix_out]") unless DC removal adds
    # an extra stage in between.
    amix_label = (
        "[outa]"
        if (not normalize and not dc_remove)
        else ("[amix_mid]" if dc_remove else "[amix_out]")
    )
    filter_parts.append(
        f"{''.join(output_labels)}amix=inputs={len(output_labels)}"
        f":normalize=0:dropout_transition=0{amix_label}"
    )
    stage_label = amix_label
    if dc_remove:
        target = "[amix_dc]" if normalize else "[outa]"
        filter_parts.append(f"{stage_label}highpass=f=10{target}")
        stage_label = target
    if normalize:
        filter_parts.append(f"{stage_label}loudnorm=I={target_lufs}:TP=-1.5:LRA=11[outa]")

    return ";".join(filter_parts)


# ---------------------------------------------------------------------------
# Songset loading (mirrors the render worker's snapshot semantics)
# ---------------------------------------------------------------------------


class CachedAssets:
    """Recording + Glue WAV downloads keyed into a local cache directory."""

    def __init__(self, cache_dir: Path, r2_client) -> None:
        self._cache_dir = cache_dir
        self._r2 = r2_client
        cache_dir.mkdir(parents=True, exist_ok=True)

    def download_audio(self, hash_prefix: str) -> str | None:
        destination = self._cache_dir / hash_prefix / "audio.mp3"
        return self._fetch(f"{hash_prefix}/audio.mp3", destination)

    def fetch_key(self, key: str, destination: Path) -> str:
        fetched = self._fetch(key, destination)
        if fetched is None:
            die(1, f"R2 download failed for key {key}")
        return fetched

    def _fetch(self, key: str, destination: Path) -> str | None:
        if destination.exists() and destination.stat().st_size > 0:
            return str(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        try:
            self._r2.client.download_file(self._r2.bucket_name, key, str(temporary))
        except Exception as exc:  # noqa: BLE001 - reported verbatim to the operator
            print(f"warning: download failed for {key}: {exc}", file=sys.stderr)
            temporary.unlink(missing_ok=True)
            return None
        os.replace(temporary, destination)
        return str(destination)


def load_songset(conn, songset_id: str, assets: CachedAssets, args) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT name, boundary_settings, last_completed_render_job_id "
            "FROM songsets WHERE id = %s",
            (songset_id,),
        )
        row = cur.fetchone()
        if row is None:
            die(1, f"songset {songset_id} not found")
        songset_name, boundary_settings, last_job_id = row

        cur.execute(
            """
            SELECT i.id, i.song_id, s.title AS song_title, i.recording_hash_prefix,
                   i.position, i.gap_beats, i.crossfade_enabled,
                   i.crossfade_duration_seconds, i.key_shift_semitones, i.tempo_ratio,
                   i.arrangement_steps, i.glue_active_take_id, r.tempo_bpm,
                   r.duration_seconds
            FROM songset_items i
            LEFT JOIN songs s ON s.id = i.song_id
            LEFT JOIN recordings r ON r.hash_prefix = i.recording_hash_prefix
            WHERE i.songset_id = %s
            ORDER BY i.position
            """,
            (songset_id,),
        )
        item_rows = cur.fetchall()

        if not item_rows:
            die(1, f"songset {songset_id} has no items")

        items: list[SongsetItem] = []
        take_ids: dict[str, str] = {}
        for (
            item_id,
            song_id,
            song_title,
            hash_prefix,
            position,
            gap_beats,
            crossfade_enabled,
            crossfade_duration_seconds,
            key_shift_semitones,
            tempo_ratio,
            arrangement_raw,
            glue_take_id,
            tempo_bpm,
            duration_seconds,
        ) in item_rows:
            if not hash_prefix:
                die(1, f"item {item_id} (position {position}) has no recording_hash_prefix")
            try:
                steps = parse_song_arrangement(arrangement_raw)
            except ValueError as exc:
                die(1, f"item {item_id} (position {position}): {exc}")
            items.append(
                SongsetItem(
                    id=item_id,
                    songset_id=songset_id,
                    song_id=song_id,
                    song_title=song_title,
                    recording_hash_prefix=hash_prefix,
                    position=position,
                    gap_beats=gap_beats,
                    crossfade_enabled=crossfade_enabled,
                    crossfade_duration_seconds=crossfade_duration_seconds,
                    key_shift_semitones=key_shift_semitones,
                    tempo_ratio=tempo_ratio,
                    tempo_bpm=tempo_bpm,
                    duration_seconds=duration_seconds,
                    arrangement_steps=steps,
                )
            )
            if glue_take_id:
                take_ids[item_id] = glue_take_id

    boundary_settings = boundary_settings or {}
    boundary_takes: dict[str, tuple[str, str, str]] = {}
    for direction in ("intro", "outro"):
        boundary = boundary_settings.get(direction) or {}
        take_id = boundary.get("takeId")
        if not take_id or boundary.get("enabled") is False:
            continue
        skip = (direction == "intro" and args.no_intro) or (direction == "outro" and args.no_outro)
        if skip:
            continue
        boundary_takes[direction] = take_id

    wanted = sorted(set(take_ids.values()) | set(boundary_takes.values()))
    takes: dict[str, GlueClip] = {}
    if wanted:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, r2_key, seconds, status, raw_response_sha256 "
                "FROM glue_takes WHERE id = ANY(%s::uuid[])",
                (wanted,),
            )
            rows = cur.fetchall()
        found = {str(row[0]): row for row in rows}
        for item_id, take_id in take_ids.items():
            takes[item_id] = _glue_clip_from_row(found, take_id, f"item {item_id}", assets)
        for direction, take_id in boundary_takes.items():
            takes[f"songset:{direction}"] = _glue_clip_from_row(
                found, take_id, f"{direction} boundary", assets
            )

    glue_clips: dict[str, GlueClip] = {}
    for index, item in enumerate(items[:-1]):
        clip = takes.get(item.id)
        if clip is not None:
            glue_clips[items[index + 1].id] = clip

    return {
        "name": songset_name,
        "items": items,
        "glue_clips": glue_clips or None,
        "intro": takes.get("songset:intro"),
        "outro": takes.get("songset:outro"),
        "last_job_id": last_job_id,
    }


def _glue_clip_from_row(
    rows: dict[str, Any],
    take_id: str,
    label: str,
    assets: CachedAssets,
) -> GlueClip:
    row = rows.get(take_id)
    if row is None:
        die(1, f"{label}: Glue take {take_id} is missing")
    _, r2_key, seconds, status, checksum = row
    if status != "ready":
        die(1, f"{label}: Glue take {take_id} status is {status!r}, expected 'ready'")
    if seconds is None or r2_key is None:
        die(1, f"{label}: Glue take {take_id} has NULL seconds or r2_key")
    destination = assets._cache_dir / "glue" / Path(r2_key).name
    path = assets.fetch_key(r2_key, destination)
    return GlueClip(path=path, take_id=take_id, seconds=float(seconds), checksum=checksum or "")


def load_shipped(conn, job_id: str | None, assets: CachedAssets, out_dir: Path) -> Path | None:
    if not job_id:
        return None
    with conn.cursor() as cur:
        cur.execute("SELECT mp3_r2_key FROM render_jobs WHERE id = %s", (job_id,))
        row = cur.fetchone()
    if row is None or not row[0]:
        return None
    return Path(assets.fetch_key(row[0], out_dir / "shipped.mp3"))


# ---------------------------------------------------------------------------
# Seam inventory + measurement
# ---------------------------------------------------------------------------


def describe_seams(audio_files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seams: list[dict[str, Any]] = []

    def end_second(entry: dict[str, Any]) -> float:
        return (entry["start_ms"] + entry["duration_ms"]) / 1000.0

    for i, entry in enumerate(audio_files):
        clips = entry["clips"]
        for k, clip in enumerate(clips[:-1]):
            second = clip["start_time_seconds"] + _clip_length(clip)
            seams.append(
                {
                    "kind": "arrangement-join",
                    "second": round(second, 6),
                    "contiguous": _contiguous(clip, clips[k + 1]),
                    "key": [i, k, "end"],
                }
            )
        if i + 1 < len(audio_files):
            following = audio_files[i + 1]
            if entry.get("item") is None:
                kind = "intro→song" if i == 0 else "glue→song"
            elif following.get("item") is None:
                kind = "song→outro" if i + 2 == len(audio_files) else "song→glue"
            else:
                kind = "song→song"
            seams.append(
                {
                    "kind": kind,
                    "second": round(end_second(entry), 6),
                    "contiguous": False,
                    "key": [i, len(clips) - 1, "end"],
                }
            )
        if i > 0:
            predecessor_end = end_second(audio_files[i - 1])
            start_second = entry["start_ms"] / 1000.0
            if start_second - predecessor_end > 1e-6:
                seams.append(
                    {
                        "kind": "item-start",
                        "second": round(start_second, 6),
                        "contiguous": False,
                        "key": [i, 0, "start"],
                    }
                )
        else:
            seams.append(
                {
                    "kind": "intro-start",
                    "second": round(entry["start_ms"] / 1000.0, 6),
                    "contiguous": False,
                    "key": [0, 0, "start"],
                }
            )

    seams.sort(key=lambda seam: seam["second"])
    return seams


def measure_seams(path: Path, seams: list[dict[str, Any]]) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0:
        die(1, f"ffmpeg failed to decode {path.name}: {proc.stderr.decode()[-800:]}")
    samples = array.array("f")
    usable = len(proc.stdout) - len(proc.stdout) % 4
    samples.frombytes(proc.stdout[:usable])
    total = len(samples)

    measurements: list[dict[str, Any]] = []
    for seam in seams:
        index = round(seam["second"] * SAMPLE_RATE)
        peak: float | None = None
        median: float | None = None
        if 1 <= index < total:
            lo = max(1, index - PEAK_HALF_WINDOW)
            hi = min(total - 1, index + PEAK_HALF_WINDOW)
            if hi >= lo:
                peak = max(abs(samples[n] - samples[n - 1]) for n in range(lo, hi + 1))
            lo = max(1, index - SLOPE_HALF_WINDOW)
            hi = min(total - 1, index + SLOPE_HALF_WINDOW)
            if hi >= lo:
                median = statistics.median(
                    abs(samples[n] - samples[n - 1]) for n in range(lo, hi + 1)
                )
        measurements.append(
            {
                "kind": seam["kind"],
                "second": seam["second"],
                "peak": None if peak is None else round(peak, 6),
                "median": None if median is None else round(median, 6),
            }
        )
    return measurements


# ---------------------------------------------------------------------------
# Rendering one variant through the real engine
# ---------------------------------------------------------------------------


def render_variant(
    options: dict[str, Any],
    songset: dict[str, Any],
    fetcher: CachedAssets,
    out_dir: Path,
    args,
) -> tuple[dict[str, Any], Path, Path, list[dict[str, Any]]]:
    variant = options["variant"]
    extension = "wav" if args.format == "wav" else "mp3"
    output = out_dir / f"{variant}.{extension}"
    graph_path = out_dir / f"{variant}.filter.txt"
    captured: dict[str, Any] = {}
    dispositions: dict[tuple[int, int, str], str] = {}
    report: dict[str, Any] = {}

    def stub(audio_files: list[dict[str, Any]], output_path: str, **kwargs) -> None:
        captured["audio_files"] = copy.deepcopy(audio_files)
        if options["strategy"] == "baseline":
            production = audio_engine.build_ffmpeg_filter_complex(
                audio_files, normalize=args.normalize, target_lufs=-14.0
            )
        else:
            production = None
        graph = build_depop_filter_complex(
            audio_files,
            normalize=args.normalize,
            target_lufs=-14.0,
            strategy=options["strategy"],
            depop_seconds=args.depop_ms / 1000.0,
            curve=args.curve,
            splice_crossfade_seconds=args.splice_crossfade_ms / 1000.0,
            snap_window_seconds=args.snap_window_ms / 1000.0,
            ramp_contiguous=args.ramp_contiguous,
            dc_remove=args.dc_remove,
            dispositions=dispositions,
            report=report,
        )
        captured["graph"] = graph
        if production is not None:
            captured["production_graph_matches"] = production == graph
        graph_path.write_text(graph + "\n")
        cmd: list[str] = ["ffmpeg", "-v", "error", "-y"]
        for path in audio_engine._ordered_distinct_paths(audio_files):
            cmd.extend(["-i", path])
        cmd.extend(["-filter_complex", graph, "-map", "[outa]"])
        if args.format == "wav":
            cmd.extend(["-c:a", "pcm_f32le"])
        else:
            cmd.extend(["-c:a", "libmp3lame", "-b:a", "320k"])
        cmd.extend(["-ar", str(SAMPLE_RATE), "-ac", "2", str(output)])
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0:
            die(
                1,
                f"variant {variant}: ffmpeg failed\n{proc.stderr.decode()[-1200:]}",
            )

    engine_kwargs: dict[str, Any] = {
        "normalize": args.normalize,
        "target_lufs": -14.0,
        "sample_rate": SAMPLE_RATE,
        "channels": 2,
        "job_id": "depop-poc",
        "lead_in_resolver": lambda _segments: args.lead_in,
    }
    if songset.get("glue_clips"):
        engine_kwargs["glue_clips"] = songset["glue_clips"]
    if songset.get("intro") is not None or songset.get("outro") is not None:
        engine_kwargs["intro"] = songset.get("intro")
        engine_kwargs["outro"] = songset.get("outro")

    original = audio_engine.concatenate_audio_files
    audio_engine.concatenate_audio_files = stub
    try:
        result = audio_engine.generate_songset_audio(
            songset["items"], str(output), fetcher, **engine_kwargs
        )
    finally:
        audio_engine.concatenate_audio_files = original

    payload = captured["audio_files"]
    seams = describe_seams(payload)
    dispositions_by_seam = []
    for seam in seams:
        key = tuple(seam["key"])
        dispositions_by_seam.append(dispositions.get(key, "hard-cut"))

    if options["strategy"] == "crossfade" and not report.get("spliceCrossfadableJunctions"):
        print(
            "  note: crossfade — no junction has material to extend (every junction here "
            "is Glue-backed), so this variant is the gated ramp",
            file=sys.stderr,
        )
        record_note = (
            " No junction in this songset has material to extend (every junction is "
            "Glue-backed), so this variant equals the gated ramp."
        )
    else:
        record_note = ""

    record: dict[str, Any] = {
        "id": variant,
        "label": options["label"],
        "file": output.name,
        "description": options["description"] + record_note,
        "durationSeconds": round(result.total_duration_seconds, 6),
        "graphFile": graph_path.name,
        "dispositions": dispositions_by_seam,
        "measurements": measure_seams(output, seams) if args.measure else [],
    }
    if "production_graph_matches" in captured:
        record["productionGraphMatches"] = captured["production_graph_matches"]
    return record, output, graph_path, seams


# ---------------------------------------------------------------------------
# Review page
# ---------------------------------------------------------------------------


PAGE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>De-pop review — __TITLE__</title>
<style>
  :root { color-scheme: dark; --bg:#0b0d10; --card:#14181d; --line:#252c35; --fg:#e8ecf1;
          --muted:#8d98a6; --accent:#4da3ff; --ok:#3ecf8e; --warn:#f5a524; }
  * { box-sizing: border-box; }
  body { margin:0; padding:24px; background:var(--bg); color:var(--fg);
         font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }
  header { max-width:1100px; margin:0 auto 20px; }
  h1 { font-size:18px; margin:0 0 6px; }
  h2 { font-size:15px; margin:0; }
  .meta { color:var(--muted); font-size:12px; }
  .meta strong { color:var(--fg); font-weight:600; }
  .controls { display:flex; gap:8px; margin-top:10px; flex-wrap:wrap; }
  button { background:var(--card); color:var(--fg); border:1px solid var(--line);
           border-radius:6px; padding:6px 12px; font:inherit; cursor:pointer; }
  button:hover { border-color:var(--accent); }
  #export-out { width:100%; margin-top:10px; background:var(--card); color:var(--fg);
                border:1px solid var(--line); border-radius:6px; padding:8px; font:12px monospace; }
  main { max-width:1100px; margin:0 auto; display:flex; flex-direction:column; gap:16px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; }
  .card.playing { border-color:var(--accent); }
  .head { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .badges { display:flex; gap:6px; margin-left:auto; }
  .badge { font-size:10px; letter-spacing:.06em; text-transform:uppercase; padding:2px 6px;
           border-radius:4px; border:1px solid var(--line); color:var(--muted); display:none; }
  .badge.on { display:inline-block; }
  .badge.playing.on { color:var(--accent); border-color:var(--accent); }
  .badge.last.on { color:var(--ok); border-color:var(--ok); }
  .desc { color:var(--muted); font-size:12px; margin:6px 0 10px; }
  audio { width:100%; height:34px; }
  .scores { display:flex; gap:14px; flex-wrap:wrap; margin:12px 0; }
  .scores label { display:flex; align-items:center; gap:6px; font-size:12px; color:var(--muted); }
  select, textarea { background:#0f1318; color:var(--fg); border:1px solid var(--line);
                     border-radius:4px; padding:4px 6px; font:inherit; }
  textarea { width:100%; resize:vertical; background:#0f1318; color:var(--fg); }
  .chips { display:flex; flex-wrap:wrap; gap:6px; margin:12px 0 0; }
  .chip { font:11px ui-monospace,SFMono-Regular,Menlo,monospace; background:#0f1318;
          border:1px solid var(--line); border-radius:999px; padding:2px 9px; cursor:pointer;
          color:var(--muted); }
  .chip:hover { border-color:var(--accent); color:var(--fg); }
  .chip.contig { opacity:.55; }
  details { margin-top:12px; }
  summary { cursor:pointer; color:var(--muted); font-size:12px; }
  table { border-collapse:collapse; margin-top:8px; font:12px ui-monospace,monospace; width:100%; }
  th, td { text-align:left; padding:3px 8px; border-bottom:1px solid var(--line); }
  th { color:var(--muted); font-weight:500; }
  td.num { text-align:right; }
  .hot { color:var(--warn); }
  .ok { color:var(--ok); }
</style>
</head>
<body>
<header>
  <h1 id="title"></h1>
  <div class="meta" id="meta"></div>
  <div class="meta" id="last-played"></div>
  <div class="meta" id="stale" hidden></div>
  <div class="controls">
    <button id="export">Export scores</button>
    <button id="reset">Reset scores</button>
  </div>
  <textarea id="export-out" readonly rows="10" hidden></textarea>
</header>
<main id="cards"></main>
<script type="application/json" id="manifest">__MANIFEST__</script>
<script>
(function () {
  "use strict";
  var M = JSON.parse(document.getElementById("manifest").textContent);
  var ORDER = ["shipped", "baseline", "ramp", "crossfade", "zero-snap"];
  var K_SCORES = "sow-depop:v1:scores:" + M.songsetId;
  var K_LAST = "sow-depop:v1:lastPlayed:" + M.songsetId;
  var K_RENDERS = "sow-depop:v1:renders:" + M.songsetId;

  function load(key, fallback) {
    try {
      var raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (e) { return fallback; }
  }
  function save(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* file:// */ }
  }
  function nowIso() { return new Date().toISOString(); }
  function fmt(second) {
    var total = Math.max(0, second);
    var minutes = Math.floor(total / 60);
    var rest = total - minutes * 60;
    return String(minutes).padStart(2, "0") + ":" + rest.toFixed(3).padStart(6, "0");
  }
  function relative(iso) {
    var delta = (Date.now() - new Date(iso).getTime()) / 1000;
    if (!isFinite(delta)) return "just now";
    if (delta < 60) return Math.round(delta) + "s ago";
    if (delta < 3600) return Math.round(delta / 60) + "m ago";
    if (delta < 86400) return Math.round(delta / 3600) + "h ago";
    return Math.round(delta / 86400) + "d ago";
  }

  var scores = load(K_SCORES, {});
  var lastPlayed = load(K_LAST, null);
  var renders = load(K_RENDERS, null);
  var staleNote = "";
  if (!renders) {
    renders = { renderStamp: M.renderStamp, variants: M.variants.map(function (v) { return v.id; }), firstSeenAt: nowIso() };
    save(K_RENDERS, renders);
  } else if (renders.renderStamp !== M.renderStamp) {
    var present = M.variants.map(function (v) { return v.id; });
    Object.keys(scores).forEach(function (id) {
      if (present.indexOf(id) === -1) delete scores[id];
    });
    save(K_SCORES, scores);
    staleNote = "scores from an earlier render (" + renders.renderStamp + ")";
    renders = { renderStamp: M.renderStamp, variants: present, firstSeenAt: nowIso() };
    save(K_RENDERS, renders);
  } else {
    renders.variants = M.variants.map(function (v) { return v.id; });
    save(K_RENDERS, renders);
  }

  document.getElementById("title").textContent = M.songsetName + " — de-pop review";
  document.getElementById("meta").innerHTML =
    "<div><strong>" + M.songsetId + "</strong> · render " + M.renderStamp +
    " · lead-in " + M.leadInSeconds.toFixed(1) + "s · mix " + M.totalDurationSeconds.toFixed(3) + "s" +
    " · " + M.seams.length + " seams</div>";
  if (staleNote) {
    var stale = document.getElementById("stale");
    stale.hidden = false;
    stale.textContent = staleNote;
  }
  function paintLastPlayed() {
    var node = document.getElementById("last-played");
    if (!lastPlayed) { node.textContent = "Last played: —"; return; }
    var variant = M.variants.filter(function (v) { return v.id === lastPlayed.variantId; })[0];
    node.textContent = "Last played: " + (variant ? variant.label : lastPlayed.variantId) +
      " (" + relative(lastPlayed.at) + ")";
  }
  paintLastPlayed();

  function scoreFor(id) {
    if (!scores[id]) scores[id] = { artifacts: null, smoothness: null, overall: null, notes: "" };
    return scores[id];
  }
  function isEmpty(entry) {
    return !entry || (entry.artifacts == null && entry.smoothness == null && entry.overall == null && !entry.notes);
  }
  function commitScores() {
    var kept = {};
    Object.keys(scores).forEach(function (id) {
      if (!isEmpty(scores[id])) kept[id] = scores[id];
    });
    scores = kept;
    save(K_SCORES, scores);
  }

  var pending = null;
  function scheduleSave() {
    if (pending) clearTimeout(pending);
    pending = setTimeout(function () { pending = null; commitScores(); }, 300);
  }
  window.addEventListener("beforeunload", function () { commitScores(); });

  var cards = [];
  function setPlaying(active) {
    cards.forEach(function (card) {
      var on = card.variant.id === active;
      card.node.classList.toggle("playing", on);
      card.playing.classList.toggle("on", on);
    });
  }

  var ordered = ORDER.map(function (id) {
    return M.variants.filter(function (v) { return v.id === id; })[0];
  }).filter(Boolean);

  var container = document.getElementById("cards");
  ordered.forEach(function (variant) {
    var node = document.createElement("article");
    node.className = "card";
    node.setAttribute("data-variant", variant.id);

    var head = document.createElement("div");
    head.className = "head";
    var title = document.createElement("h2");
    title.textContent = variant.label;
    var badges = document.createElement("div");
    badges.className = "badges";
    var lastBadge = document.createElement("span");
    lastBadge.className = "badge last";
    lastBadge.textContent = "Last played";
    var playingBadge = document.createElement("span");
    playingBadge.className = "badge playing";
    playingBadge.textContent = "Playing";
    badges.appendChild(lastBadge);
    badges.appendChild(playingBadge);
    head.appendChild(title);
    head.appendChild(badges);
    node.appendChild(head);

    var desc = document.createElement("p");
    desc.className = "desc";
    desc.textContent = variant.description;
    node.appendChild(desc);

    var audio = document.createElement("audio");
    audio.controls = true;
    audio.preload = "none";
    audio.src = variant.file;
    node.appendChild(audio);

    var scoreRow = document.createElement("div");
    scoreRow.className = "scores";
    ["artifacts", "smoothness", "overall"].forEach(function (axis) {
      var label = document.createElement("label");
      var caption = { artifacts: "Artifacts (clicks/pops)", smoothness: "Smoothness (dips/notches)", overall: "Overall" }[axis];
      label.appendChild(document.createTextNode(caption));
      var select = document.createElement("select");
      select.setAttribute("data-score", axis);
      var blank = document.createElement("option");
      blank.value = "";
      blank.textContent = "–";
      select.appendChild(blank);
      for (var value = 1; value <= 5; value += 1) {
        var option = document.createElement("option");
        option.value = String(value);
        option.textContent = String(value);
        select.appendChild(option);
      }
      select.value = scoreFor(variant.id)[axis] == null ? "" : String(scoreFor(variant.id)[axis]);
      select.addEventListener("change", function () {
        var current = scoreFor(variant.id);
        current[axis] = select.value === "" ? null : Number(select.value);
        current.updatedAt = nowIso();
        commitScores();
      });
      label.appendChild(select);
      scoreRow.appendChild(label);
    });
    node.appendChild(scoreRow);

    var notesLabel = document.createElement("label");
    notesLabel.className = "meta";
    notesLabel.textContent = "Notes";
    var notes = document.createElement("textarea");
    notes.rows = 3;
    notes.setAttribute("data-score", "notes");
    notes.value = scoreFor(variant.id).notes || "";
    notes.addEventListener("input", function () {
      var current = scoreFor(variant.id);
      current.notes = notes.value;
      current.updatedAt = nowIso();
      scheduleSave();
    });
    node.appendChild(notesLabel);
    node.appendChild(notes);

    var chips = document.createElement("div");
    chips.className = "chips";
    M.seams.forEach(function (seam, index) {
      var disposition = (variant.dispositions && variant.dispositions[index]) || seam.disposition;
      var chip = document.createElement("button");
      chip.className = "chip" + (seam.contiguous ? " contig" : "");
      chip.type = "button";
      chip.textContent = fmt(seam.second) + " · " + seam.kind + " · " + disposition;
      chip.title = "Jump to " + seam.second.toFixed(3) + "s";
      chip.addEventListener("click", function () {
        var target = Math.max(0, seam.second - 0.4);
        // preload="none": the media has no metadata yet, so a currentTime
        // assignment before load() is dropped. Start playback inside the
        // gesture, then seek once the duration is known.
        var played = audio.play();
        if (played && played.catch) played.catch(function () {});
        if (audio.readyState >= 1) {
          audio.currentTime = target;
        } else {
          audio.addEventListener("loadedmetadata", function () {
            audio.currentTime = target;
          }, { once: true });
        }
      });
      chips.appendChild(chip);
    });
    node.appendChild(chips);

    if (variant.measurements && variant.measurements.length) {
      var details = document.createElement("details");
      var summary = document.createElement("summary");
      summary.textContent = "Measured seams (" + variant.measurements.length + ")";
      details.appendChild(summary);
      var table = document.createElement("table");
      var header = document.createElement("tr");
      ["Seam", "Kind", "Disposition", "Peak |Δ|", "Median |Δ|", "Ratio"].forEach(function (text) {
        var th = document.createElement("th");
        th.textContent = text;
        header.appendChild(th);
      });
      table.appendChild(header);
      variant.measurements.forEach(function (measure, index) {
        var seam = M.seams[index] || {};
        var row = document.createElement("tr");
        function cell(text, className) {
          var td = document.createElement("td");
          td.textContent = text;
          if (className) td.className = className;
          row.appendChild(td);
          return td;
        }
        cell(fmt(measure.second));
        cell(measure.kind);
        cell((variant.dispositions && variant.dispositions[index]) || seam.disposition || "");
        cell(measure.peak == null ? "—" : measure.peak.toFixed(5), "num");
        cell(measure.median == null ? "—" : measure.median.toFixed(5), "num");
        var ratio = (measure.peak != null && measure.median) ? measure.peak / measure.median : null;
        var ratioCell = cell(ratio == null ? "—" : ratio.toFixed(1) + "×", "num");
        if (ratio != null) ratioCell.className = "num " + (ratio <= 3 ? "ok" : "hot");
        table.appendChild(row);
      });
      details.appendChild(table);
      node.appendChild(details);
    } else if (variant.id === "shipped") {
      var note = document.createElement("p");
      note.className = "meta";
      note.textContent = "Reference only: duration " + variant.durationSeconds.toFixed(3) +
        "s; seam timings may be shifted by the title-card lead-in and by MP3 encoding.";
      node.appendChild(note);
    }

    audio.addEventListener("play", function () {
      setPlaying(variant.id);
      lastPlayed = { variantId: variant.id, at: nowIso() };
      save(K_LAST, lastPlayed);
      cards.forEach(function (card) {
        card.last.classList.toggle("on", card.variant.id === lastPlayed.variantId);
      });
      paintLastPlayed();
    });
    audio.addEventListener("pause", function () { setPlaying(null); });
    audio.addEventListener("ended", function () { setPlaying(null); });

    container.appendChild(node);
    var card = { variant: variant, node: node, audio: audio, last: lastBadge, playing: playingBadge };
    lastBadge.classList.toggle("on", !!lastPlayed && lastPlayed.variantId === variant.id);
    cards.push(card);
  });

  document.getElementById("export").addEventListener("click", function () {
    commitScores();
    var payload = {
      songsetId: M.songsetId,
      songsetName: M.songsetName,
      renderStamp: M.renderStamp,
      exportedAt: nowIso(),
      lastPlayed: lastPlayed,
      scores: scores
    };
    var out = document.getElementById("export-out");
    out.hidden = false;
    out.value = JSON.stringify(payload, null, 2);
    out.select();
    var button = document.getElementById("export");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(out.value).then(function () {
        button.textContent = "Copied ✓";
        setTimeout(function () { button.textContent = "Export scores"; }, 1500);
      }).catch(function () { button.textContent = "Select & copy"; });
    } else {
      button.textContent = "Select & copy";
    }
  });

  document.getElementById("reset").addEventListener("click", function () {
    if (!confirm("Clear all scores for this songset?")) return;
    scores = {};
    try { localStorage.removeItem(K_SCORES); } catch (e) { /* ignore */ }
    document.querySelectorAll("[data-score]").forEach(function (control) {
      if (control.tagName === "SELECT") control.value = "";
      else control.value = "";
    });
    document.getElementById("export-out").hidden = true;
  });
})();
</script>
</body>
</html>
"""


def write_review(
    out_dir: Path,
    songset_id: str,
    songset_name: str,
    stamp: str,
    args,
    total_duration: float,
    seams: list[dict[str, Any]],
    variants: list[dict[str, Any]],
) -> Path:
    manifest = {
        "songsetId": songset_id,
        "songsetName": songset_name,
        "renderStamp": stamp,
        "generatedAt": datetime.now(UTC).isoformat(),
        "leadInSeconds": args.lead_in,
        "totalDurationSeconds": total_duration,
        "seams": [
            {
                "kind": seam["kind"],
                "second": seam["second"],
                "contiguous": seam["contiguous"],
                "disposition": variants[0]["dispositions"][index]
                if variants and variants[0].get("dispositions")
                else "—",
            }
            for index, seam in enumerate(seams)
        ],
        "variants": variants,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    page = PAGE_TEMPLATE.replace("__TITLE__", songset_name.replace("<", "&lt;")).replace(
        "__MANIFEST__", json.dumps(manifest, ensure_ascii=False).replace("</", "<\\/")
    )
    review_path = out_dir / "review.html"
    review_path.write_text(page)
    return review_path


# ---------------------------------------------------------------------------
# Range-capable static server for the review page
# ---------------------------------------------------------------------------


class _RangeRequestHandler(http.server.SimpleHTTPRequestHandler):
    """Static handler with byte ranges, which ``http.server`` lacks.

    Chrome refuses to seek in a media response without ``Accept-Ranges: bytes``
    (``audio.seekable`` stays ``[0, 0]``), which makes every seam chip dead.
    """

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        pass

    def send_head(self):
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            return super().send_head()
        try:
            handle = open(path, "rb")
        except OSError:
            self.send_error(404, "File not found")
            return None
        size = os.fstat(handle.fileno()).st_size
        content_type = self.guess_type(path)
        header = self.headers.get("Range")
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", (header or "").strip())
        if not header or match is None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            return handle
        first, last = match.groups()
        if first == "":
            if last == "":
                handle.close()
                self.send_error(400, "Bad Range")
                return None
            start = max(0, size - int(last))
            end = size - 1
        else:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        if start >= size or start > end:
            handle.close()
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return None
        self.send_response(206)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        handle.seek(start)
        self._range_remaining = end - start + 1
        return handle

    def copyfile(self, source, outputfile) -> None:
        remaining = getattr(self, "_range_remaining", None)
        if remaining is None:
            super().copyfile(source, outputfile)
            return
        self._range_remaining = None
        while remaining > 0:
            chunk = source.read(min(64 * 1024, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)


def _local_ipv4_addresses() -> set[str]:
    """Every IPv4 address this host answers on (loopback, LAN, tailscale, ...)."""
    addresses = {"127.0.0.1"}
    try:
        listing = subprocess.run(
            ["ip", "-4", "-o", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        listing = ""
    for line in listing.splitlines():
        fields = line.split()
        if "inet" in fields:
            addresses.add(fields[fields.index("inet") + 1].split("/")[0])
    if len(addresses) == 1:
        # No iproute2: fall back to whatever the hostname resolves to.
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                addresses.add(info[4][0])
        except OSError:
            pass
    return {address for address in addresses if not address.startswith("0.")}


def _reachable_hosts(host: str) -> list[str]:
    """Addresses to print for a bind address; ``0.0.0.0`` is not navigable."""
    if host not in ("0.0.0.0", "::"):
        return [host]
    return sorted(_local_ipv4_addresses())


def serve_directory(directory: Path, port: int, host: str) -> None:
    handler = partial(_RangeRequestHandler, directory=str(directory))
    family = socket.AF_INET6 if ":" in host else socket.AF_INET

    class _Server(http.server.ThreadingHTTPServer):
        address_family = family

    try:
        server = _Server((host, port), handler)
    except OSError as exc:
        die(2, f"cannot bind {host}:{port} ({exc}); pass --port <n> or --host <addr>")
    with server:
        server.daemon_threads = True
        print(f"serving {directory} with byte-range support:")
        for reachable in _reachable_hosts(host):
            print(f"  http://{reachable}:{port}/review.html")
        print("  (Ctrl-C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render a songset with de-pop splice strategies and build a review page."
    )
    parser.add_argument("songset_id", nargs="?", help="required unless --serve-only")
    parser.add_argument(
        "--variants",
        default=DEFAULT_VARIANTS,
        help=f"comma-separated subset of {', '.join(ALL_VARIANTS)}; default {DEFAULT_VARIANTS}",
    )
    parser.add_argument("--depop-ms", type=float, default=10.0)
    parser.add_argument("--curve", choices=("tri", "qsin", "esin", "exp"), default="tri")
    parser.add_argument("--splice-crossfade-ms", type=float, default=15.0)
    parser.add_argument("--snap-window-ms", type=float, default=20.0)
    parser.add_argument("--ramp-contiguous", action="store_true")
    parser.add_argument("--dc-remove", action="store_true")
    parser.add_argument("--normalize", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--format", choices=("mp3", "wav"), default="mp3")
    parser.add_argument("--lead-in", type=float, default=0.0)
    parser.add_argument("--no-intro", action="store_true")
    parser.add_argument("--no-outro", action="store_true")
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--cache-dir", type=Path, default=Path("/tmp/sow-depop-cache"))
    parser.add_argument("--measure", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--open", action="store_true")
    parser.add_argument(
        "--serve-only",
        action="store_true",
        help=(
            "serve --out-dir with byte ranges and exit without rendering "
            "(needed for the seam chips; http.server cannot seek)"
        ),
    )
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind address for --serve-only; use 0.0.0.0 to reach it from another device",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)

    if args.serve_only:
        if args.out_dir is None:
            die(2, "--serve-only needs --out-dir")
        if not (args.out_dir / "review.html").exists():
            die(2, f"{args.out_dir}/review.html does not exist; render first")
        serve_directory(args.out_dir, args.port, args.host)
        return 0

    if not args.songset_id:
        die(2, "songset_id is required (unless --serve-only)")
    songset_id = args.songset_id

    for binary in ("ffmpeg", "ffprobe"):
        if shutil.which(binary) is None:
            die(2, f"{binary} is not on PATH (try: which {binary})")
    load_env_file()
    if not os.environ.get("SOW_DATABASE_URL"):
        die(2, f"SOW_DATABASE_URL is not set:\n{DB_HINT}")
    try:
        r2_client = create_r2_client_from_env()
    except ValueError as exc:
        die(2, f"{exc}\nset the SOW_R2_* variables in the environment or in {ENV_FILE}")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = args.out_dir or Path("/tmp/sow-depop") / f"{songset_id}-{stamp}"
    existing = out_dir / "manifest.json"
    if existing.exists():
        try:
            existing_stamp = json.loads(existing.read_text()).get("renderStamp", "unknown")
        except (OSError, ValueError):
            existing_stamp = "unknown"
        die(
            2,
            f"{out_dir} already holds a review set (render {existing_stamp}); "
            "render into a new --out-dir (--serve-only serves an existing one)",
        )
    out_dir.mkdir(parents=True, exist_ok=True)

    requested = [name.strip() for name in args.variants.split(",") if name.strip()]
    unknown = [name for name in requested if name not in ALL_VARIANTS]
    if unknown:
        die(2, f"unknown variant(s): {', '.join(unknown)}")
    ordered_ids: list[str] = []
    for name in ("baseline", "ramp", "crossfade", "zero-snap"):
        if name in requested and name not in ordered_ids:
            ordered_ids.append(name)
    if not ordered_ids:
        die(2, "no renderable variant requested")

    assets = CachedAssets(args.cache_dir, r2_client)
    conn = psycopg2.connect(os.environ["SOW_DATABASE_URL"])
    conn.set_session(readonly=True, autocommit=True)
    try:
        songset = load_songset(conn, songset_id, assets, args)
        shipped = load_shipped(conn, songset["last_job_id"], assets, out_dir)
    finally:
        conn.close()

    print(f"songset: {songset['name']} ({songset_id})")
    print(f"out-dir: {out_dir}")

    options_for = {
        name: {"variant": name, "strategy": name, **VARIANTS_META[name]} for name in ordered_ids
    }

    rendered: list[dict[str, Any]] = []
    seams: list[dict[str, Any]] = []
    total_duration = 0.0
    for name in ordered_ids:
        record, output, graph_path, variant_seams = render_variant(
            options_for[name], songset, assets, out_dir, args
        )
        if not seams:
            seams = variant_seams
            total_duration = record["durationSeconds"]
        rendered.append(record)
        print(f"  rendered {output.name} ({record['durationSeconds']:.6f}s) -> {graph_path.name}")
        if record.get("productionGraphMatches") is False:
            die(
                1,
                "baseline graph differs from audio_engine.build_ffmpeg_filter_complex; "
                "the A/B reference would not be the shipped graph",
            )
        if record.get("productionGraphMatches"):
            print("  baseline graph == production graph: OK")

    variants_payload = list(rendered)
    if shipped is not None:
        shipped_seconds = 0.0
        info = get_audio_info(str(shipped))
        if info is not None:
            shipped_seconds = info["duration_seconds"]
        variants_payload.insert(
            0,
            {
                "id": "shipped",
                "label": VARIANTS_META["shipped"]["label"],
                "file": shipped.name,
                "description": VARIANTS_META["shipped"]["description"],
                "durationSeconds": round(shipped_seconds, 6),
                "graphFile": None,
                "dispositions": [],
                "measurements": [],
            },
        )
        print(f"  shipped reference: {shipped.name} ({shipped_seconds:.3f}s)")

    review_path = write_review(
        out_dir,
        songset_id,
        songset["name"],
        stamp,
        args,
        total_duration,
        seams,
        variants_payload,
    )

    print("\nvariant summary")
    for record in variants_payload:
        if record["id"] == "shipped":
            continue
        true_splices = [
            measure
            for measure, seam in zip(record["measurements"], seams)
            if not seam["contiguous"] and measure["peak"] is not None
        ]
        worst = max(true_splices, key=lambda measure: measure["peak"], default=None)
        worst_text = (
            f"worst splice peak {worst['peak']:.5f} @ {worst['second']:.3f}s ({worst['kind']})"
            if worst
            else "no measurement"
        )
        print(f"  {record['id']:<10} {record['durationSeconds']:.6f}s  {worst_text}")

    print(f"\nreview page: {review_path}")
    print(f"file:// URL: {review_path.as_uri()}")
    print(
        "score it over http (localStorage is partitioned for file:// origins), served with\n"
        "byte ranges so the seam chips can seek:\n"
        f"  uv run --project delivery/render-worker python {Path(__file__).resolve()} "
        f"--serve-only --out-dir {out_dir}\n"
        f"  http://localhost:{args.port}/review.html"
    )
    if args.open:
        subprocess.run(["xdg-open", str(review_path)], check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
