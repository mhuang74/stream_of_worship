package org.streamofworship.android.feature.worship

import android.net.Uri
import org.streamofworship.android.core.model.RenderState
import org.streamofworship.android.core.model.SongsetSummary
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipDownload
import org.streamofworship.android.data.render.RenderJob
import org.streamofworship.android.data.render.RenderJobStatus

/** One catalog row: everything the row renders, with no Compose or Android dependencies. */
internal data class WorshipRow(
    val songsetId: String,
    val title: String,
    val songs: Int?,
    val durationMillis: Long?,
    val copyBytes: Long?,
    val copy: WorshipCopy?,
    val download: WorshipDownload?,
    val renderState: RenderState?,
    val job: RenderJob?,
    val latestRenderJobId: String?,
    val latestVideoJobId: String?,
    val online: Boolean,
    val activeSource: Boolean,
    val otherSourceActive: Boolean,
    val playingOnTv: Boolean,
)

internal enum class RowBadgeKind {
    OnDevice,
    PlayingOnTv,
    DownloadFailed,
    Downloading,
    Rendering,
    RenderFailed,
    OutOfDate,
    ReadyToDownload,
    NotRendered,
}

internal data class RowBadge(val kind: RowBadgeKind, val percent: Int? = null)

internal enum class RowActionKind {
    OpenConsole,
    Worship,
    Download,
    RetryDownload,
    Render,
    RetryRender,
    Downloading,
    Rendering,
}

internal data class RowAction(val kind: RowActionKind, val enabled: Boolean, val percent: Int? = null)

/**
 * Rows for the current [WorshipState]: ready copies for [WorshipFilter.OnDevice], server order for
 * [WorshipFilter.All]. Offline, `All` still lists every copy so a downloaded set never disappears.
 */
internal fun worshipRows(
    state: WorshipState,
    activeSongsetId: String? = state.source?.render?.songsetId,
    playingOnTvSongsetId: String? = null,
): List<WorshipRow> {
    val summaries = state.songsets.associateBy { it.id }
    val copies = state.copies.ready.associateBy { it.render.songsetId }
    val downloads = state.copies.pending.associateBy { it.render.songsetId }
    fun row(id: String, copy: WorshipCopy?, summary: SongsetSummary?): WorshipRow =
        WorshipRow(
            songsetId = id,
            title = summary?.name ?: copy?.render?.title.orEmpty(),
            songs = summary?.itemCount,
            durationMillis = summary?.durationSeconds?.let { (it * 1000).toLong() },
            copyBytes = copy?.let { it.videoBytes + it.chaptersBytes },
            copy = copy,
            download = downloads[id],
            renderState = summary?.renderState,
            job = state.jobs[id],
            latestRenderJobId = summary?.latestRenderJobId,
            latestVideoJobId = summary?.latestCompletedVideoRenderId
                ?: summary?.lastCompletedRenderJobId?.takeIf { summary.lastCompletedRenderHasVideo },
            online = state.online,
            activeSource = activeSongsetId == id,
            otherSourceActive = activeSongsetId != null && activeSongsetId != id,
            playingOnTv = playingOnTvSongsetId == id,
        )
    return when (state.filter) {
        WorshipFilter.OnDevice ->
            state.copies.ready.map { row(it.render.songsetId, it, summaries[it.render.songsetId]) }
        WorshipFilter.All -> {
            val listed =
                state.songsets.map { row(it.id, copies[it.id], it) }
            if (state.online) {
                listed
            } else {
                val known = listed.mapTo(mutableSetOf()) { it.songsetId }
                listed + state.copies.ready
                    .filter { it.render.songsetId !in known }
                    .map { row(it.render.songsetId, it, null) }
            }
        }
    }
}

internal fun rowBadges(row: WorshipRow): List<RowBadge> = buildList {
    if (row.copy != null) add(RowBadge(RowBadgeKind.OnDevice))
    if (row.copy != null && row.playingOnTv) add(RowBadge(RowBadgeKind.PlayingOnTv))
    if (row.download?.error != null) add(RowBadge(RowBadgeKind.DownloadFailed))
    if (row.download != null && row.download.error == null) {
        add(RowBadge(RowBadgeKind.Downloading, row.download.progress))
    }
    if (row.job?.isActive == true || row.renderState == RenderState.Rendering) {
        add(RowBadge(RowBadgeKind.Rendering, renderPercent(row.job)))
    }
    if (row.job?.status == RenderJobStatus.Failed || row.renderState == RenderState.Failed) {
        add(RowBadge(RowBadgeKind.RenderFailed))
    }
    if (row.renderState == RenderState.Stale) add(RowBadge(RowBadgeKind.OutOfDate))
    if (row.copy == null) {
        if (row.latestVideoJobId != null) add(RowBadge(RowBadgeKind.ReadyToDownload))
        else add(RowBadge(RowBadgeKind.NotRendered))
    }
}

internal fun rowPrimaryAction(row: WorshipRow): RowAction =
    when {
        row.activeSource -> RowAction(RowActionKind.OpenConsole, enabled = true)
        // Starting another set while one is loaded is a no-op in the ViewModel, so do not offer it.
        row.copy != null -> RowAction(RowActionKind.Worship, enabled = !row.otherSourceActive)
        row.download?.error != null -> RowAction(RowActionKind.RetryDownload, enabled = row.online)
        row.download != null -> RowAction(RowActionKind.Downloading, enabled = false, percent = row.download.progress)
        row.job?.isActive == true || row.renderState == RenderState.Rendering ->
            RowAction(RowActionKind.Rendering, enabled = false, percent = renderPercent(row.job))
        row.job?.status == RenderJobStatus.Failed || row.renderState == RenderState.Failed ->
            RowAction(RowActionKind.RetryRender, enabled = row.online)
        row.latestVideoJobId != null -> RowAction(RowActionKind.Download, enabled = row.online)
        else -> RowAction(RowActionKind.Render, enabled = row.online)
    }

/** A second action next to a downloaded or in-flight set; null when one action is enough. */
internal fun rowSecondaryAction(row: WorshipRow): RowAction? {
    if (row.copy == null) return null
    return when {
        row.download?.error != null -> RowAction(RowActionKind.RetryDownload, enabled = row.online)
        row.download != null -> RowAction(RowActionKind.Downloading, enabled = false, percent = row.download.progress)
        row.latestVideoJobId != null -> RowAction(RowActionKind.Download, enabled = row.online)
        else -> null
    }
}

internal fun renderPercent(job: RenderJob?): Int? {
    if (job == null) return null
    val elapsed = job.elapsedSeconds
    val estimated = job.estimatedTotalSeconds
    if (elapsed != null && estimated != null && estimated > 0) {
        return (elapsed / estimated * 100).toInt().coerceIn(0, 99)
    }
    val index = job.phaseIndex
    val total = job.totalPhases
    if (index != null && total != null && total > 0) {
        return (index.toDouble() / total * 100).toInt().coerceIn(0, 99)
    }
    return null
}

internal fun previewUrl(apiBaseUrl: String, songsetId: String): String =
    "${apiBaseUrl.trimEnd('/')}/songsets/${Uri.encode(songsetId)}"

/** A receiver status older than this can no longer claim the set is playing on the TV. */
internal const val ReceiverStatusFreshMillis = 3_000L

/**
 * The set to badge `Playing on TV`: only the active source, only while the TV is actually playing
 * and only within [freshWindowMillis] of the last accepted receiver status.
 */
internal fun freshPlayingSongset(
    sourceSongsetId: String?,
    transport: WorshipTransport,
    nowMillis: Long,
    freshWindowMillis: Long = ReceiverStatusFreshMillis,
): String? {
    if (sourceSongsetId == null) return null
    if (transport.output != PlaybackOutput.Tv) return null
    if (!transport.playing) return null
    if (transport.lastStatusAtMillis <= 0) return null
    val age = nowMillis - transport.lastStatusAtMillis
    return sourceSongsetId.takeIf { age in 0..freshWindowMillis }
}
