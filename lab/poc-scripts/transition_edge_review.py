"""Render a lossless listening review from the prepared Generated Transition inputs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from prepare_transition_edge_review import (
    BEATS,
    CONTEXT_SECONDS,
    LOCATION_IDS,
    ROOT,
    SR,
    atomic_bytes,
    audio_bytes,
    elevenlabs_fill,
    read_json,
    read_reference,
    sha,
    validate_simdps,
    write_json,
)

RAMP_MS = 10
SNAP_MS = 20
RMS_MS = 200
GAIN_TAPER_MS = 750
MIN_RMS_DBFS = -50
MAX_GAIN_DB = 6
PEAK_LIMIT = 0.99
PROVIDERS = {"elevenlabs": "ElevenLabs", "simdps": "SimDPS"}
EDGE_LABELS = ("Recording → Generated Transition", "Generated Transition → Recording")
PARTS = ("outgoingRecording", "generatedTransition", "incomingRecording")

RAMP = {"rampMs": RAMP_MS, "rampCurve": "linear", "rampGate": "recordingAvailable"}
GAIN = {
    "rmsWindowMs": RMS_MS,
    "rmsChannels": "stereo",
    "minRmsDbfs": MIN_RMS_DBFS,
    "maxGainDbPerSide": MAX_GAIN_DB,
    "gainTaperMs": GAIN_TAPER_MS,
    "gainTaper": "linearDb",
}
METHODS = {
    "control": ("Untreated control", {}),
    "ramp": ("10 ms gated linear ramps", RAMP),
    "zero-snap": (
        "Zero-crossing snap",
        {"zeroCrossingSearchMs": SNAP_MS, "zeroCrossingSignal": "stereoMid", **RAMP},
    ),
    "crossfade-30": ("30 ms equal-power cross-fade", {"overlapMs": 30, "curve": "equalPower"}),
    "crossfade-120": ("120 ms equal-power cross-fade", {"overlapMs": 120, "curve": "equalPower"}),
    "take-gain": ("Take-only loudness matching", {"gainMode": "takeOnly", **GAIN}),
    "two-sided-gain": ("Two-sided loudness matching", {"gainMode": "twoSided", **GAIN}),
    "combined": (
        "Combined · two-sided matching + 30 ms cross-fade",
        {"gainMode": "twoSided", **GAIN, "overlapMs": 30, "curve": "equalPower", **RAMP},
    ),
}


def ms_frames(ms):
    return round(ms * SR / 1000)


def ramp_pair(left, right):
    width = min(ms_frames(RAMP_MS), len(left) // 2, len(right) // 2)
    if width >= 2:
        ramp = np.linspace(0, 1, width, dtype=np.float32)
        left[-width:] *= ramp[::-1, None]
        right[:width] *= ramp[:, None]
        return width
    return 0


def crossing_trim(samples, *, at_end):
    limit = min(ms_frames(SNAP_MS), len(samples) // 2)
    # Walk inward. A zero is a cut candidate when the retained side ends at it.
    nearest = samples[-limit - 1 :][::-1] if at_end else samples[: limit + 1]
    mid = np.mean(nearest, axis=1)
    for i in range(len(mid) - 1):
        if nearest[i, 0] == nearest[i, 1] == 0:
            return i
        if np.signbit(mid[i]) != np.signbit(mid[i + 1]):
            return i if abs(mid[i]) <= abs(mid[i + 1]) else i + 1
    return None


def rms_db(samples):
    rms = np.sqrt(np.mean(np.square(samples, dtype=np.float64)))
    return max(-200.0, 20 * np.log10(max(rms, 1e-10)))


def taper_gain(samples, db, *, at_end):
    width = min(ms_frames(GAIN_TAPER_MS), len(samples) // 2)
    if width < 2 or db == 0:
        return 0
    gain = (10 ** (np.linspace(db, 0, width) / 20)).astype(np.float32)
    if at_end:
        samples[-width:] *= gain[::-1, None]
    else:
        samples[:width] *= gain[:, None]
    return width


def match_level(original_left, original_right, left, right, *, recording_first, mode):
    left_width = min(ms_frames(RMS_MS), len(left))
    right_width = min(ms_frames(RMS_MS), len(right))
    left_db = rms_db(original_left[-left_width:])
    right_db = rms_db(original_right[:right_width])
    correction = right_db - left_db
    skip = min(left_db, right_db) < MIN_RMS_DBFS
    if skip:
        gains = (0.0, 0.0)
    elif mode == "twoSided":
        gains = (correction / 2, -correction / 2)
    else:
        gains = (0.0, -correction) if recording_first else (correction, 0.0)
    gains = [float(np.clip(gain, -MAX_GAIN_DB, MAX_GAIN_DB)) for gain in gains]
    widths = [taper_gain(left, gains[0], at_end=True), taper_gain(right, gains[1], at_end=False)]
    return {
        "skippedBelowFloor": bool(skip),
        "measuredRmsDbfs": [float(left_db), float(right_db)],
        "measurementFrames": [left_width, right_width],
        "gainDb": [gain if width else 0.0 for gain, width in zip(gains, widths)],
        "taperFrames": widths,
    }


def treated_clip(original, method):
    parts = [part.copy() for part in original]
    bounds = [[0, len(part)] for part in parts]
    edge_details = {}
    params = METHODS[method][1]
    for i in range(2):
        if not len(parts[i]) or not len(parts[i + 1]):
            continue
        left, right = parts[i : i + 2]
        edge = {"id": ("entrance", "exit")[i], "label": EDGE_LABELS[i], "treatment": "hard-splice"}
        if "gainMode" in params:
            edge["loudness"] = match_level(
                original[i],
                original[i + 1],
                left,
                right,
                recording_first=i == 0,
                mode=params["gainMode"],
            )
        if method == "zero-snap":
            left_trim = crossing_trim(left, at_end=True)
            right_trim = crossing_trim(right, at_end=False)
            if left_trim is None or right_trim is None:
                edge["fallback"] = "no-zero-crossing"
            else:
                bounds[i][1] -= left_trim
                bounds[i + 1][0] += right_trim
                edge.update(treatment="zero-snap", trimFrames=[left_trim, right_trim])
        if "overlapMs" in params:
            # Keep the two processing windows disjoint even on a very short part.
            requested = ms_frames(params["overlapMs"])
            width = min(requested, len(left) // 2, len(right) // 2)
            if width >= (requested if method == "combined" else 2):
                edge.update(treatment="equal-power", overlapFrames=width)
            else:
                edge["fallback"] = "insufficient-overlap"
        if "rampMs" in params and edge["treatment"] == "hard-splice":
            width = ramp_pair(left, right)
            edge.update(treatment="linear-ramp" if width else "hard-splice", rampFrames=width)
        edge_details[i] = edge

    segments = [part[start:end] for part, (start, end) in zip(parts, bounds)]
    chunks = []
    clip_spans = {}
    position = 0
    for i, segment in enumerate(segments):
        prior = edge_details.get(i - 1, {}).get("overlapFrames", 0)
        following = edge_details.get(i, {}).get("overlapFrames", 0)
        if len(segment):
            clip_spans[PARTS[i]] = {
                "sourceFrames": bounds[i],
                "clipFrames": [position - prior, position - prior + len(segment)],
            }
        chunks.append(segment[prior : len(segment) - following])
        position += len(segment) - prior - following
        if i in edge_details:
            edge = edge_details[i]
            edge["startFrame"] = position
            edge["endFrame"] = position + following
            if following:
                theta = np.linspace(0, np.pi / 2, following, dtype=np.float32)[:, None]
                chunks.append(
                    segment[-following:] * np.cos(theta)
                    + segments[i + 1][:following] * np.sin(theta)
                )
                position += following
    return np.concatenate(chunks), list(edge_details.values()), clip_spans


def review_context(root, side, *, tail):
    if side is None:
        return np.empty((0, 2), dtype=np.float32), None
    reference = read_reference(root, side)
    count = min(len(reference), SR * CONTEXT_SECONDS)
    offset = len(reference) - count if tail else 0
    samples = reference[offset : offset + count]
    cuts = []
    position = 0
    for cut in side["sourceCuts"]:
        start = cut["startFrame"]
        size = cut["endFrame"] - start
        left = max(0, offset - position)
        right = min(size, offset + count - position)
        if left < right:
            cuts.append({"startFrame": start + left, "endFrame": start + right})
        position += size
    if sum(cut["endFrame"] - cut["startFrame"] for cut in cuts) != count:
        raise ValueError("Listening excerpt disagrees with the saved arrangement cuts")
    details = {k: v for k, v in side.items() if k not in ("file", "sha256", "frames", "sourceCuts")}
    details.update(sourceCuts=cuts, frames=count, sampleSha256=sha(samples.astype("<f4").tobytes()))
    return samples, details


def read_take(root, location, provider):
    directory = root / "inputs" / location["id"] / provider
    take = read_json(directory / "take.json")
    raw = (directory / take["rawFile"]).read_bytes()
    if len(raw) != take["rawBytes"] or sha(raw) != take["rawSha256"]:
        raise ValueError(f"{location['id']} {provider}: raw response checksum or size changed")
    frames = location["fillFrames"]
    start, end = take["rawFillFrames"]
    if end - start != frames:
        raise ValueError("The cached take does not span the matched interval")
    if provider == "simdps":
        fill = validate_simdps(raw, take["providerMetadata"], frames)[start:end]
        if take["searchSource"] != "instrumental_stem" or (
            take["receipt"]["gapFrames"][1] - take["receipt"]["gapFrames"][0] != frames
        ):
            raise ValueError("The SimDPS receipt disagrees with the matched stem-guided request")
    else:
        response, pcm = elevenlabs_fill(raw, start, frames, sum(take["referenceFrames"]))
        if len(response) != take["rawFrames"]:
            raise ValueError("The ElevenLabs response length disagrees with the cache")
        fill = pcm.astype(np.float32) / 32768.0
    if len(fill) != frames:
        raise ValueError("The slice does not contain the full take")
    return fill, {k: v for k, v in take.items() if k != "rawFile"}


def load_inputs(root):
    snapshot = read_json(root / "inputs" / "snapshot.json")
    if (
        tuple(location["id"] for location in snapshot["locations"]) != LOCATION_IDS
        or snapshot["sampleRate"] != SR
        or snapshot["beats"] != BEATS
        or snapshot["contextSeconds"] != CONTEXT_SECONDS
    ):
        raise ValueError("Expected all four locations from the matched eight-beat snapshot")
    inputs = []
    for location in snapshot["locations"]:
        left, left_details = review_context(root, location["references"][0], tail=True)
        right, right_details = review_context(root, location["references"][1], tail=False)
        details = {k: v for k, v in location.items() if k != "references"}
        details["recordings"] = [left_details, right_details]
        details["takes"] = []
        for provider, label in PROVIDERS.items():
            fill, provenance = read_take(root, location, provider)
            take = {
                "provider": provider,
                "providerLabel": label,
                "provenance": provenance,
                "variants": [],
            }
            details["takes"].append(take)
            inputs.append(((left, fill, right), details, take))
    return snapshot, inputs


def build_review(root):
    snapshot, inputs = load_inputs(root)
    peak = max(
        float(np.max(np.abs(treated_clip(original, method)[0])))
        for original, _, _ in inputs
        for method in METHODS
    )
    gain = min(1.0, PEAK_LIMIT / peak) if peak else 1.0
    site = root / "site"
    for original, location, take in inputs:
        for method, (label, parameters) in METHODS.items():
            samples, edges, spans = treated_clip(original, method)
            clip = audio_bytes(samples * gain, format="FLAC", subtype="PCM_24")
            clip_sha = sha(clip)
            clip_id = f"{location['id']}-{take['provider']}-{method}"
            path = Path("clips") / f"{clip_id}-{clip_sha[:16]}.flac"
            destination = site / path
            if not destination.exists() or sha(destination.read_bytes()) != clip_sha:
                atomic_bytes(destination, clip)
            take["variants"].append(
                {
                    "id": clip_id,
                    "method": method,
                    "label": label,
                    "parameters": parameters,
                    "clip": {
                        "file": path.as_posix(),
                        "sha256": clip_sha,
                        "frames": len(samples),
                        "seconds": len(samples) / SR,
                        "encoding": "FLAC PCM_24",
                    },
                    "edges": edges,
                    "spans": spans,
                }
            )
    manifest = {
        "version": 1,
        "songsetId": snapshot["songsetId"],
        "songsetName": snapshot["songsetName"],
        "beats": BEATS,
        "sampleRate": SR,
        "contextSeconds": CONTEXT_SECONDS,
        "sharedPeak": {"original": peak, "gain": gain, "limit": PEAK_LIMIT},
        "locations": [location for _, location, take in inputs if take["provider"] == "elevenlabs"],
    }
    manifest["renderFingerprint"] = sha(
        json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    )
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    payload = json.dumps(manifest, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    write_json(site / "manifest.json", manifest)
    path = site / "review.html"
    atomic_bytes(path, template.replace("__REVIEW_MANIFEST__", payload).encode())
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    print(build_review(args.root))


if __name__ == "__main__":
    main()
