"""Stem separation worker for generating dry vocals and instrumental.

Ports the algorithm from poc/gen_clean_vocal_stem.py to run as an analysis service job.
Modal (`sow-stems`, modal_apps/stem_separator_app.py) is the primary backend: it runs
the two-stage pipeline (Mel-Band Roformer + UVR-De-Echo) on a GPU with no external
quota. The MVSEP cloud API is the per-stage secondary, used only when Modal fails.
"""

import asyncio
import logging
import random
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Awaitable, Callable, Optional, Tuple

from ..config import settings
from ..models import Job, JobResult, JobStatus, StemSeparationJobRequest
from ..storage.cache import CacheManager
from ..storage.r2 import R2Client

if TYPE_CHECKING:
    from ..services.modal_stem_separator_client import ModalStemSeparatorClient
    from ..services.mvsep_client import MvsepClient
    from .quota_waiter import QuotaWaiter

# Import exception at module level to avoid local imports in retry loops
from ..services.mvsep_client import (
    MvsepNonRetriableError,
    MvsepParsingError,
    MvsepQueueFullError,
    MvsepTimeoutError,
)

logger = logging.getLogger(__name__)

# Async callback: (stage: str, progress: Optional[float]) -> None
StageUpdater = Callable[[str, "Optional[float]"], "Awaitable[None]"]

MVSEP_MAX_RETRIES = 3
MVSEP_QUEUE_FULL_MAX_RETRIES = 6

# Queue-full (retriable, long): 30, 60, 120, 240, 300... + ±20% jitter, cap 300s
QUEUE_FULL_BACKOFF_BASE = 30.0
QUEUE_FULL_BACKOFF_FACTOR = 2.0
QUEUE_FULL_BACKOFF_CAP = 300.0
QUEUE_FULL_BACKOFF_JITTER = 0.20

# Other retriable errors: 5, 10, 20... (matches current behavior, now via formula)
OTHER_ERROR_BACKOFF_BASE = 5.0
OTHER_ERROR_BACKOFF_FACTOR = 2.0
OTHER_ERROR_BACKOFF_CAP = 20.0
OTHER_ERROR_BACKOFF_JITTER = 0.20

# Legacy stem name mappings for cache backward compatibility
CACHE_STEM_LEGACY_NAMES = {
    "vocals_dry": "vocals_clean",
    "vocals": "vocals_reverb",
    "instrumental": "instrumental_clean",
}

CACHE_DIR_LEGACY = "stems_clean"


class StemSeparationWorkerError(Exception):
    """Base exception for stem separation worker errors."""

    pass


def _compute_mvsep_backoff(
    attempt: int,
    *,
    base: float,
    factor: float,
    cap: float,
    jitter: float,
) -> float:
    """Exponential backoff with ±jitter. attempt is 1-indexed."""
    raw = base * (factor ** (attempt - 1))
    capped = min(raw, cap)
    amp = capped * jitter
    return max(0.0, capped + random.uniform(-amp, amp))


async def _run_mvsep_stage_with_retries(
    stage_name: str,
    stage_fn,
    job: Job,
    time_remaining_fn,
) -> Optional[tuple]:
    """Run a single MVSEP stage with retry/backoff logic.

    Args:
        stage_name: "Stage 1" or "Stage 2" for logging.
        stage_fn: Async callable that performs the MVSEP operation.
        job: Job being processed (for stage updates).
        time_remaining_fn: Callable returning remaining seconds.

    Returns:
        Result tuple on success, None on exhaustion/non-retriable.
    """
    max_attempts = MVSEP_MAX_RETRIES

    for attempt in range(1, MVSEP_QUEUE_FULL_MAX_RETRIES + 1):
        if attempt > max_attempts:
            break
        if attempt > 1 and time_remaining_fn() <= 0:
            logger.warning(f"MVSEP timeout budget exhausted during {stage_name}, using fallback")
            break

        try:
            result = await stage_fn()
            logger.info(f"MVSEP {stage_name} succeeded on attempt {attempt}")
            return result
        except MvsepParsingError:
            # Parsing/classification bug — non-retriable, must propagate up to fail
            # the job instead of failing over (a parsing bug must stay visible).
            raise
        except Exception as e:
            if isinstance(e, MvsepNonRetriableError):
                logger.error(f"MVSEP {stage_name} non-retriable error: {e}")
                break
            if isinstance(e, (MvsepQueueFullError, MvsepTimeoutError)):
                max_attempts = MVSEP_QUEUE_FULL_MAX_RETRIES
                backoff = _compute_mvsep_backoff(
                    attempt,
                    base=QUEUE_FULL_BACKOFF_BASE,
                    factor=QUEUE_FULL_BACKOFF_FACTOR,
                    cap=QUEUE_FULL_BACKOFF_CAP,
                    jitter=QUEUE_FULL_BACKOFF_JITTER,
                )
                backoff_label = "timeout" if isinstance(e, MvsepTimeoutError) else "queue full"
            else:
                backoff = _compute_mvsep_backoff(
                    attempt,
                    base=OTHER_ERROR_BACKOFF_BASE,
                    factor=OTHER_ERROR_BACKOFF_FACTOR,
                    cap=OTHER_ERROR_BACKOFF_CAP,
                    jitter=OTHER_ERROR_BACKOFF_JITTER,
                )
                backoff_label = "error"
            logger.warning(f"MVSEP {stage_name} attempt {attempt} failed ({backoff_label}): {e}")
            if attempt >= max_attempts:
                logger.error(f"MVSEP {stage_name} exhausted all {max_attempts} retries")
                break
            wait = min(backoff, time_remaining_fn())
            if wait > 0:
                logger.info(
                    f"MVSEP {stage_name} waiting {wait:.0f}s before retry ({backoff_label})"
                )
                await asyncio.sleep(wait)

    return None


def find_cached_stem(cache_manager: "CacheManager", hash_32: str, stem_name: str) -> Optional[Path]:
    """Find a cached stem file, trying new name/dir then legacy fallback.

    Checks the new cache directory (stems/) first, then the old directory
    (stems_clean/) for backward compatibility. When a legacy file is found,
    it is lazily migrated (renamed) to the new path to avoid repeated
    fallback lookups.

    Args:
        cache_manager: Cache manager instance
        hash_32: 32-character content hash
        stem_name: Stem name (e.g., "vocals_dry", "vocals", "instrumental")

    Returns:
        Path if found (possibly after migration), None otherwise.
    """
    new_dir = cache_manager.cache_dir / "stems" / hash_32
    old_dir = cache_manager.cache_dir / CACHE_DIR_LEGACY / hash_32

    # Try new directory, new name
    primary = new_dir / f"{stem_name}.flac"
    if primary.exists():
        return primary

    # Try new directory, legacy name
    legacy_name = CACHE_STEM_LEGACY_NAMES.get(stem_name)
    if legacy_name:
        legacy_in_new = new_dir / f"{legacy_name}.flac"
        if legacy_in_new.exists():
            # Migrate: rename legacy file to new name in new dir
            primary.parent.mkdir(parents=True, exist_ok=True)
            legacy_in_new.rename(primary)
            return primary

    # Try old directory, new name
    if old_dir.exists():
        primary_in_old = old_dir / f"{stem_name}.flac"
        if primary_in_old.exists():
            # Migrate: move file from old dir to new dir
            primary.parent.mkdir(parents=True, exist_ok=True)
            primary_in_old.rename(primary)
            return primary

    # Try old directory, legacy name
    if legacy_name and old_dir.exists():
        legacy_in_old = old_dir / f"{legacy_name}.flac"
        if legacy_in_old.exists():
            # Migrate: move file from old dir to new dir with new name
            primary.parent.mkdir(parents=True, exist_ok=True)
            legacy_in_old.rename(primary)
            return primary

    return None


def _set_job_stage(job: Job, stage: str) -> None:
    """Update job stage in memory (does not persist to store)."""
    from datetime import datetime, timezone

    job.stage = stage
    job.updated_at = datetime.now(timezone.utc)


async def _update_stage(
    job: Job,
    stage_updater: Optional[StageUpdater],
    stage: str,
    progress: Optional[float] = None,
) -> None:
    """Update stage via callback or in-memory, never raising."""
    if stage_updater is not None:
        try:
            await stage_updater(stage, progress)
        except Exception as exc:
            logger.error("stage_updater raised during '%s' (continuing): %s", stage, exc)
    else:
        _set_job_stage(job, stage)


async def _separate_via_mvsep(
    input_path: Path,
    output_dir: Path,
    job: Job,
    mvsep_client: "MvsepClient",
    stage_updater: Optional[StageUpdater] = None,
    mvsep_quota_waiter: Optional["QuotaWaiter"] = None,
    quota_wait_semaphore: Optional[asyncio.Semaphore] = None,
) -> Tuple[Optional[Path], Optional[Path], Optional[Path]]:
    """Run the MVSEP two-stage path (the secondary backend).

    MVSEP quota exhaustion waits for the free-tier reset first (see
    mvsep_quota_waiter). A stage that exhausts its retries ends the MVSEP attempt:
    Stage 1 gives up entirely, Stage 2 returns Stage 1's vocals with no dry stem.

    Args:
        input_path: Path to input audio file
        output_dir: Directory for output files
        job: Job being processed (for stage updates)
        mvsep_client: MVSEP client (the caller guarantees it is configured)
        stage_updater: Optional async callback to persist stage transitions to DB.
            When None, falls back to in-memory _set_job_stage().
        mvsep_quota_waiter: Optional QuotaWaiter used to block while MVSEP free-tier
            quota is exhausted. When None, a quota-exhausted job gives up on MVSEP.
        quota_wait_semaphore: Optional stem-separation gate semaphore that the caller
            holds. It is released while this job is parked on the MVSEP quota wait and
            reacquired before returning: that wait can last until the UTC-midnight
            reset and performs no R2 transfers, so holding a slot there would starve
            jobs that still have Modal capacity.

    Returns:
        Tuple of (vocals_dry_path, vocals_path, instrumental_path), or
        (None, None, None) when MVSEP produced nothing.
        vocals_dry_path is None when Stage 2 is disabled or skipped.
    """
    total_start = time.monotonic()
    total_wait_seconds = [0.0]
    stage2_wait_seconds = [0.0]
    # Initialized before the first _wait_for_mvsep_quota() call: that closure reads
    # this cell to attribute wait time to the right stage budget.
    stage2_start: Optional[float] = None

    async def _safe_stage_updater(stage: str, progress: Optional[float] = None) -> None:
        await _update_stage(job, stage_updater, stage, progress)

    async def _wait_for_mvsep_quota() -> bool:
        """Wait for MVSEP quota to reset. Returns True if available, False if cancelled.

        The caller's stem-separation slot is released for the duration of the wait:
        quota resets at UTC midnight, so a parked job can hold the slot for hours
        while performing no R2 transfers, starving stem jobs that Modal could still
        serve. ``_separate_via_mvsep`` reacquires the slot before returning. The time
        spent reacquiring the slot is attributed to the same suspended counters, so
        waiting behind other jobs does not consume the MVSEP execution budgets.
        """
        if mvsep_quota_waiter is None:
            return False
        await mvsep_quota_waiter.mark_exhausted()
        gate = quota_wait_semaphore
        if gate is not None:
            gate.release()
        try:
            await _safe_stage_updater("waiting_for_mvsep_quota_reset", None)
            while True:
                wait_start = time.monotonic()
                available = await mvsep_quota_waiter.wait(
                    job, lambda: job.status == JobStatus.CANCELLED, max_wait_seconds=60
                )
                wait_duration = time.monotonic() - wait_start
                total_wait_seconds[0] += wait_duration
                if stage2_start is not None:
                    stage2_wait_seconds[0] += wait_duration
                if available:
                    return True
                if job.status == JobStatus.CANCELLED:
                    return False
                # Heartbeat: refresh updated_at
                await _safe_stage_updater("waiting_for_mvsep_quota_reset", None)
        finally:
            if gate is not None:
                # Reacquire before returning: leaving it released would inflate the
                # gate's counter and silently admit extra concurrent jobs. Cancellation
                # here is cooperative (``job.status == CANCELLED`` makes wait() return
                # False), so this acquire is not interrupted; a hard task cancel landing
                # inside this await with every slot taken would leak one, which the
                # service never does (it cancels jobs by status, not by task.cancel).
                acquire_start = time.monotonic()
                await gate.acquire()
                acquire_duration = time.monotonic() - acquire_start
                # Time blocked behind other stem jobs is local capacity contention,
                # not MVSEP work: exclude it from the MVSEP execution budgets so a
                # resumed job keeps its full retry budget after a long gate wait.
                total_wait_seconds[0] += acquire_duration
                if stage2_start is not None:
                    stage2_wait_seconds[0] += acquire_duration

    def _quota_exhausted() -> bool:
        return mvsep_client.is_quota_exhausted

    # Check if MVSEP is available
    if not mvsep_client.is_available:
        if not _quota_exhausted():
            # Permanently disabled (bad key, unreachable API) — no point waiting.
            logger.warning("MVSEP unavailable; MVSEP cannot separate stems for this job")
            return (None, None, None)
        # Quota exhausted -> wait for the free-tier reset, then run Stage 1.
        available = await _wait_for_mvsep_quota()
        if job.status == JobStatus.CANCELLED:
            return (None, None, None)
        if not available:
            # No quota waiter configured (or the wait gave up): MVSEP stays unusable.
            logger.warning("MVSEP quota exhausted with no quota waiter; giving up on MVSEP")
            return (None, None, None)

    def _time_remaining() -> float:
        elapsed = time.monotonic() - total_start - total_wait_seconds[0]
        return settings.SOW_MVSEP_TOTAL_TIMEOUT - elapsed

    def _stage2_time_remaining() -> float:
        # Combined: must respect both the outer total cap and Stage 2's dedicated budget
        total_remaining = settings.SOW_MVSEP_TOTAL_TIMEOUT - (
            time.monotonic() - total_start - total_wait_seconds[0]
        )
        if stage2_start is None:
            return total_remaining
        stage2_remaining = settings.SOW_MVSEP_STAGE2_TIMEOUT - (
            time.monotonic() - stage2_start - stage2_wait_seconds[0]
        )
        return min(total_remaining, stage2_remaining)

    # Helper to update job stage
    def stage_callback(stage: str) -> None:
        _set_job_stage(job, stage)
        logger.info(f"MVSEP stage: {stage}")

    # --- Stage 1: Vocal separation ---
    stage1_dir = output_dir / "mvsep_stage1"

    async def _stage1_fn():
        return await mvsep_client.separate_vocals(input_path, stage1_dir, stage_callback)

    # Point 2: Stage 1 with quota-wait retry loop
    stage1_result: Optional[tuple] = None
    while True:
        stage1_result = await _run_mvsep_stage_with_retries(
            "Stage 1", _stage1_fn, job, _time_remaining
        )
        if stage1_result is not None:
            break
        if not _quota_exhausted():
            break  # Non-quota failure -> MVSEP cannot deliver
        if mvsep_quota_waiter is None:
            logger.warning("MVSEP quota exhausted with no quota waiter; giving up on MVSEP")
            break
        # Quota exhausted -> wait for the free-tier reset, then retry Stage 1
        available = await _wait_for_mvsep_quota()
        if not available:
            if job.status == JobStatus.CANCELLED:
                return (None, None, None)
            continue
        # After resume: back to top of while loop to retry Stage 1

    if stage1_result is None:
        # Stage 1 MVSEP failed — MVSEP delivered nothing for this job.
        return (None, None, None)

    vocals, instrumental = stage1_result

    # --- Stage 2: De-reverb (optional) ---
    stage2_enabled = mvsep_client.stage2_sep_type is not None

    if not stage2_enabled:
        logger.info("MVSEP Stage 2 disabled (stage2_sep_type not set), skipping")
        return None, vocals, instrumental

    stage2_dir = output_dir / "mvsep_stage2"
    stage2_start = time.monotonic()

    async def _stage2_fn():
        return await mvsep_client.remove_reverb(vocals, stage2_dir, stage_callback)

    # Point 3: Stage 2 with quota-wait retry loop
    stage2_result: Optional[tuple] = None
    while True:
        stage2_result = await _run_mvsep_stage_with_retries(
            "Stage 2", _stage2_fn, job, _stage2_time_remaining
        )
        if stage2_result is not None:
            break
        if not _quota_exhausted():
            break  # Non-quota failure -> MVSEP cannot deliver Stage 2
        if mvsep_quota_waiter is None:
            logger.warning("MVSEP quota exhausted with no quota waiter; giving up on MVSEP")
            break
        # Quota exhausted -> wait for the free-tier reset, then retry Stage 2
        available = await _wait_for_mvsep_quota()
        if not available:
            if job.status == JobStatus.CANCELLED:
                return (None, None, None)
            continue

    if stage2_result is None:
        # Stage 2 MVSEP failed — keep Stage 1's vocals and drop the dry stem. Modal is
        # not re-entered here: it failed (or was unavailable) earlier in this job.
        logger.info("MVSEP Stage 2 failed, returning Stage 1 vocals without dry stem")
        return (None, vocals, instrumental)

    dry_vocals, _ = stage2_result
    return (dry_vocals, vocals, instrumental)


async def _separate_stems_with_fallback(
    input_path: Path,
    output_dir: Path,
    job: Job,
    mvsep_client: Optional["MvsepClient"],
    stem_separator: "ModalStemSeparatorClient",
    stage_updater: Optional[StageUpdater] = None,
    mvsep_quota_waiter: Optional["QuotaWaiter"] = None,
    quota_wait_semaphore: Optional[asyncio.Semaphore] = None,
) -> Tuple[Optional[Path], Optional[Path], Optional[Path]]:
    """Run stem separation on Modal first; MVSEP is the per-stage secondary.

    Modal (`sow-stems`) scales horizontally and holds no external quota, so it runs
    Stage 1 + Stage 2 straight away. Only when the Modal call fails does the MVSEP
    path run, and only when MVSEP is configured (`mvsep_client is not None`).

    Args:
        input_path: Path to input audio file
        output_dir: Directory for output files
        job: Job being processed (for stage updates)
        mvsep_client: Optional MVSEP client (None = Modal only, no fallback)
        stem_separator: Modal stem separator client (the primary backend)
        stage_updater: Optional async callback to persist stage transitions to DB.
            When None, falls back to in-memory _set_job_stage().
        mvsep_quota_waiter: Optional QuotaWaiter used to block while MVSEP free-tier
            quota is exhausted. When None, a quota-exhausted job gives up on MVSEP.
        quota_wait_semaphore: Optional stem-separation gate semaphore held by the
            caller; released while this job is parked on the MVSEP quota wait so the
            slot is not held idle for hours.

    Returns:
        Tuple of (vocals_dry_path, vocals_path, instrumental_path).
        vocals_dry_path is None when Stage 2 is disabled or skipped.

    Raises:
        StemSeparationWorkerError: When Modal fails and MVSEP is unconfigured or fails.
    """
    await _update_stage(job, stage_updater, "modal_separation")
    try:
        return await stem_separator.separate_stems(input_path, output_dir / "modal_stage")
    except Exception as exc:
        logger.warning(
            "Modal stem separation failed (%s), falling back to MVSEP: %s",
            type(exc).__name__,
            exc,
        )

    if mvsep_client is None:
        raise StemSeparationWorkerError("Stem separation failed on Modal and MVSEP")

    await _update_stage(job, stage_updater, "fallback_mvsep")
    result = await _separate_via_mvsep(
        input_path,
        output_dir,
        job,
        mvsep_client,
        stage_updater,
        mvsep_quota_waiter,
        quota_wait_semaphore,
    )
    if result == (None, None, None):
        raise StemSeparationWorkerError("Stem separation failed on Modal and MVSEP")
    return result


async def process_stem_separation(
    job: Job,
    stem_separator: "ModalStemSeparatorClient",
    r2_client: R2Client,
    cache_manager: CacheManager,
    mvsep_client: Optional["MvsepClient"] = None,
    stage_updater: Optional[StageUpdater] = None,
    mvsep_quota_waiter: Optional["QuotaWaiter"] = None,
    quota_wait_semaphore: Optional[asyncio.Semaphore] = None,
) -> None:
    """Process a stem separation job.

    Downloads audio from R2, runs two-stage separation (vocal model + UVR-De-Echo),
    uploads results to R2, and caches locally.

    Args:
        job: Job to process
        stem_separator: Modal stem separator client (sow-stems), the primary backend
        r2_client: R2 client for upload/download
        cache_manager: Cache manager for local caching
        mvsep_client: Optional MVSEP client used as the fallback backend
        stage_updater: Optional async callback to persist stage transitions to DB.
        mvsep_quota_waiter: Optional QuotaWaiter used while MVSEP quota is exhausted.
        quota_wait_semaphore: Optional stem-separation gate the caller holds; it is
            released while this job is parked on the MVSEP quota wait.

    Raises:
        StemSeparationWorkerError: If processing fails
    """
    from datetime import datetime, timezone

    request = job.request
    if not isinstance(request, StemSeparationJobRequest):
        raise StemSeparationWorkerError("Invalid request type for stem separation job")

    content_hash = request.content_hash
    hash_prefix = content_hash[:12]
    hash_32 = content_hash[:32]

    # Check if Stage 2 is enabled (determines which stems are required)
    stage2_enabled = mvsep_client is not None and mvsep_client.stage2_sep_type is not None

    job.stage = "checking_cache"
    logger.info("Checking for existing stems in R2...")

    # Check if already exists (short-circuit) with fallback chain
    vocals_dry_url = await r2_client.check_stem_exists(hash_prefix, "vocals_dry", "flac")
    vocals_url = await r2_client.check_stem_exists(hash_prefix, "vocals", "flac")
    instrumental_url = await r2_client.check_stem_exists(hash_prefix, "instrumental", "flac")

    if not request.options.force:
        if stage2_enabled:
            # All 3 stems required when Stage 2 is enabled
            if vocals_dry_url and vocals_url and instrumental_url:
                logger.info("Stems already exist in R2, skipping")
                job.result = JobResult(
                    vocals_dry_url=vocals_dry_url,
                    vocals_url=vocals_url,
                    instrumental_url=instrumental_url,
                )
                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"
                job.updated_at = datetime.now(timezone.utc)
                return
        else:
            # Only vocals + instrumental required when Stage 2 is skipped
            if vocals_url and instrumental_url:
                logger.info("Stems already exist in R2, skipping")
                job.result = JobResult(
                    vocals_dry_url=vocals_dry_url,  # May be None
                    vocals_url=vocals_url,
                    instrumental_url=instrumental_url,
                )
                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"
                job.updated_at = datetime.now(timezone.utc)
                return

    # Check local cache using find_cached_stem with fallback chain
    cache_vocals_dry = find_cached_stem(cache_manager, hash_32, "vocals_dry")
    cache_vocals = find_cached_stem(cache_manager, hash_32, "vocals")
    cache_instrumental = find_cached_stem(cache_manager, hash_32, "instrumental")

    cache_complete = False
    if not request.options.force:
        if stage2_enabled:
            cache_complete = (
                cache_vocals_dry is not None
                and cache_vocals is not None
                and cache_instrumental is not None
            )
        else:
            cache_complete = cache_vocals is not None and cache_instrumental is not None

    if cache_complete:
        logger.info(f"Using cached stems from {cache_manager.cache_dir / 'stems' / hash_32}")
        job.stage = "uploading"
        job.progress = 0.8

        # Upload cached files to R2
        # Return order: (vocals_dry_url, vocals_url, instrumental_url)
        vocals_dry_upload = (
            cache_vocals_dry if cache_vocals_dry and cache_vocals_dry.exists() else None
        )
        vocals_upload = cache_vocals if cache_vocals and cache_vocals.exists() else None
        instrumental_upload = (
            cache_instrumental if cache_instrumental and cache_instrumental.exists() else None
        )

        vocals_dry_r2_url, vocals_r2_url, instrumental_r2_url = await r2_client.upload_clean_stems(
            hash_prefix,
            vocals_dry_upload,
            instrumental_upload,
            vocals_upload,
        )

        job.result = JobResult(
            vocals_dry_url=vocals_dry_r2_url,
            vocals_url=vocals_r2_url,
            instrumental_url=instrumental_r2_url,
        )
        job.status = JobStatus.COMPLETED
        job.progress = 1.0
        job.stage = "complete"
        job.updated_at = datetime.now(timezone.utc)
        logger.info("Stem separation completed (cached)")
        return

    # Download audio from R2
    job.stage = "downloading"
    job.progress = 0.1
    job.updated_at = datetime.now(timezone.utc)

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir)
        audio_path = temp_path / "audio.mp3"

        logger.info("Downloading audio from R2...")
        await r2_client.download_audio(request.audio_url, audio_path)
        logger.info(f"Audio download complete: {audio_path}")

        # Stem separation with Modal primary and MVSEP fallback
        stage_output_dir = temp_path / "separation"
        logger.info("Starting stem separation (Modal with MVSEP fallback)...")

        try:
            (
                vocals_dry_path,
                vocals_path,
                instrumental_path,
            ) = await _separate_stems_with_fallback(
                audio_path,
                stage_output_dir,
                job,
                mvsep_client,
                stem_separator,
                stage_updater=stage_updater,
                mvsep_quota_waiter=mvsep_quota_waiter,
                quota_wait_semaphore=quota_wait_semaphore,
            )
        except Exception as e:
            raise StemSeparationWorkerError(f"Stem separation failed: {e}") from e

        # When Stage 2 is enabled, vocals_dry is required. When skipped, vocals is the primary output.
        if stage2_enabled and (not vocals_dry_path or not vocals_dry_path.exists()):
            raise StemSeparationWorkerError("Stage 2 failed: No dry vocals file generated")

        job.progress = 0.7

        # Rename outputs to canonical names
        job.stage = "renaming_outputs"
        logger.info("Renaming outputs to canonical names...")

        final_vocals_dry = temp_path / "vocals_dry.flac"
        final_vocals = temp_path / "vocals.flac"
        final_instrumental = temp_path / "instrumental.flac"

        if vocals_dry_path and vocals_dry_path.exists():
            shutil.copy2(vocals_dry_path, final_vocals_dry)

        if vocals_path and vocals_path.exists():
            shutil.copy2(vocals_path, final_vocals)
        else:
            logger.warning("No vocals (Stage 1) file generated")

        if instrumental_path and instrumental_path.exists():
            shutil.copy2(instrumental_path, final_instrumental)
        else:
            logger.warning("No instrumental file generated")

        # Cache locally
        job.stage = "caching"
        job.progress = 0.8
        logger.info("Caching results locally...")

        cache_dir = cache_manager.cache_dir / "stems" / hash_32
        cache_dir.mkdir(parents=True, exist_ok=True)

        if final_vocals_dry.exists():
            shutil.copy2(final_vocals_dry, cache_dir / "vocals_dry.flac")
        if final_vocals.exists():
            shutil.copy2(final_vocals, cache_dir / "vocals.flac")
        if final_instrumental.exists():
            shutil.copy2(final_instrumental, cache_dir / "instrumental.flac")

        # Upload to R2
        job.stage = "uploading"
        job.progress = 0.9
        job.updated_at = datetime.now(timezone.utc)

        logger.info("Uploading stems to R2...")
        vocals_dry_upload = final_vocals_dry if final_vocals_dry.exists() else None
        vocals_upload = final_vocals if final_vocals.exists() else None
        instrumental_upload = final_instrumental if final_instrumental.exists() else None

        # Return order: (vocals_dry_url, vocals_url, instrumental_url)
        vocals_dry_url, vocals_r2_url, instrumental_url = await r2_client.upload_clean_stems(
            hash_prefix,
            vocals_dry_upload,
            instrumental_upload,
            vocals_upload,
        )

        # Set result
        job.result = JobResult(
            vocals_dry_url=vocals_dry_url,
            vocals_url=vocals_r2_url,
            instrumental_url=instrumental_url,
        )
        job.status = JobStatus.COMPLETED
        job.progress = 1.0
        job.stage = "complete"
        job.updated_at = datetime.now(timezone.utc)

        logger.info("Stem separation completed successfully")


async def get_vocals_dry_url(
    content_hash: str,
    r2_client: R2Client,
) -> Optional[str]:
    """Get the URL for dry vocals if it exists.

    Checks for vocals_dry.flac first (the canonical dry-vocal stem
    produced by the two-stage vocal separation + UVR-De-Echo pipeline),
    then falls back to vocals_clean.flac (legacy name) for backward
    compatibility. If not found, the caller should trigger stem
    separation to generate it.

    Args:
        content_hash: Full content hash
        r2_client: R2 client for checking

    Returns:
        S3 URL if found, None otherwise
    """
    hash_prefix = content_hash[:12]
    bucket = settings.SOW_R2_BUCKET

    # Try new name first
    url = f"s3://{bucket}/{hash_prefix}/stems/vocals_dry.flac"
    if await r2_client.check_exists(url):
        logger.debug(f"Found dry vocals: {url}")
        return url

    # Fallback to legacy name
    legacy_url = f"s3://{bucket}/{hash_prefix}/stems/vocals_clean.flac"
    if await r2_client.check_exists(legacy_url):
        logger.debug(f"Found dry vocals (legacy): {legacy_url}")
        return legacy_url

    return None
