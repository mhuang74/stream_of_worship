"""Stem-separation queue gate: every job shares one R2Client.

Unbounded stem jobs previously exhausted that client's connection pool (three
sequential stem uploads each, up to SOW_R2_TRANSFER_MAX_CONCURRENCY threads per
file), which surfaced as TLS resets, truncated responses and endpoint connect
errors. This test pins the queue-level gate that bounds the fan-out.
"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sow_analysis.config import settings
from sow_analysis.models import Job, JobStatus, JobType, StemSeparationJobRequest
from sow_analysis.workers.queue import JobQueue


def _stem_job(job_id: str) -> Job:
    return Job(
        id=job_id,
        type=JobType.STEM_SEPARATION,
        status=JobStatus.PROCESSING,
        request=StemSeparationJobRequest(
            audio_url=f"s3://bucket/{job_id}/audio.mp3",
            content_hash=job_id,
        ),
    )


def test_semaphore_sized_from_settings(tmp_path: Path):
    queue = JobQueue(max_concurrent_analyze=1, cache_dir=tmp_path)

    assert queue._stem_separation_semaphore._value == settings.SOW_STEM_SEPARATION_MAX_CONCURRENT


@pytest.mark.asyncio
async def test_stem_jobs_never_exceed_configured_concurrency(tmp_path: Path):
    limit = settings.SOW_STEM_SEPARATION_MAX_CONCURRENT
    queue = JobQueue(max_concurrent_analyze=1, cache_dir=tmp_path)

    jobs = [_stem_job(f"job_stem_{i}") for i in range(limit + 2)]
    for job in jobs:
        queue._jobs[job.id] = job

    active = 0
    peak = 0
    release = asyncio.Event()

    async def fake_process(job: Job) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await release.wait()
        active -= 1
        job.status = JobStatus.COMPLETED

    with (
        patch.object(queue, "_process_stem_separation_job", side_effect=fake_process),
        patch.object(queue, "_cleanup_finished_job", new=AsyncMock()),
    ):
        tasks = [
            asyncio.create_task(queue._process_job_with_semaphore(job)) for job in jobs
        ]

        for _ in range(200):
            await asyncio.sleep(0.005)
            if active == limit:
                break
        assert active == limit

        # Extra stem jobs stay parked behind the gate instead of racing in.
        await asyncio.sleep(0.02)
        assert active == limit

        release.set()
        await asyncio.gather(*tasks)

    assert peak == limit
    assert all(job.status == JobStatus.COMPLETED for job in jobs)
