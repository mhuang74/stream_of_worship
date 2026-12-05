package org.streamofworship.android.core.device

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

data class DeviceSettings(
    val keepAwake: Boolean = true,
    val wifiOnlyDownloads: Boolean = true,
    val languageTag: String? = null,
)

class DeviceSettingsStore(context: Context) {
    private val preferences =
        context.applicationContext.getSharedPreferences(PREFERENCES_NAME, Context.MODE_PRIVATE)
    private val mutableSettings = MutableStateFlow(read())

    val settings: StateFlow<DeviceSettings> = mutableSettings.asStateFlow()

    fun setKeepAwake(value: Boolean) {
        preferences.edit().putBoolean(KEY_KEEP_AWAKE, value).apply()
        mutableSettings.value = mutableSettings.value.copy(keepAwake = value)
    }

    fun setWifiOnlyDownloads(value: Boolean) {
        preferences.edit().putBoolean(KEY_WIFI_ONLY_DOWNLOADS, value).apply()
        mutableSettings.value = mutableSettings.value.copy(wifiOnlyDownloads = value)
    }

    fun setLanguageTag(tag: String?) {
        val stored = tag?.takeIf { it.isNotBlank() }
        val editor = preferences.edit()
        if (stored == null) editor.remove(KEY_LANGUAGE_TAG) else editor.putString(KEY_LANGUAGE_TAG, stored)
        editor.apply()
        mutableSettings.value = mutableSettings.value.copy(languageTag = stored)
    }

    private fun read(): DeviceSettings {
        val defaults = DeviceSettings()
        return DeviceSettings(
            keepAwake = preferences.getBoolean(KEY_KEEP_AWAKE, defaults.keepAwake),
            wifiOnlyDownloads = preferences.getBoolean(KEY_WIFI_ONLY_DOWNLOADS, defaults.wifiOnlyDownloads),
            languageTag = preferences.getString(KEY_LANGUAGE_TAG, null)?.takeIf { it.isNotBlank() },
        )
    }

    companion object {
        const val PREFERENCES_NAME = "sow_device_settings"
        private const val KEY_KEEP_AWAKE = "keep_awake"
        private const val KEY_WIFI_ONLY_DOWNLOADS = "wifi_only_downloads"
        private const val KEY_LANGUAGE_TAG = "language_tag"
    }
}
