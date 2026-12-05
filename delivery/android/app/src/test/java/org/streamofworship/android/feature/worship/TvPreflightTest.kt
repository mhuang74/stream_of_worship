package org.streamofworship.android.feature.worship

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.streamofworship.android.data.playback.PlaybackChapter
import org.streamofworship.android.data.playback.PlaybackLine
import org.streamofworship.android.data.playback.PlaybackManifest

class TvPreflightTest {
    @Test
    fun `the target is the second lyric line across chapters`() {
        val manifest =
            manifest(
                chapter(1, 0, 10_000, line("One", 1_000)),
                chapter(2, 10_000, 20_000, line("Two", 11_000), line("Three", 15_000)),
            )

        assertEquals(11_000L, preflightTargetMillis(manifest))
    }

    @Test
    fun `the target is the second lyric line within one chapter`() {
        val manifest = manifest(chapter(1, 0, 20_000, line("One", 1_000), line("Two", 6_500)))

        assertEquals(6_500L, preflightTargetMillis(manifest))
    }

    @Test
    fun `a blank second line does not count as the target`() {
        val manifest =
            manifest(
                chapter(
                    1,
                    0,
                    20_000,
                    line("One", 1_000),
                    line("   ", 2_000),
                    line("Three", 9_000),
                ),
            )

        assertEquals(9_000L, preflightTargetMillis(manifest))
    }

    @Test
    fun `a single line falls back to five seconds`() {
        val manifest = manifestOf(12_000, chapter(1, 0, 12_000, line("Only", 1_000)))

        assertEquals(5_000L, preflightTargetMillis(manifest))
    }

    @Test
    fun `a Render shorter than the fallback uses its own duration`() {
        assertEquals(0L, preflightTargetMillis(manifestOf(0, chapter(1, 0, 0, line("Only", 0)))))
        assertEquals(3_000L, preflightTargetMillis(manifestOf(3_000, chapter(1, 0, 3_000, line("Only", 0)))))
    }

    @Test
    fun `a manifest with no lines falls back to the duration`() {
        assertEquals(0L, preflightTargetMillis(manifest(chapter(1, 0, 0))))
    }

    @Test
    fun `ready survives only while all four invalidation keys match`() {
        val ready =
            TvPreflight(
                songsetId = "set-1",
                renderJobId = "job-1",
                castDeviceId = "tv-1",
                serverAddress = "192.168.1.24:8090",
                state = TvPreflightState.Ready,
            )

        assertTrue(ready.matches("set-1", "job-1", "tv-1", "192.168.1.24:8090"))
        assertFalse(ready.matches("set-2", "job-1", "tv-1", "192.168.1.24:8090"))
        assertFalse(ready.matches("set-1", "job-2", "tv-1", "192.168.1.24:8090"))
        assertFalse(ready.matches("set-1", "job-1", "tv-2", "192.168.1.24:8090"))
        assertFalse(ready.matches("set-1", "job-1", "tv-1", "192.168.1.99:8090"))
        assertFalse(ready.matches("set-1", "job-1", null, "192.168.1.24:8090"))
        assertFalse(ready.matches(null, "job-1", "tv-1", "192.168.1.24:8090"))
    }

    @Test
    fun `every state where the receiver holds the probe is closed and stopped`() {
        // Ready is the state the operator most often dismisses from, and the probe is still paused
        // mid-set on the TV then, so it must be treated exactly like a running test.
        assertTrue(TvPreflightState.Testing.holdsProbe())
        assertTrue(TvPreflightState.Ready.holdsProbe())
        assertFalse(TvPreflightState.Idle.holdsProbe())
        assertFalse(TvPreflightState.Failed.holdsProbe())
    }

    @Test
    fun `idle matches its own empty keys`() {
        assertTrue(TvPreflight().matches(null, null, null, null))
    }

    /** Duration follows the chapters, which is what a normalized Render manifest looks like. */
    private fun manifest(vararg chapters: PlaybackChapter): PlaybackManifest =
        manifestOf(chapters.maxOfOrNull { it.endMillis } ?: 0L, *chapters)

    private fun manifestOf(
        totalDurationMillis: Long,
        vararg chapters: PlaybackChapter,
    ): PlaybackManifest =
        PlaybackManifest(
            chapters = chapters.toList(),
            totalDurationMillis = totalDurationMillis,
            generatedAt = null,
        )

    private fun chapter(
        position: Int,
        startMillis: Long,
        endMillis: Long,
        vararg lines: PlaybackLine,
    ): PlaybackChapter =
        PlaybackChapter(
            position = position,
            title = "Song $position",
            startMillis = startMillis,
            endMillis = endMillis,
            lines = lines.toList(),
            cueLines = lines.toList(),
        )

    private fun line(
        text: String,
        startMillis: Long,
    ): PlaybackLine = PlaybackLine(text = text, startMillis = startMillis)
}
