"""Build the self-contained listening interface from local comparison state."""

import json
from collections import Counter
from pathlib import Path

from compare_glue_providers import PROVIDERS, atomic_write, cell_key, digest, matrix, read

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
        cells.sort(key=lambda cell: cell["id"])
        for letter, cell in zip("ABC", cells, strict=True):
            cell["letter"] = letter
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
