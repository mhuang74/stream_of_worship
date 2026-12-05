package org.streamofworship.android.feature.worship

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performSemanticsAction
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.design.SowTheme
import org.streamofworship.android.core.device.ShieldState

@RunWith(AndroidJUnit4::class)
class ShieldSheetTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val armed = ShieldState(access = true, armed = true, owned = true)

    @Test
    fun `armed sheet states exactly what is silenced and disarms`() {
        var disarmCalls = 0
        show(shield = armed, setActive = false, onDisarm = { disarmCalls += 1 })

        composeRule.onNodeWithText("Notification chimes and banner alerts are silenced").assertIsDisplayed()
        composeRule.onNodeWithText("Calls ring silently where Android permits").assertIsDisplayed()
        composeRule.onNodeWithText("Alarms, timers and calendar alerts are silenced").assertIsDisplayed()
        composeRule.onNodeWithText("All vibration is silenced, including this app").assertIsDisplayed()
        composeRule
            .onNodeWithText(
                "Emergency alerts, phone-call audio, and device-manufacturer behavior can still bypass these controls.",
            ).assertIsDisplayed()

        // The Material3 sheet lives in its own dialog window, which Robolectric's touch
        // injection does not reach; trigger the button's onClick semantics instead.
        composeRule.onNodeWithTag("shield-disarm").performSemanticsAction(SemanticsActions.OnClick)
        composeRule.waitForIdle()

        assertEquals(1, disarmCalls)
    }

    @Test
    fun `an active set blocks disarming and says why`() {
        show(shield = armed, setActive = true)

        composeRule.onNodeWithTag("shield-disarm").assertIsNotEnabled()
        composeRule.onNodeWithText("End the set before disarming the shield.").assertIsDisplayed()
    }

    @Test
    fun `missing access offers the system screen instead of arming`() {
        var accessCalls = 0
        show(shield = ShieldState(), setActive = false, onOpenAccess = { accessCalls += 1 })

        composeRule.onNodeWithTag("shield-access").performSemanticsAction(SemanticsActions.OnClick)
        composeRule.waitForIdle()

        assertEquals(1, accessCalls)
        composeRule.onNodeWithTag("shield-arm").assertDoesNotExist()
        composeRule.onNodeWithTag("shield-disarm").assertDoesNotExist()
    }

    @Test
    fun `access without an armed filter arms the shield`() {
        var armCalls = 0
        show(shield = ShieldState(access = true), setActive = false, onArm = { armCalls += 1 })

        composeRule.onNodeWithTag("shield-arm").performSemanticsAction(SemanticsActions.OnClick)
        composeRule.waitForIdle()

        assertEquals(1, armCalls)
    }

    private fun show(
        shield: ShieldState,
        setActive: Boolean,
        onArm: () -> Unit = {},
        onDisarm: () -> Unit = {},
        onOpenAccess: () -> Unit = {},
    ) {
        composeRule.setContent {
            SowTheme {
                ShieldSheet(
                    shield = shield,
                    setActive = setActive,
                    onArm = onArm,
                    onDisarm = onDisarm,
                    onOpenAccess = onOpenAccess,
                    onDismiss = {},
                )
            }
        }
        composeRule.mainClock.advanceTimeBy(1_000)
        composeRule.waitForIdle()
    }
}
