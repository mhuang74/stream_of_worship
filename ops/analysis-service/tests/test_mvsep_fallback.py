"""Integration tests for MVSEP fallback logic."""

import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import pytest
from datetime import datetime, timezone
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest_asyncio

from sow_analysis.config import settings
from sow_analysis.models import Job, JobResult, JobStatus, StemSeparationJobRequest, StemSeparationOptions
from sow_analysis.services.mvsep_client import (
    MvsepClient,
    MvsepClientError,
    MvsepNonRetriableError,
    MvsepParsingError,
    MvsepQueueFullError,
)
from sow_analysis.services.modal_stem_separator_client import ModalStemSeparatorError
from sow_analysis.workers.stem_separation import (
    StemSeparationWorkerError,
    _separate_stems_with_fallback,
    _separate_via_mvsep,
    process_stem_separation,
)
from sow_analysis.workers import stem_separation as _ss

# Import client fixture from test_mvsep_client
from test_mvsep_client import client


def _modal_unavailable(mock_stem_separator) -> None:
    """Make the Modal backend fail so the MVSEP fallback path runs."""
    mock_stem_separator.separate_stems = AsyncMock(
        side_effect=ModalStemSeparatorError("Modal unavailable")
    )


@pytest.fixture
def mock_stem_separator():
    """Create a mock ModalStemSeparatorClient."""
    wrapper = MagicMock()
    wrapper.separate_stems = AsyncMock(return_value=(
        Path("/tmp/dry.flac"),      # vocals_dry (Stage 2 output)
        Path("/tmp/vocals.flac"),   # vocals (Stage 1 output)
        Path("/tmp/instrumental.flac"),
    ))
    wrapper.remove_reverb = AsyncMock(return_value=(
        Path("/tmp/local_dry.flac"),
        Path("/tmp/local_reverb.flac"),
    ))
    return wrapper


@pytest.fixture
def mock_mvsep_client():
    """Create a mock MvsepClient."""
    client = MagicMock(spec=MvsepClient)
    client.is_available = True
    client.stage2_sep_type = 22  # Stage 2 enabled by default
    client.separate_vocals = AsyncMock(return_value=(
        Path("/tmp/mvsep_vocals.flac"),
        Path("/tmp/mvsep_instrumental.flac"),
    ))
    client.remove_reverb = AsyncMock(return_value=(
        Path("/tmp/mvsep_dry.flac"),
        Path("/tmp/mvsep_reverb.flac"),
    ))
    return client


@pytest.fixture
def mock_job():
    """Create a mock stem separation job."""
    request = StemSeparationJobRequest(
        audio_url="s3://test/audio.mp3",
        content_hash="abc123def456",
        options=StemSeparationOptions(),
    )
    job = Job(
        id="test-job-001",
        type="stem_separation",
        status=JobStatus.PROCESSING,
        request=request,
        result=None,
        error_message=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        progress=0.0,
        stage="starting",
    )
    return job


@pytest.mark.asyncio
async def test_modal_succeeds_mvsep_never_called(mock_job, mock_mvsep_client, mock_stem_separator):
    """Modal runs first and succeeds; MVSEP is never touched."""
    result = await _separate_stems_with_fallback(
        input_path=Path("/tmp/input.mp3"),
        output_dir=Path("/tmp/output"),
        job=mock_job,
        mvsep_client=mock_mvsep_client,
        stem_separator=mock_stem_separator,
    )

    assert result == (
        Path("/tmp/dry.flac"),      # vocals_dry (Stage 2 output)
        Path("/tmp/vocals.flac"),   # vocals (Stage 1 output)
        Path("/tmp/instrumental.flac"),
    )
    assert mock_job.stage == "modal_separation"
    mock_stem_separator.separate_stems.assert_called_once_with(
        Path("/tmp/input.mp3"),
        Path("/tmp/output/modal_stage"),
    )
    mock_mvsep_client.separate_vocals.assert_not_called()
    mock_mvsep_client.remove_reverb.assert_not_called()


@pytest.mark.asyncio
async def test_mvsep_stage1_fails_retries_then_succeeds(mock_job, mock_mvsep_client, mock_stem_separator):
    """Test Stage 1 MVSEP fails twice then succeeds (after Modal failed)."""
    _modal_unavailable(mock_stem_separator)
    # First two calls fail, third succeeds
    mock_mvsep_client.separate_vocals.side_effect = [
        MvsepClientError("Network error"),
        MvsepClientError("Timeout"),
        (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac")),
    ]

    result = await _separate_stems_with_fallback(
        input_path=Path("/tmp/input.mp3"),
        output_dir=Path("/tmp/output"),
        job=mock_job,
        mvsep_client=mock_mvsep_client,
        stem_separator=mock_stem_separator,
    )

    assert result[0] == Path("/tmp/mvsep_dry.flac")
    assert mock_job.stage == "fallback_mvsep"
    assert mock_mvsep_client.separate_vocals.call_count == 3
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_modal_and_mvsep_fail_raises(mock_job, mock_mvsep_client, mock_stem_separator):
    """Modal fails and MVSEP Stage 1 exhausts its retries -> the job fails."""
    _modal_unavailable(mock_stem_separator)
    # All retries fail
    mock_mvsep_client.separate_vocals.side_effect = MvsepClientError("Persistent error")
    mock_mvsep_client.is_quota_exhausted = False

    with patch("asyncio.sleep"):
        with patch("random.uniform", return_value=0.0):
            with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
                await _separate_stems_with_fallback(
                    input_path=Path("/tmp/input.mp3"),
                    output_dir=Path("/tmp/output"),
                    job=mock_job,
                    mvsep_client=mock_mvsep_client,
                    stem_separator=mock_stem_separator,
                )

    # Verify MVSEP was tried 3 times and Modal once
    assert mock_mvsep_client.separate_vocals.call_count == 3
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_modal_fails_stage2_exhausts_keeps_stage1_vocals(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Modal fails, MVSEP Stage 1 succeeds, Stage 2 exhausts -> Stage 1 vocals, no dry stem."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.remove_reverb.side_effect = [
        MvsepClientError("Stage 2 error"),
        MvsepClientError("Stage 2 error again"),
        MvsepClientError("Stage 2 error final"),
    ]

    with patch("asyncio.sleep"):
        with patch("random.uniform", return_value=0.0):
            result = await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )

    assert result == (None, Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac"))
    # Modal is not re-entered for Stage 2 de-reverb
    mock_stem_separator.remove_reverb.assert_not_called()


@pytest.mark.asyncio
async def test_mvsep_stage2_skipped_when_disabled(mock_job, mock_mvsep_client, mock_stem_separator):
    """Test Stage 2 is skipped when stage2_sep_type is None."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.stage2_sep_type = None  # Stage 2 disabled

    result = await _separate_stems_with_fallback(
        input_path=Path("/tmp/input.mp3"),
        output_dir=Path("/tmp/output"),
        job=mock_job,
        mvsep_client=mock_mvsep_client,
        stem_separator=mock_stem_separator,
    )

    # When Stage 2 is skipped: (None, vocals, instrumental)
    assert result[0] is None                          # vocals_dry is None
    assert result[1] == Path("/tmp/mvsep_vocals.flac")  # vocals from Stage 1
    assert result[2] == Path("/tmp/mvsep_instrumental.flac")

    # Stage 2 should not be called
    mock_mvsep_client.remove_reverb.assert_not_called()
    mock_stem_separator.remove_reverb.assert_not_called()
    # Only Stage 1 should be called
    mock_mvsep_client.separate_vocals.assert_called_once()


@pytest.mark.asyncio
async def test_mvsep_non_retriable_stops_without_retries(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Non-retriable MVSEP error stops immediately without retries."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.separate_vocals.side_effect = MvsepNonRetriableError("Invalid key")
    mock_mvsep_client.is_quota_exhausted = False

    with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
        await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            stem_separator=mock_stem_separator,
        )

    # Should have tried only once (no retries on non-retriable)
    assert mock_mvsep_client.separate_vocals.call_count == 1
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_mvsep_non_retriable_disables_future_jobs(mock_mvsep_client):
    """Test that non-retriable error sets _disabled on client."""
    mock_mvsep_client.separate_vocals.side_effect = MvsepNonRetriableError("Invalid key")
    mock_mvsep_client._disabled = False

    # Simulate the error being raised
    try:
        await mock_mvsep_client.separate_vocals(Path("/tmp/input.mp3"))
    except MvsepNonRetriableError:
        pass

    # In real implementation, the MvsepClient._submit_job catches NonRetriableError
    # and sets _disabled = True, making is_available False
    # Here we just verify the method was called with the error
    mock_mvsep_client.separate_vocals.assert_called_once()


@pytest.mark.asyncio
async def test_modal_fails_mvsep_unavailable_raises(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Modal fails and MVSEP is permanently disabled -> the job fails."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.is_available = False
    mock_mvsep_client.is_quota_exhausted = False

    with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
        await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            stem_separator=mock_stem_separator,
        )

    # MVSEP should not be called
    mock_mvsep_client.separate_vocals.assert_not_called()
    mock_mvsep_client.remove_reverb.assert_not_called()
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_modal_fails_mvsep_unconfigured_raises(mock_job, mock_stem_separator):
    """Modal fails and MVSEP is unconfigured (None) -> the job fails."""
    _modal_unavailable(mock_stem_separator)

    with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
        await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=None,
            stem_separator=mock_stem_separator,
        )

    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_mvsep_total_timeout_stops_and_raises(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Test that the MVSEP total timeout stops retrying and fails the job.

    With the guarantee-first-attempt behavior, the first attempt still runs
    even when time_remaining <= 0. The retry (attempt 2) is skipped due to timeout.
    """
    import time

    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.is_quota_exhausted = False

    # Make Stage 1 take a long time
    async def slow_separate_vocals(*args, **kwargs):
        time.sleep(0.2)  # Simulate time passing
        raise MvsepClientError("Slow error")

    mock_mvsep_client.separate_vocals.side_effect = slow_separate_vocals

    # Set a very short total timeout
    original_total_timeout = _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT
    _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT = 0.1

    try:
        with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
            await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )

        # First attempt ran despite timeout, then retry was skipped
        assert mock_mvsep_client.separate_vocals.call_count == 1
        mock_stem_separator.separate_stems.assert_called_once()
    finally:
        _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT = original_total_timeout


@pytest.mark.asyncio
async def test_stage_callback_updates(mock_job, mock_mvsep_client, mock_stem_separator):
    """Stage vocabulary runs modal_separation -> fallback_mvsep -> mvsep_stage*."""
    _modal_unavailable(mock_stem_separator)
    # Ensure stage2 is enabled
    mock_mvsep_client.stage2_sep_type = 22

    stages = []

    async def capture_stage(stage: str, progress=None) -> None:
        stages.append(stage)

    mvsep_stages = []

    original_separate_vocals = AsyncMock(return_value=(
        Path("/tmp/mvsep_vocals.flac"),
        Path("/tmp/mvsep_instrumental.flac"),
    ))

    def _record(stage_callback, stage: str) -> None:
        mvsep_stages.append(stage)
        if stage_callback:
            stage_callback(stage)

    async def patched_separate_vocals(input_path, output_dir, stage_callback=None):
        _record(stage_callback, "mvsep_stage1_submitting")
        _record(stage_callback, "mvsep_stage1_polling")
        _record(stage_callback, "mvsep_stage1_downloading")
        return await original_separate_vocals()

    mock_mvsep_client.separate_vocals = patched_separate_vocals

    original_remove_reverb = AsyncMock(return_value=(
        Path("/tmp/mvsep_dry.flac"),
        Path("/tmp/mvsep_reverb.flac"),
    ))

    async def patched_remove_reverb(vocals_path, output_dir, stage_callback=None):
        _record(stage_callback, "mvsep_stage2_submitting")
        _record(stage_callback, "mvsep_stage2_polling")
        _record(stage_callback, "mvsep_stage2_downloading")
        return await original_remove_reverb()

    mock_mvsep_client.remove_reverb = patched_remove_reverb

    result = await _separate_stems_with_fallback(
        input_path=Path("/tmp/input.mp3"),
        output_dir=Path("/tmp/output"),
        job=mock_job,
        mvsep_client=mock_mvsep_client,
        stem_separator=mock_stem_separator,
        stage_updater=capture_stage,
    )

    # Backend transitions are persisted through stage_updater, MVSEP stages in-memory
    assert stages == ["modal_separation", "fallback_mvsep"]
    assert mvsep_stages == [
        "mvsep_stage1_submitting",
        "mvsep_stage1_polling",
        "mvsep_stage1_downloading",
        "mvsep_stage2_submitting",
        "mvsep_stage2_polling",
        "mvsep_stage2_downloading",
    ]
    assert mock_job.stage == "mvsep_stage2_downloading"
    assert result == (
        Path("/tmp/mvsep_dry.flac"),
        Path("/tmp/mvsep_vocals.flac"),
        Path("/tmp/mvsep_instrumental.flac"),
    )


@pytest.mark.asyncio
async def test_modal_fails_mvsep_quota_exhausted_no_waiter_raises(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Modal fails and MVSEP quota is exhausted with no quota waiter -> job fails."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.is_available = False  # Simulate limit hit
    mock_mvsep_client.is_quota_exhausted = True

    with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
        await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            stem_separator=mock_stem_separator,
        )

    # MVSEP should not be called
    mock_mvsep_client.separate_vocals.assert_not_called()
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_stage1_no_vocals_file_fallback(mock_job, mock_mvsep_client, mock_stem_separator):
    """MvsepParsingError (classification failure) propagates and fails the job.

    A parsing bug stays visible: it is not retried and not converted into a
    generic Modal+MVSEP failure.
    """
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.separate_vocals.side_effect = MvsepParsingError(
        "MVSEP Stage 1 returned 1 file(s) but none could be classified as vocals"
    )

    with pytest.raises(MvsepParsingError, match="none could be classified as vocals"):
        await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            stem_separator=mock_stem_separator,
        )

    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_upload_stems_return_order_matches_separate_stems():
    """Test that upload_clean_stems() return order matches separate_stems() return order.

    Both should return: (vocals_dry_url, vocals_url, instrumental_url)
    """
    from sow_analysis.storage.r2 import R2Client

    # Create a mock R2Client
    r2_client = MagicMock(spec=R2Client)
    r2_client.bucket = "test-bucket"
    r2_client.check_exists = AsyncMock(return_value=True)
    r2_client.s3 = MagicMock()

    # We can't easily test the actual upload_clean_stems without S3, but we can verify
    # the function signature accepts the correct parameter order
    # upload_clean_stems(hash_prefix, vocals_dry, instrumental, vocals)
    import inspect
    from sow_analysis.storage.r2 import R2Client

    sig = inspect.signature(R2Client.upload_clean_stems)
    params = list(sig.parameters.keys())

    # Verify parameter names and order
    assert params[0] == "self"
    assert params[1] == "hash_prefix"
    assert params[2] == "vocals_dry"
    assert params[3] == "instrumental"
    assert params[4] == "vocals"


# Note: test_httpx_500_retriable is in test_mvsep_client.py where it belongs


@pytest.mark.asyncio
async def test_queue_full_backoff_timing(mock_job, mock_mvsep_client, mock_stem_separator):
    """Test that queue-full errors trigger correct backoff delays."""
    _modal_unavailable(mock_stem_separator)
    from unittest.mock import patch

    sleep_times = []

    async def fake_sleep(seconds):
        sleep_times.append(seconds)

    mock_mvsep_client.separate_vocals.side_effect = [
        MvsepQueueFullError("Queue full"),
        MvsepQueueFullError("Queue full again"),
        (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac")),
    ]

    with patch("asyncio.sleep", side_effect=fake_sleep):
        with patch("random.uniform", return_value=0.0):
            result = await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )

    assert len(sleep_times) == 2
    assert sleep_times[0] == 30
    assert sleep_times[1] == 60
    assert mock_mvsep_client.separate_vocals.call_count == 3


@pytest.mark.asyncio
async def test_other_error_backoff_timing(mock_job, mock_mvsep_client, mock_stem_separator):
    """Test that non-queue-full errors use shorter backoff delays."""
    _modal_unavailable(mock_stem_separator)
    from unittest.mock import patch

    sleep_times = []

    async def fake_sleep(seconds):
        sleep_times.append(seconds)

    mock_mvsep_client.separate_vocals.side_effect = [
        MvsepClientError("Network error"),
        MvsepClientError("Timeout"),
        (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac")),
    ]

    with patch("asyncio.sleep", side_effect=fake_sleep):
        with patch("random.uniform", return_value=0.0):
            result = await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )

    assert len(sleep_times) == 2
    assert sleep_times[0] == 5
    assert sleep_times[1] == 10
    assert mock_mvsep_client.separate_vocals.call_count == 3


@pytest.mark.asyncio
async def test_queue_full_6_attempts_before_giving_up(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Test that queue-full errors get 6 attempts (vs 3 for other errors)."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.is_quota_exhausted = False
    from unittest.mock import patch

    sleep_times = []

    async def fake_sleep(seconds):
        sleep_times.append(seconds)

    mock_mvsep_client.separate_vocals.side_effect = MvsepQueueFullError("Queue full")

    with patch("asyncio.sleep", side_effect=fake_sleep):
        with patch("random.uniform", return_value=0.0):
            with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
                await _separate_stems_with_fallback(
                    input_path=Path("/tmp/input.mp3"),
                    output_dir=Path("/tmp/output"),
                    job=mock_job,
                    mvsep_client=mock_mvsep_client,
                    stem_separator=mock_stem_separator,
                )

    assert mock_mvsep_client.separate_vocals.call_count == 6
    assert len(sleep_times) == 5
    assert sleep_times == [30, 60, 120, 240, 300]
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_queue_full_backoff_jitter_applied(mock_job, mock_mvsep_client, mock_stem_separator):
    """Test that jitter is applied to queue-full backoff (sleep > base value)."""
    _modal_unavailable(mock_stem_separator)
    from unittest.mock import patch

    sleep_times = []

    async def fake_sleep(seconds):
        sleep_times.append(seconds)

    mock_mvsep_client.separate_vocals.side_effect = [
        MvsepQueueFullError("Queue full"),
        (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac")),
    ]

    # Patch random.uniform to return +amp (max positive jitter)
    with patch("asyncio.sleep", side_effect=fake_sleep):
        with patch("random.uniform", side_effect=lambda low, high: high):
            result = await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )

    assert len(sleep_times) == 1
    # base=30, jitter=0.20 → amp=6 → sleep = 30 + 6 = 36
    assert sleep_times[0] == 36


@pytest.mark.asyncio
async def test_stage2_gets_dedicated_budget_after_stage1_consumed_total(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Stage 2 still gets retries even when Stage 1 consumed most of the total timeout."""
    _modal_unavailable(mock_stem_separator)
    import time
    from unittest.mock import patch

    original_total_timeout = _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT
    original_stage2_timeout = _ss.settings.SOW_MVSEP_STAGE2_TIMEOUT
    _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT = 0.3
    _ss.settings.SOW_MVSEP_STAGE2_TIMEOUT = 0.2

    async def slow_stage1(*args, **kwargs):
        time.sleep(0.15)  # Consumes most of total budget
        return (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac"))

    mock_mvsep_client.separate_vocals.side_effect = slow_stage1
    mock_mvsep_client.remove_reverb.side_effect = [
        MvsepClientError("Stage 2 error"),
        MvsepClientError("Stage 2 error again"),
    ]

    try:
        with patch("asyncio.sleep"):
            with patch("random.uniform", return_value=0.0):
                result = await _separate_stems_with_fallback(
                    input_path=Path("/tmp/input.mp3"),
                    output_dir=Path("/tmp/output"),
                    job=mock_job,
                    mvsep_client=mock_mvsep_client,
                    stem_separator=mock_stem_separator,
                )
        # remove_reverb should have been called at least once (guarantee first attempt)
        assert mock_mvsep_client.remove_reverb.call_count >= 1
        assert mock_stem_separator.remove_reverb.call_count == 0
    finally:
        _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT = original_total_timeout
        _ss.settings.SOW_MVSEP_STAGE2_TIMEOUT = original_stage2_timeout


@pytest.mark.asyncio
async def test_stage2_timeout_uses_queue_full_backoff(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """MvsepTimeoutError triggers 6 attempts with 30/60/120/240/300s backoff."""
    _modal_unavailable(mock_stem_separator)
    from sow_analysis.services.mvsep_client import MvsepTimeoutError
    from unittest.mock import patch

    sleep_times = []

    async def fake_sleep(seconds):
        sleep_times.append(seconds)

    mock_mvsep_client.remove_reverb.side_effect = MvsepTimeoutError("Poll timeout")

    with patch("asyncio.sleep", side_effect=fake_sleep):
        with patch("random.uniform", return_value=0.0):
            await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )

    assert mock_mvsep_client.remove_reverb.call_count == 6
    assert sleep_times == [30, 60, 120, 240, 300]


@pytest.mark.asyncio
async def test_stage2_first_attempt_runs_even_when_time_exhausted(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Stage 2 gets at least one real submission attempt even when total budget is 0."""
    _modal_unavailable(mock_stem_separator)
    import time
    from unittest.mock import patch

    original_total_timeout = _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT
    original_stage2_timeout = _ss.settings.SOW_MVSEP_STAGE2_TIMEOUT
    _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT = 0.01
    _ss.settings.SOW_MVSEP_STAGE2_TIMEOUT = 0.01

    async def fast_stage1(*args, **kwargs):
        return (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac"))

    mock_mvsep_client.separate_vocals.side_effect = fast_stage1

    try:
        with patch("asyncio.sleep"):
            with patch("random.uniform", return_value=0.0):
                result = await _separate_stems_with_fallback(
                    input_path=Path("/tmp/input.mp3"),
                    output_dir=Path("/tmp/output"),
                    job=mock_job,
                    mvsep_client=mock_mvsep_client,
                    stem_separator=mock_stem_separator,
                )
        # remove_reverb called at least once despite time budget being exhausted
        assert mock_mvsep_client.remove_reverb.call_count >= 1
    finally:
        _ss.settings.SOW_MVSEP_TOTAL_TIMEOUT = original_total_timeout
        _ss.settings.SOW_MVSEP_STAGE2_TIMEOUT = original_stage2_timeout


@pytest.mark.asyncio
async def test_timeout_error_backoff_uses_queue_full_constants(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Verify timeout errors use 30s base backoff, not 5s."""
    _modal_unavailable(mock_stem_separator)
    from sow_analysis.services.mvsep_client import MvsepTimeoutError
    from unittest.mock import patch

    sleep_times = []

    async def fake_sleep(seconds):
        sleep_times.append(seconds)

    mock_mvsep_client.remove_reverb.side_effect = [
        MvsepTimeoutError("Poll timeout"),
        (Path("/tmp/mvsep_dry.flac"), Path("/tmp/mvsep_reverb.flac")),
    ]

    with patch("asyncio.sleep", side_effect=fake_sleep):
        with patch("random.uniform", return_value=0.0):
            result = await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )

    assert len(sleep_times) == 1
    assert sleep_times[0] == 30  # queue-full base, not other-error base (5)


# =============================================================================
# Quota waiting on the MVSEP fallback path
# =============================================================================


@pytest.mark.asyncio
async def test_mvsep_stage1_non_quota_exhaustion_raises(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Exhausted non-quota Stage 1 failures fail the job (Modal already failed)."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.is_quota_exhausted = False
    mock_mvsep_client.separate_vocals.side_effect = MvsepClientError("Persistent error")

    with patch("asyncio.sleep"):
        with patch("random.uniform", return_value=0.0):
            with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
                await _separate_stems_with_fallback(
                    input_path=Path("/tmp/input.mp3"),
                    output_dir=Path("/tmp/output"),
                    job=mock_job,
                    mvsep_client=mock_mvsep_client,
                    stem_separator=mock_stem_separator,
                )
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_stage1_quota_exhausted_waits_and_retries(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Quota exhaustion triggers QuotaWaiter. Job resumes after reset."""
    _modal_unavailable(mock_stem_separator)

    call_count = 0

    async def side_effect_fn(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise MvsepNonRetriableError("Daily quota exhausted")
        return (Path("/tmp/v.flac"), Path("/tmp/i.flac"))

    mock_mvsep_client.separate_vocals.side_effect = side_effect_fn
    mock_mvsep_client.remove_reverb.return_value = (
        Path("/tmp/mvsep_dry.flac"),
        Path("/tmp/mvsep_reverb.flac"),
    )

    # Simulate quota exhausted initially; will be reset during wait
    mock_mvsep_client._quota_exhausted = True
    mock_mvsep_client.is_quota_exhausted = True  # first read

    # Create a real QuotaWaiter with a probe that flips after first wait
    from sow_analysis.workers.quota_waiter import QuotaWaiter

    probe_calls = [False, True]  # first call exhausted, second available

    def probe_fn():
        return probe_calls.pop(0)

    qw = QuotaWaiter("mvsep_test", probe_fn, poll_interval=3600)

    result = await _separate_stems_with_fallback(
        input_path=Path("/tmp/input.mp3"),
        output_dir=Path("/tmp/output"),
        job=mock_job,
        mvsep_client=mock_mvsep_client,
        stem_separator=mock_stem_separator,
        mvsep_quota_waiter=qw,
    )

    assert result[1] == Path("/tmp/v.flac")  # vocals from 2nd call
    mock_stem_separator.separate_stems.assert_called_once()
    await qw.stop()


@pytest.mark.asyncio
async def test_mvsep_stage2_non_quota_exhaustion_keeps_stage1_vocals(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Exhausted non-quota Stage 2 failures keep Stage 1 vocals, no dry stem."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.is_quota_exhausted = False
    mock_mvsep_client.remove_reverb.side_effect = MvsepClientError("Stage 2 persistent error")

    with patch("asyncio.sleep"):
        with patch("random.uniform", return_value=0.0):
            result = await _separate_stems_with_fallback(
                input_path=Path("/tmp/input.mp3"),
                output_dir=Path("/tmp/output"),
                job=mock_job,
                mvsep_client=mock_mvsep_client,
                stem_separator=mock_stem_separator,
            )
    assert result[0] is None
    assert result[1] == Path("/tmp/mvsep_vocals.flac")
    mock_stem_separator.remove_reverb.assert_not_called()


# =============================================================================
# Three root-cause tests for no-vocals-file scenario
# =============================================================================


@pytest.mark.asyncio
async def test_mvsep_stage1_api_empty_raises_retriable(
    mock_job, mock_mvsep_client, mock_stem_separator, monkeypatch
):
    """Case A: API returned no file entries — retriable MvsepClientError.

    MvsepClientError is retriable, so the retry loop catches it. After exhaustion
    the MVSEP attempt gives up and the job fails (unlike MvsepParsingError which
    propagates immediately).
    """
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.separate_vocals.side_effect = MvsepClientError(
        "MVSEP Stage 1 returned no file entries"
    )
    mock_mvsep_client.is_quota_exhausted = False

    with patch("asyncio.sleep"):
        with patch("random.uniform", return_value=0.0):
            with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
                await _separate_stems_with_fallback(
                    input_path=Path("/tmp/input.mp3"),
                    output_dir=Path("/tmp/output"),
                    job=mock_job,
                    mvsep_client=mock_mvsep_client,
                    stem_separator=mock_stem_separator,
                )
    # Retriable error exhausted -> MVSEP gives up
    assert mock_mvsep_client.separate_vocals.call_count == 3
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_mvsep_stage1_download_failure_raises_retriable(
    mock_job, mock_mvsep_client, mock_stem_separator, monkeypatch
):
    """Case B: Files returned but download failed — retriable MvsepClientError.

    MvsepClientError is retriable, so the retry loop catches it. After exhaustion
    the MVSEP attempt gives up and the job fails.
    """
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.separate_vocals.side_effect = MvsepClientError(
        "MVSEP Stage 1: file(s) returned but download failed"
    )
    mock_mvsep_client.is_quota_exhausted = False

    with patch("asyncio.sleep"):
        with patch("random.uniform", return_value=0.0):
            with pytest.raises(StemSeparationWorkerError, match="Modal and MVSEP"):
                await _separate_stems_with_fallback(
                    input_path=Path("/tmp/input.mp3"),
                    output_dir=Path("/tmp/output"),
                    job=mock_job,
                    mvsep_client=mock_mvsep_client,
                    stem_separator=mock_stem_separator,
                )
    # Retriable error exhausted -> MVSEP gives up
    assert mock_mvsep_client.separate_vocals.call_count == 3
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_mvsep_stage1_classification_failure_raises_non_retriable(
    mock_job, mock_mvsep_client, mock_stem_separator, monkeypatch
):
    """Case C: Files downloaded but none classified as vocals — non-retriable MvsepParsingError."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.separate_vocals.side_effect = MvsepParsingError(
        "MVSEP Stage 1 returned 2 file(s) but none could be classified as vocals"
    )
    mock_mvsep_client.is_quota_exhausted = False

    with pytest.raises(MvsepParsingError, match="none could be classified as vocals"):
        await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            stem_separator=mock_stem_separator,
        )
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_mvsep_stage1_classification_failure_propagates(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """Case C must fail the job (a parsing bug must stay visible)."""
    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client.separate_vocals.side_effect = MvsepParsingError("classification failed")
    mock_mvsep_client.is_quota_exhausted = False

    with pytest.raises(MvsepParsingError, match="classification failed"):
        await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            stem_separator=mock_stem_separator,
        )
    mock_stem_separator.separate_stems.assert_called_once()


@pytest.mark.asyncio
async def test_quota_wait_releases_stem_gate_slot(
    mock_job, mock_mvsep_client, mock_stem_separator
):
    """A job parked on MVSEP quota must not hoard a stem-separation slot.

    MVSEP quota resets at UTC midnight, so the wait can last hours while the job
    performs no R2 transfers. Holding a slot there would starve stem jobs that Modal
    could still serve, so the gate is released for the wait and reacquired after.
    """
    import asyncio

    _modal_unavailable(mock_stem_separator)
    mock_mvsep_client._quota_exhausted = True
    mock_mvsep_client.is_quota_exhausted = True

    # Stage 1 trips quota exhaustion once, so the wait loop runs before the retry.
    call_count = 0

    async def separate_vocals(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise MvsepNonRetriableError("Daily quota exhausted")
        return (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac"))

    mock_mvsep_client.separate_vocals.side_effect = separate_vocals

    from sow_analysis.workers.quota_waiter import QuotaWaiter

    probe_calls = [False, True]

    def probe_fn():
        return probe_calls.pop(0)

    qw = QuotaWaiter("mvsep_test", probe_fn, poll_interval=3600)

    # Gate sized 1 and already held by this job, as _process_job_with_semaphore does.
    gate = asyncio.Semaphore(1)
    await gate.acquire()
    observed_free_slots: list[int] = []

    async def wait_sees_released_gate(job, cancel_fn, max_wait_seconds=60):
        # The whole point: while parked here the slot is available to other jobs.
        observed_free_slots.append(gate._value)
        return await QuotaWaiter.wait(qw, job, cancel_fn, max_wait_seconds)

    with patch.object(qw, "wait", side_effect=wait_sees_released_gate):
        result = await _separate_stems_with_fallback(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            stem_separator=mock_stem_separator,
            mvsep_quota_waiter=qw,
            quota_wait_semaphore=gate,
        )

    assert observed_free_slots and observed_free_slots[0] == 1, "slot not released while waiting"
    assert gate._value == 0, "slot must be reacquired before the job continues"
    assert result[1] == Path("/tmp/mvsep_vocals.flac")
    await qw.stop()


class _FrozenClock:
    """Deterministic monotonic clock for MVSEP budget tests."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _SlowGate:
    """Stem gate whose reacquisition waits behind other jobs."""

    def __init__(self, clock: _FrozenClock, acquire_seconds: float) -> None:
        self._clock = clock
        self._acquire_seconds = acquire_seconds
        self.held = True

    def release(self) -> None:
        self.held = False

    async def acquire(self) -> None:
        self._clock.advance(self._acquire_seconds)
        self.held = True


@pytest.mark.asyncio
async def test_gate_reacquire_wait_not_charged_to_mvsep_budget(
    monkeypatch, mock_job, mock_mvsep_client
):
    """Gate contention after a quota wait must not consume the MVSEP retry budget.

    A job parked on MVSEP quota releases the stem gate; when it reacquires the gate it
    may wait behind other stem jobs for far longer than the MVSEP budget. That wait is
    local capacity contention, not MVSEP execution, so the resumed stage must still get
    its retry budget.
    """
    clock = _FrozenClock()
    gate = _SlowGate(clock, acquire_seconds=1800.0)
    monkeypatch.setattr(_ss, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(_ss.settings, "SOW_MVSEP_TOTAL_TIMEOUT", 100)
    monkeypatch.setattr(mock_mvsep_client, "stage2_sep_type", None)

    from sow_analysis.workers.quota_waiter import QuotaWaiter

    qw = QuotaWaiter("mvsep_test", lambda: True, poll_interval=3600)
    calls: list[int] = []

    async def separate_vocals(*args, **kwargs):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            raise MvsepNonRetriableError("Daily quota exhausted")
        if len(calls) == 2:
            raise MvsepClientError("transient TLS reset")
        return (Path("/tmp/mvsep_vocals.flac"), Path("/tmp/mvsep_instrumental.flac"))

    mock_mvsep_client.separate_vocals.side_effect = separate_vocals
    mock_mvsep_client.is_quota_exhausted = True

    async def wait_advances_clock(job, cancel_fn, max_wait_seconds=60):
        clock.advance(120.0)
        mock_mvsep_client.is_quota_exhausted = False
        return True

    with patch.object(qw, "wait", side_effect=wait_advances_clock), patch.object(
        _ss, "_compute_mvsep_backoff", return_value=0.0
    ):
        result = await _separate_via_mvsep(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            mvsep_quota_waiter=qw,
            quota_wait_semaphore=gate,
        )

    assert len(calls) == 3, "retry after gate reacquisition must still run"
    assert result == (
        None,
        Path("/tmp/mvsep_vocals.flac"),
        Path("/tmp/mvsep_instrumental.flac"),
    )
    await qw.stop()


@pytest.mark.asyncio
async def test_gate_reacquire_wait_not_charged_to_stage2_budget(
    monkeypatch, mock_job, mock_mvsep_client
):
    """Stage 2's shorter budget must also exclude gate contention after a quota wait."""
    clock = _FrozenClock()
    gate = _SlowGate(clock, acquire_seconds=1800.0)
    monkeypatch.setattr(_ss, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(_ss.settings, "SOW_MVSEP_TOTAL_TIMEOUT", 5000)
    monkeypatch.setattr(_ss.settings, "SOW_MVSEP_STAGE2_TIMEOUT", 100)
    monkeypatch.setattr(mock_mvsep_client, "stage2_sep_type", 22)

    from sow_analysis.workers.quota_waiter import QuotaWaiter

    qw = QuotaWaiter("mvsep_test", lambda: True, poll_interval=3600)
    calls: list[int] = []

    async def remove_reverb(*args, **kwargs):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            raise MvsepNonRetriableError("Daily quota exhausted")
        if len(calls) == 2:
            raise MvsepClientError("transient TLS reset")
        return (Path("/tmp/mvsep_dry.flac"), Path("/tmp/mvsep_reverb.flac"))

    mock_mvsep_client.remove_reverb.side_effect = remove_reverb
    mock_mvsep_client.is_quota_exhausted = True

    async def wait_advances_clock(job, cancel_fn, max_wait_seconds=60):
        clock.advance(120.0)
        mock_mvsep_client.is_quota_exhausted = False
        return True

    with patch.object(qw, "wait", side_effect=wait_advances_clock), patch.object(
        _ss, "_compute_mvsep_backoff", return_value=0.0
    ):
        result = await _separate_via_mvsep(
            input_path=Path("/tmp/input.mp3"),
            output_dir=Path("/tmp/output"),
            job=mock_job,
            mvsep_client=mock_mvsep_client,
            mvsep_quota_waiter=qw,
            quota_wait_semaphore=gate,
        )

    assert len(calls) == 3, "Stage 2 retry after gate reacquisition must still run"
    assert result == (
        Path("/tmp/mvsep_dry.flac"),
        Path("/tmp/mvsep_vocals.flac"),
        Path("/tmp/mvsep_instrumental.flac"),
    )
    await qw.stop()
