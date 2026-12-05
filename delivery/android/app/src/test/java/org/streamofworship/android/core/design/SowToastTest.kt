package org.streamofworship.android.core.design

import android.os.Looper
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.flow.MutableSharedFlow
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf
import java.time.Duration

@RunWith(AndroidJUnit4::class)
class SowToastTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val messages = MutableSharedFlow<ToastMessage>(extraBufferCapacity = 4)

    @Test
    fun `a later toast replaces the previous one instead of queueing`() {
        showHost(visibleMillis = 60_000L)

        messages.tryEmit(ToastMessage(id = 1, text = "First message"))
        composeRule.waitForIdle()
        composeRule.onNodeWithText("First message").assertIsDisplayed()

        messages.tryEmit(ToastMessage(id = 2, text = "Second message"))
        composeRule.waitForIdle()

        composeRule.onAllNodesWithText("First message").assertCountEquals(0)
        composeRule.onNodeWithText("Second message").assertIsDisplayed()
    }

    @Test
    fun `the toast hides after its visible window`() {
        val visibleMillis = 400L
        showHost(visibleMillis = visibleMillis)

        messages.tryEmit(ToastMessage(id = 1, text = "Saved"))
        composeRule.waitForIdle()
        composeRule.onNodeWithText("Saved").assertIsDisplayed()

        composeRule.mainClock.advanceTimeBy(visibleMillis + 200)
        shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(visibleMillis + 200))
        composeRule.mainClock.advanceTimeBy(600)
        composeRule.waitForIdle()

        composeRule.onAllNodesWithText("Saved").assertCountEquals(0)
    }

    @Test
    fun `the toast is announced as a polite live region`() {
        showHost(visibleMillis = 60_000L)

        messages.tryEmit(ToastMessage(id = 7, text = "Downloaded"))
        composeRule.waitForIdle()

        composeRule
            .onNodeWithText("Downloaded")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
    }

    @Test
    fun `production toast window stays at 2800 milliseconds`() {
        assertEquals(2_800L, ToastVisibleMillis)
    }

    private fun showHost(visibleMillis: Long) {
        composeRule.setContent {
            SowTheme {
                Box(Modifier.fillMaxSize()) {
                    SowToastHost(messages = messages, visibleMillis = visibleMillis)
                }
            }
        }
        composeRule.waitForIdle()
    }
}
