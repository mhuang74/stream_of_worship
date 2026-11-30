"""Tests for admin audio soft-delete and maintenance commands."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import typer
from psycopg.pq import TransactionStatus
from typer.testing import CliRunner

from stream_of_worship.admin.commands.audio import import_youtube_audio_for_song
from stream_of_worship.admin.commands.maintenance import (
    _bytes_to_mb,
    _format_datetime,
    _orphan_r2_prefixes,
    _repair_manifest,
    _sort_by_last_modified_asc,
    _transform_rows,
)
from stream_of_worship.admin.config import AdminConfig
from stream_of_worship.admin.db.client import DatabaseClient
from stream_of_worship.admin.db.models import Recording, Song
from stream_of_worship.admin.db.schema import RECORDING_COLUMN_COUNT, SONG_COLUMN_COUNT
from stream_of_worship.admin.main import app

runner = CliRunner()


def _recording(hash_prefix: str = "abc123def456", song_id: str = "song_1") -> Recording:
    return Recording(
        content_hash=f"{hash_prefix}{'0' * 52}"[:64],
        hash_prefix=hash_prefix,
        song_id=song_id,
        original_filename="song.mp3",
        file_size_bytes=100,
        imported_at="2024-01-01T00:00:00",
        r2_audio_url=f"s3://bucket/{hash_prefix}/audio.mp3",
    )


class FakeAudioDb:
    def __init__(self, recordings: list[Recording] | None = None):
        self.song = Song(
            id="song_1",
            title="Test Song",
            source_url="https://example.com/song",
            scraped_at="2024-01-01T00:00:00",
        )
        self.recordings = recordings if recordings is not None else [_recording()]
        self.deleted_hashes: list[str] = []
        self.inserted: list[Recording] = []
        self.replacements: list[tuple[str, Recording]] = []

    def get_song(self, song_id: str):
        return self.song if song_id == self.song.id else None

    def list_active_recordings_by_song(self, song_id: str):
        return [recording for recording in self.recordings if recording.song_id == song_id]

    def delete_recording(self, hash_prefix: str):
        self.deleted_hashes.append(hash_prefix)

    def insert_recording(self, recording: Recording):
        self.inserted.append(recording)

    def replace_recording_after_import(self, old_hash_prefix: str, recording: Recording):
        self.replacements.append((old_hash_prefix, recording))
        return 2


def test_audio_delete_soft_deletes_without_r2():
    db = FakeAudioDb()
    config = AdminConfig(database_url="postgresql://example")

    with (
        patch("stream_of_worship.admin.commands.audio.AdminConfig.load", return_value=config),
        patch("stream_of_worship.admin.commands.audio.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.audio.R2Client") as r2_cls,
    ):
        result = runner.invoke(app, ["audio", "delete", "song_1", "--yes"])

    assert result.exit_code == 0
    assert db.deleted_hashes == ["abc123def456"]
    r2_cls.assert_not_called()
    assert "R2 assets were preserved" in result.output


def test_audio_delete_refuses_ambiguous_song_recordings():
    db = FakeAudioDb([_recording("abc123def456"), _recording("def123abc456")])
    config = AdminConfig(database_url="postgresql://example")

    with (
        patch("stream_of_worship.admin.commands.audio.AdminConfig.load", return_value=config),
        patch("stream_of_worship.admin.commands.audio.get_db_client", return_value=db),
    ):
        result = runner.invoke(app, ["audio", "delete", "song_1", "--yes"])

    assert result.exit_code == 1
    assert "Multiple active recordings" in result.output
    assert db.deleted_hashes == []


def test_download_force_replaces_after_new_recording_is_uploaded(tmp_path):
    old = _recording("abc123def456")
    db = FakeAudioDb([old])
    audio_path = tmp_path / "download.mp3"
    audio_path.write_bytes(b"new audio")

    downloader = MagicMock()
    downloader.preview_video.return_value = {
        "title": "Test Song",
        "duration": 180,
        "webpage_url": "https://youtu.be/new",
    }
    downloader.download_by_url.return_value = audio_path

    with (
        patch("stream_of_worship.admin.commands.audio.R2Client") as r2_cls,
        patch("stream_of_worship.admin.commands.audio.YouTubeDownloader", return_value=downloader),
        patch("stream_of_worship.admin.commands.audio.compute_file_hash", return_value="f" * 64),
        patch("stream_of_worship.admin.commands.audio.probe_duration", return_value=180.0),
        patch(
            "stream_of_worship.admin.services.lrc_jobs.extract_video_metadata",
            return_value=SimpleNamespace(description=""),
        ),
    ):
        r2_cls.return_value.upload_audio.return_value = "s3://bucket/ffffffffffff/audio.mp3"
        imported = import_youtube_audio_for_song(
            song_id="song_1",
            youtube_url="https://youtu.be/new",
            config=AdminConfig(r2_endpoint_url="https://r2.example.com"),
            db_client=db,
            console=SimpleNamespace(print=lambda *args, **kwargs: None),
            force=True,
            skip_video_confirm=True,
        )

    assert imported is not None
    assert db.inserted == []
    assert db.replacements[0][0] == old.hash_prefix
    assert db.replacements[0][1].hash_prefix == "ffffffffffff"


def test_download_force_leaves_old_active_when_download_fails():
    old = _recording("abc123def456")
    db = FakeAudioDb([old])
    downloader = MagicMock()
    downloader.preview_video.return_value = {
        "title": "Test Song",
        "duration": 180,
        "webpage_url": "https://youtu.be/new",
    }
    downloader.download_by_url.side_effect = RuntimeError("download failed")

    with (
        patch("stream_of_worship.admin.commands.audio.R2Client"),
        patch("stream_of_worship.admin.commands.audio.YouTubeDownloader", return_value=downloader),
        pytest.raises(typer.Exit),
    ):
        import_youtube_audio_for_song(
            song_id="song_1",
            youtube_url="https://youtu.be/new",
            config=AdminConfig(r2_endpoint_url="https://r2.example.com"),
            db_client=db,
            console=SimpleNamespace(print=lambda *args, **kwargs: None),
            force=True,
            skip_video_confirm=True,
        )

    assert db.deleted_hashes == []
    assert db.inserted == []
    assert db.replacements == []


class FakeMaintenanceDb:
    def __init__(self):
        deleted = _recording("abc123def456")
        deleted.deleted_at = "2024-01-02T00:00:00"
        self.deleted_recording = deleted
        self.purged_recordings: list[str] = []
        self.hard_delete_result = True
        self.call_order: list[str] = []
        self._songsets_needing_repair: list[dict] = []
        self._failed_render_jobs: list[dict] = []

    def list_soft_deleted_songs_with_counts(self, limit=None):
        return []

    def list_soft_deleted_recordings_with_counts(self, limit=None):
        return [{"recording": self.deleted_recording, "songset_reference_count": 0}]

    def hard_delete_soft_deleted_recording(self, hash_prefix: str):
        self.call_order.append(f"db:{hash_prefix}")
        self.purged_recordings.append(hash_prefix)
        return self.hard_delete_result

    def recording_row_exists(self, hash_prefix: str):
        return hash_prefix == "def123abc456"

    def count_recording_songset_references(self, hash_prefix: str):
        return 0

    def find_songsets_needing_repair(self, limit=20):
        rows = self._songsets_needing_repair
        if limit is not None:
            rows = rows[:limit]
        return rows

    def find_failed_render_jobs(self, job_id=None, since_days=None, limit=None):
        rows = self._failed_render_jobs
        if limit is not None:
            rows = rows[:limit]
        return rows

    def find_stale_songset_items(self, songset_id=None, hash_prefix=None, limit=None):
        return []

    def find_replacement_recording_candidates(self, song_id):
        return []

    def find_active_render_jobs_for_songsets(self, songset_ids):
        return []

    def repair_songset_items(self, replacements):
        return 0


def test_maintenance_list_soft_deletes_ids():
    db = FakeMaintenanceDb()

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
    ):
        result = runner.invoke(app, ["maintenance", "list-soft-deletes", "--format", "ids"])

    assert result.exit_code == 0
    assert "recording:abc123def456" in result.output


def test_maintenance_purge_soft_deletes_confirm_deletes_db_then_r2():
    db = FakeMaintenanceDb()
    r2 = MagicMock()

    def _delete_prefix(hash_prefix):
        db.call_order.append(f"r2:{hash_prefix}")
        return SimpleNamespace(object_count=1)

    r2.delete_prefix.side_effect = _delete_prefix

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2) as r2_cls,
    ):
        r2_cls.validate_recording_hash_prefix.side_effect = lambda prefix: prefix
        result = runner.invoke(
            app,
            [
                "maintenance",
                "purge-soft-deletes",
                "--entity",
                "recordings",
                "--all",
                "--confirm",
            ],
        )

    assert result.exit_code == 0
    r2.delete_prefix.assert_called_once_with("abc123def456")
    assert db.purged_recordings == ["abc123def456"]
    assert db.call_order == ["db:abc123def456", "r2:abc123def456"]


def test_maintenance_purge_soft_deletes_skips_r2_when_db_delete_returns_false():
    db = FakeMaintenanceDb()
    db.hard_delete_result = False
    r2 = MagicMock()

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2) as r2_cls,
    ):
        r2_cls.validate_recording_hash_prefix.side_effect = lambda prefix: prefix
        result = runner.invoke(
            app,
            [
                "maintenance",
                "purge-soft-deletes",
                "--entity",
                "recordings",
                "--all",
                "--confirm",
                "--format",
                "json",
            ],
        )

    assert result.exit_code == 0
    r2.delete_prefix.assert_not_called()
    assert "recording-not-soft-deleted" in result.output


def test_maintenance_purge_soft_deletes_reports_r2_delete_failure():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.delete_prefix.side_effect = RuntimeError("r2 down")

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2) as r2_cls,
    ):
        r2_cls.validate_recording_hash_prefix.side_effect = lambda prefix: prefix
        result = runner.invoke(
            app,
            [
                "maintenance",
                "purge-soft-deletes",
                "--entity",
                "recordings",
                "--all",
                "--confirm",
                "--format",
                "json",
            ],
        )

    assert result.exit_code == 0
    assert "purged-db-r2-failed" in result.output
    assert "r2-delete-failed: r2 down" in result.output


def test_maintenance_purge_r2_waste_refuses_existing_rows():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = [
        SimpleNamespace(
            prefix="def123abc456",
            object_count=1,
            total_bytes=100,
            last_modified=datetime(2024, 1, 1).isoformat(),
        )
    ]
    r2.list_prefix.return_value = SimpleNamespace(
        prefix="def123abc456",
        object_count=1,
        total_bytes=100,
        last_modified=datetime(2024, 1, 1).isoformat(),
    )

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2) as r2_cls,
    ):
        r2_cls.validate_recording_hash_prefix.side_effect = lambda prefix: prefix
        result = runner.invoke(
            app,
            [
                "maintenance",
                "purge-r2-waste",
                "--prefix",
                "def123abc456",
                "--confirm",
                "--format",
                "json",
            ],
        )

    assert result.exit_code == 0
    assert "recording-row-exists" in result.output
    r2.delete_prefix.assert_not_called()


def _make_purge_orphan_prefixes():
    return [
        SimpleNamespace(
            prefix="old_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=datetime(2023, 1, 1).isoformat(),
        ),
        SimpleNamespace(
            prefix="new_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=datetime(2024, 6, 1).isoformat(),
        ),
        SimpleNamespace(
            prefix="null_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=None,
        ),
        SimpleNamespace(
            prefix="mid_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=datetime(2024, 1, 1).isoformat(),
        ),
    ]


def test_maintenance_purge_r2_waste_dry_run_orders_by_last_modified_asc():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = _make_purge_orphan_prefixes()

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app,
            ["maintenance", "purge-r2-waste", "--all", "--format", "json"],
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout.split("\nDry run only")[0])
    prefixes = [row["prefix"] for row in data]
    assert prefixes == ["old_prefix", "mid_prefix", "new_prefix", "null_prefix"]
    r2.delete_prefix.assert_not_called()


def test_maintenance_purge_r2_waste_confirm_deletes_oldest_first():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = _make_purge_orphan_prefixes()

    deleted_order: list[str] = []

    def _record_delete(prefix):
        deleted_order.append(prefix)
        return SimpleNamespace(object_count=1)

    r2.delete_prefix.side_effect = _record_delete

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app,
            ["maintenance", "purge-r2-waste", "--all", "--confirm", "--format", "json"],
        )

    assert result.exit_code == 0
    assert deleted_order == ["old_prefix", "mid_prefix", "new_prefix", "null_prefix"]


def test_maintenance_purge_r2_waste_stems_only_prefix_deletes_stems_not_prefix():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.list_stems.return_value = SimpleNamespace(
        prefix="abc123def456/stems",
        object_count=5,
        total_bytes=245_000_000,
        last_modified=datetime(2024, 1, 1).isoformat(),
    )
    r2.delete_stems.return_value = SimpleNamespace(object_count=5)

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2) as r2_cls,
    ):
        r2_cls.validate_recording_hash_prefix.side_effect = lambda prefix: prefix
        result = runner.invoke(
            app,
            [
                "maintenance",
                "purge-r2-waste",
                "--prefix",
                "abc123def456",
                "--stems-only",
                "--confirm",
                "--format",
                "json",
            ],
        )

    assert result.exit_code == 0
    r2.list_stems.assert_called_once_with("abc123def456")
    r2.delete_stems.assert_called_once_with("abc123def456")
    r2.list_prefix.assert_not_called()
    r2.delete_prefix.assert_not_called()
    import json as _json

    data = _json.loads(result.stdout)
    assert data[0]["object_count"] == 5
    assert data[0]["deleted_object_count"] == 5


def test_maintenance_purge_r2_waste_stems_only_all_uses_stems_metrics():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = [
        SimpleNamespace(
            prefix="old_prefix",
            object_count=10,
            total_bytes=1_000_000_000,
            last_modified=datetime(2023, 1, 1).isoformat(),
        ),
        SimpleNamespace(
            prefix="new_prefix",
            object_count=8,
            total_bytes=800_000_000,
            last_modified=datetime(2024, 6, 1).isoformat(),
        ),
    ]

    def _list_stems(prefix):
        if prefix == "old_prefix":
            return SimpleNamespace(
                prefix=f"{prefix}/stems",
                object_count=5,
                total_bytes=245_000_000,
                last_modified=datetime(2023, 1, 1).isoformat(),
            )
        return SimpleNamespace(
            prefix=f"{prefix}/stems",
            object_count=4,
            total_bytes=196_000_000,
            last_modified=datetime(2024, 6, 1).isoformat(),
        )

    r2.list_stems.side_effect = _list_stems

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app,
            ["maintenance", "purge-r2-waste", "--all", "--stems-only", "--format", "json"],
        )

    assert result.exit_code == 0
    r2.list_stems.assert_any_call("old_prefix")
    r2.list_stems.assert_any_call("new_prefix")
    r2.delete_stems.assert_not_called()
    r2.delete_prefix.assert_not_called()
    import json as _json

    data = _json.loads(result.stdout.split("\nDry run only")[0])
    by_prefix = {row["prefix"]: row for row in data}
    assert by_prefix["old_prefix"]["object_count"] == 5
    assert by_prefix["new_prefix"]["object_count"] == 4


def test_maintenance_purge_r2_waste_stems_only_dry_run_no_delete():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = _make_purge_orphan_prefixes()
    r2.list_stems.return_value = SimpleNamespace(
        prefix="old_prefix/stems",
        object_count=5,
        total_bytes=245_000_000,
        last_modified=datetime(2023, 1, 1).isoformat(),
    )

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app,
            ["maintenance", "purge-r2-waste", "--all", "--stems-only", "--format", "json"],
        )

    assert result.exit_code == 0
    r2.delete_stems.assert_not_called()
    r2.delete_prefix.assert_not_called()
    assert "Dry run only" in result.output


def test_maintenance_purge_r2_waste_stems_only_keeps_blocking_checks():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.list_stems.return_value = SimpleNamespace(
        prefix="def123abc456/stems",
        object_count=5,
        total_bytes=245_000_000,
        last_modified=datetime(2024, 1, 1).isoformat(),
    )

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2) as r2_cls,
    ):
        r2_cls.validate_recording_hash_prefix.side_effect = lambda prefix: prefix
        result = runner.invoke(
            app,
            [
                "maintenance",
                "purge-r2-waste",
                "--prefix",
                "def123abc456",
                "--stems-only",
                "--confirm",
                "--format",
                "json",
            ],
        )

    assert result.exit_code == 0
    assert "recording-row-exists" in result.output
    r2.delete_stems.assert_not_called()
    r2.delete_prefix.assert_not_called()


def test_maintenance_purge_r2_waste_stems_only_empty_stems_included():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = [
        SimpleNamespace(
            prefix="old_prefix",
            object_count=2,
            total_bytes=200_000,
            last_modified=datetime(2023, 1, 1).isoformat(),
        ),
    ]
    r2.list_stems.return_value = SimpleNamespace(
        prefix="old_prefix/stems",
        object_count=0,
        total_bytes=0,
        last_modified=None,
    )

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app,
            ["maintenance", "purge-r2-waste", "--all", "--stems-only", "--format", "json"],
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout.split("\nDry run only")[0])
    assert len(data) == 1
    assert data[0]["object_count"] == 0
    assert data[0]["total_mb"] == 0


def test_repair_manifest_no_selector_returns_before_querying_db():
    db = MagicMock()
    r2 = MagicMock()

    assert _repair_manifest(db, r2, None, None, False) == []
    db.find_stale_songset_items.assert_not_called()


def test_orphan_r2_prefixes_filters_db_rows():
    db = MagicMock()
    db.recording_row_exists.side_effect = lambda prefix: prefix == "aaaaaaaaaaaa"
    db.count_recording_songset_references.return_value = 0
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = [
        SimpleNamespace(prefix="aaaaaaaaaaaa", object_count=1, total_bytes=10, last_modified=None),
        SimpleNamespace(prefix="bbbbbbbbbbbb", object_count=1, total_bytes=20, last_modified=None),
        SimpleNamespace(prefix="cccccccccccc", object_count=1, total_bytes=30, last_modified=None),
    ]

    rows = _orphan_r2_prefixes(db, r2, [])

    assert [row["prefix"] for row in rows] == ["bbbbbbbbbbbb", "cccccccccccc"]
    r2.scan_recording_prefixes.assert_called_once_with(blacklist=[])


class FakeCursor:
    def __init__(self, fetchone_rows=None, fetchall_rows=None):
        self.fetchone_rows = list(fetchone_rows or [])
        self.fetchall_rows = list(fetchall_rows or [])
        self.executed: list[tuple[str, tuple | list | None]] = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self.fetchone_rows.pop(0) if self.fetchone_rows else None

    def fetchall(self):
        return self.fetchall_rows


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        # DatabaseClient.transaction() only retries BEGIN when the connection
        # is idle, so the double must expose psycopg's transaction status.
        self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

    def cursor(self):
        return self._cursor

    def transaction(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def commit(self):
        pass


class FakeProvider:
    def __init__(self, connection):
        self.connection = connection

    def get_connection(self):
        return self.connection

    def invalidate(self):
        pass

    def close(self):
        pass


def test_replace_recording_after_import_same_hash_upserts_without_soft_delete():
    cursor = FakeCursor(fetchone_rows=[("abc123def456",)])
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))
    recording = _recording("abc123def456")

    updated_items = db.replace_recording_after_import("abc123def456", recording)

    assert updated_items == 0
    assert not any("SET deleted_at = NOW()" in sql for sql, _ in cursor.executed)


def test_find_failed_render_jobs_formats_datetimes():
    created = datetime(2024, 1, 1, 12, 30)
    updated = datetime(2024, 1, 1, 12, 45)
    cursor = FakeCursor(fetchall_rows=[("job_1", "songset_1", "failed", "boom", created, updated)])
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))

    jobs = db.find_failed_render_jobs()

    assert jobs[0]["created_at"] == created.isoformat()
    assert jobs[0]["updated_at"] == updated.isoformat()


def test_list_soft_deleted_songs_with_counts_uses_schema_column_count():
    song_values = (
        "song_1",
        "Deleted Song",
        None,
        None,
        None,
        "Album",
        None,
        "G",
        "G",
        "major",
        "G",
        "G",
        7,
        7,
        "ok",
        "lyrics",
        '["lyrics"]',
        '[{"label": "verse"}]',
        "https://example.com/song",
        1,
        "2024-01-01T00:00:00",
        "2024-01-01T00:00:00",
        "2024-01-02T00:00:00",
        "2024-01-03T00:00:00",
    )
    assert len(song_values) == SONG_COLUMN_COUNT
    cursor = FakeCursor(fetchall_rows=[song_values + (2, 3)])
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))

    rows = db.list_soft_deleted_songs_with_counts()

    assert rows[0]["song"].sections == '[{"label": "verse"}]'
    assert rows[0]["recording_count"] == 2
    assert rows[0]["songset_reference_count"] == 3


def test_list_soft_deleted_recordings_with_counts_uses_schema_column_count():
    recording_values = (
        "a" * 64,
        "aaaaaaaaaaaa",
        "song_1",
        "song.mp3",
        100,
        "2024-01-01T00:00:00",
        "s3://bucket/audio.mp3",
        None,
        None,
        245.3,
        128.0,
        "A",
        "minor",
        0.8,
        "ks_segment_vote_v1",
        0.1,
        0.75,
        '[{"key": "A"}]',
        "2024-01-01T00:10:00",
        -8.2,
        "[0.1]",
        "[0.1]",
        "[]",
        "[4, 512, 24]",
        "completed",
        "analysis_1",
        "completed",
        "lrc_1",
        "2024-01-01T00:00:00",
        "2024-01-02T00:00:00",
        "https://youtu.be/example",
        None,
        None,
        "published",
        "completed",
        "2024-01-03T00:00:00",
        None,  # theme
        None,  # vocal_posture
        None,  # lrc_source
        None,  # r2_vocals_url
        None,  # r2_vocals_dry_url
        None,  # r2_instrumental_url
    )
    assert len(recording_values) == RECORDING_COLUMN_COUNT
    cursor = FakeCursor(fetchall_rows=[recording_values + (4,)])
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))

    rows = db.list_soft_deleted_recordings_with_counts()

    assert rows[0]["recording"].sections == "[]"
    assert rows[0]["recording"].updated_at == "2024-01-02T00:00:00"
    assert rows[0]["songset_reference_count"] == 4


# ---------------------------------------------------------------------------
# New tests for admin-maintenance-improvements-v2
# ---------------------------------------------------------------------------


def test_bytes_to_mb():
    assert _bytes_to_mb(0) == 0
    assert _bytes_to_mb(1_000_000) == 1
    assert _bytes_to_mb(12_500_000) == 12
    assert _bytes_to_mb(999_999) == 1
    assert _bytes_to_mb(None) == 0


def test_format_datetime():
    assert _format_datetime(None) == ""
    assert _format_datetime("") == ""
    assert _format_datetime("2024-01-15T12:30:45.123456") == "2024-01-15 12:30:45"
    assert _format_datetime("2024-01-15T12:30:45") == "2024-01-15 12:30:45"
    assert _format_datetime("not-a-date") == "not-a-date"


def test_transform_rows_converts_byte_fields():
    rows = [{"total_bytes": 12_000_000, "r2_bytes": 5_000_000}]
    result = _transform_rows(rows)
    assert "total_bytes" not in result[0]
    assert "r2_bytes" not in result[0]
    assert result[0]["total_mb"] == 12
    assert result[0]["r2_mb"] == 5


def test_transform_rows_formats_datetime_fields():
    rows = [
        {
            "last_modified": "2024-01-15T12:30:45.999",
            "created_at": "2024-01-10T08:00:00.123",
            "deleted_at": "2024-01-20T18:45:00",
        }
    ]
    result = _transform_rows(rows)
    assert result[0]["last_modified"] == "2024-01-15 12:30:45"
    assert result[0]["created_at"] == "2024-01-10 08:00:00"
    assert result[0]["deleted_at"] == "2024-01-20 18:45:00"


def test_transform_rows_preserves_other_fields():
    rows = [{"prefix": "abc123def456", "object_count": 3, "total_bytes": 1_000_000}]
    result = _transform_rows(rows)
    assert result[0]["prefix"] == "abc123def456"
    assert result[0]["object_count"] == 3
    assert result[0]["total_mb"] == 1


def test_print_manifest_converts_total_bytes_to_mb():
    with patch("stream_of_worship.admin.commands.maintenance.console") as mock_console:
        from stream_of_worship.admin.commands.maintenance import _print_manifest

        _print_manifest(
            [{"prefix": "abc123def456", "total_bytes": 12_000_000}],
            "json",
        )
        output = mock_console.print.call_args[0][0]
        import json as _json

        data = _json.loads(output)
        assert "total_bytes" not in data[0]
        assert data[0]["total_mb"] == 12


def test_print_manifest_formats_last_modified():
    with patch("stream_of_worship.admin.commands.maintenance.console") as mock_console:
        from stream_of_worship.admin.commands.maintenance import _print_manifest

        _print_manifest(
            [{"prefix": "abc123def456", "last_modified": "2024-01-15T12:30:45.999"}],
            "json",
        )
        output = mock_console.print.call_args[0][0]
        import json as _json

        data = _json.loads(output)
        assert data[0]["last_modified"] == "2024-01-15 12:30:45"


def test_print_manifest_formats_deleted_at():
    with patch("stream_of_worship.admin.commands.maintenance.console") as mock_console:
        from stream_of_worship.admin.commands.maintenance import _print_manifest

        _print_manifest(
            [{"id": "song_1", "deleted_at": "2024-01-20T18:45:00.5"}],
            "json",
        )
        output = mock_console.print.call_args[0][0]
        import json as _json

        data = _json.loads(output)
        assert data[0]["deleted_at"] == "2024-01-20 18:45:00"


def _make_soft_deleted_recordings(count: int) -> list[dict]:
    return [
        {
            "recording": _recording(f"prefix{i:04d}"),
            "songset_reference_count": 0,
        }
        for i in range(count)
    ]


def test_list_soft_deletes_defaults_to_limit_20():
    db = FakeMaintenanceDb()
    db._failed_render_jobs = []
    recordings = _make_soft_deleted_recordings(25)
    db.list_soft_deleted_recordings_with_counts = lambda limit=None: recordings[: (limit if limit else len(recordings))]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
    ):
        result = runner.invoke(app, ["maintenance", "list-soft-deletes", "--format", "json"])

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 20


def test_list_soft_deletes_all_shows_all():
    db = FakeMaintenanceDb()
    recordings = _make_soft_deleted_recordings(25)
    db.list_soft_deleted_recordings_with_counts = lambda limit=None: recordings[: (limit if limit else len(recordings))]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
    ):
        result = runner.invoke(
            app, ["maintenance", "list-soft-deletes", "--all", "--format", "json"]
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 25


def test_list_soft_deletes_global_limit_across_entities():
    db = FakeMaintenanceDb()
    songs = [
        {
            "song": Song(
                id=f"song_{i}",
                title=f"Song {i}",
                source_url="https://example.com",
                scraped_at="2024-01-01T00:00:00",
                deleted_at="2024-01-02T00:00:00",
            ),
            "recording_count": 0,
            "songset_reference_count": 0,
        }
        for i in range(15)
    ]
    recordings = _make_soft_deleted_recordings(15)
    db.list_soft_deleted_songs_with_counts = lambda limit=None: songs[: (limit if limit else len(songs))]
    db.list_soft_deleted_recordings_with_counts = lambda limit=None: recordings[: (limit if limit else len(recordings))]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
    ):
        result = runner.invoke(
            app, ["maintenance", "list-soft-deletes", "--entity", "all", "--format", "json"]
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 20


def _make_orphan_prefixes(count: int) -> list:
    return [
        SimpleNamespace(
            prefix=f"prefix{i:04d}",
            object_count=1,
            total_bytes=100 * (i + 1),
            last_modified=datetime(2024, 1, i + 1).isoformat() if i < 28 else None,
        )
        for i in range(count)
    ]


def test_list_r2_waste_defaults_to_limit_20():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = _make_orphan_prefixes(25)

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(app, ["maintenance", "list-r2-waste", "--format", "json"])

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 20


def test_list_r2_waste_all_shows_all():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = _make_orphan_prefixes(25)

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app, ["maintenance", "list-r2-waste", "--all", "--format", "json"]
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 25


def test_list_r2_waste_orders_by_last_modified_asc():
    db = FakeMaintenanceDb()
    r2 = MagicMock()
    r2.scan_recording_prefixes.return_value = [
        SimpleNamespace(
            prefix="old_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=datetime(2023, 1, 1).isoformat(),
        ),
        SimpleNamespace(
            prefix="new_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=datetime(2024, 6, 1).isoformat(),
        ),
        SimpleNamespace(
            prefix="null_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=None,
        ),
        SimpleNamespace(
            prefix="mid_prefix",
            object_count=1,
            total_bytes=100,
            last_modified=datetime(2024, 1, 1).isoformat(),
        ),
    ]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app, ["maintenance", "list-r2-waste", "--all", "--format", "json"]
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    prefixes = [row["prefix"] for row in data]
    assert prefixes == ["old_prefix", "mid_prefix", "new_prefix", "null_prefix"]


def test_sort_by_last_modified_asc_none_sorts_last():
    rows = [
        {"prefix": "a", "last_modified": "2024-01-01T00:00:00"},
        {"prefix": "b", "last_modified": None},
        {"prefix": "c", "last_modified": "2023-01-01T00:00:00"},
    ]
    result = _sort_by_last_modified_asc(rows)
    assert [r["prefix"] for r in result] == ["c", "a", "b"]


def test_sort_by_last_modified_asc_timezone_aware():
    rows = [
        {"prefix": "tz", "last_modified": "2024-06-01T12:00:00+00:00"},
        {"prefix": "naive", "last_modified": "2024-01-01T00:00:00"},
        {"prefix": "none", "last_modified": None},
    ]
    result = _sort_by_last_modified_asc(rows)
    assert [r["prefix"] for r in result] == ["naive", "tz", "none"]


def test_diagnose_render_failures_defaults_to_limit_20():
    db = FakeMaintenanceDb()
    db._failed_render_jobs = [
        {
            "job_id": f"job_{i}",
            "songset_id": f"ss_{i}",
            "status": "failed",
            "error_message": "boom",
            "created_at": "2024-01-01T00:00:00",
            "updated_at": "2024-01-01T00:00:00",
        }
        for i in range(25)
    ]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client"),
    ):
        result = runner.invoke(
            app, ["maintenance", "diagnose-render-failures", "--format", "json"]
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 20


def test_diagnose_render_failures_all_shows_all():
    db = FakeMaintenanceDb()
    db._failed_render_jobs = [
        {
            "job_id": f"job_{i}",
            "songset_id": f"ss_{i}",
            "status": "failed",
            "error_message": "boom",
            "created_at": "2024-01-01T00:00:00",
            "updated_at": "2024-01-01T00:00:00",
        }
        for i in range(25)
    ]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client"),
    ):
        result = runner.invoke(
            app, ["maintenance", "diagnose-render-failures", "--all", "--format", "json"]
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 25


def test_repair_songsets_no_args_lists_songsets_needing_repair():
    db = FakeMaintenanceDb()
    db._songsets_needing_repair = [
        {
            "songset_id": "ss_1",
            "name": "My Songset",
            "created_at": "2024-01-15T12:30:45",
            "song_count": 5,
            "user_email": "user@example.com",
        }
    ]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client"),
    ):
        result = runner.invoke(app, ["maintenance", "repair-songsets", "--format", "json"])

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 1
    assert data[0]["songset_id"] == "ss_1"
    assert data[0]["name"] == "My Songset"
    assert data[0]["created_at"] == "2024-01-15 12:30:45"
    assert data[0]["song_count"] == 5
    assert data[0]["user_email"] == "user@example.com"


def test_repair_songsets_all_lists_all_songsets():
    db = FakeMaintenanceDb()
    db._songsets_needing_repair = [
        {
            "songset_id": f"ss_{i}",
            "name": f"Songset {i}",
            "created_at": "2024-01-15T12:30:45",
            "song_count": i,
            "user_email": f"user{i}@example.com",
        }
        for i in range(25)
    ]

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client"),
    ):
        result = runner.invoke(
            app, ["maintenance", "repair-songsets", "--all", "--format", "json"]
        )

    assert result.exit_code == 0
    import json as _json

    data = _json.loads(result.stdout)
    assert len(data) == 25


def test_repair_songsets_all_confirm_repairs_all():
    db = FakeMaintenanceDb()
    r2 = MagicMock()

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app, ["maintenance", "repair-songsets", "--all", "--confirm", "--format", "json"]
        )

    assert result.exit_code == 0


def test_repair_songsets_songset_id_triggers_repair_mode():
    db = FakeMaintenanceDb()
    r2 = MagicMock()

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client", return_value=r2),
    ):
        result = runner.invoke(
            app,
            ["maintenance", "repair-songsets", "--songset-id", "ss_1", "--format", "json"],
        )

    assert result.exit_code == 0


def test_repair_songsets_confirm_without_target_errors():
    db = FakeMaintenanceDb()

    with (
        patch(
            "stream_of_worship.admin.commands.maintenance.AdminConfig.load",
            return_value=AdminConfig(),
        ),
        patch("stream_of_worship.admin.commands.maintenance.get_db_client", return_value=db),
        patch("stream_of_worship.admin.commands.maintenance.R2Client"),
    ):
        result = runner.invoke(app, ["maintenance", "repair-songsets", "--confirm"])

    assert result.exit_code == 1
    assert "Provide --songset-id, --hash-prefix, or --all --confirm" in result.output


def test_find_songsets_needing_repair_query():
    cursor = FakeCursor(
        fetchall_rows=[
            ("ss_1", "My Songset", datetime(2024, 1, 15, 12, 30, 45), 5, "user@example.com")
        ]
    )
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))

    rows = db.find_songsets_needing_repair()

    assert len(rows) == 1
    assert rows[0]["songset_id"] == "ss_1"
    assert rows[0]["name"] == "My Songset"
    assert rows[0]["created_at"] == "2024-01-15T12:30:45"
    assert rows[0]["song_count"] == 5
    assert rows[0]["user_email"] == "user@example.com"

    sql = cursor.executed[0][0]
    assert "EXISTS" in sql
    assert '"user"' in sql
    assert "LEFT JOIN" in sql


def test_find_songsets_needing_repair_limit_applied():
    cursor = FakeCursor(fetchall_rows=[])
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))

    db.find_songsets_needing_repair(limit=10)

    sql = cursor.executed[0][0]
    assert "LIMIT 10" in sql


def test_find_songsets_needing_repair_no_limit():
    cursor = FakeCursor(fetchall_rows=[])
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))

    db.find_songsets_needing_repair(limit=None)

    sql = cursor.executed[0][0]
    assert "LIMIT" not in sql


def test_find_songsets_needing_repair_user_email_defaults_to_empty():
    cursor = FakeCursor(
        fetchall_rows=[("ss_1", "My Songset", datetime(2024, 1, 15), 3, None)]
    )
    db = DatabaseClient(FakeProvider(FakeConnection(cursor)))

    rows = db.find_songsets_needing_repair()

    assert rows[0]["user_email"] == ""
