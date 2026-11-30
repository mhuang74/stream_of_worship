"""Submit-only Standard, result-first polling, strict fallback, salvage-only."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from sow_render_worker import glue_delivery as delivery
from sow_render_worker import glue_jobs as spine
from sow_render_worker import db
from sow_render_worker.db import GlueJob

JOB_ID = "11111111-2222-3333-4444-555555555555"
USER_ID = 42


def _job(**overrides) -> GlueJob:
    values = {
        "id": JOB_ID,
        "user_id": USER_ID,
        "songset_id": "ss-1",
        "from_item_id": "a",
        "to_item_id": "b",
        "client_request_id": "req",
        "take_mode": "initial",
        "descriptor_key": "d" * 64,
        "descriptor_json": "{}",
        "phase": "preparing",
        "active": True,
        "dispatch_state": "local",
        "attempt_id": "att",
        "pending_take_id": "99999999-8888-4777-8666-555555555555",
        "take_ordinal": 1,
        "seed": 123,
        "provider_contacted": False,
        "paid_reservation_state": "reserved",
    }
    values.update(overrides)
    return GlueJob(**values)


def _upload() -> dict:
    return {
        "submission_id": "11111111-1111-4111-8111-111111111111",
        "montage_key": "glue-simdps-tmp/42/job/montage.flac",
        "result_key": "glue-simdps-tmp/42/job/11111111-1111-4111-8111-111111111111/seam.pcm",
        "guide_key": "glue-simdps-tmp/42/job/guide.flac",
        "guide_sha256": "g" * 64,
        "guide_frames": 900,
        "montage_sha256": "m" * 64,
        "a_frames": 100,
        "fill_frames": 300,
        "b_frames": 200,
        "model": "acestep-v15-base",
        "upstream_revision": "u" * 40,
        "checkpoint_revision": "c" * 40,
        "search_source": "instrumental_stem",
    }


def _attempt(**overrides) -> dict:
    attempt = delivery._base_attempt(_upload(), "modal", "test")
    attempt["seed"] = 123
    attempt.update(overrides)
    return attempt


def _route(attempts=None, **overrides) -> dict:
    route = delivery._new_route(_job(), "standard", delivery.PROVIDER_ORDERS["standard"])
    route["attempts"] = attempts or [_attempt()]
    route.update(overrides)
    return route


def _log():
    return lambda *a, **k: None


def test_standard_generate_persists_v4_intent_and_returns_after_one_submit(monkeypatch):
    job = _job()
    submitted = []
    saved_intents = []
    saved_idle = []

    monkeypatch.setattr(spine, "_heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(spine, "current_inputs", lambda *a, **k: SimpleNamespace())
    def prepare_side(*args, side, local_only, include_rejected_audio, **kwargs):
        # A cached ElevenLabs rejection still has a local WAV for Standard.
        assert local_only and include_rejected_audio
        return SimpleNamespace(
            seconds=12.0,
            rejection_code="GLUE_COPYRIGHT_REJECTED" if side == "B" else None,
        )

    monkeypatch.setattr(spine, "_prepare_side", prepare_side)
    import sow_render_worker.glue_delivery as module

    uploads = []
    r2 = SimpleNamespace(
        bucket_name="test",
        client=SimpleNamespace(put_object=lambda **kwargs: uploads.append(kwargs)),
    )
    geometry = {
        "a_frames": 100,
        "fill_frames": 300,
        "b_frames": 200,
        "guide_frames": 900,
        "seed": job.seed,
        "search_source": "instrumental_stem",
    }
    monkeypatch.setattr(
        module.gpu, "prepare_audio", lambda *a, **k: ((b"montage", b"guide", geometry), None)
    )
    monkeypatch.setattr(module, "_standard_config", lambda: ("endpoint", r2, "test"))

    def record(conn, job_id, user_id, phase, route, **kwargs):
        saved_intents.append((phase, json.loads(json.dumps(route)), kwargs))
        return True

    monkeypatch.setattr(module.db, "record_provider_contact", record)
    monkeypatch.setattr(
        module.db,
        "save_glue_route",
        lambda conn, current, route, **kwargs: saved_idle.append(kwargs) or True,
    )

    def submit(current, attempt, r2, lambda_context, log):
        submitted.append(attempt["provider"])
        attempt["remote_id"] = "fc-1"
        return "fc-1", False

    monkeypatch.setattr(module, "_submit_provider", submit)
    monkeypatch.setattr(
        module.gpu,
        "lookup_result",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("generate must not poll")),
    )

    module.generate_standard(object(), job, _log(), lambda_context=None)

    assert submitted == ["modal"]
    phase, route, kwargs = saved_intents[0]
    assert phase == "compose"
    assert kwargs["verify_junction"] is True
    assert kwargs["next_poll_at"] is not None
    assert set(route) == {"v", "mode", "policy", "providers", "seed", "attempts"}
    assert route["v"] == 4
    assert route["mode"] == "standard"
    assert route["providers"] == ["modal", "runpod"]
    assert route["seed"] == 123
    attempt = route["attempts"][0]
    for key in (
        "submission_id",
        "remote_id",
        "deadline_epoch",
        "result_key",
        "input_prefix",
        "montage_key",
        "guide_key",
        "montage_sha256",
        "guide_sha256",
        "a_frames",
        "fill_frames",
        "b_frames",
        "model",
        "upstream_revision",
        "checkpoint_revision",
        "search_source",
        "modal_environment",
    ):
        assert key in attempt
    prefix = f"glue-simdps-tmp/{job.user_id}/{job.id}/{attempt['submission_id']}"
    assert attempt["result_key"] == f"{prefix}/seam.pcm"
    assert [upload["Key"] for upload in uploads] == [f"{prefix}/montage.flac", f"{prefix}/guide.flac"]
    assert saved_idle[0]["next_poll_at"] is not None
    assert saved_idle[0]["heartbeat_null"] is True


def test_poll_reads_r2_result_before_provider_status(monkeypatch):
    route = _route([_attempt(status="failed", failure="timeout")])
    job = _job(phase="composing", provider_contacted=True, provider_context_json=route)
    promoted = []
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(delivery.gpu, "lookup_result", lambda *a, **k: b"verified")
    monkeypatch.setattr(
        delivery,
        "_read_provider_status",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("result should win")),
    )
    monkeypatch.setattr(
        delivery,
        "_promote_and_stage",
        lambda *a, **k: promoted.append("promoted"),
    )

    delivery.poll(object(), job, _log(), lambda_context=None)

    assert promoted == ["promoted"]


@pytest.mark.parametrize("provider", ["modal", "runpod"])
def test_poll_waits_for_result_after_submission_acknowledgement_is_lost(monkeypatch, provider):
    route = _route([_attempt(provider=provider, remote_id=None, deadline_epoch=300)])
    job = _job(phase="composing", provider_contacted=True, provider_context_json=route)
    now = 100
    result = None
    scheduled = []
    promoted = []

    monkeypatch.setattr(delivery, "_now_epoch", lambda: now)
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(delivery.gpu, "lookup_result", lambda *a, **k: result)
    monkeypatch.setattr(delivery, "_save_idle", lambda *a, **k: scheduled.append(now) or True)
    monkeypatch.setattr(
        delivery, "_promote_and_stage",
        lambda conn, job, route, attempt, data, *args: promoted.append(data),
    )

    def unexpected_fallback(*args, **kwargs):
        pytest.fail("An unacknowledged submission may still finish before its deadline")

    monkeypatch.setattr(delivery, "_attempt_failed", unexpected_fallback)

    delivery.poll(object(), job, _log())
    now = 160
    delivery.poll(object(), job, _log())
    now = 220
    result = b"verified"
    delivery.poll(object(), job, _log())

    assert scheduled == [100, 160]
    assert promoted == [b"verified"]


def test_poll_times_out_unacknowledged_submission_at_deadline(monkeypatch):
    attempt = _attempt(remote_id=None, deadline_epoch=300)
    job = _job(phase="composing", provider_contacted=True, provider_context_json=_route([attempt]))
    failures = []
    lookups = []

    monkeypatch.setattr(delivery, "_now_epoch", lambda: 300)
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(delivery.gpu, "lookup_result", lambda *a, **k: lookups.append(True))
    monkeypatch.setattr(delivery, "_attempt_failed", lambda *args: failures.append(args[-1]))

    delivery.poll(object(), job, _log())

    assert len(lookups) == 2
    assert failures == ["timeout"]


@pytest.mark.parametrize("now", [200, 300], ids=["completed", "deadline"])
def test_poll_retries_when_final_result_lookup_has_a_transport_error(monkeypatch, now):
    attempt = _attempt(remote_id="fc-1", deadline_epoch=300)
    job = _job(phase="composing", provider_contacted=True, provider_context_json=_route([attempt]))
    results = iter([None, OSError("R2 unavailable"), b"verified"])
    scheduled = []
    promoted = []

    def lookup(*args):
        result = next(results)
        if isinstance(result, OSError):
            raise result
        return result

    def unexpected_fallback(*args, **kwargs):
        pytest.fail("An inconclusive R2 lookup must not advance the provider")

    monkeypatch.setattr(delivery, "_now_epoch", lambda: now)
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(delivery.gpu, "lookup_result", lookup)
    monkeypatch.setattr(delivery, "_read_provider_status", lambda *args: "completed")
    monkeypatch.setattr(delivery, "_cancel_remote", lambda *args: None)
    monkeypatch.setattr(delivery, "_save_idle", lambda *args: scheduled.append(True) or True)
    monkeypatch.setattr(delivery, "_attempt_failed", unexpected_fallback)
    monkeypatch.setattr(
        delivery, "_promote_and_stage",
        lambda conn, job, route, attempt, data, *args: promoted.append(data),
    )

    delivery.poll(object(), job, _log())
    delivery.poll(object(), job, _log())

    assert scheduled == [True]
    assert promoted == [b"verified"]


def test_fallback_order_is_modal_then_runpod_and_never_elevenlabs(monkeypatch):
    modal = _attempt(status="failed", failure="timeout")
    route = _route([modal])
    job = _job(phase="composing", provider_contacted=True, provider_context_json=route)
    submitted = []
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(delivery, "_modal_environment", lambda: "test")
    monkeypatch.setattr(delivery.db, "save_glue_route", lambda *a, **k: True)
    monkeypatch.setattr(delivery, "_save_idle", lambda *a, **k: True)

    def submit(current, attempt, r2, lambda_context, log):
        submitted.append(attempt["provider"])
        attempt["remote_id"] = "rp-1"
        return "rp-1", False

    monkeypatch.setattr(delivery, "_submit_provider", submit)

    delivery._advance_provider(
        object(), job, route, object(), None, _log(), "timeout"
    )

    assert submitted == ["runpod"]
    assert [a["provider"] for a in route["attempts"]] == ["modal", "runpod"]
    assert "elevenlabs" not in [a["provider"] for a in route["attempts"]]


def test_exhausted_standard_fails_without_elevenlabs(monkeypatch):
    route = _route(
        [
            _attempt(provider="modal", status="failed", failure="timeout"),
            _attempt(provider="runpod", status="failed", failure="failed"),
        ]
    )
    job = _job(phase="composing", provider_contacted=True, provider_context_json=route)
    finished = []
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(
        delivery.spine,
        "_finish_terminal",
        lambda conn, current, **kwargs: finished.append(kwargs),
    )
    monkeypatch.setattr(
        delivery,
        "_submit_provider",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no more providers")),
    )

    delivery._advance_provider(
        object(), job, route, object(), None, _log(), "failed"
    )

    assert finished[0]["phase"] == "failed"
    assert finished[0]["retry_kind"] == "free"


def test_fast_poll_after_contact_without_raw_fails_free(monkeypatch):
    route = delivery._new_route(_job(), "fast", delivery.PROVIDER_ORDERS["fast"])
    route["attempts"] = [
        {
            "provider": "elevenlabs",
            "status": "submitted",
            "submission_id": "e",
            "result_key": "glues/42/jobs/job/response.pcm",
        }
    ]
    job = _job(phase="uploading", provider_contacted=True, provider_context_json=route)
    finished = []
    monkeypatch.setattr(
        delivery.spine,
        "_finish_terminal",
        lambda conn, current, **kwargs: finished.append(kwargs),
    )
    monkeypatch.setattr(
        delivery,
        "generate_fast",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no second request")),
    )
    monkeypatch.setattr(
        delivery,
        "staging",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no raw")),
    )

    delivery.poll(object(), job, _log(), lambda_context=None)

    assert finished[0]["retry_kind"] == "free"
    assert finished[0]["code"] == spine.GLUE_PROVIDER_UNKNOWN


def test_legacy_route_without_a_verified_result_fails_free_and_never_submits(monkeypatch):
    route = {
        "provider": "cascade",
        "version": 2,
        "attempts": {
            "modal": {
                **_attempt(provider="modal"),
                "status": "failed",
                "failure": "timeout",
            }
        },
        "winner": None,
    }
    job = _job(phase="composing", provider_contacted=True, provider_context_json=route)
    finished = []
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(delivery.gpu, "lookup_result", lambda *a, **k: None)
    monkeypatch.setattr(
        delivery.spine,
        "_finish_terminal",
        lambda conn, current, **kwargs: finished.append(kwargs),
    )
    monkeypatch.setattr(
        delivery,
        "_submit_provider",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("salvage must not submit")),
    )

    delivery.salvage_legacy(object(), job, _log(), lambda_context=None)

    assert finished[0]["phase"] == "failed"
    assert finished[0]["retry_kind"] == "free"


def test_legacy_route_promotes_a_verified_result_and_stages(monkeypatch, tmp_path):
    raw = b"legacy-seam"
    route = {
        "provider": "cascade",
        "version": 2,
        "attempts": {
            "modal": {
                **_attempt(provider="modal"),
                "status": "completed",
            }
        },
        "winner": {
            "backend": "modal",
            "model": "acestep-v15-base",
            "result_key": "glue-simdps-tmp/42/job/seam.pcm",
            "sha256": "x" * 64,
            "bytes": len(raw),
        },
    }
    job = _job(phase="composing", provider_contacted=True, provider_context_json=route)
    staging_calls = []
    raw_updates = []

    class Store:
        def __init__(self, r2):
            self.r2 = r2

        def put_if_absent(self, key, path):
            return True

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(delivery, "_r2", lambda: object())
    monkeypatch.setattr(delivery.gpu, "lookup_result", lambda *a, **k: raw)
    monkeypatch.setattr(delivery, "R2RawResponseStore", Store)
    monkeypatch.setattr(delivery, "raw_response_key", lambda current: "raw-key")
    monkeypatch.setattr(delivery.spine, "_make_work_dir", lambda current: work_dir)
    monkeypatch.setattr(
        delivery.db,
        "record_glue_raw_response",
        lambda conn, job_id, user_id, **kwargs: raw_updates.append(kwargs) or job,
    )
    monkeypatch.setattr(
        delivery,
        "staging",
        lambda conn, current, log, **kwargs: staging_calls.append(
            (current.raw_response_r2_key, current.raw_response_bytes)
        ),
    )
    monkeypatch.setattr(
        delivery,
        "_submit_provider",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("salvage must not submit")),
    )

    delivery.salvage_legacy(object(), job, _log(), lambda_context=None)

    assert raw_updates[0]["byte_count"] == len(raw)
    assert staging_calls == [("raw-key", len(raw))]
