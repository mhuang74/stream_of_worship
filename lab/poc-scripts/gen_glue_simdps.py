"""Insert SimDPS Glue between arranged songs and write an offline listening report."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import cache
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

import numpy as np
import soundfile as sf

import gen_glue_elevenlabs as glue

RENDER_WORKER = Path(__file__).resolve().parents[2] / "delivery" / "render-worker"
sys.path.insert(0, str(RENDER_WORKER / "src"))
try:
    from sow_render_worker.glue_descriptor import (
        BOUNDARY_OUTER_CONTEXT_SECONDS,
        generation_duration_ms,
        milliseconds_to_frames,
    )
    from sow_render_worker.simdps_audio import (
        MODEL_ID,
        PRODUCTION_ARM,
        PRODUCTION_CANDIDATE_WEIGHT,
        UPSTREAM_REVISION,
        latent_window,
        search_candidates,
    )
finally:
    sys.path.pop(0)

DEFAULT_OUT_ROOT = Path(__file__).resolve().parent / "output" / "simdps-glue"
ENV_KEYS = tuple(key for key in glue.ENV_KEYS if key.startswith("SOW_"))
RUNPOD_ENV_KEYS = ("RUNPOD_ENDPOINT_ID", "RUNPOD_API_KEY", "SIMDPS_POC_R2_BUCKET")
RUNPOD_GUIDE_FRAMES = 18 * glue.SR


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--songset", default=glue.DEFAULT_SONGSET)
    parser.add_argument("--junctions", type=glue._ints, help="1-based comma-separated junctions")
    parser.add_argument("--beats", type=glue._ints, default=list(glue.DEFAULT_BEATS))
    parser.add_argument("--takes", type=int, default=1)
    parser.add_argument("--seed-base", type=int, default=0)
    parser.add_argument("--context-seconds", type=float, default=12.0)
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--provider", choices=("modal", "runpod"), default="modal")
    parser.add_argument(
        "--arm", choices=("multi", "solo", "search"), default="multi",
        help="SimDPS method arm: multi, solo (solo_lowpass) or search (no diffusion)",
    )
    parser.add_argument(
        "--locations",
        choices=("junctions", "boundaries", "all"),
        default="junctions",
        help="generate the inter-song junctions, the intro/outro boundaries, or both",
    )
    parser.add_argument(
        "--guide-source", choices=("stem", "mix"), default="stem",
        help="latent search source: the catalog instrumental stem or the incoming mix",
    )
    parser.add_argument(
        "--allow-mix-fallback", action="store_true",
        help="guide from the incoming mix when the instrumental stem is missing",
    )
    parser.add_argument(
        "--candidate-weight", type=float, default=None,
        help="guidance share of the searched candidates (upstream candidates.weight)",
    )
    parser.add_argument(
        "--allow-production-bucket", action="store_true",
        help="stage RunPod inputs under the catalog bucket's glue-simdps-tmp/poc/ prefix",
    )
    parser.add_argument("--production-duration", action="store_true",
                        help="use the 3 s floor and millisecond rounding from production")
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument("--run-name", default="run1")
    parser.add_argument("--force", action="store_true", help="allow reuse of an existing run")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--dry-run-items", type=int, choices=range(2, glue.MAX_SONGS + 1), default=2
    )
    args = parser.parse_args(argv)
    args.beats = list(dict.fromkeys(args.beats))
    if args.allow_production_bucket and args.provider != "runpod":
        parser.error("--allow-production-bucket requires --provider runpod")
    if args.candidate_weight is not None:
        if args.arm == "search":
            parser.error("--candidate-weight does not apply to --arm search")
        if args.provider == "runpod":
            parser.error("--candidate-weight is a Modal-only arm setting")
    if args.provider == "runpod" and args.arm != "multi":
        parser.error(
            "--arm other than multi requires --provider modal; RunPod always runs the "
            f"production {PRODUCTION_ARM} arm"
        )
    if args.provider == "runpod":
        # The image pins the arm, so the recorded provenance is the production one.
        args.arm = PRODUCTION_ARM
        args.candidate_weight = PRODUCTION_CANDIDATE_WEIGHT
    if min(args.beats) < 1 or min(args.steps, args.takes) < 1:
        parser.error("--beats, --steps and --takes must be positive")
    if not math.isfinite(args.context_seconds) or args.context_seconds * glue.SR < 1:
        parser.error("--context-seconds must specify at least one frame")
    if not 0 <= args.seed_base <= 2**64 - args.takes:
        parser.error("all take seeds must fit in an unsigned 64-bit integer")
    if args.provider == "runpod" and (
        args.steps != 100 or args.context_seconds > 12 or args.seed_base + args.takes > 2**63
    ):
        parser.error("Runpod v1 requires 100 steps, at most 12 seconds of context, and int63 seeds")
    if Path(args.run_name).name != args.run_name or args.run_name in {"", "..", "cache"}:
        parser.error("--run-name must be a directory name other than cache")
    return args


def montage_geometry(
    a_frames: int, b_frames: int, context_frames: int, beats: int, bpm: float, *,
    production_duration: bool = False,
) -> tuple[int, int, int]:
    """Return gap start, gap end, and total montage frames, all at 44.1 kHz."""
    left = min(a_frames, context_frames)
    if production_duration:
        fill = milliseconds_to_frames(generation_duration_ms(beats, bpm))
    else:
        fill = glue.seconds_to_samples(beats * 60 / bpm)
    return left, left + fill, left + fill + min(b_frames, context_frames)


def dry_run(args: argparse.Namespace) -> int:
    items = glue.DRY_RUN_ITEMS[: args.dry_run_items]
    selected = (
        glue.junction_indices(len(items), args.junctions)
        if args.locations in {"junctions", "all"} else []
    )
    context_frames = glue.seconds_to_samples(args.context_seconds)
    mode = "production" if args.production_duration else "beat-exact"
    print(f"Dry run · {args.provider} · {mode} duration · Songset {args.songset} · "
          f"{len(items)} simulated songs · {glue.SR} Hz")
    for junction in selected:
        a_ms, _ = items[junction - 1]
        b_ms, bpm = items[junction]
        for beats in args.beats:
            start, end, total = montage_geometry(
                round(a_ms * glue.SR / 1000),
                round(b_ms * glue.SR / 1000),
                context_frames,
                beats,
                bpm, production_duration=args.production_duration,
            )
            print(
                f"j{junction} · {bpm:g} BPM · {beats} beats · "
                f"gap [{start}, {end}) = {end - start:,} frames · "
                f"montage {total:,} frames · incoming arrangement {b_ms / 1000:g} s · "
                f"{args.takes} take(s) · seed {args.seed_base} onward · {args.steps} steps"
            )
    return 0


def arrange_guide(
    item: glue.SongsetItem, out_root: Path, r2, *, cap_frames: int | None = None
) -> np.ndarray | None:
    from botocore.exceptions import ClientError

    key = f"{item.hash_prefix}/stems/instrumental.flac"
    directory = out_root / "cache" / "stems" / item.hash_prefix
    source = directory / "instrumental.flac"
    decoded = directory / "instrumental.wav"
    if not source.is_file():
        if not r2.file_exists(key):
            return None
        try:
            r2.download_file(key, source)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey"}:
                return None
            raise
    if decoded.is_file():
        samples = glue.read_wav(decoded)
    else:
        with TemporaryDirectory(dir=directory) as staging:
            pending = Path(staging) / decoded.name
            samples = glue.decode_audio(source, pending, codec="pcm_s24le")
            pending.replace(decoded)
    if cap_frames is None:
        return glue.arranged_audio(samples, item.steps, f"instrumental guide for {item.title}")
    segments = []
    remaining = cap_frames
    for step in item.steps:
        start = max(0, glue.seconds_to_samples(float(step["startSeconds"])))
        end = min(len(samples), glue.seconds_to_samples(float(step["endSeconds"])))
        if end > start:
            segment = samples[start : min(end, start + remaining)]
            segments.append(segment)
            remaining -= len(segment)
            if not remaining:
                break
    return np.concatenate(segments, axis=0) if segments else samples[:0]


@cache
def modal_inpainter():
    import modal
    from modal_apps.simdps_inpaint_app import APP_NAME

    return modal.Cls.from_name(APP_NAME, "SimDPSInpaint")()


def write_pair_baseline(
    run_dir: Path,
    base: Path,
    junction: int,
    a: np.ndarray,
    b: np.ndarray,
    item: glue.SongsetItem,
    bpm: float,
) -> dict[str, Any]:
    mix, (record,) = glue.mix_songset([a, b], [item], [bpm])
    full = base / "full" / "baseline.flac"
    seam = base / "seams" / "baseline.flac"
    glue.write_flac(run_dir / full, mix)
    glue.write_flac(
        run_dir / seam,
        glue.junction_excerpt(
            mix,
            len(a),
            glue.seconds_to_samples(record["gap_seconds"]),
            glue.seconds_to_samples(record["crossfade_seconds"]),
        ),
    )
    return {
        **record,
        "id": f"j{junction}-baseline",
        "label": glue.baseline_label(record),
        "summary": glue.baseline_summary(record),
        "status": "ok",
        "files": {"full": full.as_posix(), "seam": seam.as_posix()},
    }


def write_take_audio(
    run_dir: Path,
    base: Path,
    name: str,
    data: bytes,
    take: dict[str, Any],
    a: np.ndarray,
    b: np.ndarray,
) -> np.ndarray:
    with sf.SoundFile(BytesIO(data)) as wav:
        if (wav.format, wav.subtype, wav.samplerate, wav.channels, len(wav)) != (
            "WAV",
            "FLOAT",
            glue.SR,
            glue.CHANNELS,
            take["target_frames"],
        ):
            raise ValueError("SimDPS returned audio outside the expected float WAV geometry")
        raw = wav.read(dtype="float32", always_2d=True)
    raw_path = base / "glues" / f"{name}-raw.wav"
    (run_dir / raw_path).parent.mkdir(parents=True, exist_ok=True)
    (run_dir / raw_path).write_bytes(data)
    take["files"]["generation"] = raw_path.as_posix()
    if not np.isfinite(raw).all():
        raise ValueError("model fill contains non-finite samples")

    edge = min(glue.seconds_to_samples(glue.EDGE_SECONDS), max(1, len(raw) // 2))
    staged, stage = glue.stage_edges(raw, a[-edge:], b[:edge])
    fill = glue.apply_fades(staged)
    window = glue.seconds_to_samples(glue.EXCERPT_SECONDS)
    seam = glue.splice(a[-window:], fill, b[:window])
    left, right = min(window, len(a)), min(window, len(a)) + len(fill)
    fade = min(glue.seconds_to_samples(glue.FADE_SECONDS), len(fill) // 2)
    a_joint = glue.joint_metrics(seam, left, fade_after=fade)
    b_joint = glue.joint_metrics(seam, right, fade_before=fade)
    a_joint["applicable"], b_joint["applicable"] = bool(np.any(a)), bool(np.any(b))
    metrics = {
        "glue_rms_db": glue.rms_db(fill),
        "joint": {"a": a_joint, "b": b_joint},
        **stage,
    }
    take["status"], take["reasons"] = glue.evaluate_status(metrics, splice_ok=True)
    take["metrics"] = {key: _finite_values(value) for key, value in metrics.items()}
    take["glue_seconds"] = len(fill) / glue.SR
    def _step(joint: dict[str, Any]) -> str:
        return f"{joint['step_db']:.2f}" if joint["applicable"] else "n/a"

    take["metric_summary"] = (
        f"{len(fill):,} frames · peak {metrics['peak']:.3f} · "
        f"joint level steps {_step(a_joint)} / {_step(b_joint)} dB"
    )
    for kind, directory, samples in (
        ("glue", "glues", fill),
        ("seam", "seams", seam),
        ("full", "full", glue.splice(a, fill, b)),
    ):
        path = base / directory / f"{name}.flac"
        glue.write_flac(run_dir / path, samples)
        take["files"][kind] = path.as_posix()
    return fill


def _finite_values(value: Any) -> Any:
    if isinstance(value, list):
        return [_finite_values(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def take_names(args: argparse.Namespace):
    for beats in args.beats:
        for number in range(1, args.takes + 1):
            suffix = f"-t{number}" if args.takes > 1 else ""
            yield beats, number, f"beats-{beats}{suffix}"


def runpod_inpaint(montage_path, guide, start, end, seed, beats, bpm, search_source,
                   *, allow_production_bucket: bool = False):
    script = Path(__file__).resolve().with_name("runpod_glue_fixture.py")
    with TemporaryDirectory() as tmp:
        guide_path = Path(tmp) / "guide.flac"
        output = Path(tmp) / "fill.wav"
        glue.write_flac(guide_path, guide, subtype="PCM_24")
        command = [
            "uv", "run", "--project", str(RENDER_WORKER), "python", str(script),
            str(montage_path), str(guide_path), str(output), str(start), str(end),
            str(seed), str(beats), str(bpm), search_source,
        ]
        env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
        env.pop("SIMDPS_POC_ALLOW_CATALOG", None)
        if allow_production_bucket:
            env["SIMDPS_POC_ALLOW_CATALOG"] = "1"
        try:
            process = subprocess.run(command, env=env, capture_output=True, text=True, timeout=480)
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                "RunPod fixture timed out. Check the endpoint and staging R2."
            ) from None
        except OSError:
            raise RuntimeError("Could not start the RunPod fixture with uv.") from None
        if process.returncode:
            errors = {
                20: "RunPod fixture configuration is invalid. Check the endpoint and staging R2.",
                21: "Could not stage RunPod inputs. Check write access to the staging R2 bucket.",
                22: "RunPod rejected the request. Check the endpoint ID, API key, and worker setup.",
                23: "RunPod finished without verified audio. Check the worker logs and staging R2.",
                24: "RunPod audio failed verification. Check the worker image and R2 result.",
                25: "RunPod production staging failed. Check the fill and reference audio.",
            }
            raise RuntimeError(errors.get(
                process.returncode, "RunPod fixture failed to start or return a result. "
                "Check the render-worker environment."
            ))
        staged = output.with_suffix(".staged.wav")
        try:
            meta = json.loads(process.stdout)
            if not isinstance(meta, dict):
                raise ValueError("expected a metadata object")
            return (
                output.read_bytes(),
                meta,
                staged.read_bytes() if staged.is_file() else None,
            )
        except (OSError, ValueError):
            raise RuntimeError("Could not read the RunPod fixture output.") from None


def runpod_guide(guide, incoming, start, end, total):
    if not 0 < start < end < total:
        raise ValueError("RunPod requires a fill with context on both sides.")
    window = latent_window(start, end - start, total - end)
    if guide is not None and search_candidates(len(guide), window):
        return "instrumental_stem", guide
    source = incoming[:RUNPOD_GUIDE_FRAMES]
    if not search_candidates(len(source), window):
        raise ValueError("Neither the instrumental stem nor the incoming mix is long enough "
                         "for the SimDPS search window.")
    return "incoming_mix", source


def model_summary(take: dict[str, Any], meta: dict[str, Any]) -> str:
    gpu = meta.get("gpu")
    take["gpu_check"] = (
        "unverified" if not gpu else "pass" if gpu == "NVIDIA L4" else "fail"
    )
    device = gpu or "GPU unverified"
    if take["gpu_check"] == "fail":
        device += " (expected NVIDIA L4)"
    parts = [
        f"seed {take['seed']}",
        f"{take['steps']} steps",
        device,
        f"{take['wall_seconds']:.2f} s wall",
    ]
    for key, label in (
        ("sampling_seconds", "sampling"),
        ("processing_seconds", "processing"),
        ("model_load_seconds", "model load"),
    ):
        if key in meta:
            parts.append(f"{meta[key]:.2f} s {label}")
    source = take["search_source"].replace("_", " ")
    parts.append(f"{source} · {take['guide_frames']:,} guide frames")
    return " · ".join(parts)


def search_guide(args, run_dir, base, entry, item, mix_source, mix_seconds, r2, *, label):
    """Resolve the latent search source for one location.

    Returns the guide array (None when the mix is searched), the bytes to upload, and an
    error message that must fail every take without a model call.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    runpod = args.provider == "runpod"
    guide = None
    guide_error = None
    guide_data = b""
    if args.guide_source == "mix":
        guide_data = mix_source()
        entry["search_source"] = "incoming_mix"
        entry["input_summary"] = f"{label} mix search source {mix_seconds:.2f} s"
        return guide, guide_data, guide_error
    try:
        guide = arrange_guide(
            item, args.out_root, r2, cap_frames=RUNPOD_GUIDE_FRAMES if runpod else None
        )
    except (BotoCoreError, ClientError, OSError, RuntimeError, ValueError) as exc:
        denied = (
            isinstance(exc, ClientError)
            and exc.response.get("Error", {}).get("Code") == "AccessDenied"
        )
        guide_error = (
            "Instrumental stem access denied (AccessDenied). Check catalog R2 permissions."
            if denied
            else "Could not read the instrumental stem. Check catalog R2 and audio decoding."
        )
        entry["error"] = guide_error
        entry["input_summary"] = "instrumental guide unavailable"
        return guide, guide_data, guide_error
    if guide is None and not args.allow_mix_fallback:
        guide_error = (
            f"instrumental stem missing for {item.hash_prefix}; run stems_for_songset.py"
        )
        entry["input_summary"] = "instrumental guide unavailable"
    elif guide is None:
        guide_data = mix_source()
        entry["search_source"] = "incoming_mix"
        entry["input_summary"] = (
            f"{label} mix search source {mix_seconds:.2f} s · instrumental stem missing"
        )
    elif runpod:
        entry["input_summary"] = "RunPod searches up to 18 arranged seconds per take"
    else:
        path = base / "guide.flac"
        glue.write_flac(run_dir / path, guide, subtype="PCM_24")
        guide_data = (run_dir / path).read_bytes()
        entry["search_source"] = "instrumental_stem"
        entry["guide"] = path.as_posix()
        entry["guide_frames"] = len(guide)
        entry["input_summary"] = (
            f"{label} instrumental search source {len(guide) / glue.SR:.2f} s"
        )
    return guide, guide_data, guide_error


def emit_takes(args, run_dir, base, entry, a, b, bpm, guide, guide_data, guide_error,
               mix_source) -> dict[str, np.ndarray]:
    runpod = args.provider == "runpod"
    context = glue.seconds_to_samples(args.context_seconds)
    entry["a_frames"], entry["b_frames"] = len(a), len(b)
    glues: dict[str, np.ndarray] = {}
    for beats, number, name in take_names(args):
        start, end, total = montage_geometry(
            len(a), len(b), context, beats, bpm,
            production_duration=args.production_duration,
        )
        take: dict[str, Any] = {
            "id": f"j{entry['index']}-{name}",
            "label": name,
            "beats": beats,
            "take": number,
            "seed": args.seed_base + number - 1,
            "steps": args.steps,
            "arm": args.arm,
            "candidate_weight": args.candidate_weight,
            "target_frames": end - start,
            "target_seconds": (end - start) / glue.SR,
            "gap_frames": [start, end],
            "montage_frames": total,
            "status": "failed",
            "files": {},
            "metric_summary": f"{end - start:,} requested frames",
        }
        entry["takes"].append(take)
        try:
            if guide_error is not None:
                raise RuntimeError(guide_error)
            if runpod:
                search_source, source = runpod_guide(guide, b, start, end, total)
                guide_frames = len(source)
            else:
                search_source = entry["search_source"]
                guide_frames = len(b) if guide is None else len(guide)
            take.update(search_source=search_source, guide_frames=guide_frames)
            path = base / "montages" / f"beats-{beats}.flac"
            if number == 1:
                silence = np.zeros((end - start, glue.CHANNELS), dtype=np.float32)
                glue.write_flac(run_dir / path, glue.splice(a[-start:], silence, b[: total - end]))
            take["files"]["montage"] = path.as_posix()
            started = perf_counter()
            production_staged = None
            if runpod:
                data, meta, production_staged = runpod_inpaint(
                    run_dir / path, source, start, end, take["seed"], beats, bpm, search_source,
                    allow_production_bucket=args.allow_production_bucket,
                )
                # The image always runs the production arm, whatever --arm requested.
                if (meta.get("arm"), meta.get("candidate_weight")) != (
                    PRODUCTION_ARM, PRODUCTION_CANDIDATE_WEIGHT,
                ):
                    raise RuntimeError(
                        f"Worker reported arm {meta.get('arm')!r} weight "
                        f"{meta.get('candidate_weight')!r}, expected {PRODUCTION_ARM!r} "
                        f"{PRODUCTION_CANDIDATE_WEIGHT}"
                    )
                take.update(arm=meta["arm"], candidate_weight=meta["candidate_weight"])
            else:
                montage = (run_dir / path).read_bytes()
                try:
                    data, meta = modal_inpainter().inpaint.remote(
                        montage, guide_data, (start, end), take["seed"], args.steps,
                        args.arm, args.candidate_weight,
                    )
                except Exception as exc:
                    raise RuntimeError(
                        f"Modal inpaint failed ({type(exc).__name__}). "
                        "Check the Modal profile, deployed app, and app logs."
                    ) from None
                if (meta.get("arm"), meta.get("candidate_weight")) != (
                    args.arm, args.candidate_weight,
                ):
                    raise RuntimeError("SimDPS returned different settings")
            take["model"] = meta
            take["wall_seconds"] = round(perf_counter() - started, 3)
            take["summary"] = model_summary(take, meta)
            fill = write_take_audio(run_dir, base, name, data, take, a, b)
            if production_staged is not None:
                with sf.SoundFile(BytesIO(production_staged)) as wav:
                    if (wav.samplerate, wav.channels, len(wav)) != (
                        glue.SR, glue.CHANNELS, take["target_frames"],
                    ):
                        raise ValueError("RunPod returned invalid production-staged audio geometry")
                    staged_fill = wav.read(dtype="float32", always_2d=True)
                staged_path = base / "glues" / f"{name}-production.wav"
                (run_dir / staged_path).write_bytes(production_staged)
                take["files"]["productionStaged"] = staged_path.as_posix()
                full_path = base / "full" / f"{name}-production.flac"
                glue.write_flac(run_dir / full_path, glue.splice(a, staged_fill, b))
                take["files"]["productionFull"] = full_path.as_posix()
            if take["status"] != "failed":
                glues[name] = fill
        except (OSError, RuntimeError, ValueError) as exc:
            take["status"] = "failed"
            take["error"] = str(exc)
        detail = take.get("error") or ", ".join(take.get("reasons", []))
        print(f"  {take['id']}: {take['status']} {detail}", flush=True)
    return glues


def process_junction(
    args: argparse.Namespace,
    run_dir: Path,
    junction: int,
    a: np.ndarray,
    b: np.ndarray,
    item: glue.SongsetItem,
    bpm: float,
    entry: dict[str, Any],
    r2,
) -> dict[str, np.ndarray]:
    base = Path("junctions") / f"j{junction}"
    entry["baseline"] = write_pair_baseline(run_dir, base, junction, a, b, item, bpm)
    guide, guide_data, guide_error = search_guide(
        args, run_dir, base, entry, item,
        lambda: (run_dir / entry["to"]["file"]).read_bytes(),
        len(b) / glue.SR, r2, label="incoming",
    )
    return emit_takes(
        args, run_dir, base, entry, a, b, bpm, guide, guide_data, guide_error, guide_data
    )


def boundary_specs(args, items, songs, tempos, contexts) -> list[dict[str, Any]]:
    """Intro and outro montages: the descriptor's outer context is silence, the inner side is
    real arranged audio, and the guide comes from the one recording the row touches."""
    if args.locations == "junctions":
        return []
    inner = glue.seconds_to_samples(args.context_seconds)
    outer = glue.seconds_to_samples(BOUNDARY_OUTER_CONTEXT_SECONDS)
    silence = np.zeros((outer, glue.CHANNELS), dtype=np.float32)
    return [
        {
            "target": "intro",
            "location": 0,
            "a": silence,
            "b": songs[0][:inner],
            "item": items[0],
            "bpm": tempos[0],
            "mix": songs[0],
            "from": None,
            "to": contexts[0],
            "label": f"Intro → {contexts[0]['title']}",
        },
        {
            "target": "outro",
            "location": len(items),
            "a": songs[-1][-inner:],
            "b": np.zeros((outer, glue.CHANNELS), dtype=np.float32),
            "item": items[-1],
            "bpm": tempos[-1],
            "mix": songs[-1],
            "from": contexts[-1],
            "to": None,
            "label": f"{contexts[-1]['title']} → Outro",
        },
    ]


def process_boundary(args, run_dir, spec, entry, r2) -> dict[str, np.ndarray]:
    base = Path("junctions") / f"j{spec['location']}"

    def mix_source() -> bytes:
        path = base / "guide-mix.flac"
        glue.write_flac(run_dir / path, spec["mix"], subtype="PCM_24")
        return (run_dir / path).read_bytes()

    guide, guide_data, guide_error = search_guide(
        args, run_dir, base, entry, spec["item"], mix_source, len(spec["mix"]) / glue.SR, r2,
        label="outgoing" if spec["target"] == "outro" else "incoming",
    )
    return emit_takes(
        args, run_dir, base, entry, spec["a"], spec["b"], spec["bpm"], guide, guide_data,
        guide_error, guide_data,
    )


def build_full_set(
    args: argparse.Namespace,
    run_dir: Path,
    songs: list[np.ndarray],
    fills: dict[int, dict[str, np.ndarray]],
    full_set: dict[str, Any],
) -> None:
    if len(fills) != len(songs) - 1:
        full_set["skipped"] = "subset selected (--junctions/--locations); no full set"
        return
    for beats, number, name in take_names(args):
        missing = [f"j{i}" for i, takes in fills.items() if name not in takes]
        entry: dict[str, Any] = {
            "id": f"full-set-{name}",
            "label": f"full set — {name}",
            "beats": beats,
            "take": number,
            "status": "unavailable",
            "files": {},
        }
        if missing:
            entry["error"] = f"{name} unavailable at {', '.join(missing)}"
        else:
            path = Path("full-set") / f"{name}.flac"
            assembled = glue.assemble_set(songs, [takes[name] for takes in fills.values()])
            glue.write_flac(run_dir / path, assembled)
            entry.update(
                status="ok", seconds=len(assembled) / glue.SR, files={"full": path.as_posix()}
            )
        full_set["takes"].append(entry)


def load_configuration(provider: str, allow_production_bucket: bool = False) -> None:
    if provider == "runpod":
        # Catalog staging reuses SOW_R2_BUCKET, so the scratch bucket is not required.
        keys = ENV_KEYS + (RUNPOD_ENV_KEYS[:2] if allow_production_bucket else RUNPOD_ENV_KEYS)
    else:
        keys = ENV_KEYS
    glue.load_env_file(keys=keys)
    glue.require_env(keys)
    if provider == "runpod":
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", os.environ["RUNPOD_ENDPOINT_ID"]):
            raise SystemExit("RUNPOD_ENDPOINT_ID must be a RunPod endpoint ID.")
        if not os.environ["RUNPOD_API_KEY"].strip():
            raise SystemExit("RUNPOD_API_KEY must be set to the test endpoint API key.")
        if allow_production_bucket:
            return
        scratch = os.environ["SIMDPS_POC_R2_BUCKET"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", scratch):
            raise SystemExit("SIMDPS_POC_R2_BUCKET must be a valid R2 bucket name.")
        if scratch == os.environ["SOW_R2_BUCKET"].strip().lower():
            raise SystemExit("SIMDPS_POC_R2_BUCKET must differ from the SOW_R2_BUCKET catalog.")


def execute_run(args: argparse.Namespace) -> int:
    load_configuration(args.provider, args.allow_production_bucket)

    import psycopg
    from botocore.exceptions import BotoCoreError, ClientError
    from stream_of_worship.admin.services.r2 import R2Client

    run_dir = args.out_root / args.run_name
    glue._prepare_run_dir(run_dir, args.force)
    try:
        r2 = R2Client(
            bucket=os.environ["SOW_R2_BUCKET"], endpoint_url=os.environ["SOW_R2_ENDPOINT_URL"]
        )
    except (BotoCoreError, ClientError, ValueError, RuntimeError):
        raise SystemExit("Could not configure catalog R2. Check the SOW_R2 settings.") from None
    print(f"Songset {args.songset} → {run_dir}", flush=True)
    try:
        with psycopg.connect(os.environ["SOW_DATABASE_URL"]) as conn:
            items, recordings = glue.fetch_songset(conn, args.songset)
    except psycopg.Error:
        raise SystemExit("Could not read the songset from Postgres. Check SOW_DATABASE_URL.") from None
    selected = (
        glue.junction_indices(len(items), args.junctions)
        if args.locations in {"junctions", "all"} else []
    )

    songs, tempos, contexts = [], [], []
    for position, item in enumerate(items, start=1):
        rec = recordings[item.hash_prefix]
        if position > 1 and (
            not rec.tempo_bpm or not math.isfinite(rec.tempo_bpm) or rec.tempo_bpm < 0
        ):
            raise ValueError(f"recording {item.hash_prefix} has no usable tempo")
        try:
            source = glue.ensure_source_audio(item.hash_prefix, args.out_root, lambda: r2)
        except (BotoCoreError, ClientError, OSError, RuntimeError, ValueError):
            raise SystemExit(
                f"Could not load catalog audio for song {position}. Check R2 access and FFmpeg."
            ) from None
        arranged = glue.arranged_audio(source, item.steps, f"item {position} ({item.title})")
        path = Path("context") / f"song-{position:02d}-{item.hash_prefix[:8]}.flac"
        glue.write_flac(run_dir / path, arranged)
        songs.append(arranged)
        tempos.append(rec.tempo_bpm)
        contexts.append(
            {
                "position": item.position,
                "song_id": item.song_id,
                "title": item.title,
                "hash_prefix": item.hash_prefix,
                "tempo_bpm": rec.tempo_bpm,
                "steps": len(item.steps),
                "key": " ".join(part for part in (rec.musical_key, rec.musical_mode) if part),
                "arranged_seconds": len(arranged) / glue.SR,
                "file": path.as_posix(),
            }
        )

    baseline_path = "full-set/baseline.flac"
    baseline, records = glue.mix_songset(songs, items[1:], tempos[1:])
    glue.write_flac(run_dir / baseline_path, baseline)
    full_set = {
        "baseline": {
            "id": "full-set-baseline",
            "label": "full set — baseline (production gaps/crossfades)",
            "status": "ok",
            "seconds": len(baseline) / glue.SR,
            "files": {"full": baseline_path},
        },
        "takes": [],
    }
    duration_mode = "production" if args.production_duration else "beat-exact"
    index = {
        "version": 1,
        "run": args.run_name,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "songset_id": args.songset,
        "review": "simdps-glue",
        "provider": args.provider,
        "arm": args.arm,
        "candidate_weight": args.candidate_weight,
        "guide_source": args.guide_source,
        "duration_mode": duration_mode,
        "report_title": "SimDPS Glue POC",
        "report_heading": f"SimDPS Glue · {args.arm} arm",
        "report_summary": (
            f"SimDPS {args.arm} · {'RunPod' if args.provider == 'runpod' else 'Modal'} · "
            f"{duration_mode} duration · {args.context_seconds:g} s context per side · "
            f"{args.steps} steps · "
            f"{args.guide_source} guide"
            + (
                f" · candidate weight {args.candidate_weight:g}"
                if args.candidate_weight is not None
                else ""
            )
            + " · Listen to the raw fill and mark vocals heard if you hear singing."
        ),
        "model_id": MODEL_ID,
        "upstream_revision": UPSTREAM_REVISION,
        "sample_rate": glue.SR,
        "beats": args.beats,
        "context_seconds": args.context_seconds,
        "steps": args.steps,
        "items": contexts,
        "junctions": [],
        "full_set": full_set,
    }
    del baseline
    fills = {}
    for junction in selected:
        entry = {
            "id": f"j{junction}",
            "index": junction,
            "from": contexts[junction - 1],
            "to": contexts[junction],
            "tempo_bpm": tempos[junction],
            "beat_seconds": glue.beat_seconds(tempos[junction]),
            "takes": [],
        }
        index["junctions"].append(entry)
        print(f"  j{junction}: {entry['from']['title']} → {entry['to']['title']}", flush=True)
        fills[junction] = process_junction(
            args,
            run_dir,
            junction,
            songs[junction - 1],
            songs[junction],
            items[junction],
            tempos[junction],
            entry,
            r2,
        )
    for spec in boundary_specs(args, items, songs, tempos, contexts):
        entry: dict[str, Any] = {
            "id": f"j{spec['location']}",
            "index": spec["location"],
            "target": spec["target"],
            "label": spec["label"],
            "from": spec["from"],
            "to": spec["to"],
            "tempo_bpm": spec["bpm"],
            "beat_seconds": glue.beat_seconds(spec["bpm"]),
            "takes": [],
        }
        index["junctions"].append(entry)
        print(f"  j{spec['location']}: {spec['label']} ({spec['target']})", flush=True)
        fills[spec["location"]] = process_boundary(args, run_dir, spec, entry, r2)
    full_set["baseline"]["junctions"] = records
    build_full_set(args, run_dir, songs, fills, full_set)
    glue._write_index(run_dir, index)
    report = run_dir / "report.html"
    report.write_text(glue.report_html(index), encoding="utf-8")
    print(f"Listening report {report}", flush=True)
    failed = any(take["status"] == "failed" for j in index["junctions"] for take in j["takes"])
    return 2 if failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    return dry_run(args) if args.dry_run else execute_run(args)


if __name__ == "__main__":
    raise SystemExit(main())
