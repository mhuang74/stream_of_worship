"""Acceptance tests: the end fade and its appended tail."""

from __future__ import annotations

import math
from unittest.mock import MagicMock, patch

from PIL import Image

from sow_render_worker.frame_renderer import SegmentInfo
from sow_render_worker.lrc_parser import GlobalLRCLine
from sow_render_worker.video_engine import END_FADE_SECONDS, VideoEngine, end_fade_filter


class _Fetcher:
    def download_lrc(self, hash_prefix: str) -> str | None:
        return None

    def get_temp_dir(self):
        import tempfile
        from pathlib import Path

        return Path(tempfile.gettempdir())


def _fake_process() -> MagicMock:
    process = MagicMock()
    process.stdin = MagicMock()
    process.stdin.write = MagicMock()
    process.wait.return_value = 0
    process.returncode = 0
    process.stderr = MagicMock()
    process.stderr.read.return_value = b""
    return process


def _lyrics() -> list[GlobalLRCLine]:
    return [
        GlobalLRCLine(
            text="最後一句", local_time_seconds=1.0, global_time_seconds=1.0, item_id="1"
        )
    ]


def _segments(duration: float = 6.0) -> list[SegmentInfo]:
    return [
        SegmentInfo(
            id="1",
            song_id="s1",
            position=0,
            song_title="Song",
            start_time_seconds=0.0,
            duration_seconds=duration,
        )
    ]


class TestEndFadeFilter:
    def test_end_fade_filter(self):
        assert (
            end_fade_filter(180.0, 5.0, (16, 24, 39))
            == "fade=t=out:st=180.000:d=5.000:color=0x101827"
        )

    def test_end_fade_filter_uses_cream_on_daylight(self):
        assert end_fade_filter(12.0, 5.0, (245, 240, 230)).endswith("color=0xf5f0e6")


class TestEncodeTail:
    def test_encode_args_append_fade_and_audio_pad(self, tmp_path):
        engine = VideoEngine(_Fetcher(), fps=24)
        total_frames = 5 * 24

        with patch("sow_render_worker.video_engine.subprocess.Popen") as mock_popen:
            mock_popen.return_value = _fake_process()
            rendered = engine.encode_video_with_ffmpeg(
                "/tmp/audio.mp3",
                str(tmp_path / "video.mp4"),
                total_frames=total_frames,
                total_duration_seconds=total_frames / 24,
                lyrics=_lyrics(),
                segments=_segments(),
            )

        args = mock_popen.call_args[0][0]
        tail = math.ceil(END_FADE_SECONDS * 24)
        assert args[args.index("-vf") + 1] == end_fade_filter(
            total_frames / 24, tail / 24, engine.template.background_color
        )
        assert args[args.index("-af") + 1] == f"apad=whole_dur={(total_frames + tail) / 24:.3f}"
        assert "-shortest" in args
        assert mock_popen.return_value.stdin.write.call_count == total_frames + tail
        assert rendered == total_frames + tail

    def test_no_tail_when_the_last_frame_is_plain_background(self, tmp_path):
        engine = VideoEngine(_Fetcher(), fps=24)

        with patch("sow_render_worker.video_engine.subprocess.Popen") as mock_popen:
            mock_popen.return_value = _fake_process()
            rendered = engine.encode_video_with_ffmpeg(
                "/tmp/audio.mp3",
                str(tmp_path / "video.mp4"),
                total_frames=48,
                total_duration_seconds=2.0,
                lyrics=[],
                segments=[],
            )

        args = mock_popen.call_args[0][0]
        assert "-vf" not in args
        assert "-af" not in args
        assert rendered == 48
        assert mock_popen.return_value.stdin.write.call_count == 48

    def test_no_tail_when_video_ends_inside_its_title_card(self, tmp_path):
        from sow_render_worker.frame_renderer import TitleCardConfig

        engine = VideoEngine(_Fetcher(), fps=24, title_card_duration_seconds=5.0)
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Set", "Song"),
            total_duration_seconds=2.0,
        )

        with patch("sow_render_worker.video_engine.subprocess.Popen") as mock_popen:
            mock_popen.return_value = _fake_process()
            rendered = engine.encode_video_with_ffmpeg(
                "/tmp/audio.mp3",
                str(tmp_path / "video.mp4"),
                total_frames=24,
                total_duration_seconds=1.0,
                lyrics=[],
                segments=[],
                title_card_config=config,
            )

        args = mock_popen.call_args[0][0]
        assert "-vf" not in args
        assert rendered == 24

    def test_tail_frames_hold_the_last_audio_frame(self, tmp_path):
        engine = VideoEngine(_Fetcher(), fps=24)
        last = Image.new("RGB", (1920, 1080), (1, 2, 3)).tobytes()
        seen: list[bytes] = []

        def record(_stream_bytes):
            seen.append(_stream_bytes)

        process = _fake_process()
        process.stdin.write.side_effect = record

        with patch("sow_render_worker.video_engine.subprocess.Popen") as mock_popen:
            mock_popen.return_value = process
            engine.encode_video_with_ffmpeg(
                "/tmp/audio.mp3",
                str(tmp_path / "video.mp4"),
                total_frames=24,
                total_duration_seconds=1.0,
                lyrics=_lyrics(),
                segments=_segments(),
            )

        tail = math.ceil(END_FADE_SECONDS * 24)
        assert len(seen) == 24 + tail
        assert seen[-1] == seen[23]
