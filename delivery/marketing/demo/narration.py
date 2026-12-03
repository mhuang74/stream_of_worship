"""Produce both narration tracks locally and write timestamped captions."""

import base64
import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

from music import RATE

VOICES = {"en": "OZ0L6eISlOejga3XjDFt", "zh-Hant": "fQj4gJSexpu8RDE2Ii5m"}
MODEL = "eleven_multilingual_v2"


def api_key(env_path):
    for line in env_path.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name.strip().removeprefix("export ") == "ELEVENLABS_API_KEY":
            key = value.strip().strip("\"'")
            if key:
                return key
    raise ValueError(f"ELEVENLABS_API_KEY is missing from {env_path}")


def speech(locale, voice, words, cache, env_path):
    settings = {
        "text": words,
        "model_id": MODEL,
        "language_code": locale.split("-")[0],
        "voice_settings": {"stability": 0.56, "similarity_boost": 0.78, "speed": 1.03},
    }
    if cache.is_file():
        result = json.loads(cache.read_text(encoding="utf-8"))
        if result["request"] == settings and result["voice"] == voice:
            return result["speech"]

    secret = api_key(env_path)
    voice_id = urllib.parse.quote(voice, safe="")
    request = urllib.request.Request(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps",
        data=json.dumps(settings).encode(),
        headers={"xi-api-key": secret, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            take = json.load(response)
    except urllib.error.HTTPError as error:
        details = error.read().decode().replace(secret, "[redacted]")
        raise RuntimeError(
            f"{locale} voice {voice} returned HTTP {error.code}. {details}"
        ) from None
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"voice": voice, "request": settings, "speech": take}), encoding="utf-8"
    )
    return take


def format_time(seconds):
    minutes, milliseconds = divmod(round(seconds * 1000), 60_000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{minutes // 60:02d}:{minutes % 60:02d}:{seconds:02d}.{milliseconds:03d}"


def timestamped_lines(take, lines, at, limit, speed, ending):
    alignment = take["alignment"]
    characters = "".join(alignment["characters"])
    starts = alignment["character_start_times_seconds"]
    ends = alignment["character_end_times_seconds"]
    index = 0
    cues = []
    for line in lines:
        first = characters.index(line, index)
        index = first + len(line)
        start = at + starts[first] / speed
        stop = at + ends[index - 1] / speed
        if cues:
            previous_start, previous_stop, previous_line = cues[-1]
            cues[-1] = (previous_start, min(start, previous_stop + 0.16), previous_line)
        cues.append((start, stop, line))
    last_start, last_stop, last_line = cues[-1]
    cues[-1] = (last_start, min(limit, max(ending, last_stop) + 0.19), last_line)
    return cues


def decode_take(take, speed):
    audio = base64.b64decode(take["audio_base64"])
    pcm = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            "pipe:0",
            "-af",
            f"atempo={speed:.5f}",
            "-ar",
            str(RATE),
            "-ac",
            "1",
            "-f",
            "f32le",
            "pipe:1",
        ],
        input=audio,
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(pcm, dtype="<f4")


def narrate(story, locale, voice, cache, env_path, draft):
    narration = np.zeros(round(story["duration"] * RATE))
    cues = []
    separator = " " if locale == "en" else ""
    for scene in story["scenes"]:
        copy = scene[locale]
        if "caption" in copy:
            cues.append((scene["at"], scene["until"], f"[{copy['caption']}]"))
            continue
        if draft:
            # Editorial placeholder timings for the local, unvoiced animation.
            lines = copy["speech"]
            span = (scene["until"] - scene["at"] - 0.8) / len(lines)
            for index, line in enumerate(lines):
                start = scene["at"] + 0.4 + index * span
                cues.append((start, start + span, line))
            continue

        take = speech(
            locale,
            voice,
            separator.join(copy["speech"]),
            cache / f"{locale}-{scene['id']}.json",
            env_path,
        )
        start = scene["at"] + (0.42 if scene["id"] != "close" else 0.56)
        limit = scene["until"] - 0.18
        original = decode_take(take, 1)
        aligned_duration = take["alignment"]["character_end_times_seconds"][-1]
        speed = max(1, max(aligned_duration, len(original) / RATE) / (limit - start))
        if speed > 1.21:
            raise ValueError(f"{locale} {scene['id']} reads too long ({speed:.2f}× required)")
        wav = original if speed == 1 else decode_take(take, speed)
        if len(wav) / RATE > limit - start + 0.08:
            raise ValueError(f"{locale} {scene['id']} exceeds its scene")
        rms = np.sqrt(np.mean(wav**2))
        if not 0.008 < rms < 0.8:
            raise ValueError(f"{locale} {scene['id']} returned unusable audio")
        wav = wav * min(0.103 / rms, 0.54 / np.max(np.abs(wav)))
        offset = round(start * RATE)
        narration[offset : offset + len(wav)] = wav
        cues.extend(
            timestamped_lines(
                take, copy["speech"], start, scene["until"], speed, start + len(wav) / RATE
            )
        )
        print(f"{locale} {scene['id']} voice {len(wav) / RATE:.2f}s at {speed:.2f}×", flush=True)
    return narration, cues


def write_vtt(path: Path, cues):
    blocks = ["WEBVTT"]
    for start, end, line in cues:
        if end <= start:
            raise ValueError(f"Invalid caption timing for {line!r}")
        blocks.append(f"{format_time(start)} --> {format_time(end)}\n{line}")
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
