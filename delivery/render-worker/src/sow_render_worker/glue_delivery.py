"""Durable asynchronous provider delivery for Glue jobs.

Standard is ``modal -> runpod``: generate persists a complete v4 route and
submission intent, submits Modal once, then returns. Every later ``poll`` reads
the deterministic R2 result first, then one nonblocking provider status, and
finally advances at most one provider. ElevenLabs is never reachable from
Standard. Fast keeps the legacy synchronous ElevenLabs upload/compose/stage
path once and never submits a GPU provider.

Legacy v2/v3 cascade routes are salvage-only: a persisted verified raw result
is promoted and staged; otherwise the job fails free. No provider is submitted.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from uuid import uuid4

from modal import exception as modal_error
from botocore.exceptions import ClientError

from sow_render_worker import db, glue_jobs as spine
from sow_render_worker import glue_modal
from sow_render_worker import glue_runpod as gpu
from sow_render_worker.glue_excerpts import GlueAudioUnavailable
from sow_render_worker.glue_modal import ModalSampler
from sow_render_worker.glue_provider import (
    MAX_RESPONSE_BYTES,
    R2RawResponseStore,
    raw_response_key,
)
from sow_render_worker.glue_staging import finalize_staging
from sow_render_worker.r2_client import create_r2_client_from_env

PROVIDER_ORDERS = {
    "standard": ("modal", "runpod"),
    "fast": ("elevenlabs",),
}
PROVIDER_SECONDS = 1800
POLL_INTERVAL_SECONDS = 60
RUNPOD_EXECUTION_SECONDS = 300
MODAL_STARTUP_SECONDS = 600
RUNPOD_STARTUP_SECONDS = 600
PRESIGN_SECONDS = 3600
SIMDPS_STALE_SECONDS = PROVIDER_SECONDS + MODAL_STARTUP_SECONDS + 300
POLICY = "async-providers-v2"

IO_SECONDS = 10
SUBMIT_SECONDS = 15


class OwnershipLost(Exception):
    """The delivery no longer owns the job's heartbeat."""


def _now_epoch() -> float:
    return time.time()


def _due() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=POLL_INTERVAL_SECONDS)


def _deadline(lambda_context: Any, cap: float) -> float:
    left = spine._remaining_ms(lambda_context)
    if left is None:
        return time.monotonic() + cap
    return time.monotonic() + max(0.5, min(cap, left / 1000.0 - 5.0))


def _r2() -> Any:
    return create_r2_client_from_env(bounded=True)


def _prefix(job: Any) -> str:
    return f"glue-simdps-tmp/{job.user_id}/{job.id}"


def _job_route(job: Any) -> dict[str, Any]:
    route = job.provider_context_json or {}
    return route if isinstance(route, dict) else {}


def _attempts(route: dict[str, Any]) -> list[dict[str, Any]]:
    attempts = route.get("attempts")
    return attempts if isinstance(attempts, list) else []


def _current_attempt(route: dict[str, Any]) -> Optional[dict[str, Any]]:
    attempts = _attempts(route)
    return attempts[-1] if attempts else None


def _base_attempt(upload: dict[str, Any], provider: str, environment: str | None) -> dict[str, Any]:
    prefix = str(upload["montage_key"]).rsplit("/", 2)[0]
    return {
        "provider": provider,
        "status": "submitted",
        "submission_id": upload["submission_id"],
        "remote_id": None,
        "submitted_epoch": _now_epoch(),
        "deadline_epoch": _now_epoch() + PROVIDER_SECONDS,
        "result_key": upload["result_key"],
        "input_prefix": prefix,
        "guide_key": upload["guide_key"],
        "guide_sha256": upload["guide_sha256"],
        "guide_frames": upload["guide_frames"],
        "montage_key": upload["montage_key"],
        "montage_sha256": upload["montage_sha256"],
        "a_frames": upload["a_frames"],
        "fill_frames": upload["fill_frames"],
        "b_frames": upload["b_frames"],
        "model": upload["model"],
        "steps": upload.get("steps"),
        "upstream_revision": upload["upstream_revision"],
        "checkpoint_revision": upload["checkpoint_revision"],
        "search_source": upload["search_source"],
        "modal_environment": environment,
        "policy": {},
    }


def _next_attempt(
    previous: dict[str, Any], provider: str, job: Any, environment: str | None
) -> dict[str, Any]:
    """A new submission id reuses the already-uploaded canonical inputs."""
    attempt = dict(previous)
    attempt["provider"] = provider
    attempt["status"] = "submitted"
    attempt["submission_id"] = str(uuid4())
    attempt["remote_id"] = None
    attempt["submitted_epoch"] = _now_epoch()
    attempt["deadline_epoch"] = _now_epoch() + PROVIDER_SECONDS
    attempt["result_key"] = f"{_prefix(job)}/{attempt['submission_id']}/seam.pcm"
    attempt["modal_environment"] = environment
    attempt["policy"] = {}
    attempt.pop("failure", None)
    attempt.pop("finished_epoch", None)
    return attempt


def _new_route(job: Any, mode: str, providers: tuple[str, ...]) -> dict[str, Any]:
    return {
        "v": 4,
        "mode": mode,
        "policy": POLICY,
        "providers": list(providers),
        "seed": job.seed,
        "attempts": [],
    }


def _request_for(attempt: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": 1,
        "submission_id": attempt["submission_id"],
        "seed": attempt.get("seed") if "seed" in attempt else None,
        "a_frames": attempt["a_frames"],
        "fill_frames": attempt["fill_frames"],
        "b_frames": attempt["b_frames"],
        "guide_frames": attempt["guide_frames"],
        "montage_sha256": attempt["montage_sha256"],
        "guide_sha256": attempt["guide_sha256"],
    }


def _payload_for(r2: Any, job: Any, attempt: dict[str, Any]) -> dict[str, Any]:
    request = _request_for(attempt)
    request = {key: value for key, value in request.items() if value is not None}
    payload = gpu.sign_request(
        r2, _prefix(job), attempt, request, window_seconds=PROVIDER_SECONDS
    )
    attempt["result_key"] = attempt.get("result_key") or payload["input"].get("result_key")
    attempt["policy"] = payload["policy"] if attempt["provider"] == "runpod" else {}
    return payload


def _modal_environment(attempt: Optional[dict[str, Any]] = None) -> str:
    saved = attempt.get("modal_environment") if attempt else None
    try:
        return glue_modal.assert_environment(saved)
    except glue_modal.ModalEnvironmentError as exc:
        raise spine.GlueConfigurationError(str(exc)) from exc


def _standard_config() -> tuple[str, Any, str]:
    environment = _modal_environment()
    endpoint, r2 = gpu.check_config()
    return endpoint, r2, environment


def _submit_provider(
    job: Any,
    attempt: dict[str, Any],
    r2: Any,
    lambda_context: Any,
    log: Callable[..., None],
) -> tuple[Optional[str], bool]:
    """Submit one provider once and return its remote id (never wait)."""
    payload = _payload_for(r2, job, attempt)
    deadline = _deadline(lambda_context, SUBMIT_SECONDS)
    provider = attempt["provider"]
    if provider == "modal":
        sampler = ModalSampler(_modal_environment(attempt))
        try:
            remote_id = sampler.submit(payload["input"], deadline)
        except (
            modal_error.AuthError,
            modal_error.NotFoundError,
            modal_error.InvalidError,
            modal_error.PermissionDeniedError,
        ):
            log("glue.provider.fallback", provider="modal", reason="submission-rejected")
            return None, True
        except (TimeoutError, OSError, modal_error.Error):
            log("glue.provider.ambiguous", provider="modal", reason="missing-remote-id")
            return None, False
    else:
        api = gpu.RunpodAPI(attempt.get("endpoint_id") or os.environ.get("RUNPOD_ENDPOINT_ID", ""),
                            os.environ.get("RUNPOD_API_KEY"))
        remote_id, rejected = gpu.submit_remote(
            api, json.dumps(payload).encode(), deadline
        )
        if rejected:
            log("glue.provider.fallback", provider="runpod", reason="submission-rejected")
            return None, True
        if remote_id is None:
            log("glue.provider.ambiguous", provider="runpod", reason="missing-remote-id")
    if remote_id:
        attempt["remote_id"] = remote_id
        log(
            "glue.provider.submitted",
            provider=provider,
            submissionId=attempt.get("submission_id"),
            searchSource=attempt.get("search_source"),
        )
    return remote_id, False


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def generate_standard(
    conn: Any,
    job: Any,
    log: Callable[..., None],
    *,
    lambda_context: Any = None,
    asset_fetcher: Any = None,
) -> None:
    """Prepare canonical inputs, persist v4 intent, submit Modal, return."""
    if job.provider_contacted:
        # A recovered invocation must never submit a second provider request.
        poll(conn, job, log, lambda_context=lambda_context, asset_fetcher=asset_fetcher)
        return
    endpoint, r2, environment = _standard_config()
    work_dir = spine._make_work_dir(job)
    try:
        spine._heartbeat(conn, job, log, stage="preparing")
        try:
            inputs = spine.current_inputs(conn, job)
        except spine._StaleJunction as exc:
            spine.finish_stale(conn, job, log, reason=str(exc))
            return

        bounded_assets = asset_fetcher or gpu.PreparationAssets(r2, work_dir, lambda_context)
        local_options = {
            "local_only": True,
            "preparation_time": lambda: gpu.preparation_time(lambda_context),
        }
        excerpts: list[Any] = []
        for side in ("A", "B"):
            if side not in spine.reference_sides(job):
                excerpts.append(None)
                continue
            excerpt = spine._prepare_side(
                conn, job, inputs, side=side, asset_fetcher=bounded_assets,
                work_dir=work_dir, log=log, **local_options,
            )
            if excerpt.rejection_code:
                raise spine.GlueJobError(excerpt.rejection_code, "none", "Recording was rejected")
            excerpts.append(excerpt)
            spine._heartbeat(conn, job, log, stage=f"local-excerpt-{side.lower()}")

        audio, reason = gpu.prepare_audio(
            job, inputs, *excerpts, r2, work_dir, bounded_assets, lambda_context
        )
        if audio is None:
            raise spine.GlueJobError(
                spine.GLUE_JUNCTION_AUDIO_UNAVAILABLE, "none", reason or "unsupported-window"
            )
        upload, _request = gpu.stage_inputs(
            r2, endpoint, _prefix(job), audio,
            check_time=lambda: gpu.preparation_time(lambda_context),
        )
        attempt = _base_attempt(upload, "modal", environment)
        attempt["endpoint_id"] = endpoint
        attempt["seed"] = job.seed
        route = _new_route(job, "standard", PROVIDER_ORDERS["standard"])
        route["attempts"].append(attempt)
        spine._heartbeat(conn, job, log, stage="intent")
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise

    try:
        saved = spine._free_retry(
            lambda: db.record_provider_contact(
                conn, job.id, job.user_id, "compose", route,
                claim_heartbeat=job.heartbeat_at, verify_junction=True,
                next_poll_at=_due(),
            ),
            label="persist_standard_intent", log=log,
        )
        if not saved:
            log("glue.provider.contact.lost", phase=job.phase)
            return
        job.provider_contacted = True
        job.provider_context_json = route
        job.phase = "composing"
        remote_id, rejected = _submit_provider(job, attempt, r2, lambda_context, log)
        if remote_id is None and rejected:
            attempt["status"] = "failed"
            attempt["failure"] = "submission-rejected"
            attempt["finished_epoch"] = _now_epoch()
            _advance_provider(conn, job, route, r2, lambda_context, log, "submission-rejected")
            return
        if not _save_idle(conn, job, route, log):
            raise OwnershipLost
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def generate_fast(
    conn: Any,
    job: Any,
    log: Callable[..., None],
    *,
    lambda_context: Any = None,
    provider_stage: Optional[Callable[..., None]] = None,
    asset_fetcher: Any = None,
) -> None:
    """The existing synchronous ElevenLabs path; never submits any GPU."""
    if job.provider_contacted and not spine._has_durable_provider_success(job):
        # After contact with no durable raw response, never compose twice.
        spine._finish_terminal(
            conn, job, phase="failed", code=spine.GLUE_PROVIDER_UNKNOWN,
            retry_kind="free", detail="Fast provider outcome is unknown",
            release=True, log=log, event="glue.provider.ambiguous",
        )
        return

    work_dir = spine._make_work_dir(job)
    try:
        spine._heartbeat(conn, job, log, stage="preparing")
        try:
            inputs = spine.current_inputs(conn, job)
        except spine._StaleJunction as exc:
            spine.finish_stale(conn, job, log, reason=str(exc))
            return

        stage = spine._resolve_provider_stage(provider_stage, lambda_context=lambda_context)
        if asset_fetcher is None:
            from sow_render_worker.asset_fetcher import AssetFetcher

            asset_fetcher = AssetFetcher()
            initializer = getattr(asset_fetcher, "initialize", None)
            if callable(initializer):
                initializer()

        excerpts: dict[str, Any] = {}
        for side in spine.reference_sides(job):
            excerpts[side] = spine._prepare_side(
                conn, job, inputs, side=side, asset_fetcher=asset_fetcher,
                work_dir=work_dir, log=log,
            )
            spine._heartbeat(conn, job, log, stage=f"excerpt-{side.lower()}")
        a_excerpt, b_excerpt = excerpts.get("A"), excerpts.get("B")
        if any(excerpt and excerpt.rejection_code for excerpt in excerpts.values()):
            raise spine.GlueJobError(
                next(e.rejection_code for e in excerpts.values() if e and e.rejection_code),
                "none",
                "Recording was rejected",
            )

        pending_uploads = sum(
            not excerpt.elevenlabs_song_id for excerpt in excerpts.values()
        )
        spine.require_deadline(lambda_context, "upload", pending_uploads=pending_uploads)

        route = _new_route(job, "fast", PROVIDER_ORDERS["fast"])
        attempt = {
            "provider": "elevenlabs",
            "status": "submitted",
            "submission_id": str(uuid4()),
            "remote_id": None,
            "submitted_epoch": _now_epoch(),
            "deadline_epoch": _now_epoch() + PROVIDER_SECONDS,
            "result_key": raw_response_key(job),
            "model": "music_v2_5",
            "a_seconds": a_excerpt.seconds if a_excerpt else 0,
            "b_seconds": b_excerpt.seconds if b_excerpt else 0,
            "modal_environment": None,
            "policy": {},
        }
        route["attempts"].append(attempt)
        saved = spine._free_retry(
            lambda: db.record_provider_contact(
                conn, job.id, job.user_id, "upload-a", route,
                claim_heartbeat=job.heartbeat_at, verify_junction=True,
            ),
            label="persist_fast_intent", log=log,
        )
        if not saved:
            log("glue.provider.contact.lost", phase=job.phase)
            return
        job.provider_contacted = True
        job.provider_context_json = route
        job.phase = "uploading"
        spine._heartbeat(conn, job, log, stage="uploading")
        stage(job, conn, a_excerpt=a_excerpt, b_excerpt=b_excerpt,
              work_dir=work_dir, log_event=log)
    except GlueAudioUnavailable as exc:
        raise spine.GlueJobError(
            spine.GLUE_AUDIO_UNAVAILABLE, "free", str(exc)
        ) from exc
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    current = db.get_glue_job(conn, job.id, job.user_id)
    if current is None:
        return
    if not spine._has_durable_provider_success(current):
        spine._finish_terminal(
            conn, current, phase="failed", code=spine.GLUE_PROVIDER_UNKNOWN,
            retry_kind="free", detail="Fast provider stage returned no durable response",
            release=True, log=log, event="glue.provider.ambiguous",
        )
        return
    attempt["status"] = "completed"
    route["attempts"][-1] = attempt
    if not db.save_glue_route(
        conn, current, route, expected_heartbeat=current.heartbeat_at,
        raw=(current.raw_response_r2_key, current.raw_response_sha256, current.raw_response_bytes),
    ):
        raise OwnershipLost
    staging(conn, current, log, lambda_context=lambda_context, asset_fetcher=asset_fetcher)


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


def _save_idle(conn: Any, job: Any, route: dict[str, Any], log: Callable[..., None]) -> bool:
    """Commit one idle schedule: next poll in 60 s, no live heartbeat."""
    return db.save_glue_route(
        conn, job, route, expected_heartbeat=job.heartbeat_at,
        next_poll_at=_due(), heartbeat_null=True,
    )


def _save_idle_current(
    conn: Any, job: Any, route: dict[str, Any], log: Callable[..., None]
) -> bool:
    current = db.get_glue_job(conn, job.id, job.user_id)
    if current is None or not current.active:
        return False
    return _save_idle(conn, current, route, log)


def poll(
    conn: Any,
    job: Any,
    log: Callable[..., None],
    *,
    lambda_context: Any = None,
    asset_fetcher: Any = None,
) -> None:
    """One durable poll pass: R2 result first, then one provider status read."""
    if spine._has_durable_provider_success(job):
        staging(conn, job, log, lambda_context=lambda_context, asset_fetcher=asset_fetcher)
        return

    route = _job_route(job)
    if route.get("v") == 4 and route.get("mode") == "fast":
        if job.provider_contacted:
            spine._finish_terminal(
                conn, job, phase="failed", code=spine.GLUE_PROVIDER_UNKNOWN,
                retry_kind="free", detail="Fast provider outcome is unknown",
                release=True, log=log, event="glue.provider.ambiguous",
            )
            return
        generate_fast(conn, job, log, lambda_context=lambda_context,
                      asset_fetcher=asset_fetcher)
        return
    if route.get("v") == 4:
        _poll_standard(conn, job, log, route, lambda_context=lambda_context,
                       asset_fetcher=asset_fetcher)
        return
    if route.get("provider") == "cascade" and route.get("version") in (2, 3):
        salvage_legacy(conn, job, log, lambda_context=lambda_context,
                       asset_fetcher=asset_fetcher)
        return
    if route:
        salvage_legacy(conn, job, log, lambda_context=lambda_context,
                       asset_fetcher=asset_fetcher)
        return
    spine._finish_terminal(
        conn, job, phase="failed", code=spine.GLUE_PROVIDER_UNKNOWN,
        retry_kind="free", detail="No durable provider route",
        release=True, log=log, event="glue.provider.ambiguous",
    )


def _poll_standard(
    conn: Any,
    job: Any,
    log: Callable[..., None],
    route: dict[str, Any],
    *,
    lambda_context: Any,
    asset_fetcher: Any,
) -> None:
    attempts = _attempts(route)
    attempt = attempts[-1] if attempts else None
    if attempt is None:
        _advance_provider(conn, job, route, _r2(), lambda_context, log, "missing-attempt")
        return

    r2 = _r2()
    # Result first: a valid object is authoritative even when status is lost.
    try:
        data = gpu.lookup_result(r2, attempt, _deadline(lambda_context, IO_SECONDS))
    except gpu.InvalidResult:
        _attempt_failed(conn, job, route, r2, attempt, lambda_context, log, "invalid-audio")
        return
    except Exception:
        if not _save_idle(conn, job, route, log):
            raise OwnershipLost
        return
    if data is not None:
        _promote_and_stage(
            conn, job, route, attempt, data, r2, lambda_context, asset_fetcher, log
        )
        return

    if attempt.get("status") == "failed":
        _advance_provider(conn, job, route, r2, lambda_context, log,
                          attempt.get("failure") or "provider-failed")
        return

    now = _now_epoch()
    deadline_epoch = float(attempt.get("deadline_epoch") or 0)
    remote_id = attempt.get("remote_id")
    if remote_id and now < deadline_epoch:
        status = _read_provider_status(job, attempt, lambda_context)
        if status in ("COMPLETED", "completed", "succeeded"):
            data = _final_lookup(r2, attempt, lambda_context)
            if data is not None:
                _promote_and_stage(
                    conn, job, route, attempt, data, r2, lambda_context,
                    asset_fetcher, log,
                )
                return
            _attempt_failed(conn, job, route, r2, attempt, lambda_context, log,
                            "missing-result")
            return
        if status is not None and status in {
            "FAILED", "CANCELLED", "CANCELED", "TIMED_OUT", "TIMEOUT",
            "failed", "cancelled", "canceled", "timed_out", "timeout",
        }:
            _attempt_failed(conn, job, route, r2, attempt, lambda_context, log,
                            f"remote-{str(status).lower()}")
            return
        if not _save_idle(conn, job, route, log):
            raise OwnershipLost
        return

    # Deadline reached, or no remote id: one final durability check, cancel,
    # then advance at most one provider.
    _cancel_remote(attempt, lambda_context)
    data = _final_lookup(r2, attempt, lambda_context)
    if data is not None:
        _promote_and_stage(
            conn, job, route, attempt, data, r2, lambda_context, asset_fetcher, log
        )
        return
    _attempt_failed(conn, job, route, r2, attempt, lambda_context, log, "timeout")


def _read_provider_status(
    job: Any, attempt: dict[str, Any], lambda_context: Any
) -> Optional[str]:
    remote_id = attempt.get("remote_id")
    if not remote_id:
        return None
    deadline = _deadline(lambda_context, IO_SECONDS)
    if attempt["provider"] == "modal":
        try:
            sampler = ModalSampler(_modal_environment(attempt))
            status, _output = sampler.poll(remote_id, deadline)
            return status
        except spine.GlueConfigurationError:
            raise
        except Exception:
            return None
    api = gpu.RunpodAPI(attempt.get("endpoint_id") or os.environ.get("RUNPOD_ENDPOINT_ID", ""),
                        os.environ.get("RUNPOD_API_KEY"))
    try:
        status, _output = gpu.read_status(api, remote_id, deadline)
        return status
    except Exception:
        return None


def _final_lookup(r2: Any, attempt: dict[str, Any], lambda_context: Any) -> Optional[bytes]:
    try:
        return gpu.lookup_result(r2, attempt, _deadline(lambda_context, IO_SECONDS))
    except gpu.InvalidResult:
        return None
    except Exception:
        return None


def _cancel_remote(attempt: dict[str, Any], lambda_context: Any) -> None:
    remote_id = attempt.get("remote_id")
    if not remote_id:
        return
    deadline = _deadline(lambda_context, IO_SECONDS)
    try:
        if attempt["provider"] == "modal":
            ModalSampler(_modal_environment(attempt)).cancel(
                remote_id, deadline
            )
        else:
            api = gpu.RunpodAPI(os.environ.get("RUNPOD_ENDPOINT_ID", ""),
                                os.environ.get("RUNPOD_API_KEY"))
            gpu.cancel_remote(api, remote_id, deadline)
    except Exception:
        pass


def _attempt_failed(
    conn: Any,
    job: Any,
    route: dict[str, Any],
    r2: Any,
    attempt: dict[str, Any],
    lambda_context: Any,
    log: Callable[..., None],
    reason: str,
) -> None:
    attempt["status"] = "failed"
    attempt["failure"] = reason
    attempt["finished_epoch"] = _now_epoch()
    log(
        "glue.provider.fallback",
        provider=attempt["provider"],
        reason=reason,
        submissionId=attempt.get("submission_id"),
    )
    _cancel_remote(attempt, lambda_context)
    _advance_provider(conn, job, route, r2, lambda_context, log, reason)


def _advance_provider(
    conn: Any,
    job: Any,
    route: dict[str, Any],
    r2: Any,
    lambda_context: Any,
    log: Callable[..., None],
    reason: str,
) -> None:
    """Submit the next configured provider once, or fail the job free."""
    mode = route.get("mode") or "standard"
    providers = route.get("providers") or list(PROVIDER_ORDERS.get(mode, ()))
    tried = {attempt.get("provider") for attempt in _attempts(route)}
    attempt = _current_attempt(route)
    next_provider = next(
        (provider for provider in providers if provider not in tried), None
    )
    if next_provider is None or next_provider == "elevenlabs":
        spine._finish_terminal(
            conn, job, phase="failed", code=spine.GLUE_WORKER_FAILED,
            retry_kind="free",
            detail=f"Generation providers exhausted ({reason})",
            release=True, log=log, event="glue.job.failed",
        )
        return
    if attempt is None:
        spine._finish_terminal(
            conn, job, phase="failed", code=spine.GLUE_WORKER_FAILED,
            retry_kind="free", detail="No provider attempt to advance",
            release=True, log=log, event="glue.job.failed",
        )
        return
    attempt["status"] = "failed"
    attempt["failure"] = reason
    attempt["finished_epoch"] = _now_epoch()
    environment = _modal_environment()
    new_attempt = _next_attempt(attempt, next_provider, job, environment)
    new_attempt["endpoint_id"] = os.environ.get("RUNPOD_ENDPOINT_ID", "")
    new_attempt["seed"] = job.seed
    _attempts(route).append(new_attempt)
    # Persist the intent before the HTTP call; keep the live heartbeat so the
    # sweeper cannot claim this row while the submission is in flight.
    if not db.save_glue_route(
        conn, job, route, expected_heartbeat=job.heartbeat_at, phase="composing"
    ):
        raise OwnershipLost
    job.phase = "composing"
    remote_id, rejected = _submit_provider(job, new_attempt, r2, lambda_context, log)
    if rejected:
        _attempt_failed(
            conn, job, route, r2, new_attempt, lambda_context, log, "submission-rejected"
        )
        return
    if not _save_idle(conn, job, route, log):
        raise OwnershipLost


def _promote_and_stage(
    conn: Any,
    job: Any,
    route: dict[str, Any],
    attempt: dict[str, Any],
    data: bytes,
    r2: Any,
    lambda_context: Any,
    asset_fetcher: Any,
    log: Callable[..., None],
) -> None:
    attempt["status"] = "completed"
    attempt["finished_epoch"] = _now_epoch()
    key = raw_response_key(job)
    work_dir = spine._make_work_dir(job)
    try:
        path = work_dir / "seam.pcm"
        path.write_bytes(data)
        store = R2RawResponseStore(r2)
        try:
            promoted = store.put_if_absent(key, path)
        except Exception:
            if not _save_idle(conn, job, route, log):
                raise OwnershipLost
            return
        if not promoted:
            current = db.get_glue_job(conn, job.id, job.user_id)
            if current is None or not spine._has_durable_provider_success(current):
                _attempt_failed(conn, job, route, r2, attempt, lambda_context, log,
                                "raw-response-conflict")
                return
            staging(conn, current, log, lambda_context=lambda_context,
                    asset_fetcher=asset_fetcher)
            return
        digest = hashlib.sha256(data).hexdigest()
        if not db.save_glue_route(
            conn, job, route, expected_heartbeat=job.heartbeat_at,
            raw=(key, digest, len(data)),
        ):
            raise OwnershipLost
        job.raw_response_r2_key = key
        job.raw_response_sha256 = digest
        job.raw_response_bytes = len(data)
        job.phase = "storing-response"
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    try:
        staging(conn, job, log, lambda_context=lambda_context, asset_fetcher=asset_fetcher)
    except spine.GlueJobError as exc:
        if exc.retry_kind == "none":
            spine._handle_failure(conn, job, exc, contacted=True, log=log)
            return
        _save_idle_current(conn, job, route, log)
    except Exception:
        _save_idle_current(conn, job, route, log)


# ---------------------------------------------------------------------------
# Free staging and legacy salvage
# ---------------------------------------------------------------------------


def _schedule_staging(conn: Any, job: Any, log: Callable[..., None]) -> None:
    """Leave a transient staging failure due for the next free sweep."""
    current = db.get_glue_job(conn, job.id, job.user_id)
    if current is None or not current.active:
        return
    updated = db.set_glue_phase(
        conn,
        job.id,
        job.user_id,
        "staging",
        next_poll_at=_due(),
        heartbeat_at=None,
    )
    if updated is None:
        log("glue.staging.unavailable", level="warning", phase=current.phase)
        return
    log("glue.staging.scheduled", phase="staging", status="scheduled-free-retry")


def staging(
    conn: Any,
    job: Any,
    log: Callable[..., None],
    *,
    lambda_context: Any = None,
    asset_fetcher: Any = None,
) -> None:
    """Verify a persisted raw response and stage one ready take, for free."""
    if not spine._has_durable_provider_success(job):
        spine._finish_terminal(
            conn, job, phase="failed", code=spine.GLUE_PROVIDER_UNKNOWN,
            retry_kind="free", detail="No verified provider response is persisted",
            release=True, log=log, event="glue.provider.ambiguous",
        )
        return
    if job.phase not in ("staging",):
        updated = spine._free_retry(
            lambda: db.set_glue_phase(conn, job.id, job.user_id, "staging"),
            label="enter_staging", log=log,
        )
        if updated is None:
            log("glue.staging.unavailable", level="warning", phase=job.phase)
            return
    spine._heartbeat(conn, job, log, stage="staging")
    work_dir = spine._make_work_dir(job)
    try:
        finalize_staging(
            conn, job, log, work_dir=work_dir, asset_fetcher=asset_fetcher,
            deadline=_deadline(lambda_context, 60),
        )
    except (OSError, TimeoutError, ClientError):
        _schedule_staging(conn, job, log)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def salvage_legacy(
    conn: Any,
    job: Any,
    log: Callable[..., None],
    *,
    lambda_context: Any = None,
    asset_fetcher: Any = None,
) -> None:
    """Promote a persisted verified v2/v3 result or fail free; never submit."""
    route = _job_route(job)
    r2 = _r2()
    found: Optional[bytes] = None
    winner = route.get("winner")
    attempts: list[dict[str, Any]] = []
    if isinstance(route.get("attempts"), dict):
        attempts.extend(
            attempt for attempt in route["attempts"].values() if isinstance(attempt, dict)
        )
    elif isinstance(route.get("attempts"), list):
        attempts.extend(attempt for attempt in route["attempts"] if isinstance(attempt, dict))
    if isinstance(winner, dict):
        backend = winner.get("backend")
        saved = route.get("attempts", {})
        if isinstance(saved, dict) and isinstance(saved.get(backend), dict):
            attempts.insert(0, saved[backend])
        elif winner.get("result_key"):
            attempts.insert(0, winner)
    if route.get("result_key"):
        attempts.append(route)

    for attempt in attempts:
        if attempt.get("failure"):
            continue
        provider = attempt.get("provider") or (
            "runpod" if "a_frames" in attempt else "elevenlabs"
        )
        try:
            if provider in ("runpod", "modal", "simdps"):
                found = gpu.lookup_result(r2, attempt, _deadline(lambda_context, IO_SECONDS))
            else:
                key = attempt.get("result_key")
                if not key:
                    continue
                stored = gpu._read_object(
                    r2, key, MAX_RESPONSE_BYTES, _deadline(lambda_context, IO_SECONDS)
                )
                found = stored[0] if stored else None
        except Exception:
            found = None
        if found:
            break
    if not found:
        spine._finish_terminal(
            conn, job, phase="failed", code=spine.GLUE_WORKER_FAILED,
            retry_kind="free", detail="No salvageable legacy provider result",
            release=True, log=log, event="glue.job.failed",
        )
        return

    key = raw_response_key(job)
    work_dir = spine._make_work_dir(job)
    try:
        path = work_dir / "seam.pcm"
        path.write_bytes(found)
        try:
            promoted = R2RawResponseStore(r2).put_if_absent(key, path)
        except Exception:
            raise
        if not promoted:
            current = db.get_glue_job(conn, job.id, job.user_id)
            if current is None or not spine._has_durable_provider_success(current):
                spine._finish_terminal(
                    conn, job, phase="failed", code=spine.GLUE_WORKER_FAILED,
                    retry_kind="free", detail="Legacy raw response conflicts with storage",
                    release=True, log=log, event="glue.job.failed",
                )
                return
            job = current
        else:
            digest = hashlib.sha256(found).hexdigest()
            if route.get("v") == 4:
                if not db.save_glue_route(
                    conn, job, route, expected_heartbeat=job.heartbeat_at,
                    raw=(key, digest, len(found)),
                ):
                    raise OwnershipLost
            else:
                updated = db.record_glue_raw_response(
                    conn, job.id, job.user_id, r2_key=key, sha256=digest,
                    byte_count=len(found),
                )
                if updated is None:
                    current = db.get_glue_job(conn, job.id, job.user_id)
                    if current is None or not spine._has_durable_provider_success(current):
                        raise OwnershipLost
                    job = current
            job.raw_response_r2_key = key
            job.raw_response_sha256 = digest
            job.raw_response_bytes = len(found)
            job.phase = "storing-response"
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    try:
        staging(conn, job, log, lambda_context=lambda_context, asset_fetcher=asset_fetcher)
    except spine.GlueJobError as exc:
        spine._handle_failure(conn, job, exc, contacted=True, log=log)


__all__ = [
    "MODAL_STARTUP_SECONDS",
    "OwnershipLost",
    "POLL_INTERVAL_SECONDS",
    "PRESIGN_SECONDS",
    "PROVIDER_ORDERS",
    "PROVIDER_SECONDS",
    "RUNPOD_EXECUTION_SECONDS",
    "RUNPOD_STARTUP_SECONDS",
    "SIMDPS_STALE_SECONDS",
    "generate_fast",
    "generate_standard",
    "poll",
    "salvage_legacy",
    "staging",
]
