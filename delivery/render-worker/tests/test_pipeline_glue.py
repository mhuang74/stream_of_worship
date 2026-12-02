import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from sow_render_worker.asset_fetcher import GlueDownloadError
from sow_render_worker.audio_engine import GlueClip, SongsetItem
from sow_render_worker.db import RenderJob
from sow_render_worker.pipeline import (
    GLUE_NOT_READY,
    GLUE_STALE_SNAPSHOT,
    GlueSnapshotError,
    load_render_glue_clips,
)

SHA256 = "b" * 64
TAKE_ID = "take-1"
RENDER_KEY = f"renders/job-1/glue/{TAKE_ID}.wav"
UPDATED_AT = datetime(2026, 11, 22, 10, 0, 0, tzinfo=timezone.utc)
UPDATED_AT_ISO = UPDATED_AT.isoformat()


def _item(item_id: str, position: int, **overrides) -> SongsetItem:
    defaults = {
        "id": item_id,
        "songset_id": "ss_001",
        "song_id": f"song-{item_id}",
        "song_title": f"Song {item_id}",
        "recording_hash_prefix": f"prefix-{item_id}",
        "position": position,
        "gap_beats": 2.0,
        "crossfade_enabled": 0,
        "crossfade_duration_seconds": None,
        "key_shift_semitones": 0,
        "tempo_ratio": 1.0,
        "tempo_bpm": 120.0,
        "duration_seconds": 180.0,
        "recording_content_hash": f"content-{item_id}",
        "deleted_at": None,
        "updated_at": UPDATED_AT,
        "arrangement_steps": None,
    }
    defaults.update(overrides)
    return SongsetItem(**defaults)


def _job(**overrides) -> RenderJob:
    defaults = {
        "id": "job-1",
        "songset_id": "ss_001",
        "user_id": 42,
        "status": "running",
        "template": "midnight",
        "resolution": "720p",
        "audio_enabled": True,
        "video_enabled": False,
        "font_size_preset": "M",
        "font_family": "noto_serif_tc",
        "include_title_card": False,
        "title_card_duration_seconds": None,
    }
    defaults.update(overrides)
    return RenderJob(**defaults)


def _entry(
    *,
    take_id: str = TAKE_ID,
    from_item_id: str = "item-1",
    to_item_id: str = "item-2",
    **overrides,
) -> dict:
    entry = {
        "from_item_id": from_item_id,
        "to_item_id": to_item_id,
        "take_id": take_id,
        "descriptor_key": "a" * 64,
        "r2_key": f"renders/job-1/glue/{take_id}.wav",
        "seconds": 2.786,
        "sha256": SHA256,
        "audio_bytes": 1000,
        "from_updated_at": UPDATED_AT_ISO,
        "to_updated_at": UPDATED_AT_ISO,
    }
    entry.update(overrides)
    return entry


def _fetcher(path: str = "/tmp/cache/glue.wav") -> MagicMock:
    fetcher = MagicMock()
    fetcher.download_glue.return_value = path
    return fetcher


def _load(*, transitions, items=None, fetcher=None, job=None):
    if items is None:
        items = [_item("item-1", 0), _item("item-2", 1), _item("item-3", 2)]
    fetcher = fetcher or _fetcher()
    with patch(
        "sow_render_worker.pipeline.get_render_glue_transitions",
        return_value=transitions,
    ):
        clips = load_render_glue_clips(
            MagicMock(), job or _job(), items, fetcher
        )
    return clips, fetcher


class TestNoSnapshot:
    def test_null_snapshot_yields_no_clips(self):
        clips, fetcher = _load(transitions=None)
        assert clips == {}
        fetcher.download_glue.assert_not_called()

    def test_empty_snapshot_yields_no_clips(self):
        clips, fetcher = _load(transitions=[])
        assert clips == {}
        fetcher.download_glue.assert_not_called()

    def test_malformed_snapshot_json_fails_visibly(self):
        with patch(
            "sow_render_worker.pipeline.get_render_glue_transitions",
            side_effect=ValueError("render_jobs.glue_transitions is not valid JSON"),
        ):
            with pytest.raises(GlueSnapshotError) as excinfo:
                load_render_glue_clips(MagicMock(), _job(), [], MagicMock())
        assert excinfo.value.code == GLUE_NOT_READY
        assert "not valid JSON" in str(excinfo.value)


class TestValidSnapshot:
    def test_downloads_the_render_owned_copy_and_preserves_snapshot_order(self):
        entries = [
            _entry(take_id="take-2", from_item_id="item-2", to_item_id="item-3",
                   seconds=3.5),
            _entry(),
        ]
        fetcher = _fetcher()
        fetcher.download_glue.side_effect = ["/tmp/cache/take-2.wav", "/tmp/cache/take-1.wav"]

        clips, fetcher = _load(transitions=entries, fetcher=fetcher)

        assert list(clips) == ["item-3", "item-2"]
        assert clips["item-2"] == GlueClip(
            path="/tmp/cache/take-1.wav",
            take_id="take-1",
            seconds=2.786,
            checksum=SHA256,
        )
        assert clips["item-3"].seconds == 3.5

        calls = fetcher.download_glue.call_args_list
        assert calls[0].args[0] == "renders/job-1/glue/take-2.wav"
        assert calls[1].args[0] == RENDER_KEY
        for call in calls:
            assert call.kwargs["expected_bytes"] == 1000
            assert call.kwargs["expected_sha256"] == SHA256
            assert call.kwargs["job_id"] == "job-1"
            assert call.kwargs["take_id"] in {"take-1", "take-2"}
            assert call.kwargs["cache_key"].startswith("glue-take-")

    def test_edge_lengths_are_read_from_the_frozen_entry(self):
        clips, _ = _load(transitions=[_entry(
            edge_treatment_version=1, entrance_crossfade_ms=30, exit_crossfade_ms=120,
        )])
        assert (clips["item-2"].entrance_ms, clips["item-2"].exit_ms) == (30, 120)
        legacy, _ = _load(transitions=[_entry()])
        assert (legacy["item-2"].entrance_ms, legacy["item-2"].exit_ms) == (None, None)

    @pytest.mark.parametrize("fields", [
        {"edge_treatment_version": 99, "entrance_crossfade_ms": 30, "exit_crossfade_ms": 30},
        {"edge_treatment_version": 1, "entrance_crossfade_ms": 30},
        {"entrance_crossfade_ms": 30, "exit_crossfade_ms": 30},
        {"edge_treatment_version": 1, "entrance_crossfade_ms": 30, "exit_crossfade_ms": 100},
    ])
    def test_unknown_or_incomplete_edge_treatment_fails_visibly(self, fields):
        with pytest.raises(GlueSnapshotError, match="malformed"):
            _load(transitions=[_entry(**fields)])

    def test_renders_without_any_live_take_row(self):
        # The snapshot is self-contained: take_id is audit identity only, so a
        # purged/deleted library row never affects this render.
        clips, _ = _load(
            transitions=[_entry(take_id="already-purged")],
        )
        assert clips["item-2"].take_id == "already-purged"

    def test_legacy_entry_without_audio_bytes_still_verifies_sha256(self):
        entry = _entry()
        del entry["audio_bytes"]

        clips, fetcher = _load(transitions=[entry])

        assert clips["item-2"].checksum == SHA256
        assert fetcher.download_glue.call_args.kwargs["expected_bytes"] is None
        assert fetcher.download_glue.call_args.kwargs["expected_sha256"] == SHA256

    def test_logs_one_loaded_event_per_clip(self, caplog):
        with caplog.at_level("INFO", logger="sow_render_worker.pipeline"):
            _load(transitions=[_entry()])
        events = [
            json.loads(record.getMessage())
            for record in caplog.records
            if record.getMessage().startswith("{")
        ]
        loaded = [e for e in events if e["event"] == "glue.render.glue.loaded"]
        assert loaded == [
            {
                "event": "glue.render.glue.loaded",
                "jobId": "job-1",
                "takeId": "take-1",
                "toItemId": "item-2",
                "seconds": 2.786,
            }
        ]


class TestSnapshotItemIdentity:
    def _assert_stale(self, entry, *, detail, items=None):
        fetcher = _fetcher()
        with pytest.raises(GlueSnapshotError) as excinfo:
            _load(transitions=[entry], items=items, fetcher=fetcher)
        error = excinfo.value
        assert error.code == GLUE_STALE_SNAPSHOT
        assert detail in error.detail
        assert "item-1 -> item-2" in str(error)
        fetcher.download_glue.assert_not_called()
        return error

    def test_matching_timestamps_render(self):
        fetcher = _fetcher()
        clips, _ = _load(transitions=[_entry()], fetcher=fetcher)
        assert clips["item-2"].take_id == "take-1"
        fetcher.download_glue.assert_called_once()

    def test_timestamps_within_one_microsecond_are_accepted(self):
        items = [
            _item("item-1", 0, updated_at=UPDATED_AT + timedelta(microseconds=1)),
            _item("item-2", 1, updated_at=UPDATED_AT + timedelta(microseconds=1)),
            _item("item-3", 2),
        ]
        clips, _ = _load(transitions=[_entry()], items=items)
        assert clips["item-2"].take_id == "take-1"

    def test_zulu_timestamp_is_accepted(self):
        zulu = UPDATED_AT.strftime("%Y-%m-%dT%H:%M:%SZ")
        clips, _ = _load(
            transitions=[_entry(from_updated_at=zulu, to_updated_at=zulu)],
        )
        assert clips["item-2"].take_id == "take-1"

    def test_legacy_millisecond_snapshot_matches_a_postgres_timestamp(self):
        actual = UPDATED_AT + timedelta(microseconds=99)
        clips, _ = _load(
            transitions=[_entry(from_updated_at=UPDATED_AT.isoformat(timespec="milliseconds"))],
            items=[_item("item-1", 0, updated_at=actual), _item("item-2", 1)],
        )
        assert clips["item-2"].take_id == "take-1"

    def test_from_item_updated_after_snapshot_is_stale(self):
        moved = (UPDATED_AT + timedelta(seconds=1)).isoformat()
        self._assert_stale(
            _entry(from_updated_at=moved),
            detail="from item changed since the snapshot (from_updated_at mismatch)",
        )

    def test_to_item_updated_after_snapshot_is_stale(self):
        moved = (UPDATED_AT + timedelta(seconds=1)).isoformat()
        self._assert_stale(
            _entry(to_updated_at=moved),
            detail="to item changed since the snapshot (to_updated_at mismatch)",
        )

    def test_microsecond_beyond_tolerance_is_stale(self):
        items = [
            _item("item-1", 0, updated_at=UPDATED_AT + timedelta(microseconds=2)),
            _item("item-2", 1),
            _item("item-3", 2),
        ]
        self._assert_stale(
            _entry(),
            detail="from item changed since the snapshot",
            items=items,
        )

    def test_malformed_from_timestamp_is_stale(self):
        self._assert_stale(
            _entry(from_updated_at="not-a-timestamp"),
            detail="from item identity is unverifiable (from_updated_at missing or invalid)",
        )

    def test_missing_to_timestamp_is_stale(self):
        entry = _entry()
        del entry["to_updated_at"]
        self._assert_stale(
            entry,
            detail="to item identity is unverifiable (to_updated_at missing or invalid)",
        )

    def test_legacy_item_without_updated_at_is_stale(self):
        items = [
            _item("item-1", 0, updated_at=None),
            _item("item-2", 1),
            _item("item-3", 2),
        ]
        self._assert_stale(
            _entry(),
            detail="from item identity is unverifiable",
            items=items,
        )

    def test_stale_failure_logs_stable_code(self, caplog):
        moved = (UPDATED_AT + timedelta(seconds=1)).isoformat()
        with caplog.at_level("INFO", logger="sow_render_worker.pipeline"):
            self._assert_stale(
                _entry(from_updated_at=moved),
                detail="from item changed since the snapshot",
            )
        events = [
            json.loads(record.getMessage())
            for record in caplog.records
            if record.getMessage().startswith("{")
        ]
        failed = [e for e in events if e["event"] == "glue.render.glue.failed"]
        assert failed[0]["errorCode"] == GLUE_STALE_SNAPSHOT


class TestSnapshotValidationFailures:
    def _assert_failure(self, entry, *, detail, junction="item-1 -> item-2"):
        fetcher = _fetcher()
        with pytest.raises(GlueSnapshotError) as excinfo:
            _load(transitions=[entry], fetcher=fetcher)
        error = excinfo.value
        assert error.code == GLUE_NOT_READY
        assert detail in error.detail
        assert junction in str(error)
        fetcher.download_glue.assert_not_called()
        return error

    def test_missing_checksum_is_malformed(self):
        entry = _entry()
        del entry["sha256"]
        self._assert_failure(entry, detail="snapshot entry 0 is malformed")

    def test_empty_checksum_is_malformed(self):
        self._assert_failure(
            _entry(sha256=""), detail="snapshot entry 0 is malformed"
        )

    def test_malformed_byte_length_is_malformed(self):
        self._assert_failure(
            _entry(audio_bytes=0), detail="snapshot entry 0 is malformed"
        )

    def test_boolean_byte_length_is_malformed(self):
        self._assert_failure(
            _entry(audio_bytes=True), detail="snapshot entry 0 is malformed"
        )

    def test_missing_seconds_is_malformed(self):
        entry = _entry()
        del entry["seconds"]
        self._assert_failure(entry, detail="snapshot entry 0 is malformed")

    def test_non_positive_seconds_is_malformed(self):
        self._assert_failure(
            _entry(seconds=0), detail="snapshot entry 0 is malformed"
        )

    def test_missing_r2_key_is_malformed(self):
        entry = _entry()
        del entry["r2_key"]
        self._assert_failure(entry, detail="snapshot entry 0 is malformed")

    def test_non_adjacent_junction(self):
        self._assert_failure(
            _entry(to_item_id="item-3"),
            detail="not adjacent",
            junction="item-1 -> item-3",
        )

    def test_unknown_item_junction(self):
        self._assert_failure(
            _entry(to_item_id="missing"),
            detail="not adjacent",
            junction="item-1 -> missing",
        )

    def test_duplicate_junction(self):
        entry = _entry()
        fetcher = _fetcher()
        with pytest.raises(GlueSnapshotError) as excinfo:
            _load(transitions=[entry, dict(entry)], fetcher=fetcher)
        assert "duplicated" in excinfo.value.detail

    def test_logs_failed_event_with_stable_code(self, caplog):
        entry = _entry()
        del entry["sha256"]
        with caplog.at_level("INFO", logger="sow_render_worker.pipeline"):
            with pytest.raises(GlueSnapshotError):
                _load(transitions=[entry])
        events = [
            json.loads(record.getMessage())
            for record in caplog.records
            if record.getMessage().startswith("{")
        ]
        failed = [e for e in events if e["event"] == "glue.render.glue.failed"]
        assert failed == [
            {
                "event": "glue.render.glue.failed",
                "jobId": "job-1",
                "takeId": "take-1",
                "toItemId": "item-2",
                "errorCode": GLUE_NOT_READY,
            }
        ]


class TestDownloadFailure:
    def test_download_failure_is_visible_and_names_the_junction(self):
        fetcher = _fetcher()
        fetcher.download_glue.side_effect = GlueDownloadError(
            "Glue audio checksum mismatch for glue-take-1.wav"
        )
        with pytest.raises(GlueSnapshotError) as excinfo:
            _load(transitions=[_entry()], fetcher=fetcher)
        error = excinfo.value
        assert error.code == "GLUE_AUDIO_UNAVAILABLE"
        assert "AI transition item-1 -> item-2" in str(error)
        assert "audio download failed" in error.detail

    def test_download_failure_does_not_return_partial_clips(self):
        fetcher = _fetcher()
        fetcher.download_glue.side_effect = [
            "/tmp/cache/take-1.wav",
            GlueDownloadError("Glue audio unavailable for glue-take-2.wav: HTTP 404"),
        ]
        with pytest.raises(GlueSnapshotError):
            _load(
                transitions=[
                    _entry(),
                    _entry(
                        take_id="take-2",
                        from_item_id="item-2",
                        to_item_id="item-3",
                    ),
                ],
                fetcher=fetcher,
            )
