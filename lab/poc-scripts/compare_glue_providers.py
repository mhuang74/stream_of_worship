"""Run the Friday Worship Glue listening comparison.

Run from the repository root:
    uv run --project delivery/render-worker lab/poc-scripts/compare_glue_providers.py

The default run submits any new cells and resumes existing work. Use --prepare-only
to capture the snapshot and inputs without generation, or --report-only to rebuild
the listening page entirely from local state. Use the production Glue credentials
in the environment (or in /opt/sow/.env). Keep the output directory to resume.

Offline tests:
    uv run --project delivery/render-worker --extra dev pytest --noconftest \
        lab/poc-scripts/tests/test_compare_glue_providers.py
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import boto3
import numpy as np
import psycopg2
import soundfile as sf
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from modal import exception as modal_error

from depop_render import ENV_FILE, ENV_KEYS, CachedAssets, load_env_file
from poc_staging import cleanup_prefix
from sow_render_worker import glue_excerpts as excerpts
from sow_render_worker import glue_jobs as jobs
from sow_render_worker import glue_provider as eleven
from sow_render_worker import glue_runpod as gpu
from sow_render_worker import glue_staging as staging
from sow_render_worker.db import read_songset_items_for_glue
from sow_render_worker.glue_descriptor import generation_duration_ms, milliseconds_to_frames
from sow_render_worker.glue_modal import ModalSampler, assert_environment

SONGSET_ID = "2ZV5SHjAzw7ceJE-nREs2"
OUTPUT = Path(__file__).resolve().parent / "output" / "glue-provider-quality" / SONGSET_ID
SEEDS = (42001, 42002)
PROVIDERS = ("elevenlabs", "modal", "runpod")
DURATIONS_MS = (7430, 7240, 6877, 6877)
CATALOG_BUCKET = "stream-of-worship"
WINDOW_SECONDS = 1800
POLL_SECONDS = 5
SAMPLE_RATE = staging.SAMPLE_RATE
TERMINAL = {"completed", "failed"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, data):
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_bytes(data)
    temporary.replace(path)


def save(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2).encode())


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def catalog_client():
    bucket = os.environ.get("SOW_R2_BUCKET")
    if bucket != CATALOG_BUCKET:
        raise ValueError(f"This comparison stages only in {CATALOG_BUCKET}")
    client = boto3.client(
        "s3",
        region_name="auto",
        endpoint_url=os.environ["SOW_R2_ENDPOINT_URL"],
        aws_access_key_id=os.environ["SOW_R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["SOW_R2_SECRET_ACCESS_KEY"],
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=10,
            read_timeout=20,
            retries={"total_max_attempts": 1},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )

    # Local FLAC PUTs can use the regular request body immediately. On this
    # path the extra 100 Continue handshake caused premature connection closes.
    def omit_expect_header(request, **kwargs):
        if "Expect" in request.headers:
            del request.headers["Expect"]

    client.meta.events.register("before-sign.s3.PutObject", omit_expect_header)
    return SimpleNamespace(client=client, bucket_name=bucket)


def prepare_snapshot(root, r2):
    manifest = root / "snapshot.json"
    if manifest.is_file():
        return read(manifest)
    assets = CachedAssets(root / "catalog", r2)
    db_url = os.environ["SOW_DATABASE_URL"]
    locations = []
    with contextlib.closing(psycopg2.connect(db_url, connect_timeout=10)) as conn:
        conn.set_session(readonly=True, isolation_level="REPEATABLE READ")
        with conn.cursor() as cursor:
            cursor.execute("SELECT name, user_id FROM songsets WHERE id = %s", (SONGSET_ID,))
            row = cursor.fetchone()
        if row is None:
            raise ValueError("Approved songset was not found")
        name, user_id = row
        items = read_songset_items_for_glue(conn, SONGSET_ID)
        if len(items) != 3:
            raise ValueError("Approved comparison expects three recordings")
        boundaries = items[0]["boundary_settings"]
        pairs = [
            ("intro", items[0], items[0], boundaries["intro"]["beats"]),
            ("junction", items[0], items[1], items[0]["glue_beats"]),
            ("junction", items[1], items[2], items[1]["glue_beats"]),
            ("outro", items[2], items[2], boundaries["outro"]["beats"]),
        ]
        for index, (target, left, right, beats) in enumerate(pairs):
            job = SimpleNamespace(
                target=target,
                user_id=user_id,
                from_item_id=left["id"],
                to_item_id=right["id"],
                descriptor_json=json.dumps({"beats": beats}),
                seed=SEEDS[0],
            )
            inputs = jobs._rebuild_junction(items, job)
            duration = generation_duration_ms(
                beats, inputs.descriptor["toTempoBpm"], boundary=target != "junction"
            )
            if beats != 8 or duration != DURATIONS_MS[index]:
                raise ValueError(f"Saved settings changed at location {index + 1}")
            label = "{} → {}".format(
                "Intro" if target == "intro" else left["song_title"],
                "Outro" if target == "outro" else right["song_title"],
            )
            location = prepare_location(conn, root, assets, r2, index, job, inputs)
            locations.append({**location, "id": index, "label": label, "duration_ms": duration})
    snapshot = {
        "name": name,
        "songset_id": SONGSET_ID,
        "locations": locations,
        "prefix": f"glue-simdps-tmp/poc/{uuid4()}",
    }
    save(manifest, snapshot)
    return snapshot


def prepare_location(conn, root, assets, r2, index, job, inputs):
    sides = {}
    with tempfile.TemporaryDirectory(dir=root) as directory:
        work = Path(directory)
        prepared = {}
        for side in jobs.reference_sides(job):
            ref = jobs._prepare_side(
                conn,
                job,
                inputs,
                side=side,
                asset_fetcher=assets,
                work_dir=work,
                log=lambda *args, **kwargs: None,
                local_only=True,
                include_rejected_audio=True,
            )
            wav = ref.wav_path.read_bytes()
            sha = digest(wav)
            cached = excerpts.get_excerpt(conn, job.user_id, ref.logical_key)
            song_id = (
                cached.elevenlabs_song_id
                if (cached and cached.phase == "uploaded" and cached.audio_sha256 == sha)
                else None
            )
            atomic_write(root / f"ref-{index}-{side}.wav", wav)
            sides[side] = {"seconds": ref.seconds, "sha256": sha, "cached_song_id": song_id}
            prepared[side] = ref
        try:
            audio, reason = gpu.prepare_audio(
                job,
                inputs,
                prepared.get("A"),
                prepared.get("B"),
                r2,
                work,
                None,
                time_left=lambda: 120,
            )
        except jobs.GlueJobError as exc:
            if exc.code != jobs.GLUE_STEM_UNAVAILABLE:
                raise
            raise ValueError(
                f"Location {index + 1} needs an instrumental stem for the incoming song. "
                "Run: sow-admin audio stems backfill"
            ) from None
        if audio is None:
            raise ValueError(f"Location {index + 1} SimDPS preparation failed ({reason})")
        montage, guide, geometry = audio
        geometry.pop("seed")
        atomic_write(root / f"montage-{index}.flac", montage)
        atomic_write(root / f"guide-{index}.flac", guide)
    return {
        "descriptor": inputs.descriptor,
        "sides": sides,
        "geometry": geometry,
        "simdps": {
            "model": gpu.MODEL_ID,
            "steps": gpu.STEPS,
            "upstream_revision": gpu.UPSTREAM_REVISION,
            "checkpoint_revision": gpu.CHECKPOINT_REVISION,
            "montage_sha256": digest(montage),
            "guide_sha256": digest(guide),
        },
    }


def matrix(snapshot):
    return [(location, seed) for location in snapshot["locations"] for seed in SEEDS]


def cell_key(location, seed, provider):
    return f"{location['id']}-{seed}-{provider}"


class ElevenTransport(eleven.ElevenLabsHttpTransport):
    """Keep the remote song ID and HTTP status when the compose stream opens."""

    def _send(self, *args, **kwargs):
        response = super()._send(*args, **kwargs)
        self.receipt = {
            "http_status": response.status,
            "remote_id": response.headers.get("song-id"),
        }
        return response


class ElevenLab:
    def __init__(self, root):
        self.root = root
        key = os.environ.get("SOW_ELEVENLABS_API_KEY") or os.environ["ELEVENLABS_API_KEY"]
        self.transport = ElevenTransport(key, deadline=lambda: time.monotonic() + 120)
        self.account_key = digest(key.encode())
        self.references_path = root / "elevenlabs-references.json"

    def reference_id(self, location, side):
        ref = location["sides"][side]
        if ref["cached_song_id"]:
            return ref["cached_song_id"]
        references = read(self.references_path)
        record = references.get(ref["sha256"])
        if record:
            if record["account_key"] != self.account_key:
                raise ValueError("ElevenLabs credentials changed since reference upload")
            if not record.get("song_id"):
                raise ValueError("Prior ElevenLabs reference upload remains unresolved")
            return record["song_id"]
        index = location["id"]
        path = self.root / f"ref-{index}-{side}.wav"
        if digest(path.read_bytes()) != ref["sha256"]:
            raise ValueError("Local reference fingerprint changed")
        record = references[ref["sha256"]] = {
            "account_key": self.account_key,
            "submission_id": str(uuid4()),
            "submitted_at": time.time(),
            "status": "uploading",
        }
        save(self.references_path, references)
        try:
            record["song_id"] = self.transport.upload(path)
            record["status"] = "completed"
        except eleven.GlueProviderError as exc:
            record.update(status="failed", error=str(exc))
            raise
        finally:
            record["wall_seconds"] = round(time.time() - record["submitted_at"], 3)
            save(self.references_path, references)
        return record["song_id"]

    def prepare(self, location, seed):
        descriptor = location["descriptor"]
        target = descriptor.get("target")
        refs = location["sides"]
        ids = {side: self.reference_id(location, side) for side in refs}
        ms = {
            side: eleven._reference_ms(jobs, SimpleNamespace(side=side, **ref))
            for side, ref in refs.items()
        }
        if target:
            side = next(iter(refs))
            return eleven.build_boundary_compose_request(
                target=target,
                seed=seed,
                duration_ms=location["duration_ms"],
                song_id=ids[side],
                reference_ms=ms[side],
            )
        return eleven.build_compose_request(
            seed=seed,
            beats=descriptor["beats"],
            to_tempo_bpm=descriptor["toTempoBpm"],
            a_song_id=ids["A"],
            a_ref_ms=ms["A"],
            b_song_id=ids["B"],
            b_ref_ms=ms["B"],
        )

    def submit(self, attempt, request, path, checkpoint):
        if request["seed"] != attempt["seed"]:
            raise ValueError("Compose seed mismatch")
        self.transport.receipt = {}
        try:
            chunks = self.transport.compose(request)
            attempt.update(self.transport.receipt)
            checkpoint()
            raw_path, _, response_sha = eleven._stream_to_file(
                chunks,
                work_dir=self.root,
                max_bytes=eleven.MAX_RESPONSE_BYTES,
            )
            raw_path.replace(path)
            attempt["response_sha256"] = response_sha
        except eleven.GlueProviderError as exc:
            attempt.update(self.transport.receipt)
            attempt.update(
                status="ambiguous" if isinstance(exc, eleven.ProviderAmbiguous) else "failed",
                error=str(exc),
            )

    def recover(self, attempt, path, checkpoint):
        if not path.is_file() and attempt["status"] != "failed":
            attempt.update(
                status="ambiguous",
                error=attempt.get("error")
                or "Compose response unavailable locally and no provider lookup available",
            )


class GPU:
    def __init__(self, root, snapshot, provider, r2):
        self.root, self.provider, self.r2 = root, provider, r2
        self.prefix = snapshot["prefix"]
        self.endpoint = os.environ.get("RUNPOD_ENDPOINT_ID")
        if provider == "modal":
            self.sampler = ModalSampler(assert_environment("glue-production"))
        else:
            self.sampler = gpu.RunpodAPI(
                os.environ["RUNPOD_ENDPOINT_ID"], os.environ["RUNPOD_API_KEY"]
            )

    def prepare(self, location, seed):
        index = location["id"]
        montage = (self.root / f"montage-{index}.flac").read_bytes()
        guide = (self.root / f"guide-{index}.flac").read_bytes()
        settings = location["simdps"]
        expected = (settings["montage_sha256"], settings["guide_sha256"])
        if (digest(montage), digest(guide)) != expected:
            raise ValueError("SimDPS input fingerprint changed")
        if (gpu.MODEL_ID, gpu.STEPS, gpu.UPSTREAM_REVISION, gpu.CHECKPOINT_REVISION) != (
            settings["model"],
            settings["steps"],
            settings["upstream_revision"],
            settings["checkpoint_revision"],
        ):
            raise ValueError("Production SimDPS settings changed since snapshot")
        for retry in range(3):
            try:
                route, request = gpu.stage_inputs(
                    self.r2,
                    self.endpoint,
                    self.prefix,
                    (montage, guide, {**location["geometry"], "seed": seed}),
                )
                break
            except BotoCoreError:
                if retry == 2:
                    raise
                time.sleep(2**retry)
        return route, gpu.sign_request(
            self.r2, self.prefix, route, request, window_seconds=WINDOW_SECONDS
        )

    def submit(self, attempt, prepared, path, checkpoint):
        _, payload = prepared
        deadline = time.monotonic() + 15
        if self.provider == "modal":
            try:
                attempt["remote_id"] = self.sampler.submit(payload["input"], deadline)
            except (
                modal_error.AuthError,
                modal_error.NotFoundError,
                modal_error.InvalidError,
                modal_error.PermissionDeniedError,
            ) as exc:
                attempt.update(
                    status="failed", error=f"Modal submission rejected ({type(exc).__name__})"
                )
            except (TimeoutError, OSError, modal_error.Error):
                attempt.update(status="ambiguous", error="No Modal call ID")
        else:
            remote_id, rejected = gpu.submit_remote(
                self.sampler,
                json.dumps(payload).encode(),
                deadline,
            )
            attempt["remote_id"] = remote_id
            if rejected:
                attempt.update(status="failed", error="RunPod submission rejected")
            elif not remote_id:
                attempt.update(status="ambiguous", error="No RunPod job ID")

    def poll_status(self, attempt, deadline):
        remote = attempt.get("remote_id")
        if not remote:
            return None, {}
        if self.provider == "modal":
            status, reply = self.sampler.poll(remote, deadline)
            return status, {"output": reply} if reply else {}
        _, reply = self.sampler.call("GET", f"status/{remote}", deadline)
        return reply.get("status"), reply

    def recover(self, attempt, path, checkpoint):
        while True:
            route = attempt["route"]
            if not path.is_file():
                try:
                    raw = gpu.lookup_result(self.r2, route, time.monotonic() + 25)
                except (BotoCoreError, TimeoutError):
                    raw = None
                if raw is not None:
                    atomic_write(path, raw)
            status, reply = self.poll_status(attempt, time.monotonic() + 15)
            if status:
                attempt["provider_status"] = status
                attempt["provider_response"] = reply
                checkpoint()
            if status == "COMPLETED":
                response = reply.get("output")
                verify_gpu_response(route, response)
                if path.is_file():
                    return
            if status in gpu.TERMINAL and not path.is_file():
                terminal_at = attempt.setdefault("terminal_observed_at", time.time())
                if time.time() >= terminal_at + 30:
                    attempt.update(status="failed", error=f"{status} without verified audio")
                    return
                checkpoint()
            if path.is_file() and (not attempt.get("remote_id") or status in gpu.TERMINAL):
                return
            if time.time() >= attempt["submitted_at"] + WINDOW_SECONDS:
                if not path.is_file():
                    attempt.update(
                        status="ambiguous", error="No verified result by polling deadline"
                    )
                return
            time.sleep(POLL_SECONDS)


def verify_gpu_response(route, response):
    expected = {
        key: route[key]
        for key in (
            "submission_id",
            "seed",
            "a_frames",
            "fill_frames",
            "b_frames",
            "steps",
            "upstream_revision",
            "checkpoint_revision",
        )
    }
    expected.update(version=1, model_id=route["model"])
    if not isinstance(response, dict) or any(response.get(k) != v for k, v in expected.items()):
        raise ValueError("GPU response does not match submitted seed, geometry or model")


def read_wav(path):
    pcm, rate = sf.read(path, dtype="int16", always_2d=True)
    if rate != SAMPLE_RATE or pcm.shape[1] != 2:
        raise ValueError("Unexpected staged or reference audio format")
    return pcm


def stage_clip(root, location, attempt, raw_path, clip_path):
    refs = location["sides"]
    reference = {}
    context = {}
    for side, details in refs.items():
        file = root / f"ref-{location['id']}-{side}.wav"
        if digest(file.read_bytes()) != details["sha256"]:
            raise ValueError("Local reference fingerprint changed")
        pcm = read_wav(file)
        reference[side.lower()] = staging._mono(pcm)
        reference[f"{side.lower()}_seconds"] = details["seconds"]
        limit = 6 * SAMPLE_RATE
        context[side] = pcm[-limit:] if side == "A" else pcm[:limit]
    descriptor = location["descriptor"]
    backend = attempt["provider"]
    route = {**attempt.get("route", {}), "provider": backend}
    job = SimpleNamespace(from_item_id="A", to_item_id="B", provider_context_json=route)
    raw = raw_path.read_bytes()
    take = staging.prepare_staged_take(
        raw,
        job=job,
        descriptor=descriptor,
        items={},
        reference=staging.ReferenceAudio(**reference),
    )
    staged = staging.decode_stereo_pcm16(take.wav_bytes)
    if len(staged) != milliseconds_to_frames(location["duration_ms"]):
        raise ValueError("Staged output does not match the approved duration")
    empty = np.empty((0, 2), dtype=np.int16)
    left, right = context.get("A", empty), context.get("B", empty)
    combined = np.concatenate((left, staged, right))
    recorded = clip_path.with_suffix(".part")
    sf.write(recorded, combined, SAMPLE_RATE, format="WAV", subtype="PCM_16")
    if not np.array_equal(read_wav(recorded), combined):
        raise ValueError("Listening WAV did not preserve source samples")
    recorded.replace(clip_path)
    attempt.update(
        status="completed",
        error=None,
        clip=clip_path.name,
        fill_start=len(left),
        fill_end=len(left) + len(staged),
        sample_rate=SAMPLE_RATE,
        context_sha256=[digest(pcm.astype("<i2").tobytes()) for pcm in (left, right)],
        response_sha256=digest(raw),
        staging=take.metrics,
    )


def run_cell(root, provider, location, seed, client):
    key = cell_key(location, seed, provider)
    state_path = root / f"{key}.json"
    raw_path = root / f"{key}.pcm"
    attempt = read(state_path)

    def checkpoint():
        save(state_path, attempt)

    if attempt.get("status") in TERMINAL:
        return attempt
    if not attempt.get("submission_id"):
        attempt.update(provider=provider, seed=seed, status="preparing")
        try:
            prepared = client.prepare(location, seed)
        except Exception as exc:
            attempt.update(status="blocked", error=f"{type(exc).__name__}: {exc}")
            checkpoint()
            print(f"{key} blocked ({type(exc).__name__})", flush=True)
            return attempt
        route, request = ({}, prepared) if provider == "elevenlabs" else prepared
        attempt.update(
            status="submitted",
            submitted_at=time.time(),
            route=route,
            error=None,
            submission_id=route.get("submission_id") or str(uuid4()),
        )
        if provider == "elevenlabs":
            attempt["request"] = request
        checkpoint()
        try:
            client.submit(attempt, prepared, raw_path, checkpoint)
        except Exception as exc:
            attempt.update(status="ambiguous", error=f"{type(exc).__name__}: {exc}")
        checkpoint()

    try:
        if attempt["status"] != "failed":
            client.recover(attempt, raw_path, checkpoint)
        if raw_path.is_file() and attempt["status"] != "failed":
            stage_clip(root, location, attempt, raw_path, root / f"{key}.wav")
    except (gpu.InvalidResult, ValueError, jobs.GlueJobError) as exc:
        attempt.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    except Exception as exc:
        attempt.update(status="ambiguous", error=f"{type(exc).__name__}: {exc}")
    attempt["wall_seconds"] = round(time.time() - attempt["submitted_at"], 3)
    checkpoint()
    print(f"{key} {attempt['status']}", flush=True)
    return attempt


def run_provider(root, snapshot, provider, client, *, first_only=False):
    rows = matrix(snapshot)
    first = run_cell(root, provider, *rows[0], client)
    if first_only or (provider == "runpod" and first["status"] != "completed"):
        return
    if provider == "modal":
        # The deployed app allows two containers. Queue a second take while
        # the first is polling so the workers can serve back-to-back requests.
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [
                pool.submit(run_cell, root, provider, location, seed, client)
                for location, seed in rows[1:]
            ]
            for future in pending:
                future.result()
        return
    for location, seed in rows[1:]:
        run_cell(root, provider, location, seed, client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-only", action="store_true")
    mode.add_argument("--report-only", action="store_true")
    mode.add_argument("--first-only", action="store_true")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--env-file", type=Path, default=ENV_FILE)
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.report_only:
            from glue_provider_report import write_report

            write_report(root, read(root / "snapshot.json"))
            return
        load_env_file(
            args.env_file,
            keys=(
                *ENV_KEYS,
                "SOW_ELEVENLABS_API_KEY",
                "ELEVENLABS_API_KEY",
                "RUNPOD_ENDPOINT_ID",
                "RUNPOD_API_KEY",
                "MODAL_TOKEN_ID",
                "MODAL_TOKEN_SECRET",
                "SOW_GLUE_MODAL_ENVIRONMENT",
            ),
        )
        r2 = catalog_client()
        snapshot = prepare_snapshot(root, r2)
        if args.prepare_only:
            print(f"Prepared {len(matrix(snapshot))} listening rows", flush=True)
            return
        with ThreadPoolExecutor(max_workers=len(PROVIDERS)) as pool:
            runs = {}
            for provider in PROVIDERS:
                try:
                    client = (
                        ElevenLab(root)
                        if provider == "elevenlabs"
                        else GPU(
                            root,
                            snapshot,
                            provider,
                            r2,
                        )
                    )
                except (KeyError, ValueError, RuntimeError) as exc:
                    save(root / f"{provider}-setup.json", {"error": str(exc)})
                    continue
                (root / f"{provider}-setup.json").unlink(missing_ok=True)
                runs[provider] = pool.submit(
                    run_provider,
                    root,
                    snapshot,
                    provider,
                    client,
                    first_only=args.first_only,
                )
            for provider, future in runs.items():
                try:
                    future.result()
                except Exception as exc:
                    save(root / f"{provider}-setup.json", {"error": f"{type(exc).__name__}: {exc}"})
                    print(f"{provider} stopped ({type(exc).__name__})", flush=True)
        from glue_provider_report import write_report

        write_report(root, snapshot)
        if all(
            read(root / f"{cell_key(location, seed, provider)}.json").get("status") in TERMINAL
            for location, seed in matrix(snapshot)
            for provider in PROVIDERS
        ):
            try:
                cleanup_prefix(r2, snapshot["prefix"])
            except (BotoCoreError, ClientError) as exc:
                print(f"Temporary R2 prefix cleanup will rely on lifecycle ({type(exc).__name__})")


if __name__ == "__main__":
    main()
