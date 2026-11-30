"""Claim Glue deliveries, revalidate inputs, and run the durable delivery spine.

Provider work lives in :mod:`glue_delivery`: Standard submits once and returns,
every later poll is driven by the durable ``next_poll_at`` schedule, and Fast
keeps the synchronous ElevenLabs path. This module owns ownership/heartbeat
checks, input revalidation, terminal failure semantics, and free staging.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import random
import shutil
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from sow_render_worker.db import (
    GLUE_TERMINAL_PHASES,
    GlueJob,
    claim_glue_job,
    claim_glue_job_for_poll,
    finish_glue_job,
    get_glue_job,
    heartbeat_glue_job,
    insert_glue_notification,
    read_songset_items_for_glue,
    refresh_glue_claim,
    set_glue_phase,
)
from sow_render_worker.glue_descriptor import build_boundary_descriptor, build_descriptor
from sow_render_worker.glue_detail import sanitize_detail
from sow_render_worker.glue_excerpts import (
    GlueAudioUnavailable,
    GlueExcerptTooShort,
    PreparedExcerpt,
    audio_unavailable_detail,
    canonical_steps_from_arrangement,
    prepare_excerpt,
)

logger = logging.getLogger(__name__)

GLUE_NOT_CONFIGURED = "GLUE_NOT_CONFIGURED"
GLUE_EXECUTION_DEADLINE = "GLUE_EXECUTION_DEADLINE"
GLUE_PROVIDER_UNKNOWN = "GLUE_PROVIDER_UNKNOWN"
GLUE_WORKER_FAILED = "GLUE_WORKER_FAILED"
GLUE_INPUTS_CHANGED = "GLUE_INPUTS_CHANGED"
GLUE_EXCERPT_TOO_SHORT = "GLUE_EXCERPT_TOO_SHORT"
GLUE_AUDIO_UNAVAILABLE = "GLUE_AUDIO_UNAVAILABLE"
GLUE_JUNCTION_AUDIO_UNAVAILABLE = "GLUE_JUNCTION_AUDIO_UNAVAILABLE"
# The incoming song has no {prefix}/stems/instrumental.flac. Terminal and free:
# no provider is contacted, so nothing is spent. Remedy is `sow-admin audio
# stems backfill`, not a retry.
GLUE_STEM_UNAVAILABLE = "GLUE_STEM_UNAVAILABLE"

# Fast internal provider request budgets. They are bounded API calls, never a
# promise about GPU latency.
UPLOAD_STAGE_MS = 20_000
COMPOSE_REQUEST_MS = 90_000
RESPONSE_PERSISTENCE_MS = 20_000
OUTCOME_RESERVE_MS = 10_000
COMPOSE_DEADLINE_RESERVE_MS = COMPOSE_REQUEST_MS + RESPONSE_PERSISTENCE_MS + OUTCOME_RESERVE_MS

# Free infrastructure retries: initial attempt + one per entry, full jitter.
FREE_RETRY_DELAY_CAPS_SECONDS = (1.0, 2.0, 4.0)

# Module-level indirections so tests can patch them without touching stdlib.
_sleep = time.sleep

_LOG_FIELD_ALLOWLIST = (
    "jobId",
    "userId",
    "songsetId",
    "fromItemId",
    "toItemId",
    "takeId",
    "attemptId",
    "attempt",
    "descriptorKey",
    "phase",
    "providerStatus",
    "providerDetail",
    "cacheHit",
    "retryCount",
    "retryKind",
    "durationMs",
    "errorCode",
    "mode",
    "operation",
    "delayMs",
    "remainingMs",
    "status",
    "reason",
    "provider",
    "searchSource",
    "model_load_seconds",
    "sampling_seconds",
    "processing_seconds",
    "queue_seconds",
    "dispatch_to_processing_seconds",
    "submissionId",
    "model",
    "overlap",
    "count",
    "due",
    "repaired",
    "sent",
    "failed",
)


class GlueConfigurationError(RuntimeError):
    """Worker configuration needed for a Glue stage is absent."""

    code = GLUE_NOT_CONFIGURED

    def __init__(self, message: str = "Glue provider is not configured") -> None:
        super().__init__(message)


@dataclass
class GlueJobError(Exception):
    """Typed Glue failure carrying the stable client code and retry class."""

    code: str
    retry_kind: str
    detail: str | None = None

    def __init__(self, code: str, retry_kind: str, detail: str | None = None) -> None:
        super().__init__(code, retry_kind, detail)
        self.code = code
        self.retry_kind = retry_kind
        self.detail = detail

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code} ({self.retry_kind})"


class _ClaimLost(Exception):
    """The claimed delivery no longer owns the job."""


class _StaleJunction(Exception):
    """Saved inputs no longer produce the persisted descriptor."""


# ---------------------------------------------------------------------------
# Structured logging
# ---------------------------------------------------------------------------


def _log_event(event: str, *, level: str = "info", **fields: Any) -> None:
    """Emit one structured JSON line for a stable Glue event name."""
    payload: dict[str, Any] = {"event": event}
    for key, value in fields.items():
        if value is None:
            continue
        if key in _LOG_FIELD_ALLOWLIST or key in ("errorType", "errorCode"):
            payload[key] = value
    logger.log(
        getattr(logging, level.upper(), logging.INFO),
        json.dumps(payload, default=str, ensure_ascii=False, sort_keys=True),
    )


def _job_logger(job_id: str, user_id: int) -> Callable[..., None]:
    def log_event(event: str, *, level: str = "info", **fields: Any) -> None:
        _log_event(event, level=level, jobId=job_id, userId=user_id, **fields)

    return log_event


# ---------------------------------------------------------------------------
# Deadline and free retries
# ---------------------------------------------------------------------------


def _remaining_ms(lambda_context: Any) -> Optional[int]:
    """Remaining Lambda budget in ms, or None for local runs."""
    if lambda_context is None:
        return None
    getter = getattr(lambda_context, "get_remaining_time_in_millis", None)
    if not callable(getter):
        return None
    try:
        return int(getter())
    except Exception:  # pragma: no cover - defensive around test doubles
        return None


def require_deadline(
    lambda_context: Any, stage: str, *, pending_uploads: int = 1
) -> Optional[int]:
    """Leave enough time for one bounded Fast provider call and its outcome."""
    reserve = COMPOSE_DEADLINE_RESERVE_MS
    if stage == "upload":
        reserve += pending_uploads * UPLOAD_STAGE_MS
    elif stage != "compose":
        raise ValueError(f"Unknown Glue provider stage: {stage!r}")
    remaining = _remaining_ms(lambda_context)
    if remaining is None:
        return None
    if remaining < reserve:
        raise GlueJobError(
            GLUE_EXECUTION_DEADLINE,
            "free",
            f"Execution budget exhausted before {stage}",
        )
    return remaining


def _free_retry(
    operation: Callable[[], Any],
    *,
    label: str,
    log: Callable[..., None],
) -> Any:
    """Run an infrastructure operation with initial + 3 full-jitter retries.

    Never wrap a provider request with this: an ambiguous paid request must not
    be repeated automatically.
    """
    attempt = 0
    while True:
        try:
            return operation()
        except (GlueExcerptTooShort, GlueConfigurationError, GlueJobError):
            raise
        except Exception as exc:
            if attempt >= len(FREE_RETRY_DELAY_CAPS_SECONDS):
                raise
            delay_cap = FREE_RETRY_DELAY_CAPS_SECONDS[attempt]
            delay = random.uniform(0, delay_cap)
            attempt += 1
            log(
                "glue.retry",
                level="warning",
                operation=label,
                retryCount=attempt,
                delayMs=round(delay * 1000, 3),
                errorType=type(exc).__name__,
            )
            _sleep(delay)


@contextlib.contextmanager
def _atomic(conn: Any) -> Iterator[None]:
    """Toggle autocommit for one transaction, mirroring db.py's idiom."""
    original_autocommit = conn.autocommit
    try:
        conn.autocommit = False
        yield
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = original_autocommit


def _release_unconsumed_reservation(conn: Any, job: GlueJob) -> bool:
    """Release a still-reserved attempt; no-op once consumed/released.

    The guard is ``state = 'reserved'`` so a consumed quota slot can never be
    refunded. This runs for every terminal failure, regardless of whether a
    provider was contacted: quota is only ever consumed on a ready take.
    """
    now = datetime.now(timezone.utc)
    released = False
    with (_atomic(conn) if conn.autocommit else contextlib.nullcontext()):
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE glue_paid_attempts SET state = %s, released_at = %s "
                "WHERE glue_job_id = %s AND user_id = %s AND state = %s",
                ("released", now, job.id, job.user_id, "reserved"),
            )
            released = bool(cur.rowcount)
            cur.execute(
                "UPDATE glue_jobs SET paid_reservation_state = %s, updated_at = %s "
                "WHERE id = %s AND user_id = %s AND paid_reservation_state = %s",
                ("released", now, job.id, job.user_id, "reserved"),
            )
            released = bool(cur.rowcount) or released
    return released


# ---------------------------------------------------------------------------
# Terminal transitions
# ---------------------------------------------------------------------------


def _finish_terminal(
    conn: Any,
    job: GlueJob,
    *,
    phase: str,
    code: Optional[str],
    retry_kind: Optional[str],
    detail: Optional[str],
    release: bool,
    log: Callable[..., None],
    event: str,
) -> None:
    """Finish a job once: terminal phase, cleared schedule, reserved release."""
    with contextlib.suppress(Exception):
        current = get_glue_job(conn, job.id, job.user_id)
        if current is not None and current.phase in GLUE_TERMINAL_PHASES:
            log(
                event,
                level="warning",
                phase=current.phase,
                errorCode=current.error_code,
                status="already-terminal",
                retryKind=retry_kind,
            )
            return
    safe_detail = sanitize_detail(detail, fallback=code or "Glue job stopped")
    guards: dict[str, Any] = {}
    if job.heartbeat_at is not None:
        guards["expected_heartbeat"] = job.heartbeat_at
    try:
        with _atomic(conn):
            finished = finish_glue_job(
                conn, job.id, job.user_id, phase=phase, error_code=code,
                error_detail=safe_detail, retry_kind=retry_kind, **guards,
            )
            if finished is None:
                return
            # Every terminal failure releases only attempts still reserved.
            _release_unconsumed_reservation(conn, job)
            if phase == "failed":
                insert_glue_notification(
                    conn,
                    job_id=job.id,
                    user_id=job.user_id,
                    songset_id=job.songset_id,
                    kind="failed",
                )
    except Exception:
        logger.exception("Failed to finish Glue job")
        raise
    log(
        event,
        level="warning" if phase != "ready" else "info",
        phase=phase,
        errorCode=code,
        status="finished",
        retryKind=retry_kind,
        providerDetail=safe_detail,
    )


def _handle_failure(
    conn: Any,
    job: GlueJob,
    exc: BaseException,
    *,
    contacted: bool = False,
    log: Callable[..., None],
) -> None:
    """Map a worker exception to the terminal failure vocabulary."""
    if isinstance(exc, GlueConfigurationError):
        _finish_terminal(
            conn, job, phase="failed", code=GLUE_NOT_CONFIGURED,
            retry_kind="free", detail=str(exc), release=True, log=log,
            event="glue.job.failed",
        )
        return
    retry_kind = "paid" if contacted else "free"
    if isinstance(exc, GlueJobError):
        _finish_terminal(
            conn, job, phase="failed", code=exc.code, retry_kind=exc.retry_kind,
            detail=exc.detail, release=True, log=log, event="glue.job.failed",
        )
        return
    if isinstance(exc, GlueExcerptTooShort):
        _finish_terminal(
            conn, job, phase="failed", code=GLUE_EXCERPT_TOO_SHORT, retry_kind="none",
            detail=str(exc), release=True, log=log, event="glue.job.failed",
        )
        return
    if isinstance(exc, GlueAudioUnavailable):
        _finish_terminal(
            conn, job, phase="failed", code=GLUE_AUDIO_UNAVAILABLE,
            retry_kind=retry_kind, detail=audio_unavailable_detail(exc),
            release=True, log=log, event="glue.job.failed",
        )
        return
    logger.exception(
        "Unexpected Glue worker failure",
        extra={"jobId": job.id, "userId": job.user_id, "phase": job.phase},
    )
    _finish_terminal(
        conn, job, phase="failed", code=GLUE_WORKER_FAILED, retry_kind=retry_kind,
        detail=type(exc).__name__, release=True, log=log, event="glue.job.failed",
    )


def _heartbeat(conn: Any, job: GlueJob, log: Callable[..., None], *, stage: str) -> None:
    """Renew live ownership after a stage boundary."""
    try:
        if job.heartbeat_at is None:
            _free_retry(
                lambda: heartbeat_glue_job(conn, job.id, job.user_id),
                label=f"heartbeat_{stage}", log=log,
            )
            return
        if not _free_retry(lambda: refresh_glue_claim(conn, job), label=f"heartbeat_{stage}", log=log):
            raise _ClaimLost
    except _ClaimLost:
        raise
    except Exception:
        logger.exception("Failed to heartbeat Glue job")
        log("glue.heartbeat.failed", level="warning", phase=stage)
        raise


# ---------------------------------------------------------------------------
# Input revalidation (descriptor equality + current adjacency/boundary item)
# ---------------------------------------------------------------------------


def _timestamps_match(expected: Optional[datetime], actual: Any) -> bool:
    if expected is None:
        return True
    if not isinstance(actual, datetime):
        return False
    left = expected.replace(tzinfo=timezone.utc) if expected.tzinfo is None else expected
    right = actual.replace(tzinfo=timezone.utc) if actual.tzinfo is None else actual
    return left == right


def _descriptor_beats(job: GlueJob) -> int:
    try:
        payload = json.loads(job.descriptor_json)
    except (TypeError, ValueError) as exc:
        raise _StaleJunction("The stored descriptor is not valid JSON") from exc
    beats = payload.get("beats") if isinstance(payload, dict) else None
    if isinstance(beats, bool) or not isinstance(beats, int) or beats <= 0:
        raise _StaleJunction("The stored descriptor has no Glue length")
    return beats


@dataclass(frozen=True)
class _JunctionInputs:
    from_item: dict[str, Any]
    to_item: dict[str, Any]
    from_steps: list[list[float]] | None
    to_steps: list[list[float]] | None
    descriptor: dict[str, Any]
    canonical_json: str
    descriptor_key: str


def _rebuild_boundary(items: list[dict[str, Any]], job: GlueJob) -> _JunctionInputs:
    visible = [item for item in items if item.get("deleted_at") is None]
    if not visible:
        raise _StaleJunction("The Songset no longer has a boundary")
    item = visible[0] if job.target == "intro" else visible[-1]
    # Identity is the current boundary item only; the generation guard does not
    # consult selection revision, enabled flag, beats setting, or timestamps.
    if (
        item["id"] != job.from_item_id
        or not item.get("recording_hash_prefix")
        or not item.get("recording_content_hash")
    ):
        raise _StaleJunction("The saved Songset boundary changed")
    try:
        steps = canonical_steps_from_arrangement(
            item.get("arrangement_steps"),
            item.get("sections"),
            item.get("beats"),
            item.get("duration_seconds"),
        )
        tempo = item.get("tempo_bpm")
        if not isinstance(tempo, (int, float)) or isinstance(tempo, bool) or tempo <= 0:
            raise ValueError("Boundary BPM is unavailable")
        descriptor, canonical, key = build_boundary_descriptor(
            target=job.target,
            beats=_descriptor_beats(job),
            tempo_bpm=tempo,
            recording={"contentHash": item["recording_content_hash"], "steps": steps},
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise _StaleJunction("The boundary arrangement or tempo changed") from exc
    return _JunctionInputs(item, item, steps, steps, descriptor, canonical, key)


def _rebuild_junction(items: list[dict[str, Any]], job: GlueJob) -> _JunctionInputs:
    """Recompute the descriptor from fresh item facts; raise when stale."""
    if getattr(job, "target", "junction") != "junction":
        return _rebuild_boundary(items, job)
    positions = {row["id"]: index for index, row in enumerate(items)}
    from_index = positions.get(job.from_item_id)
    to_index = positions.get(job.to_item_id)
    if from_index is None or to_index is None:
        raise _StaleJunction("Junction items are no longer in the Songset")
    if to_index != from_index + 1:
        raise _StaleJunction("Junction items are no longer adjacent")
    from_item = items[from_index]
    to_item = items[to_index]
    for item in (from_item, to_item):
        if item.get("deleted_at") is not None:
            raise _StaleJunction("Recording was deleted")
        if not item.get("recording_hash_prefix") or not item.get("recording_content_hash"):
            raise _StaleJunction("Recording is unavailable")

    tempo = to_item.get("tempo_bpm")
    if not isinstance(tempo, (int, float)) or isinstance(tempo, bool) or tempo <= 0:
        raise _StaleJunction("Incoming tempo analysis is unavailable")
    try:
        from_steps = canonical_steps_from_arrangement(
            from_item.get("arrangement_steps"),
            from_item.get("sections"),
            from_item.get("beats"),
            from_item.get("duration_seconds"),
        )
        to_steps = canonical_steps_from_arrangement(
            to_item.get("arrangement_steps"),
            to_item.get("sections"),
            to_item.get("beats"),
            to_item.get("duration_seconds"),
        )
        descriptor, canonical, key = build_descriptor(
            beats=_descriptor_beats(job),
            to_tempo_bpm=float(tempo),
            from_side={
                "contentHash": from_item["recording_content_hash"],
                "steps": from_steps,
            },
            to_side={"contentHash": to_item["recording_content_hash"], "steps": to_steps},
        )
    except (ValueError, TypeError) as exc:
        raise _StaleJunction("Saved arrangement or tempo analysis is stale") from exc
    return _JunctionInputs(
        from_item=from_item,
        to_item=to_item,
        from_steps=from_steps,
        to_steps=to_steps,
        descriptor=descriptor,
        canonical_json=canonical,
        descriptor_key=key,
    )


def current_inputs(conn: Any, job: GlueJob) -> _JunctionInputs:
    """Revalidate the job's descriptor against current item facts."""
    items = read_songset_items_for_glue(conn, job.songset_id)
    inputs = _rebuild_junction(items, job)
    if (
        inputs.descriptor_key != job.descriptor_key
        or inputs.canonical_json != job.descriptor_json
    ):
        raise _StaleJunction("Descriptor changed")
    return inputs


# ---------------------------------------------------------------------------
# Provider seam (Fast / legacy-free staging)
# ---------------------------------------------------------------------------


def _load_provider_stage(*, lambda_context: Any = None) -> Callable[..., None]:
    """Lazily build the production ElevenLabs stage (Fast only)."""
    try:
        from sow_render_worker.glue_provider import create_provider_stage
    except (ImportError, AttributeError) as exc:
        raise GlueConfigurationError(
            "Glue provider stage is not available in this worker build"
        ) from exc
    try:
        return create_provider_stage(lambda_context=lambda_context)
    except ValueError:
        raise GlueConfigurationError("Glue storage is not configured") from None


def _provider_key_present() -> bool:
    return bool(os.environ.get("SOW_ELEVENLABS_API_KEY"))


def _resolve_provider_stage(
    provider_stage: Optional[Callable[..., None]],
    *,
    lambda_context: Any = None,
) -> Callable[..., None]:
    """Injected fake, else the production stage plus a configured key."""
    if provider_stage is not None:
        return provider_stage
    if not _provider_key_present():
        raise GlueConfigurationError("SOW_ELEVENLABS_API_KEY is not configured")
    return _load_provider_stage(lambda_context=lambda_context)


def _load_staging_stage() -> Callable[..., None]:
    """Lazily import the free staging stage."""
    from sow_render_worker.glue_staging import finalize_staging

    return finalize_staging


def _make_work_dir(job: GlueJob) -> Path:
    return Path(tempfile.mkdtemp(prefix=f"sow-glue-{job.id[:8]}-"))


def _has_durable_provider_success(job: GlueJob) -> bool:
    return bool(job.raw_response_r2_key and job.raw_response_sha256 and job.raw_response_bytes)


def reference_sides(job: GlueJob) -> tuple[str, ...]:
    target = getattr(job, "target", "junction")
    if target == "intro":
        return ("B",)
    if target == "outro":
        return ("A",)
    return ("A", "B")


def _prepare_side(
    conn: Any,
    job: GlueJob,
    inputs: _JunctionInputs,
    *,
    side: str,
    asset_fetcher: Any,
    work_dir: Path,
    log: Callable[..., None],
    **options: Any,
) -> PreparedExcerpt:
    item = inputs.from_item if side == "A" else inputs.to_item
    steps = inputs.from_steps if side == "A" else inputs.to_steps
    return _free_retry(
        lambda: prepare_excerpt(
            conn=conn,
            user_id=job.user_id,
            side=side,
            recording_hash_prefix=item["recording_hash_prefix"],
            content_hash=item["recording_content_hash"],
            steps=steps,
            asset_fetcher=asset_fetcher,
            work_dir=work_dir,
            **options,
        ),
        label=f"prepare_excerpt_{side}",
        log=log,
    )


def finish_stale(
    conn: Any, job: GlueJob, log: Callable[..., None], *, reason: str
) -> None:
    """A stale input is a free terminal failure with a failed notice, never ready."""
    _finish_terminal(
        conn,
        job,
        phase="failed",
        code=GLUE_INPUTS_CHANGED,
        retry_kind="free",
        detail=reason,
        release=True,
        log=log,
        event="glue.job.stale",
    )


# Backwards-compatible private alias used by staging and existing tests.
_finish_stale = finish_stale


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def execute_glue_job(
    job_id: str,
    user_id: int,
    conn: Any,
    lambda_context: Any = None,
    mode: str = "generate",
    provider_stage: Optional[Callable[..., None]] = None,
    asset_fetcher: Any = None,
) -> None:
    """Run one durable Glue delivery: ``generate``, ``poll``, or ``staging``."""
    if mode not in ("generate", "poll", "staging"):
        raise ValueError(f"Unknown Glue job mode: {mode!r}")

    from sow_render_worker import glue_delivery

    log = _job_logger(job_id, user_id)
    log("glue.job.invoked", mode=mode, remainingMs=_remaining_ms(lambda_context))

    def claim():
        if mode == "poll":
            return claim_glue_job_for_poll(conn, job_id, user_id)
        return claim_glue_job(conn, job_id, user_id)

    job, claimed_now = _free_retry(claim, label="claim", log=log)
    if job is None:
        log("glue.job.missing", level="warning", status="unknown-job")
        return
    if job.phase in GLUE_TERMINAL_PHASES:
        log("glue.job.redelivered", phase=job.phase, status="terminal")
        return
    if not claimed_now:
        log("glue.job.redelivered", phase=job.phase, status="in-progress")
        return

    route = job.provider_context_json or {}
    try:
        if mode == "poll":
            glue_delivery.poll(conn, job, log, lambda_context=lambda_context,
                               asset_fetcher=asset_fetcher)
            return
        if mode == "staging" or _has_durable_provider_success(job):
            glue_delivery.staging(conn, job, log, lambda_context=lambda_context,
                                  asset_fetcher=asset_fetcher)
            return
        if route.get("v") == 4:
            # A crash after submission intent: poll/salvage, never resubmit.
            glue_delivery.poll(conn, job, log, lambda_context=lambda_context,
                               asset_fetcher=asset_fetcher)
            return
        if route.get("provider") == "cascade" and route.get("version") in (2, 3):
            glue_delivery.salvage_legacy(conn, job, log, lambda_context=lambda_context,
                                         asset_fetcher=asset_fetcher)
            return
        if (job.mode or "standard") == "fast":
            glue_delivery.generate_fast(conn, job, log, lambda_context=lambda_context,
                                        provider_stage=provider_stage,
                                        asset_fetcher=asset_fetcher)
            return
        glue_delivery.generate_standard(conn, job, log, lambda_context=lambda_context,
                                        asset_fetcher=asset_fetcher)
    except (glue_delivery.OwnershipLost, _ClaimLost):
        log("glue.job.ownership_lost", phase=job.phase)
    except GlueJobError as exc:
        _handle_failure(conn, job, exc, contacted=job.provider_contacted, log=log)
    except Exception as exc:
        _handle_failure(conn, job, exc, contacted=job.provider_contacted, log=log)
