"""Snapshot the comparison inputs and make only the five approved provider calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import numpy as np
import psycopg
import soundfile as sf
from stream_of_worship.admin.services.r2 import R2Client

import gen_glue_elevenlabs as elevenlabs
import gen_glue_simdps as simdps

sys.path.insert(0, str(simdps.RENDER_WORKER / "src"))
from sow_render_worker.glue_descriptor import (
    BOUNDARY_OUTER_CONTEXT_SECONDS,
    generation_duration_ms,
    milliseconds_to_frames,
)
from sow_render_worker.glue_excerpts import _decode_to_float32, _plan_windows, build_excerpt
from sow_render_worker.glue_provider import (
    COMPOSE_OUTPUT_FORMAT,
    ElevenLabsHttpTransport,
    build_boundary_compose_request,
)
from sow_render_worker.glue_staging import (
    GEOMETRY_TOLERANCE_SECONDS,
    decode_stereo_pcm16,
    validate_generated_level,
)
from sow_render_worker.simdps_audio import (
    PRODUCTION_ARM,
    PRODUCTION_CANDIDATE_WEIGHT,
    PRODUCTION_METHOD,
    STEPS,
)

sys.path.pop(0)

SONGSET_ID = "oQLbFBCtkoeWRMewz5cja"
ROOT = Path(__file__).resolve().parent / "output" / "transition-edge-review" / SONGSET_ID
SR = elevenlabs.SR
BEATS = 8
CONTEXT_SECONDS = 6
REFERENCE_SECONDS = 12
LOCATION_IDS = ("intro", "junction-1", "junction-2", "outro")
EXISTING_TAKES = {
    "junction-1": "5c91735b-855b-4d1c-b028-5bd7b995e744",
    "junction-2": "aab7eceb-78f7-4cd8-b49f-13dae969480e",
    "outro": "35d424e2-37f9-4041-b7a2-42b7f95cdc06",
}
SEED = 0


def sha(data):
    return hashlib.sha256(data).hexdigest()


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, data, *, exclusive=False):
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if exclusive:
        with path.open("x", encoding="utf-8") as out:
            out.write(payload)
    else:
        atomic_bytes(path, payload.encode())


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def audio_bytes(samples, *, format="WAV", subtype="FLOAT"):
    buffer = BytesIO()
    sf.write(buffer, samples, SR, format=format, subtype=subtype)
    return buffer.getvalue()


def snapshot_songset():
    with psycopg.connect(os.environ["SOW_DATABASE_URL"]) as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        cur.execute("SELECT name, boundary_settings FROM songsets WHERE id = %s", (SONGSET_ID,))
        name, boundaries = cur.fetchone()
        items, recordings = elevenlabs.fetch_songset(conn, SONGSET_ID)
        cur.execute(
            """SELECT id, glue_active_take_id FROM songset_items
               WHERE songset_id = %s ORDER BY position""",
            (SONGSET_ID,),
        )
        item_rows = cur.fetchall()
        cur.execute(
            """SELECT t.id, j.id, j.from_item_id, j.to_item_id, t.seed, t.seconds,
                      t.raw_response_r2_key, t.raw_response_sha256, t.raw_response_bytes,
                      t.descriptor_json::jsonb, t.metrics_json::jsonb,
                      j.provider_context_json->'attempts'->'elevenlabs'
               FROM glue_takes t JOIN glue_jobs j ON j.resulting_take_id = t.id
               WHERE t.id = ANY(%s::uuid[]) AND j.songset_id = %s AND t.status = 'ready'""",
            (list(EXISTING_TAKES.values()), SONGSET_ID),
        )
        takes = {str(row[0]): row for row in cur.fetchall()}
    if len(items) != 3 or len(takes) != len(EXISTING_TAKES):
        raise ValueError("Expected three saved items and the three pinned ElevenLabs takes")
    return name, boundaries, items, recordings, item_rows, takes


def recording_side(item, recordings):
    return {
        "contentHash": recordings[item.hash_prefix].content_hash,
        "steps": [[step["startSeconds"], step["endSeconds"]] for step in item.steps],
    }


def import_elevenlabs(root, location, row, left, right, recordings, r2):
    take_id, job_id, _, _, seed, seconds, raw_key, digest, size, descriptor, metrics, route = row
    target = location["target"]
    sides = (
        {"recording": recording_side(left, recordings)}
        if target == "outro"
        else {"from": recording_side(left, recordings), "to": recording_side(right, recordings)}
    )
    if (
        descriptor.get("target") != (None if target == "junction" else target)
        or descriptor["beats"] != BEATS
        or descriptor["toTempoBpm"] != location["tempoBpm"]
        or any(descriptor.get(label) != side for label, side in sides.items())
        or metrics.get("provider") != "elevenlabs"
        or not raw_key
        or not digest
        or not size
    ):
        raise ValueError(f"{location['id']}: pinned take does not match the saved arrangement")
    if target == "junction" and list(row[2:4]) != location["itemIds"]:
        raise ValueError(f"{location['id']}: pinned take belongs to another junction")
    directory = root / "inputs" / location["id"] / "elevenlabs"
    raw_path = directory / "response.pcm"
    if raw_path.exists():
        raw = raw_path.read_bytes()
    else:
        with TemporaryDirectory() as temporary:
            downloaded = Path(temporary) / raw_path.name
            r2.download_file(raw_key, downloaded)
            raw = downloaded.read_bytes()
    if len(raw) != size or sha(raw) != digest:
        raise ValueError(
            f"{location['id']}: pinned raw response failed checksum or size validation"
        )
    start = round(route["a_seconds"] * SR)
    frames = location["fillFrames"]
    if round(seconds * SR) != frames:
        raise ValueError(f"{location['id']}: stored fill length does not match the request")
    reference_frames = [start, round(route["b_seconds"] * SR)]
    response, fill = elevenlabs_fill(raw, start, frames, sum(reference_frames))
    if not raw_path.exists():
        atomic_bytes(raw_path, raw)
    write_json(
        directory / "take.json",
        {
            "takeId": str(take_id),
            "jobId": str(job_id),
            "source": "saved-raw-response",
            "seed": seed,
            "model": elevenlabs.MODEL_ID,
            "rawSha256": digest,
            "rawBytes": size,
            "rawFile": raw_path.name,
            "rawFrames": len(response),
            "rawFillFrames": [start, start + len(fill)],
            "referenceFrames": reference_frames,
            "storedEnvelopeCorrelation": [
                metrics.get("refEnvelopeRA"),
                metrics.get("refEnvelopeRB"),
            ],
        },
    )


def elevenlabs_fill(raw, start, frames, context_frames):
    response = decode_stereo_pcm16(raw)
    if abs(len(response) - frames - context_frames) > round(SR * GEOMETRY_TOLERANCE_SECONDS) + 1:
        raise ValueError("Unexpected ElevenLabs response duration")
    fill = response[start : start + frames]
    if len(fill) != frames:
        raise ValueError("Incomplete ElevenLabs fill interval")
    validate_generated_level(fill)
    return response, fill


def recorded_side(root, item, source, side, item_id, frames):
    steps = [[step["startSeconds"], step["endSeconds"]] for step in item.steps]
    windows = _plan_windows(steps, frames=len(source), side=side, target_seconds=frames / SR)
    blocks = []
    for start, count in windows:
        source.seek(start)
        blocks.append(source.read(count, dtype="float32", always_2d=True))
    samples = np.concatenate(blocks)
    buffer = BytesIO()
    np.save(buffer, samples, allow_pickle=False)
    data = buffer.getvalue()
    path = Path("context") / f"{item_id}-{side}.npy"
    destination = root / "inputs" / path
    if not destination.exists():
        atomic_bytes(destination, data)
    elif destination.read_bytes() != data:
        raise ValueError(f"{item.title}: cached context changed. Use a separate output root.")
    return {
        "itemId": item_id,
        "songId": item.song_id,
        "title": item.title,
        "recordingHashPrefix": item.hash_prefix,
        "savedArrangementSteps": item.steps,
        "sourceCuts": [
            {"startFrame": start, "endFrame": start + count} for start, count in windows
        ],
        "frames": len(samples),
        "sha256": sha(data),
        "file": path.as_posix(),
    }


def arrange_inputs(root, r2):
    name, boundaries, items, recordings, item_rows, takes = snapshot_songset()
    previous = root / "inputs" / "snapshot.json"
    plans = {
        "songsetId": SONGSET_ID,
        "songsetName": name,
        "sampleRate": SR,
        "beats": BEATS,
        "contextSeconds": CONTEXT_SECONDS,
        "locations": [],
        "savedSelections": {
            "boundaries": boundaries,
            "items": {item: str(take) if take else None for item, take in item_rows},
        },
    }
    source_paths = []
    references = {}
    for i, item in enumerate(items):
        item_id = item_rows[i][0]
        source_path = root / "catalog" / f"{item.hash_prefix}.mp3"
        source_path.parent.mkdir(parents=True, exist_ok=True)
        if not source_path.is_file():
            with TemporaryDirectory(dir=source_path.parent) as temporary:
                pending = Path(temporary) / source_path.name
                r2.download_audio(item.hash_prefix, pending)
                pending.replace(source_path)
        source_paths.append(source_path)
        with TemporaryDirectory() as temporary:
            decoded = _decode_to_float32(source_path, Path(temporary))
            with sf.SoundFile(decoded) as source:
                for side in ("A", "B"):
                    references[i, side] = recorded_side(
                        root, item, source, side, item_id, SR * REFERENCE_SECONDS
                    )
    for i, location_id in enumerate(LOCATION_IDS):
        target = location_id if i in (0, 3) else "junction"
        left = items[i - 1] if i else None
        right = items[i] if i < len(items) else None
        guide_item = right or left
        bpm = recordings[guide_item.hash_prefix].tempo_bpm
        duration_ms = generation_duration_ms(BEATS, bpm, boundary=target != "junction")
        label = (
            f"Intro → {right.title}"
            if left is None
            else f"{left.title} → Outro"
            if right is None
            else f"{left.title} → {right.title}"
        )
        sides = [references.get((i - 1, "A")), references.get((i, "B"))]
        location = {
            "id": location_id,
            "target": target,
            "label": label,
            "itemIds": [side["itemId"] if side else None for side in sides],
            "tempoBpm": bpm,
            "fillFrames": milliseconds_to_frames(duration_ms),
            "durationMs": duration_ms,
            "references": sides,
        }
        plans["locations"].append(location)
    if previous.exists() and plans != read_json(previous):
        raise ValueError("Saved songset snapshot changed. Use a separate output root.")
    for location, left, right in zip(plans["locations"], [None, *items], [*items, None]):
        if location["id"] in EXISTING_TAKES:
            import_elevenlabs(
                root, location, takes[EXISTING_TAKES[location["id"]]], left, right, recordings, r2
            )
    write_json(previous, plans)
    return plans, items, source_paths


def start_receipt(directory, name, **request):
    path = directory / name
    directory.mkdir(parents=True, exist_ok=True)
    write_json(path, {"requestedAt": now(), **request}, exclusive=True)
    return path


def generate_intro(root, location, song, source):
    directory = root / "inputs" / "intro" / "elevenlabs"
    take_path = directory / "take.json"
    if take_path.exists():
        return
    transport = ElevenLabsHttpTransport(os.environ["ELEVENLABS_API_KEY"])
    side = location["references"][1]
    steps = [[step["startSeconds"], step["endSeconds"]] for step in song.steps]
    with TemporaryDirectory() as temporary:
        reference, seconds, digest = build_excerpt(
            source_path=source, steps=steps, side="B", work_dir=temporary
        )
        reference_ms = round(seconds * 1000)
        upload_path = directory / "upload.json"
        if upload_path.exists():
            upload = read_json(upload_path)
            if upload["referenceSha256"] != digest or "songId" not in upload:
                raise ValueError("Intro upload receipt is incomplete or its reference changed")
        else:
            upload_path = start_receipt(directory, "upload.json", referenceSha256=digest)
            upload = read_json(upload_path)
            upload["songId"] = transport.upload(reference)
            write_json(upload_path, upload)
    request = build_boundary_compose_request(
        target="intro",
        seed=SEED,
        duration_ms=location["durationMs"],
        song_id=upload["songId"],
        reference_ms=reference_ms,
    )
    receipt_path = directory / "submission.json"
    raw_path = directory / "response.pcm"
    if raw_path.exists():
        raw = raw_path.read_bytes()
    else:
        start_receipt(
            directory, "submission.json", request=request, outputFormat=COMPOSE_OUTPUT_FORMAT
        )
        raw = b"".join(transport.compose(request))
        atomic_bytes(raw_path, raw)
    receipt = read_json(receipt_path)
    if receipt["request"] != request:
        raise ValueError("The cached ElevenLabs intro request changed")
    start = milliseconds_to_frames(max(3000, location["durationMs"])) - location["fillFrames"]
    response, fill = elevenlabs_fill(raw, start, location["fillFrames"], side["frames"] + start)
    # Returned references may be re-rendered. Check the recorded entrance near the plan splice.
    reference = read_reference(root, side)
    incoming = response[start + len(fill) :]
    correlation = elevenlabs.envelope_correlation(reference[: 3 * SR], incoming[: 3 * SR])
    if correlation < elevenlabs.ENVELOPE_FLOOR:
        raise ValueError(f"Returned intro reference envelope did not align ({correlation:.4f})")
    write_json(
        take_path,
        {
            "takeId": f"intro-elevenlabs-{sha(raw)[:16]}",
            "source": "local-generation",
            "model": request["model_id"],
            "seed": request["seed"],
            "receipt": receipt,
            "referenceSha256": digest,
            "rawFile": raw_path.name,
            "rawSha256": sha(raw),
            "rawBytes": len(raw),
            "rawFrames": len(response),
            "rawFillFrames": [start, start + len(fill)],
            "referenceFrames": [0, side["frames"]],
            "referenceEnvelopeCorrelation": round(correlation, 4),
        },
    )
    print("ElevenLabs intro response cached", flush=True)


def read_reference(root, side):
    data = (root / "inputs" / side["file"]).read_bytes()
    if sha(data) != side["sha256"]:
        raise ValueError(f"{side['file']}: context checksum mismatch")
    samples = np.load(BytesIO(data), allow_pickle=False)
    if (
        samples.shape != (side["frames"], 2)
        or samples.dtype != np.float32
        or not np.isfinite(samples).all()
    ):
        raise ValueError(f"{side['file']}: invalid context geometry")
    return samples


def simdps_requests(root, plans, items, r2):
    """Prepare all inputs before making any Modal submission."""
    guides = {}
    for location, item in zip(plans["locations"], [*items, items[-1]]):
        directory = root / "inputs" / location["id"] / "simdps"
        if (directory / "take.json").exists() or (directory / "submission.json").exists():
            yield location, directory, None
            continue
        a, b = [
            np.zeros((BOUNDARY_OUTER_CONTEXT_SECONDS * SR, 2), dtype=np.float32)
            if side is None
            else read_reference(root, side)
            for side in location["references"]
        ]
        if item.hash_prefix not in guides:
            guide = simdps.arrange_guide(item, root, r2)
            if guide is None:
                raise ValueError(f"Instrumental stem missing for {item.hash_prefix}")
            guides[item.hash_prefix] = audio_bytes(guide, format="FLAC", subtype="PCM_24")
        guide_bytes = guides[item.hash_prefix]
        gap = (len(a), len(a) + location["fillFrames"])
        montage = np.concatenate((a, np.zeros((gap[1] - gap[0], 2), dtype=np.float32), b))
        simdps.latent_window(len(a), location["fillFrames"], len(b))
        request = (audio_bytes(montage, format="FLAC", subtype="PCM_24"), guide_bytes, gap)
        yield location, directory, request


def validate_simdps(raw, meta, frames):
    expected = (
        PRODUCTION_METHOD,
        PRODUCTION_METHOD,
        PRODUCTION_CANDIDATE_WEIGHT,
        STEPS,
        SR,
        frames,
    )
    actual = tuple(
        meta.get(key)
        for key in ("arm", "method", "candidate_weight", "steps", "sample_rate", "fill_frames")
    )
    if (
        actual != expected
        or meta.get("model_id") != simdps.MODEL_ID
        or (meta.get("upstream_revision") != simdps.UPSTREAM_REVISION)
    ):
        raise ValueError(f"Unexpected Modal POC metadata: {actual!r}")
    with sf.SoundFile(BytesIO(raw)) as wave:
        if (wave.format, wave.subtype, wave.samplerate, wave.channels, len(wave)) != (
            "WAV",
            "FLOAT",
            SR,
            2,
            frames,
        ):
            raise ValueError("Unexpected SimDPS float WAV geometry")
        samples = wave.read(dtype="float32", always_2d=True)
    if not np.isfinite(samples).all():
        raise ValueError("SimDPS returned non-finite audio")
    return samples


def generate_simdps(requests):
    import modal

    pending = []
    for location, directory, request in requests:
        if (directory / "take.json").exists():
            continue
        receipt_path = directory / "submission.json"
        if receipt_path.exists():
            receipt = read_json(receipt_path)
            if not receipt.get("callId"):
                raise ValueError(f"{location['id']}: no call ID in the existing Modal receipt")
            call = modal.FunctionCall.from_id(receipt["callId"])
        else:
            montage, guide, gap = request
            worker = simdps.modal_inpainter()
            start_receipt(
                directory,
                "submission.json",
                arm=PRODUCTION_ARM,
                weight=PRODUCTION_CANDIDATE_WEIGHT,
                steps=STEPS,
                seed=SEED,
                montageSha256=sha(montage),
                guideSha256=sha(guide),
                guideSource="instrumental_stem",
                gapFrames=list(gap),
                app="sow-simdps-poc",
            )
            receipt = read_json(receipt_path)
            call = worker.inpaint.spawn(
                montage,
                guide,
                gap,
                SEED,
                STEPS,
                PRODUCTION_METHOD,
                PRODUCTION_CANDIDATE_WEIGHT,
            )
            receipt["callId"] = call.object_id
            write_json(receipt_path, receipt)
            print(f"{location['id']}: submitted {call.object_id}", flush=True)
        pending.append((location, directory, receipt, call))
    failures = []
    for location, directory, receipt, call in pending:
        try:
            raw_path = directory / "response.wav"
            metadata_path = directory / "response-metadata.json"
            if raw_path.exists() and metadata_path.exists():
                raw = raw_path.read_bytes()
                meta = read_json(metadata_path)
            else:
                raw, meta = call.get()
                atomic_bytes(raw_path, raw)
                write_json(metadata_path, meta)
            frames = location["fillFrames"]
            validate_simdps(raw, meta, frames)
            write_json(
                directory / "take.json",
                {
                    "takeId": receipt["callId"],
                    "source": "local-generation",
                    "model": meta["model_id"],
                    "seed": meta["seed"],
                    "receipt": receipt,
                    "providerMetadata": meta,
                    "arm": PRODUCTION_ARM,
                    "searchSource": "instrumental_stem",
                    "rawBytes": len(raw),
                    "rawFile": raw_path.name,
                    "rawSha256": sha(raw),
                    "rawFrames": frames,
                    "rawFillFrames": [0, frames],
                },
            )
            print(f"{location['id']}: SimDPS response cached", flush=True)
        except Exception as exc:  # noqa: BLE001 - one failed call must not discard other results
            failures.append(f"{location['id']}: {exc}")
    if failures:
        raise RuntimeError("\n".join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--generate", choices=("elevenlabs", "simdps"))
    args = parser.parse_args()
    elevenlabs.load_env_file(keys=elevenlabs.ENV_KEYS + ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"))
    elevenlabs.require_env(simdps.ENV_KEYS)
    r2 = R2Client(
        bucket=os.environ["SOW_R2_BUCKET"], endpoint_url=os.environ["SOW_R2_ENDPOINT_URL"]
    )
    plans, items, source_paths = arrange_inputs(args.root, r2)
    print(f"Saved arrangement and three verified ElevenLabs responses at {args.root}", flush=True)
    if args.generate == "elevenlabs":
        generate_intro(args.root, plans["locations"][0], items[0], source_paths[0])
    if args.generate == "simdps":
        generate_simdps(list(simdps_requests(args.root, plans, items, r2)))


if __name__ == "__main__":
    main()
