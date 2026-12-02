from __future__ import annotations

import json
import logging
import math
import subprocess
import tempfile
import time
import wave
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Protocol

from sow_render_worker.edge_crossfade import EdgePlan, frames, mix_edge, plan_edge, read_window, write_patch

if TYPE_CHECKING:
    from sow_render_worker.arrangements import ArrangementStep, RecordingSection

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SongsetItem:
    id: str
    songset_id: str
    song_id: str
    song_title: str | None = None
    recording_hash_prefix: str | None = None
    position: int = 0
    gap_beats: float | None = None
    crossfade_enabled: int | None = None
    crossfade_duration_seconds: float | None = None
    key_shift_semitones: float | None = None
    tempo_ratio: float | None = None
    tempo_bpm: float | None = None
    duration_seconds: float | None = None
    recording_content_hash: str | None = None
    deleted_at: datetime | None = None
    updated_at: datetime | None = None
    arrangement_steps: tuple[ArrangementStep, ...] | None = None
    recording_sections: tuple[RecordingSection, ...] = ()


@dataclass(frozen=True)
class AudioClipInfo:
    """One use of a source range on the item timeline.

    ``start_time_seconds`` is the clip's absolute start on the whole-songset
    timeline (not the item-relative offset).
    """

    audio_path: str
    source_start_seconds: float
    source_end_seconds: float
    start_time_seconds: float

    @property
    def duration_seconds(self) -> float:
        return self.source_end_seconds - self.source_start_seconds


@dataclass(frozen=True)
class AudioSegmentInfo:
    item: SongsetItem
    audio_path: str
    start_time_seconds: float
    duration_seconds: float
    gap_before_seconds: float
    clips: tuple[AudioClipInfo, ...]


@dataclass(frozen=True)
class GlueClip:
    """One staged Glue take to insert at an incoming item's junction.

    ``seconds`` is the staged (measured) duration used for placement; the
    staged WAV is authoritative and must match it within
    :data:`GLUE_SECONDS_EPSILON`.
    """

    path: str
    take_id: str
    seconds: float
    checksum: str
    entrance_ms: int | None = None
    exit_ms: int | None = None


@dataclass(frozen=True)
class GlueWindow:
    """Uncovered timeline span occupied by staged Glue audio before an item."""

    to_item_id: str
    start_seconds: float
    end_seconds: float


@dataclass(frozen=True)
class ExportResult:
    output_path: str
    total_duration_seconds: float
    segments: tuple[AudioSegmentInfo, ...] = field(default_factory=tuple)
    sample_rate: int = 44100
    channels: int = 2
    lead_in_seconds: float = 0.0
    glue_windows: tuple[GlueWindow, ...] = field(default_factory=tuple)
    first_lyrics_hold_start: float | None = None
    outro_start: float | None = None
    intro_end: float | None = None


GLUE_SECONDS_EPSILON = 0.05


class GlueClipError(ValueError):
    """A staged Glue clip cannot be placed on the mix timeline.

    A missing/unreadable/mismatched clip is a hard render failure; there is no
    ordinary-gap fallback.
    """

    code = "GLUE_NOT_READY"


def _validate_glue_clip(clip: GlueClip, *, to_item_id: str) -> None:
    if not math.isfinite(clip.seconds) or clip.seconds <= 0:
        raise GlueClipError(
            f"Glue audio for item {to_item_id} has non-positive duration"
        )
    path = Path(clip.path)
    try:
        with wave.open(str(path), "rb") as wav:
            sample_rate = wav.getframerate()
            frames = wav.getnframes()
    except (OSError, wave.Error, EOFError) as exc:
        raise GlueClipError(
            f"Glue audio for item {to_item_id} is missing or unreadable"
        ) from exc
    if sample_rate <= 0:
        raise GlueClipError(
            f"Glue audio for item {to_item_id} has an invalid sample rate"
        )
    actual_seconds = frames / sample_rate
    if abs(actual_seconds - clip.seconds) > GLUE_SECONDS_EPSILON:
        raise GlueClipError(
            f"Glue audio for item {to_item_id} duration {actual_seconds:.3f}s "
            f"does not match staged seconds {clip.seconds:.3f}s"
        )


class AssetFetcherProtocol(Protocol):
    def download_audio(self, hash_prefix: str) -> str | None: ...


def get_crossfade_ms(item: SongsetItem) -> int:
    if not item.crossfade_enabled or not item.crossfade_duration_seconds:
        return 0
    return max(0, round(item.crossfade_duration_seconds * 1000))


def calculate_gap_ms(item: SongsetItem, tempo_bpm: float | None = None) -> int:
    if item.crossfade_enabled and item.crossfade_duration_seconds:
        return 0
    gap_beats = item.gap_beats if item.gap_beats is not None else 2.0
    if tempo_bpm and tempo_bpm > 0:
        beat_duration_ms = 60000.0 / tempo_bpm
        return round(gap_beats * beat_duration_ms)
    else:
        return round(gap_beats * 1000)


def get_audio_info(file_path: str) -> dict[str, Any] | None:
    try:
        p = Path(file_path)
        if not p.exists():
            return None
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                file_path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode != 0:
            return None
        metadata = json.loads(result.stdout)
        streams = metadata.get("streams", [])
        if not streams:
            return None
        audio_stream = None
        for s in streams:
            if s.get("codec_type") == "audio":
                audio_stream = s
                break
        if audio_stream is None:
            audio_stream = streams[0]
        fmt = metadata.get("format", {})
        duration_seconds = float(fmt.get("duration", 0))
        bitrate = int(fmt.get("bit_rate", "0") or "0")
        return {
            "duration_seconds": duration_seconds,
            "duration_ms": round(duration_seconds * 1000),
            "channels": int(audio_stream.get("channels", 2)),
            "sample_rate": int(audio_stream.get("sample_rate", 44100)),
            "bitrate_kbps": round(bitrate / 1000),
            "file_size_bytes": p.stat().st_size,
        }
    except Exception:
        return None


def _ordered_distinct_paths(audio_files: list[dict[str, Any]]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for audio_file in audio_files:
        for clip in audio_file["clips"]:
            path = clip["path"]
            if path not in seen:
                seen.add(path)
                paths.append(path)
    return paths


def build_ffmpeg_filter_complex(
    audio_files: list[dict[str, Any]],
    normalize: bool,
    target_lufs: float = -14.0,
    mix_rate: int | None = None,
) -> str:
    input_paths = _ordered_distinct_paths(audio_files)
    input_index = {path: i for i, path in enumerate(input_paths)}

    uses_per_input = {path: 0 for path in input_paths}
    for audio_file in audio_files:
        for clip in audio_file["clips"]:
            uses_per_input[clip["path"]] += 1

    filter_parts: list[str] = []

    # One input per distinct Recording file: split it into one independent
    # branch per clip occurrence instead of adding a decoder per clip.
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

    # Trim every clip branch to its source range and reset timestamps so trims
    # are bit-identical to independently decoded inputs.
    clip_index = 0
    clip_labels: list[list[str]] = []
    for audio_file in audio_files:
        item_labels: list[str] = []
        for clip in audio_file["clips"]:
            branch = branches[clip["path"]].pop(0)
            label = f"[c{clip_index}]"
            trim = (
                f"atrim=start={clip['source_start_seconds']:.6f}"
                f":end={clip['source_end_seconds']:.6f}"
            )
            if mix_rate is not None:
                start = clip.get("source_start_frame", frames(clip["source_start_seconds"], mix_rate))
                end = clip.get("source_end_frame", frames(clip["source_end_seconds"], mix_rate))
                head = clip.get("mute_head", 0)
                tail = clip.get("mute_tail", 0)
                fmt = f"aresample={mix_rate},aformat=channel_layouts=stereo"
                if end > start + head + tail:
                    filters = [fmt, f"atrim=start_sample={start + head}:end_sample={end - tail}", "asetpts=PTS-STARTPTS"]
                    if head:
                        filters.append(f"adelay={head}S:all=1")
                    if tail:
                        filters.append(f"apad=pad_len={tail}")
                    trim = ",".join(filters)
                else:
                    # No clean samples remain in this clip. Keep its original
                    # length for concat and consume the corresponding input branch.
                    filter_parts.append(f"{branch}anullsink")
                    branch = f"anullsrc=r={mix_rate}:cl=stereo,"
                    trim = f"atrim=end_sample={max(1, end - start)}"
            timestamps = "N/SR/TB" if mix_rate is not None else "PTS-STARTPTS"
            filter_parts.append(f"{branch}{trim},asetpts={timestamps}{label}")
            item_labels.append(label)
            clip_index += 1
        clip_labels.append(item_labels)

    output_labels: list[str] = []
    for i, audio_file in enumerate(audio_files):
        labels = clip_labels[i]
        if len(labels) == 1:
            item_label = labels[0]
        else:
            item_label = f"[i{i}]"
            filter_parts.append(
                f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1{item_label}"
            )

        next_crossfade_ms = audio_files[i + 1]["crossfade_ms"] if i + 1 < len(audio_files) else 0
        filters: list[str] = []
        if mix_rate is not None and len(labels) > 1:
            filters.append("asetpts=N/SR/TB")

        if audio_file["crossfade_ms"] > 0:
            fade_in_dur = audio_file["crossfade_ms"] / 1000
            filters.append(f"afade=t=in:st=0:d={fade_in_dur:.3f}")

        if next_crossfade_ms > 0:
            fade_out_start = max(0, (audio_file["duration_ms"] - next_crossfade_ms) / 1000)
            fade_out_dur = next_crossfade_ms / 1000
            filters.append(f"afade=t=out:st={fade_out_start:.3f}:d={fade_out_dur:.3f}")

        if audio_file["start_ms"] > 0:
            delay = f"{audio_file['start_ms']:.6f}".rstrip("0").rstrip(".")
            if mix_rate is not None:
                filters.append(f"adelay={frames(audio_file['start_ms'] / 1000, mix_rate)}S:all=1")
            else:
                filters.append(f"adelay={delay}|{delay}")

        output_label = f"a{i}"
        filter_parts.append(f"{item_label}{','.join(filters) or 'anull'}[{output_label}]")
        output_labels.append(f"[{output_label}]")

    amix_out_label = "[amix_out]" if normalize else "[outa]"
    filter_parts.append(
        f"{''.join(output_labels)}amix=inputs={len(output_labels)}"
        f":normalize=0:dropout_transition=0{amix_out_label}"
    )

    if normalize:
        filter_parts.append(
            f"{amix_out_label}loudnorm=I={target_lufs}:TP=-1.5:LRA=11[outa]"
        )

    return ";".join(filter_parts)


def concatenate_audio_files(
    audio_files: list[dict[str, Any]],
    output_path: str,
    normalize: bool = True,
    target_lufs: float = -14.0,
    output_bitrate: str = "320k",
    sample_rate: int = 44100,
    channels: int = 2,
    job_id: str | None = None,
) -> None:
    mix_rate = sample_rate if any(entry.get("edge_patch") for entry in audio_files) else None
    filter_complex = build_ffmpeg_filter_complex(audio_files, normalize, target_lufs, mix_rate)

    cmd: list[str] = ["ffmpeg", "-y"]
    for path in _ordered_distinct_paths(audio_files):
        cmd.extend(["-i", path])
    cmd.extend(["-filter_complex", filter_complex, "-map", "[outa]"])
    cmd.extend(["-c:a", "libmp3lame", "-b:a", output_bitrate])
    cmd.extend(["-ar", str(sample_rate), "-ac", str(channels)])
    cmd.append(output_path)

    logger.info("[%s] FFmpeg audio concat: starting (timeout=1800s)", job_id or "unknown")
    subprocess.run(cmd, check=True, capture_output=True, timeout=1800)
    logger.info("[%s] FFmpeg audio concat: complete", job_id or "unknown")


def _arranged_duration_ms(item: SongsetItem) -> int | None:
    """Arranged duration in ms, or None for an untouched (full Recording) item."""
    steps = item.arrangement_steps
    if not steps:
        return None
    return round(sum(step.duration_seconds for step in steps) * 1000)


def _item_duration_ms(
    item: SongsetItem, asset_fetcher: AssetFetcherProtocol, *, precise: bool,
) -> float | None:
    if precise and item.arrangement_steps:
        return sum(step.duration_seconds for step in item.arrangement_steps) * 1000
    arranged = _arranged_duration_ms(item)
    if arranged is not None:
        return arranged
    if item.duration_seconds is not None:
        duration = item.duration_seconds * 1000
        return duration if precise else round(duration)
    path = item.recording_hash_prefix and asset_fetcher.download_audio(item.recording_hash_prefix)
    info = get_audio_info(path) if path else None
    return info["duration_ms"] if info else None


def has_edge_crossfades(
    junctions: dict[str, GlueClip], intro: GlueClip | None, outro: GlueClip | None,
) -> bool:
    return any(clip and (clip.entrance_ms or clip.exit_ms) for clip in (*junctions.values(), intro, outro))


def _edge_plans(
    items: list[SongsetItem],
    durations: list[float | None],
    junctions: dict[str, GlueClip],
    intro: GlueClip | None,
    outro: GlueClip | None,
) -> tuple[dict[str, tuple[EdgePlan | None, EdgePlan | None]], EdgePlan | None, EdgePlan | None]:
    ordinary = [
        min(get_crossfade_ms(item), durations[i] or 0) / 1000
        if i and item.id not in junctions else 0
        for i, item in enumerate(items)
    ] + [0]

    def capacity(i: int, *, head: bool) -> float:
        duration = (durations[i] or 0) / 1000
        steps = items[i].arrangement_steps
        clip = steps[0 if head else -1].duration_seconds if steps else duration
        return min(clip / 2, duration - ordinary[i + 1 if head else i])

    plans = {
        item.id: (
            plan_edge(clip.entrance_ms, capacity(i - 1, head=False), clip.seconds / 2),
            plan_edge(clip.exit_ms, clip.seconds / 2, capacity(i, head=True)),
        )
        for i, item in enumerate(items)
        if i and (clip := junctions.get(item.id)) is not None
    }
    return (
        plans,
        plan_edge(intro.exit_ms, intro.seconds / 2, capacity(0, head=True)) if intro else None,
        plan_edge(outro.entrance_ms, capacity(len(items) - 1, head=False), outro.seconds / 2)
        if outro else None,
    )


def _overlap(plan: EdgePlan | None) -> float:
    return plan.overlap_seconds if plan else 0.0


def _replace_edges(
    audio_files: list[dict[str, Any]],
    edges: list[tuple[dict[str, Any], dict[str, Any], EdgePlan]],
    directory: Path,
    rate: int,
) -> None:
    if not edges:
        return
    started = time.monotonic()
    # Round clip durations on the output clock. Per-source rounding would let
    # several arranged cuts accumulate a sample gap or double up at a patch.
    for entry in audio_files:
        for clip in entry["clips"]:
            start = clip["start_time_seconds"]
            end = start + clip["source_end_seconds"] - clip["source_start_seconds"]
            source = frames(clip["source_start_seconds"], rate)
            clip["end_frame"] = frames(end, rate)
            clip["source_start_frame"] = source
            clip["source_end_frame"] = source + clip["end_frame"] - frames(start, rate)

    for index, (left_file, right_file, plan) in enumerate(edges):
        left = left_file["clips"][-1]
        right = right_file["clips"][0]
        left_start, left_end = left["source_start_frame"], left["source_end_frame"]
        right_start, right_end = right["source_start_frame"], right["source_end_frame"]
        left_count = min(frames(plan.left_seconds, rate), (left_end - left_start) // 2)
        right_count = min(frames(plan.right_seconds, rate), (right_end - right_start) // 2)
        if not left_count or not right_count:
            continue
        overlap = min(frames(plan.overlap_seconds, rate), left_count, right_count)
        measurement = frames(0.2, rate)
        read_left = min(left_end - left_start, max(left_count, measurement))
        read_right = min(right_end - right_start, max(right_count, measurement))
        left_pcm = read_window(left["path"], left_end - read_left, read_left, rate)
        right_pcm = read_window(right["path"], right_start, read_right, rate)
        patch = mix_edge(left_pcm, right_pcm, rate, overlap, left_count, right_count)
        path = directory / f"edge-{index}.wav"
        write_patch(path, patch, rate)
        left["mute_tail"] = left_count
        right["mute_head"] = right_count
        # Patches have their own input branches, after the original entries,
        # so each item's ordinary crossfade still sees the same next entry.
        audio_files.append({
            "edge_patch": True,
            "start_ms": (left["end_frame"] - left_count) * 1000 / rate,
            "duration_ms": len(patch) * 1000 / rate,
            "crossfade_ms": 0,
            "clips": [{"path": str(path), "source_start_seconds": 0, "source_end_seconds": len(patch) / rate}],
        })
    logger.info(
        "Prepared %d Generated Transition edges in %.3fs",
        len(edges), time.monotonic() - started,
    )


def generate_songset_audio(
    items: list[SongsetItem],
    output_path: str,
    asset_fetcher: AssetFetcherProtocol,
    progress_callback: Callable[[int, int], None] | None = None,
    normalize: bool = True,
    target_lufs: float = -14.0,
    output_bitrate: str = "320k",
    sample_rate: int = 44100,
    channels: int = 2,
    job_id: str | None = None,
    lead_in_resolver: Callable[[tuple[AudioSegmentInfo, ...]], float] | None = None,
    glue_clips: dict[str, GlueClip] | None = None,
    intro: GlueClip | None = None,
    outro: GlueClip | None = None,
    first_lyrics_hold_start: float | None = None,
    opening_silence_seconds: float = 0.0,
) -> ExportResult:
    if not items:
        raise ValueError("Cannot generate audio for empty songset")

    glue_clips = glue_clips or {}
    glue_windows: list[GlueWindow] = []
    segments: list[AudioSegmentInfo] = []
    current_time_ms = 0
    total_steps = len(items) * 2
    current_step = 0

    audio_files: list[dict[str, Any]] = []

    versioned = has_edge_crossfades(glue_clips, intro, outro)
    durations = [_item_duration_ms(item, asset_fetcher, precise=versioned) for item in items]
    edge_plans, intro_exit, outro_entrance = _edge_plans(items, durations, glue_clips, intro, outro)
    edges: list[tuple[dict[str, Any], dict[str, Any], EdgePlan]] = []

    for i, item in enumerate(items):
        if progress_callback:
            progress_callback(current_step, total_steps)
        current_step += 1

        if not item.recording_hash_prefix:
            raise ValueError(f"Item {item.id} has no recording")

        logger.info(
            "[%s] Audio: processing song %d/%d - %s (hash=%s)",
            job_id or "unknown", i + 1, len(items),
            item.song_title or "untitled", item.recording_hash_prefix or "N/A",
        )

        audio_path = asset_fetcher.download_audio(item.recording_hash_prefix)
        if not audio_path:
            raise ValueError(f"Could not get audio for recording {item.recording_hash_prefix}")

        arrangement_steps = item.arrangement_steps
        duration_ms = durations[i]
        if duration_ms is None:
            raise ValueError(f"Could not probe audio file: {audio_path}")

        glue_clip: GlueClip | None = None
        if i > 0 and item.id in glue_clips:
            glue_clip = glue_clips[item.id]
            _validate_glue_clip(glue_clip, to_item_id=item.id)

        gap_ms = 0
        crossfade_ms = 0
        if i > 0 and glue_clip is None:
            gap_ms = calculate_gap_ms(item, item.tempo_bpm)
            crossfade_ms = min(get_crossfade_ms(item), duration_ms)

        logger.info(
            "[%s] Audio: song %d - duration=%.1fs, gap_ms=%d, crossfade_ms=%d",
            job_id or "unknown", i + 1, duration_ms / 1000.0, gap_ms, crossfade_ms,
        )

        entrance, exit_edge = edge_plans.get(item.id, (None, None))
        glue_start_ms: float | None = None
        if i == 0:
            start_time_ms = 0
        elif glue_clip is not None:
            glue_start_ms = current_time_ms - _overlap(entrance) * 1000
            start_time_ms = glue_start_ms + (glue_clip.seconds - _overlap(exit_edge)) * 1000
        else:
            start_time_ms = max(0, current_time_ms + gap_ms - crossfade_ms)

        # Clips join directly inside an item: each clip starts where the
        # previous one ended, with no gap or fade.
        clips: list[AudioClipInfo] = []
        clip_target_seconds = start_time_ms / 1000.0
        if arrangement_steps:
            for step in arrangement_steps:
                clips.append(
                    AudioClipInfo(
                        audio_path=audio_path,
                        source_start_seconds=step.start_seconds,
                        source_end_seconds=step.end_seconds,
                        start_time_seconds=clip_target_seconds,
                    )
                )
                clip_target_seconds += step.duration_seconds
        else:
            clips.append(
                AudioClipInfo(
                    audio_path=audio_path,
                    source_start_seconds=0.0,
                    source_end_seconds=duration_ms / 1000.0,
                    start_time_seconds=start_time_ms / 1000.0,
                )
            )

        segment_info = AudioSegmentInfo(
            item=item,
            audio_path=audio_path,
            start_time_seconds=start_time_ms / 1000.0,
            duration_seconds=duration_ms / 1000.0,
            gap_before_seconds=gap_ms / 1000.0,
            clips=tuple(clips),
        )
        segments.append(segment_info)

        if glue_clip is not None and glue_start_ms is not None:
            if start_time_ms > glue_start_ms + _overlap(entrance) * 1000:
                glue_windows.append(GlueWindow(
                    to_item_id=item.id,
                    start_seconds=glue_start_ms / 1000.0 + _overlap(entrance),
                    end_seconds=start_time_ms / 1000.0,
                ))
            outgoing = audio_files[-1]
            audio_files.append(
                {
                    "path": glue_clip.path,
                    "item": None,
                    "gap_ms": 0,
                    "crossfade_ms": 0,
                    "duration_ms": glue_clip.seconds * 1000.0,
                    "start_ms": glue_start_ms,
                    "clips": [
                        {
                            "path": glue_clip.path,
                            "source_start_seconds": 0.0,
                            "source_end_seconds": glue_clip.seconds,
                            "start_time_seconds": glue_start_ms / 1000.0,
                        }
                    ],
                }
            )

            if entrance:
                edges.append((outgoing, audio_files[-1], entrance))

        current_time_ms = start_time_ms + duration_ms
        audio_files.append(
            {
                "path": audio_path,
                "item": item,
                "gap_ms": gap_ms,
                "crossfade_ms": crossfade_ms,
                "duration_ms": duration_ms,
                "start_ms": start_time_ms,
                "clips": [
                    {
                        "path": clip.audio_path,
                        "source_start_seconds": clip.source_start_seconds,
                        "source_end_seconds": clip.source_end_seconds,
                        "start_time_seconds": clip.start_time_seconds,
                    }
                    for clip in clips
                ],
            }
        )

        if exit_edge:
            edges.append((audio_files[-2], audio_files[-1], exit_edge))
        if progress_callback:
            progress_callback(current_step, total_steps)
        current_step += 1

    lead_in_seconds = 0.0
    if lead_in_resolver is not None:
        lead_in_seconds = max(0.0, lead_in_resolver(tuple(segments)))
    shift_seconds = lead_in_seconds + opening_silence_seconds + (intro.seconds - _overlap(intro_exit) if intro else 0)
    if shift_seconds > 0:
        shift_ms = shift_seconds * 1000
        shifted_segments: list[AudioSegmentInfo] = []
        for segment in segments:
            shifted_segments.append(
                replace(
                    segment,
                    start_time_seconds=segment.start_time_seconds + shift_seconds,
                    clips=tuple(
                        replace(
                            clip,
                            start_time_seconds=clip.start_time_seconds + shift_seconds,
                        )
                        for clip in segment.clips
                    ),
                )
            )
        segments = shifted_segments
        glue_windows = [
            replace(
                window,
                start_seconds=window.start_seconds + shift_seconds,
                end_seconds=window.end_seconds + shift_seconds,
            )
            for window in glue_windows
        ]
        for audio_file in audio_files:
            audio_file["start_ms"] += shift_ms
            for clip in audio_file["clips"]:
                clip["start_time_seconds"] += shift_seconds

    current_time_ms = max(entry["start_ms"] + entry["duration_ms"] for entry in audio_files)
    outro_start = current_time_ms / 1000 if outro else None
    intro_end = lead_in_seconds + intro.seconds - _overlap(intro_exit) if intro else None
    for direction, boundary, start in (
        ("intro", intro, lead_in_seconds),
        ("outro", outro, outro_start - _overlap(outro_entrance) if outro_start is not None else None)
    ):
        if boundary is None or start is None:
            continue
        _validate_glue_clip(boundary, to_item_id=direction)
        placement = {
            "crossfade_ms": 0,
            "duration_ms": boundary.seconds * 1000,
            "start_ms": start * 1000,
            "clips": [{
                "path": boundary.path,
                "source_start_seconds": 0.0,
                "source_end_seconds": boundary.seconds,
                "start_time_seconds": start,
            }],
        }
        if direction == "intro":
            if intro_exit:
                edges.append((placement, audio_files[0], intro_exit))
            audio_files.insert(0, placement)
        else:
            if outro_entrance:
                edges.append((audio_files[-1], placement, outro_entrance))
            audio_files.append(placement)
            current_time_ms += (boundary.seconds - _overlap(outro_entrance)) * 1000

    output_dir = Path(output_path).parent
    output_dir.mkdir(parents=True, exist_ok=True)

    logger.info(
        "[%s] Audio: starting FFmpeg concatenation of %d items on %d inputs -> %s",
        job_id or "unknown", len(audio_files),
        len(_ordered_distinct_paths(audio_files)), output_path,
    )

    with tempfile.TemporaryDirectory(prefix="sow-edge-") as patch_dir:
        _replace_edges(audio_files, edges, Path(patch_dir), sample_rate)
        concatenate_audio_files(
            audio_files,
            output_path,
            normalize=normalize,
            target_lufs=target_lufs,
            output_bitrate=output_bitrate,
            sample_rate=sample_rate,
            channels=channels,
            job_id=job_id,
        )

    logger.info(
        "[%s] Audio: concatenation complete, total duration=%.1fs, %d segments",
        job_id or "unknown", current_time_ms / 1000.0, len(segments),
    )

    if progress_callback:
        progress_callback(total_steps, total_steps)

    return ExportResult(
        output_path=output_path,
        total_duration_seconds=current_time_ms / 1000.0,
        segments=tuple(segments),
        sample_rate=sample_rate,
        channels=channels,
        lead_in_seconds=lead_in_seconds,
        glue_windows=tuple(glue_windows),
        first_lyrics_hold_start=first_lyrics_hold_start,
        outro_start=outro_start,
        intro_end=intro_end,
    )


def calculate_total_duration(
    items: list[SongsetItem],
    asset_fetcher: AssetFetcherProtocol,
    glue_clips: dict[str, GlueClip] | None = None,
    *,
    intro: GlueClip | None = None,
    outro: GlueClip | None = None,
) -> float:
    """Total mix duration: the last item's end on the arranged timeline.

    This mirrors ``generate_songset_audio`` exactly: an item starts at
    ``max(0, previous_end + gap - crossfade)`` with the crossfade clamped to the
    incoming item's arranged duration. The old gap-add/crossfade-subtract sum
    diverged from the mix whenever the crossfade exceeded the incoming
    duration, so the total is taken from the end point the mix actually
    reaches.
    """
    if not items:
        return 0.0
    glue_clips = glue_clips or {}
    previous_end_ms = 0
    max_end_ms: float = 0

    versioned = has_edge_crossfades(glue_clips, intro, outro)
    durations = [_item_duration_ms(item, asset_fetcher, precise=versioned) for item in items]
    plans, intro_exit, outro_entrance = _edge_plans(items, durations, glue_clips, intro, outro)
    for i, item in enumerate(items):
        duration_ms = durations[i]
        if duration_ms is None:
            continue

        if i == 0:
            start_ms = 0
        elif item.id in glue_clips:
            glue_clip = glue_clips[item.id]
            _validate_glue_clip(glue_clip, to_item_id=item.id)
            entrance, exit_edge = plans[item.id]
            start_ms = previous_end_ms + (glue_clip.seconds - _overlap(entrance) - _overlap(exit_edge)) * 1000
        else:
            gap_ms = calculate_gap_ms(item, item.tempo_bpm)
            crossfade_ms = min(get_crossfade_ms(item), duration_ms)
            start_ms = max(0, previous_end_ms + gap_ms - crossfade_ms)

        end_ms = start_ms + duration_ms
        previous_end_ms = end_ms
        max_end_ms = max(max_end_ms, end_ms)

    return max_end_ms / 1000.0 - _overlap(intro_exit) - _overlap(outro_entrance)
