"""End-to-end proof: a lyrics video ends blank after a five-second fade."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from sow_render_worker.audio_engine import AudioClipInfo, AudioSegmentInfo, SongsetItem
from sow_render_worker.video_engine import END_FADE_SECONDS, VideoEngine

FFMPEG_BIN = shutil.which("ffmpeg")
FFPROBE_BIN = shutil.which("ffprobe")

pytestmark = pytest.mark.skipif(
    FFMPEG_BIN is None or FFPROBE_BIN is None,
    reason="ffmpeg/ffprobe are required for the real render fixture",
)

BACKGROUND = (16, 24, 39)  # midnight
AUDIO_SECONDS = 6.0


class _Fetcher:
    """6 s tone whose only lyric lands near the end, so the final frame still carries ink.

    A lyric in the last second cannot have faded by itself: the renderer's own
    fade needs 1.3 x its estimated display time plus 7 s.
    """

    LRC = "[00:05.00]最後一句"

    def __init__(self, audio_path: Path) -> None:
        self.audio_path = str(audio_path)

    def download_audio(self, hash_prefix: str) -> str:
        return self.audio_path

    def download_lrc(self, hash_prefix: str) -> str:
        return self.LRC

    def get_temp_dir(self) -> Path:
        return Path(self.audio_path).parent


def _segment(path: Path) -> AudioSegmentInfo:
    # The measured duration, not the nominal 6 s: LAME pads the MP3 slightly, and
    # ceil(duration * fps) can then land the last frame exactly on the nominal end,
    # where no segment is active and the frame would be background-only.
    duration = _probe(path)
    item = SongsetItem(
        id="item-1",
        songset_id="ss-1",
        song_id="song-1",
        song_title="Test Song",
        recording_hash_prefix="abc123",
        position=0,
        gap_beats=2.0,
        tempo_bpm=120.0,
    )
    return AudioSegmentInfo(
        item=item,
        audio_path=str(path),
        start_time_seconds=0.0,
        duration_seconds=duration,
        gap_before_seconds=0.0,
        clips=(
            AudioClipInfo(
                audio_path=str(path),
                source_start_seconds=0.0,
                source_end_seconds=duration,
                start_time_seconds=0.0,
            ),
        ),
    )


def _probe(path: Path, stream: str | None = None) -> float:
    args = [FFPROBE_BIN, "-v", "error", "-show_entries", "format=duration"]
    if stream:
        args += ["-select_streams", stream, "-show_entries", "stream=duration"]
    args += ["-of", "json", str(path)]
    probe = subprocess.run(args, check=True, capture_output=True)
    payload = json.loads(probe.stdout)
    if stream:
        return float(payload["streams"][0]["duration"])
    return float(payload["format"]["duration"])


def _grab_frame(
    video: Path, out: Path, *, seconds: float | None = None, sseof: float | None = None
) -> Path:
    args = [FFMPEG_BIN, "-y", "-v", "error"]
    if sseof is not None:
        args += ["-sseof", str(-sseof)]
    else:
        args += ["-ss", str(seconds)]
    args += ["-i", str(video), "-frames:v", "1", str(out)]
    subprocess.run(args, check=True)
    return out


def _sampled_pixels(png: Path) -> list[tuple[int, int]]:
    from PIL import Image

    with Image.open(png) as img:
        rgb = img.convert("RGB")
        width, height = rgb.size
        return [
            rgb.getpixel((x, y))
            for x in range(0, width, width // 16)
            for y in range(0, height, height // 9)
        ]


def test_lyrics_video_ends_blank_after_the_fade(tmp_path: Path):
    tone = tmp_path / "tone.mp3"
    subprocess.run(
        [
            FFMPEG_BIN, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"sine=frequency=330:duration={AUDIO_SECONDS}:sample_rate=44100",
            "-c:a", "libmp3lame", "-b:a", "192k", str(tone),
        ],
        check=True,
    )

    engine = VideoEngine(
        _Fetcher(tone),
        resolution="720p",
        include_title_card=False,
        template="midnight",
        fps=12,
    )
    video_path = tmp_path / "out.mp4"
    engine.generate_video(str(tone), [_segment(tone)], str(video_path), job_id="e2e-end-fade")

    assert video_path.exists()
    audio_seconds = _probe(tone)
    expected = audio_seconds + END_FADE_SECONDS
    assert _probe(video_path) == pytest.approx(expected, abs=0.25)
    # apad keeps the audio stream the same length as the video, so no player
    # stops at audio EOF while the fade is still running.
    assert _probe(video_path, "v:0") == pytest.approx(_probe(video_path, "a:0"), abs=0.25)

    # The last visible frame is the template background: fully faded.
    last_png = _grab_frame(video_path, tmp_path / "last.png", sseof=0.2)
    for pixel in _sampled_pixels(last_png):
        for got, want in zip(pixel, BACKGROUND):
            assert abs(got - want) <= 10, (pixel, want)

    # Mid-audio the lyric is still on screen, so the fade is an ending, not a blank video.
    mid_png = _grab_frame(video_path, tmp_path / "mid.png", seconds=5.5)
    assert any(
        any(abs(got - want) > 10 for got, want in zip(pixel, BACKGROUND))
        for pixel in _sampled_pixels(mid_png)
    )

    # Just after the audio ends the frame is still the held last screen, so the
    # tail is appended footage rather than a cut to background.
    fade_start_png = _grab_frame(
        video_path, tmp_path / "fade-start.png", seconds=audio_seconds + 0.4
    )
    assert any(
        any(abs(got - want) > 10 for got, want in zip(pixel, BACKGROUND))
        for pixel in _sampled_pixels(fade_start_png)
    )
