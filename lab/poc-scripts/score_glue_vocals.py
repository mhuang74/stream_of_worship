"""Measure the vocal share of every Glue take with the catalog stem separator.

A take passes when the separated vocal stem carries little of the generated
audio's energy. `vocal_energy_share_db` is

    20 * log10(rms(vocals) / (rms(vocals) + rms(instrumental)))

over the generated window only: `fill_start`–`fill_end` of a reference clip, or
the whole file for a raw fill, which is nothing but the generated take. A fully
instrumental take sits far below 0 dB and a sung take near 0 dB. Reference clips
also report `context_share_db`, the same statistic over their recorded context,
because that context is real worship music with real vocals.

The gate is calibrated on the already-rated reference clips: the eight
ElevenLabs fills (rated 4-5) and the sixteen known gibberish fills from the
Modal/RunPod rounds.

Each measurement is cached in `<root>/vocals/<name>.json` and the separated
stems next to it as `<name>.vocals.flac` / `<name>.instrumental.flac`, so a
re-score never repeats GPU work; the take records are never modified. Each
sidecar records the scored clip's SHA-256, so a changed clip re-separates
instead of reusing its old stems.

    set -a && . /opt/sow/.env && set +a
    uv run --project lab/poc-scripts --extra audio_inpaint \\
        python lab/poc-scripts/score_glue_vocals.py --calibrate
    uv run --project lab/poc-scripts --extra audio_inpaint \\
        python lab/poc-scripts/score_glue_vocals.py --run output/simdps-glue/arm-solo
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import numpy as np
import soundfile as sf

import gen_glue_elevenlabs as glue

ROOT = Path(__file__).resolve().parent
SONGSET = "2ZV5SHjAzw7ceJE-nREs2"
CONTROL_DIR = ROOT / "output" / "glue-provider-quality" / SONGSET
RUN_ROOT = ROOT / "output" / "simdps-glue"
LOG = ROOT / "AUDIO_INPAINT_RUNS.md"
STEMS_APP = "sow-stems"
STEMS_CLASS = "StemSeparator"
CONTROL_PROVIDERS = ("elevenlabs", "modal", "runpod")
SECTION = "## SimDPS vocal screen"
ENV_KEYS = tuple(key for key in glue.ENV_KEYS if key.startswith("SOW_"))


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control-dir", type=Path, default=CONTROL_DIR)
    parser.add_argument(
        "--run",
        type=Path,
        action="append",
        default=[],
        help="run directory to score (repeatable); relative paths resolve under --run-root",
    )
    parser.add_argument("--run-root", type=Path, default=RUN_ROOT)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--force", action="store_true", help="ignore cached sidecars")
    parser.add_argument(
        "--calibrate",
        action="store_true",
        help="score the 24 reference clips and write the pass threshold",
    )
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------


def rms(values: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(values, dtype=np.float64))))


#: Floor for a silent stem; `log10(0)` is not a measurement.
SILENCE_DB = -120.0


def share_db(vocals: np.ndarray, instrumental: np.ndarray) -> float:
    vocal, rest = rms(vocals), rms(instrumental)
    if vocal + rest <= 0:
        raise ValueError("the separator returned digital silence")
    if vocal <= 0:
        # A zero vocal stem is the cleanest possible pass, not a division error.
        return SILENCE_DB
    return 20 * math.log10(vocal / (vocal + rest))


def dbfs(values: np.ndarray) -> float:
    """Absolute window level, so a near-silent stem cannot read as a clean pass on its own.

    Level at or below `SILENCE_DB` reports that floor: nothing below it is a measurement.
    """
    level = rms(values)
    if level <= 0:
        return SILENCE_DB
    return max(20 * math.log10(level), SILENCE_DB)


def read_pcm16(path: Path) -> np.ndarray:
    pcm = sf.read(
        path,
        dtype="int16",
        always_2d=True,
        format="RAW",
        subtype="PCM_16",
        samplerate=glue.SR,
        channels=glue.CHANNELS,
    )[0]
    if pcm.shape[1] != glue.CHANNELS:
        raise ValueError(f"{path.name}: expected {glue.CHANNELS}-channel PCM")
    return pcm


def wav_payload(path: Path) -> tuple[bytes, str]:
    """Return upload bytes and a filename the separator can decode."""
    if path.suffix == ".pcm":
        output = BytesIO()
        sf.write(output, read_pcm16(path), glue.SR, format="WAV", subtype="PCM_16")
        return output.getvalue(), path.with_suffix(".wav").name
    return path.read_bytes(), path.name


def decode(bytes_: bytes) -> np.ndarray:
    with sf.SoundFile(BytesIO(bytes_)) as source:
        return source.read(dtype="float32", always_2d=True)


def digest(bytes_: bytes) -> str:
    return hashlib.sha256(bytes_).hexdigest()


# ---------------------------------------------------------------------------
# Separation
# ---------------------------------------------------------------------------


def separator():
    import modal

    return modal.Cls.from_name(STEMS_APP, STEMS_CLASS)()


def sidecar_name(clip: Path) -> str:
    """Keep each junction's measurement apart: `junctions/j1/glues/x-raw.wav` -> `j1-x-raw`."""
    junction = clip.parent.parent.name
    return f"{junction}-{clip.stem}" if re.fullmatch(r"j\d+", junction) else clip.stem


def stem_paths(root: Path, name: str) -> tuple[Path, Path]:
    directory = root / "vocals"
    return directory / f"{name}.vocals.flac", directory / f"{name}.instrumental.flac"


def measure(root: Path, clip: Path, window: tuple[int, int] | None, *, force: bool) -> dict:
    """Separate one clip once, keep the stems, and score the generated window.

    Reference clips carry six seconds of the real recording on each side, and that
    recorded music is what the separator calls vocals, so the whole-clip share of a
    reference clip describes the source material rather than the take. Scoring the
    `fill_start`–`fill_end` window compares generated audio with generated audio.
    The cached stems are reused only for the same clip bytes.
    """
    name = sidecar_name(clip)
    sidecar = root / "vocals" / f"{name}.json"
    vocals_path, instrumental_path = stem_paths(root, name)
    key = list(window) if window else None
    clip_sha = digest(clip.read_bytes())
    cached = json.loads(sidecar.read_text()) if sidecar.is_file() else {}
    same_clip = cached.get("clip_sha256") == clip_sha
    stems_present = vocals_path.is_file() and instrumental_path.is_file()
    if (
        not force
        and same_clip
        and stems_present
        and cached.get("window_frames") == key
        and "vocals_rms_dbfs" in cached
    ):
        return cached
    if force or not same_clip or not stems_present:
        payload, filename = wav_payload(clip)
        result = separator().separate.remote(payload, filename, f"vocals-{name}")
        vocals, instrumental = result.get("vocals"), result.get("instrumental")
        if not vocals or not instrumental:
            raise SystemExit(f"{clip.name}: the separator returned no vocal/instrumental pair")
        vocals_path.parent.mkdir(parents=True, exist_ok=True)
        vocals_path.write_bytes(vocals)
        instrumental_path.write_bytes(instrumental)
    vocals_bytes, instrumental_bytes = vocals_path.read_bytes(), instrumental_path.read_bytes()
    vocals, instrumental = decode(vocals_bytes), decode(instrumental_bytes)
    if window is None:
        scored, context = (vocals, instrumental), None
    else:
        first, last = window
        if not 0 <= first < last <= len(vocals):
            raise ValueError(f"{clip.name}: window {window} lies outside the clip")
        scored = (vocals[first:last], instrumental[first:last])
        context = (
            np.concatenate((vocals[:first], vocals[last:])),
            np.concatenate((instrumental[:first], instrumental[last:])),
        )
    record = {
        "vocal_energy_share_db": round(share_db(*scored), 2),
        "vocal_energy_share_db_whole": round(share_db(vocals, instrumental), 2),
        "window_frames": key,
        "clip_sha256": clip_sha,
        "context_share_db": round(share_db(*context), 2) if context else None,
        "vocals_rms_dbfs": round(dbfs(scored[0]), 2),
        "instrumental_rms_dbfs": round(dbfs(scored[1]), 2),
        "vocal_stem_empty": dbfs(scored[0]) <= SILENCE_DB,
        "vocals_sha256": digest(vocals_bytes),
        "instrumental_sha256": digest(instrumental_bytes),
    }
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text(json.dumps(record, indent=2) + "\n")
    return record


def score(
    root: Path, pairs: list[tuple[Path, tuple[int, int] | None]], *, workers: int, force: bool
) -> dict[str, dict]:
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        records = list(pool.map(lambda pair: measure(root, pair[0], pair[1], force=force), pairs))
    return {sidecar_name(clip): record for (clip, _), record in zip(pairs, records, strict=True)}


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------


def control_pairs(directory: Path, provider: str) -> list[tuple[Path, tuple[int, int] | None]]:
    pairs = []
    for clip in sorted(directory.glob(f"*-{provider}.pcm")):
        attempt = read_json(clip.with_suffix(".json"))
        staged = directory / attempt["clip"] if attempt.get("clip") else clip
        if not staged.is_file():
            raise SystemExit(f"{clip}: the staged clip named by its sidecar is missing")
        window = None
        if "fill_start" in attempt and "fill_end" in attempt:
            window = (attempt["fill_start"], attempt["fill_end"])
        pairs.append((staged, window))
    return pairs


def read_json(path: Path) -> dict:
    return json.loads(path.read_text()) if path.is_file() else {}


def threshold(directory: Path, scores: dict[str, dict]) -> dict:
    elevenlabs = [
        scores[clip.stem]["vocal_energy_share_db"]
        for clip, _ in control_pairs(directory, "elevenlabs")
    ]
    gibberish = [
        scores[clip.stem]["vocal_energy_share_db"]
        for provider in ("modal", "runpod")
        for clip, _ in control_pairs(directory, provider)
    ]
    if not elevenlabs or not gibberish:
        raise SystemExit(f"{directory}: the reference clips are incomplete")
    best_ai, worst_ai = max(elevenlabs), min(gibberish)
    separated = best_ai < worst_ai
    value = round((best_ai + worst_ai) / 2, 2) if separated else round(best_ai, 2)
    return {
        "threshold_db": value,
        "rule": "midpoint" if separated else "worst-control",
        "separated": separated,
        "elevenlabs_range_db": [round(min(elevenlabs), 2), round(best_ai, 2)],
        "gibberish_range_db": [round(worst_ai, 2), round(max(gibberish), 2)],
        "elevenlabs_clips": len(elevenlabs),
        "gibberish_clips": len(gibberish),
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def verdict(record: dict, gate: dict) -> bool:
    return record["vocal_energy_share_db"] <= gate["threshold_db"]


def print_scores(scores: dict[str, dict], gate: dict | None) -> None:
    for name, record in sorted(scores.items()):
        tail = "" if gate is None else f" · {'pass' if verdict(record, gate) else 'FAIL'}"
        if record.get("context_share_db") is not None:
            tail += f" · context {record['context_share_db']:+.2f} dB"
        if record.get("vocals_rms_dbfs") is not None:
            tail += f" · vocals {record['vocals_rms_dbfs']:+.1f} dBFS"
        print(f"  {name}: {record['vocal_energy_share_db']:+.2f} dB{tail}")


def log_section(gate: dict, scores: dict[str, dict]) -> str:
    rows = [
        "| clip | generated window (dB) | recorded context (dB) | vocals (dBFS) | pass |",
        "|---|---|---|---|---|",
    ]
    for name, record in sorted(scores.items()):
        context = record.get("context_share_db")
        vocals = record.get("vocals_rms_dbfs")
        rows.append(
            f"| `{name}` | {record['vocal_energy_share_db']:+.2f} | "
            f"{f'{context:+.2f}' if context is not None else '—'} | "
            f"{f'{vocals:+.1f}' if vocals is not None else '—'} | "
            f"{'yes' if verdict(record, gate) else 'no'} |"
        )
    lines = [
        SECTION,
        "",
        f"`vocal pass: share ≤ {gate['threshold_db']:+.2f} dB` "
        f"({gate['rule']}; ElevenLabs {gate['elevenlabs_range_db'][0]:+.2f} … "
        f"{gate['elevenlabs_range_db'][1]:+.2f} dB, gibberish "
        f"{gate['gibberish_range_db'][0]:+.2f} … {gate['gibberish_range_db'][1]:+.2f} dB"
        + ("" if gate["separated"] else "; the ranges overlap — ranking gate")
        + ").",
        "",
        "Measured by `score_glue_vocals.py`: `sow-stems` separates each clip, and the share is",
        "`20·log10(rms(vocals) / (rms(vocals) + rms(instrumental)))` over the generated window",
        "(`fill_start`–`fill_end` of a reference clip, the whole file for a raw fill). The recorded",
        "context column is the same statistic over the clip's real audio, whose singing is why the",
        "whole-clip share cannot separate the classes. The vocals column is the absolute level of the",
        "vocal stem over the same window: the share is a ratio, so a silent vocal stem passes without",
        "the take carrying any music either.",
        "",
        *rows,
        "",
    ]
    return "\n".join(lines)


def write_log(gate: dict, scores: dict[str, dict]) -> None:
    text = LOG.read_text()
    section = log_section(gate, scores)
    if SECTION in text:
        head, _, tail = text.partition(SECTION)
        rest = tail.split("\n## ", 1)
        # rest[0] is dropped on either branch, so a `###` subsection there would vanish.
        if "\n### " in rest[0]:
            raise SystemExit(f"{LOG}: a `###` heading follows the screen section and would be lost")
        text = head + section + ("\n## " + rest[1] if len(rest) == 2 else "")
    else:
        text = text.rstrip("\n") + "\n\n" + section
    LOG.write_text(text)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run_dirs(roots: Iterable[Path], run_root: Path) -> list[Path]:
    return [root if root.is_absolute() else run_root / root for root in roots]


def raw_fills(run_dir: Path) -> list[Path]:
    if not (run_dir / "index.json").is_file():
        raise SystemExit(f"{run_dir}: no index.json — point --run at a generator run directory")
    return sorted(run_dir.glob("junctions/j*/glues/*-raw.wav"))


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.calibrate and not args.run:
        raise SystemExit("pass --calibrate, --run, or both")
    glue.load_env_file(keys=ENV_KEYS)
    glue.require_env(ENV_KEYS)

    gate = None
    if args.calibrate:
        pairs = [
            pair
            for provider in CONTROL_PROVIDERS
            for pair in control_pairs(args.control_dir, provider)
        ]
        if len(pairs) != 24:
            print(f"warning: {len(pairs)} reference clips in {args.control_dir}", flush=True)
        scores = score(args.control_dir, pairs, workers=args.workers, force=args.force)
        gate = threshold(args.control_dir, scores)
        (args.control_dir / "vocal-threshold.json").write_text(json.dumps(gate, indent=2) + "\n")
        print(f"Reference clips in {args.control_dir}", flush=True)
        print_scores(scores, gate)
        print(
            f"ElevenLabs {gate['elevenlabs_range_db'][0]:+.2f} … "
            f"{gate['elevenlabs_range_db'][1]:+.2f} dB · gibberish "
            f"{gate['gibberish_range_db'][0]:+.2f} … {gate['gibberish_range_db'][1]:+.2f} dB",
            flush=True,
        )
        if not gate["separated"]:
            print(
                "warning: the reference ranges overlap — using the worst-ElevenLabs ranking gate",
                flush=True,
            )
        print(f"vocal pass: share ≤ {gate['threshold_db']:+.2f} dB ({gate['rule']})", flush=True)
        write_log(gate, scores)

    if args.run:
        gate = gate or json.loads((args.control_dir / "vocal-threshold.json").read_text())
        failed = 0
        for run_dir in run_dirs(args.run, args.run_root):
            fills = [(fill, None) for fill in raw_fills(run_dir)]
            print(f"{run_dir} → {len(fills)} raw fills", flush=True)
            scores = score(run_dir, fills, workers=args.workers, force=args.force)
            print_scores(scores, gate)
            failed += sum(not verdict(record, gate) for record in scores.values())
        return 1 if failed else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
