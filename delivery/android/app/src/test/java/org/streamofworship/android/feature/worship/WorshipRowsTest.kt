package org.streamofworship.android.feature.worship

import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.model.RenderState
import org.streamofworship.android.core.model.SongsetSummary
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipCopyIndex
import org.streamofworship.android.data.offline.WorshipDownload
import org.streamofworship.android.data.offline.WorshipRender
import org.streamofworship.android.data.render.RenderJob
import org.streamofworship.android.data.render.RenderJobStatus
import org.streamofworship.android.data.render.renderPercent

/** [Uri.encode] inside [previewUrl] needs the Android runtime, hence Robolectric for the whole class. */
@RunWith(AndroidJUnit4::class)
class WorshipRowsTest {
    @Test
    fun `default filter is on device and lists a ready copy offline`() {
        val state =
            WorshipState(
                online = false,
                copies = WorshipCopyIndex(ready = listOf(copy("set-1"))),
            )

        assertEquals(WorshipFilter.OnDevice, state.filter)
        val rows = worshipRows(state)

        assertEquals(listOf("set-1"), rows.map { it.songsetId })
        assertEquals("Set set-1", rows.single().title)
        assertEquals(listOf(RowBadgeKind.OnDevice), rowBadges(rows.single()).map { it.kind })
        assertEquals(RowActionKind.Worship, rowPrimaryAction(rows.single()).kind)
        assertNull(rowSecondaryAction(rows.single()))
    }

    @Test
    fun `all sets includes unrendered summaries and renders them`() {
        val online =
            WorshipState(
                online = true,
                filter = WorshipFilter.All,
                songsets = listOf(summary("set-1", RenderState.Unrendered), summary("set-2", RenderState.Stale)),
            )
        val offline = online.copy(online = false)

        assertEquals(
            listOf(RowActionKind.Render, RowActionKind.Render),
            worshipRows(online).map { rowPrimaryAction(it).kind },
        )
        assertTrue(worshipRows(online).all { rowPrimaryAction(it).enabled })
        assertTrue(worshipRows(offline).none { rowPrimaryAction(it).enabled })
        assertEquals(
            RowActionKind.RetryRender,
            rowPrimaryAction(worshipRows(online.copy(songsets = listOf(summary("set-3", RenderState.Failed)))).single()).kind,
        )
    }

    @Test
    fun `offline all sets still lists a downloaded copy the server page omits`() {
        val state =
            WorshipState(
                online = false,
                filter = WorshipFilter.All,
                songsets = listOf(summary("set-2", RenderState.Unrendered)),
                copies = WorshipCopyIndex(ready = listOf(copy("set-1"))),
            )

        val rows = worshipRows(state)

        assertEquals(listOf("set-2", "set-1"), rows.map { it.songsetId })
        assertEquals(RowActionKind.Worship, rowPrimaryAction(rows.last()).kind)
    }

    @Test
    fun `an audio-only completion never offers a video download`() {
        val audioOnly =
            summary(
                "set-1",
                RenderState.Fresh,
                lastCompletedRenderJobId = "audio-job",
                lastCompletedRenderHasVideo = false,
            ).copy(latestRenderJobId = "audio-job")
        // A newer video render already exists; the latest job id belongs to a failed attempt.
        val failedWithVideo =
            summary("set-2", RenderState.Fresh, latestCompletedVideoRenderId = "video-job")
                .copy(latestRenderJobId = "failed-job")

        val audioRow = worshipRows(WorshipState(filter = WorshipFilter.All, songsets = listOf(audioOnly))).single()
        val videoRow = worshipRows(WorshipState(filter = WorshipFilter.All, songsets = listOf(failedWithVideo))).single()

        assertNull(audioRow.latestVideoJobId)
        assertEquals(RowActionKind.Render, rowPrimaryAction(audioRow).kind)
        assertEquals("video-job", videoRow.latestVideoJobId)
        assertEquals(RowActionKind.Download, rowPrimaryAction(videoRow).kind)
        assertNull(rowSecondaryAction(videoRow))
    }

    @Test
    fun `copy rows open the console for the active source and worship otherwise`() {
        val state =
            WorshipState(
                online = true,
                copies = WorshipCopyIndex(ready = listOf(copy("set-1"), copy("set-2"))),
            )

        val inactive = worshipRows(state)
        val active = worshipRows(state, activeSongsetId = "set-1")

        assertEquals(RowActionKind.Worship, rowPrimaryAction(inactive.first()).kind)
        assertEquals(RowActionKind.OpenConsole, rowPrimaryAction(active.first()).kind)
        assertEquals(RowActionKind.Worship, rowPrimaryAction(active.last()).kind)
        assertTrue(rowBadges(inactive.first()).none { it.kind == RowBadgeKind.PlayingOnTv })
        // Another loaded set no longer blocks the tap: the catalog asks to End current set first.
        assertTrue(rowPrimaryAction(active.last()).enabled)
        assertTrue(rowPrimaryAction(inactive.last()).enabled)
        assertTrue(rowPrimaryAction(active.first()).enabled)
        assertTrue(
            rowBadges(worshipRows(state, activeSongsetId = "set-1", playingOnTvSongsetId = "set-1").first())
                .any { it.kind == RowBadgeKind.PlayingOnTv },
        )
    }

    @Test
    fun `fresh playing songset needs a recent accepted tv status`() {
        val now = 100_000L
        val playing = WorshipTransport(output = PlaybackOutput.Tv, playing = true, lastStatusAtMillis = now - 1_000)

        assertEquals("set-1", freshPlayingSongset("set-1", playing, now))
        assertNull(freshPlayingSongset("set-1", playing.copy(playing = false), now))
        assertNull(freshPlayingSongset("set-1", playing.copy(lastStatusAtMillis = now - 3_001), now))
        assertNull(freshPlayingSongset("set-1", playing.copy(output = PlaybackOutput.Reconnecting), now))
        assertNull(freshPlayingSongset("set-1", playing.copy(output = PlaybackOutput.HandBack), now))
        assertNull(freshPlayingSongset("set-1", playing.copy(output = PlaybackOutput.Phone), now))
        assertNull(freshPlayingSongset("set-1", playing.copy(lastStatusAtMillis = 0L), now))
        assertNull(freshPlayingSongset(null, playing, now))
        assertEquals("set-1", freshPlayingSongset("set-1", playing.copy(lastStatusAtMillis = now), now))
    }

    @Test
    fun `badges follow copy download render and freshness precedence`() {
        val copyState =
            WorshipState(online = true, copies = WorshipCopyIndex(ready = listOf(copy("set-1"))))
        val downloading =
            copyState.copy(
                copies =
                    copyState.copies.copy(
                        pending = listOf(WorshipDownload(WorshipRender("set-1", "Set set-1", "job-1"), "k", progress = 42)),
                    ),
            )
        val failed =
            copyState.copy(
                copies =
                    copyState.copies.copy(
                        pending = listOf(WorshipDownload(WorshipRender("set-1", "Set set-1", "job-1"), "k", error = "no")),
                    ),
            )

        assertEquals(
            listOf(RowBadgeKind.OnDevice, RowBadgeKind.Downloading),
            rowBadges(worshipRows(downloading).single()).map { it.kind },
        )
        assertEquals(42, rowBadges(worshipRows(downloading).single()).last().percent)
        assertEquals(
            listOf(RowBadgeKind.OnDevice, RowBadgeKind.DownloadFailed),
            rowBadges(worshipRows(failed).single()).map { it.kind },
        )
        assertEquals(
            listOf(RowBadgeKind.OnDevice),
            rowBadges(worshipRows(copyState).single()).map { it.kind },
        )
        assertEquals(
            listOf(RowBadgeKind.Rendering, RowBadgeKind.NotRendered),
            rowBadges(
                worshipRows(
                    WorshipState(
                        online = true,
                        filter = WorshipFilter.All,
                        songsets = listOf(summary("set-1", RenderState.Rendering, latestRenderJobId = "job-1")),
                        jobs = mapOf("set-1" to job("job-1", RenderJobStatus.Running)),
                    ),
                ).single(),
            ).map { it.kind },
        )
        assertEquals(
            listOf(RowBadgeKind.RenderFailed, RowBadgeKind.NotRendered),
            rowBadges(
                worshipRows(
                    WorshipState(
                        online = true,
                        filter = WorshipFilter.All,
                        songsets = listOf(summary("set-1", RenderState.Failed)),
                    ),
                ).single(),
            ).map { it.kind },
        )
        assertEquals(
            listOf(RowBadgeKind.OutOfDate, RowBadgeKind.NotRendered),
            rowBadges(
                worshipRows(
                    WorshipState(
                        online = true,
                        filter = WorshipFilter.All,
                        songsets = listOf(summary("set-1", RenderState.Stale)),
                    ),
                ).single(),
            ).map { it.kind },
        )
        assertEquals(
            listOf(RowBadgeKind.NotRendered),
            rowBadges(
                worshipRows(
                    WorshipState(
                        online = true,
                        filter = WorshipFilter.All,
                        songsets = listOf(summary("set-1", RenderState.Unrendered)),
                    ),
                ).single(),
            ).map { it.kind },
        )
        assertEquals(
            listOf(RowBadgeKind.ReadyToDownload),
            rowBadges(
                worshipRows(
                    WorshipState(
                        online = true,
                        filter = WorshipFilter.All,
                        songsets = listOf(summary("set-1", RenderState.Unrendered, latestCompletedVideoRenderId = "video-1")),
                    ),
                ).single(),
            ).map { it.kind },
        )
    }

    @Test
    fun `secondary action only pairs with a copy row`() {
        val pending =
            WorshipDownload(WorshipRender("set-1", "Set set-1", "job-1"), "k", progress = 20)
        val failed =
            WorshipDownload(WorshipRender("set-2", "Set set-2", "job-2"), "k", error = "no")
        val noCopy =
            WorshipState(
                online = true,
                filter = WorshipFilter.All,
                songsets = listOf(summary("set-1"), summary("set-2")),
                copies = WorshipCopyIndex(pending = listOf(pending, failed)),
            )
        val copyState =
            WorshipState(
                online = true,
                songsets = listOf(summary("set-3", latestCompletedVideoRenderId = "video-3")),
                copies = WorshipCopyIndex(ready = listOf(copy("set-3")), pending = listOf(failed.copy(render = WorshipRender("set-3", "Set set-3", "video-3")))),
            )

        val rows = worshipRows(noCopy)
        assertEquals(RowActionKind.Downloading, rowPrimaryAction(rows.first()).kind)
        assertNull(rowSecondaryAction(rows.first()))
        assertEquals(RowActionKind.RetryDownload, rowPrimaryAction(rows.last()).kind)
        assertNull(rowSecondaryAction(rows.last()))

        val copyRow = worshipRows(copyState).single()
        assertEquals(RowActionKind.Worship, rowPrimaryAction(copyRow).kind)
        assertEquals(RowActionKind.RetryDownload, rowSecondaryAction(copyRow)?.kind)
    }

    @Test
    fun `rows carry an id and the preview url encodes it`() {
        val state =
            WorshipState(
                online = true,
                filter = WorshipFilter.All,
                songsets = listOf(summary("set-1"), summary("set-2")),
                copies = WorshipCopyIndex(ready = listOf(copy("set-3"))),
            )

        val rows = worshipRows(state) + worshipRows(state.copy(filter = WorshipFilter.OnDevice))

        assertTrue(rows.all { it.songsetId.isNotBlank() })
        assertEquals("https://app.test/songsets/set%2F1", previewUrl("https://app.test/", "set/1"))
        assertEquals("https://app.test/songsets/set-1", previewUrl("https://app.test", "set-1"))
    }

    @Test
    fun `render percent prefers elapsed over phases and stays below 100`() {
        val byElapsed =
            job("job-1", RenderJobStatus.Running).copy(elapsedSeconds = 30.0, estimatedTotalSeconds = 120.0)
        val byPhases =
            job("job-1", RenderJobStatus.Running).copy(phaseIndex = 1, totalPhases = 4)
        val complete =
            job("job-1", RenderJobStatus.Running).copy(elapsedSeconds = 500.0, estimatedTotalSeconds = 120.0)

        assertEquals(25, renderPercent(byElapsed))
        assertEquals(25, renderPercent(byPhases))
        assertEquals(99, renderPercent(complete))
        assertNull(renderPercent(job("job-1", RenderJobStatus.Running)))
        assertNull(renderPercent(null))
    }

    @Test
    fun `formats durations and sizes`() {
        assertEquals("00:00", mmss(0))
        assertEquals("04:07", mmss(247_000))
        assertEquals("00:09", mmss(9_000))
        assertEquals("00:00", mmss(-5_000))
        assertEquals("1.4", gb(1_400_000_000))
        assertEquals("0.0", gb(0))
    }

    private fun copy(id: String): WorshipCopy =
        WorshipCopy(WorshipRender(id, "Set $id", "job-$id"), "key-$id", 1_300_000_000, 100_000_000)

    private fun summary(
        id: String,
        renderState: RenderState = RenderState.Fresh,
        latestRenderJobId: String? = null,
        lastCompletedRenderJobId: String? = null,
        lastCompletedRenderHasVideo: Boolean = false,
        latestCompletedVideoRenderId: String? = null,
    ): SongsetSummary =
        SongsetSummary(
            id = id,
            name = "Set $id",
            createdAt = "2026-01-01T00:00:00.000Z",
            updatedAt = "2026-01-01T00:00:00.000Z",
            latestRenderJobId = latestRenderJobId,
            lastCompletedRenderJobId = lastCompletedRenderJobId,
            itemCount = 4,
            durationSeconds = 185.0,
            renderState = renderState,
            lastCompletedRenderHasVideo = lastCompletedRenderHasVideo,
            latestCompletedVideoRenderId = latestCompletedVideoRenderId,
        )

    private fun job(
        id: String,
        status: RenderJobStatus,
    ): RenderJob = RenderJob(id = id, songsetId = "set-1", status = status)
}
