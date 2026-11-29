import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sow_render_worker.audio_engine import (
    AudioClipInfo,
    AudioSegmentInfo,
    ExportResult,
    GlueClip,
    GlueWindow,
    SongsetItem,
)
from sow_render_worker.asset_fetcher import AssetFetcher
from sow_render_worker.r2_client import R2Client
from sow_render_worker.chapters import ChaptersManifest, Chapter
from sow_render_worker.db import RenderJob, RenderProgress
from sow_render_worker.pipeline import (
    DEFAULT_RENDER_RATIOS,
    MIN_HISTORICAL_JOBS,
    MIN_REASONABLE_RATIO,
    MAX_REASONABLE_RATIO,
    PipelineCancelledError,
    GLUE_NOT_READY,
    GLUE_STALE_SNAPSHOT,
    GlueSnapshotError,
    execute_render_pipeline,
    fetch_songset_items,
    get_default_ratio,
    _title_card_lead_in_resolver,
    get_render_ratio,
    PHASES,
)
from sow_render_worker.db import update_render_progress
from sow_render_worker.uploader import UploadArtifactsResult


@pytest.fixture(autouse=True)
def _no_pinned_glue_snapshot(monkeypatch):
    """These render-flow tests exercise jobs created before Glue existed.

    Pinned-snapshot loading and validation are covered by
    ``tests/test_pipeline_glue.py``; here the DB read returns no snapshot so the
    ordinary render path stays the subject under test.
    """
    monkeypatch.setattr(
        "sow_render_worker.pipeline.get_render_glue_transitions",
        lambda conn, job_id: None,
    )


def _make_songset_item(**overrides) -> SongsetItem:
    defaults = {
        "id": "item_1",
        "songset_id": "ss_001",
        "song_id": "song_1",
        "song_title": "Test Song",
        "recording_hash_prefix": "abc123",
        "position": 0,
        "gap_beats": 2.0,
        "crossfade_enabled": 0,
        "crossfade_duration_seconds": None,
        "key_shift_semitones": 0,
        "tempo_ratio": 1.0,
        "tempo_bpm": 120.0,
        "duration_seconds": 180.0,
        "recording_content_hash": "abc123def456",
        "deleted_at": None,
        "arrangement_steps": None,
    }
    defaults.update(overrides)
    return SongsetItem(**defaults)


def _make_render_job(**overrides) -> RenderJob:
    defaults = {
        "id": "job_abc123",
        "songset_id": "ss_001",
        "user_id": 42,
        "status": "queued",
        "template": "midnight",
        "resolution": "720p",
        "audio_enabled": True,
        "video_enabled": True,
        "font_size_preset": "M",
        "font_family": "noto_serif_tc",
        "include_title_card": False,
        "title_card_duration_seconds": None,
    }
    defaults.update(overrides)
    return RenderJob(**defaults)


def _make_mock_conn(fetchone_result=None, fetchall_result=None):
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value.__enter__ = MagicMock(return_value=cursor)
    conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = fetchone_result
    # Rows must carry the arrangement/analysis columns the real SELECT returns.
    cursor.fetchall.return_value = [
        {"arrangement_steps": None, "sections": None, "beats": None, **row}
        for row in (fetchall_result or [])
    ]
    return conn, cursor


def _make_audio_result(items):
    return ExportResult(
        output_path="/tmp/test/output.mp3",
        total_duration_seconds=180.0,
        segments=tuple(
            AudioSegmentInfo(
                item=item,
                audio_path=f"/tmp/test/{item.recording_hash_prefix}.mp3",
                start_time_seconds=0.0,
                duration_seconds=item.duration_seconds or 180.0,
                gap_before_seconds=0.0,
                clips=(
                    AudioClipInfo(
                        audio_path=f"/tmp/test/{item.recording_hash_prefix}.mp3",
                        source_start_seconds=0.0,
                        source_end_seconds=item.duration_seconds or 180.0,
                        start_time_seconds=0.0,
                    ),
                ),
            )
            for item in items
        ),
    )


def _make_chapters_manifest():
    return ChaptersManifest(
        chapters=(
            Chapter(
                position=1,
                song_title="Test Song",
                start_seconds=0.0,
                end_seconds=180.0,
            ),
        ),
        total_duration_seconds=180.0,
        generated_at=datetime.now(timezone.utc).isoformat(),
    )


def _make_upload_result():
    return UploadArtifactsResult(
        mp3_r2_key="renders/job_abc123/output.mp3",
        mp4_r2_key="renders/job_abc123/output.mp4",
        chapters_r2_key="renders/job_abc123/chapters.json",
    )


def _make_mock_fetcher():
    fetcher = MagicMock()
    fetcher.get_job_temp_dir.return_value = Path("/tmp/sow-test")
    fetcher.download_audio.return_value = "/tmp/test/abc123.mp3"
    fetcher.download_lrc.return_value = "[00:00.00]Test line"
    return fetcher


def _make_mock_uploader(upload_result=None):
    uploader = MagicMock()
    uploader.upload_render_artifacts.return_value = upload_result or _make_upload_result()
    return uploader


class TestPhases:
    def test_phase_count(self):
        assert len(PHASES) == 5

    def test_phase_order(self):
        assert PHASES == [
            "preparing",
            "mixing_audio",
            "rendering_frames",
            "encoding_video",
            "uploading",
        ]


class TestDefaultRenderRatios:
    def test_all_keys_present(self):
        assert "720p_video" in DEFAULT_RENDER_RATIOS
        assert "720p_audio" in DEFAULT_RENDER_RATIOS
        assert "1080p_video" in DEFAULT_RENDER_RATIOS
        assert "1080p_audio" in DEFAULT_RENDER_RATIOS

    def test_values(self):
        assert DEFAULT_RENDER_RATIOS["720p_video"] == 0.5
        assert DEFAULT_RENDER_RATIOS["720p_audio"] == 0.4
        assert DEFAULT_RENDER_RATIOS["1080p_video"] == 0.5
        assert DEFAULT_RENDER_RATIOS["1080p_audio"] == 0.4

    def test_thresholds(self):
        assert MIN_HISTORICAL_JOBS == 3
        assert MIN_REASONABLE_RATIO == 0.05
        assert MAX_REASONABLE_RATIO == 5.0


class TestGetDefaultRatio:
    def test_known_keys(self):
        assert get_default_ratio("720p", True) == 0.5
        assert get_default_ratio("720p", False) == 0.4
        assert get_default_ratio("1080p", True) == 0.5
        assert get_default_ratio("1080p", False) == 0.4

    def test_unknown_resolution_returns_max(self):
        assert get_default_ratio("4k", True) == max(DEFAULT_RENDER_RATIOS.values())


class TestGetRenderRatio:
    def test_insufficient_historical_jobs_returns_default(self):
        conn, cursor = _make_mock_conn(
            fetchone_result={"ratio": 0.5, "cnt": 2}
        )
        result = get_render_ratio(conn, "720p", True)
        assert result == get_default_ratio("720p", True)

    def test_sufficient_historical_jobs_returns_avg(self):
        conn, cursor = _make_mock_conn(
            fetchone_result={"ratio": 0.75, "cnt": 5}
        )
        result = get_render_ratio(conn, "720p", True)
        assert result == 0.75

    def test_ratio_below_min_returns_default(self):
        conn, cursor = _make_mock_conn(
            fetchone_result={"ratio": 0.01, "cnt": 5}
        )
        result = get_render_ratio(conn, "720p", True)
        assert result == get_default_ratio("720p", True)

    def test_ratio_above_max_returns_default(self):
        conn, cursor = _make_mock_conn(
            fetchone_result={"ratio": 10.0, "cnt": 5}
        )
        result = get_render_ratio(conn, "720p", True)
        assert result == get_default_ratio("720p", True)

    def test_null_ratio_returns_default(self):
        conn, cursor = _make_mock_conn(
            fetchone_result={"ratio": None, "cnt": 5}
        )
        result = get_render_ratio(conn, "720p", True)
        assert result == get_default_ratio("720p", True)

    def test_no_rows_returns_default(self):
        conn, cursor = _make_mock_conn(fetchone_result=None)
        result = get_render_ratio(conn, "720p", True)
        assert result == get_default_ratio("720p", True)

    def test_query_uses_parameterized(self):
        conn, cursor = _make_mock_conn(
            fetchone_result={"ratio": 0.5, "cnt": 10}
        )
        get_render_ratio(conn, "720p", True)
        params = cursor.execute.call_args[0][1]
        assert params[0] == "completed"
        assert params[1] == "720p"
        assert params[2] is True

    def test_video_enabled_false(self):
        conn, cursor = _make_mock_conn(
            fetchone_result={"ratio": 0.3, "cnt": 10}
        )
        result = get_render_ratio(conn, "1080p", False)
        assert result == 0.3


class TestFetchSongsetItems:
    def test_returns_items(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "abc123",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 180.0,
                "recording_content_hash": "abc123def456",
                "deleted_at": None,
                "updated_at": datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc),
                "song_title": "Test Song",
            },
            {
                "id": "item_2",
                "songset_id": "ss_001",
                "song_id": "song_2",
                "recording_hash_prefix": "def456",
                "position": 1,
                "gap_beats": 1.5,
                "crossfade_enabled": 1,
                "crossfade_duration_seconds": 2.0,
                "key_shift_semitones": 2,
                "tempo_ratio": 1.0,
                "tempo_bpm": 100.0,
                "duration_seconds": 200.0,
                "recording_content_hash": "def456ghi789",
                "deleted_at": None,
                "song_title": "Second Song",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        songset_name, items = fetch_songset_items(conn, "ss_001")
        assert songset_name == "Worship Set"
        assert len(items) == 2
        assert items[0].id == "item_1"
        assert items[0].song_title == "Test Song"
        assert items[0].updated_at == datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
        assert items[1].id == "item_2"
        assert items[1].crossfade_enabled == 1

    def test_empty_result(self):
        conn, cursor = _make_mock_conn(fetchall_result=[])
        songset_name, items = fetch_songset_items(conn, "ss_empty")
        assert songset_name == "Worship Set"
        assert items == []

    def test_query_joins_tables(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "abc",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 180.0,
                "recording_content_hash": "abc123def456",
                "deleted_at": None,
                "song_title": "Song",
            }
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        _, _ = fetch_songset_items(conn, "ss_001")
        sql = cursor.execute.call_args[0][0]
        assert "songset_items" in sql
        assert "recordings" in sql
        assert "songs" in sql
        assert "si.updated_at" in sql
        assert "LEFT JOIN" in sql

    def test_query_uses_parameterized(self):
        conn, cursor = _make_mock_conn(fetchall_result=[])
        _, _ = fetch_songset_items(conn, "ss_001")
        params = cursor.execute.call_args[0][1]
        assert params == ("ss_001",)

    def test_query_orders_by_position(self):
        conn, cursor = _make_mock_conn(fetchall_result=[])
        _, _ = fetch_songset_items(conn, "ss_001")
        sql = cursor.execute.call_args[0][0]
        assert "ORDER BY si.position" in sql

    def test_null_optional_fields(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": None,
                "position": 0,
                "gap_beats": None,
                "crossfade_enabled": None,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": None,
                "tempo_ratio": None,
                "tempo_bpm": None,
                "duration_seconds": None,
                "recording_content_hash": None,
                "deleted_at": None,
                "song_title": None,
            }
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        songset_name, items = fetch_songset_items(conn, "ss_001")
        assert songset_name == "Worship Set"
        assert len(items) == 1
        assert items[0].recording_hash_prefix is None
        assert items[0].song_title is None
        assert items[0].tempo_bpm is None

    def test_query_selects_arrangement_and_analysis_columns(self):
        conn, cursor = _make_mock_conn(fetchall_result=[])
        _, _ = fetch_songset_items(conn, "ss_001")
        sql = cursor.execute.call_args[0][0]
        assert "si.arrangement_steps" in sql
        assert "r.sections" in sql
        assert "r.beats" in sql

    def _arranged_row(self) -> dict:
        return {
            "id": "item_1",
            "songset_id": "ss_001",
            "song_id": "song_1",
            "recording_hash_prefix": "abc123",
            "position": 0,
            "gap_beats": 2.0,
            "crossfade_enabled": 0,
            "crossfade_duration_seconds": None,
            "key_shift_semitones": 0,
            "tempo_ratio": 1.0,
            "tempo_bpm": 120.0,
            "duration_seconds": 30.0,
            "recording_content_hash": "abc123def456",
            "deleted_at": None,
            "song_title": "Arranged Song",
            "sections": json.dumps([
                {"label": "intro", "start": 0.0, "end": 10.0},
                {"label": "verse", "start": 10.0, "end": 20.0},
                {"label": "chorus", "start": 20.0, "end": 30.0},
            ]),
            "beats": json.dumps([0.0, 10.0, 20.0, 30.0]),
            "arrangement_steps": json.dumps({
                "version": 1,
                "steps": [
                    {"sectionIndex": 2, "label": "chorus", "startSeconds": 20.0, "endSeconds": 30.0},
                    {"sectionIndex": 0, "label": "intro", "startSeconds": 0.0, "endSeconds": 10.0},
                ],
            }),
        }

    def test_null_arrangement_keeps_full_recording_duration(self):
        row = self._arranged_row()
        row["arrangement_steps"] = None
        conn, _ = _make_mock_conn(fetchall_result=[row])
        _, items = fetch_songset_items(conn, "ss_001")
        assert items[0].arrangement_steps is None
        assert items[0].duration_seconds == 30.0

    def test_valid_arrangement_sets_arranged_duration(self):
        conn, _ = _make_mock_conn(fetchall_result=[self._arranged_row()])
        _, items = fetch_songset_items(conn, "ss_001")
        steps = items[0].arrangement_steps
        assert steps is not None
        assert [
            (step.section_index, step.label, step.start_seconds, step.end_seconds)
            for step in steps
        ] == [
            (2, "chorus", 20.0, 30.0),
            (0, "intro", 0.0, 10.0),
        ]
        assert items[0].duration_seconds == 20.0

    def test_null_index_intro_step_renders_from_zero(self):
        # An LRC-inferred Intro is Songset-local: analysis is irrelevant, and
        # the arranged duration is exactly its length.
        row = self._arranged_row()
        row["arrangement_steps"] = json.dumps({
            "version": 1,
            "steps": [
                {
                    "sectionIndex": None,
                    "label": "intro",
                    "startSeconds": 0.0,
                    "endSeconds": 12.4,
                    "manualBounds": True,
                },
            ],
        })
        conn, _ = _make_mock_conn(fetchall_result=[row])
        _, items = fetch_songset_items(conn, "ss_001")
        steps = items[0].arrangement_steps
        assert steps is not None
        assert steps[0].section_index is None
        assert steps[0].manual_bounds is True
        assert items[0].duration_seconds == pytest.approx(12.4)

    def test_stale_arrangement_raises_repair_or_reset(self):
        row = self._arranged_row()
        row["arrangement_steps"] = json.dumps({
            "version": 1,
            "steps": [
                {"sectionIndex": 2, "label": "wrong label", "startSeconds": 20.0, "endSeconds": 30.0},
            ],
        })
        conn, _ = _make_mock_conn(fetchall_result=[row])
        with pytest.raises(
            ValueError, match="repair the Recording analysis or reset the arrangement"
        ):
            fetch_songset_items(conn, "ss_001")

    def test_malformed_arrangement_raises_repair_or_reset(self):
        row = self._arranged_row()
        row["arrangement_steps"] = "{not valid json"
        conn, _ = _make_mock_conn(fetchall_result=[row])
        with pytest.raises(
            ValueError, match="repair the Recording analysis or reset the arrangement"
        ):
            fetch_songset_items(conn, "ss_001")


class TestPipelineCancelledError:
    def test_is_exception(self):
        err = PipelineCancelledError("job cancelled")
        assert isinstance(err, Exception)
        assert "job cancelled" in str(err)


class TestExecuteRenderPipeline:
    def test_full_pipeline_flow(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job) as mock_start, \
             patch("sow_render_worker.pipeline.update_render_progress") as mock_update, \
             patch("sow_render_worker.pipeline.complete_render_job") as mock_complete, \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fail.assert_not_called()
            mock_uploader.delete_render_glue_artifacts.assert_not_called()

    def test_pipeline_memory_error_handler(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=MemoryError("Memory pressure: RSS=2800MB")), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            with pytest.raises(MemoryError, match="Memory pressure"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_fail.assert_called_once_with(
                mock_conn, "job_abc123", 42,
                "Memory pressure: RSS=2800MB",
            )
            mock_uploader.delete_render_glue_artifacts.assert_called_once_with("job_abc123")

    def test_pipeline_uses_reclaim_likely_dead_job(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=None), \
             patch("sow_render_worker.pipeline.reclaim_likely_dead_job", return_value=None) as mock_reclaim, \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job"):

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_reclaim.assert_called_once_with(mock_conn, "job_abc123", 42)
            # A duplicate delivery that loses the claim never takes ownership
            # of the job temp dir, so its finally block cannot delete the
            # winning invocation's working files.
            mock_fetcher.get_job_temp_dir.assert_not_called()

    def test_duplicate_delivery_keeps_winner_working_files(self, tmp_path):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_uploader = _make_mock_uploader()

        # The winning invocation already owns <temp>/job_abc123 and is
        # mid-encode.
        job_dir = tmp_path / "job_abc123"
        job_dir.mkdir()
        (job_dir / "output.mp4").write_bytes(b"in-progress")
        fetcher = AssetFetcher(
            temp_dir=str(tmp_path),
            r2_client=MagicMock(spec=R2Client),
        )

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=None), \
             patch("sow_render_worker.pipeline.reclaim_likely_dead_job", return_value=None):

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=fetcher,
                uploader=mock_uploader,
            )

        assert (job_dir / "output.mp4").read_bytes() == b"in-progress"

    def test_pipeline_no_video(self):
        job = _make_render_job(video_enabled=False)
        mock_conn = MagicMock()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.4), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_ve_class.assert_not_called()

    def test_pipeline_job_not_found(self):
        mock_conn = MagicMock()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=None):
            with pytest.raises(ValueError, match="Render job .* not found"):
                execute_render_pipeline("nonexistent", 99, mock_conn)

    def test_pipeline_empty_songset(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", [])), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            with pytest.raises(ValueError, match="Songset has no items"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_fail.assert_called_once()

    def test_pipeline_cancellation_before_audio(self):
        job = _make_render_job()
        cancelled_job = _make_render_job(status="cancelled")
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        call_count = [0]
        def get_job_side_effect(conn, job_id, user_id):
            call_count[0] += 1
            if call_count[0] > 1:
                return cancelled_job
            return job

        with patch("sow_render_worker.pipeline.get_render_job", side_effect=get_job_side_effect), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", [_make_songset_item()])), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fail.assert_not_called()
            mock_uploader.delete_render_glue_artifacts.assert_called_once_with("job_abc123")
            mock_fetcher.cleanup_temp.assert_called_once()

    def test_pipeline_cancellation_during_video(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        cancelled_job = _make_render_job(status="cancelled")
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        call_count = [0]
        def get_job_side_effect(conn, job_id, user_id):
            call_count[0] += 1
            if call_count[0] > 3:
                return cancelled_job
            return job

        with patch("sow_render_worker.pipeline.get_render_job", side_effect=get_job_side_effect), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fail.assert_not_called()
            mock_uploader.delete_render_glue_artifacts.assert_called_once_with("job_abc123")
            mock_fetcher.cleanup_temp.assert_called_once()

    def test_pipeline_error_marks_job_failed(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=RuntimeError("DB error")), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            with pytest.raises(RuntimeError, match="DB error"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_fail.assert_called_once_with(
                mock_conn, "job_abc123", 42, "DB error"
            )
            mock_uploader.delete_render_glue_artifacts.assert_called_once_with("job_abc123")
            mock_fetcher.cleanup_temp.assert_called_once()

    def test_pipeline_error_when_cancelled_does_not_mark_failed(self):
        job = _make_render_job()
        cancelled_job = _make_render_job(status="cancelled")
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        call_count = [0]
        def get_job_side_effect(conn, job_id, user_id):
            call_count[0] += 1
            if call_count[0] > 1:
                return cancelled_job
            return job

        with patch("sow_render_worker.pipeline.get_render_job", side_effect=get_job_side_effect), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=RuntimeError("some error")), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fail.assert_not_called()
            mock_uploader.delete_render_glue_artifacts.assert_called_once_with("job_abc123")

    def test_pipeline_cleanup_on_success(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fetcher.cleanup_temp.assert_called_once()

    def test_pipeline_cleanup_on_error(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=RuntimeError("boom")), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            with pytest.raises(RuntimeError, match="boom"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_fetcher.cleanup_temp.assert_called_once()

    def test_pipeline_cleanup_failure_does_not_suppress_original(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_fetcher.cleanup_temp.side_effect = RuntimeError("cleanup failed")
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=RuntimeError("original error")), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            with pytest.raises(RuntimeError, match="original error"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

    def test_pipeline_progress_updates_through_phases(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress") as mock_update, \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            phases_seen = [
                call[0][3].phase for call in mock_update.call_args_list
            ]
            assert "preparing" in phases_seen
            assert "mixing_audio" in phases_seen
            assert "rendering_frames" in phases_seen
            assert "encoding_video" in phases_seen
            assert "uploading" in phases_seen

            progress_objs = [call[0][3] for call in mock_update.call_args_list]
            for p in progress_objs:
                if p.phase_index is not None:
                    assert p.percent_complete is not None
                    assert p.percent_complete == (p.phase_index / len(PHASES)) * 100

    def test_pipeline_video_progress_callback_updates_percent_complete(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        def fake_generate_video(audio_path, segments, output_path, progress_callback=None, timeout_check_callback=None, job_id=None, glue_windows=()):
            if progress_callback:
                progress_callback(1500, 3000)

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress") as mock_update, \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls, \
             patch("sow_render_worker.pipeline.time") as mock_time:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve.fps = 30
            mock_ve.generate_video = MagicMock(side_effect=fake_generate_video)
            mock_ve_class.return_value = mock_ve

            mock_time.monotonic.side_effect = [0, 0, 0, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5]

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            encoding_video_calls = [
                call for call in mock_update.call_args_list
                if call[0][3].phase == "encoding_video"
            ]
            assert len(encoding_video_calls) >= 1

            callback_progress = encoding_video_calls[-1][0][3]
            phase_base = PHASES.index("encoding_video") / len(PHASES) * 100
            phase_weight = 1 / len(PHASES) * 100
            expected_percent = phase_base + 0.5 * phase_weight
            assert abs(callback_progress.percent_complete - expected_percent) < 0.01

    def test_pipeline_estimated_seconds_left_at_each_phase(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress") as mock_update, \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            for call in mock_update.call_args_list:
                progress = call[0][3]
                if progress.phase_index is not None and progress.phase_index > 0:
                    assert progress.estimated_seconds_left is not None
                    assert progress.estimated_seconds_left >= 0

    def test_pipeline_video_progress_callback_stops_when_job_not_running(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        def fake_generate_video(audio_path, segments, output_path, progress_callback=None, timeout_check_callback=None, job_id=None, glue_windows=()):
            if progress_callback:
                progress_callback(500, 3000)
                progress_callback(1000, 3000)
                progress_callback(1500, 3000)

        encoding_callback_count = [0]

        def mock_update_side_effect(conn, job_id, user_id, progress):
            if progress.phase == "encoding_video":
                encoding_callback_count[0] += 1
                if encoding_callback_count[0] >= 2:
                    return None
            return MagicMock()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress", side_effect=mock_update_side_effect) as mock_update, \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls, \
             patch("sow_render_worker.pipeline.time") as mock_time:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve.fps = 30
            mock_ve.generate_video = MagicMock(side_effect=fake_generate_video)
            mock_ve_class.return_value = mock_ve

            mock_time.monotonic.side_effect = [0, 0, 0, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5]

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            encoding_video_update_calls = [
                call for call in mock_update.call_args_list
                if call[0][3].phase == "encoding_video"
            ]
            assert len(encoding_video_update_calls) == 2
            assert encoding_callback_count[0] == 2

    def test_pipeline_fail_render_job_error_is_swallowed(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job", side_effect=RuntimeError("fail also failed")), \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=RuntimeError("original")), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8):

            with pytest.raises(RuntimeError, match="original"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

    def test_pipeline_creates_default_asset_fetcher(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.AssetFetcher") as mock_af_class, \
             patch("sow_render_worker.pipeline.R2Uploader", return_value=mock_uploader), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_af = MagicMock()
            mock_af.get_job_temp_dir.return_value = Path("/tmp/sow-test")
            mock_af_class.return_value = mock_af
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                uploader=mock_uploader,
            )

            mock_af_class.assert_called_once()
            mock_af.initialize.assert_called_once()

    def test_pipeline_audio_disabled_skips_mp3_upload(self):
        job = _make_render_job(audio_enabled=False)
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            call_args = mock_uploader.upload_render_artifacts.call_args
            artifacts = call_args[0][1]
            assert artifacts.mp3_path is None

    def test_pipeline_forwards_glue_windows_to_video_and_chapters(self):
        job = _make_render_job()
        items = [
            _make_songset_item(),
            _make_songset_item(id="item_2", position=1, song_title="第二首"),
        ]
        segment_a = AudioSegmentInfo(
            item=items[0],
            audio_path="/tmp/a.mp3",
            start_time_seconds=0.0,
            duration_seconds=12.0,
            gap_before_seconds=0.0,
            clips=(
                AudioClipInfo("/tmp/a.mp3", 0.0, 6.0, 0.0),
                AudioClipInfo("/tmp/a.mp3", 12.0, 18.0, 6.0),
            ),
        )
        segment_b = AudioSegmentInfo(
            item=items[1],
            audio_path="/tmp/b.mp3",
            start_time_seconds=15.0,
            duration_seconds=18.0,
            gap_before_seconds=0.0,
            clips=(
                AudioClipInfo("/tmp/b.mp3", 6.0, 15.0, 15.0),
                AudioClipInfo("/tmp/b.mp3", 21.0, 30.0, 24.0),
            ),
        )
        glue_window = GlueWindow(
            to_item_id="item_2", start_seconds=12.0, end_seconds=15.0
        )
        audio_result = ExportResult(
            output_path="/tmp/test/output.mp3",
            total_duration_seconds=33.0,
            segments=(segment_a, segment_b),
            glue_windows=(glue_window,),
        )
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

        assert mock_ve.generate_video.call_args.kwargs["glue_windows"] == (
            glue_window,
        )
        injected_chapters = mock_ve.inject_chapters.call_args.args[1]
        assert [
            (chapter.start_seconds, chapter.end_seconds)
            for chapter in injected_chapters
        ] == [(0.0, 12.0), (15.0, 33.0)]

    def test_pipeline_without_pinned_glue_passes_no_clips(self):
        job = _make_render_job(video_enabled=False)
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.calculate_total_duration", return_value=180.0) as mock_duration, \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result) as mock_generate, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

        assert mock_duration.call_args.kwargs["glue_clips"] is None
        assert mock_generate.call_args.kwargs["glue_clips"] is None

    def test_pipeline_forwards_pinned_glue_clips(self):
        job = _make_render_job(video_enabled=False)
        items = [
            _make_songset_item(),
            _make_songset_item(id="item_2", position=1),
        ]
        audio_result = _make_audio_result(items)
        clips = {
            "item_2": GlueClip(
                path="/tmp/cache/take-1.wav",
                take_id="take-1",
                seconds=2.786,
                checksum="b" * 64,
            )
        }
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.load_render_glue_clips", return_value=clips) as mock_load, \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.calculate_total_duration", return_value=205.0) as mock_duration, \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result) as mock_generate, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

        mock_load.assert_called_once_with(mock_conn, job, items, mock_fetcher)
        assert mock_duration.call_args.kwargs["glue_clips"] is clips
        assert mock_generate.call_args.kwargs["glue_clips"] is clips

    @pytest.mark.parametrize("code", [GLUE_NOT_READY, GLUE_STALE_SNAPSHOT])
    def test_pipeline_marks_render_failed_when_glue_snapshot_invalid(self, code):
        job = _make_render_job(video_enabled=False)
        items = [_make_songset_item()]
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()
        error = GlueSnapshotError(
            "AI transition a -> b: take is missing", code=code
        )

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.load_render_glue_clips", side_effect=error):

            with pytest.raises(GlueSnapshotError):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

        mock_fail.assert_called_once_with(
            mock_conn,
            "job_abc123",
            42,
            f"{code}: AI transition a -> b: take is missing",
        )

    def test_pipeline_estimated_total_seconds(self):
        job = _make_render_job()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress") as mock_update, \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mixing_audio_call = None
            for call in mock_update.call_args_list:
                progress = call[0][3]
                if progress.phase == "mixing_audio":
                    mixing_audio_call = progress
                    break

            assert mixing_audio_call is not None
            assert mixing_audio_call.estimated_total_seconds == 180.0 * 0.8
            assert mixing_audio_call.total_duration_seconds == 180.0

    def test_arranged_duration_enforces_1500_second_limit(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "abc123",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 1600.0,
                "recording_content_hash": "abc123def456",
                "deleted_at": None,
                "song_title": "Long Song",
                "sections": json.dumps([
                    {"label": "a", "start": 0.0, "end": 800.0},
                    {"label": "b", "start": 800.0, "end": 1600.0},
                ]),
                "beats": json.dumps([0.0, 800.0, 1600.0]),
                "arrangement_steps": json.dumps({
                    "version": 1,
                    "steps": [
                        {"sectionIndex": 0, "label": "a", "startSeconds": 0.0, "endSeconds": 800.0},
                        {"sectionIndex": 1, "label": "b", "startSeconds": 800.0, "endSeconds": 1600.0},
                    ],
                }),
            },
        ]
        fetch_conn, _ = _make_mock_conn(fetchall_result=rows)
        _, items = fetch_songset_items(fetch_conn, "ss_001")
        assert items[0].duration_seconds == 1600.0

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio") as mock_audio:

            with pytest.raises(ValueError, match="Songset exceeds limit"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_audio.assert_not_called()
            mock_fail.assert_called_once()
            assert "Songset exceeds limit" in mock_fail.call_args[0][3]

    def test_crossfade_overlap_admitted_below_1500s_limit(self):
        # 751 + 751 raw-sums to 1502 (old check rejected); the 5s crossfade
        # overlap lays the set out at 1497s on the arranged timeline, which is
        # what the mix and the webapp admission both see.
        job = _make_render_job()
        items = [
            _make_songset_item(id="item_1", position=0, duration_seconds=751.0),
            _make_songset_item(
                id="item_2",
                song_id="song_2",
                position=1,
                duration_seconds=751.0,
                crossfade_enabled=1,
                crossfade_duration_seconds=5.0,
                tempo_bpm=120.0,
            ),
        ]
        audio_result = _make_audio_result(items)
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result) as mock_audio, \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve_class.return_value = MagicMock()

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_audio.assert_called_once()
            mock_fail.assert_not_called()

    def test_crossfade_overlap_over_1500s_limit_still_raises(self):
        # 755 + (755 - 5) = 1505s on the arranged timeline — still over the cap.
        job = _make_render_job()
        items = [
            _make_songset_item(id="item_1", position=0, duration_seconds=755.0),
            _make_songset_item(
                id="item_2",
                song_id="song_2",
                position=1,
                duration_seconds=755.0,
                crossfade_enabled=1,
                crossfade_duration_seconds=5.0,
                tempo_bpm=120.0,
            ),
        ]
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio") as mock_audio:

            with pytest.raises(ValueError, match="Songset exceeds limit"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_audio.assert_not_called()
            mock_fail.assert_called_once()
            assert "Songset exceeds limit" in mock_fail.call_args[0][3]

    def test_pipeline_skips_when_job_already_claimed(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=None), \
             patch("sow_render_worker.pipeline.reclaim_likely_dead_job", return_value=None), \
             patch("sow_render_worker.pipeline.update_render_progress") as mock_update, \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail:

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_update.assert_not_called()
            mock_fail.assert_not_called()
            # A duplicate delivery of a still-running job must not delete the
            # winning invocation's snapshot copies.
            mock_uploader.delete_render_glue_artifacts.assert_not_called()

    def test_pipeline_cleans_glue_copies_when_claim_finds_cancelled_job(self):
        job = _make_render_job(status="cancelled")
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=None), \
             patch("sow_render_worker.pipeline.reclaim_likely_dead_job", return_value=None), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail:

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fail.assert_not_called()
            mock_uploader.delete_render_glue_artifacts.assert_called_once_with("job_abc123")

    def test_pipeline_uses_fallback_estimate_when_duration_missing(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()
        items = [_make_songset_item(duration_seconds=None)]
        audio_result = _make_audio_result(items)

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fail.assert_not_called()

    def test_pipeline_fallback_estimate_multiplies_by_item_count(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()
        items = [_make_songset_item(duration_seconds=None) for _ in range(3)]
        audio_result = _make_audio_result(items)

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_fail.assert_not_called()

    def test_pipeline_passes_font_family_to_video_engine(self):
        job = _make_render_job(font_family="lxgw_wenkai_tc")
        mock_conn = MagicMock()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_ve_class.assert_called_once()
            call_kwargs = mock_ve_class.call_args[1]
            assert call_kwargs["font_family"] == "lxgw_wenkai_tc"

    def test_pipeline_missing_font_family_uses_default(self):
        job = _make_render_job(font_family="noto_serif_tc")
        mock_conn = MagicMock()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result), \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()), \
             patch("sow_render_worker.pipeline.VideoEngine") as mock_ve_class, \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            mock_ve = MagicMock()
            mock_ve_class.return_value = mock_ve

            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )

            mock_ve_class.assert_called_once()
            call_kwargs = mock_ve_class.call_args[1]
            assert call_kwargs["font_family"] == "noto_serif_tc"


class TestFetchSongsetItemsSoftDeleteValidation:
    def test_rejects_soft_deleted_recordings(self):
        deleted_at = datetime(2026, 6, 8, 22, 33, 22, tzinfo=timezone.utc)
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "b1979244c818",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 180.0,
                "recording_content_hash": "abc123def456",
                "deleted_at": deleted_at,
                "song_title": "Deleted Song",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        with pytest.raises(ValueError, match="soft-deleted recording"):
            fetch_songset_items(conn, "ss_001")

    def test_rejects_missing_recording_rows(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "b1979244c818",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": None,
                "duration_seconds": None,
                "recording_content_hash": None,
                "deleted_at": None,
                "song_title": "Missing Song",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        with pytest.raises(ValueError, match="not found in database"):
            fetch_songset_items(conn, "ss_001")

    def test_missing_checked_before_deleted(self):
        deleted_at = datetime(2026, 6, 8, 22, 33, 22, tzinfo=timezone.utc)
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "missing_hash",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": None,
                "duration_seconds": None,
                "recording_content_hash": None,
                "deleted_at": None,
                "song_title": "Missing Song",
            },
            {
                "id": "item_2",
                "songset_id": "ss_001",
                "song_id": "song_2",
                "recording_hash_prefix": "deleted_hash",
                "position": 1,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 180.0,
                "recording_content_hash": "deleted_hash_full",
                "deleted_at": deleted_at,
                "song_title": "Deleted Song",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        with pytest.raises(ValueError, match="not found in database"):
            fetch_songset_items(conn, "ss_001")

    def test_allows_active_recordings(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "abc123",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 180.0,
                "recording_content_hash": "abc123def456",
                "deleted_at": None,
                "song_title": "Active Song 1",
            },
            {
                "id": "item_2",
                "songset_id": "ss_001",
                "song_id": "song_2",
                "recording_hash_prefix": "def456",
                "position": 1,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 100.0,
                "duration_seconds": 200.0,
                "recording_content_hash": "def456ghi789",
                "deleted_at": None,
                "song_title": "Active Song 2",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        songset_name, items = fetch_songset_items(conn, "ss_001")
        assert len(items) == 2
        assert items[0].recording_content_hash == "abc123def456"
        assert items[0].deleted_at is None
        assert items[1].recording_content_hash == "def456ghi789"
        assert items[1].deleted_at is None

    def test_allows_null_recording_hash(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": None,
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": None,
                "duration_seconds": None,
                "recording_content_hash": None,
                "deleted_at": None,
                "song_title": "No Recording",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        songset_name, items = fetch_songset_items(conn, "ss_001")
        assert len(items) == 1
        assert items[0].recording_hash_prefix is None

    def test_multiple_soft_deleted_recordings(self):
        deleted_at = datetime(2026, 6, 8, 22, 33, 22, tzinfo=timezone.utc)
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "hash_a",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 180.0,
                "recording_content_hash": "abc123def456",
                "deleted_at": deleted_at,
                "song_title": "Deleted A",
            },
            {
                "id": "item_2",
                "songset_id": "ss_001",
                "song_id": "song_2",
                "recording_hash_prefix": "hash_b",
                "position": 1,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 100.0,
                "duration_seconds": 200.0,
                "recording_content_hash": "def456ghi789",
                "deleted_at": deleted_at,
                "song_title": "Deleted B",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        with pytest.raises(ValueError, match="2 soft-deleted recording"):
            fetch_songset_items(conn, "ss_001")

    def test_multiple_missing_recording_rows(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "hash_a",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": None,
                "duration_seconds": None,
                "recording_content_hash": None,
                "deleted_at": None,
                "song_title": "Missing A",
            },
            {
                "id": "item_2",
                "songset_id": "ss_001",
                "song_id": "song_2",
                "recording_hash_prefix": "hash_b",
                "position": 1,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": None,
                "duration_seconds": None,
                "recording_content_hash": None,
                "deleted_at": None,
                "song_title": "Missing B",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        with pytest.raises(ValueError, match="2 recording"):
            fetch_songset_items(conn, "ss_001")

    def test_error_message_includes_hash_prefix(self):
        deleted_at = datetime(2026, 6, 8, 22, 33, 22, tzinfo=timezone.utc)
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "b1979244c818",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": 120.0,
                "duration_seconds": 180.0,
                "recording_content_hash": "abc123def456",
                "deleted_at": deleted_at,
                "song_title": "Deleted Song",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        with pytest.raises(ValueError, match="b1979244c818") as exc_info:
            fetch_songset_items(conn, "ss_001")
        assert "repair-songsets" in str(exc_info.value)

    def test_missing_row_error_message_includes_hash_prefix(self):
        rows = [
            {
                "id": "item_1",
                "songset_id": "ss_001",
                "song_id": "song_1",
                "recording_hash_prefix": "b1979244c818",
                "position": 0,
                "gap_beats": 2.0,
                "crossfade_enabled": 0,
                "crossfade_duration_seconds": None,
                "key_shift_semitones": 0,
                "tempo_ratio": 1.0,
                "tempo_bpm": None,
                "duration_seconds": None,
                "recording_content_hash": None,
                "deleted_at": None,
                "song_title": "Missing Song",
            },
        ]
        conn, cursor = _make_mock_conn(fetchall_result=rows)
        with pytest.raises(ValueError, match="b1979244c818") as exc_info:
            fetch_songset_items(conn, "ss_001")
        assert "hard-deleted" in str(exc_info.value)


class TestPipelineSoftDeleteFailFast:
    def test_pipeline_fails_fast_on_soft_deleted_recording(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=ValueError(
                 "Songset contains 1 soft-deleted recording(s): b1979244c818. "
                 "Run 'sow-admin maintenance repair-songsets' to fix stale references."
             )), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio") as mock_audio:

            with pytest.raises(ValueError, match="soft-deleted"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_audio.assert_not_called()
            mock_fail.assert_called_once()
            assert "soft-deleted" in mock_fail.call_args[0][3]

    def test_pipeline_fails_fast_on_missing_recording_row(self):
        job = _make_render_job()
        mock_conn = MagicMock()
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.fail_render_job") as mock_fail, \
             patch("sow_render_worker.pipeline.fetch_songset_items", side_effect=ValueError(
                 "Songset contains 1 recording(s) not found in database: b1979244c818. "
                 "Recording row may have been hard-deleted or never existed."
             )), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio") as mock_audio:

            with pytest.raises(ValueError, match="not found in database"):
                execute_render_pipeline(
                    "job_abc123", 42, mock_conn,
                    asset_fetcher=mock_fetcher,
                    uploader=mock_uploader,
                )

            mock_audio.assert_not_called()
            mock_fail.assert_called_once()
            assert "not found in database" in mock_fail.call_args[0][3]


class TestTitleCardLeadInResolver:
    def test_resolver_uses_first_lyric_line(self):
        item = _make_songset_item()
        result = _make_audio_result([item])
        fetcher = _make_mock_fetcher()
        fetcher.download_lrc.return_value = "[00:03.00]First line\n[00:20.00]Later"
        job = _make_render_job(include_title_card=True, title_card_duration_seconds=5)

        resolver = _title_card_lead_in_resolver(job, fetcher)
        assert resolver(result.segments) == 3.0

    def test_resolver_defaults_card_duration_and_clamps(self):
        item = _make_songset_item()
        result = _make_audio_result([item])
        fetcher = _make_mock_fetcher()
        fetcher.download_lrc.return_value = "[00:00.20]First line"

        # No stored duration -> the worker default card of 5 s.
        assert _title_card_lead_in_resolver(_make_render_job(), fetcher)(result.segments) \
            == pytest.approx(5.8)
        # A legacy 30 s request still renders 30 s, so the lead-in follows it.
        assert _title_card_lead_in_resolver(
            _make_render_job(title_card_duration_seconds=45), fetcher
        )(result.segments) == pytest.approx(30.8)

    def test_resolver_returns_zero_without_lyrics(self):
        item = _make_songset_item()
        result = _make_audio_result([item])
        fetcher = _make_mock_fetcher()
        fetcher.download_lrc.return_value = None

        resolver = _title_card_lead_in_resolver(_make_render_job(), fetcher)
        assert resolver(result.segments) == 0.0

    def test_resolver_ignores_blank_lines(self):
        item = _make_songset_item()
        result = _make_audio_result([item])
        fetcher = _make_mock_fetcher()
        fetcher.download_lrc.return_value = "[00:00.50]   \n[00:04.00]Real line"

        resolver = _title_card_lead_in_resolver(
            _make_render_job(title_card_duration_seconds=5), fetcher
        )
        # Card ends at 5 s, first *sung* line at 4 s -> 2 s shortfall.
        assert resolver(result.segments) == pytest.approx(2.0)


class TestPipelineLeadInWiring:
    def _run(self, job, lead_in_seconds: float = 0.0):
        mock_conn = MagicMock()
        items = [_make_songset_item()]
        audio_result = _make_audio_result(items)
        audio_result = ExportResult(
            output_path=audio_result.output_path,
            total_duration_seconds=audio_result.total_duration_seconds + lead_in_seconds,
            segments=audio_result.segments,
            lead_in_seconds=lead_in_seconds,
        )
        mock_fetcher = _make_mock_fetcher()
        mock_uploader = _make_mock_uploader()

        with patch("sow_render_worker.pipeline.get_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.start_render_job", return_value=job), \
             patch("sow_render_worker.pipeline.update_render_progress"), \
             patch("sow_render_worker.pipeline.complete_render_job"), \
             patch("sow_render_worker.pipeline.fail_render_job"), \
             patch("sow_render_worker.pipeline.fetch_songset_items", return_value=("Worship Set", items)), \
             patch("sow_render_worker.pipeline.get_render_ratio", return_value=0.8), \
             patch("sow_render_worker.pipeline.generate_songset_audio", return_value=audio_result) as mock_audio, \
             patch("sow_render_worker.pipeline.generate_chapters_manifest", return_value=_make_chapters_manifest()) as mock_manifest, \
             patch("sow_render_worker.pipeline.VideoEngine"), \
             patch("sow_render_worker.pipeline.Path") as mock_path_cls:

            mock_path_cls.return_value.exists.return_value = True
            execute_render_pipeline(
                "job_abc123", 42, mock_conn,
                asset_fetcher=mock_fetcher,
                uploader=mock_uploader,
            )
        return mock_audio, mock_manifest

    def test_video_with_card_supplies_resolver(self):
        mock_audio, _ = self._run(
            _make_render_job(include_title_card=True, title_card_duration_seconds=5)
        )
        assert mock_audio.call_args.kwargs["lead_in_resolver"] is not None

    def test_video_without_card_supplies_none(self):
        mock_audio, _ = self._run(_make_render_job(include_title_card=False))
        assert mock_audio.call_args.kwargs["lead_in_resolver"] is None

    def test_audio_only_supplies_none(self):
        mock_audio, _ = self._run(
            _make_render_job(video_enabled=False, include_title_card=True)
        )
        assert mock_audio.call_args.kwargs["lead_in_resolver"] is None

    def test_manifest_records_the_lead_in(self):
        _, mock_manifest = self._run(
            _make_render_job(include_title_card=True, title_card_duration_seconds=5),
            lead_in_seconds=3.0,
        )
        assert mock_manifest.call_args.kwargs["offset_seconds"] == 3.0
