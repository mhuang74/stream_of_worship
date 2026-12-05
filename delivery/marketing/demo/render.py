# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "brotli>=1.2.1",
#     "fonttools>=4.69.1",
#     "numpy>=2.4.6",
#     "pillow>=13.0.0",
# ]
# ///
"""Render the marketing demo for both static landing pages with FFmpeg."""

import argparse
import json
import subprocess
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from motion import HEIGHT, WIDTH, Motion
from music import RATE, compose
from narration import VOICES, narrate, speech, write_vtt

HERE = Path(__file__).resolve().parent
PUBLIC = HERE.parent / "public" / "demo"
FPS = 24
MAX_BYTES = 8_000_000


def mixdown(path, music, voice):
    stereo = music + voice[:, None]
    pcm = (np.clip(stereo, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as audio:
        audio.setparams((2, 2, RATE, 0, "NONE", "not compressed"))
        audio.writeframes(pcm.tobytes())


def encode(motion, locale, destination, audio, duration, draft):
    command = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
        "-i",
        str(audio),
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        "19",
        "-threads",
        "4",
        "-maxrate",
        "920k",
        "-bufsize",
        "1600k",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(destination),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as ffmpeg:
        try:
            for frame in range(round(duration * FPS)):
                ffmpeg.stdin.write(motion.frame(locale, frame / FPS, draft=draft).tobytes())
        finally:
            ffmpeg.stdin.close()
        if ffmpeg.wait():
            raise subprocess.CalledProcessError(ffmpeg.returncode, command)
    size = destination.stat().st_size
    if size > MAX_BYTES:
        raise ValueError(f"{destination.name} exceeds the {MAX_BYTES / 1e6:g} MB limit")
    print(f"{destination.name} {size / 1e6:.2f} MB", flush=True)


def audition(story, voices, cache, env_path, destination):
    from base64 import b64decode

    for locale, voice in voices.items():
        first_scene = story["scenes"][0][locale]["speech"][0]
        take = speech(locale, voice, first_scene, cache / f"{locale}-audition.json", env_path)
        (destination / f"{locale}-audition.mp3").write_bytes(b64decode(take["audio_base64"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, default=Path("/opt/sow/.env"))
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "sow-demo")
    parser.add_argument("--output", type=Path, default=PUBLIC)
    parser.add_argument("--mandarin-voice", default=VOICES["zh-Hant"])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audition", action="store_true")
    mode.add_argument("--draft", action="store_true")
    mode.add_argument("--narration-only", action="store_true")
    args = parser.parse_args()
    destination = args.output.resolve()
    if (args.draft or args.audition or args.narration_only) and (
        destination == PUBLIC or PUBLIC in destination.parents
    ):
        parser.error("Choose a local --output outside public/demo for production intermediates.")
    story = json.loads((HERE / "storyboard.json").read_text(encoding="utf-8"))
    voices = {**VOICES, "zh-Hant": args.mandarin_voice}
    destination.mkdir(parents=True, exist_ok=True)

    if args.audition:
        audition(story, voices, args.cache, args.env, destination)
        return

    def record(locale):
        return narrate(story, locale, voices[locale], args.cache, args.env, args.draft)

    with ThreadPoolExecutor(max_workers=len(voices)) as pool:
        takes = dict(zip(voices, pool.map(record, voices)))
    duration = story["duration"]
    music = compose(duration, story["handoff"])

    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary)
        motion = None if args.narration_only else Motion(story, scratch)
        for locale, (voice, cues) in takes.items():
            audio = scratch / f"{locale}.wav"
            mixdown(audio, music, voice)
            write_vtt(scratch / f"{locale}.vtt", cues)
            if motion:
                encode(motion, locale, scratch / f"{locale}.mp4", audio, duration, args.draft)
                motion.frame(locale, 4.6, draft=args.draft).save(
                    scratch / f"{locale}.webp",
                    quality=91,
                    method=6,
                )
        extensions = ("wav", "vtt") if args.narration_only else ("mp4", "webp", "vtt")
        for locale in voices:
            for extension in extensions:
                name = f"{locale}.{extension}"
                (destination / name).write_bytes((scratch / name).read_bytes())


if __name__ == "__main__":
    main()
