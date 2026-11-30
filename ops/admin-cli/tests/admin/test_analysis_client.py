"""Tests for AnalysisClient service."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from stream_of_worship.admin.services.analysis import (
    AnalysisClient,
    AnalysisResult,
    AnalysisServiceError,
    JobInfo,
)


@pytest.fixture
def api_key_env(monkeypatch):
    """Set the required API key environment variable."""
    monkeypatch.setenv("SOW_ANALYSIS_API_KEY", "test-api-key")


class TestAnalysisClientInit:
    """Tests for AnalysisClient construction."""

    def test_creates_with_api_key(self, api_key_env):
        """Creates successfully when API key is set."""
        client = AnalysisClient("http://localhost:8000")
        assert client.base_url == "http://localhost:8000"
        assert client.timeout == 30

    def test_stores_base_url_and_timeout(self, api_key_env):
        """Base URL and timeout are stored as attributes."""
        client = AnalysisClient("http://example.com", timeout=60)
        assert client.base_url == "http://example.com"
        assert client.timeout == 60

    def test_strips_trailing_slash(self, api_key_env):
        """Trailing slash is stripped from base URL."""
        client = AnalysisClient("http://localhost:8000/")
        assert client.base_url == "http://localhost:8000"

    def test_raises_without_api_key(self, monkeypatch):
        """Raises ValueError when SOW_ANALYSIS_API_KEY is not set."""
        monkeypatch.delenv("SOW_ANALYSIS_API_KEY", raising=False)

        with pytest.raises(ValueError, match="SOW_ANALYSIS_API_KEY"):
            AnalysisClient("http://localhost:8000")


class TestHealthCheck:
    """Tests for AnalysisClient.health_check."""

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_success(self, mock_get, api_key_env):
        """Returns health data on successful request."""
        mock_response = MagicMock()
        mock_response.json.return_value = {"status": "healthy"}
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        result = client.health_check()

        assert result["status"] == "healthy"
        mock_get.assert_called_once_with(
            "http://localhost:8000/api/v1/health",
            timeout=30,
        )

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_connection_error(self, mock_get, api_key_env):
        """Raises AnalysisServiceError on connection failure."""
        mock_get.side_effect = requests.exceptions.ConnectionError("Connection refused")

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError, match="Cannot connect"):
            client.health_check()


class TestSubmitAnalysis:
    """Tests for AnalysisClient.submit_analysis."""

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_success(self, mock_post, api_key_env):
        """Returns JobInfo on successful submission."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "analysis",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.submit_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
        )

        assert job.job_id == "job-123"
        assert job.status == "queued"
        assert job.job_type == "analysis"

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_options_passed_correctly(self, mock_post, api_key_env):
        """Options are passed in request body."""
        mock_response = MagicMock()
        mock_response.json.return_value = {"job_id": "job-123", "status": "queued", "job_type": "analysis"}
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            generate_stems=False,
            force=True,
        )

        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        assert payload["audio_url"] == "s3://bucket/audio.mp3"
        assert payload["content_hash"] == "abc123"
        assert payload["options"]["generate_stems"] is False
        assert payload["options"]["force"] is True

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_connection_error(self, mock_post, api_key_env):
        """Raises AnalysisServiceError on connection failure."""
        mock_post.side_effect = requests.exceptions.ConnectionError("Connection refused")

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError, match="Cannot connect"):
            client.submit_analysis("s3://bucket/audio.mp3", "abc123")

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_401_unauthorized(self, mock_post, api_key_env):
        """Raises AnalysisServiceError with status_code 401 on auth failure."""
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError) as exc_info:
            client.submit_analysis("s3://bucket/audio.mp3", "abc123")

        assert exc_info.value.status_code == 401
        assert "Authentication failed" in str(exc_info.value)

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_500_server_error(self, mock_post, api_key_env):
        """Raises AnalysisServiceError on server error."""
        mock_response = MagicMock()
        mock_response.status_code = 500
        mock_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            "500 Server Error"
        )
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError):
            client.submit_analysis("s3://bucket/audio.mp3", "abc123")


class TestSubmitFastAnalysis:
    """Tests for AnalysisClient.submit_fast_analysis."""

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_payload_includes_start_bpm(self, mock_post, api_key_env):
        """Verify start_bpm is included in the API payload."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "fast_analyze",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.submit_fast_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
        )

        assert job.job_id == "job-123"
        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        assert payload["options"]["start_bpm"] == 80.0
        assert payload["options"]["hop_length"] == 512

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_custom_start_bpm_passed_through(self, mock_post, api_key_env):
        """Verify custom start_bpm overrides the default."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "fast_analyze",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_fast_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            start_bpm=120.0,
        )

        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        assert payload["options"]["start_bpm"] == 120.0

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_connection_error(self, mock_post, api_key_env):
        """Raises AnalysisServiceError on connection failure."""
        mock_post.side_effect = requests.exceptions.ConnectionError("Connection refused")

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError, match="Cannot connect"):
            client.submit_fast_analysis("s3://bucket/audio.mp3", "abc123")

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_401_unauthorized(self, mock_post, api_key_env):
        """Raises AnalysisServiceError with status_code 401 on auth failure."""
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError) as exc_info:
            client.submit_fast_analysis("s3://bucket/audio.mp3", "abc123")

        assert exc_info.value.status_code == 401
        assert "Authentication failed" in str(exc_info.value)


class TestGetJob:
    """Tests for AnalysisClient.get_job."""

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_queued_job(self, mock_get, api_key_env):
        """Returns JobInfo for queued job."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "analysis",
            "progress": 0.0,
        }
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.get_job("job-123")

        assert job.job_id == "job-123"
        assert job.status == "queued"

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_completed_job_with_result(self, mock_get, api_key_env):
        """Returns JobInfo with AnalysisResult for completed job."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "completed",
            "job_type": "analysis",
            "progress": 1.0,
            "result": {
                "duration_seconds": 245.3,
                "tempo_bpm": 128.5,
                "musical_key": "G",
                "musical_mode": "major",
                "stems_url": "s3://bucket/stems/",
            },
        }
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.get_job("job-123")

        assert job.status == "completed"
        assert job.result is not None
        assert job.result.tempo_bpm == 128.5
        assert job.result.musical_key == "G"
        assert job.result.stems_url == "s3://bucket/stems/"

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_completed_job_parses_trace_url(self, mock_get, api_key_env):
        """JobResult.trace_url carries the dump_llm_trace report URL."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "completed",
            "job_type": "lrc",
            "progress": 1.0,
            "result": {
                "lrc_url": "s3://bucket/l.lrc",
                "trace_url": "http://localhost:8000/debug-dumps/x.html",
            },
        }
        mock_get.return_value = mock_response

        job = AnalysisClient("http://localhost:8000").get_job("job-123")

        assert job.result is not None
        assert job.result.trace_url == "http://localhost:8000/debug-dumps/x.html"

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_failed_job(self, mock_get, api_key_env):
        """Returns JobInfo with error_message for failed job."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "failed",
            "job_type": "analysis",
            "error_message": "Analysis failed: out of memory",
        }
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.get_job("job-123")

        assert job.status == "failed"
        assert job.error_message == "Analysis failed: out of memory"

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_404_not_found(self, mock_get, api_key_env):
        """Raises AnalysisServiceError with status_code 404."""
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError) as exc_info:
            client.get_job("job-nonexistent")

        assert exc_info.value.status_code == 404
        assert "Job not found" in str(exc_info.value)

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_401_unauthorized(self, mock_get, api_key_env):
        """Raises AnalysisServiceError with status_code 401."""
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError) as exc_info:
            client.get_job("job-123")

        assert exc_info.value.status_code == 401


class TestWaitForCompletion:
    """Tests for AnalysisClient.wait_for_completion."""

    @patch("stream_of_worship.admin.services.analysis.AnalysisClient.get_job")
    def test_completes_immediately(self, mock_get_job, api_key_env):
        """Returns immediately if job is already completed."""
        mock_get_job.return_value = JobInfo(
            job_id="job-123",
            status="completed",
            job_type="analysis",
            progress=1.0,
        )

        client = AnalysisClient("http://localhost:8000")
        job = client.wait_for_completion("job-123")

        assert job.status == "completed"
        mock_get_job.assert_called_once_with("job-123")

    @patch("stream_of_worship.admin.services.analysis.time.sleep")
    @patch("stream_of_worship.admin.services.analysis.AnalysisClient.get_job")
    def test_polls_until_complete(self, mock_get_job, mock_sleep, api_key_env):
        """Polls until job completes."""
        mock_get_job.side_effect = [
            JobInfo(job_id="job-123", status="processing", job_type="analysis", progress=0.3),
            JobInfo(job_id="job-123", status="processing", job_type="analysis", progress=0.7),
            JobInfo(job_id="job-123", status="completed", job_type="analysis", progress=1.0),
        ]

        client = AnalysisClient("http://localhost:8000")
        job = client.wait_for_completion("job-123", poll_interval=1.0, timeout=30.0)

        assert job.status == "completed"
        assert mock_get_job.call_count == 3
        assert mock_sleep.call_count == 2

    @patch("stream_of_worship.admin.services.analysis.time.sleep")
    @patch("stream_of_worship.admin.services.analysis.AnalysisClient.get_job")
    def test_returns_on_failure(self, mock_get_job, mock_sleep, api_key_env):
        """Returns when job fails."""
        mock_get_job.side_effect = [
            JobInfo(job_id="job-123", status="processing", job_type="analysis"),
            JobInfo(
                job_id="job-123",
                status="failed",
                job_type="analysis",
                error_message="Out of memory",
            ),
        ]

        client = AnalysisClient("http://localhost:8000")
        job = client.wait_for_completion("job-123")

        assert job.status == "failed"
        assert job.error_message == "Out of memory"

    @patch("stream_of_worship.admin.services.analysis.time.sleep")
    @patch("stream_of_worship.admin.services.analysis.time.time")
    @patch("stream_of_worship.admin.services.analysis.AnalysisClient.get_job")
    def test_timeout(self, mock_get_job, mock_time, mock_sleep, api_key_env):
        """Raises AnalysisServiceError on timeout."""
        mock_time.side_effect = [0, 5, 10, 15]  # Simulates time passing
        mock_get_job.return_value = JobInfo(
            job_id="job-123", status="processing", job_type="analysis"
        )

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError, match="Timed out"):
            client.wait_for_completion("job-123", poll_interval=5.0, timeout=10.0)

    @patch("stream_of_worship.admin.services.analysis.time.sleep")
    @patch("stream_of_worship.admin.services.analysis.AnalysisClient.get_job")
    def test_callback_invoked(self, mock_get_job, mock_sleep, api_key_env):
        """Callback is called with JobInfo each iteration."""
        mock_get_job.side_effect = [
            JobInfo(job_id="job-123", status="processing", job_type="analysis", progress=0.5),
            JobInfo(job_id="job-123", status="completed", job_type="analysis", progress=1.0),
        ]

        callback_calls = []

        def callback(job):
            callback_calls.append(job)

        client = AnalysisClient("http://localhost:8000")
        client.wait_for_completion("job-123", callback=callback)

        assert len(callback_calls) == 2
        assert callback_calls[0].progress == 0.5
        assert callback_calls[1].progress == 1.0


class TestParseJobResponse:
    """Tests for AnalysisClient._parse_job_response."""

    def test_minimal_response(self):
        """Parses minimal job response."""
        data = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "analysis",
        }

        job = AnalysisClient._parse_job_response(data)

        assert job.job_id == "job-123"
        assert job.status == "queued"
        assert job.job_type == "analysis"
        assert job.result is None

    def test_full_response_with_result(self):
        """Parses full response with analysis results."""
        data = {
            "job_id": "job-123",
            "status": "completed",
            "job_type": "analysis",
            "progress": 1.0,
            "stage": "done",
            "created_at": "2024-01-15T10:00:00",
            "updated_at": "2024-01-15T10:05:00",
            "result": {
                "duration_seconds": 245.3,
                "tempo_bpm": 128.5,
                "musical_key": "G",
                "musical_mode": "major",
                "key_confidence": 0.87,
                "loudness_db": -8.2,
                "beats": [0.0, 0.5, 1.0],
                "downbeats": [0.0, 2.0],
                "sections": [{"start": 0.0, "end": 60.0}],
                "embeddings_shape": [768, 512],
                "stems_url": "s3://bucket/stems/",
            },
        }

        job = AnalysisClient._parse_job_response(data)

        assert job.job_id == "job-123"
        assert job.status == "completed"
        assert job.progress == 1.0
        assert job.stage == "done"
        assert job.created_at == "2024-01-15T10:00:00"
        assert job.updated_at == "2024-01-15T10:05:00"

        result = job.result
        assert result is not None
        assert result.duration_seconds == 245.3
        assert result.tempo_bpm == 128.5
        assert result.musical_key == "G"
        assert result.musical_mode == "major"
        assert result.key_confidence == 0.87
        assert result.loudness_db == -8.2
        assert result.beats == [0.0, 0.5, 1.0]
        assert result.downbeats == [0.0, 2.0]
        assert result.sections == [{"start": 0.0, "end": 60.0}]
        assert result.embeddings_shape == [768, 512]
        assert result.stems_url == "s3://bucket/stems/"

    def test_null_result(self):
        """Handles null result field."""
        data = {
            "job_id": "job-123",
            "status": "failed",
            "job_type": "analysis",
            "result": None,
        }

        job = AnalysisClient._parse_job_response(data)

        assert job.status == "failed"
        assert job.result is None


class TestAnalysisResult:
    """Tests for AnalysisResult dataclass."""

    def test_defaults(self):
        """All fields default to None."""
        result = AnalysisResult()
        assert result.duration_seconds is None
        assert result.tempo_bpm is None
        assert result.musical_key is None
        assert result.stems_url is None

    def test_full_fields(self):
        """All fields can be set."""
        result = AnalysisResult(
            duration_seconds=245.3,
            tempo_bpm=128.5,
            musical_key="G",
            musical_mode="major",
            key_confidence=0.87,
            loudness_db=-8.2,
            beats=[0.0, 0.5, 1.0],
            downbeats=[0.0, 2.0],
            sections=[{"start": 0.0, "end": 60.0}],
            embeddings_shape=[768, 512],
            stems_url="s3://bucket/stems/",
        )
        assert result.duration_seconds == 245.3
        assert result.tempo_bpm == 128.5


class TestJobInfo:
    """Tests for JobInfo dataclass."""

    def test_defaults(self):
        """Optional fields have defaults."""
        job = JobInfo(job_id="job-123", status="queued", job_type="analysis")
        assert job.progress == 0.0
        assert job.stage == ""
        assert job.error_message is None
        assert job.result is None

    def test_with_result(self):
        """Can include AnalysisResult."""
        result = AnalysisResult(tempo_bpm=128.5)
        job = JobInfo(
            job_id="job-123",
            status="completed",
            job_type="analysis",
            result=result,
        )
        assert job.result is not None
        assert job.result.tempo_bpm == 128.5


class TestSubmitComponentAnalysis:
    """Tests for AnalysisClient.submit_component_analysis payload coverage."""

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_default_skip_beat_cache_is_false(self, mock_post, api_key_env):
        """Default submit_component_analysis sends options.skip_beat_cache == False."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "component_analysis",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_component_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
        )

        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        assert payload["options"]["skip_beat_cache"] is False

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_skip_beat_cache_true_forwarded(self, mock_post, api_key_env):
        """submit_component_analysis(skip_beat_cache=True) sends options.skip_beat_cache == True."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "component_analysis",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_component_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            skip_beat_cache=True,
        )

        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        assert payload["options"]["skip_beat_cache"] is True

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_full_payload_shape(self, mock_post, api_key_env):
        """All expected fields are present in the payload."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "component_analysis",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_component_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            song_id="song_001",
            sections=[{"label": "chorus", "start": 0.0, "end": 30.0}],
            beats=[0.0, 1.0],
            downbeats=[0.0, 4.0],
            lrc_content="[00:00.00]Line",
            force=True,
            snap_to_downbeat=True,
            energy_aware_roles=True,
            use_stems=True,
            classify_theme=True,
            classify_vocal_posture=True,
            skip_beat_cache=True,
        )

        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        assert payload["audio_url"] == "s3://bucket/audio.mp3"
        assert payload["content_hash"] == "abc123"
        assert payload["song_id"] == "song_001"
        assert payload["sections"] == [{"label": "chorus", "start": 0.0, "end": 30.0}]
        assert payload["beats"] == [0.0, 1.0]
        assert payload["downbeats"] == [0.0, 4.0]
        assert payload["lrc_content"] == "[00:00.00]Line"
        opts = payload["options"]
        assert opts["force"] is True
        assert opts["snap_to_downbeat"] is True
        assert opts["energy_aware_roles"] is True
        assert opts["use_stems"] is True
        assert opts["classify_theme"] is True
        assert opts["classify_vocal_posture"] is True
        assert opts["skip_beat_cache"] is True

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_segmentation_mode_omitted_by_default(self, mock_post, api_key_env):
        """When segmentation_mode is not passed, it should NOT be in the payload."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "component_analysis",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_component_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
        )

        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        opts = payload["options"]
        assert "segmentation_mode" not in opts or opts["segmentation_mode"] is None

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_segmentation_mode_forwarded(self, mock_post, api_key_env):
        """segmentation_mode='llm' is forwarded in options."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "component_analysis",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_component_analysis(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            segmentation_mode="llm",
        )

        call_args = mock_post.call_args
        payload = call_args.kwargs["json"]
        assert payload["options"]["segmentation_mode"] == "llm"

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_segmentation_mode_resolved_parsed_from_result(self, mock_get, api_key_env):
        """segmentation_mode_resolved echo field is parsed from job result."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "completed",
            "job_type": "component_analysis",
            "progress": 1.0,
            "result": {
                "duration_seconds": 180.0,
                "components": [],
                "segmentation_mode_resolved": "repetition",
            },
        }
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.get_job("job-123")

        assert job.result is not None
        assert job.result.segmentation_mode_resolved == "repetition"

    @patch("stream_of_worship.admin.services.analysis.requests.get")
    def test_segmentation_mode_resolved_defaults_none(self, mock_get, api_key_env):
        """segmentation_mode_resolved defaults to None when not echoed."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "completed",
            "job_type": "component_analysis",
            "progress": 1.0,
            "result": {
                "duration_seconds": 180.0,
                "components": [],
            },
        }
        mock_get.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.get_job("job-123")

        assert job.result is not None
        assert job.result.segmentation_mode_resolved is None


class TestSubmitLrcTracePayload:
    """AnalysisClient.submit_lrc must forward song_id and dump_llm_trace."""

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_song_id_top_level_and_trace_in_options(self, mock_post, api_key_env):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-lrc-1",
            "status": "queued",
            "job_type": "lrc",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_lrc(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            lyrics_text="lyrics",
            song_id="song_001",
            dump_llm_trace=True,
        )

        payload = mock_post.call_args.kwargs["json"]
        assert payload["song_id"] == "song_001"
        assert payload["options"]["dump_llm_trace"] is True

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_defaults_empty_song_id_and_false_trace(self, mock_post, api_key_env):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-lrc-2",
            "status": "queued",
            "job_type": "lrc",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_lrc(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            lyrics_text="lyrics",
        )

        payload = mock_post.call_args.kwargs["json"]
        assert payload["song_id"] == ""
        assert payload["options"]["dump_llm_trace"] is False
        assert payload["options"]["lrc_generator"] == "auto"

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_lrc_generator_option_forwarded(self, mock_post, api_key_env):
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-lrc-3",
            "status": "queued",
            "job_type": "lrc",
            "progress": 0.0,
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        client.submit_lrc(
            audio_url="s3://bucket/audio.mp3",
            content_hash="abc123",
            lyrics_text="lyrics",
            lrc_generator="qwen3_asr",
        )

        payload = mock_post.call_args.kwargs["json"]
        assert payload["options"]["lrc_generator"] == "qwen3_asr"


class TestSubmitStemSeparation:
    """Tests for AnalysisClient.submit_stem_separation."""

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_posts_to_the_stem_separation_route(self, mock_post, api_key_env):
        """The job type is selected by the route, not by an options field."""
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "job_id": "job-123",
            "status": "queued",
            "job_type": "stem_separation",
        }
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        job = client.submit_stem_separation("s3://bucket/abc/audio.mp3", "abc", force=True)

        assert job.job_id == "job-123"
        assert job.job_type == "stem_separation"
        url = mock_post.call_args.args[0]
        assert url == "http://localhost:8000/api/v1/jobs/stem-separation"
        assert mock_post.call_args.kwargs["json"] == {
            "audio_url": "s3://bucket/abc/audio.mp3",
            "content_hash": "abc",
            "options": {"force": True},
        }

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_401_unauthorized(self, mock_post, api_key_env):
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_post.return_value = mock_response

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError) as exc_info:
            client.submit_stem_separation("s3://bucket/abc/audio.mp3", "abc")

        assert exc_info.value.status_code == 401

    @patch("stream_of_worship.admin.services.analysis.requests.post")
    def test_connection_error(self, mock_post, api_key_env):
        mock_post.side_effect = requests.exceptions.ConnectionError("Connection refused")

        client = AnalysisClient("http://localhost:8000")
        with pytest.raises(AnalysisServiceError, match="Cannot connect"):
            client.submit_stem_separation("s3://bucket/abc/audio.mp3", "abc")
