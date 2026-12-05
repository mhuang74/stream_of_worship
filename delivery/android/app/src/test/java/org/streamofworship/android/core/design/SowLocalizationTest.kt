package org.streamofworship.android.core.design

import android.content.Context
import android.content.res.Configuration
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.streamofworship.android.core.device.DeviceSettings
import org.streamofworship.android.core.serve.ServingState
import org.streamofworship.android.feature.auth.LoginScreen
import org.streamofworship.android.feature.downloads.DownloadsScreen
import org.streamofworship.android.feature.settings.SettingsScreen
import java.util.Locale

@RunWith(AndroidJUnit4::class)
class SowLocalizationTest {
    @get:Rule
    val composeRule = createComposeRule()

    private val traditionalChinese: Context = traditionalChineseContext()

    @Test
    fun `shell tabs are localized`() {
        composeRule.setContent {
            Chinese {
                SowShell {
                    Text("content")
                }
            }
        }

        composeRule.onNodeWithText("敬拜").assertIsDisplayed()
        composeRule.onNodeWithText("下載").assertIsDisplayed()
        composeRule.onNodeWithText("設定").assertIsDisplayed()
    }

    @Test
    fun `login screen is localized`() {
        composeRule.setContent {
            Chinese {
                LoginScreen(loading = false, formError = null, onSubmit = { _, _ -> }, onRegisterClick = {})
            }
        }

        composeRule.onNodeWithText("電子郵件").assertIsDisplayed()
        composeRule.onNodeWithText("密碼").assertIsDisplayed()
        composeRule.onNodeWithText("建立帳號").assertIsDisplayed()
        composeRule.onAllNodesWithText("登入").assertCountEquals(2)
    }

    @Test
    fun `downloads screen is localized`() {
        composeRule.setContent {
            Chinese {
                DownloadsScreen(
                    copies = emptyList(),
                    serving = ServingState(),
                    onStartServing = {},
                    onStopServing = {},
                    onRemove = {},
                )
            }
        }

        composeRule.onNodeWithText("還沒有離線副本").assertIsDisplayed()
    }

    @Test
    fun `settings screen is localized`() {
        composeRule.setContent {
            Chinese {
                SettingsScreen(
                    settings = DeviceSettings(),
                    accountLabel = "Tester",
                    onLanguageTag = {},
                    onKeepAwakeChange = {},
                    onWifiOnlyDownloadsChange = {},
                    onSignOut = {},
                )
            }
        }

        composeRule.onNodeWithText("播放與 App 偏好設定").assertIsDisplayed()
        composeRule.onNodeWithText("保持螢幕開啟").assertIsDisplayed()
        composeRule.onNodeWithText("跟隨系統").assertIsDisplayed()
        composeRule.onAllNodesWithText("語言").assertCountEquals(2)
    }

    @Composable
    private fun Chinese(content: @Composable () -> Unit) {
        CompositionLocalProvider(
            LocalContext provides traditionalChinese,
            LocalConfiguration provides traditionalChinese.resources.configuration,
        ) {
            SowTheme { content() }
        }
    }

    private fun traditionalChineseContext(): Context {
        val locale = Locale.forLanguageTag("zh-TW")
        val configuration =
            Configuration(ApplicationProvider.getApplicationContext<Context>().resources.configuration)
                .apply {
                    setLocale(locale)
                    setLayoutDirection(locale)
                }
        return ApplicationProvider.getApplicationContext<Context>().createConfigurationContext(configuration)
    }
}
