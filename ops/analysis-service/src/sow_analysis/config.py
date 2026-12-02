"""Service configuration using pydantic-settings."""

from typing import Optional

from pathlib import Path
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Analysis service configuration."""

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")

    # Logging
    SOW_LOG_LEVEL: str = "INFO"
    # Root log level for the service. Default INFO hides large content dumps
    # (LLM prompts/responses, scraped/final lyrics, Whisper phrases).
    # Set to DEBUG to surface them in console / docker logs for troubleshooting.

    # R2 Configuration
    SOW_R2_BUCKET: str = "sow-audio"
    SOW_R2_ENDPOINT_URL: str = ""
    SOW_R2_ACCESS_KEY_ID: str = ""
    SOW_R2_SECRET_ACCESS_KEY: str = ""
    # boto3/urllib3 connection pool shared by every job through one R2Client.
    # Must cover concurrent multipart transfer threads plus HEAD/list requests.
    SOW_R2_MAX_POOL_CONNECTIONS: int = 64
    # S3Transfer threads per upload/download. Peak stem-separation demand is
    # SOW_STEM_SEPARATION_MAX_CONCURRENT jobs × 1 transfer × this many threads.
    SOW_R2_TRANSFER_MAX_CONCURRENCY: int = 4

    # API Security
    SOW_ANALYSIS_API_KEY: str = ""
    SOW_ADMIN_API_KEY: str = ""  # Admin API key for privileged operations (cancel jobs, etc.)

    # Cache and Processing
    CACHE_DIR: Path = Path("/cache")
    # Directory for --dump-llm-trace debug dumps (JSON + HTML traces of LRC jobs).
    # Bind-mounted by docker-compose so dumps are viewable on the host.
    SOW_DEBUG_DUMP_DIR: Path = Path("/cache/debug-dumps")
    # Base URL used when logging trace report links. docker-compose defaults it to
    # http://${SOW_BIND_IP:-localhost}:8000 (the address its ports block publishes
    # :8000 on); set it explicitly to the externally reachable origin when fronted by
    # a reverse proxy (e.g. https://analysis.example.com). Empty = log the filesystem
    # path instead of a URL.
    SOW_DEBUG_DUMP_PUBLIC_BASE_URL: str = "http://localhost:8000"
    KEY_ALGORITHM_VERSION: str = "ks_segment_vote_v1"
    # Tempo detection algorithm version.
    #   "v4_octave_guard" -> start_bpm=80 + double/half-time guard (current default)
    #   "v5_cps_prior"    -> CPS-derived lognormal prior (skips octave guard)
    BPM_ALGORITHM_VERSION: str = "v4_octave_guard"

    # Fast analysis (librosa-only) concurrency. CPU/memory heavy.
    # Default is cgroup-aware on Linux.
    # A value <= 0 means auto-detect (cgroup-aware on Linux, 1 elsewhere), capped at 4.
    SOW_FAST_ANALYZE_MAX_CONCURRENT: int = 0

    # Component analysis (librosa feature extraction) concurrency. CPU/memory heavy;
    # distinct from SOW_FAST_ANALYZE_MAX_CONCURRENT so backfill does not starve
    # live fast_analyze traffic. Default is cgroup-aware on Linux.
    # A value <= 0 means auto-detect (cgroup-aware on Linux, 1 elsewhere), capped at 4.
    SOW_COMPONENT_MAX_CONCURRENT: int = 0

    # Beat-grid detection (madmom on the sow-downbeats Modal app) concurrency.
    # Each job downloads the audio and makes one Modal call; nothing runs in this
    # container. A value <= 0 means auto-detect (cgroup-aware on Linux), capped at 4.
    SOW_BEAT_GRID_MAX_CONCURRENT: int = 0

    # Caps concurrently *executing* LRC (generate-lyrics) jobs at the task level,
    # independent of the YouTube-request rate limiter inside each job. Without
    # this, a restart that requeues many LRC jobs fans them all out at once and
    # each probes YouTube independently (cooldown-expiry herd). Must be >= 1.
    SOW_LRC_MAX_CONCURRENT: int = 2

    @field_validator("SOW_LOG_LEVEL")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR"}
        upper = v.upper()
        if upper not in allowed:
            raise ValueError(f"SOW_LOG_LEVEL must be one of {allowed}, got: {v!r}")
        return upper

    @field_validator("SOW_FAST_ANALYZE_MAX_CONCURRENT")
    @classmethod
    def _validate_fast_analyze_concurrent(cls, v: int) -> int:
        """Compute cgroup-aware default when not explicitly configured (<=0)."""
        if v > 0:
            return v
        import os

        try:
            return min(4, max(1, len(os.sched_getaffinity(0)) // 2))
        except (AttributeError, OSError):  # macOS / unsupported
            return 1

    @field_validator("SOW_COMPONENT_MAX_CONCURRENT")
    @classmethod
    def _validate_component_max_concurrent(cls, v: int) -> int:
        """Compute cgroup-aware default when not explicitly configured (<=0).

        Same pattern as SOW_FAST_ANALYZE_MAX_CONCURRENT.
        """
        if v > 0:
            return v
        import os

        try:
            return min(4, max(1, len(os.sched_getaffinity(0)) // 2))
        except (AttributeError, OSError):  # macOS / unsupported
            return 1

    @field_validator("SOW_BEAT_GRID_MAX_CONCURRENT")
    @classmethod
    def _validate_beat_grid_max_concurrent(cls, v: int) -> int:
        """Compute cgroup-aware default when not explicitly configured (<=0).

        Same pattern as SOW_FAST_ANALYZE_MAX_CONCURRENT.
        """
        if v > 0:
            return v
        import os

        try:
            return min(4, max(1, len(os.sched_getaffinity(0)) // 2))
        except (AttributeError, OSError):  # macOS / unsupported
            return 1

    @field_validator("SOW_ANALYZE_MAX_CONCURRENT")
    @classmethod
    def _validate_analyze_max_concurrent(cls, v: int) -> int:
        """Ensure analyze concurrency is at least 1 to prevent deadlock."""
        if v < 1:
            raise ValueError("SOW_ANALYZE_MAX_CONCURRENT must be at least 1")
        return v

    @field_validator("SOW_LRC_MAX_CONCURRENT")
    @classmethod
    def _validate_lrc_max_concurrent(cls, v: int) -> int:
        """Ensure LRC concurrency is at least 1 to prevent deadlock."""
        if v < 1:
            raise ValueError("SOW_LRC_MAX_CONCURRENT must be at least 1")
        return v

    @field_validator("SOW_R2_MAX_POOL_CONNECTIONS")
    @classmethod
    def _validate_r2_max_pool_connections(cls, v: int) -> int:
        """Ensure the R2 connection pool is at least 1 socket."""
        if v < 1:
            raise ValueError("SOW_R2_MAX_POOL_CONNECTIONS must be at least 1")
        return v

    @field_validator("SOW_R2_TRANSFER_MAX_CONCURRENCY")
    @classmethod
    def _validate_r2_transfer_max_concurrency(cls, v: int) -> int:
        """Ensure every transfer gets at least one thread."""
        if v < 1:
            raise ValueError("SOW_R2_TRANSFER_MAX_CONCURRENCY must be at least 1")
        return v

    @field_validator("SOW_STEM_SEPARATION_MAX_CONCURRENT")
    @classmethod
    def _validate_stem_separation_max_concurrent(cls, v: int) -> int:
        """Ensure stem-separation concurrency is at least 1 to prevent deadlock."""
        if v < 1:
            raise ValueError("SOW_STEM_SEPARATION_MAX_CONCURRENT must be at least 1")
        return v

    @field_validator("BPM_ALGORITHM_VERSION")
    @classmethod
    def _validate_bpm_algorithm_version(cls, v: str) -> str:
        """Validate BPM algorithm version to fail fast on typos."""
        allowed = {"v4_octave_guard", "v5_cps_prior"}
        if v not in allowed:
            raise ValueError(f"BPM_ALGORITHM_VERSION must be one of {allowed}, got: {v!r}")
        return v

    # LLM Configuration (OpenAI-compatible API for LRC alignment)
    # Supports OpenRouter, nano-gpt.com, synthetic.new, or OpenAI direct
    SOW_LLM_API_KEY: str = ""
    SOW_LLM_BASE_URL: str = ""  # e.g., "https://openrouter.ai/api/v1"
    SOW_LLM_MODEL: str = ""  # e.g., "openai/gpt-4o-mini" for OpenRouter

    SOW_LLM_CLASSIFICATION_MODEL: Optional[str] = None
    # Optional model override for ThemeClassifier (component theme + vocal posture).
    # Falls back to SOW_LLM_MODEL when None/empty. Point this at a cheaper or
    # reasoning-free model to keep classification off the LRC alignment model.
    # Accepts the same "model:effort" suffix form as SOW_LLM_MODEL.

    # LRC Gap Placeholder Insertion (YouTube transcript path)
    SOW_LRC_GAP_THRESHOLD_BEATS: float = 12.0
    # Minimum silent gap (beats) between the end of one lyric line and the start
    # of the next before a placeholder line is inserted. 0 disables insertion.

    SOW_LRC_GAP_PLACEHOLDER_BEATS: float = 4.0
    # Offset (beats) after the previous line's end where the placeholder timestamp
    # lands. Mirrors the render worker's blank-line preview window.

    # Tail-coverage fill (YouTube transcript path): worship-MV caption tracks often stop
    # before the audio ends, leaving the final chorus repeats untimed. When the corrected
    # LRC ends more than the threshold below before the recording duration, the uncovered
    # tail is transcribed and merged. Runs when gap > min(absolute, fraction × duration).
    SOW_LRC_TAIL_FILL_ENABLED: bool = True
    SOW_LRC_TAIL_GAP_SECONDS: float = 30.0
    SOW_LRC_TAIL_GAP_FRACTION: float = 0.15
    # Seconds of already-covered audio prepended to the tail clip so the ASR has acoustic
    # context (a clip starting exactly at the last lyric line returned no usable
    # transcription in testing).
    SOW_LRC_TAIL_LEAD_IN_SECONDS: float = 15.0
    # A recovered line is dropped when a line with identical text exists within this many
    # seconds (ASR echo of the covered seam, or a duplicate emission of one repeat).
    SOW_LRC_TAIL_DUP_WINDOW_SECONDS: float = 3.0
    # Whisper on a tail clip can loop on the lyrics prompt and emit repeats into
    # near-silent reverb. The decoder marks those segments with a high no_speech
    # probability, so drop them before alignment.
    SOW_LRC_TAIL_WHISPER_MAX_NO_SPEECH_PROB: float = 0.6
    # A tail may contain only one repeated line; the Stage 2 minimum (3) would
    # discard a valid single-repeat recovery.
    SOW_LRC_TAIL_MIN_USABLE_PHRASES: int = 1

    # LLM Rate-Limit Retry Configuration
    SOW_LLM_MAX_CONCURRENT: int = 3
    # Module-level semaphore limiting concurrent LLM calls across all LRC jobs.
    # Matches the provider's concurrency budget (3 slots). Prevents self-inflicted
    # 429s from multiple overlapping jobs. Set to 0 to disable.

    SOW_LLM_RATE_LIMIT_MAX_RETRIES: int = 32
    # Max retry attempts on 429 / retryable errors. Applies globally to both the
    # YouTube-transcript LLM correction step (_llm_correct) and the ASR-fallback
    # LLM alignment step (_llm_align). The wall-clock SOW_LLM_RATE_LIMIT_TIMEOUT_SECONDS
    # is the primary ceiling; this count is a secondary guard. Set via the
    # SOW_LLM_RATE_LIMIT_MAX_RETRIES environment variable (or .env) to override.

    SOW_LLM_RATE_LIMIT_BASE_DELAY: float = 2.0
    # Base delay in seconds for exponential backoff on 429 retries.

    SOW_LLM_RATE_LIMIT_MAX_DELAY: float = 90.0
    # Cap on single backoff delay. Provider-reported retry_strategy.max_delay_s
    # from the OpenRouter error body overrides this dynamically (e.g. provider says
    # 30s), but our local cap is now 90s so we can wait longer when the provider's
    # guidance permits or is absent. Note: consecutive provider-guided retries
    # (e.g. Cloudflare 524 retry_after=120) escalate x2, capped at 4x the provider
    # retry_after, so they may exceed this 90s local cap by design.

    SOW_LLM_RATE_LIMIT_TIMEOUT_SECONDS: int = 1200
    # Total wall-clock budget for the retry sequence (20 minutes). Raised from 5 min
    # because OpenRouter concurrent_budget_exceeded (3/3 slots) windows frequently
    # outlast 5 min; the YouTube transcript path is much faster than ASR fallback
    # (~50-640s vs ~900-1300s), so patience here avoids an expensive fallback.

    SOW_LLM_MIN_INTERVAL_SECONDS: float = 2.0
    # Minimum gap (seconds) between consecutive LLM HTTP calls across all jobs.
    # Compensates for provider-side in_flight accounting lag. This throttle fires
    # after acquiring the LLM semaphore slot, so it paces active requests without
    # blocking idle jobs. Set to 0 to disable.

    SOW_LLM_CLASSIFICATION_TIMEOUT_SECONDS: float = 60.0
    # Per-request timeout for the OpenAI client used by ThemeClassifier.
    # This is the SDK-level HTTP timeout (connect + read). The
    # call_llm_with_retry() budget (SOW_LLM_RATE_LIMIT_TIMEOUT_SECONDS=1200s)
    # is the overall wall-clock ceiling across all retries.

    SOW_LLM_CLASSIFICATION_MAX_TOKENS: int = 2048
    # Completion-token ceiling for the ThemeClassifier chat call. The budget is
    # shared with hidden reasoning tokens when the classification model carries
    # an :effort suffix, so it must cover reasoning + the JSON answer; 300 was
    # consumed entirely by reasoning at effort >= minimal and returned empty
    # content with finish_reason="length". 2048 leaves ~2x headroom over the
    # worst observed reasoning usage (1009 tokens) for 2000-char lyric payloads.

    SOW_LLM_MODEL_VALIDATION_TIMEOUT_SECONDS: float = 30.0
    # Per-request SDK-level HTTP timeout for the job-start /models validation call
    # in services/llm_models.py.

    # v6: LLM whole-song segmentation (Design C) gate + tuning.
    SOW_COMPONENTS_USE_LLM_SEGMENTATION: bool = False
    # Master switch for the LLM segmentation identification path. Off by
    # default; when off (or when SOW_LLM_API_KEY is unset, or the LLM call
    # or JSON validation fails), extract_components falls back to the
    # existing lyrics-repetition path at the 0.286 baseline.

    SOW_LLM_SEGMENTATION_MODEL: Optional[str] = None
    # Optional override model for the segmentation LLM call. Defaults to
    # SOW_LLM_MODEL when None/empty. May be pointed at a stronger model
    # (e.g. gpt-4o) for accurate Chinese lyric structure segmentation
    # without changing the theme classifier's model.

    SOW_LLM_SEGMENTATION_TIMEOUT_SECONDS: float = 60.0
    # Per-request SDK-level HTTP timeout for the segmentation OpenAI client
    # (mirrors SOW_LLM_CLASSIFICATION_TIMEOUT_SECONDS). call_llm_with_retry's
    # budget is the overall wall-clock ceiling.

    SOW_LLM_STRUCTURED_LYRICS_TIMEOUT_SECONDS: float = 60.0
    # Per-request SDK-level HTTP timeout for the structured lyrics alignment
    # OpenAI client (mirrors SOW_LLM_SEGMENTATION_TIMEOUT_SECONDS).
    # call_llm_with_retry's budget is the overall wall-clock ceiling.

    SOW_LLM_STRUCTURED_LYRICS_MAX_ATTEMPTS: int = 2
    # Maximum LLM calls for structured lyrics alignment with diagnostic feedback.
    # 1 = single-shot (no retry). 2 = one retry if _validate_section_content_alignment
    # flags unrepairable misalignments. Each attempt is a full LLM call.

    SOW_LLM_SEGMENTATION_SANITY_CHECK: bool = False
    # Opt-in 2nd/3rd LLM call that presents the validated section list back
    # to the LLM for a yes/no sanity check. Default off. Enable only if the
    # measured IoU on the 3 fixtures is below target.

    SOW_LLM_SEGMENTATION_MAX_TOKENS: int = 2048
    # Maximum tokens for the segmentation LLM call. The whole-song LRC +
    # few-shot examples consume a large token budget; 2048 accommodates
    # ~100-line songs safely. Increase for very long LRCs.

    @field_validator("SOW_LLM_SEGMENTATION_MODEL", mode="before")
    @classmethod
    def _empty_str_to_none_segmentation(cls, v):
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("SOW_LLM_CLASSIFICATION_MODEL", mode="before")
    @classmethod
    def _empty_str_to_none_classification(cls, v):
        if isinstance(v, str) and not v.strip():
            return None
        return v

    SOW_STEP_HEARTBEAT_INTERVAL_SECONDS: float = 30.0
    # Default interval for step_timer heartbeats. A step logs a "still running"
    # line every this many seconds when it explicitly calls heartbeat(). Set to 0
    # to disable. Individual steps may override via the heartbeat_interval param.

    # Embedding Provider Configuration (OpenAI-compatible API)
    # Separate from SOW_LLM_* so chat and embedding can use different providers.
    SOW_EMBEDDING_API_KEY: str = ""
    SOW_EMBEDDING_BASE_URL: str = ""
    SOW_EMBEDDING_MODEL: str = "text-embedding-3-small"

    # Whisper runs on Modal (modal_apps/whisper_app.py), not in this container.
    SOW_MODAL_WHISPER_APP_NAME: str = "sow-whisper"
    SOW_MODAL_WHISPER_CLASS_NAME: str = "WhisperTranscriber"
    SOW_MODAL_WHISPER_MAX_ATTEMPTS: int = 2
    SOW_MODAL_WHISPER_RETRY_DELAY_SECONDS: float = 5.0
    SOW_MODAL_WHISPER_MAX_AUDIO_BYTES: int = 90_000_000
    SOW_MODAL_WHISPER_ALLOWED_MODELS: str = "tiny,base,small,medium,large-v3,large-v3-turbo,distil-large-v3"
    SOW_WHISPER_CACHE_VERSION: int = 2  # bump: local int8 -> Modal float16 changes outputs

    # Forced alignment runs on Modal (modal_apps/forced_aligner_app.py), not in this container.
    SOW_MODAL_FORCED_ALIGNER_APP_NAME: str = "sow-forced-aligner"
    SOW_MODAL_FORCED_ALIGNER_CLASS_NAME: str = "ForcedAligner"
    SOW_MODAL_FORCED_ALIGNER_MAX_ATTEMPTS: int = 2
    SOW_MODAL_FORCED_ALIGNER_RETRY_DELAY_SECONDS: float = 5.0
    SOW_MODAL_FORCED_ALIGNER_MAX_AUDIO_BYTES: int = 90_000_000

    # Long recordings are split into <=300s chunks (the Qwen3ForcedAligner
    # model limit) cut at silence, aligned separately, then concatenated.
    SOW_FORCED_ALIGN_MAX_CHUNK_SECONDS: float = 300.0
    SOW_FORCED_ALIGN_MAX_TOTAL_SECONDS: float = 900.0
    SOW_FORCED_ALIGN_CUT_SEARCH_SECONDS: float = 30.0

    # Stem separation runs on Modal (modal_apps/stem_separator_app.py), not in this
    # container. MVSEP is the secondary backend, used only when Modal fails.
    SOW_MODAL_STEM_APP_NAME: str = "sow-stems"
    SOW_MODAL_STEM_CLASS_NAME: str = "StemSeparator"
    SOW_MODAL_STEM_MAX_ATTEMPTS: int = 2
    SOW_MODAL_STEM_RETRY_DELAY_SECONDS: float = 5.0
    SOW_MODAL_STEM_MAX_AUDIO_BYTES: int = 100_000_000  # stage-2 input is a lossless vocals FLAC

    # Full analysis (allin1 + Demucs + madmom) runs on Modal
    # (modal_apps/analyzer_app.py), not in this container.
    SOW_MODAL_ANALYZER_APP_NAME: str = "sow-analyzer"
    SOW_MODAL_ANALYZER_CLASS_NAME: str = "SongAnalyzer"
    SOW_MODAL_ANALYZER_MAX_ATTEMPTS: int = 2
    SOW_MODAL_ANALYZER_RETRY_DELAY_SECONDS: float = 5.0
    SOW_MODAL_ANALYZER_MAX_AUDIO_BYTES: int = 150_000_000
    # Beat/downbeat grid detection runs on the light sow-downbeats Modal app
    # (modal_apps/downbeats_app.py: madmom-infer torch backend, no allin1), not in this
    # container and not on sow-analyzer.
    SOW_MODAL_DOWNBEATS_APP_NAME: str = "sow-downbeats"
    SOW_MODAL_DOWNBEATS_CLASS_NAME: str = "DownbeatDetector"
    SOW_MODAL_DOWNBEATS_MAX_ATTEMPTS: int = 2
    SOW_MODAL_DOWNBEATS_RETRY_DELAY_SECONDS: float = 5.0
    SOW_MODAL_DOWNBEATS_MAX_AUDIO_BYTES: int = 150_000_000
    SOW_ANALYSIS_CACHE_VERSION: int = 2  # bump: local allin1 CPU -> Modal GPU may shift BPM/beats/embedding values
    # Keeps ANALYZE jobs from all piling up client-side while Modal
    # max_containers=2 handles the GPU-side queue.
    SOW_ANALYZE_MAX_CONCURRENT: int = 2

    # DashScope Qwen3 ASR Configuration
    SOW_DASHSCOPE_API_KEY: str = ""
    SOW_DASHSCOPE_ASR_REGION: str = "intl"  # intl, cn, us
    SOW_DASHSCOPE_ASR_FLASH_MODEL: str = "qwen3-asr-flash"
    SOW_DASHSCOPE_ASR_FILETRANS_MODEL: str = "qwen3-asr-flash-filetrans"
    SOW_DASHSCOPE_ASR_CONTEXT_MAX_CHARS: int = 10000

    SOW_DASHSCOPE_ASR_TIMEOUT_SECONDS: int = 300
    SOW_DASHSCOPE_ASR_FILETRANS_TIMEOUT_SECONDS: int = 1800
    SOW_DASHSCOPE_ASR_MAX_CONCURRENT: int = 2
    SOW_DASHSCOPE_ASR_CACHE_VERSION: int = 1

    # Stem Separation Configuration
    # Both filenames are passed to the sow-stems Modal app (modal_apps/stem_separator_app.py)
    # as class parameters; they select the models the GPU container loads.
    SOW_VOCAL_SEPARATION_MODEL: str = "model_mel_band_roformer_ep_3005_sdr_11.4360.ckpt"
    SOW_DEREVERB_MODEL: str = "UVR-De-Echo-Normal.pth"
    # Caps concurrently *executing* stem-separation jobs. Each job uploads three
    # FLACs through the shared R2 client; unbounded fan-out exhausted its pool.
    # 4 matches sow-stems max_containers=4, so no Modal GPU throughput is lost.
    SOW_STEM_SEPARATION_MAX_CONCURRENT: int = 4

    # MVSEP Cloud API Configuration
    SOW_MVSEP_API_KEY: str = ""
    SOW_MVSEP_ENABLED: bool = True

    # Free-Tier Quota Waiting
    SOW_QUOTA_POLL_INTERVAL_SECONDS: int = 3600
    # How often the shared QuotaWaiter's poller checks whether free-tier API
    # quota has reset. Both MVSEP and DashScope. Lower values = faster detection
    # after UTC midnight at cost of more checks. Since wait() also self-checks
    # every 1s, this primarily controls how aggressively the poller
    # re-evaluates; it is an optimization, not a hard dependency.

    SOW_QUOTA_WAIT_QUIESCENT_LOG_INTERVAL_SECONDS: int = 1800
    # When every active job is blocked on a free-tier API quota reset (MVSEP or
    # Qwen3 ASR), back off QuotaWaiter and queue-state periodic logging to this
    # interval (default 30 min) instead of the normal 30s/60s cadence. The first
    # log on entering quiescence still fires immediately; subsequent identical
    # "still waiting" lines are suppressed until the interval elapses. Tunable so
    # operators can shorten during debugging.

    # Parent job wait timeout for child stem separation
    SOW_PARENT_STEM_WAIT_TIMEOUT_SECONDS: int = 7200
    # Wall-clock budget (seconds) a parent job (LRC, forced alignment)
    # waits for an auto-triggered child stem separation job to complete
    # before giving up. This budget is suspended (reset to zero) while the child
    # job is in the "waiting_for_mvsep_quota_reset" stage, so the parent does not
    # time out while MVSEP quota is legitimately exhausted for the day.

    # Stage 1 (Vocal Separation)
    SOW_MVSEP_STAGE1_SEP_TYPE: int = 48
    SOW_MVSEP_STAGE1_ADD_OPT1: int = 11
    SOW_MVSEP_STAGE1_ADD_OPT2: Optional[int] = None

    # Stage 2 (Reverb Removal) — None = skip Stage 2
    SOW_MVSEP_STAGE2_SEP_TYPE: Optional[int] = 22
    SOW_MVSEP_STAGE2_ADD_OPT1: Optional[int] = 0
    SOW_MVSEP_STAGE2_ADD_OPT2: Optional[int] = 1

    # Timeouts & limits
    SOW_MVSEP_HTTP_TIMEOUT: int = 60
    SOW_MVSEP_STAGE_TIMEOUT: int = 300
    SOW_MVSEP_STAGE2_TIMEOUT: int = 900  # Dedicated budget for Stage 2 + retries
    SOW_MVSEP_TOTAL_TIMEOUT: int = 1800  # Outer cap: Stage 1 + Stage 2 combined
    SOW_MVSEP_MAX_CONCURRENT: int = (
        1  # Max concurrent MVSEP API operations (MVSEP free-tier allows 1 pending job per token)
    )

    @field_validator(
        "SOW_MVSEP_STAGE1_ADD_OPT2",
        "SOW_MVSEP_STAGE2_SEP_TYPE",
        "SOW_MVSEP_STAGE2_ADD_OPT1",
        "SOW_MVSEP_STAGE2_ADD_OPT2",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, v):
        """Convert empty-string env vars to None for Optional[int] fields.

        pydantic-settings reads env vars as strings; an empty string (e.g.
        SOW_MVSEP_STAGE2_SEP_TYPE=) cannot be parsed as int. This validator
        converts "" / whitespace-only values to None before type coercion.
        """
        if isinstance(v, str) and not v.strip():
            return None
        return v

    # Queue Configuration
    SOW_QUEUE_START_DELAY_SECONDS: int = (
        30  # Delay before processing starts (window to cancel/clear jobs)
    )

    # YouTube Proxy Configuration
    SOW_YOUTUBE_PROXY: str = (
        ""  # HTTP/HTTPS/SOCKS proxy URL for YouTube transcript requests (e.g., "http://proxy:8080", "socks5://proxy:1080")
    )  # Port-range syntax rotates ports per request: "http://user:pass@host:10001-10010"
    # Number of retries on HTTP 429 when using rotating proxies. Matches the
    # youtube-transcript-api library default rotations per blocked request; each
    # retry exits through a different residential IP. Flows through
    # RotatingProxyConfig.retries_when_blocked → library Retry(total=N).
    SOW_YOUTUBE_PROXY_RETRIES: int = 10

    # YouTube Transcript Rate Limiting
    SOW_YOUTUBE_TRANSCRIPT_MAX_CONCURRENT: int = 1
    # Maximum concurrent YouTube transcript API calls (semaphore).
    # Default 1 (conservative — prevents IP-level rate limiting from YouTube).
    # Increase to 2-3 if using a rotating proxy with multiple IPs.
    # Set to 0 to disable the rate limiter entirely (not recommended).

    SOW_YOUTUBE_TRANSCRIPT_MIN_INTERVAL_SECONDS: float = 3.0
    # Minimum seconds between consecutive YouTube API calls (global throttle).
    # With max_concurrent=1, this caps throughput at 1/min_interval requests per second.
    # Default 3.0 = ~20 requests/minute. Lower to 2.0 for ~30 req/min if
    # using a rotating proxy with good IP diversity.
    # The actual sleep is this value plus up to 25% jitter (never less), so parallel
    # jobs do not wake together while the configured interval stays a hard floor.

    SOW_YOUTUBE_TRANSCRIPT_MAX_RETRIES: int = 3
    # Retry attempts per YouTube API call on HTTP 429 (rate limited).
    # Each retry uses exponential backoff with jitter.

    SOW_YOUTUBE_TRANSCRIPT_RETRY_BASE_DELAY: float = 5.0
    # Base delay in seconds for exponential backoff on 429 retries.
    # Actual delay: min(base * 2^attempt, 60) + jitter(0-25%).
    # With base=5: 5s, 10s, 20s (capped at 60s).

    SOW_YOUTUBE_TRANSCRIPT_CIRCUIT_BREAKER_THRESHOLD: int = 5
    # Number of consecutive 429 failures before the circuit breaker opens.
    # When open, all YouTube transcript fetches are skipped immediately
    # (jobs fall back to Whisper/Qwen3 ASR without hitting YouTube).

    SOW_YOUTUBE_TRANSCRIPT_CIRCUIT_BREAKER_COOLDOWN: int = 120
    # Seconds before the circuit breaker auto-recovers (closes).
    # During cooldown, YouTube transcript fetches are skipped.
    # After cooldown, the next fetch attempt is allowed (and resets the breaker if successful).

    @field_validator("SOW_YOUTUBE_TRANSCRIPT_MAX_CONCURRENT")
    @classmethod
    def _validate_youtube_transcript_concurrent(cls, v: int) -> int:
        """Ensure YouTube transcript concurrency is at least 0 (0 = disabled)."""
        if v < 0:
            raise ValueError(
                "SOW_YOUTUBE_TRANSCRIPT_MAX_CONCURRENT must be >= 0 (0 disables rate limiting)"
            )
        return v


settings = Settings()
