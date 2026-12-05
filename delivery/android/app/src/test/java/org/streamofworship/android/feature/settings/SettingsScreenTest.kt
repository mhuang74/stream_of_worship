package org.streamofworship.android.feature.settings

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performSemanticsAction
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.design.SowTheme
import org.streamofworship.android.core.device.DeviceSettings
import org.streamofworship.android.core.device.ShieldState

@RunWith(AndroidJUnit4::class)
class SettingsScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun `sign out button is surfaced and invokes the sign out callback`() {
        var signOutCalls = 0
        show { signOutCalls += 1 }

        composeRule.onNodeWithTag("settings-sign-out").performScrollTo().assertIsDisplayed().performClick()

        assertEquals(1, signOutCalls)
    }

    @Test
    fun `playback switches report their new values`() {
        var keepAwake: Boolean? = null
        var wifiOnly: Boolean? = null
        show(onKeepAwake = { keepAwake = it }, onWifiOnly = { wifiOnly = it })

        composeRule.onNodeWithTag("settings-keep-awake").performScrollTo().performClick()
        composeRule.onNodeWithTag("settings-wifi-only").performScrollTo().performClick()

        assertEquals(false, keepAwake)
        assertEquals(false, wifiOnly)
    }

    @Test
    fun `language sheet returns the chosen tag`() {
        var tag: String? = "unchanged"
        show(onLanguageTag = { tag = it })

        composeRule.onNodeWithTag("settings-language").performScrollTo().performClick()
        composeRule.mainClock.advanceTimeBy(1_000)
        composeRule.waitForIdle()
        composeRule.onNodeWithTag("settings-language-traditionalchinese").assertIsDisplayed()
        // The Material3 sheet lives in its own dialog window, which Robolectric's touch
        // injection does not reach; trigger the row's onClick semantics instead.
        composeRule.onNodeWithText("繁體中文").performSemanticsAction(SemanticsActions.OnClick)
        composeRule.waitForIdle()

        assertEquals("zh-TW", tag)
    }

    @Test
    fun `shield row opens the shared sheet with the exact promises`() {
        show(shield = ShieldState(access = true, armed = true, owned = true))

        composeRule.onNodeWithTag("settings-shield").performScrollTo().performClick()
        composeRule.mainClock.advanceTimeBy(1_000)
        composeRule.waitForIdle()

        composeRule.onNodeWithText("Notification chimes and banner alerts are silenced").assertIsDisplayed()
        composeRule
            .onNodeWithText(
                "Emergency alerts, phone-call audio, and device-manufacturer behavior can still bypass these controls.",
            ).assertIsDisplayed()
    }

    private fun show(
        shield: ShieldState = ShieldState(),
        onLanguageTag: (String?) -> Unit = {},
        onKeepAwake: (Boolean) -> Unit = {},
        onWifiOnly: (Boolean) -> Unit = {},
        onSignOut: () -> Unit = {},
    ) {
        composeRule.setContent {
            SowTheme {
                SettingsScreen(
                    settings = DeviceSettings(),
                    accountLabel = "Tester",
                    onLanguageTag = onLanguageTag,
                    onKeepAwakeChange = onKeepAwake,
                    onWifiOnlyDownloadsChange = onWifiOnly,
                    onSignOut = onSignOut,
                    shield = shield,
                )
            }
        }
        composeRule.waitForIdle()
    }
}
