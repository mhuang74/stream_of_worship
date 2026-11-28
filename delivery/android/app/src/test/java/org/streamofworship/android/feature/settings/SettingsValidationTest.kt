package org.streamofworship.android.feature.settings

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.streamofworship.android.data.settings.UserSettings

class SettingsValidationTest {
    private val valid =
        UserSettings(
            defaultVideoTemplate = "midnight",
            defaultResolution = "720p",
            defaultFontSizePreset = "M",
            defaultFontFamily = "noto_serif_tc",
            timingReviewFont = "sans",
        )

    @Test
    fun `accepts every selectable video template`() {
        for (template in ValidVideoTemplates) {
            assertNull(
                template,
                settingsValidationError(valid.copy(defaultVideoTemplate = template)),
            )
        }
    }

    @Test
    fun `rejects the retired dark template`() {
        assertEquals(
            "Choose a valid video template.",
            settingsValidationError(valid.copy(defaultVideoTemplate = "dark")),
        )
    }

    @Test
    fun `rejects a retained gradient template`() {
        assertEquals(
            "Choose a valid video template.",
            settingsValidationError(valid.copy(defaultVideoTemplate = "gradient_warm")),
        )
    }

    @Test
    fun `still_waters is selectable`() {
        assertNull(
            settingsValidationError(valid.copy(defaultVideoTemplate = "still_waters")),
        )
    }
}
