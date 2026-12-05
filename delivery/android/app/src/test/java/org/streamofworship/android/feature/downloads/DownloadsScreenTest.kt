package org.streamofworship.android.feature.downloads

import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.design.SowTheme
import org.streamofworship.android.core.serve.ServingState
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipRender

@RunWith(AndroidJUnit4::class)
class DownloadsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun `verified copies render their title and offline size`() {
        show(
            listOf(
                copy("set-1", "Sunday Morning", videoBytes = 1_500_000_000),
                copy("set-2", "Easter Night", videoBytes = 400_000_000),
            ),
        )

        composeRule.onNodeWithText("Sunday Morning").assertIsDisplayed()
        composeRule.onNodeWithText("1.5 GB · works offline").assertIsDisplayed()
        composeRule.onNodeWithText("Easter Night").assertIsDisplayed()
        composeRule.onNodeWithText("0.4 GB · works offline").assertIsDisplayed()
    }

    @Test
    fun `remove asks for confirmation before deleting the offline copy`() {
        var removed: String? = null
        composeRule.setContent {
            SowTheme {
                DownloadsScreen(
                    copies = listOf(copy("set-1", "Sunday Morning")),
                    serving = ServingState(),
                    onStartServing = {},
                    onStopServing = {},
                    onRemove = { removed = it },
                )
            }
        }

        composeRule.onNodeWithTag("downloads-remove-set-1").performClick()

        composeRule.onNodeWithText("Remove Offline Copy?").assertIsDisplayed()
        assertNull(removed)

        composeRule.onNode(hasText("Remove") and hasAnyAncestor(isDialog())).performClick()

        assertEquals("set-1", removed)
        composeRule.onAllNodesWithText("Remove Offline Copy?").assertCountEquals(0)
    }

    @Test
    fun `empty state is shown without copies`() {
        show(emptyList())

        composeRule.onNodeWithTag("sow-empty-state").assertIsDisplayed()
        composeRule.onNodeWithText("No Offline Copies yet").assertIsDisplayed()
        composeRule.onNodeWithText("Download a set from Worship → All sets.").assertIsDisplayed()
    }

    @Test
    fun `stopped serving offers to start and says the tv cannot fetch`() {
        show(emptyList(), serving = ServingState())

        composeRule.onNodeWithText("Off").assertIsDisplayed()
        composeRule.onNodeWithText("Off — the TV has nothing to fetch from").assertIsDisplayed()
        composeRule.onNodeWithText("Start serving").assertIsDisplayed()
    }

    @Test
    fun `running serving shows the lan url and offers to stop`() {
        show(emptyList(), serving = ServingState(running = true, address = "192.168.1.24"))

        composeRule.onNodeWithText("Serving").assertIsDisplayed()
        composeRule.onNodeWithText("http://192.168.1.24:8090 · only this Wi-Fi, no broadband needed").assertIsDisplayed()
        composeRule.onNodeWithText("Stop serving").assertIsDisplayed()
    }

    @Test
    fun `the serve toggle starts when off and stops when on`() {
        var started = 0
        var stopped = 0
        composeRule.setContent {
            SowTheme {
                DownloadsScreen(
                    copies = emptyList(),
                    serving = ServingState(),
                    onStartServing = { started++ },
                    onStopServing = { stopped++ },
                    onRemove = {},
                )
            }
        }

        composeRule.onNodeWithTag("downloads-serve-toggle").performClick()

        assertEquals(1, started)
        assertEquals(0, stopped)
    }

    @Test
    fun `the serve toggle stops a running server`() {
        var started = 0
        var stopped = 0
        composeRule.setContent {
            SowTheme {
                DownloadsScreen(
                    copies = emptyList(),
                    serving = ServingState(running = true, address = "192.168.1.24"),
                    onStartServing = { started++ },
                    onStopServing = { stopped++ },
                    onRemove = {},
                )
            }
        }

        composeRule.onNodeWithTag("downloads-serve-toggle").performClick()

        assertEquals(0, started)
        assertEquals(1, stopped)
    }

    private fun show(
        copies: List<WorshipCopy>,
        serving: ServingState = ServingState(),
    ) {
        composeRule.setContent {
            SowTheme {
                DownloadsScreen(
                    copies = copies,
                    serving = serving,
                    onStartServing = {},
                    onStopServing = {},
                    onRemove = {},
                )
            }
        }
        composeRule.waitForIdle()
    }

    private fun copy(
        songsetId: String,
        title: String,
        videoBytes: Long = 1_000_000_000,
    ) = WorshipCopy(
        render = WorshipRender(songsetId = songsetId, title = title, jobId = "job-$songsetId"),
        key = "key-$songsetId",
        videoBytes = videoBytes,
        chaptersBytes = 0,
    )
}
