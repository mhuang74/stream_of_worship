"""In-memory job queue for asynchronous processing."""

import asyncio
import hashlib
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Union

from ..config import settings
from ..logging_config import set_job_id
from ..services.llm_models import (
    LLMModelValidationError,
    validate_llm_model_request,
)
from ..step_timer import step_timer

logger = logging.getLogger(__name__)

FINISHED_JOB_MEMORY_RETENTION_SECONDS = 300.0

_QUOTA_WAIT_STAGES = frozenset(
    {
        "waiting_for_mvsep_quota_reset",
        "waiting_for_qwen3_asr_quota_reset",
    }
)


@dataclass
class ResolvedTranscriptionAudio:
    path: Path
    r2_url: Optional[str]
    stem_kind: str
    is_dry_or_clean_vocals: bool


def _compute_lrc_cache_key(content_hash: str, lyrics_text: str, language: str = "zh") -> str:
    """Compute cache key for LRC generation based on audio hash and lyrics.

    The cache key is a hash of both the audio content hash and the lyrics text.
    This ensures that if either the audio or lyrics change, a new LRC is generated.

    Args:
        content_hash: Hash of the audio file content
        lyrics_text: The scraped lyrics text

    Returns:
        Cache key string
    """
    # Create a composite string of both inputs
    lyrics_hash = hashlib.sha256(lyrics_text.encode("utf-8")).hexdigest()[:16]
    composite = f"{content_hash}:{lyrics_hash}:{language}:lrc-lang-v5"
    # Return a shorter hash of the composite
    return hashlib.sha256(composite.encode("utf-8")).hexdigest()[:32]


from ..models import (
    AnalyzeJobRequest,
    BeatGridJobRequest,
    ComponentAnalysisJobRequest,
    ComponentResult,
    EmbeddingJobRequest,
    EmbeddingJobResult,
    FastAnalyzeJobRequest,
    ForcedAlignmentJobRequest,
    Job,
    JobResult,
    JobStatus,
    JobType,
    LrcJobRequest,
    Section,
    StemSeparationJobRequest,
)
from ..services.modal_forced_aligner_client import get_modal_forced_aligner_client
from ..storage.cache import CacheManager
from ..storage.db import JobStore
from ..storage.r2 import R2Client

# Heavy local ML is gone: full analysis runs on Modal via the analyzer client, so
# analyze_audio imports unconditionally (librosa is a hard dependency). Stem
# separation failover also runs on Modal — no local demucs anymore.
from .analyzer import analyze_audio, analyze_audio_fast

# Component extraction: librosa is a hard dependency; beat-grid detection misses
# route to the sow-analyzer Modal app (madmom), so the import is unconditional.
from .components import (
    ComponentInstance,
    extract_components,
    get_or_detect_beat_grid,
)

# Optional LRC imports - require openai
try:
    from .lrc import (
        LRCLine,
        LRCWorkerError,
        _write_lrc,
        build_whisper_transcription_cache_key,
        build_qwen3_asr_cache_key,
        fill_uncovered_tail,
        generate_lrc,
        generate_lrc_from_qwen3_asr,
        last_lyric_timestamp,
        resolve_lrc_language,
        should_fill_tail,
        tail_fill_threshold_seconds,
        warn_if_lrc_language_script_mismatch,
    )
    from ..services.qwen3_asr_client import Qwen3AsrError, Qwen3AsrQuotaExhaustedError
except ImportError:

    class _DummyLRCWorkerError(Exception):
        pass

    class _DummyQwen3AsrError(Exception):
        pass

    class _DummyQwen3AsrQuotaExhaustedError(_DummyQwen3AsrError):
        pass

    LRCWorkerError = _DummyLRCWorkerError
    Qwen3AsrError = _DummyQwen3AsrError
    Qwen3AsrQuotaExhaustedError = _DummyQwen3AsrQuotaExhaustedError
    LRCLine = None
    _write_lrc = None
    build_qwen3_asr_cache_key = None
    build_whisper_transcription_cache_key = None
    fill_uncovered_tail = None
    generate_lrc = None
    generate_lrc_from_qwen3_asr = None
    last_lyric_timestamp = None
    resolve_lrc_language = None
    should_fill_tail = None
    tail_fill_threshold_seconds = None
    warn_if_lrc_language_script_mismatch = None

# Optional embedding imports - require openai
try:
    from .embedder import EmbeddingWorker
except ImportError:
    EmbeddingWorker = None

# Stem separation worker. Imported directly (not optionally): it no longer pulls in the
# audio-separator stack — stem separation failover runs on Modal, a core dependency.
from .stem_separation import StemSeparationWorkerError, process_stem_separation

# Forced alignment utilities (stdlib-only module; soundfile/librosa are imported
# lazily inside validate_audio_duration / find_chunk_boundaries / extract_chunk)
try:
    from .forced_alignment import (
        assign_lines_to_chunks,
        extract_chunk,
        find_chunk_boundaries,
        format_timestamp,
        map_segments_to_lines,
        validate_audio_duration,
    )
except ImportError:
    assign_lines_to_chunks = None
    extract_chunk = None
    find_chunk_boundaries = None
    format_timestamp = None
    map_segments_to_lines = None
    validate_audio_duration = None


class JobQueue:
    """In-memory job queue with concurrent execution control."""

    def __init__(
        self,
        max_concurrent_analyze: int = 2,
        cache_dir: Path = Path("/cache"),
        db_path: Optional[Path] = None,
    ):
        """Initialize job queue.

        Args:
            max_concurrent_analyze: Maximum concurrent full-analyze jobs. Caps the
                client side while Modal max_containers=2 handles the GPU queue.
            cache_dir: Directory for caching results
            db_path: Path to job database (default: cache_dir / "jobs.db")
        """
        self.max_concurrent_analyze = max_concurrent_analyze
        self.cache_manager = CacheManager(cache_dir)
        self.r2_client: Optional[R2Client] = None
        self._stem_separator: Optional[Any] = None
        self._analyzer_client: Optional[Any] = None
        self._mvsep_client: Optional[Any] = None
        self._qwen3_client: Any = None
        self._mvsep_quota_waiter: Optional[Any] = None
        self._qwen3_quota_waiter: Optional[Any] = None
        self._jobs: Dict[str, Job] = {}
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        # Semaphore for full analyze jobs (one Modal call each; each holds a temp
        # copy of the audio while Modal max_containers=2 queues the GPU side).
        # Whisper, Qwen3 ASR and stem separation run on Modal; none acquire this.
        self._analyze_semaphore = asyncio.Semaphore(max_concurrent_analyze)
        self._dashscope_asr_semaphore = asyncio.Semaphore(settings.SOW_DASHSCOPE_ASR_MAX_CONCURRENT)
        # Separate semaphore for embedding jobs (external API, no GPU needed)
        self._embedding_semaphore = asyncio.Semaphore(5)
        # Separate semaphore for fast analysis (librosa-only, CPU/memory heavy).
        # Distinct from _analyze_semaphore (Modal full analysis) so fast and full
        # analysis do not coordinate; operator sizes both together.
        self._fast_analyze_semaphore = asyncio.Semaphore(settings.SOW_FAST_ANALYZE_MAX_CONCURRENT)
        # Separate semaphore for component analysis (librosa feature extraction, CPU/memory heavy).
        # Distinct from _fast_analyze_semaphore so backfill does not starve live fast_analyze traffic.
        self._component_semaphore = asyncio.Semaphore(settings.SOW_COMPONENT_MAX_CONCURRENT)
        # Separate semaphore for beat-grid detection jobs (one Modal call each).
        # Sized independently so a grid backfill does not queue behind component
        # analysis; nothing CPU-heavy runs in this container.
        self._beat_grid_semaphore = asyncio.Semaphore(settings.SOW_BEAT_GRID_MAX_CONCURRENT)
        # Caps concurrently *executing* LRC jobs (task-level), independent of the
        # YouTube-request rate limiter inside each job. Bounds restart-recovery
        # fan-out when many queued LRC jobs are requeued at once.
        self._lrc_semaphore = asyncio.Semaphore(settings.SOW_LRC_MAX_CONCURRENT)
        # Caps concurrently *executing* stem-separation jobs. Every job shares one
        # R2Client; its three sequential stem uploads each use up to
        # SOW_R2_TRANSFER_MAX_CONCURRENCY sockets, so unbounded fan-out exhausted the
        # pool. 4 matches sow-stems max_containers=4.
        self._stem_separation_semaphore = asyncio.Semaphore(
            settings.SOW_STEM_SEPARATION_MAX_CONCURRENT
        )
        self._running = False
        self._logging_task: Optional[asyncio.Task] = None
        self._log_interval_seconds: float = 60.0
        self._last_quiescent_log_time: float = 0.0

        # Persistent job store
        db_path = db_path if db_path is not None else cache_dir / "jobs.db"
        self.job_store = JobStore(db_path)

    def initialize_r2(self, bucket: str, endpoint_url: str) -> None:
        """Initialize R2 client.

        Args:
            bucket: R2 bucket name
            endpoint_url: R2 endpoint URL
        """
        self.r2_client = R2Client(bucket, endpoint_url)
        # Set cache manager on job store for job reconstruction
        self.job_store.set_cache_manager(self.cache_manager)

    def set_stem_separator(self, stem_separator: Any) -> None:
        """Set the Modal stem separator client for stem separation jobs.

        Args:
            stem_separator: ModalStemSeparatorClient instance
        """
        self._stem_separator = stem_separator

    def set_analyzer_client(self, analyzer_client: Any) -> None:
        """Set the Modal analyzer client for full-analysis jobs.

        Args:
            analyzer_client: ModalAnalyzerClient instance
        """
        self._analyzer_client = analyzer_client

    def set_mvsep_client(self, mvsep_client: Any) -> None:
        """Set the MVSEP client for cloud stem separation.

        Args:
            mvsep_client: MvsepClient instance
        """
        self._mvsep_client = mvsep_client

    def set_quota_waiters(self, mvsep: Any = None, qwen3: Any = None) -> None:
        """Set QuotaWaiter instances used when daily API quota is exhausted.

        Args:
            mvsep: QuotaWaiter for MVSEP quota (or None)
            qwen3: QuotaWaiter for DashScope Qwen3 ASR quota (or None)
        """
        self._mvsep_quota_waiter = mvsep
        self._qwen3_quota_waiter = qwen3
        if mvsep is not None:
            mvsep.is_quiescent_fn = self._is_quota_wait_quiescent
        if qwen3 is not None:
            qwen3.is_quiescent_fn = self._is_quota_wait_quiescent

    def set_qwen3_client(self, qwen3_client: Any) -> None:
        """Set the Qwen3 ASR client singleton for LRC jobs.

        Args:
            qwen3_client: Qwen3AsrClient instance
        """
        self._qwen3_client = qwen3_client

    async def initialize(self) -> None:
        """Initialize persistent store and recover interrupted jobs."""
        await self.job_store.initialize()

        # Purge old completed/failed jobs
        purged = await self.job_store.purge_old_jobs(max_age_days=7)
        if purged:
            logger.info(f"Purged {purged} old jobs from database")

        # Recover interrupted jobs (were PROCESSING when service died)
        interrupted = await self.job_store.get_interrupted_jobs()
        for job in interrupted:
            job.status = JobStatus.QUEUED
            # Preserve progress from DB — _update_stage() persists it during quota waits.
            # job.progress is already set from the DB row deserialization; do NOT reset to 0.0.
            job.stage = "requeued"
            job.updated_at = datetime.now(timezone.utc)

            self._jobs[job.id] = job
            await self._queue.put(job.id)
            # Update DB to reflect requeued status (status + stage only, preserve progress)
            try:
                await self.job_store.update_job(job.id, status="queued", stage="requeued")
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in DB during recovery: {e}")

        if interrupted:
            sample_ids = ", ".join(str(job.id) for job in interrupted[:5])
            more = f", ... +{len(interrupted) - 5} more" if len(interrupted) > 5 else ""
            logger.info(f"Recovered {len(interrupted)} interrupted jobs (e.g., {sample_ids}{more})")

        # Load queued jobs into memory (but don't re-add to queue, they're already in DB)
        queued = await self.job_store.get_queued_jobs()
        for job in queued:
            # Only add if not already in _jobs (e.g., from recovery above)
            if job.id not in self._jobs:
                job.stage = "requeued"
                self._jobs[job.id] = job
                await self._queue.put(job.id)
                # Update DB to reflect requeued stage
                try:
                    await self.job_store.update_job(job.id, stage="requeued")
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} stage in DB: {e}")

        if queued:
            logger.info(f"Loaded {len(queued)} queued jobs from database")

        # Recover WAITING jobs (dequeued but hadn't started real work)
        waiting = await self.job_store.get_waiting_jobs()
        for job in waiting:
            job.status = JobStatus.QUEUED
            job.stage = "requeued"
            job.progress = 0.0
            job.updated_at = datetime.now(timezone.utc)

            self._jobs[job.id] = job
            await self._queue.put(job.id)
            try:
                await self.job_store.update_job(
                    job.id, status="queued", progress=0.0, stage="requeued"
                )
            except Exception as e:
                logger.error(f"Failed to update WAITING job {job.id} during recovery: {e}")

        if waiting:
            logger.info(f"Recovered {len(waiting)} waiting jobs from database")

    async def submit(
        self,
        job_type: JobType,
        request: Union[
            AnalyzeJobRequest,
            LrcJobRequest,
            StemSeparationJobRequest,
            EmbeddingJobRequest,
            ForcedAlignmentJobRequest,
            FastAnalyzeJobRequest,
            ComponentAnalysisJobRequest,
            BeatGridJobRequest,
        ],
    ) -> Job:
        """Submit a new job to the queue.

        Args:
            job_type: Type of job (analyze, lrc, or stem_separation)
            request: Job request data

        Returns:
            Created job instance
        """
        job_id = f"job_{uuid.uuid4().hex[:12]}"

        job = Job(
            id=job_id,
            type=job_type,
            status=JobStatus.QUEUED,
            request=request,
        )

        self._jobs[job_id] = job
        await self._queue.put(job_id)

        # Persist job to database
        try:
            await self.job_store.insert_job(job)
        except Exception as e:
            logger.error(f"Failed to persist job {job_id} to database: {e}")

        return job

    async def get_job(self, job_id: str) -> Optional[Job]:
        """Get job by ID.

        Args:
            job_id: Job ID to look up

        Returns:
            Job instance or None if not found
        """
        # Try in-memory cache first (for active jobs with live progress)
        job = self._jobs.get(job_id)
        if job:
            return job

        # Fall back to DB for completed/failed jobs that may have been evicted from memory
        try:
            return await self.job_store.get_job(job_id)
        except Exception as e:
            logger.error(f"Failed to retrieve job {job_id} from database: {e}")
            return None

    async def list_jobs(
        self,
        status: Optional[JobStatus] = None,
        job_type: Optional[JobType] = None,
        limit: int = 100,
    ) -> list[Job]:
        """List jobs with optional filtering.

        Args:
            status: Filter by job status
            job_type: Filter by job type
            limit: Maximum number of jobs to return

        Returns:
            List of jobs matching filters
        """
        try:
            return await self.job_store.list_jobs(status, job_type, limit)
        except Exception as e:
            logger.error(f"Failed to list jobs from database: {e}")
            return []

    async def process_jobs(self) -> None:
        """Background task that processes queued jobs."""
        self._running = True
        self._start_periodic_logging()

        start_delay = settings.SOW_QUEUE_START_DELAY_SECONDS
        if start_delay > 0:
            logger.info(
                f"Queue processing paused for {start_delay}s — use this window to cancel/clear jobs"
            )
            for _ in range(start_delay):
                if not self._running:
                    return
                await asyncio.sleep(1.0)
            logger.info("Queue processing starting")

        while self._running:
            try:
                # Wait for a job with timeout to allow checking _running
                job_id = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                job = self._jobs.get(job_id)

                if job:
                    # Process job in background with semaphore
                    asyncio.create_task(self._process_job_with_semaphore(job))

            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

    async def _process_job_with_semaphore(self, job: Job) -> None:
        """Process a job with concurrency control."""
        # Check if job was cancelled before processing
        job_id = job.id
        current_job = self._jobs.get(job_id)
        if current_job and current_job.status == JobStatus.CANCELLED:
            logger.info(f"Skipping cancelled job {job_id}")
            return

        # Transition from QUEUED to WAITING — job is now dequeued and assigned to a task
        # but hasn't started real work yet
        if job.status == JobStatus.QUEUED:
            job.status = JobStatus.WAITING
            job.stage = "waiting"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(job.id, status="waiting", stage="waiting")
            except Exception as e:
                logger.error(f"Failed to update job {job.id} to WAITING in database: {e}")

        if job.type == JobType.ANALYZE:
            # Full analysis is one Modal call — cap the client side (each in-flight
            # job holds a temp audio copy) while Modal max_containers=2 queues the GPU.
            async with self._analyze_semaphore:
                await self._process_analysis_job(job)
        elif job.type == JobType.LRC:
            # LRC tries YouTube (cloud) first; forced alignment acquires the
            # forced-alignment concurrency inside its own job only. This outer
            # semaphore caps concurrently *executing* LRC tasks (restart-recovery
            # fan-out herd). Whisper transcription and stem separation failover
            # are remote Modal calls.
            async with self._lrc_semaphore:
                await self._process_lrc_job(job)
        elif job.type == JobType.STEM_SEPARATION:
            # Stem separation runs on sow-stems first and falls back to MVSEP; it never
            # runs models in this container. The gate bounds concurrent jobs (and their
            # R2 transfer threads) to Modal's max_containers=4, which queues extras anyway.
            async with self._stem_separation_semaphore:
                latest = self._jobs.get(job.id, job)
                if latest.status == JobStatus.CANCELLED:
                    return
                await self._process_stem_separation_job(job)
        elif job.type == JobType.EMBEDDING:
            # Embedding uses external OpenAI API - separate semaphore
            async with self._embedding_semaphore:
                await self._process_embedding_job(job)
        elif job.type == JobType.FORCED_ALIGNMENT:
            # Forced alignment: semaphore acquired inside _process_forced_alignment_job()
            # only around the align() call, not the entire job (prevents deadlock with stem separation)
            await self._process_forced_alignment_job(job)
        elif job.type == JobType.FAST_ANALYZE:
            # Fast analysis (librosa-only) uses its own semaphore, distinct from
            # _local_model_semaphore (allin1/demucs) so the two do not coordinate.
            async with self._fast_analyze_semaphore:
                # Re-check cancellation after acquiring the semaphore — a job
                # may have been cancelled while queued behind it.
                latest = self._jobs.get(job.id, job)
                if latest.status == JobStatus.CANCELLED:
                    return
                await self._process_fast_analyze_job(job)
        elif job.type == JobType.COMPONENT_ANALYSIS:
            # Component analysis (librosa feature extraction) uses a dedicated
            # semaphore, distinct from _fast_analyze_semaphore so backfill does
            # not starve live fast_analyze traffic.
            async with self._component_semaphore:
                latest = self._jobs.get(job.id, job)
                if latest.status == JobStatus.CANCELLED:
                    return
                await self._process_component_analysis_job(job)
        elif job.type == JobType.BEAT_GRID:
            # Detection is one remote Modal call; nothing runs in this container.
            async with self._beat_grid_semaphore:
                latest = self._jobs.get(job.id, job)
                if latest.status == JobStatus.CANCELLED:
                    return
                await self._process_beat_grid_job(job)

        # Schedule cleanup for finished jobs (to prevent unbounded memory growth)
        if job.status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
            asyncio.create_task(self._cleanup_finished_job(job.id))

    async def _cleanup_finished_job(
        self,
        job_id: str,
        delay: float = FINISHED_JOB_MEMORY_RETENTION_SECONDS,
    ):
        """Remove finished job from in-memory cache after delay.

        Args:
            job_id: Job ID to clean up
            delay: Delay in seconds before cleanup (default: 5 minutes)
        """
        await asyncio.sleep(delay)
        self._jobs.pop(job_id, None)
        logger.debug(f"Cleaned up finished job {job_id} from in-memory cache")

    async def _process_analysis_job(self, job: Job) -> None:
        """Process an analysis job.

        Args:
            job: Job to process
        """
        set_job_id(job.id)
        job_start_time = time.time()
        logger.info(f"Starting analysis job for audio: {job.request.audio_url}")

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "downloading"
        job.progress = 0.1

        # Persist state change to database
        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="downloading", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, AnalyzeJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for analysis job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id, status="failed", error_message="Invalid request type"
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        try:
            # Initialize R2 if not done
            if not self.r2_client and settings.SOW_R2_ENDPOINT_URL:
                self.initialize_r2(settings.SOW_R2_BUCKET, settings.SOW_R2_ENDPOINT_URL)

            # Download audio from R2
            import tempfile

            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = Path(temp_dir)
                audio_path = temp_path / "audio.mp3"

                if self.r2_client:
                    logger.info("Downloading audio from R2...")
                    download_start = time.time()
                    await self.r2_client.download_audio(request.audio_url, audio_path)
                    download_elapsed = time.time() - download_start
                    logger.info(f"Audio download completed in {download_elapsed:.2f}s")

                job.stage = "analyzing"
                job.progress = 0.3

                # One Modal call does analysis AND (when requested) stems — allin1's
                # internal htdemucs demix IS the stem producer. Cache hit with stems
                # re-checks the stems cache inside analyze_audio so no second GPU
                # pass burns just to re-materialize stems.
                logger.info("Starting audio analysis (Modal: allin1 + htdemucs)...")
                stems_dir = (temp_path / "stems") if request.options.generate_stems else None
                analysis_result = await analyze_audio(
                    audio_path,
                    self.cache_manager,
                    request.content_hash,
                    force=request.options.force,
                    output_stems_dir=stems_dir,
                )

                job.progress = 0.8

                # Persist + upload stems if requested
                stems_url = None
                if stems_dir is not None:
                    await self.cache_manager.save_stems(request.content_hash, stems_dir)
                    if self.r2_client:
                        hash_prefix = request.content_hash[:12]
                        stems_url = await self.r2_client.upload_stems(hash_prefix, stems_dir)

                    job.progress = 0.9

                # Upload analysis result to R2
                if self.r2_client:
                    hash_prefix = request.content_hash[:12]
                    analysis_data = {**analysis_result}
                    if stems_url:
                        analysis_data["stems_url"] = stems_url
                    await self.r2_client.upload_analysis_result(hash_prefix, analysis_data)

                # Build job result
                sections = [Section(**s) for s in analysis_result.get("sections", [])]

                job.result = JobResult(
                    duration_seconds=analysis_result.get("duration_seconds"),
                    tempo_bpm=analysis_result.get("tempo_bpm"),
                    musical_key=analysis_result.get("musical_key"),
                    musical_mode=analysis_result.get("musical_mode"),
                    key_confidence=analysis_result.get("key_confidence"),
                    key_algorithm_version=analysis_result.get("key_algorithm_version"),
                    key_score_margin=analysis_result.get("key_score_margin"),
                    key_window_agreement=analysis_result.get("key_window_agreement"),
                    key_candidates=analysis_result.get("key_candidates"),
                    key_detected_at=analysis_result.get("key_detected_at"),
                    loudness_db=analysis_result.get("loudness_db"),
                    beats=analysis_result.get("beats"),
                    downbeats=analysis_result.get("downbeats"),
                    sections=sections if sections else None,
                    embeddings_shape=analysis_result.get("embeddings_shape"),
                    stems_url=stems_url,
                )

                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"

                total_elapsed = time.time() - job_start_time
                logger.info(f"Analysis job completed in {total_elapsed:.2f}s")

                # Persist completion to database
                try:
                    await self.job_store.update_job(
                        job.id,
                        status="completed",
                        progress=1.0,
                        stage="complete",
                        result_json=job.result.model_dump_json() if job.result else None,
                    )
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")

        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.stage = "error"
            logger.error(f"Analysis job failed: {e}")

            # Persist failure to database
            try:
                await self.job_store.update_job(
                    job.id, status="failed", stage="error", error_message=str(e)
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")

        finally:
            job.updated_at = datetime.now(timezone.utc)

    async def _process_fast_analyze_job(self, job: Job) -> None:
        """Process a fast analysis job (librosa-only).

        Produces only the fast-tier subset: duration_seconds, tempo_bpm,
        musical_key, musical_mode, key_confidence, loudness_db. Does NOT
        upload to R2 and does NOT touch the full-tier {hash_prefix}.json cache.

        Args:
            job: Job to process
        """
        set_job_id(job.id)
        job_start_time = time.time()
        logger.info(f"Starting fast analysis job for audio: {job.request.audio_url}")

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "downloading"
        job.progress = 0.1

        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="downloading", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, FastAnalyzeJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for fast analysis job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id, status="failed", error_message="Invalid request type"
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        # Check if fast analysis dependency is available
        if analyze_audio_fast is None:
            job.status = JobStatus.FAILED
            job.error_message = "Fast analysis dependency not available (librosa)"
            job.stage = "missing_dependencies"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="missing_dependencies",
                    error_message="Fast analysis dependency not available (librosa)",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        try:
            # Validate R2 client configuration before attempting audio fetch
            if not self.r2_client and settings.SOW_R2_ENDPOINT_URL:
                self.initialize_r2(settings.SOW_R2_BUCKET, settings.SOW_R2_ENDPOINT_URL)

            if not self.r2_client:
                raise RuntimeError(
                    "R2 client not configured; cannot download audio for fast analysis"
                )

            import tempfile

            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = Path(temp_dir)
                audio_path = temp_path / "audio.mp3"

                logger.info("Downloading audio from R2 for fast analysis...")
                download_start = time.time()
                await self.r2_client.download_audio(request.audio_url, audio_path)
                download_elapsed = time.time() - download_start
                logger.info(f"Audio download completed in {download_elapsed:.2f}s")

                # Guard for truncated downloads
                if not audio_path.exists() or audio_path.stat().st_size == 0:
                    raise RuntimeError("Downloaded audio file is missing or empty")

                job.stage = "analyzing"
                job.progress = 0.3
                try:
                    await self.job_store.update_job(job.id, stage="analyzing", progress=0.3)
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")

                analysis_result = await analyze_audio_fast(
                    audio_path,
                    self.cache_manager,
                    request.content_hash,
                    sample_rate=request.options.sample_rate,
                    hop_length=request.options.hop_length,
                    start_bpm=request.options.start_bpm,
                    force=request.options.force,
                    lrc_content=request.options.lrc_content,
                )

                # Build job result (fast subset only; full-only fields stay None)
                job.result = JobResult(
                    duration_seconds=analysis_result.get("duration_seconds"),
                    tempo_bpm=analysis_result.get("tempo_bpm"),
                    musical_key=analysis_result.get("musical_key"),
                    musical_mode=analysis_result.get("musical_mode"),
                    key_confidence=analysis_result.get("key_confidence"),
                    key_algorithm_version=analysis_result.get("key_algorithm_version"),
                    key_score_margin=analysis_result.get("key_score_margin"),
                    key_window_agreement=analysis_result.get("key_window_agreement"),
                    key_candidates=analysis_result.get("key_candidates"),
                    key_detected_at=analysis_result.get("key_detected_at"),
                    loudness_db=analysis_result.get("loudness_db"),
                )

                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"

                total_elapsed = time.time() - job_start_time
                logger.info(f"Fast analysis job completed in {total_elapsed:.2f}s")

                try:
                    await self.job_store.update_job(
                        job.id,
                        status="completed",
                        progress=1.0,
                        stage="complete",
                        result_json=job.result.model_dump_json() if job.result else None,
                    )
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")

        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.stage = "error"
            logger.error(f"Fast analysis job failed: {e}")

            try:
                await self.job_store.update_job(
                    job.id, status="failed", stage="error", error_message=str(e)
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")

        finally:
            job.updated_at = datetime.now(timezone.utc)

    async def _process_beat_grid_job(self, job: Job) -> None:
        """Process a beat-grid detection job.

        Downloads audio from R2 and resolves the beat grid through the shared
        cache path (:func:`get_or_detect_beat_grid`), which checks the local
        cache, then R2 (``{hash12}/beat_grid.json``), then runs madmom on the
        sow-downbeats Modal app and uploads the result. No components are
        extracted and no LLM is called, so this is the cheap way to make a
        recording arrangeable.

        Args:
            job: Job to process.
        """
        set_job_id(job.id)
        job_start_time = time.time()
        logger.info(f"Starting beat-grid job for audio: {job.request.audio_url}")

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "downloading"
        job.progress = 0.1

        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="downloading", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, BeatGridJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for beat-grid job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id, status="failed", error_message="Invalid request type"
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        try:
            if not self.r2_client and settings.SOW_R2_ENDPOINT_URL:
                self.initialize_r2(settings.SOW_R2_BUCKET, settings.SOW_R2_ENDPOINT_URL)

            if not self.r2_client:
                raise RuntimeError("R2 client not configured; cannot download audio for beat-grid job")

            import tempfile

            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = Path(temp_dir)
                audio_path = temp_path / "audio.mp3"

                with step_timer("Audio download from R2", logger):
                    await self.r2_client.download_audio(request.audio_url, audio_path)

                if not audio_path.exists() or audio_path.stat().st_size == 0:
                    raise RuntimeError("Downloaded audio file is missing or empty")

                job.stage = "detecting_beats"
                job.progress = 0.4
                try:
                    await self.job_store.update_job(
                        job.id, stage="detecting_beats", progress=0.4
                    )
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")

                with step_timer("Beat grid lookup / madmom detection", logger):
                    grid = await get_or_detect_beat_grid(
                        audio_path=audio_path,
                        content_hash=request.content_hash,
                        cache_manager=self.cache_manager,
                        r2_client=self.r2_client,
                        skip_beat_cache=request.skip_beat_cache,
                    )

                if grid is None:
                    job.status = JobStatus.FAILED
                    job.error_message = "madmom beat detection failed (see sow-downbeats logs)"
                    job.stage = "failed"
                    logger.error(f"Beat-grid job {job.id} failed: madmom returned no grid")
                    try:
                        await self.job_store.update_job(
                            job.id,
                            status="failed",
                            stage="failed",
                            error_message=job.error_message,
                        )
                    except Exception as e:
                        logger.error(f"Failed to update job {job.id} in database: {e}")
                    return

                # madmom returns [[beat_time, beat_number], ...]; JobResult.beats is
                # List[float], so keep the timestamps only. The full pair grid stays
                # in beat_grid.json for callers that need the position (the admin CLI
                # normalizes either shape).
                raw_beats = grid.get("beats") or []
                beats = [
                    float(b[0]) if isinstance(b, (list, tuple)) else float(b) for b in raw_beats
                ]
                downbeats = grid.get("downbeats")
                job.result = JobResult(beats=beats, downbeats=downbeats)

                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"

                total_elapsed = time.time() - job_start_time
                logger.info(
                    f"Beat-grid job completed in {total_elapsed:.2f}s "
                    f"({len(beats or [])} beats, {len(downbeats or [])} downbeats)"
                )

                with step_timer("DB job update (complete)", logger):
                    try:
                        await self.job_store.update_job(
                            job.id,
                            status="completed",
                            progress=1.0,
                            stage="complete",
                            result_json=job.result.model_dump_json(),
                        )
                    except Exception as e:
                        logger.error(f"Failed to update job {job.id} in database: {e}")

        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.stage = "error"
            logger.error(f"Beat-grid job failed: {e}")

            try:
                await self.job_store.update_job(
                    job.id, status="failed", stage="error", error_message=str(e)
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")

        finally:
            job.updated_at = datetime.now(timezone.utc)

    async def _process_component_analysis_job(self, job: Job) -> None:
        """Process a component analysis job.

        Downloads audio from R2, runs hybrid component extraction, uploads
        results to R2, builds JobResult with components list.

        v3 flow:
        1. Set status PROCESSING, stage 'downloading'.
        2. Download audio from R2 (audio_url follows the same convention as
           analyze jobs — long-lived R2/S3 URLs, not short-lived pre-signed).
        3. extract_components() re-checks local + R2 cache (defense in depth).
        4. Convert list[ComponentInstance] → list[ComponentResult].
        5. Upload component results to R2 as {hash_prefix}/components.json.
        6. Save to local cache via cache_manager.save_component_result().
        7. Build JobResult(components=..., component_source=...).
        8. Set status COMPLETED, stage 'complete'.

        Args:
            job: Job to process.
        """
        set_job_id(job.id)
        job_start_time = time.time()
        logger.info(f"Starting component analysis job for audio: {job.request.audio_url}")

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "downloading"
        job.progress = 0.1

        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="downloading", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, ComponentAnalysisJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for component analysis job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id, status="failed", error_message="Invalid request type"
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        if extract_components is None:
            job.status = JobStatus.FAILED
            job.error_message = "Component extraction dependencies not available (librosa)"
            job.stage = "missing_dependencies"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="missing_dependencies",
                    error_message="Component extraction dependencies not available (librosa)",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        try:
            if not self.r2_client and settings.SOW_R2_ENDPOINT_URL:
                self.initialize_r2(settings.SOW_R2_BUCKET, settings.SOW_R2_ENDPOINT_URL)

            if not self.r2_client:
                raise RuntimeError(
                    "R2 client not configured; cannot download audio for component analysis"
                )

            import tempfile

            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = Path(temp_dir)
                audio_path = temp_path / "audio.mp3"

                with step_timer("Audio download from R2", logger):
                    await self.r2_client.download_audio(request.audio_url, audio_path)

                if not audio_path.exists() or audio_path.stat().st_size == 0:
                    raise RuntimeError("Downloaded audio file is missing or empty")

                job.stage = "extracting"
                job.progress = 0.3
                try:
                    await self.job_store.update_job(job.id, stage="extracting", progress=0.3)
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")

                # Convert Section models to plain dicts for extract_components.
                sections_dicts: Optional[list[dict]] = None
                if request.sections:
                    sections_dicts = [
                        {"label": s.label, "start": s.start, "end": s.end} for s in request.sections
                    ]

                # v6: Downbeats come from the beat-grid cache (or madmom detection on miss).
                # The beat grid is a pure function of audio bytes, cached separately from
                # components.json, so this consults the cache even when options.force is set.
                # Detection scope is unchanged: only when snap_to_downbeat is requested.
                downbeats = request.downbeats
                if request.options.snap_to_downbeat and not downbeats:
                    with step_timer("Beat grid lookup / madmom detection", logger):
                        audio_size_mb = audio_path.stat().st_size / (1024 * 1024)
                        logger.info(f"Beat grid: processing {audio_size_mb:.1f}MB audio file")
                        beat_grid = await get_or_detect_beat_grid(
                            audio_path=audio_path,
                            content_hash=request.content_hash,
                            cache_manager=self.cache_manager,
                            r2_client=self.r2_client,
                            skip_beat_cache=request.options.skip_beat_cache,
                        )
                    if beat_grid and beat_grid.get("downbeats"):
                        downbeats = beat_grid["downbeats"]
                    else:
                        logger.warning(
                            "No downbeats available (cache miss + detection failed); "
                            "using beat snapping only"
                        )

                with step_timer("Component extraction", logger):
                    components, source = await extract_components(
                        audio_path=audio_path,
                        content_hash=request.content_hash,
                        cache_manager=self.cache_manager,
                        r2_client=self.r2_client,
                        sections=sections_dicts,
                        lrc_content=request.lrc_content,
                        structured_lyrics=request.structured_lyrics,
                        beats=request.beats,
                        downbeats=downbeats,
                        force=request.options.force,
                        use_stems=request.options.use_stems,
                        snap_to_downbeat=request.options.snap_to_downbeat,
                        energy_aware_roles=request.options.energy_aware_roles,
                        all_components=request.options.all_components,
                        use_llm_segmentation=request.options.use_llm_segmentation,
                        segmentation_mode=request.options.segmentation_mode,
                    )

                # v5: LLM theme/posture classification.
                if request.options.classify_theme or request.options.classify_vocal_posture:
                    with step_timer("LLM theme/posture classification", logger):
                        from .classifier import has_cached_llm_fields

                        if not request.options.force and has_cached_llm_fields(
                            components,
                            classify_theme=request.options.classify_theme,
                            classify_vocal_posture=request.options.classify_vocal_posture,
                            all_components=request.options.all_components,
                        ):
                            logger.info(
                                "LLM classification skipped — cached results found in components.json"
                            )
                        else:
                            try:
                                from .classifier import ThemeClassifier

                                classifier = ThemeClassifier()
                                components = await classifier.classify_components(
                                    components,
                                    lrc_content=request.lrc_content,
                                    all_components=request.options.all_components,
                                )
                            except Exception as e:
                                logger.warning(f"LLM classification failed: {e}")

                            # Re-persist components.json with LLM results now populated.
                            try:
                                from .components import _serialize_components

                                hash_prefix = request.content_hash[:12]
                                payload = _serialize_components(
                                    components, request.content_hash, hash_prefix, source
                                )
                                self.cache_manager.save_component_result(
                                    request.content_hash, payload
                                )
                                if self.r2_client is not None:
                                    await self.r2_client.upload_component_result(
                                        hash_prefix, payload
                                    )
                            except Exception as e:
                                logger.warning(
                                    f"Failed to re-persist components.json after LLM: {e}"
                                )

                with step_timer("Result conversion", logger):
                    component_results = [
                        ComponentResult(
                            component_type=c.component_type,
                            occurrence_index=c.occurrence_index,
                            role=c.role,
                            start_time=c.start_time,
                            end_time=c.end_time,
                            bpm=c.bpm,
                            key=c.key,
                            groove_density=c.groove_density,
                            backbeat_strength=c.backbeat_strength,
                            energy_level=c.energy_level,
                            confidence=c.confidence,
                            bpm_confidence=c.bpm_confidence,
                            key_confidence=c.key_confidence,
                            groove_confidence=c.groove_confidence,
                            backbeat_confidence=c.backbeat_confidence,
                            energy_confidence=c.energy_confidence,
                            theme=c.theme,
                            vocal_posture=c.vocal_posture,
                            theme_confidence=c.theme_confidence,
                            vocal_posture_confidence=c.vocal_posture_confidence,
                            theme_reasoning=c.theme_reasoning,
                            posture_reasoning=c.posture_reasoning,
                            section_label=c.section_label,
                            lyrics_excerpt=c.lyrics_excerpt,
                            llm_rationale=c.llm_rationale,
                            source=c.source,
                            line_start=c.line_start,
                            line_end=c.line_end,
                        )
                        for c in components
                    ]

                job.result = JobResult(
                    components=component_results if component_results else None,
                    component_source=source,
                    segmentation_mode_resolved=request.options.segmentation_mode,
                )

                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"

                total_elapsed = time.time() - job_start_time
                logger.info(
                    f"Component analysis job completed in {total_elapsed:.2f}s "
                    f"(source={source}, {len(component_results)} components)"
                )

                with step_timer("DB job update (complete)", logger):
                    try:
                        await self.job_store.update_job(
                            job.id,
                            status="completed",
                            progress=1.0,
                            stage="complete",
                            result_json=job.result.model_dump_json() if job.result else None,
                        )
                    except Exception as e:
                        logger.error(f"Failed to update job {job.id} in database: {e}")

        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.stage = "error"
            logger.error(f"Component analysis job failed: {e}")

            try:
                await self.job_store.update_job(
                    job.id, status="failed", stage="error", error_message=str(e)
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")

        finally:
            job.updated_at = datetime.now(timezone.utc)

    async def _update_stage(
        self,
        job: Job,
        stage: str,
        progress: Optional[float] = None,
    ) -> None:
        job.stage = stage
        if progress is not None:
            job.progress = progress
        job.updated_at = datetime.now(timezone.utc)
        fields: dict[str, Any] = {"stage": stage}
        if progress is not None:
            fields["progress"] = progress
        try:
            await self.job_store.update_job(job.id, **fields)
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

    async def _resolve_lrc_transcription_audio(
        self,
        job: Job,
        request: LrcJobRequest,
        temp_path: Path,
        audio_path: Path,
    ) -> ResolvedTranscriptionAudio:
        """Resolve the best shared audio input for Qwen ASR and Whisper."""
        return await self._resolve_transcription_audio(
            job,
            request.audio_url,
            request.content_hash,
            request.options.use_vocals_stem,
            temp_path,
            audio_path,
        )

    async def _resolve_transcription_audio(
        self,
        job: Job,
        audio_url: str,
        content_hash: str,
        use_vocals_stem: bool,
        temp_path: Path,
        audio_path: Path,
    ) -> ResolvedTranscriptionAudio:
        """Resolve the best shared audio input for transcription/alignment."""
        await self._update_stage(job, "resolving_transcription_audio", 0.3)
        if not use_vocals_stem or not self.r2_client:
            return ResolvedTranscriptionAudio(audio_path, None, "full_mix", False)

        from .stem_separation import get_vocals_dry_url

        vocals_url = await get_vocals_dry_url(content_hash, self.r2_client)
        if vocals_url:
            ext = ".flac" if vocals_url.endswith(".flac") else ".wav"
            stem_path = temp_path / f"vocals_stem{ext}"
            await self.r2_client.download_audio(vocals_url, stem_path)
            logger.info("Using existing vocals_dry for transcription: %s", vocals_url)
            return ResolvedTranscriptionAudio(stem_path, vocals_url, "vocals_dry", True)

        logger.info("No clean vocals found, auto-triggering stem separation")
        await self._update_stage(job, "submitting_stem_separation_child")
        child_request = StemSeparationJobRequest(
            audio_url=audio_url,
            content_hash=content_hash,
            options={"force": False},
        )
        child_job = await self.submit(JobType.STEM_SEPARATION, child_request)
        child_id = child_job.id
        await self._update_stage(job, f"awaiting_stem_separation:{child_id}")

        wait_start = time.time()
        last_suspend_log = 0.0
        while True:
            await asyncio.sleep(3.0)
            if job.status == JobStatus.CANCELLED:
                logger.info("Parent job %s cancelled; aborting wait for child job", job.id)
                break
            child_job = await self.get_job(child_id)
            if not child_job:
                logger.error("Child stem separation job %s not found", child_id)
                break
            if child_job.status in (JobStatus.COMPLETED, JobStatus.FAILED):
                break
            # Suspend the parent's wait-timeout budget while the child stem
            # separation job is blocked on MVSEP quota reset. The quota resets
            # once per UTC day, which may be many hours away; the timeout budget
            # must not elapse during that legitimate wait, otherwise the parent
            # would erroneously fall back to full-mix audio (which yields very
            # poor ASR results).
            if child_job.stage == "waiting_for_mvsep_quota_reset":
                now = time.time()
                # Log suspension once per 5 minutes to avoid log spam
                if now - last_suspend_log > 300.0:
                    last_suspend_log = now
                    logger.info(
                        "Parent job %s suspending stem-separation wait timeout "
                        "while child %s waits for MVSEP quota reset",
                        job.id,
                        child_id,
                    )
                wait_start = now
            if time.time() - wait_start > settings.SOW_PARENT_STEM_WAIT_TIMEOUT_SECONDS:
                logger.warning("Timeout waiting for child stem separation job %s", child_id)
                break

        child_job = await self.get_job(child_id)
        if child_job and child_job.status == JobStatus.COMPLETED and child_job.result:
            candidates = [
                (child_job.result.vocals_dry_url, "vocals_dry", True),
                (child_job.result.vocals_url, "vocals", False),
            ]
            for url, stem_kind, is_clean in candidates:
                if not url:
                    continue
                ext = ".flac" if url.endswith(".flac") else ".wav"
                stem_path = temp_path / f"{stem_kind}{ext}"
                await self.r2_client.download_audio(url, stem_path)
                logger.info("Using %s for transcription: %s", stem_kind, url)
                return ResolvedTranscriptionAudio(stem_path, url, stem_kind, is_clean)

        # If the parent job was cancelled during the wait, return full-mix
        # so the caller can detect the cancelled status and exit gracefully.
        if job.status == JobStatus.CANCELLED:
            logger.info("Parent job %s cancelled; returning full-mix for transcription", job.id)
            return ResolvedTranscriptionAudio(audio_path, None, "full_mix", False)

        # Never fall back to full-mix audio for transcription. Un-separated
        # audio yields very poor ASR results (qwen3 ASR returns
        # SUCCESS_WITH_NO_VALID_FRAGMENT on full mix). Fail the job instead
        # so the operator can retry once MVSEP quota is available.
        child_status = child_job.status.value if child_job else "missing"
        child_stage = child_job.stage if child_job else "missing"
        logger.error(
            "Stem resolution failed or incomplete for job %s "
            "(child %s status=%s stage=%s); refusing to fall back to full mix audio",
            job.id,
            child_id,
            child_status,
            child_stage,
        )
        raise LRCWorkerError(
            f"Stem resolution failed or incomplete for job {job.id}; "
            f"refusing to fall back to full mix audio for transcription. "
            f"Child stem separation job {child_id} did not produce usable "
            f"vocal stems (status={child_status}, stage={child_stage})."
        )

    async def _process_lrc_job(self, job: Job) -> None:
        """Process an LRC generation job.

        Downloads audio from R2, optionally uses vocals stem for cleaner
        transcription, runs Whisper + LLM alignment, uploads LRC to R2.

        Args:
            job: Job to process
        """
        set_job_id(job.id)
        job_start_time = time.time()
        # Non-LRC request objects (mismatched job, handled below) may lack llm_model
        request_options = getattr(job.request, "options", None)
        requested_llm_model = getattr(request_options, "llm_model", None) or (
            f"<service default: {settings.SOW_LLM_MODEL}>"
        )
        logger.info(
            f"Starting LRC job for audio: {job.request.audio_url} | llm_model: {requested_llm_model}"
        )

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "starting"
        job.progress = 0.1

        # Persist state change to database
        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="starting", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, LrcJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for LRC job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id, status="failed", error_message="Invalid request type for LRC job"
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        # Check if LRC dependencies are available
        if generate_lrc is None:
            job.status = JobStatus.FAILED
            job.error_message = "LRC dependencies not available (openai)"
            job.stage = "missing_dependencies"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="missing_dependencies",
                    error_message="LRC dependencies not available (openai)",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        generator = request.options.lrc_generator
        if generator == "youtube" and not request.youtube_url:
            job.status = JobStatus.FAILED
            job.error_message = (
                "lrc_generator='youtube' requires youtube_url, but the request has none"
            )
            job.stage = "generator_unavailable"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="generator_unavailable",
                    error_message=job.error_message,
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return
        use_youtube = bool(request.youtube_url) and generator in ("auto", "youtube")
        if generator == "auto":
            logger.info(
                "LRC generator: auto (YouTube -> Qwen3 -> Whisper); youtube_url=%r",
                request.youtube_url,
            )
        else:
            logger.info("LRC generator forced: %s (fallbacks disabled)", generator)

        if resolve_lrc_language is None or warn_if_lrc_language_script_mismatch is None:
            job.status = JobStatus.FAILED
            job.error_message = "LRC language resolver is not available"
            job.stage = "missing_dependencies"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="missing_dependencies",
                    error_message="LRC language resolver is not available",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        language_resolution = resolve_lrc_language(
            request.options.language,
            request.song_title,
            request.lyrics_text,
        )
        resolved_language = language_resolution.resolved
        logger.info(
            "Resolved LRC language: requested=%s resolved=%s reason=%s title=%r",
            language_resolution.requested,
            resolved_language,
            language_resolution.reason,
            request.song_title,
        )
        warn_if_lrc_language_script_mismatch(resolved_language, request.lyrics_text)

        # Fail-closed guard: an explicitly-requested LLM model must exist in the
        # provider's live /models list before any work begins (YouTube fetch,
        # ASR). Empty llm_model (env default) is never validated.
        if request.options.llm_model:
            try:
                model_id, reasoning_effort = await validate_llm_model_request(
                    request.options.llm_model
                )
                logger.info(
                    "LLM model '%s' validated against provider%s",
                    model_id,
                    f" (reasoning_effort={reasoning_effort})" if reasoning_effort else "",
                )
            except LLMModelValidationError as e:
                logger.error("LLM model validation failed: %s", e)
                job.status = JobStatus.FAILED
                job.error_message = str(e)
                job.stage = "invalid_llm_model"
                job.updated_at = datetime.now(timezone.utc)
                try:
                    await self.job_store.update_job(
                        job.id,
                        status="failed",
                        stage="invalid_llm_model",
                        error_message=str(e),
                    )
                except Exception as db_err:
                    logger.error(f"Failed to update job {job.id} in database: {db_err}")
                return

        trace = None
        if request.options.dump_llm_trace:
            from .llm_trace import LLMTrace

            trace = LLMTrace(
                base_dir=Path(settings.SOW_DEBUG_DUMP_DIR),
                job_id=job.id,
                context={
                    "song_id": request.song_id,
                    "job_id": job.id,
                    "content_hash": request.content_hash,
                    "song_title": request.song_title,
                    "youtube_url": request.youtube_url,
                    "audio_url": request.audio_url,
                    "job_created_at": str(job.created_at) if job.created_at else None,
                    "resolved_language": resolved_language,
                    "language_reason": language_resolution.reason,
                    "options": request.options.model_dump(),
                },
            )
            trace.append("job_started", {"lyrics_text": request.lyrics_text})

        # Compute composite cache key based on audio hash + lyrics hash
        lrc_cache_key = _compute_lrc_cache_key(
            request.content_hash, request.lyrics_text, resolved_language
        )
        logger.info(f"LRC cache key: {lrc_cache_key} (audio_hash={request.content_hash[:12]}...)")

        try:
            # Initialize R2 if not done (needed for ETag capture and upload)
            if not self.r2_client and settings.SOW_R2_ENDPOINT_URL:
                self.initialize_r2(settings.SOW_R2_BUCKET, settings.SOW_R2_ENDPOINT_URL)

            hash_prefix = request.content_hash[:12]

            # Capture ETag of official lyrics.lrc at job start for stale-object protection
            official_lrc_etag: Optional[str] = None
            if self.r2_client:
                from ..storage.r2 import StaleObjectError

                official_lrc_url = f"s3://{self.r2_client.bucket}/{hash_prefix}/lyrics.lrc"
                try:
                    head_resp = await self.r2_client.head_object(official_lrc_url)
                    official_lrc_etag = head_resp.get("ETag", "").strip('"')
                except Exception:
                    official_lrc_etag = None

            # Read the LRC result cache only for auto runs: a forced generator
            # must never be answered by another generator's cached result, and
            # forced runs are not written to this cache (see below). force=True
            # allows prompt improvements; dump_llm_trace needs a fresh run.
            cache_allowed = (
                request.options.lrc_generator == "auto"
                and not request.options.force
                and not request.options.dump_llm_trace
            )
            if cache_allowed:
                cached = self.cache_manager.get_lrc_result(lrc_cache_key)
                if cached:
                    # Legacy metadata-only cache entries have no cached text; ignore and regenerate
                    cached_text = cached.get("lrc_text")
                    if cached_text:
                        logger.info(
                            "LRC cache hit with cached text - rewriting official lyrics.lrc"
                        )
                        import tempfile

                        with tempfile.TemporaryDirectory() as temp_dir:
                            temp_path = Path(temp_dir)
                            lrc_path = temp_path / "lyrics.lrc"
                            lrc_path.write_text(cached_text, encoding="utf-8")
                            line_count = cached.get("line_count", 0)
                            lrc_source = cached.get("lrc_source")
                            asr_tail_line_count = cached.get("asr_tail_line_count", 0)

                            if self.r2_client:
                                try:
                                    lrc_url = await self.r2_client.upload_official_lrc(
                                        hash_prefix,
                                        lrc_path,
                                        expected_etag=official_lrc_etag,
                                    )
                                except StaleObjectError as e:
                                    job.status = JobStatus.FAILED
                                    job.error_message = str(e)
                                    job.stage = "stale_object"
                                    job.updated_at = datetime.now(timezone.utc)
                                    try:
                                        await self.job_store.update_job(
                                            job.id,
                                            status="failed",
                                            stage="stale_object",
                                            error_message=str(e),
                                        )
                                    except Exception as db_err:
                                        logger.error(
                                            f"Failed to update job {job.id} in database: {db_err}"
                                        )
                                    return

                            job.result = JobResult(
                                lrc_url=lrc_url,
                                line_count=line_count,
                                lrc_source=lrc_source,
                                asr_tail_line_count=asr_tail_line_count,
                            )
                            job.status = JobStatus.COMPLETED
                            job.progress = 1.0
                            job.stage = "cached"
                            job.updated_at = datetime.now(timezone.utc)

                            try:
                                await self.job_store.update_job(
                                    job.id,
                                    status="completed",
                                    progress=1.0,
                                    stage="cached",
                                    result_json=job.result.model_dump_json(),
                                )
                            except Exception as e:
                                logger.error(f"Failed to update job {job.id} in database: {e}")

                            return
                    else:
                        logger.info(
                            "LRC cache hit with metadata-only legacy entry - ignoring and regenerating"
                        )

            import tempfile

            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = Path(temp_dir)
                lrc_path = temp_path / "lyrics.lrc"
                whisper_phrases = []
                line_count = 0
                lrc_source: Optional[str] = None
                tail_line_count = 0

                # Stage 1: Try YouTube transcript first — no audio download or stem needed
                youtube_lrc_result = None
                if use_youtube:
                    from .lrc import try_youtube_transcript_lrc
                    from .youtube_transcript import YouTubeRateLimitedError

                    await self._update_stage(job, "trying_youtube_transcript", 0.2)
                    try:
                        youtube_lrc_result = await try_youtube_transcript_lrc(
                            request.youtube_url,
                            request.lyrics_text,
                            request.options,
                            lrc_path,
                            resolved_language,
                            trace=trace,
                        )
                    except YouTubeRateLimitedError as e:
                        # Don't wait out the cooldown: fall through to Qwen3/Modal Whisper ASR.
                        logger.warning(
                            "YouTube transcript rate-limited for job %s: %s — falling back to ASR",
                            job.id,
                            e,
                        )
                        youtube_lrc_result = None

                    if youtube_lrc_result:
                        lrc_path, line_count, whisper_phrases = youtube_lrc_result
                        lrc_source = "youtube_transcript"
                        job.stage = "youtube_transcript_done"
                        logger.info(
                            "YouTube transcript succeeded — skipping audio download and stem separation"
                        )
                    elif generator == "youtube":
                        raise LRCWorkerError(
                            "lrc_generator='youtube' requested but the YouTube transcript "
                            "path failed; fallback is disabled"
                        )

                # Stage 1b: fill a tail the caption track never covered
                if lrc_source == "youtube_transcript" and generator == "youtube":
                    logger.info(
                        "Tail fill skipped: lrc_generator='youtube' disables ASR tail fill"
                    )
                elif lrc_source == "youtube_transcript" and fill_uncovered_tail is not None:
                    from .lrc_parser import parse_lrc

                    existing_lines = [
                        LRCLine(time_seconds=ln.time_seconds, text=ln.text)
                        for ln in parse_lrc(lrc_path.read_text(encoding="utf-8")).lines
                    ]
                    gap = should_fill_tail(existing_lines, request.options.duration_seconds)
                    if gap is None:
                        if request.options.duration_seconds is None:
                            logger.warning(
                                "Tail fill skipped for job %s: request carries no "
                                "duration_seconds — the submit path did not forward the "
                                "recording duration, so uncovered tail repeats cannot be recovered",
                                job.id,
                            )
                        else:
                            logger.debug(
                                "Tail fill not needed for job %s: tail gap is within threshold "
                                "(duration=%.2fs, last lyric=%.2fs)",
                                job.id,
                                request.options.duration_seconds,
                                last_lyric_timestamp(existing_lines) or 0.0,
                            )
                    if gap is not None:
                        await self._update_stage(job, "filling_uncovered_tail", 0.3)
                        logger.info(
                            "Tail fill: LRC ends %.1fs before the recording ends (threshold %.1fs) "
                            "— transcribing the uncovered tail for job %s",
                            gap,
                            tail_fill_threshold_seconds(request.options.duration_seconds),
                            job.id,
                        )
                        tail_audio_path = temp_path / "audio_tail_fill.mp3"
                        try:
                            if self.r2_client:
                                await self.r2_client.download_audio(
                                    request.audio_url, tail_audio_path
                                )
                            existing_lines, tail_line_count = await fill_uncovered_tail(
                                audio_path=tail_audio_path,
                                lyrics_text=request.lyrics_text,
                                options=request.options,
                                existing_lines=existing_lines,
                                duration_seconds=request.options.duration_seconds,
                                content_hash=request.content_hash,
                                temp_dir=temp_path,
                                cache_manager=self.cache_manager,
                                dashscope_semaphore=self._dashscope_asr_semaphore,
                                resolved_language=resolved_language,
                                qwen3_client=self._qwen3_client,
                                trace=trace,
                            )
                        except Exception as e:
                            logger.warning("Tail fill failed for job %s: %s", job.id, e)
                        else:
                            if tail_line_count:
                                line_count = _write_lrc(existing_lines, lrc_path)
                                lrc_source = "youtube_transcript_asr_tail"
                                logger.info(
                                    "Tail fill appended %d line(s) for job %s",
                                    tail_line_count,
                                    job.id,
                                )
                            else:
                                logger.info("Tail fill recovered no lyric lines for job %s", job.id)
                            if job.status == JobStatus.CANCELLED:
                                return

                # Stage 2: Qwen ASR then Whisper fallback — only when YouTube failed
                if youtube_lrc_result is None:
                    await self._update_stage(job, "downloading", 0.2)
                    audio_path = temp_path / "audio.mp3"
                    if self.r2_client:
                        logger.info("Downloading audio from R2...")
                        download_start = time.time()
                        await self.r2_client.download_audio(request.audio_url, audio_path)
                        download_elapsed = time.time() - download_start
                        logger.info(f"Audio download completed in {download_elapsed:.2f}s")

                    resolved_audio = await self._resolve_lrc_transcription_audio(
                        job, request, temp_path, audio_path
                    )
                    if job.status == JobStatus.CANCELLED:
                        logger.info("LRC job %s cancelled; skipping transcription", job.id)
                        return

                    qwen_enabled = generator == "qwen3_asr" or (
                        generator == "auto" and request.options.use_qwen3_asr
                    )
                    if qwen_enabled:
                        lrc_source = None  # Initialize before retry loop
                        qwen_quota_wait_cycles = 0
                        while True:
                            try:
                                from .lrc import _build_qwen3_context

                                context_limit = min(
                                    request.options.qwen3_asr_context_max_chars,
                                    settings.SOW_DASHSCOPE_ASR_CONTEXT_MAX_CHARS,
                                )
                                context = _build_qwen3_context(
                                    request.lyrics_text, context_limit, resolved_language
                                )
                                qwen_cache_key = build_qwen3_asr_cache_key(
                                    request.content_hash,
                                    request.lyrics_text,
                                    resolved_audio.stem_kind,
                                    settings.SOW_DASHSCOPE_ASR_FLASH_MODEL,
                                    settings.SOW_DASHSCOPE_ASR_REGION,
                                    resolved_language,
                                    context_limit,
                                    context,
                                )
                                if (
                                    not request.options.force_qwen3_asr
                                    and self.cache_manager.get_qwen3_asr_transcription(
                                        qwen_cache_key
                                    )
                                ):
                                    await self._update_stage(job, "qwen3_asr_cached", 0.4)
                                else:
                                    await self._update_stage(job, "qwen3_asr_transcribing", 0.4)
                                lrc_path, line_count, _qwen_phrases = (
                                    await generate_lrc_from_qwen3_asr(
                                        resolved_audio.path,
                                        request.lyrics_text,
                                        request.options,
                                        output_path=lrc_path,
                                        cache_key=qwen_cache_key,
                                        cache_manager=self.cache_manager,
                                        dashscope_semaphore=self._dashscope_asr_semaphore,
                                        resolved_language=resolved_language,
                                        qwen3_client=self._qwen3_client,
                                        trace=trace,
                                    )
                                )
                                lrc_source = "qwen3_asr"
                                await self._update_stage(job, "qwen3_asr_done", 0.7)
                                break  # success
                            except Qwen3AsrQuotaExhaustedError as e:
                                if qwen_quota_wait_cycles == 0 and self._qwen3_quota_waiter is not None:
                                    # Wait out the free-tier reset, then retry Qwen3 ASR once.
                                    qwen_quota_wait_cycles += 1
                                    await self._qwen3_quota_waiter.mark_exhausted()
                                    await self._update_stage(
                                        job, "waiting_for_qwen3_asr_quota_reset", 0.4
                                    )
                                    # Loop with 60s heartbeat
                                    while True:
                                        available = await self._qwen3_quota_waiter.wait(
                                            job,
                                            lambda: job.status == JobStatus.CANCELLED,
                                            max_wait_seconds=60,
                                        )
                                        if job.status == JobStatus.CANCELLED:
                                            return  # cancelled
                                        if available:
                                            break
                                        # Heartbeat: refresh updated_at
                                        await self._update_stage(
                                            job, "waiting_for_qwen3_asr_quota_reset", 0.4
                                        )
                                    await self._update_stage(job, "qwen3_asr_transcribing", 0.4)
                                    continue  # retry Qwen3 ASR
                                # Already waited once (or nothing to wait on): use Modal Whisper.
                                if generator == "qwen3_asr":
                                    raise LRCWorkerError(
                                        "lrc_generator='qwen3_asr' requested but Qwen3 ASR "
                                        f"quota is exhausted; fallback is disabled: {e}"
                                    )
                                logger.warning(
                                    "Qwen3 ASR quota still exhausted after waiting; "
                                    "falling back to Modal Whisper: %s",
                                    e,
                                )
                                await self._update_stage(job, "falling_back_to_whisper", 0.45)
                                break
                            except Qwen3AsrError as e:
                                if generator == "qwen3_asr":
                                    raise LRCWorkerError(
                                        "lrc_generator='qwen3_asr' requested but Qwen3 ASR "
                                        f"failed; fallback is disabled: {e}"
                                    )
                                # Existing: fall back to Whisper (unchanged)
                                logger.warning(
                                    "Qwen3 ASR failed; falling back to LLM-based ASR: %s", e
                                )
                                await self._update_stage(job, "falling_back_to_whisper", 0.45)
                                break
                            except Exception as e:
                                if generator == "qwen3_asr":
                                    raise LRCWorkerError(
                                        "lrc_generator='qwen3_asr' requested but Qwen3 ASR "
                                        f"had an unexpected failure; fallback is disabled: {e}"
                                    )
                                # Existing: fall back to Whisper (unchanged)
                                logger.warning(
                                    "Qwen3 ASR unexpected failure; falling back to LLM-based ASR: %s",
                                    e,
                                )
                                await self._update_stage(job, "falling_back_to_whisper", 0.45)
                                break
                    else:
                        logger.info("Qwen3 ASR skipped (generator=%s); using Whisper", generator)
                        await self._update_stage(job, "falling_back_to_whisper", 0.35)

                    # Check for cached Whisper transcription with language/prompt-aware key.
                    if lrc_source != "qwen3_asr":
                        cached_phrases = None
                        if build_whisper_transcription_cache_key is None:
                            raise LRCWorkerError("Whisper cache key builder is not available")
                        whisper_cache_key = build_whisper_transcription_cache_key(
                            request.content_hash,
                            request.lyrics_text,
                            resolved_audio.stem_kind,
                            request.options.whisper_model,
                            resolved_language,
                        )
                        if request.options.force_whisper:
                            logger.info("Whisper cache bypassed (force_whisper=True)")
                        else:
                            cached_data = self.cache_manager.get_whisper_transcription(
                                whisper_cache_key
                            )
                            if cached_data:
                                from .lrc import WhisperPhrase

                                cached_phrases = [WhisperPhrase(**p) for p in cached_data]
                                logger.info(
                                    f"Whisper cache hit - using {len(cached_phrases)} cached phrases"
                                )
                                await self._update_stage(job, "transcription_cached")
                            else:
                                logger.info("Whisper cache miss - will run transcription")

                        await self._update_stage(job, "transcribing", 0.5)
                        lrc_path, line_count, whisper_phrases = await generate_lrc(
                            resolved_audio.path,
                            request.lyrics_text,
                            request.options,
                            output_path=lrc_path,
                            cached_phrases=cached_phrases,
                            youtube_url=None,
                            content_hash=request.content_hash,
                            vocals_stem_url=resolved_audio.r2_url,
                            resolved_language=resolved_language,
                            trace=trace,
                        )
                        lrc_source = "whisper_asr"

                        if cached_phrases is None and whisper_phrases:
                            phrases_data = [
                                {"text": p.text, "start": p.start, "end": p.end}
                                for p in whisper_phrases
                            ]
                            self.cache_manager.save_whisper_transcription(
                                whisper_cache_key, phrases_data
                            )
                            logger.info("Whisper transcription cached for future use")

                job.stage = "uploading"
                job.progress = 0.8
                job.updated_at = datetime.now(timezone.utc)

                # Upload official LRC to R2 with backup + ETag protection
                lrc_url = None
                if self.r2_client:
                    from ..storage.r2 import BackupFailedError, StaleObjectError

                    try:
                        lrc_url = await self.r2_client.upload_official_lrc(
                            hash_prefix,
                            lrc_path,
                            expected_etag=official_lrc_etag,
                        )
                    except StaleObjectError as e:
                        job.status = JobStatus.FAILED
                        job.error_message = str(e)
                        job.stage = "stale_object"
                        job.updated_at = datetime.now(timezone.utc)
                        try:
                            await self.job_store.update_job(
                                job.id,
                                status="failed",
                                stage="stale_object",
                                error_message=str(e),
                            )
                        except Exception as db_err:
                            logger.error(f"Failed to update job {job.id} in database: {db_err}")
                        return
                    except BackupFailedError as e:
                        job.status = JobStatus.FAILED
                        job.error_message = str(e)
                        job.stage = "backup_failed"
                        job.updated_at = datetime.now(timezone.utc)
                        try:
                            await self.job_store.update_job(
                                job.id,
                                status="failed",
                                stage="backup_failed",
                                error_message=str(e),
                            )
                        except Exception as db_err:
                            logger.error(f"Failed to update job {job.id} in database: {db_err}")
                        return

                # Save to cache using composite key (audio hash + lyrics hash)
                # Include LRC text for cache-hit rewrite path
                lrc_text = lrc_path.read_text(encoding="utf-8") if lrc_path.exists() else ""
                if trace is not None:
                    trace.set("final_lrc", lrc_text)
                cache_result = {
                    "lrc_url": lrc_url,
                    "line_count": line_count,
                    "lrc_source": lrc_source,
                    "lrc_text": lrc_text,
                    "asr_tail_line_count": tail_line_count,
                }
                # A forced generator must not poison the shared cache key
                # (content hash + lyrics + language, generator-agnostic).
                if request.options.lrc_generator == "auto":
                    self.cache_manager.save_lrc_result(lrc_cache_key, cache_result)
                    logger.info(f"LRC result cached with key: {lrc_cache_key}")

                # Set job result
                job.result = JobResult(
                    lrc_url=lrc_url,
                    line_count=line_count,
                    lrc_source=lrc_source,
                    asr_tail_line_count=tail_line_count,
                    trace_url=trace.report_url if trace is not None else None,
                )
                if trace is not None:
                    trace.set(
                        "r2",
                        {
                            "lrc_url": lrc_url,
                            "lrc_source": lrc_source,
                            "line_count": line_count,
                            "asr_tail_line_count": tail_line_count,
                        },
                    )
                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"

                total_elapsed = time.time() - job_start_time
                logger.info(f"LRC job completed in {total_elapsed:.2f}s")

                # Persist completion to database
                try:
                    await self.job_store.update_job(
                        job.id,
                        status="completed",
                        progress=1.0,
                        stage="complete",
                        result_json=job.result.model_dump_json(),
                    )
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")

        except LRCWorkerError as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.stage = "lrc_error"
            logger.error(f"LRC job failed: {e}")
            if trace is not None:
                trace.finish(error=str(e))

            # Persist failure to database
            try:
                await self.job_store.update_job(
                    job.id, status="failed", stage="lrc_error", error_message=str(e)
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")
        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = f"Unexpected error: {e}"
            job.stage = "error"
            logger.error(f"LRC job failed with unexpected error: {e}")
            if trace is not None:
                trace.finish(error=f"Unexpected error: {e}")

            # Persist failure to database
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="error",
                    error_message=f"Unexpected error: {e}",
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")
        finally:
            if trace is not None:
                trace.finish()

        job.updated_at = datetime.now(timezone.utc)

    async def _process_forced_alignment_job(self, job: Job) -> None:
        """Process a forced alignment job."""
        set_job_id(job.id)
        job_start_time = time.time()
        logger.info(f"Starting forced alignment job for original audio: {job.request.audio_url}")

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "starting"
        job.progress = 0.1

        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="starting", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, ForcedAlignmentJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for forced alignment job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id, status="failed", error_message="Invalid request type"
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        if (
            map_segments_to_lines is None
            or validate_audio_duration is None
            or find_chunk_boundaries is None
            or assign_lines_to_chunks is None
            or extract_chunk is None
        ):
            job.status = JobStatus.FAILED
            job.error_message = "Forced alignment utilities failed to import"
            job.stage = "missing_dependencies"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="missing_dependencies",
                    error_message="Forced alignment utilities failed to import",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        if request.options.language == "auto":
            if resolve_lrc_language is None:
                job.status = JobStatus.FAILED
                job.error_message = "Language resolver not available for auto-detection"
                job.stage = "missing_dependencies"
                job.updated_at = datetime.now(timezone.utc)
                try:
                    await self.job_store.update_job(
                        job.id,
                        status="failed",
                        stage="missing_dependencies",
                        error_message="Language resolver not available for auto-detection",
                    )
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")
                return
            resolution = resolve_lrc_language("auto", request.song_title, request.lyrics_text)
            detected_lang = resolution.resolved
            logger.info(
                "Auto-detected forced alignment language: %s (reason: %s)",
                detected_lang,
                resolution.reason,
            )
            if warn_if_lrc_language_script_mismatch is not None:
                warn_if_lrc_language_script_mismatch(detected_lang, request.lyrics_text)
            language_map = {"zh": "Chinese", "en": "English"}
            language_mapped = language_map[detected_lang]
            resolved_lang_code = detected_lang
        else:
            language_map = {"zh": "Chinese", "en": "English"}
            language_mapped = language_map.get(request.options.language, "Chinese")
            resolved_lang_code = request.options.language

        try:
            if not self.r2_client and settings.SOW_R2_ENDPOINT_URL:
                self.initialize_r2(settings.SOW_R2_BUCKET, settings.SOW_R2_ENDPOINT_URL)
            if not self.r2_client:
                raise RuntimeError(
                    "R2 client is not initialized. Forced alignment requires R2 storage."
                )

            hash_prefix = request.content_hash[:12]

            # Capture ETag of official lyrics.lrc at job start for stale-object protection
            official_lrc_etag: Optional[str] = None
            official_lrc_url = f"s3://{self.r2_client.bucket}/{hash_prefix}/lyrics.lrc"
            try:
                head_resp = await self.r2_client.head_object(official_lrc_url)
                official_lrc_etag = head_resp.get("ETag", "").strip('"')
            except Exception:
                official_lrc_etag = None

            import tempfile

            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = Path(temp_dir)

                await self._update_stage(job, "downloading", 0.2)
                audio_path = temp_path / "audio.mp3"
                if self.r2_client:
                    logger.info("Downloading audio from R2...")
                    download_start = time.time()
                    await self.r2_client.download_audio(request.audio_url, audio_path)
                    download_elapsed = time.time() - download_start
                    logger.info(f"Audio download completed in {download_elapsed:.2f}s")

                resolved_audio = await self._resolve_transcription_audio(
                    job,
                    request.audio_url,
                    request.content_hash,
                    request.options.use_vocals_stem,
                    temp_path,
                    audio_path,
                )
                if job.status == JobStatus.CANCELLED:
                    logger.info("Forced alignment job %s cancelled; skipping alignment", job.id)
                    return

                logger.info(
                    "Forced alignment audio input resolved: stem_kind=%s "
                    "is_dry_or_clean_vocals=%s use_vocals_stem=%s source_url=%s local_path=%s",
                    resolved_audio.stem_kind,
                    resolved_audio.is_dry_or_clean_vocals,
                    request.options.use_vocals_stem,
                    resolved_audio.r2_url or request.audio_url,
                    resolved_audio.path,
                )

                await self._update_stage(job, "validating_duration", 0.3)
                duration = validate_audio_duration(
                    resolved_audio.path,
                    max_seconds=settings.SOW_FORCED_ALIGN_MAX_TOTAL_SECONDS,
                )

                lyrics_lines = [line.rstrip() for line in request.lyrics_text.splitlines()]
                while lyrics_lines and not lyrics_lines[-1]:
                    lyrics_lines.pop()

                if duration <= settings.SOW_FORCED_ALIGN_MAX_CHUNK_SECONDS:
                    await self._update_stage(job, "aligning", 0.4)
                    # Alignment runs on Modal (sow-forced-aligner); concurrency is bounded
                    # by the app's max_containers, not by the local-model semaphore.
                    raw_segments = await get_modal_forced_aligner_client().align(
                        resolved_audio.path, request.lyrics_text, language_mapped
                    )

                    await self._update_stage(job, "mapping_segments", 0.6)
                    line_alignments = map_segments_to_lines(raw_segments, lyrics_lines)
                else:
                    # The aligner cannot handle >5 min of audio: split at quiet points,
                    # align each chunk, and offset-shift the per-chunk results.
                    line_alignments = await self._align_long_recording(
                        job,
                        resolved_audio.path,
                        duration,
                        lyrics_lines,
                        hash_prefix,
                        language_mapped,
                        temp_path,
                    )
                    await self._update_stage(job, "mapping_segments", 0.6)

                lrc_lines = []
                for start, _end, text in line_alignments:
                    timestamp = format_timestamp(start)
                    lrc_lines.append(f"{timestamp} {text}")
                lrc_content = "\n".join(lrc_lines)

                lrc_path = temp_path / "lyrics.lrc"
                lrc_path.write_text(lrc_content, encoding="utf-8")

                await self._update_stage(job, "uploading", 0.8)

                lrc_url = None
                if self.r2_client:
                    from ..storage.r2 import BackupFailedError, StaleObjectError

                    try:
                        lrc_url = await self.r2_client.upload_official_lrc(
                            hash_prefix,
                            lrc_path,
                            expected_etag=official_lrc_etag,
                        )
                    except StaleObjectError as e:
                        job.status = JobStatus.FAILED
                        job.error_message = str(e)
                        job.stage = "stale_object"
                        job.updated_at = datetime.now(timezone.utc)
                        try:
                            await self.job_store.update_job(
                                job.id,
                                status="failed",
                                stage="stale_object",
                                error_message=str(e),
                            )
                        except Exception as db_err:
                            logger.error(f"Failed to update job {job.id} in database: {db_err}")
                        return
                    except BackupFailedError as e:
                        job.status = JobStatus.FAILED
                        job.error_message = str(e)
                        job.stage = "backup_failed"
                        job.updated_at = datetime.now(timezone.utc)
                        try:
                            await self.job_store.update_job(
                                job.id,
                                status="failed",
                                stage="backup_failed",
                                error_message=str(e),
                            )
                        except Exception as db_err:
                            logger.error(f"Failed to update job {job.id} in database: {db_err}")
                        return

                job.result = JobResult(
                    lrc_url=lrc_url,
                    line_count=len(line_alignments),
                    lrc_source="forced_alignment",
                )
                job.status = JobStatus.COMPLETED
                job.progress = 1.0
                job.stage = "complete"

                total_elapsed = time.time() - job_start_time
                logger.info(f"Forced alignment job completed in {total_elapsed:.2f}s")

                try:
                    await self.job_store.update_job(
                        job.id,
                        status="completed",
                        progress=1.0,
                        stage="complete",
                        result_json=job.result.model_dump_json(),
                    )
                except Exception as e:
                    logger.error(f"Failed to update job {job.id} in database: {e}")

        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = f"Forced alignment failed: {e}"
            job.stage = "error"
            logger.error(f"Forced alignment job failed: {e}")

            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="error",
                    error_message=f"Forced alignment failed: {e}",
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")

        finally:
            job.updated_at = datetime.now(timezone.utc)

    async def _fetch_lrc_line_times(
        self, hash_prefix: str, lyrics_lines: list[str]
    ) -> Optional[list[float]]:
        """Per-line timestamps from the existing lyrics.lrc, positionally matched.

        Existing LRC timings are the best available source for assigning lyric
        lines to chunks. Anything unexpected (no LRC, parse failure, line-count
        mismatch) returns ``None`` so the caller falls back to char-proportional
        assignment — this is advisory only, never fatal.

        Args:
            hash_prefix: Recording hash prefix.
            lyrics_lines: The submitted lyric lines, in order.

        Returns:
            One timestamp per lyric line, or ``None`` when unavailable.
        """
        if self.r2_client is None:
            return None

        try:
            from .lrc_parser import parse_lrc

            content = await self.r2_client.download_lrc_text(hash_prefix)
            if not content:
                return None
            timed = [line.time_seconds for line in parse_lrc(content).lines if line.text.strip()]
        except Exception as e:
            logger.warning("Could not reuse existing LRC timestamps for chunk assignment: %s", e)
            return None

        non_empty_positions = [
            position for position, line in enumerate(lyrics_lines) if line.strip()
        ]
        if len(timed) != len(non_empty_positions):
            logger.info(
                "Existing LRC has %d timed lines but the lyrics payload has %d non-empty "
                "lines; assigning lines to chunks proportionally",
                len(timed),
                len(non_empty_positions),
            )
            return None

        line_times: list[Optional[float]] = [None] * len(lyrics_lines)
        for position, time_seconds in zip(non_empty_positions, timed):
            line_times[position] = time_seconds

        # Blank lines carry no timing: inherit the next timed line, else the previous.
        upcoming: float = 0.0
        for position in range(len(line_times) - 1, -1, -1):
            value = line_times[position]
            if value is None:
                line_times[position] = upcoming
            else:
                upcoming = value
        previous: float = 0.0
        for position in range(len(line_times)):
            value = line_times[position]
            if value is None:
                line_times[position] = previous
            else:
                previous = value

        if any(value is None for value in line_times):
            return None
        return [float(value) for value in line_times if value is not None]

    async def _align_long_recording(
        self,
        job: Job,
        audio_path: Path,
        duration: float,
        lyrics_lines: list[str],
        hash_prefix: str,
        language_mapped: str,
        temp_path: Path,
    ) -> list[tuple[float, float, str]]:
        """Chunk a >model-limit recording, align each chunk, and offset-merge results.

        Args:
            job: The forced alignment job (for stage/progress updates).
            audio_path: Resolved alignment input (vocals stem or full mix).
            duration: Recording duration in seconds.
            lyrics_lines: The submitted lyric lines, in order.
            hash_prefix: Recording hash prefix (existing LRC lookup).
            language_mapped: Aligner language name ("Chinese"/"English").
            temp_path: Job temporary directory for chunk WAVs.

        Returns:
            Per-line ``(start, end, text)`` triples in the original line order,
            shifted into the full-recording timeline.

        Raises:
            RuntimeError: On chunk failure, prefixed with ``chunk i/n``.
        """
        assert find_chunk_boundaries is not None
        assert assign_lines_to_chunks is not None
        assert extract_chunk is not None
        assert map_segments_to_lines is not None

        line_times = await self._fetch_lrc_line_times(hash_prefix, lyrics_lines)

        await self._update_stage(job, "chunking_audio", 0.35)
        boundaries = find_chunk_boundaries(
            audio_path,
            duration,
            settings.SOW_FORCED_ALIGN_MAX_CHUNK_SECONDS,
            settings.SOW_FORCED_ALIGN_CUT_SEARCH_SECONDS,
        )
        chunk_slices = assign_lines_to_chunks(lyrics_lines, boundaries, duration, line_times)
        chunk_count = len(chunk_slices)
        logger.info(
            "Forced alignment chunking %s: duration=%.1fs boundaries=%s "
            "chunks=%d lines_per_chunk=%s lrc_times=%s",
            job.id,
            duration,
            [round(boundary, 2) for boundary in boundaries],
            chunk_count,
            [len(chunk_lines) for chunk_lines in chunk_slices],
            line_times is not None,
        )

        align_client = get_modal_forced_aligner_client()
        line_alignments: list[tuple[float, float, str]] = []

        for index, chunk_lines in enumerate(chunk_slices):
            if not chunk_lines:
                logger.info(
                    "Forced alignment chunk %d/%d skipped: no lyric lines",
                    index + 1,
                    chunk_count,
                )
                continue

            offset = boundaries[index]
            chunk_end = boundaries[index + 1]
            await self._update_stage(
                job,
                f"aligning_chunk_{index + 1}/{chunk_count}",
                0.4 + 0.2 * (index + 1) / chunk_count,
            )

            chunk_path = temp_path / f"chunk_{index}.wav"
            try:
                extract_chunk(audio_path, offset, chunk_end, chunk_path)
                chunk_segments = await align_client.align(
                    chunk_path, "\n".join(chunk_lines), language_mapped
                )
            except Exception as e:
                raise RuntimeError(f"chunk {index + 1}/{chunk_count}: {e}") from e

            chunk_alignments = map_segments_to_lines(chunk_segments, chunk_lines)
            line_alignments.extend(
                (start + offset, end + offset, text) for start, end, text in chunk_alignments
            )
            logger.info(
                "Forced alignment chunk %d/%d: %.1fs-%.1fs lines=%d segments=%d",
                index + 1,
                chunk_count,
                offset,
                chunk_end,
                len(chunk_lines),
                len(chunk_segments),
            )

        return line_alignments

    async def _process_stem_separation_job(self, job: Job) -> None:
        """Process a stem separation job.

        Args:
            job: Job to process
        """
        job_start_time = time.time()
        logger.info(f"Starting stem separation job {job.id} for audio: {job.request.audio_url}")

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "starting"
        job.progress = 0.1

        # Persist state change to database
        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="starting", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, StemSeparationJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for stem separation job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    error_message="Invalid request type for stem separation job",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        # Check if the Modal stem separator client is available
        if not self._stem_separator:
            job.status = JobStatus.FAILED
            job.error_message = "Modal stem separator client not configured"
            job.stage = "missing_stem_separator"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="missing_stem_separator",
                    error_message="Modal stem separator client not configured",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        try:
            # Initialize R2 if not done
            if not self.r2_client and settings.SOW_R2_ENDPOINT_URL:
                self.initialize_r2(settings.SOW_R2_BUCKET, settings.SOW_R2_ENDPOINT_URL)

            # Process the stem separation
            await process_stem_separation(
                job=job,
                stem_separator=self._stem_separator,
                r2_client=self.r2_client,
                cache_manager=self.cache_manager,
                mvsep_client=self._mvsep_client,
                stage_updater=lambda s, p=None: self._update_stage(job, s, p),
                mvsep_quota_waiter=self._mvsep_quota_waiter,
                quota_wait_semaphore=self._stem_separation_semaphore,
            )

            # Persist completion to database
            try:
                await self.job_store.update_job(
                    job.id,
                    status="completed",
                    progress=1.0,
                    stage="complete",
                    result_json=job.result.model_dump_json() if job.result else None,
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")

            total_elapsed = time.time() - job_start_time
            logger.info(f"Stem separation job completed in {total_elapsed:.2f}s")

        except StemSeparationWorkerError as e:
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.stage = "stem_separation_error"
            logger.error(f"Stem separation job failed: {e}")

            # Persist failure to database
            try:
                await self.job_store.update_job(
                    job.id, status="failed", stage="stem_separation_error", error_message=str(e)
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")
        except Exception as e:
            job.status = JobStatus.FAILED
            job.error_message = f"Unexpected error: {e}"
            job.stage = "error"
            logger.error(f"Stem separation job failed with unexpected error: {e}")

            # Persist failure to database
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="error",
                    error_message=f"Unexpected error: {e}",
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")

        job.updated_at = datetime.now(timezone.utc)

    async def _process_embedding_job(self, job: Job) -> None:
        """Process an embedding job.

        Args:
            job: Job to process
        """
        set_job_id(job.id)
        logger.info(f"Starting embedding job for song: {job.request.song_id}")

        job.status = JobStatus.PROCESSING
        job.updated_at = datetime.now(timezone.utc)
        job.stage = "embedding"
        job.progress = 0.1

        try:
            await self.job_store.update_job(
                job.id, status="processing", stage="embedding", progress=0.1
            )
        except Exception as e:
            logger.error(f"Failed to update job {job.id} in database: {e}")

        request = job.request
        if not isinstance(request, EmbeddingJobRequest):
            job.status = JobStatus.FAILED
            job.error_message = "Invalid request type for embedding job"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id, status="failed", error_message="Invalid request type"
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        if EmbeddingWorker is None:
            job.status = JobStatus.FAILED
            job.error_message = "Embedding dependencies not available (openai)"
            job.stage = "missing_dependencies"
            job.updated_at = datetime.now(timezone.utc)
            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="missing_dependencies",
                    error_message="Embedding dependencies not available (openai)",
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")
            return

        try:
            worker = EmbeddingWorker()
            result = await worker.embed_song(request)

            job.result = result
            job.status = JobStatus.COMPLETED
            job.progress = 1.0
            job.stage = "completed"
            job.updated_at = datetime.now(timezone.utc)

            logger.info(
                f"Embedding job completed for song {result.song_id}: "
                f"{len(result.line_embeddings)} line embeddings"
            )

            try:
                await self.job_store.update_job(
                    job.id,
                    status="completed",
                    stage="completed",
                    progress=1.0,
                )
            except Exception as e:
                logger.error(f"Failed to update job {job.id} in database: {e}")

        except Exception as e:
            logger.error(f"Embedding job {job.id} failed: {e}")
            job.status = JobStatus.FAILED
            job.error_message = str(e)
            job.stage = "error"
            job.updated_at = datetime.now(timezone.utc)

            try:
                await self.job_store.update_job(
                    job.id,
                    status="failed",
                    stage="error",
                    error_message=f"Unexpected error: {e}",
                )
            except Exception as db_err:
                logger.error(f"Failed to update job {job.id} in database: {db_err}")

    async def cancel_job(self, job_id: str) -> tuple[Optional[Job], Optional[str]]:
        """Cancel a job by ID.

        Args:
            job_id: Job ID to cancel

        Returns:
            Tuple of (job, warning_message) - job is None if not found,
            warning_message is set if job was PROCESSING.
        """
        job = self._jobs.get(job_id)

        if not job:
            # Try to get from DB
            try:
                job = await self.job_store.get_job(job_id)
            except Exception as e:
                logger.error(f"Failed to retrieve job {job_id} from database: {e}")
                return None, None

        if not job:
            return None, None

        # Terminal states: no-op
        if job.status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
            return job, None

        warning = None
        previous_status = job.status

        # Update job status
        job.status = JobStatus.CANCELLED
        job.updated_at = datetime.now(timezone.utc)
        if job.stage != "cancelled":
            job.stage = "cancelled"

        # Persist to database
        try:
            await self.job_store.update_job(
                job.id,
                status="cancelled",
                stage="cancelled",
            )
        except Exception as e:
            logger.error(f"Failed to update cancelled job {job_id} in database: {e}")

        # Warning if job was processing (running task may continue)
        if previous_status == JobStatus.PROCESSING:
            warning = "Job was PROCESSING. The running task continues until service restart."
        elif previous_status == JobStatus.WAITING:
            # WAITING jobs have a running task but no side effects yet — safe to cancel
            pass

        return job, warning

    async def clear_queue(self) -> list[Job]:
        """Cancel all queued and processing jobs.

        Returns:
            List of jobs that were cancelled
        """
        cancelled_jobs: list[Job] = []

        # Find all QUEUED, WAITING, and PROCESSING jobs in memory
        for job_id, job in list(self._jobs.items()):
            if job.status in (JobStatus.QUEUED, JobStatus.WAITING, JobStatus.PROCESSING):
                job.status = JobStatus.CANCELLED
                job.updated_at = datetime.now(timezone.utc)
                job.stage = "cancelled"

                try:
                    await self.job_store.update_job(
                        job.id,
                        status="cancelled",
                        stage="cancelled",
                    )
                except Exception as e:
                    logger.error(f"Failed to update cancelled job {job_id} in database: {e}")

                cancelled_jobs.append(job)

        # Also query DB for QUEUED jobs not in memory
        try:
            db_queued_jobs = await self.job_store.list_jobs(status=JobStatus.QUEUED, limit=1000)
            for job in db_queued_jobs:
                if job.id not in self._jobs:
                    job.status = JobStatus.CANCELLED
                    job.updated_at = datetime.now(timezone.utc)
                    job.stage = "cancelled"

                    try:
                        await self.job_store.update_job(
                            job.id,
                            status="cancelled",
                            stage="cancelled",
                        )
                    except Exception as e:
                        logger.error(f"Failed to update cancelled job {job.id} in database: {e}")

                    self._jobs[job.id] = job
                    cancelled_jobs.append(job)
        except Exception as e:
            logger.error(f"Failed to list queued jobs from database: {e}")

        # Also query DB for PROCESSING jobs not in memory
        try:
            db_processing_jobs = await self.job_store.list_jobs(
                status=JobStatus.PROCESSING, limit=1000
            )
            for job in db_processing_jobs:
                if job.id not in self._jobs:
                    job.status = JobStatus.CANCELLED
                    job.updated_at = datetime.now(timezone.utc)
                    job.stage = "cancelled"

                    try:
                        await self.job_store.update_job(
                            job.id,
                            status="cancelled",
                            stage="cancelled",
                        )
                    except Exception as e:
                        logger.error(f"Failed to update cancelled job {job.id} in database: {e}")

                    self._jobs[job.id] = job
                    cancelled_jobs.append(job)
        except Exception as e:
            logger.error(f"Failed to list processing jobs from database: {e}")

        # Also query DB for WAITING jobs not in memory
        try:
            db_waiting_jobs = await self.job_store.list_jobs(status=JobStatus.WAITING, limit=1000)
            for job in db_waiting_jobs:
                if job.id not in self._jobs:
                    job.status = JobStatus.CANCELLED
                    job.updated_at = datetime.now(timezone.utc)
                    job.stage = "cancelled"
                    try:
                        await self.job_store.update_job(
                            job.id, status="cancelled", stage="cancelled"
                        )
                    except Exception as e:
                        logger.error(f"Failed to update cancelled job {job.id} in database: {e}")
                    self._jobs[job.id] = job
                    cancelled_jobs.append(job)
        except Exception as e:
            logger.error(f"Failed to list waiting jobs from database: {e}")

        return cancelled_jobs

    async def stop(self) -> None:
        """Stop processing jobs."""
        self._running = False
        await self.stop_periodic_logging()
        await self.job_store.close()

    def _is_quota_wait_quiescent(self) -> bool:
        """True when every active (non-finished) job is blocked on a quota reset.

        Returns True iff:
          - there is >=1 in-memory job with status PROCESSING and stage in
            _QUOTA_WAIT_STAGES, AND
          - all other reportable jobs (QUEUED / WAITING / PROCESSING / recently
            FAILED) are also PROCESSING with a quota-wait stage.

        Empty queue -> False (the early-return in _log_queue_state already
        suppresses logging when there is nothing to report).
        """
        now = datetime.now(timezone.utc)
        has_active_quota_wait = False
        for job in self._jobs.values():
            is_recent_failed = (
                job.status == JobStatus.FAILED
                and (now.replace(tzinfo=None) - job.updated_at.replace(tzinfo=None)).total_seconds()
                <= FINISHED_JOB_MEMORY_RETENTION_SECONDS
            )
            is_finished = (
                job.status
                in (
                    JobStatus.COMPLETED,
                    JobStatus.FAILED,
                    JobStatus.CANCELLED,
                )
                and not is_recent_failed
            )
            if is_finished:
                continue
            # Active (reportable) job: QUEUED, WAITING, PROCESSING, or recently FAILED
            if job.status == JobStatus.PROCESSING and job.stage in _QUOTA_WAIT_STAGES:
                has_active_quota_wait = True
                continue
            # Any active job not in a quota-wait stage -> not quiescent
            return False
        return has_active_quota_wait

    def _log_queue_state(self) -> None:
        """Log current queue state statistics."""
        now = datetime.now(timezone.utc)

        stats: Dict[JobType, Dict[JobStatus, int]] = {
            jt: {status: 0 for status in JobStatus} for jt in JobType
        }
        queued_wait_times: Dict[JobType, list] = {jt: [] for jt in JobType}
        processing_durations: Dict[JobType, list] = {jt: [] for jt in JobType}

        has_reportable_jobs = False
        for job in self._jobs.values():
            stats[job.type][job.status] += 1
            if job.status == JobStatus.QUEUED:
                queued_wait_times[job.type].append((now - job.created_at).total_seconds())
                has_reportable_jobs = True
            elif job.status == JobStatus.WAITING:
                queued_wait_times[job.type].append((now - job.created_at).total_seconds())
                has_reportable_jobs = True
            elif job.status == JobStatus.PROCESSING:
                processing_durations[job.type].append((now - job.updated_at).total_seconds())
                has_reportable_jobs = True
            elif (
                job.status == JobStatus.FAILED
                and (now - job.updated_at).total_seconds() <= FINISHED_JOB_MEMORY_RETENTION_SECONDS
            ):
                has_reportable_jobs = True

        if not has_reportable_jobs:
            return

        # Suppress log emission during quota-wait quiescence: when every active
        # job is blocked on a quota reset, nothing changes between ticks, so
        # back off to the quiescent interval. The first quiescent tick still
        # logs (so operators see the state transition), then suppression kicks in.
        quiescent = self._is_quota_wait_quiescent()
        if quiescent:
            now_mono = time.monotonic()
            if (
                now_mono - self._last_quiescent_log_time
                < settings.SOW_QUOTA_WAIT_QUIESCENT_LOG_INTERVAL_SECONDS
            ):
                return
            self._last_quiescent_log_time = now_mono
        else:
            self._last_quiescent_log_time = 0.0

        # Build table of active job types (those with at least one non-zero count)
        active_types: list[tuple[JobType, Dict[JobStatus, int]]] = []
        for jt in JobType:
            s = stats[jt]
            if any(
                s[status] > 0
                for status in (
                    JobStatus.QUEUED,
                    JobStatus.WAITING,
                    JobStatus.PROCESSING,
                    JobStatus.COMPLETED,
                    JobStatus.FAILED,
                )
            ):
                active_types.append((jt, s))

        headers = ["Job Type", "Queue", "Wait", "Processing", "Complete", "Failed"]
        aligns = ["l", "r", "r", "r", "r", "r"]

        def _fmt_cell(v: int) -> str:
            return str(v) if v > 0 else ""

        col_widths = [len(h) for h in headers]
        for jt, s in active_types:
            cells = [
                jt.name,
                _fmt_cell(s[JobStatus.QUEUED]),
                _fmt_cell(s[JobStatus.WAITING]),
                _fmt_cell(s[JobStatus.PROCESSING]),
                _fmt_cell(s[JobStatus.COMPLETED]),
                _fmt_cell(s[JobStatus.FAILED]),
            ]
            for i, c in enumerate(cells):
                col_widths[i] = max(col_widths[i], len(c))

        def _fmt_row(cells: list[str], widths: list[int], aligns: list[str]) -> str:
            parts = []
            for cell, width, align in zip(cells, widths, aligns):
                if align == "r":
                    parts.append(cell.rjust(width))
                else:
                    parts.append(cell.ljust(width))
            return "| " + " | ".join(parts) + " |"

        def _fmt_sep(widths: list[int]) -> str:
            return "+" + "+".join("-" * (w + 2) for w in widths) + "+"

        lines: list[str] = []

        if active_types:
            lines.append("Queue state:")
            lines.append(_fmt_sep(col_widths))
            lines.append(_fmt_row(headers, col_widths, aligns))
            lines.append(_fmt_sep(col_widths))
            for jt, s in active_types:
                cells = [
                    jt.name,
                    _fmt_cell(s[JobStatus.QUEUED]),
                    _fmt_cell(s[JobStatus.WAITING]),
                    _fmt_cell(s[JobStatus.PROCESSING]),
                    _fmt_cell(s[JobStatus.COMPLETED]),
                    _fmt_cell(s[JobStatus.FAILED]),
                ]
                lines.append(_fmt_row(cells, col_widths, aligns))
            lines.append(_fmt_sep(col_widths))
        else:
            lines.append("Queue state: (no active jobs)")

        # Wait times section
        wait_lines: list[str] = []
        max_name_width = max((len(jt.name) for jt, _ in active_types), default=0)
        for jt in JobType:
            qwt = queued_wait_times[jt]
            pd = processing_durations[jt]
            if not qwt and not pd:
                continue
            segments: list[str] = []
            if qwt:
                waits = ",".join(f"{w:.0f}s" for w in qwt[:3])
                if len(qwt) > 3:
                    waits += f",...+{len(qwt) - 3}more"
                segments.append(f"queued_wait=[{waits}]")
            if pd:
                avg_dur = sum(pd) / len(pd)
                segments.append(f"processing={avg_dur:.0f}s")
            wait_lines.append(f"  {jt.name.ljust(max_name_width)}  {'  '.join(segments)}")

        if wait_lines:
            lines.append("Wait times:")
            lines.extend(wait_lines)

        logger.info("\n".join(lines))

    async def _periodic_logging_loop(self) -> None:
        """Background task that logs queue state periodically."""
        while self._running:
            self._log_queue_state()
            try:
                await asyncio.sleep(self._log_interval_seconds)
            except asyncio.CancelledError:
                break

    def _start_periodic_logging(self) -> None:
        """Start the periodic logging background task."""
        self._logging_task = asyncio.create_task(self._periodic_logging_loop())

    async def stop_periodic_logging(self) -> None:
        """Stop the periodic logging task gracefully."""
        if self._logging_task:
            self._logging_task.cancel()
            try:
                await self._logging_task
            except asyncio.CancelledError:
                pass
