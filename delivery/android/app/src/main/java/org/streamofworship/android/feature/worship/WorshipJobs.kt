package org.streamofworship.android.feature.worship

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import org.streamofworship.android.core.model.RenderState
import org.streamofworship.android.core.model.SongsetSummary
import org.streamofworship.android.data.render.RenderJob
import org.streamofworship.android.data.render.RenderRepository

internal const val RenderPollIntervalMillis = 2_000L

/**
 * `songsetId -> jobId` for every set whose render may still change: a queued or running known job
 * first, otherwise a set the server reports as rendering with a known latest job.
 */
internal fun renderPollTargets(
    songsets: List<SongsetSummary>,
    jobs: Map<String, RenderJob>,
): Map<String, String> =
    songsets
        .mapNotNull { summary ->
            val known = jobs[summary.id]
            val jobId =
                when {
                    known?.isActive == true -> known.id
                    summary.renderState == RenderState.Rendering -> summary.latestRenderJobId
                    else -> null
                }
            jobId?.let { summary.id to it }
        }
        .distinctBy { it.second }
        .toMap()

internal class RenderJobPoller(
    private val repository: RenderRepository,
    private val intervalMillis: Long = RenderPollIntervalMillis,
) {
    /**
     * Polls [targets] until it yields nothing or any polled job reaches a terminal status.
     *
     * @return true when a terminal status was observed, false when nothing was left to poll.
     */
    suspend fun poll(
        targets: () -> Map<String, String>,
        onJob: (songsetId: String, job: RenderJob) -> Unit,
    ): Boolean {
        while (true) {
            val batch = targets()
            if (batch.isEmpty()) return false
            var terminal = false
            batch.forEach { (songsetId, jobId) ->
                val job =
                    try {
                        repository.getRenderJob(jobId)
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (_: Exception) {
                        null
                    }
                if (job != null) {
                    onJob(songsetId, job)
                    if (!job.isActive) terminal = true
                }
            }
            if (terminal) return true
            delay(intervalMillis)
        }
    }
}
