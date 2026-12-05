package org.streamofworship.android.feature.worship

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.streamofworship.android.core.design.SowTheme
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipRender
import org.streamofworship.android.data.playback.PlaybackChapter
import org.streamofworship.android.data.playback.PlaybackLine
import org.streamofworship.android.data.playback.PlaybackManifest

@RunWith(AndroidJUnit4::class)
class ReadinessSheetTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val view =
        ReadinessView(
            songsetId = "set-1",
            title = "Sunday Morning",
            copy = copy(),
            videoPresent = true,
            manifest = manifest(),
            servable = true,
            servingAddressCurrent = true,
            inspecting = false,
        )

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
    fun `a ready set lists five checks and offers the test but not start`() {
        show(checks = readinessChecks(passing()), preflight = TvPreflight(state = TvPreflightState.Idle))

        listOf(
            "Video on this device",
            "Lyric chapter manifest",
            "Cast receiver",
            "Local artifact server",
            "Interruption shield",
        ).forEach { composeRule.onNodeWithText(it).performScrollTo().assertIsDisplayed() }
        composeRule.onNodeWithTag("readiness-test").assertIsEnabled()
        composeRule.onNodeWithTag("readiness-start").assertIsNotEnabled()
        composeRule.onNodeWithText("Local playback is ready. Test the TV before starting.")
            .performScrollTo().assertIsDisplayed()
    }

    @Test
    fun `two failing checks count themselves and disable both buttons`() {
        // Cast and shield are the only two failures: the route picker and Allow access repair them.
        val checks = readinessChecks(passing().copy(castConnected = false, shieldArmed = false, shieldAccess = false))

        show(checks = checks, preflight = TvPreflight(state = TvPreflightState.Idle))

        composeRule.onNodeWithText("2 checks need attention").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithTag("readiness-test").assertIsNotEnabled()
        composeRule.onNodeWithTag("readiness-start").assertIsNotEnabled()
        composeRule.onNodeWithTag("readiness-reconnect").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithTag("readiness-fix-Shield").performScrollTo().assertIsEnabled()
    }

    @Test
    fun `an offline media fix is shown but disabled`() {
        val checks = readinessChecks(passing().copy(videoPresent = false, online = false))

        show(checks = checks, preflight = TvPreflight(state = TvPreflightState.Idle))

        // Both media rows carry the one repair; neither may be tapped offline.
        composeRule.onNodeWithTag("readiness-fix-Video").assertIsNotEnabled()
        composeRule.onNodeWithTag("readiness-fix-Chapters").assertIsNotEnabled()
    }

    @Test
    fun `a ready preflight enables start`() {
        show(
            checks = readinessChecks(passing()),
            preflight = TvPreflight(
                songsetId = view.songsetId,
                renderJobId = "job-1",
                state = TvPreflightState.Ready,
            ),
        )

        composeRule.onNodeWithText("The TV fetched and played this set. Start will begin at 00:00.")
            .performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithTag("readiness-start").assertIsEnabled()
    }

    @Test
    fun `a testing preflight shows the current lyric and a cancel control`() {
        var cancels = 0
        show(
            checks = readinessChecks(passing()),
            preflight = TvPreflight(
                songsetId = view.songsetId,
                renderJobId = "job-1",
                state = TvPreflightState.Testing,
                positionMillis = 7_000,
                durationMillis = 20_000,
            ),
            onCancelTest = { cancels += 1 },
        )

        composeRule.onNodeWithText("Second line").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithTag("readiness-cancel-test").assertIsEnabled()
        composeRule.onNodeWithTag("readiness-start").assertIsNotEnabled()

        composeRule.onNodeWithTag("readiness-cancel-test").performSemanticsAction(SemanticsActions.OnClick)
        composeRule.waitForIdle()

        assertEquals(1, cancels)
    }

    @Test
    fun `the idle sheet offers no tv volume control`() {
        show(checks = readinessChecks(passing()), preflight = TvPreflight(state = TvPreflightState.Idle))

        composeRule.onNodeWithTag("readiness-volume-up").assertDoesNotExist()
        composeRule.onNodeWithTag("readiness-volume-down").assertDoesNotExist()
    }

    @Test
    fun `the testing sheet trims volume and reports the receiver level`() {
        show(
            checks = readinessChecks(passing()),
            preflight = TvPreflight(
                songsetId = view.songsetId,
                state = TvPreflightState.Testing,
                volumePercent = 40,
            ),
        )

        composeRule.onNodeWithTag("readiness-volume-up").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithTag("readiness-volume-down").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("40%").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun `another active set blocks the test and says why`() {
        show(
            checks = readinessChecks(passing()),
            preflight = TvPreflight(state = TvPreflightState.Idle),
            otherSetActive = true,
        )

        composeRule.onNodeWithTag("readiness-test").assertIsNotEnabled()
        composeRule.onNodeWithText("End the current set before testing or starting this one.")
            .performScrollTo().assertIsDisplayed()
    }

    @Test
    fun `a failed preflight shows its error and offers a retry`() {
        show(
            checks = readinessChecks(passing()),
            preflight = TvPreflight(
                songsetId = view.songsetId,
                state = TvPreflightState.Failed,
                error = "The TV could not play this set. Check the TV and the Wi-Fi, then retry the test.",
            ),
        )

        composeRule.onNodeWithText("The TV could not play this set. Check the TV and the Wi-Fi, then retry the test.")
            .performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("Retry test").assertIsDisplayed()
        composeRule.onNodeWithTag("readiness-start").assertIsNotEnabled()
    }

    @Test
    @Config(qualifiers = "zh-rTW")
    fun `the before test copy is localized`() {
        show(checks = readinessChecks(passing()), preflight = TvPreflight(state = TvPreflightState.Idle))

        composeRule.onNodeWithText("本機影片已就緒，開始前請先測試電視。").performScrollTo().assertIsDisplayed()
        composeRule.onNodeWithText("本機影片").performScrollTo().assertIsDisplayed()
    }

    private fun show(
        checks: List<ReadinessCheck>,
        preflight: TvPreflight,
        otherSetActive: Boolean = false,
        onCancelTest: () -> Unit = {},
    ) {
        composeRule.setContent {
            SowTheme {
                ReadinessSheet(
                    view = view,
                    checks = checks,
                    preflight = preflight,
                    targetMillis = view.manifest?.let(::preflightTargetMillis) ?: 0,
                    otherSetActive = otherSetActive,
                    onFix = {},
                    onTest = {},
                    onCancelTest = onCancelTest,
                    onStart = {},
                    onVolume = {},
                    onDismiss = {},
                )
            }
        }
        composeRule.mainClock.advanceTimeBy(1_000)
        composeRule.waitForIdle()
    }

    private fun copy(): WorshipCopy =
        WorshipCopy(
            render = WorshipRender(songsetId = "set-1", title = "Sunday Morning", jobId = "job-1"),
            key = "key-1",
            videoBytes = 1_024,
            chaptersBytes = 256,
        )

    private fun manifest(): PlaybackManifest =
        PlaybackManifest(
            chapters =
                listOf(
                    PlaybackChapter(
                        position = 1,
                        title = "Song 1",
                        startMillis = 0,
                        endMillis = 20_000,
                        lines = listOf(PlaybackLine("First line", 1_000), PlaybackLine("Second line", 6_000)),
                        cueLines = listOf(PlaybackLine("First line", 1_000), PlaybackLine("Second line", 6_000)),
                    ),
                ),
            totalDurationMillis = 20_000,
            generatedAt = null,
        )
}
