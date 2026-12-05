package org.streamofworship.android.core.device

import android.app.NotificationManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class InterruptionShieldTest {
    @Test
    fun `arming from all sets none owns it and restore returns to all`() {
        val policy = FakePolicy(access = true, filterValue = NotificationManager.INTERRUPTION_FILTER_ALL)
        val shield = InterruptionShield(policy)

        assertTrue(shield.arm())

        assertEquals(NotificationManager.INTERRUPTION_FILTER_NONE, policy.filterValue)
        assertEquals(ShieldState(access = true, armed = true, owned = true), shield.state.value)

        shield.restore()

        assertEquals(NotificationManager.INTERRUPTION_FILTER_ALL, policy.filterValue)
        assertEquals(ShieldState(access = true, armed = false, owned = false), shield.state.value)
    }

    @Test
    fun `arming a pre-existing non-all filter reports armed but not owned`() {
        listOf(
            NotificationManager.INTERRUPTION_FILTER_ALARMS,
            NotificationManager.INTERRUPTION_FILTER_PRIORITY,
            NotificationManager.INTERRUPTION_FILTER_NONE,
        ).forEach { filter ->
            val policy = FakePolicy(access = true, filterValue = filter)
            val shield = InterruptionShield(policy)

            assertTrue(shield.arm())

            assertEquals(filter, policy.filterValue)
            assertEquals(ShieldState(access = true, armed = true, owned = false), shield.state.value)

            shield.restore()

            assertEquals(filter, policy.filterValue)
        }
    }

    @Test
    fun `arming without access changes nothing`() {
        val policy = FakePolicy(access = false, filterValue = NotificationManager.INTERRUPTION_FILTER_ALL)
        val shield = InterruptionShield(policy)

        assertFalse(shield.arm())

        assertEquals(NotificationManager.INTERRUPTION_FILTER_ALL, policy.filterValue)
        assertEquals(ShieldState(access = false, armed = false, owned = false), shield.state.value)
    }

    @Test
    fun `revoked access keeps the armed filter but refuses changes`() {
        val policy = FakePolicy(access = true, filterValue = NotificationManager.INTERRUPTION_FILTER_ALL)
        val shield = InterruptionShield(policy)
        assertTrue(shield.arm())

        policy.access = false
        shield.refresh()
        assertEquals(ShieldState(access = false, armed = true, owned = true), shield.state.value)

        assertFalse(shield.arm())
        shield.restore()
        assertEquals(NotificationManager.INTERRUPTION_FILTER_NONE, policy.filterValue)

        policy.access = true
        shield.refresh()
        shield.restore()
        assertEquals(NotificationManager.INTERRUPTION_FILTER_ALL, policy.filterValue)
        assertEquals(ShieldState(access = true, armed = false, owned = false), shield.state.value)
    }

    @Test
    fun `a rejected filter update does not claim ownership`() {
        val policy =
            FakePolicy(
                access = true,
                filterValue = NotificationManager.INTERRUPTION_FILTER_ALL,
                rejects = true,
            )
        val shield = InterruptionShield(policy)

        assertFalse(shield.arm())

        assertEquals(NotificationManager.INTERRUPTION_FILTER_ALL, policy.filterValue)
        assertEquals(ShieldState(access = true, armed = false, owned = false), shield.state.value)
    }

    @Test
    fun `an unknown filter is never reported as armed`() {
        val policy = FakePolicy(access = true, filterValue = NotificationManager.INTERRUPTION_FILTER_UNKNOWN)
        val shield = InterruptionShield(policy)

        shield.refresh()
        assertEquals(ShieldState(access = true, armed = false, owned = false), shield.state.value)

        assertFalse(shield.arm())
        assertEquals(NotificationManager.INTERRUPTION_FILTER_UNKNOWN, policy.filterValue)
        assertEquals(ShieldState(access = true, armed = false, owned = false), shield.state.value)

        shield.restore()
        assertEquals(NotificationManager.INTERRUPTION_FILTER_UNKNOWN, policy.filterValue)
    }

    @Test
    fun `refresh notices an external return to all`() {
        val policy = FakePolicy(access = true, filterValue = NotificationManager.INTERRUPTION_FILTER_ALL)
        val shield = InterruptionShield(policy)
        assertTrue(shield.arm())

        policy.filterValue = NotificationManager.INTERRUPTION_FILTER_ALL
        shield.refresh()

        assertEquals(ShieldState(access = true, armed = false, owned = false), shield.state.value)

        shield.restore()

        assertEquals(NotificationManager.INTERRUPTION_FILTER_ALL, policy.filterValue)
    }

    private class FakePolicy(
        override var access: Boolean,
        var filterValue: Int,
        private val rejects: Boolean = false,
    ) : InterruptionPolicy {
        override val currentFilter: Int
            get() = filterValue

        override fun setFilter(filter: Int) {
            if (rejects) throw SecurityException("notification policy access is not granted")
            filterValue = filter
        }
    }
}
