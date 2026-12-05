package org.streamofworship.android.core.navigation

import org.junit.Assert.assertEquals
import org.junit.Test

class SowRouteTest {
    @Test
    fun `defines the playback only route set`() {
        val patterns = SowRoute.all.map { it.pattern }

        assertEquals(
            listOf(
                "login",
                "worship",
                "downloads",
                "settings",
                "render/{songsetId}",
            ),
            patterns,
        )
    }

    @Test
    fun `bottom navigation exposes worship downloads and settings`() {
        assertEquals(
            listOf(SowRoute.Worship, SowRoute.Downloads, SowRoute.Settings),
            SowBottomNavDestinations.map { it.route },
        )
    }

    @Test
    fun `render route builder encodes path separators`() {
        assertEquals("render/set%2F1", SowRoute.Render.createRoute("set/1"))
        assertEquals("render/set%3F1", SowRoute.Render.createRoute("set?1"))
        assertEquals("render/set%252F1", SowRoute.Render.createRoute("set%2F1"))
        assertEquals("render/set%231", SowRoute.Render.createRoute("set#1"))
    }
}
