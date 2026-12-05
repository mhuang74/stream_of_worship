package org.streamofworship.android.core.device

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class DeviceSettingsStoreTest {
    private val context: Context = ApplicationProvider.getApplicationContext()

    @Test
    fun `defaults keep the screen awake and prefer wifi`() {
        val settings = DeviceSettingsStore(context).settings.value

        assertTrue(settings.keepAwake)
        assertTrue(settings.wifiOnlyDownloads)
        assertNull(settings.languageTag)
        assertEquals(DeviceSettings(), settings)
    }

    @Test
    fun `setters persist across store instances`() {
        DeviceSettingsStore(context).apply {
            setKeepAwake(false)
            setWifiOnlyDownloads(false)
            setLanguageTag("zh-TW")
        }

        val reread = DeviceSettingsStore(context).settings.value

        assertEquals(DeviceSettings(keepAwake = false, wifiOnlyDownloads = false, languageTag = "zh-TW"), reread)
    }

    @Test
    fun `clearing the language removes the stored key`() {
        val store = DeviceSettingsStore(context)
        store.setLanguageTag("en")
        assertEquals("en", store.settings.value.languageTag)

        store.setLanguageTag(null)

        assertNull(store.settings.value.languageTag)
        assertNull(DeviceSettingsStore(context).settings.value.languageTag)
    }
}
