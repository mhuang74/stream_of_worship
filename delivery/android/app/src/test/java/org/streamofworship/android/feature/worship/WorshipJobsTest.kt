package org.streamofworship.android.feature.worship

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.streamofworship.android.core.model.RenderState
import org.streamofworship.android.core.model.SongsetSummary
import org.streamofworship.android.data.render.ArtifactSizes
import org.streamofworship.android.data.render.RenderFormConfig
import org.streamofworship.android.data.render.RenderJob
import org.streamofworship.android.data.render.RenderJobStatus
import org.streamofworship.android.data.render.RenderRepository

@OptIn(ExperimentalCoroutinesApi::class)
class WorshipJobsTest {
    @Test
    fun `poll targets include only rendering or known active jobs`() {
        val songsets =
            listOf(
                summary("rendering", RenderState.Rendering, latestRenderJobId = "job-running"),
                summary("queued", RenderState.Unrendered, latestRenderJobId = "job-queued"),
                summary("finished", RenderState.Fresh, latestRenderJobId = "job-done"),
                summary("stale", RenderState.Stale),
            )
        val jobs =
            mapOf(
                "queued" to job("job-queued", "queued", RenderJobStatus.Queued),
                "finished" to job("job-done", "finished", RenderJobStatus.Completed),
                "stale" to job("job-failed", "stale", RenderJobStatus.Failed),
            )

        assertEquals(
            mapOf("rendering" to "job-running", "queued" to "job-queued"),
            renderPollTargets(songsets, jobs),
        )
        assertEquals(emptyMap<String, String>(), renderPollTargets(emptyList(), jobs))
    }

    @Test
    fun `poll calls immediately then every two seconds and stops on a terminal status`() =
        runTest {
            val repository =
                FakeRenderJobRepository(
                    listOf(
                        job("job-1", "set-1", RenderJobStatus.Running),
                        job("job-1", "set-1", RenderJobStatus.Running),
                        job("job-1", "set-1", RenderJobStatus.Completed),
                    ),
                )
            val poller = RenderJobPoller(repository)
            var result: Boolean? = null
            val seen = mutableListOf<RenderJobStatus>()

            val loop =
                launch {
                    result =
                        poller.poll(targets = { mapOf("set-1" to "job-1") }) { _, job -> seen += job.status }
                }
            runCurrent()
            assertEquals(1, repository.calls)

            advanceTimeBy(1_999)
            runCurrent()
            assertEquals(1, repository.calls)

            advanceTimeBy(1)
            runCurrent()
            assertEquals(2, repository.calls)

            advanceTimeBy(2_000)
            runCurrent()
            assertEquals(3, repository.calls)

            advanceTimeBy(10_000)
            runCurrent()
            loop.join()

            assertEquals(3, repository.calls)
            assertEquals(true, result)
            assertEquals(
                listOf(RenderJobStatus.Running, RenderJobStatus.Running, RenderJobStatus.Completed),
                seen,
            )
        }

    @Test
    fun `poll returns false when nothing is left to poll`() =
        runTest {
            val repository = FakeRenderJobRepository(emptyList())

            val terminal = RenderJobPoller(repository).poll(targets = { emptyMap() }) { _, _ -> }

            assertFalse(terminal)
            assertEquals(0, repository.calls)
        }

    @Test
    fun `poll skips failed requests and rethrows cancellation`() =
        runTest {
            val failing =
                RenderJobPoller(
                    object : RenderRepository {
                        override suspend fun createRenderJob(
                            songsetId: String,
                            config: RenderFormConfig,
                        ): RenderJob = error("unused")

                        override suspend fun getRenderJob(id: String): RenderJob =
                            throw IllegalStateException("network down")

                        override suspend fun cancelRenderJob(id: String): RenderJob = error("unused")

                        override suspend fun getArtifactSizes(id: String): ArtifactSizes = error("unused")
                    },
                )
            var finished: Boolean? = null
            val loop = launch { finished = failing.poll(targets = { mapOf("set-1" to "job-1") }) { _, _ -> } }
            advanceTimeBy(5_000)
            runCurrent()

            // Failures are swallowed: the poll is still running instead of failing the coroutine.
            assertNull(finished)
            assertTrue(loop.isActive)
            loop.cancel()
            loop.join()
            assertTrue(loop.isCancelled)

            val cancelling =
                RenderJobPoller(
                    object : RenderRepository {
                        override suspend fun createRenderJob(
                            songsetId: String,
                            config: RenderFormConfig,
                        ): RenderJob = error("unused")

                        override suspend fun getRenderJob(id: String): RenderJob = throw CancellationException("cancelled")

                        override suspend fun cancelRenderJob(id: String): RenderJob = error("unused")

                        override suspend fun getArtifactSizes(id: String): ArtifactSizes = error("unused")
                    },
                )
            var cancelled = false
            try {
                cancelling.poll(targets = { mapOf("set-1" to "job-1") }) { _, _ -> }
            } catch (_: CancellationException) {
                cancelled = true
            }
            assertTrue(cancelled)
        }

    private fun summary(
        id: String,
        renderState: RenderState,
        latestRenderJobId: String? = null,
    ): SongsetSummary =
        SongsetSummary(
            id = id,
            name = "Set $id",
            createdAt = "2026-01-01T00:00:00.000Z",
            updatedAt = "2026-01-01T00:00:00.000Z",
            latestRenderJobId = latestRenderJobId,
            renderState = renderState,
        )

    private fun job(
        id: String,
        songsetId: String,
        status: RenderJobStatus,
    ): RenderJob = RenderJob(id = id, songsetId = songsetId, status = status)

    private class FakeRenderJobRepository(
        private val jobs: List<RenderJob>,
    ) : RenderRepository {
        var calls = 0

        override suspend fun createRenderJob(
            songsetId: String,
            config: RenderFormConfig,
        ): RenderJob = error("unused")

        override suspend fun getRenderJob(id: String): RenderJob {
            val job = jobs.getOrNull(calls) ?: jobs.last()
            calls += 1
            return job
        }

        override suspend fun cancelRenderJob(id: String): RenderJob = error("unused")

        override suspend fun getArtifactSizes(id: String): ArtifactSizes = error("unused")
    }
}
