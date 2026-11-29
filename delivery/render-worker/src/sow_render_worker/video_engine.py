from __future__ import annotations

import gc
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from PIL import Image

from sow_render_worker.audio_engine import AudioSegmentInfo, GlueWindow, get_audio_info
from sow_render_worker.chapters import (
    Chapter,
    ChaptersManifest,
    base_song_title,
    chapters_to_ffmpeg_metadata,
)
from sow_render_worker.frame_renderer import (
    VIDEO_TEMPLATES,
    FontSizePreset,
    FrameRenderer,
    GlueWindowInfo,
    SegmentInfo,
    TitleCardConfig,
    VideoTemplateName,
    has_lyric_content,
)
from sow_render_worker.lrc_parser import GlobalLRCLine, parse_lrc, remap_lrc_to_clips

logger = logging.getLogger(__name__)


RESOLUTION_MAP: dict[str, tuple[int, int]] = {
    "720p": (1280, 720),
    "1080p": (1920, 1080),
}

DEFAULT_VIDEO_FPS = 24

DEFAULT_TITLE_CARD_DURATION_SECONDS = 5.0
TITLE_CARD_DURATION_MIN_SECONDS = 5.0
TITLE_CARD_DURATION_MAX_SECONDS = 30.0

#: Minimum silence between the card's last frame and the first sung line, so the
#: card never hands straight off into a lyric mid-phrase.
TITLE_CARD_END_BUFFER_SECONDS = 1.0

_MEMORY_WARNING_FRACTION = 0.90

#: Seconds of held final screen, fading to the template background, appended
#: after the audio so playback always finishes blank.
END_FADE_SECONDS = 5.0


def end_fade_filter(
    fade_start_seconds: float,
    fade_seconds: float,
    background: tuple[int, int, int],
) -> str:
    """FFmpeg -vf expression: fade the whole frame to the template background."""
    r, g, b = background
    return (
        f"fade=t=out:st={fade_start_seconds:.3f}:d={fade_seconds:.3f}"
        f":color=0x{r:02x}{g:02x}{b:02x}"
    )


# Retain only the tail of FFmpeg's stderr: the error messages keep the last 2000
# chars, and a chatty or never-EOF pipe must not grow the worker's RSS.
_STDERR_TAIL_BYTES = 8192


def _check_memory_pressure() -> None:
    try:
        lambda_memory_mb = int(os.environ.get("AWS_LAMBDA_FUNCTION_MEMORY_SIZE", "3072"))
        warning_mb = lambda_memory_mb * _MEMORY_WARNING_FRACTION

        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss_kb = int(line.split()[1])
                    rss_mb = rss_kb / 1024
                    if rss_mb > warning_mb:
                        raise MemoryError(
                            f"Memory pressure: RSS={rss_mb:.0f}MB exceeds "
                            f"{_MEMORY_WARNING_FRACTION:.0%} of Lambda limit "
                            f"({lambda_memory_mb}MB)"
                        )
                    return
    except (OSError, ValueError, IndexError):
        pass


def clamp_title_card_duration(seconds: float) -> float:
    """The card length the worker will actually render."""
    return max(TITLE_CARD_DURATION_MIN_SECONDS, min(seconds, TITLE_CARD_DURATION_MAX_SECONDS))


def title_card_lead_in_seconds(
    first_lyric_time_seconds: float,
    title_card_duration_seconds: float,
    fps: int = DEFAULT_VIDEO_FPS,
) -> float:
    """Silence to prepend to the mix so the card clears the first lyric line.

    Returns 0.0 when the card already ends at least
    ``TITLE_CARD_END_BUFFER_SECONDS`` before the first sung line; otherwise
    exactly the shortfall, so that line lands one buffer after the card's last
    frame. ``fps`` only quantises the card length to whole frames.
    """
    card_end_seconds = math.ceil(title_card_duration_seconds * fps) / fps
    return max(0.0, card_end_seconds + TITLE_CARD_END_BUFFER_SECONDS - first_lyric_time_seconds)


def _to_frame_glue_windows(
    glue_windows: Sequence[GlueWindow],
) -> tuple[GlueWindowInfo, ...]:
    return tuple(
        GlueWindowInfo(
            to_item_id=window.to_item_id,
            start_seconds=window.start_seconds,
            end_seconds=window.end_seconds,
        )
        for window in glue_windows
    )


@dataclass(frozen=True)
class VideoExportResult:
    output_path: str
    total_frames: int
    duration_seconds: float
    width: int
    height: int
    fps: int


@dataclass(frozen=True)
class ChapterInfo:
    position: int
    song_title: str
    start_seconds: float
    end_seconds: float
    lines: tuple[dict[str, Any], ...] = field(default_factory=tuple)


ProgressCallback = Callable[[int, int], None]
TimeoutCheckCallback = Callable[[], None]


class AssetFetcherProtocol(Protocol):
    def download_lrc(self, hash_prefix: str) -> str | None: ...

    def get_temp_dir(self) -> Path: ...


class VideoEngine:
    def __init__(
        self,
        asset_fetcher: AssetFetcherProtocol,
        template: VideoTemplateName = "midnight",
        font_size_preset: FontSizePreset = "M",
        resolution: str = "1080p",
        fps: int = DEFAULT_VIDEO_FPS,
        include_title_card: bool = True,
        title_card_duration_seconds: float = 5.0,
        title_card_lines: list[str] | None = None,
        songset_name: str = "",
        font_family: str = "noto_serif_tc",
        ffmpeg_path: str | None = None,
        ffprobe_path: str | None = None,
    ):
        self.asset_fetcher = asset_fetcher
        self.template = VIDEO_TEMPLATES.get(template, VIDEO_TEMPLATES["midnight"])
        self.font_size_preset = font_size_preset
        self.resolution = RESOLUTION_MAP.get(resolution, (1920, 1080))
        self.fps = fps
        self.include_title_card = include_title_card
        self.title_card_duration_seconds = clamp_title_card_duration(title_card_duration_seconds)
        self.title_card_lines = title_card_lines
        self.songset_name = songset_name
        self.font_family = font_family
        self.ffmpeg_path = ffmpeg_path or self._find_ffmpeg()
        self.ffprobe_path = ffprobe_path or "ffprobe"

        self.frame_renderer = FrameRenderer(
            template=self.template,
            font_size_preset=self.font_size_preset,
            resolution=self.resolution,
            font_family=self.font_family,
        )

    @staticmethod
    def _find_ffmpeg() -> str:
        found = shutil.which("ffmpeg")
        return found or "ffmpeg"

    def get_video_codec_args(self, bitrate: str = "8000k") -> list[str]:
        return [
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-profile:v",
            "high",
            "-pix_fmt",
            "yuv420p",
            "-crf",
            "23",
            "-b:v",
            bitrate,
            "-movflags",
            "+faststart",
        ]

    def generate_video(
        self,
        audio_path: str,
        segments: list[AudioSegmentInfo],
        output_path: str,
        progress_callback: ProgressCallback | None = None,
        timeout_check_callback: TimeoutCheckCallback | None = None,
        job_id: str | None = None,
        glue_windows: Sequence[GlueWindow] = (),
        first_lyrics_hold_start: float | None = None,
        outro_start: float | None = None,
    ) -> VideoExportResult:
        output_dir = Path(output_path).parent
        output_dir.mkdir(parents=True, exist_ok=True)

        audio_info = get_audio_info(audio_path)
        if not audio_info:
            raise ValueError("Could not get audio info")

        total_duration_seconds = audio_info["duration_seconds"]
        total_frames = math.ceil(total_duration_seconds * self.fps)

        logger.info(
            "[%s] generate_video: duration=%.1fs, total_frames=%d, resolution=%s, fps=%d",
            job_id or "unknown",
            total_duration_seconds,
            total_frames,
            f"{self.resolution[0]}x{self.resolution[1]}",
            self.fps,
        )

        all_lyrics: list[GlobalLRCLine] = []

        for segment in segments:
            hash_prefix = segment.item.recording_hash_prefix
            if not hash_prefix:
                continue

            try:
                lrc_content = self.asset_fetcher.download_lrc(hash_prefix)
            except Exception:
                lrc_content = None
            if not lrc_content:
                continue

            local_lyrics = parse_lrc(lrc_content)
            remapped_lyrics = remap_lrc_to_clips(
                local_lyrics, segment.clips, segment.item.id, tempo_bpm=segment.item.tempo_bpm
            )
            all_lyrics.extend(remapped_lyrics)

        if (
            first_lyrics_hold_start is None and outro_start is None
            and not any(has_lyric_content(line.text) for line in all_lyrics)
        ):
            return self.generate_blank_video(
                audio_path,
                output_path,
                total_duration_seconds,
                job_id=job_id,
            )

        segment_infos: list[SegmentInfo] = []
        for i, seg in enumerate(segments):
            segment_infos.append(
                SegmentInfo(
                    id=seg.item.id,
                    song_id=seg.item.song_id,
                    position=seg.item.position,
                    song_title=base_song_title(seg.item, i),
                    start_time_seconds=seg.start_time_seconds,
                    duration_seconds=seg.duration_seconds,
                    tempo_bpm=seg.item.tempo_bpm,
                )
            )

        title_card_config: TitleCardConfig | None = None
        if self.include_title_card:
            if self.title_card_lines:
                title_lines = tuple(self.title_card_lines)
            else:
                # Dedupe by Song identity, not title text: repeated Items of one
                # Song are one entry, while two distinct Songs that share a
                # title both appear. Fall back to the Item id only when the
                # segment carries no song id.
                song_titles: list[str] = []
                seen_song_ids: set[str] = set()
                for seg in segments:
                    if not seg.item.song_title:
                        continue
                    song_key = str(seg.item.song_id or seg.item.id)
                    if song_key in seen_song_ids:
                        continue
                    seen_song_ids.add(song_key)
                    song_titles.append(seg.item.song_title)
                display_name = self.songset_name or "Worship Set"
                title_lines = (
                    tuple([display_name] + song_titles) if song_titles else (display_name,)
                )

            title_card_config = TitleCardConfig(
                enabled=True,
                duration_seconds=total_duration_seconds,
                lines=title_lines,
                total_duration_seconds=total_duration_seconds,
            )

        rendered_frames = self.encode_video_with_ffmpeg(
            audio_path,
            output_path,
            total_frames,
            total_duration_seconds,
            all_lyrics,
            segment_infos,
            progress_callback,
            title_card_config,
            timeout_check_callback,
            job_id=job_id,
            glue_windows=_to_frame_glue_windows(glue_windows),
            **({
                "first_lyrics_hold_start": first_lyrics_hold_start,
                "outro_start": outro_start,
            } if first_lyrics_hold_start is not None or outro_start is not None else {}),
        )

        tail_seconds = max(0.0, rendered_frames / self.fps - total_duration_seconds)
        logger.info(
            "[%s] generate_video: complete, %d frames encoded "
            "(audio %.1fs, end-fade tail %.1fs)",
            job_id or "unknown",
            rendered_frames,
            total_duration_seconds,
            tail_seconds,
        )

        return VideoExportResult(
            output_path=output_path,
            total_frames=rendered_frames,
            duration_seconds=rendered_frames / self.fps,
            width=self.resolution[0],
            height=self.resolution[1],
            fps=self.fps,
        )

    def encode_video_with_ffmpeg(
        self,
        audio_path: str,
        output_path: str,
        total_frames: int,
        total_duration_seconds: float,
        lyrics: list[GlobalLRCLine],
        segments: list[SegmentInfo],
        progress_callback: ProgressCallback | None = None,
        title_card_config: TitleCardConfig | None = None,
        timeout_check_callback: TimeoutCheckCallback | None = None,
        job_id: str | None = None,
        glue_windows: Sequence[GlueWindowInfo] = (),
        first_lyrics_hold_start: float | None = None,
        outro_start: float | None = None,
    ) -> int:
        width, height = self.resolution

        if self.frame_renderer:
            self.frame_renderer.clear_cache()

        ffmpeg_start_ns = time.monotonic_ns()
        logger.info(
            "[%s] encode_video_with_ffmpeg: starting FFmpeg pipe, %d frames (%.1fs at %dfps)",
            job_id or "unknown",
            total_frames,
            total_duration_seconds,
            self.fps,
        )

        title_card_frame_count = (
            math.ceil(self.title_card_duration_seconds * self.fps)
            if title_card_config and title_card_config.enabled
            else 0
        )

        title_card_bytes: bytes | None = None
        if title_card_config and title_card_frame_count > 0:
            title_card_img = self.frame_renderer.render_title_card(title_card_config)
            title_card_bytes = title_card_img.tobytes()
            title_card_img.close()

        blank_frame = None
        first_hold_end = 0.0
        first_hold_frame = None
        outro_frame = None
        outro_hold_start = outro_start
        if first_lyrics_hold_start is not None and segments:
            blank_frame = self.frame_renderer.render_frame_bytes([], [], 0)
            first = segments[0]
            opening = next(
                (
                    line
                    for line in lyrics
                    if line.item_id == first.id and has_lyric_content(line.text)
                ),
                None,
            )
            first_hold_end = (
                opening.global_time_seconds
                if opening
                else first.start_time_seconds + first.duration_seconds
            )
            first_hold_frame = (
                self.frame_renderer.render_frame_bytes(lyrics, [first], opening.global_time_seconds)
                if opening
                else blank_frame
            )
        if outro_start is not None and segments:
            last = segments[-1]
            closing = next(
                (
                    line
                    for line in reversed(lyrics)
                    if line.item_id == last.id and has_lyric_content(line.text)
                ),
                None,
            )
            if closing:
                outro_hold_start = closing.global_time_seconds
            outro_frame = self.frame_renderer.render_held_lyric(last, closing)

        render_total_ns = 0

        def select_frame(frame_index: int) -> bytes:
            nonlocal render_total_ns
            current_time = frame_index / self.fps
            if title_card_config and frame_index < title_card_frame_count and title_card_bytes:
                return title_card_bytes
            if (
                outro_hold_start is not None
                and current_time >= outro_hold_start
                and outro_frame
            ):
                return outro_frame
            if (
                first_lyrics_hold_start is not None
                and current_time < first_lyrics_hold_start
                and blank_frame
            ):
                return blank_frame
            if current_time < first_hold_end and first_hold_frame:
                return first_hold_frame
            t0 = time.monotonic_ns()
            frame_bytes = self.frame_renderer.render_frame_bytes(
                lyrics, segments, current_time, glue_windows=glue_windows
            )
            render_total_ns += time.monotonic_ns() - t0
            return frame_bytes

        # The background-only frame is what an empty render produces, so the
        # probe tells whether the last audio frame carries any ink worth fading.
        blank_bytes = Image.new("RGB", self.resolution, self.template.background_color).tobytes()
        last_audio_frame = select_frame(max(0, total_frames - 1))
        tail_frames = 0
        if total_frames > title_card_frame_count and last_audio_frame != blank_bytes:
            tail_frames = math.ceil(END_FADE_SECONDS * self.fps)
        render_frames = total_frames + tail_frames

        args = [
            self.ffmpeg_path,
            "-y",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-s",
            f"{width}x{height}",
            "-pix_fmt",
            "rgb24",
            "-r",
            str(self.fps),
            "-i",
            "-",
            "-i",
            audio_path,
            *self.get_video_codec_args(),
            *(
                [
                    "-vf",
                    end_fade_filter(
                        total_frames / self.fps,
                        tail_frames / self.fps,
                        self.template.background_color,
                    ),
                    "-af",
                    f"apad=whole_dur={render_frames / self.fps:.3f}",
                ]
                if tail_frames
                else []
            ),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            output_path,
        ]

        process = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        stderr_tail = bytearray()
        stderr_thread: threading.Thread | None = None
        if process.stderr:

            def _drain_stderr(pipe, tail):
                try:
                    while True:
                        chunk = pipe.read(4096)
                        if not chunk:
                            break
                        tail.extend(chunk)
                        if len(tail) > _STDERR_TAIL_BYTES:
                            del tail[:-_STDERR_TAIL_BYTES]
                except Exception:
                    pass

            stderr_thread = threading.Thread(
                target=_drain_stderr, args=(process.stderr, stderr_tail), daemon=True
            )
            stderr_thread.start()

        frame_count = 0
        write_total_ns = 0

        try:
            while frame_count < render_frames:
                if timeout_check_callback:
                    timeout_check_callback()

                _check_memory_pressure()

                frame_bytes = (
                    last_audio_frame
                    if frame_count >= total_frames
                    else select_frame(frame_count)
                )

                try:
                    t0 = time.monotonic_ns()
                    process.stdin.write(frame_bytes)
                    write_total_ns += time.monotonic_ns() - t0
                except BrokenPipeError:
                    process.stdin.close()
                    if stderr_thread:
                        stderr_thread.join(timeout=5)
                    process.wait()
                    if process.returncode == 0:
                        logger.info(
                            "[%s] FFmpeg completed early (stopped reading at frame %d/%d)",
                            job_id or "unknown",
                            frame_count,
                            total_frames,
                        )
                        ffmpeg_elapsed = (time.monotonic_ns() - ffmpeg_start_ns) / 1e9
                        logger.info(
                            "[%s] FFmpeg process exited with code 0 in %.1fs",
                            job_id or "unknown",
                            ffmpeg_elapsed,
                        )
                        if progress_callback:
                            progress_callback(render_frames, render_frames)
                        return frame_count
                    logger.error(
                        "[%s] FFmpeg pipe broken at frame %d/%d",
                        job_id or "unknown",
                        frame_count,
                        render_frames,
                    )
                    stderr_output = bytes(stderr_tail).decode("utf-8", errors="replace")
                    stderr_info = (
                        f"\nFFmpeg stderr (last 2000 chars): {stderr_output[-2000:]}"
                        if stderr_output
                        else ""
                    )
                    raise RuntimeError(
                        f"FFmpeg process closed prematurely (EPIPE on stdin write).{stderr_info}"
                    )

                frame_count += 1

                if progress_callback and frame_count % self.fps == 0:
                    progress_callback(frame_count, render_frames)

                if frame_count > 0 and frame_count % (self.fps * 5) == 0:
                    elapsed_so_far = time.monotonic_ns() - ffmpeg_start_ns
                    cache_info = ""
                    if self.frame_renderer and self.frame_renderer._cache_enabled:
                        stats = self.frame_renderer.get_cache_stats()
                        hit_rate = stats["hits"] / max(1, stats["hits"] + stats["misses"]) * 100
                        cache_info = (
                            f", cache={stats['entries']}entries/"
                            f"{stats['hits']}hits/{stats['misses']}misses ({hit_rate:.0f}%)"
                        )
                    logger.info(
                        "[%s] Encoding breakdown at frame %d/%d: "
                        "render=%.1fs (%.1f%%), pipe_write=%.1fs (%.1f%%)%s",
                        job_id or "unknown",
                        frame_count,
                        render_frames,
                        render_total_ns / 1e9,
                        render_total_ns / elapsed_so_far * 100,
                        write_total_ns / 1e9,
                        write_total_ns / elapsed_so_far * 100,
                        cache_info,
                    )
                    gc.collect()

            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
        except Exception:
            process.kill()
            if stderr_thread:
                stderr_thread.join(timeout=5)
            process.wait()
            raise
        finally:
            total_elapsed_ns = time.monotonic_ns() - ffmpeg_start_ns
            if self.frame_renderer and self.frame_renderer._cache_enabled:
                stats = self.frame_renderer.get_cache_stats()
                hit_rate = stats["hits"] / max(1, stats["hits"] + stats["misses"]) * 100
                logger.info(
                    "[%s] Frame cache final: %d entries, %d hits, %d misses (%.1f%% hit rate), max=%d",
                    job_id or "unknown",
                    stats["entries"],
                    stats["hits"],
                    stats["misses"],
                    hit_rate,
                    stats["max_entries"],
                )
            if total_elapsed_ns > 0:
                logger.info(
                    "[%s] Encoding breakdown: total=%.1fs, render=%.1fs (%.1f%%), "
                    "pipe_write=%.1fs (%.1f%%), "
                    "other=%.1fs (%.1f%%)",
                    job_id or "unknown",
                    total_elapsed_ns / 1e9,
                    render_total_ns / 1e9,
                    render_total_ns / total_elapsed_ns * 100,
                    write_total_ns / 1e9,
                    write_total_ns / total_elapsed_ns * 100,
                    (total_elapsed_ns - render_total_ns - write_total_ns) / 1e9,
                    (total_elapsed_ns - render_total_ns - write_total_ns) / total_elapsed_ns * 100,
                )
            else:
                logger.info(
                    "[%s] Encoding breakdown: total=0s (too fast to measure)",
                    job_id or "unknown",
                )

        if stderr_thread:
            stderr_thread.join(timeout=5)
        return_code = process.wait()
        ffmpeg_elapsed = (time.monotonic_ns() - ffmpeg_start_ns) / 1e9
        logger.info(
            "[%s] FFmpeg process exited with code %d in %.1fs",
            job_id or "unknown",
            return_code,
            ffmpeg_elapsed,
        )
        stderr_output = bytes(stderr_tail).decode("utf-8", errors="replace")
        if return_code != 0:
            stderr_info = (
                f"\nFFmpeg stderr (last 2000 chars): {stderr_output[-2000:]}"
                if stderr_output
                else ""
            )
            raise RuntimeError(f"FFmpeg exited with code {return_code}.{stderr_info}")

        if progress_callback:
            progress_callback(render_frames, render_frames)

        return render_frames

    def generate_blank_video(
        self,
        audio_path: str,
        output_path: str,
        duration_seconds: float,
        job_id: str | None = None,
    ) -> VideoExportResult:
        width, height = self.resolution
        bg_r, bg_g, bg_b = self.template.background_color
        hex_color = f"#{bg_r:02x}{bg_g:02x}{bg_b:02x}"

        logger.info(
            "[%s] generate_blank_video: %.1fs, %s",
            job_id or "unknown",
            duration_seconds,
            output_path,
        )

        args = [
            self.ffmpeg_path,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={hex_color}:s={width}x{height}:d={duration_seconds}",
            "-i",
            audio_path,
            *self.get_video_codec_args("5000k"),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            output_path,
        ]

        result = subprocess.run(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if result.returncode != 0:
            stderr_output = result.stderr.decode("utf-8", errors="replace")
            stderr_info = (
                f"\nFFmpeg stderr (last 2000 chars): {stderr_output[-2000:]}"
                if stderr_output
                else ""
            )
            raise RuntimeError(f"FFmpeg exited with code {result.returncode}.{stderr_info}")

        return VideoExportResult(
            output_path=output_path,
            total_frames=math.ceil(duration_seconds * self.fps),
            duration_seconds=duration_seconds,
            width=width,
            height=height,
            fps=self.fps,
        )

    def inject_chapters(
        self,
        video_path: str,
        chapters: list[ChapterInfo],
        job_id: str | None = None,
    ) -> bool:
        logger.info(
            "[%s] inject_chapters: %d chapters into %s",
            job_id or "unknown",
            len(chapters),
            video_path,
        )
        try:
            temp_dir = self.asset_fetcher.get_temp_dir()
            chapters_path = str(Path(temp_dir) / f"chapters-{int(time.time() * 1000)}.txt")

            manifest = ChaptersManifest(
                chapters=tuple(
                    Chapter(
                        position=ch.position,
                        song_title=ch.song_title,
                        start_seconds=ch.start_seconds,
                        end_seconds=ch.end_seconds,
                    )
                    for ch in chapters
                ),
                total_duration_seconds=0,
                generated_at="",
            )
            chapters_content = chapters_to_ffmpeg_metadata(manifest)
            Path(chapters_path).write_text(chapters_content, encoding="utf-8")

            output_path = f"{video_path}.chapters.mp4"

            args = [
                self.ffmpeg_path,
                "-y",
                "-i",
                video_path,
                "-i",
                chapters_path,
                "-map_metadata",
                "1",
                "-c",
                "copy",
                output_path,
            ]

            result = subprocess.run(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )

            if result.returncode != 0:
                logger.warning("[%s] inject_chapters: failed", job_id or "unknown")
                return False

            shutil.move(output_path, video_path)

            try:
                Path(chapters_path).unlink()
            except OSError:
                pass

            logger.info("[%s] inject_chapters: complete", job_id or "unknown")
            return True
        except Exception:
            logger.warning("[%s] inject_chapters: failed", job_id or "unknown")
            return False
