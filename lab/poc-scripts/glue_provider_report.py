"""Build the self-contained listening interface from local comparison state."""

import argparse
import json
from collections import Counter
from pathlib import Path
from string import ascii_uppercase

import numpy as np
import soundfile as sf

from compare_glue_providers import (
    PROVIDERS,
    SAMPLE_RATE,
    SONGSET_ID,
    atomic_write,
    cell_key,
    digest,
    matrix,
    read,
)
from score_glue_vocals import SILENCE_DB

NAMES = {"elevenlabs": "ElevenLabs", "modal": "Modal", "runpod": "RunPod"}
MODAL_L4_RATE = 0.000222
RUNPOD_24GB_RATE = 0.75 / 3600
RUNPOD_IDLE_SECONDS = 10


def timing_and_cost(provider, attempt, duration_ms):
    parts = []
    wall = attempt.get("wall_seconds")
    if wall is not None:
        parts.append(f"{wall:.1f} s observed wall time")
    if provider == "elevenlabs":
        if attempt.get("submission_id"):
            parts.append(f"{duration_ms * 15 / 1000:.0f} credits estimated per compose")
        return ", ".join(parts), None
    response = attempt.get("provider_response") or {}
    output = response.get("output")
    output = output if isinstance(output, dict) else {}
    execution_ms = response.get("executionTime")
    processing = output.get("processing_seconds")
    sampling = output.get("sampling_seconds")
    gpu_name = output.get("gpu")
    if gpu_name:
        parts.append(gpu_name)
    for value, label in (
        (sampling, "sampling"),
        (processing, "processing"),
        (output.get("dispatch_to_processing_seconds"), "dispatch to processing"),
    ):
        parts.append(
            f"{value:.2f} s {label}"
            if type(value) in (float, int)
            else f"{label} timing unavailable"
        )
    if provider == "runpod":
        for key, label in (("delayTime", "queue delay"), ("executionTime", "execution")):
            value = response.get(key)
            if type(value) in (float, int):
                parts.append(f"{value / 1000:.2f} s {label}")
    gpu_model = (gpu_name or "").upper().split()[-1:]
    if provider == "modal":
        rate = MODAL_L4_RATE if gpu_model == ["L4"] else None
    else:
        rate = RUNPOD_24GB_RATE if gpu_model in (["L4"], ["A5000"], ["3090"]) else None
    basis = execution_ms / 1000 if type(execution_ms) in (float, int) else processing
    if rate is None or type(basis) not in (float, int):
        parts.append("GPU cost unavailable")
        return ", ".join(parts), None
    amount = basis * rate
    parts.append(f"${amount:.4f} estimated GPU cost")
    if provider == "runpod":
        parts.append(f"+ ${RUNPOD_IDLE_SECONDS * rate:.4f} if 10 s idle is billed")
    return ", ".join(parts), amount


def blind(cells):
    """Sort by local identity and label the takes A, B, C … so providers stay hidden."""
    if len(cells) > len(ascii_uppercase):
        raise ValueError(f"{len(cells)} takes exceed the {len(ascii_uppercase)} blind letters")
    cells.sort(key=lambda cell: cell.get("alias", cell["id"]))
    for letter, cell in zip(ascii_uppercase[: len(cells)], cells, strict=True):
        cell["letter"] = letter
    return cells


def report_data(root, snapshot):
    rows = []
    counts = {provider: Counter() for provider in PROVIDERS}
    estimates = {provider: [] for provider in PROVIDERS}
    setup = {provider: read(root / f"{provider}-setup.json") for provider in PROVIDERS}
    for location, seed in matrix(snapshot):
        index = location["id"]
        row_id = f"{index}-{seed}"
        cells = []
        for provider in PROVIDERS:
            attempt = read(root / f"{cell_key(location, seed, provider)}.json")
            # Derive the blind order and local identity from a randomly generated
            # run ID. Provider names stay out of the playback filenames.
            alias_id = digest(f"{snapshot['prefix']}/{row_id}/{provider}".encode())[:20]
            status = attempt.get("status", "not started")
            error = attempt.get("error") or setup[provider].get("error")
            if status == "not started" and provider == "runpod" and rows and not error:
                gate = rows[0]["cells"]
                if not any(c["provider"] == "runpod" and c["status"] == "completed" for c in gate):
                    error = "Waiting for a verified first RunPod clip"
            audio = None
            if status == "completed":
                original = root / attempt["clip"]
                if original.is_file():
                    alias = root / f"take-{alias_id}.wav"
                    if not alias.is_file() or not alias.samefile(original):
                        alias.unlink(missing_ok=True)
                        alias.hardlink_to(original)
                    audio = alias.name
                else:
                    status, error = "missing clip", "The local listening WAV is missing"
            timings, cost = timing_and_cost(provider, attempt, location["duration_ms"])
            if cost is not None:
                estimates[provider].append(cost)
            counts[provider][status] += 1
            if attempt.get("submission_id"):
                counts[provider]["submitted"] += 1
            cells.append(
                {
                    "id": alias_id,
                    "provider": provider,
                    "status": status,
                    "error": error,
                    "audio": audio,
                    "timings": timings,
                    "start": attempt["fill_start"] / attempt["sample_rate"] if audio else None,
                    "end": attempt["fill_end"] / attempt["sample_rate"] if audio else None,
                }
            )
        blind(cells)
        rows.append(
            {
                "id": row_id,
                "location": index,
                "label": location["label"],
                "seed": seed,
                "duration": location["duration_ms"] / 1000,
                "cells": cells,
            }
        )
    uploads = Counter(ref["status"] for ref in read(root / "elevenlabs-references.json").values())
    return {
        "id": snapshot["prefix"],
        "name": snapshot["name"],
        "rows": rows,
        "names": NAMES,
        "counts": counts,
        "estimates": estimates,
        "uploads": uploads,
    }


def write_report(root, snapshot):
    if not snapshot:
        raise ValueError("Local songset snapshot is missing")
    data = report_data(root, snapshot)
    # Escape HTML delimiters so titles or provider error text cannot end the script.
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    template = Path(__file__).with_suffix(".html").read_text()
    atomic_write(root / "report.html", template.replace("__REPORT_DATA__", payload).encode())
    completed = sum(values["completed"] for values in data["counts"].values())
    print(f"{completed}/24 clips ready at {root / 'report.html'}", flush=True)


# ---------------------------------------------------------------------------
# SimDPS arm variants next to the rated ElevenLabs reference
# ---------------------------------------------------------------------------

VARIANT_CONTEXT_FRAMES = 6 * SAMPLE_RATE
VARIANT_COLUMNS = {
    "elevenlabs": "ElevenLabs (rated reference)",
    "stem-multi": "SimDPS stem · multi",
    "stem-solo": "SimDPS stem · solo",
    "stem-solo-w02": "SimDPS stem · solo · candidate weight 0.2",
    "stem-search": "SimDPS stem · search",
    "mix-multi": "SimDPS mix · multi",
}
VARIANT_RUNS = {
    "stem-multi": "arm-multi",
    "stem-solo": "arm-solo",
    "stem-solo-w02": "arm-solo-w02",
    "stem-search": "arm-search",
    "mix-multi": "arm-mix-multi",
}
VARIANT_BOUNDARY_RUNS = {
    "stem-multi": "arm-multi-boundary",
    "stem-solo": "arm-solo-boundary",
    "stem-solo-w02": "arm-solo-w02-boundary",
    "stem-search": "arm-search-boundary",
    "mix-multi": "arm-mix-multi-boundary",
}
SUMMARY_KEYS = frozenset({"submitted", "completed", "failed", "unresolved"})
VARIANT_INTRO = (
    f"{len(VARIANT_COLUMNS)} takes at each inter-song junction: the previously rated ElevenLabs "
    f"reference plus {len(VARIANT_COLUMNS) - 1} SimDPS takes generated at the same seeds, 8-beat "
    "fill and 100 steps. The objective line under each take is the separated vocal stem's share "
    "of the take's energy. Intro and outro rows come from a second run per arm "
    "(`--locations boundaries`): two seconds of silence against the recorded entrance, and the "
    "recorded ending against two seconds of silence."
)
VARIANT_NOTES = (
    "The vocal share is 20·log10(rms(vocals) / (rms(vocals) + rms(instrumental))) over the "
    "generated window, measured by `score_glue_vocals.py` with the catalog stem separator. "
    "Lower is better, and the pass threshold was calibrated on the rated reference clips, "
    "scored over their generated window rather than their recorded context.",
    "One arm is the round-2 candidate: `solo` re-run with `--candidate-weight 0.2`, the guidance "
    "share of the searched candidates.",
    "Every arm used the same arranged stems, 8-beat fill, 100 steps and seeds 42001/42002, and "
    "the same montage per row. Only the SimDPS method and the latent search source differ: "
    "`stem` searches the incoming instrumental, `mix` the incoming mix, `solo` runs the "
    "`solo_lowpass` config, and `search` returns the best latent match without diffusion.",
)


def junction_locations(snapshot):
    """Locations this POC generator can produce, in junction order (1-based)."""
    return [
        location
        for location in snapshot["locations"]
        if location["descriptor"].get("target") not in {"intro", "outro"}
    ]


def entry_for(index, location):
    """The run entry for a snapshot location.

    Entries written by the generator carry their location id; older runs only have their
    junction order, which equals the location id for inter-song junctions.
    """
    for position, entry in enumerate(index.get("junctions", []), start=1):
        if entry.get("index", position) == location:
            return entry
    return None


def taken(index, location, seed):
    entry = entry_for(index, location)
    if entry is None:
        return None
    for take in entry["takes"]:
        if take["seed"] == seed:
            return take
    return None


def share_note(sidecar, gate):
    """The objective line under one take, or why there is none.

    A vocal stem at the measurement floor is an empty stem, not a clean fill: the share
    of a near-zero vocal against music would read as the best possible pass.
    """
    if not sidecar.is_file():
        return "vocal share not measured"
    record = json.loads(sidecar.read_text())
    level = record.get("vocals_rms_dbfs")
    if record.get("vocal_stem_empty") or (level is not None and level <= SILENCE_DB):
        return "vocal stem empty (not measured)"
    share = record["vocal_energy_share_db"]
    tail = f" · vocals {level:+.1f} dBFS" if level is not None else ""
    verdict = "" if gate is None else f" · {'pass' if share <= gate else 'FAIL'}"
    return f"vocal share {share:+.2f} dB{verdict}{tail}"


def variant_note(run_dir, take, junction, gate):
    return share_note(run_dir / "vocals" / f"j{junction}-{take['label']}-raw.json", gate)


def reference_note(control_dir, attempt, gate):
    if not attempt.get("clip"):
        return None
    return share_note(control_dir / "vocals" / f"{Path(attempt['clip']).stem}.json", gate)


def reference_cell(root, control_dir, location, seed, alias_id, gate):
    attempt = read(control_dir / f"{cell_key(location, seed, 'elevenlabs')}.json")
    status = attempt.get("status", "not started")
    audio = None
    start = end = None
    if status == "completed" and attempt.get("clip"):
        original = control_dir / attempt["clip"]
        if original.is_file():
            alias = root / f"take-{alias_id}.wav"
            if not alias.is_file() or not alias.samefile(original):
                alias.unlink(missing_ok=True)
                alias.hardlink_to(original)
            audio = alias.name
            start = attempt["fill_start"] / attempt["sample_rate"]
            end = attempt["fill_end"] / attempt["sample_rate"]
        else:
            status = "missing clip"
    return {
        "id": f"{location['id']}-{seed}-elevenlabs",
        "provider": "elevenlabs",
        "status": status,
        "error": attempt.get("error"),
        "audio": audio,
        "start": start,
        "end": end,
        "timings": f"{attempt['wall_seconds']:.1f} s wall" if attempt.get("wall_seconds") else "",
        "note": reference_note(control_dir, attempt, gate),
    }


def arm_cell(root, run_dir, location, seed, provider, junction, alias_id, gate):
    index = read(run_dir / "index.json")
    entry = entry_for(index, junction) if index.get("junctions") else None
    take = taken(index, junction, seed) if entry else None
    base = {
        "id": f"{location['id']}-{seed}-{provider}",
        "provider": provider,
        "audio": None,
        "start": None,
        "end": None,
        "note": None,
    }
    if take is None:
        return {**base, "status": "not generated in this run", "error": None, "timings": ""}
    if take["status"] == "failed" or "full" not in take.get("files", {}):
        return {
            **base,
            "status": "failed",
            "error": take.get("error"),
            "timings": "",
            "note": variant_note(run_dir, take, junction, gate),
        }
    full = run_dir / take["files"]["full"]
    with sf.SoundFile(full) as source:
        total = len(source)
        audio = source.read(dtype="float32", always_2d=True)
    fill = take["target_frames"]
    a_frames = entry.get("a_frames")
    b_frames = entry.get("b_frames")
    if a_frames is None or b_frames is None:
        b_frames = sf.info(run_dir / index["items"][junction]["file"]).frames
        a_frames = total - fill - b_frames
    if a_frames < 0:
        raise ValueError(f"{provider} {take['id']}: the full set is shorter than its parts")
    left = audio[max(0, a_frames - VARIANT_CONTEXT_FRAMES) : a_frames]
    right = audio[a_frames + fill : a_frames + fill + min(b_frames, VARIANT_CONTEXT_FRAMES)]
    clip = root / f"take-{alias_id}.wav"
    sf.write(clip, np.concatenate((left, audio[a_frames : a_frames + fill], right)), SAMPLE_RATE,
             format="WAV", subtype="PCM_16")
    meta = take.get("model") or {}
    timings = " · ".join(
        f"{meta[key]:.2f} s {label}"
        for key, label in (("sampling_seconds", "sampling"), ("processing_seconds", "processing"))
        if key in meta
    )
    return {
        **base,
        "status": take["status"],
        "error": take.get("error"),
        "audio": clip.name,
        "start": len(left) / SAMPLE_RATE,
        "end": (len(left) + fill) / SAMPLE_RATE,
        "timings": f"{take['wall_seconds']:.1f} s wall" + (f" · {timings}" if timings else ""),
        "note": variant_note(run_dir, take, junction, gate),
    }


def variant_data(root, snapshot, runs, control_dir):
    threshold_path = control_dir / "vocal-threshold.json"
    gate = json.loads(threshold_path.read_text())["threshold_db"] if threshold_path.is_file() else None
    columns = list(VARIANT_COLUMNS)
    boundary_runs = {}
    for column in columns:
        run_dir = runs.get(column)
        candidate = (
            run_dir.with_name(VARIANT_BOUNDARY_RUNS[column])
            if run_dir is not None and column in VARIANT_BOUNDARY_RUNS else None
        )
        boundary_runs[column] = (
            candidate if candidate and (candidate / "index.json").is_file() else run_dir
        )
    junctions = {location["id"]: position for position, location in enumerate(
        junction_locations(snapshot), start=1)}
    rows = []
    counts = {column: Counter() for column in columns}
    for location, seed in matrix(snapshot):
        row_id = f"{location['id']}-{seed}"
        cells = []
        for column in columns:
            alias_id = digest(f"{snapshot['prefix']}/{row_id}/{column}".encode())[:20]
            if column == "elevenlabs":
                cell = reference_cell(root, control_dir, location, seed, alias_id, gate)
            else:
                run_dir = runs[column]
                if location["id"] not in junctions:
                    run_dir = boundary_runs[column]
                cell = arm_cell(
                    root, run_dir, location, seed, column, location["id"], alias_id, gate,
                )
            # The blind order has to come from the alias hash, not the column name.
            cell["alias"] = alias_id
            # The summary table speaks submitted/completed/failed; keep the raw take statuses
            # too, but never count one cell twice under a shared key.
            bucket = "failed" if cell["status"] == "failed" else (
                "completed" if cell["audio"] else "unresolved")
            counts[column][bucket] += 1
            if bucket != "unresolved":
                counts[column]["submitted"] += 1
            if cell["status"] not in SUMMARY_KEYS:
                counts[column][cell["status"]] += 1
            cells.append(cell)
        blind(cells)
        rows.append(
            {
                "id": row_id,
                "location": location["id"],
                "label": location["label"],
                "seed": seed,
                "duration": location["duration_ms"] / 1000,
                "cells": cells,
            }
        )
    return {
        "id": root.name,
        "name": snapshot["name"],
        "intro": VARIANT_INTRO,
        "notes": list(VARIANT_NOTES),
        "pricing": [],
        "costs": dict.fromkeys(columns, "—"),
        "rows": rows,
        "names": dict(VARIANT_COLUMNS),
        "counts": counts,
        "estimates": {column: [] for column in columns},
        "uploads": {},
        "threshold_db": gate,
    }


def write_variant_report(root, snapshot, runs, control_dir=None):
    """Write the arm comparison page, leaving the rated comparison directory untouched."""
    if not snapshot:
        raise ValueError("Local songset snapshot is missing")
    control_dir = control_dir or (
        Path(__file__).resolve().parent / "output" / "glue-provider-quality" / SONGSET_ID
    )
    missing = [name for name, path in runs.items() if not (path / "index.json").is_file()]
    if missing:
        raise SystemExit(f"missing arm run(s): {', '.join(missing)}")
    root.mkdir(parents=True, exist_ok=True)
    data = variant_data(root, snapshot, runs, control_dir)
    # Escape HTML delimiters so titles or provider error text cannot end the script.
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    template = Path(__file__).with_suffix(".html").read_text()
    atomic_write(root / "report.html", template.replace("__REPORT_DATA__", payload).encode())
    ready = sum(
        cell["audio"] is not None for row in data["rows"] for cell in row["cells"]
    )
    total = len(data["rows"]) * len(VARIANT_COLUMNS)
    print(f"{ready}/{total} takes ready at {root / 'report.html'}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write the SimDPS arm comparison page.")
    output = Path(__file__).resolve().parent / "output" / "glue-variants" / SONGSET_ID
    parser.add_argument("--output", type=Path, default=output)
    parser.add_argument(
        "--control-dir", type=Path,
        default=Path(__file__).resolve().parent / "output" / "glue-provider-quality" / SONGSET_ID,
    )
    parser.add_argument(
        "--run-root", type=Path,
        default=Path(__file__).resolve().parent / "output" / "simdps-glue",
    )
    parser.add_argument("--run", action="append", default=[], metavar="COLUMN=DIR",
                        help="override a column's run directory, e.g. stem-solo=path")
    args = parser.parse_args(argv)
    snapshot = read(args.control_dir / "snapshot.json")
    runs = {column: args.run_root / name for column, name in VARIANT_RUNS.items()}
    for override in args.run:
        column, _, path = override.partition("=")
        if column not in runs:
            parser.error(f"unknown column {column!r}; choose from {', '.join(runs)}")
        runs[column] = Path(path)
    write_variant_report(args.output, snapshot, runs, control_dir=args.control_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
