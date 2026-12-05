package org.streamofworship.android.core.device

import androidx.appcompat.app.AppCompatDelegate
import androidx.core.os.LocaleListCompat
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config

@RunWith(AndroidJUnit4::class)
@Config(sdk = [32])
class AppLanguageTest {
    @After
    fun reset() {
        AppCompatDelegate.setApplicationLocales(LocaleListCompat.getEmptyLocaleList())
    }

    @Test
    fun `applying a tag overrides the application locales`() {
        AppLanguage.apply("zh-TW")

        assertEquals("zh-TW", AppCompatDelegate.getApplicationLocales().toLanguageTags())
    }

    @Test
    fun `applying null returns to the system default`() {
        AppLanguage.apply("en")
        assertEquals("en", AppCompatDelegate.getApplicationLocales().toLanguageTags())

        AppLanguage.apply(null)

        assertEquals("", AppCompatDelegate.getApplicationLocales().toLanguageTags())
    }

    @Test
    fun `options resolve from stored tags`() {
        assertEquals(AppLanguageOption.System, AppLanguageOption.fromTag(null))
        assertEquals(AppLanguageOption.English, AppLanguageOption.fromTag("en"))
        assertEquals(AppLanguageOption.TraditionalChinese, AppLanguageOption.fromTag("zh-TW"))
        assertEquals(AppLanguageOption.System, AppLanguageOption.fromTag("fr"))
    }
}
