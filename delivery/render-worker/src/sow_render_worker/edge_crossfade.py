"""Version 1 Generated Transition edge treatment, shared with web audition."""

from __future__ import annotations

import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass(frozen=True)
class EdgePlan:
    left_seconds: float
    right_seconds: float
    overlap_seconds: float


def plan_edge(milliseconds: int | None, left: float, right: float) -> EdgePlan | None:
    if milliseconds is None or min(left, right) <= 0:
        return None
    overlap = milliseconds / 1000
    return EdgePlan(
        min(0.75, left), min(0.75, right), overlap if min(left, right) + 1e-9 >= overlap else 0
    )


def mix_edge(
    left: np.ndarray,
    right: np.ndarray,
    rate: int,
    overlap: int,
    left_width: int | None = None,
    right_width: int | None = None,
) -> np.ndarray:
    """Mix a stereo tail and head into one bounded replacement patch."""
    measure = int(0.2 * rate + 0.5)
    a = np.mean(np.square(left[-measure:], dtype=np.float64))
    b = np.mean(np.square(right[:measure], dtype=np.float64))
    left = (left[-left_width:] if left_width is not None else left).copy()
    right = right[:right_width].copy()
    if min(a, b) >= 1e-5:
        db = float(np.clip(5 * np.log10(b / a), -6, 6))
        if len(left) > 1:
            left *= np.power(10, np.linspace(0, db, len(left)) / 20)[:, None]
        if len(right) > 1:
            right *= np.power(10, np.linspace(-db, 0, len(right)) / 20)[:, None]
    if overlap:
        theta = np.linspace(0, np.pi / 2, overlap)[:, None]
        summed = left[-overlap:] * np.cos(theta)
        summed = summed.astype(np.float32)
        summed += right[:overlap] * np.sin(theta)
        patch = np.concatenate((left[:-overlap], summed, right[overlap:]))
    else:
        ramp = min(len(left), len(right), int(0.01 * rate + 0.5))
        if ramp > 1:
            gain = np.linspace(0, 1, ramp)[:, None]
            left[-ramp:] *= gain[::-1]
            right[:ramp] *= gain
        patch = np.concatenate((left, right))
    patch *= (0.99 / np.maximum(0.99, np.max(np.abs(patch), axis=1)))[:, None]
    return patch


def frames(seconds: float, rate: int) -> int:
    return int(seconds * rate + 0.5)


def read_window(path: str, start: int, count: int, rate: int) -> np.ndarray:
    # Seek to a whole second with preroll for compressed Recordings, then trim
    # at the mix sample rate. Only the requested stereo PCM window leaves FFmpeg.
    seek_seconds = max(0, start // rate - 1)
    offset = start - seek_seconds * rate
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            str(seek_seconds),
            "-i",
            path,
            "-af",
            f"aresample={rate},aformat=channel_layouts=stereo,"
            f"atrim=start_sample={offset}:end_sample={offset + count},asetpts=PTS-STARTPTS",
            "-t",
            str(count / rate),
            "-f",
            "f32le",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    pcm = np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)
    return np.pad(pcm, ((0, count - len(pcm)), (0, 0))) if len(pcm) < count else pcm


def write_patch(path: Path, samples: np.ndarray, rate: int) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(4)
        wav.setframerate(rate)
        wav.writeframes((samples.astype(np.float64) * 2147483647).astype("<i4").tobytes())
