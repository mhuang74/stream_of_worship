package org.streamofworship.android.feature.worship

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.streamofworship.android.core.device.ShieldState
import org.streamofworship.android.core.serve.ServingState
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipRender

class ReadinessTest {
    private fun passing() =
        ReadinessInputs(
            copyPresent = true,
            videoPresent = true,
            manifestReadable = true,
            castConnected = true,
            castAvailable = true,
            servingRunning = true,
            servingAddressCurrent = true,
            copyServable = true,
            shieldArmed = true,
            shieldAccess = true,
            online = true,
            hasCompletedVideoJob = true,
            renderFailed = false,
        )

    @Test
    fun `a fully ready set reports five checks in sheet order and enables the test`() {
        val checks = readinessChecks(passing())

        assertEquals(
            listOf(
                ReadinessCheckKind.Video,
                ReadinessCheckKind.Chapters,
                ReadinessCheckKind.CastReceiver,
                ReadinessCheckKind.ArtifactServer,
                ReadinessCheckKind.Shield,
            ),
            checks.map { it.kind },
        )
        assertTrue(checks.all { it.passed })
        assertEquals(0, readinessFailedCount(checks))
        assertTrue(readinessTestEnabled(checks, otherSetActive = false))
    }

    @Test
    fun `one failing input per check is exactly what fails`() {
        val cases =
            listOf(
                ReadinessCheckKind.CastReceiver to passing().copy(castConnected = false),
                ReadinessCheckKind.ArtifactServer to passing().copy(servingRunning = false),
                ReadinessCheckKind.ArtifactServer to passing().copy(copyServable = false),
                ReadinessCheckKind.Shield to passing().copy(shieldArmed = false),
            )

        cases.forEach { (kind, inputs) ->
            val failed = readinessChecks(inputs).filter { !it.passed }.map { it.kind }
            assertEquals("$kind should be the only failure", listOf(kind), failed)
        }
    }

    @Test
    fun `the video and the manifest fail together because one fix repairs both`() {
        // A copy missing its video cannot have a trustworthy manifest either, so the gate reports
        // them as one repair rather than asking the operator to fix half of an Offline Copy.
        val cases = listOf(passing().copy(videoPresent = false), passing().copy(manifestReadable = false))

        cases.forEach { inputs ->
            val failed = readinessChecks(inputs).filter { !it.passed }.map { it.kind }
            assertEquals(listOf(ReadinessCheckKind.Video, ReadinessCheckKind.Chapters), failed)
            assertTrue(failed.all { readinessChecks(inputs).first { check -> check.kind == it }.fix != null })
        }
    }

    @Test
    fun `a readable manifest is the only proof the chapters check accepts`() {
        val inputs = passing().copy(videoPresent = false, manifestReadable = false)

        val failed = readinessChecks(inputs).filter { !it.passed }.map { it.kind }

        assertEquals(listOf(ReadinessCheckKind.Video, ReadinessCheckKind.Chapters), failed)
        // A completed Render on the server never stands in for a lyric manifest on this phone.
        val withJob = readinessChecks(inputs.copy(hasCompletedVideoJob = true, online = true))
        assertEquals(listOf(ReadinessCheckKind.Video, ReadinessCheckKind.Chapters), withJob.filter { !it.passed }.map { it.kind })
    }

    @Test
    fun `a completed Render with no copy downloads`() {
        val check =
            readinessChecks(
                passing().copy(copyPresent = false, videoPresent = false, manifestReadable = false, hasCompletedVideoJob = true),
            ).first()

        assertEquals(ReadinessFix.Download, check.fix)
        assertTrue(check.fixEnabled)
    }

    @Test
    fun `a failed Render retries the Render`() {
        val check =
            readinessChecks(
                passing().copy(
                    copyPresent = false,
                    videoPresent = false,
                    manifestReadable = false,
                    hasCompletedVideoJob = false,
                    renderFailed = true,
                ),
            ).first()

        assertEquals(ReadinessFix.RetryRender, check.fix)
        assertTrue(check.fixEnabled)
    }

    @Test
    fun `no copy and no Render offers a new Render`() {
        val check =
            readinessChecks(
                passing().copy(copyPresent = false, videoPresent = false, manifestReadable = false, hasCompletedVideoJob = false),
            ).first()

        assertEquals(ReadinessFix.RenderNow, check.fix)
        assertTrue(check.fixEnabled)
    }

    @Test
    fun `offline disables every media fix`() {
        val inputs =
            passing().copy(
                copyPresent = false,
                videoPresent = false,
                manifestReadable = false,
                hasCompletedVideoJob = true,
                online = false,
            )

        val media = readinessChecks(inputs).filter { !it.passed }

        assertEquals(listOf(ReadinessCheckKind.Video, ReadinessCheckKind.Chapters), media.map { it.kind })
        assertTrue(media.none { it.fixEnabled })
    }

    @Test
    fun `a Wi-Fi address that moved on asks for the server to be turned on again`() {
        val checks = readinessChecks(passing().copy(servingAddressCurrent = false))

        val server = checks.single { it.kind == ReadinessCheckKind.ArtifactServer }

        assertEquals(false, server.passed)
        assertEquals(ReadinessFix.TurnOnServing, server.fix)
        assertTrue(server.fixEnabled)
    }

    @Test
    fun `an unservable copy fails the artifact server check`() {
        val server = readinessChecks(passing().copy(copyServable = false)).single { it.kind == ReadinessCheckKind.ArtifactServer }

        assertEquals(ReadinessFix.TurnOnServing, server.fix)
    }

    @Test
    fun `no shield access asks for the system screen instead of arming`() {
        val shield = readinessChecks(passing().copy(shieldArmed = false, shieldAccess = false)).single { it.kind == ReadinessCheckKind.Shield }

        assertEquals(ReadinessFix.AllowShieldAccess, shield.fix)
        assertTrue(shield.fixEnabled)
    }

    @Test
    fun `a disconnected receiver without Cast support cannot be reconnected`() {
        val cast =
            readinessChecks(passing().copy(castConnected = false, castAvailable = false))
                .single { it.kind == ReadinessCheckKind.CastReceiver }

        assertEquals(ReadinessFix.Reconnect, cast.fix)
        assertFalse(cast.fixEnabled)
    }

    @Test
    fun `another active set blocks the test even when every check passes`() {
        val checks = readinessChecks(passing())

        assertTrue(checks.all { it.passed })
        assertFalse(readinessTestEnabled(checks, otherSetActive = true))
    }

    @Test
    fun `the view keeps a stale serving address failing after the server state is read`() {
        val view =
            ReadinessView(
                songsetId = "set-1",
                title = "Sunday",
                copy = copy(),
                videoPresent = true,
                servable = true,
                servingAddressCurrent = false,
                inspecting = false,
            )

        val inputs =
            view.toInputs(
                castConnected = true,
                castAvailable = true,
                serving = ServingState(running = true, address = "192.168.1.24"),
                shield = ShieldState(access = true, armed = true),
                online = true,
                latestVideoJobId = null,
                renderFailed = false,
            )

        assertTrue(inputs.servingRunning)
        assertFalse(inputs.servingAddressCurrent)
        assertFalse(readinessChecks(inputs).single { it.kind == ReadinessCheckKind.ArtifactServer }.passed)
    }

    @Test
    fun `the view without a copy still counts a server Render as downloadable`() {
        val view =
            ReadinessView(
                songsetId = "set-1",
                title = "Sunday",
                copy = null,
                inspecting = false,
            )

        val inputs =
            view.toInputs(
                castConnected = true,
                castAvailable = true,
                serving = ServingState(running = true, address = "192.168.1.24"),
                shield = ShieldState(access = true, armed = true),
                online = true,
                latestVideoJobId = "job-1",
                renderFailed = false,
            )

        assertFalse(inputs.copyPresent)
        assertFalse(inputs.copyServable)
        assertTrue(inputs.hasCompletedVideoJob)
        assertEquals(ReadinessFix.Download, readinessChecks(inputs).first().fix)
        assertEquals(3, readinessFailedCount(readinessChecks(inputs)))
    }

    private fun copy(): WorshipCopy =
        WorshipCopy(
            render = WorshipRender(songsetId = "set-1", title = "Sunday", jobId = "job-1"),
            key = "key-1",
            videoBytes = 10,
            chaptersBytes = 10,
        )
}
