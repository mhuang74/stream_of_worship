package org.streamofworship.android.core.navigation

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SowNavigationTest {
    @Test
    fun `cold start lands on worship`() {
        assertEquals(SowRoute.Worship, SowNavigation.startDestination)
    }

    @Test
    fun `tab bar is hidden only for full screen worship`() {
        assertFalse(SowNavigation.showTabBar(SowRoute.Worship.pattern, fullScreen = true))
        assertTrue(SowNavigation.showTabBar(SowRoute.Worship.pattern, fullScreen = false))
        assertTrue(SowNavigation.showTabBar(SowRoute.Downloads.pattern, fullScreen = true))
        assertTrue(SowNavigation.showTabBar(SowRoute.Settings.pattern, fullScreen = true))
    }
}
