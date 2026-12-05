package org.streamofworship.android.data.render

import org.junit.Assert.assertEquals
import org.junit.Test

class RenderTitleCardTest {
    @Test
    fun `normalizes title card lines like the webapp`() {
        assertEquals(
            listOf("Morning Worship", "", "Amazing Grace"),
            normalizeTitleCardLines(listOf("", " Morning Worship ", "", " Amazing Grace ", "")),
        )
        assertEquals(emptyList<String>(), normalizeTitleCardLines(listOf("", "   ")))
    }
}
