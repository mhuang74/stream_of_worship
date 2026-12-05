package org.streamofworship.android.core.device

import androidx.annotation.StringRes
import androidx.appcompat.app.AppCompatDelegate
import androidx.core.os.LocaleListCompat
import org.streamofworship.android.R

enum class AppLanguageOption(val tag: String?, @StringRes val labelRes: Int) {
    System(null, R.string.settings_language_system),
    English("en", R.string.settings_language_english),
    TraditionalChinese("zh-TW", R.string.settings_language_traditional_chinese),
    ;

    companion object {
        fun fromTag(tag: String?): AppLanguageOption = entries.firstOrNull { it.tag == tag } ?: System
    }
}

object AppLanguage {
    fun apply(tag: String?) {
        AppCompatDelegate.setApplicationLocales(
            LocaleListCompat.forLanguageTags(tag.orEmpty()),
        )
    }
}
