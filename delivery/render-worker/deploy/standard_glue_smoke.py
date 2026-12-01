"""Synthetic Standard jobs and direct provider smokes using the shipped Glue contracts."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.request import urlopen
from uuid import uuid4

import modal
import numpy as np
import psycopg2
import soundfile as sf

from sow_render_worker import db, glue_jobs, glue_runpod as gpu
from sow_render_worker.r2_client import R2Client

from standard_glue_targets import require, wait_until


def r2_for(targets, version):
    env = targets.lambda_.configuration(version)["Environment"]["Variables"]
    return R2Client(
        env["SOW_R2_ENDPOINT_URL"],
        env["SOW_R2_ACCESS_KEY_ID"],
        env["SOW_R2_SECRET_ACCESS_KEY"],
        env["SOW_R2_BUCKET"],
        bounded=True,
    )


def wave(seconds, frequency):
    samples = np.arange(seconds * gpu.SAMPLE_RATE) / gpu.SAMPLE_RATE
    envelope = 0.6 + 0.4 * np.sin(2 * np.pi * 2 * samples)
    mono = envelope * (
        0.16 * np.sin(2 * np.pi * frequency * samples)
        + 0.08 * np.sin(4 * np.pi * frequency * samples)
    )
    return np.column_stack((mono, mono))


def upload(r2, key, body):
    r2.client.put_object(Bucket=r2.bucket_name, Key=key, Body=body, IfNoneMatch="*")


def delete_prefix(r2, prefix):
    paginator = r2.client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=r2.bucket_name, Prefix=f"{prefix}/"):
        objects = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
        if objects:
            result = r2.client.delete_objects(Bucket=r2.bucket_name, Delete={"Objects": objects})
            require(not result.get("Errors"), "Synthetic R2 cleanup failed")


def signed_output(r2, key, size):
    url = r2.generate_signed_url(key, expires_in_seconds=60)
    with urlopen(url, timeout=20) as response:
        data = response.read(size + 1)
    require(len(data) == size, "Signed R2 output has the wrong byte length")
    return data


def verify_seam(r2, attempt, diagnostics):
    geometry = {k: attempt[k] for k in ("a_frames", "fill_frames", "b_frames")}
    require(
        all(diagnostics[k] == value for k, value in geometry.items())
        and diagnostics["submission_id"] == attempt["submission_id"]
        and diagnostics["model_load_seconds"] > 0,
        "GPU smoke returned unexpected audio geometry or model diagnostics",
    )
    data = gpu.lookup_result(r2, attempt, time.monotonic() + 30)
    require(data is not None, "GPU smoke did not write its signed R2 result")
    downloaded = signed_output(r2, attempt["result_key"], len(data))
    require(
        hashlib.sha256(data).digest() == hashlib.sha256(downloaded).digest(),
        "Signed R2 seam checksum did not match the verified PCM",
    )


def modal_result(targets, remote_id, timeout):
    return modal.FunctionCall.from_id(remote_id, client=targets.modal.client).get(timeout=timeout)


def runpod_result(targets, remote_id, timeout):
    api = gpu.RunpodAPI(targets.runpod.endpoint, targets.runpod.runtime_token)

    def poll():
        status, output = gpu.read_status(api, remote_id, time.monotonic() + 15)
        if status == "COMPLETED":
            return output
        require(status not in {"FAILED", "CANCELLED", "TIMED_OUT"}, "RunPod synthetic call failed")
        return None

    return wait_until(poll, timeout, "RunPod synthetic call timed out")


def provider_smoke(targets, version, provider, expected_modal_tag=None):
    r2 = r2_for(targets, version)
    prefix = f"glue-simdps-tmp/release-smoke/{uuid4()}"
    side = 2 * gpu.SAMPLE_RATE
    montage = np.concatenate((wave(2, 220), np.zeros((side, 2)), wave(2, 330)))
    audio = (
        gpu.encode_flac(montage, "PCM_16"),
        gpu.encode_flac(wave(14, 330), "PCM_24"),
        {
            "a_frames": side,
            "fill_frames": side,
            "b_frames": side,
            "guide_frames": 14 * gpu.SAMPLE_RATE,
            "seed": 42,
            "search_source": "instrumental_stem",
        },
    )
    try:
        attempt, request = gpu.stage_inputs(r2, targets.runpod.endpoint, prefix, audio)
        payload = gpu.sign_request(r2, prefix, attempt, request, window_seconds=1800)
        if provider == "modal":
            call = targets.modal.sampler().spawn(payload["input"])
            diagnostics = call.get(timeout=960)
            if expected_modal_tag:
                require(
                    diagnostics["release_tag"] == expected_modal_tag,
                    "Modal runtime did not attest to the candidate image and source",
                )
        else:
            api = gpu.RunpodAPI(targets.runpod.endpoint, targets.runpod.runtime_token)
            remote_id, rejected = gpu.submit_remote(
                api, json.dumps(payload).encode(), time.monotonic() + 20
            )
            require(remote_id and not rejected, "RunPod rejected synthetic smoke")
            diagnostics = runpod_result(targets, remote_id, 960)
        verify_seam(r2, attempt, diagnostics)
    finally:
        delete_prefix(r2, prefix)


@contextmanager
def synthetic_job(dsn, r2):
    """Provision disposable catalog, arrangement, reservation and input objects in staging."""
    label = uuid4().hex
    songset_id = f"release-smoke-{label}"
    job_id, take_id, attempt_id, reservation = (str(uuid4()) for _ in range(4))
    item_ids = [f"{songset_id}-{index}" for index in range(2)]
    now = datetime.now(timezone.utc)
    hashes = [hashlib.sha256(f"{label}-{index}".encode()).hexdigest() for index in range(2)]
    prefixes = [digest[:16] for digest in hashes]
    section = {"label": "Verse", "start": 0, "end": 16}
    arrangement = json.dumps(
        {
            "version": 1,
            "steps": [
                {
                    "sectionIndex": 0,
                    "label": "Verse",
                    "startSeconds": 0,
                    "endSeconds": 16,
                    "manualBounds": True,
                }
            ],
        }
    )
    user_id = None
    with closing(psycopg2.connect(dsn, connect_timeout=10)) as conn:
        try:
            with conn, conn.cursor() as cursor:
                cursor.execute(
                    'INSERT INTO "user" (name,email) VALUES (%s,%s) RETURNING id',
                    ("Standard Glue release smoke", f"{label}@release.invalid"),
                )
                user_id = cursor.fetchone()[0]
                cursor.execute(
                    "INSERT INTO songs (id,title,source_url,scraped_at) VALUES "
                    "(%s,'Synthetic release audio','https://example.invalid',%s)",
                    (songset_id, now.date().isoformat()),
                )
                cursor.execute(
                    "INSERT INTO songsets (id,user_id,name) VALUES (%s,%s,%s)",
                    (songset_id, user_id, "Standard Glue release smoke"),
                )
                for index, (digest, prefix) in enumerate(zip(hashes, prefixes, strict=True)):
                    pcm = wave(16, 220 + index * 110)
                    wav = io.BytesIO()
                    sf.write(wav, pcm, gpu.SAMPLE_RATE, format="WAV", subtype="PCM_16")
                    mp3 = subprocess.run(
                        [
                            "ffmpeg",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-f",
                            "wav",
                            "-i",
                            "pipe:0",
                            "-f",
                            "mp3",
                            "pipe:1",
                        ],
                        input=wav.getvalue(),
                        capture_output=True,
                        check=True,
                    ).stdout
                    upload(r2, f"{prefix}/audio.mp3", mp3)
                    upload(r2, f"{prefix}/stems/instrumental.flac", gpu.encode_flac(pcm, "PCM_24"))
                    cursor.execute(
                        "INSERT INTO recordings (content_hash,hash_prefix,song_id,original_filename,"
                        "file_size_bytes,imported_at,duration_seconds,tempo_bpm,sections,beats) "
                        "VALUES (%s,%s,%s,'smoke.mp3',%s,%s,16,120,%s,%s)",
                        (
                            digest,
                            prefix,
                            songset_id,
                            len(mp3),
                            now.isoformat(),
                            json.dumps([section]),
                            json.dumps([i / 2 for i in range(32)]),
                        ),
                    )
                    cursor.execute(
                        "INSERT INTO songset_items (id,songset_id,song_id,position,"
                        "recording_hash_prefix,arrangement_steps,updated_at) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s)",
                        (item_ids[index], songset_id, songset_id, index, prefix, arrangement, now),
                    )
                inputs = glue_jobs._rebuild_junction(
                    db.read_songset_items_for_glue(conn, songset_id),
                    SimpleNamespace(
                        from_item_id=item_ids[0],
                        to_item_id=item_ids[1],
                        descriptor_json='{"beats":4}',
                    ),
                )
                cursor.execute(
                    "INSERT INTO glue_jobs (id,user_id,songset_id,from_item_id,to_item_id,"
                    "client_request_id,mode,version_number,descriptor_key,descriptor_json,"
                    "expected_from_updated_at,expected_to_updated_at,phase,active,dispatch_state,"
                    "attempt_id,pending_take_id,take_ordinal,seed,paid_reservation_id,"
                    "paid_reservation_state) VALUES (%s,%s,%s,%s,%s,%s,'standard',1,%s,%s,%s,%s,"
                    "'queued',true,'dispatched',%s,%s,1,42,%s,'reserved')",
                    (
                        job_id,
                        user_id,
                        songset_id,
                        *item_ids,
                        job_id,
                        inputs.descriptor_key,
                        inputs.canonical_json,
                        now,
                        now,
                        attempt_id,
                        take_id,
                        reservation,
                    ),
                )
                cursor.execute(
                    "INSERT INTO glue_paid_attempts (id,user_id,glue_job_id,mode,state) "
                    "VALUES (%s,%s,%s,'standard','reserved')",
                    (reservation, user_id, job_id),
                )
            yield SimpleNamespace(conn=conn, id=job_id, user_id=user_id, songset_id=songset_id)
        finally:
            if user_id is not None:
                with conn, conn.cursor() as cursor:
                    cursor.execute('DELETE FROM "user" WHERE id = %s', (user_id,))
                    cursor.execute("DELETE FROM recordings WHERE content_hash = ANY(%s)", (hashes,))
                    cursor.execute("DELETE FROM songs WHERE id = %s", (songset_id,))
                delete_prefix(r2, f"glue-simdps-tmp/{user_id}/{job_id}")
                delete_prefix(r2, f"glue-simdps-tmp/staged/{user_id}/jobs/{job_id}")
                delete_prefix(r2, f"glues/{user_id}")
            for prefix in prefixes:
                delete_prefix(r2, prefix)


def invoke(targets, version, job, mode):
    event = {
        "Records": [
            {
                "messageId": job.id,
                "body": json.dumps(
                    {
                        "kind": "glue.generate",
                        "jobId": job.id,
                        "userId": job.user_id,
                        "songsetId": job.songset_id,
                        "mode": mode,
                    }
                ),
            }
        ]
    }
    result = targets.lambda_.invoker.invoke(
        FunctionName=targets.lambda_.name,
        Qualifier=version,
        Payload=json.dumps(event).encode(),
    )
    with closing(result["Payload"]) as payload:
        response = json.load(payload)
    require(
        not result.get("FunctionError")
        and not response.get("batchItemFailures")
        and response.get("statusCode") == 200
        and result["ExecutedVersion"] == version,
        f"Staging Lambda {mode} failed",
    )


def read_job(job):
    with job.conn:
        row = db.get_glue_job(job.conn, job.id, job.user_id)
    require(
        row is not None and row.phase not in {"failed", "cancelled"},
        f"Synthetic Standard job failed ({row.error_code if row else 'missing-job'})",
    )
    return row


def staging_job(targets, version, r2, *, fallback, modal_tag):
    with synthetic_job(targets.settings["database_url"], r2) as job:
        invoke(targets, version, job, "generate")
        # Keep the sweeper from claiming this fixture before the injected R2 miss.
        # This lock is on a single disposable staging job.
        with job.conn, job.conn.cursor() as cursor:
            cursor.execute("SELECT id FROM glue_jobs WHERE id = %s FOR UPDATE", (job.id,))
            (attempt,) = db.get_glue_job(job.conn, job.id, job.user_id).provider_context_json[
                "attempts"
            ]
            require(
                attempt["provider"] == "modal" and attempt["remote_id"],
                "Staging Lambda did not submit Standard to Modal first",
            )
            output = modal_result(targets, attempt["remote_id"], 960)
            if modal_tag:
                require(
                    output["release_tag"] == modal_tag, "Staging Modal runtime tag did not match"
                )
            verify_seam(r2, attempt, output)
            if fallback:
                # The candidate Lambda sees a completed Modal call with a missing result.
                # The isolated fixture advances through the real missing-result fallback.
                r2.client.delete_object(Bucket=r2.bucket_name, Key=attempt["result_key"])
        poll(targets, version, job)
        if fallback:

            def submitted_fallback():
                attempts = read_job(job).provider_context_json["attempts"]
                return attempts if len(attempts) == 2 and attempts[-1]["remote_id"] else None

            modal_attempt, attempt = wait_until(
                submitted_fallback,
                90,
                "RunPod fallback was not submitted",
                interval=2,
            )
            require(
                modal_attempt["failure"] == "missing-result"
                and attempt["provider"] == "runpod"
                and attempt["remote_id"],
                "Staging Lambda did not fall back to RunPod after Modal's missing result",
            )
            output = runpod_result(targets, attempt["remote_id"], 960)
            verify_seam(r2, attempt, output)
            poll(targets, version, job)

        def ready_take():
            row = read_job(job)
            if row.phase == "ready":
                return row.resulting_take_id
            if row.phase == "staging" and row.heartbeat_at is None:
                invoke(targets, version, job, "staging")
            return None

        take_id = wait_until(ready_take, 90, "Synthetic Standard job is not ready", interval=2)
        with job.conn, job.conn.cursor() as cursor:
            cursor.execute(
                "SELECT r2_key, audio_bytes, metrics_json, seconds FROM glue_takes "
                "WHERE id = %s AND status = 'ready'",
                (take_id,),
            )
            key, size, metrics, seconds = cursor.fetchone()
        data = signed_output(r2, key, size)
        require(
            hashlib.sha256(data).hexdigest() == json.loads(metrics)["audioSha256"],
            "Published staging WAV checksum did not match",
        )
        info = sf.info(io.BytesIO(data))
        require(
            (info.format, info.subtype, info.channels, info.samplerate, info.frames)
            == ("WAV", "PCM_16", 2, gpu.SAMPLE_RATE, round(seconds * gpu.SAMPLE_RATE)),
            "Published staging WAV geometry did not match",
        )


def poll(targets, version, job):
    with job.conn, job.conn.cursor() as cursor:
        cursor.execute(
            "UPDATE glue_jobs SET next_poll_at = now() "
            "WHERE id = %s AND active AND heartbeat_at IS NULL",
            (job.id,),
        )
    invoke(targets, version, job, "poll")


def verify_staging(targets, version, modal_tag):
    r2 = r2_for(targets, version)
    wait_until(lambda: targets.modal.idle(cold=True), 900, "Staging Modal did not scale to zero")
    staging_job(targets, version, r2, fallback=False, modal_tag=modal_tag)
    wait_until(lambda: targets.runpod.idle(cold=True), 900, "Staging RunPod did not scale to zero")
    staging_job(targets, version, r2, fallback=True, modal_tag=modal_tag)
