# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy>=2.4.6", "pillow>=13.0.0"]
# ///
"""Finish the localized marketing cuts from edited browser recordings."""

import argparse
import base64
import json
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np
from PIL import Image

from music import RATE
from narration import VOICES, narrate, speech, write_vtt

HERE = Path(__file__).resolve().parent
PUBLIC = HERE.parent / "public" / "demo"
ENGLISH_VOICE = "49GHemjSs7Dp4fi77m6O"
OPENING = {
    "en": [
        "Start with I Lift My Voice in Worship and Your Salvation.",
        "Then make the set your own.",
    ],
    "zh-Hant": ["先選「我揚聲敬拜」和「祢的救恩」，", "再把它們編成你想帶的樣子。"],
}
CUTS = [0, 12, 22, 31, 41, 52, 62, 66]
MAX_BYTES = 8_000_000


def storyboard():
    story = json.loads((HERE / "storyboard.json").read_text(encoding="utf-8"))
    for scene, start, end in zip(story["scenes"], CUTS, CUTS[1:]):
        scene.update(at=start, until=end)
    for locale, lines in OPENING.items():
        story["scenes"][0][locale]["speech"] = lines
    handoff = story["scenes"][4]
    handoff["en"]["caption"] = (
        "Preview: outgoing bridge → generated transition → incoming pre-chorus"
    )
    handoff["zh-Hant"]["caption"] = "試聽：前一首的橋段 → 生成轉場 → 下一首的預副歌"
    story["duration"] = CUTS[-1]
    return story


def ffmpeg(*arguments, capture_output=False):
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-v", "error", "-y", *map(str, arguments)],
        check=True,
        capture_output=capture_output,
    ).stdout


def audition(story, cache, env_path, output):
    for scene in story["scenes"]:
        name = scene["id"]
        if name not in {"catalog", "transition"}:
            continue
        take = speech(
            "en",
            ENGLISH_VOICE,
            " ".join(scene["en"]["speech"]),
            cache / f"en-{name}.json",
            env_path,
        )
        (output / f"en-{name}.mp3").write_bytes(base64.b64decode(take["audio_base64"]))


def render(story, locale, footage, cache, animation_cache, env_path, output):
    scenes = story["scenes"]
    inputs = [footage / locale / f"{scene['id']}.mp4" for scene in scenes]
    for clip in inputs:
        if not clip.is_file():
            raise FileNotFoundError(clip)
    if locale == "zh-Hant":
        for scene in scenes:
            if scene["id"] == "catalog" or "speech" not in scene[locale]:
                continue
            name = f"{locale}-{scene['id']}.json"
            shutil.copyfile(animation_cache / name, cache / name)
    voice = ENGLISH_VOICE if locale == "en" else VOICES[locale]
    narration, cues = narrate(story, locale, voice, cache, env_path, draft=False)

    preview = scenes[4]
    duration = preview["until"] - preview["at"]
    pcm = ffmpeg(
        "-i",
        inputs[4],
        "-map",
        "0:a:0",
        "-t",
        duration,
        "-ac",
        2,
        "-ar",
        RATE,
        "-f",
        "f32le",
        "pipe:1",
        capture_output=True,
    )
    actual = np.frombuffer(pcm, dtype="<f4").reshape(-1, 2)
    if len(actual) < (duration - 0.1) * RATE or np.max(np.abs(actual)) < 0.01:
        raise ValueError("The handoff needs its synchronized Preview audio.")
    mix = np.repeat(narration[:, None], 2, axis=1)
    offset = round(preview["at"] * RATE)
    mix[offset : offset + len(actual)] = actual

    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        audio = directory / "mix.wav"
        with wave.open(str(audio), "wb") as wav:
            wav.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
            wav.writeframes((np.clip(mix, -1, 1) * 32767).astype("<i2").tobytes())
        video_filters = []
        for index, scene in enumerate(scenes):
            span = scene["until"] - scene["at"]
            video_filters.append(
                f"[{index}:v]scale=1280:720,setsar=1,fps=24,"
                f"tpad=stop_mode=clone:stop_duration={span},trim=duration={span},"
                f"setpts=PTS-STARTPTS[v{index}]"
            )
        tracks = "".join(f"[v{index}]" for index in range(len(scenes)))
        video_filters.append(f"{tracks}concat=n={len(scenes)}:v=1:a=0[video]")
        source_args = [part for clip in inputs for part in ("-i", clip)]
        name = f"webapp-{locale}"
        mp4 = directory / f"{name}.mp4"
        ffmpeg(
            *source_args,
            "-i",
            audio,
            "-filter_complex_threads",
            2,
            "-filter_complex",
            ";".join(video_filters),
            "-map",
            "[video]",
            "-map",
            f"{len(inputs)}:a",
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-crf",
            19,
            "-maxrate",
            "800k",
            "-bufsize",
            "1200k",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            mp4,
        )
        if mp4.stat().st_size >= MAX_BYTES:
            raise ValueError(f"{mp4.name} exceeds the {MAX_BYTES / 1e6:g} MB limit")
        with Image.open(footage / locale / "poster.png") as poster:
            poster.resize((1280, 720), Image.Resampling.LANCZOS).save(
                directory / f"{name}.webp", quality=90, method=6
            )
        write_vtt(directory / f"{name}.vtt", cues)
        for extension in ("mp4", "vtt", "webp"):
            shutil.copyfile(
                directory / f"{name}.{extension}", output / f"{name}.{extension}"
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--locale", choices=("en", "zh-Hant"))
    parser.add_argument("--footage", type=Path)
    parser.add_argument("--env", type=Path, default=Path("/opt/sow/.env"))
    parser.add_argument(
        "--cache", type=Path, default=Path.home() / ".cache/sow-demo/webapp"
    )
    parser.add_argument(
        "--animation-cache", type=Path, default=Path.home() / ".cache/sow-demo"
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--audition", action="store_true")
    args = parser.parse_args()
    story = storyboard()
    args.cache.mkdir(parents=True, exist_ok=True)
    if args.audition:
        if args.output is None or args.output.resolve().is_relative_to(PUBLIC):
            parser.error("Choose an audition output outside public/demo.")
        args.output.mkdir(parents=True, exist_ok=True)
        audition(story, args.cache, args.env, args.output)
    else:
        if args.footage is None or args.locale is None:
            parser.error("--footage and --locale are required for finishing a cut.")
        output = args.output or PUBLIC
        output.mkdir(parents=True, exist_ok=True)
        render(
            story,
            args.locale,
            args.footage,
            args.cache,
            args.animation_cache,
            args.env,
            output,
        )


if __name__ == "__main__":
    main()
