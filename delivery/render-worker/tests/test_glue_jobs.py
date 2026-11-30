"""Durable Glue delivery spine: claims, routing, stale guards, failures."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from sow_render_worker import glue_jobs
from sow_render_worker.db import GlueJob
from sow_render_worker.glue_descriptor import build_descriptor

JOB_ID = "11111111-2222-3333-4444-555555555555"
USER_ID = 7
SONGSET_ID = "ss_001"
UPDATED_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
A_HASH = "a" * 64
B_HASH = "b" * 64


class FakeConn:
    autocommit = True

    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _items(*, beats: int = 4, updated_at: datetime = UPDATED_AT) -> list[dict]:
    common = {
        "songset_id": SONGSET_ID,
        "gap_beats": 2,
        "crossfade_enabled": False,
        "crossfade_duration_seconds": None,
        "key_shift_semitones": 0,
        "tempo_ratio": 1.0,
        "arrangement_steps": None,
        "glue_enabled": True,
        "glue_beats": beats,
        "glue_active_take_id": None,
        "updated_at": updated_at,
        "sections": None,
        "beats": beats,
        "duration_seconds": 180.0,
        "deleted_at": None,
    }
    return [
        {
            **common,
            "id": "item-a",
            "song_id": "song-a",
            "recording_hash_prefix": "rec-a",
            "position": 0,
            "tempo_bpm": 80.0,
            "recording_content_hash": A_HASH,
            "song_title": "Song A",
        },
        {
            **common,
            "id": "item-b",
            "song_id": "song-b",
            "recording_hash_prefix": "rec-b",
            "position": 1,
            "tempo_bpm": 96.0,
            "recording_content_hash": B_HASH,
            "song_title": "Song B",
        },
    ]


def _make_job(**overrides) -> GlueJob:
    _, canonical, key = build_descriptor(
        beats=4,
        to_tempo_bpm=96.0,
        from_side={"contentHash": A_HASH, "steps": None},
        to_side={"contentHash": B_HASH, "steps": None},
    )
    values = {
        "id": JOB_ID,
        "user_id": USER_ID,
        "songset_id": SONGSET_ID,
        "from_item_id": "item-a",
        "to_item_id": "item-b",
        "client_request_id": "33333333-4444-5555-6666-777777777777",
        "take_mode": "initial",
        "descriptor_key": key,
        "descriptor_json": canonical,
        "phase": "preparing",
        "active": True,
        "dispatch_state": "dispatched",
        "attempt_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "pending_take_id": "ffffffff-0000-1111-2222-333333333333",
        "take_ordinal": 1,
        "seed": 123456789,
        "expected_from_updated_at": UPDATED_AT,
        "expected_to_updated_at": UPDATED_AT,
        "paid_reservation_id": "99999999-8888-7777-6666-555555555555",
        "paid_reservation_state": "reserved",
        "provider_contacted": False,
    }
    values.update(overrides)
    return GlueJob(**values)


def _patch_claim(monkeypatch, job, claimed=True, *, poll=False):
    target = "claim_glue_job_for_poll" if poll else "claim_glue_job"
    monkeypatch.setattr(glue_jobs, target, lambda *a, **k: (job, claimed))


def test_unknown_job_returns_without_work(monkeypatch):
    monkeypatch.setattr(glue_jobs, "claim_glue_job", lambda *a, **k: (None, False))
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn())


def test_duplicate_delivery_after_terminal_does_nothing(monkeypatch):
    job = _make_job(phase="ready", active=False)
    _patch_claim(monkeypatch, job)
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn())


def test_fresh_duplicate_in_progress_does_nothing(monkeypatch):
    job = _make_job(phase="composing", provider_contacted=True)
    _patch_claim(monkeypatch, job, claimed=False)
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn())


def test_standard_generate_routes_to_async_delivery(monkeypatch):
    job = _make_job()
    _patch_claim(monkeypatch, job)
    called = []
    import sow_render_worker.glue_delivery as delivery

    monkeypatch.setattr(
        delivery, "generate_standard", lambda *a, **k: called.append("standard")
    )
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn())
    assert called == ["standard"]


def test_fast_generate_never_calls_standard(monkeypatch):
    job = _make_job(mode="fast")
    _patch_claim(monkeypatch, job)
    called = []
    import sow_render_worker.glue_delivery as delivery

    def fail(*args, **kwargs):
        raise AssertionError("Fast must never reach Standard")

    monkeypatch.setattr(delivery, "generate_standard", fail)
    monkeypatch.setattr(
        delivery, "generate_fast", lambda *a, **k: called.append("fast")
    )
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn(), provider_stage=lambda *a: None)
    assert called == ["fast"]


def test_v4_route_after_submit_polls_and_never_resubmits(monkeypatch):
    job = _make_job(
        phase="composing",
        provider_contacted=True,
        provider_context_json={"v": 4, "mode": "standard", "attempts": []},
    )
    _patch_claim(monkeypatch, job)
    called = []
    import sow_render_worker.glue_delivery as delivery

    monkeypatch.setattr(
        delivery, "poll", lambda *a, **k: called.append("poll")
    )
    monkeypatch.setattr(
        delivery,
        "generate_standard",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("resubmitted")),
    )
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn())
    assert called == ["poll"]


def test_legacy_v2_v3_route_is_salvage_only(monkeypatch):
    job = _make_job(
        phase="composing",
        provider_contacted=True,
        provider_context_json={"provider": "cascade", "version": 3, "attempts": {}},
    )
    _patch_claim(monkeypatch, job)
    called = []
    import sow_render_worker.glue_delivery as delivery

    monkeypatch.setattr(
        delivery, "salvage_legacy", lambda *a, **k: called.append("salvage")
    )
    monkeypatch.setattr(
        delivery,
        "generate_standard",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("resubmitted")),
    )
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn())
    assert called == ["salvage"]


def test_poll_mode_uses_the_scheduled_due_claim(monkeypatch):
    job = _make_job(phase="composing", provider_contacted=True)
    _patch_claim(monkeypatch, job, poll=True)
    called = []
    import sow_render_worker.glue_delivery as delivery

    monkeypatch.setattr(delivery, "poll", lambda *a, **k: called.append("poll"))
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn(), mode="poll")
    assert called == ["poll"]


def test_poll_mode_not_due_does_nothing(monkeypatch):
    job = _make_job(phase="composing", provider_contacted=True)
    _patch_claim(monkeypatch, job, claimed=False, poll=True)
    import sow_render_worker.glue_delivery as delivery

    monkeypatch.setattr(
        delivery, "poll", lambda *a, **k: (_ for _ in ()).throw(AssertionError)
    )
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn(), mode="poll")


def test_terminal_failure_releases_reserved_even_after_contact(monkeypatch):
    job = _make_job(provider_contacted=True)
    released = []
    monkeypatch.setattr(glue_jobs, "get_glue_job", lambda *a, **k: job)
    monkeypatch.setattr(glue_jobs, "finish_glue_job", lambda *a, **k: job)
    monkeypatch.setattr(
        glue_jobs, "_release_unconsumed_reservation", lambda conn, current: released.append(current)
    )
    monkeypatch.setattr(glue_jobs, "insert_glue_notification", lambda *a, **k: True)
    glue_jobs._finish_terminal(
        FakeConn(),
        job,
        phase="failed",
        code="GLUE_WORKER_FAILED",
        retry_kind="free",
        detail="boom",
        release=True,
        log=lambda *a, **k: None,
        event="glue.job.failed",
    )
    assert released == [job]


def test_configuration_error_fails_free(monkeypatch):
    job = _make_job(provider_contacted=True)
    finished = []
    monkeypatch.setattr(glue_jobs, "get_glue_job", lambda *a, **k: job)
    monkeypatch.setattr(
        glue_jobs,
        "finish_glue_job",
        lambda *a, **k: finished.append(k) or job,
    )
    monkeypatch.setattr(glue_jobs, "_release_unconsumed_reservation", lambda *a: True)
    monkeypatch.setattr(glue_jobs, "insert_glue_notification", lambda *a, **k: True)
    glue_jobs._handle_failure(
        FakeConn(),
        job,
        glue_jobs.GlueConfigurationError("SOW_ELEVENLABS_API_KEY is not configured"),
        contacted=True,
        log=lambda *a, **k: None,
    )
    assert finished[0]["phase"] == "failed"
    assert finished[0]["error_code"] == "GLUE_NOT_CONFIGURED"
    assert finished[0]["retry_kind"] == "free"


def test_junction_guard_uses_descriptor_beats_not_item_beats_or_timestamps(monkeypatch):
    descriptor, canonical, key = build_descriptor(
        beats=8,
        to_tempo_bpm=96.0,
        from_side={"contentHash": A_HASH, "steps": None},
        to_side={"contentHash": B_HASH, "steps": None},
    )
    job = _make_job(descriptor_key=key, descriptor_json=canonical)
    details = glue_jobs._rebuild_junction(_items(beats=4, updated_at=UPDATED_AT), job)
    assert details.descriptor["beats"] == 8
    assert details.canonical_json == canonical

    monkeypatch.setattr(
        glue_jobs,
        "read_songset_items_for_glue",
        lambda *a, **k: _items(beats=4, updated_at=datetime(2027, 1, 1, tzinfo=timezone.utc)),
    )
    assert glue_jobs.current_inputs(FakeConn(), job).canonical_json == canonical


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError):
        glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn(), mode="bogus")


def test_staging_mode_without_raw_fails_free(monkeypatch):
    job = _make_job(phase="storing-response", provider_contacted=True)
    _patch_claim(monkeypatch, job)
    import sow_render_worker.glue_delivery as delivery

    called = []
    monkeypatch.setattr(
        delivery,
        "staging",
        lambda conn, current, log, **k: called.append("staging"),
    )
    glue_jobs.execute_glue_job(JOB_ID, USER_ID, FakeConn(), mode="staging")
    assert called == ["staging"]


def test_missing_instrumental_stem_fails_terminal_and_free(monkeypatch):
    """GLUE_STEM_UNAVAILABLE reaches the DB as a free terminal failure."""
    job = _make_job(provider_contacted=False)
    finished = []
    released = []
    monkeypatch.setattr(glue_jobs, "get_glue_job", lambda *a, **k: job)
    monkeypatch.setattr(glue_jobs, "finish_glue_job", lambda *a, **k: finished.append(k) or job)
    monkeypatch.setattr(
        glue_jobs, "_release_unconsumed_reservation", lambda conn, current: released.append(current)
    )
    monkeypatch.setattr(glue_jobs, "insert_glue_notification", lambda *a, **k: True)

    glue_jobs._handle_failure(
        FakeConn(),
        job,
        glue_jobs.GlueJobError(glue_jobs.GLUE_STEM_UNAVAILABLE, "free", "instrumental-stem-missing"),
        log=lambda *a, **k: None,
    )

    assert finished[0]["phase"] == "failed"
    assert finished[0]["error_code"] == "GLUE_STEM_UNAVAILABLE"
    assert finished[0]["retry_kind"] == "free"
    assert released == [job]
