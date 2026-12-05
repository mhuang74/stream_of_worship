package org.streamofworship.android.core.device

import android.app.NotificationManager
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf

@RunWith(AndroidJUnit4::class)
class AndroidInterruptionPolicyTest {
    private val context: Context = ApplicationProvider.getApplicationContext()
    private val manager = context.getSystemService(NotificationManager::class.java)
    private val policy = AndroidInterruptionPolicy(context)

    @Test
    fun `access follows the notification policy grant`() {
        shadowOf(manager).setNotificationPolicyAccessGranted(true)
        assertTrue(policy.access)

        shadowOf(manager).setNotificationPolicyAccessGranted(false)
        assertFalse(policy.access)
    }

    @Test
    fun `set filter round-trips through the notification manager`() {
        shadowOf(manager).setNotificationPolicyAccessGranted(true)

        policy.setFilter(NotificationManager.INTERRUPTION_FILTER_NONE)

        assertEquals(NotificationManager.INTERRUPTION_FILTER_NONE, policy.currentFilter)
    }
}
