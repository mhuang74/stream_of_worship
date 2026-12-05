package org.streamofworship.android.feature.render

import android.content.Context
import android.content.res.Configuration
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToNode
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.test.TestScope
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.streamofworship.android.R
import org.streamofworship.android.core.design.SowTheme
import org.streamofworship.android.data.offline.FileOfflineCacheRepository
import org.streamofworship.android.data.render.RenderJobStatus
import java.util.Locale

@RunWith(AndroidJUnit4::class)
class RenderScreenTest {
    @get:Rule
    val composeRule = createComposeRule()

    @get:Rule
    val temporaryFolder = TemporaryFolder()

    private val traditionalChinese: Context = traditionalChineseContext()

    @Test
    fun `screen renders render form and validates empty outputs`() {
        val scope = TestScope()
        val viewModel = RenderViewModel("set-1", FakeRenderSongsetsRepository(), FakeRenderRepository(), scope = scope)

        composeRule.setContent {
            SowTheme {
                RenderScreen(viewModel = viewModel, onBack = {})
            }
        }
        composeRule.waitForIdle()
        scope.testScheduler.advanceUntilIdle()
        composeRule.waitForIdle()

        composeRule.onNodeWithTag("render-screen").assertIsDisplayed()
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasText("Output Options"))
        composeRule.onNodeWithText("Output Options").assertIsDisplayed()
        composeRule.onAllNodesWithText("耶和華是我的牧者").assertCountEquals(1)
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasTestTag("render-audio-toggle"))
        composeRule.onNodeWithTag("render-audio-toggle").performClick()
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasTestTag("render-video-toggle"))
        composeRule.onNodeWithTag("render-video-toggle").performClick()
        composeRule.onNodeWithTag("render-validation-message").assertExists()
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasTestTag("render-start-button"))
        composeRule.onNodeWithTag("render-start-button").performClick()

        composeRule.onNodeWithTag("render-validation-message").assertExists()
        composeRule.onNodeWithText("Select audio, video, or both.").assertExists()
        assertEquals(
            R.string.render_validation_outputs,
            viewModel.uiState.value.validationMessageRes,
        )
    }

    @Test
    fun `completed render surfaces artifacts without playback controls`() {
        val scope = TestScope()
        val render =
            FakeRenderRepository(
                jobs = mutableListOf(job("job-1", RenderJobStatus.Completed)),
            )
        val offlineRepository =
            FileOfflineCacheRepository(
                temporaryFolder.newFile("artifacts.json").toPath(),
                ioDispatcher = kotlinx.coroutines.test.UnconfinedTestDispatcher(),
            )
        var backed = false
        val viewModel = RenderViewModel("set-1", FakeRenderSongsetsRepository(), render, offlineRepository, scope)

        composeRule.setContent {
            SowTheme {
                RenderScreen(viewModel = viewModel, onBack = { backed = true })
            }
        }
        composeRule.waitForIdle()
        scope.testScheduler.advanceUntilIdle()
        viewModel.startPolling("job-1")
        scope.testScheduler.advanceUntilIdle()
        composeRule.waitForIdle()

        composeRule
            .onNodeWithTag("render-screen")
            .performScrollToNode(hasTestTag("render-artifact-availability"))
        composeRule.onNodeWithTag("render-artifact-availability").assertIsDisplayed()
        composeRule.onNodeWithTag("render-offline-cache-state").assertIsDisplayed()
        composeRule.onAllNodesWithText("Play").assertCountEquals(0)
        composeRule.onAllNodesWithText("Download").assertCountEquals(0)

        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasTestTag("render-done-button"))
        composeRule.onNodeWithTag("render-done-button").performClick()
        assertTrue(backed)
    }

    @Test
    fun `failed render offers retry`() {
        val scope = TestScope()
        val render = FakeRenderRepository(jobs = mutableListOf(job("job-1", RenderJobStatus.Failed)))
        val viewModel = RenderViewModel("set-1", FakeRenderSongsetsRepository(), render, scope = scope)

        composeRule.setContent {
            SowTheme {
                RenderScreen(viewModel = viewModel, onBack = {})
            }
        }
        composeRule.waitForIdle()
        scope.testScheduler.advanceUntilIdle()
        viewModel.startPolling("job-1")
        scope.testScheduler.advanceUntilIdle()
        composeRule.waitForIdle()

        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasTestTag("render-retry-button"))
        composeRule.onNodeWithTag("render-retry-button").assertIsDisplayed()
        composeRule.onNodeWithTag("render-retry-button").performClick()
        scope.testScheduler.runCurrent()

        assertEquals(1, render.createCalls)
    }

    @Test
    fun `render form is localized in traditional chinese`() {
        val scope = TestScope()
        val viewModel = RenderViewModel("set-1", FakeRenderSongsetsRepository(), FakeRenderRepository(), scope = scope)

        composeRule.setContent {
            Chinese {
                RenderScreen(viewModel = viewModel, onBack = {})
            }
        }
        composeRule.waitForIdle()
        scope.testScheduler.advanceUntilIdle()
        composeRule.waitForIdle()

        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasText("輸出選項"))
        composeRule.onNodeWithText("輸出選項").assertIsDisplayed()
        composeRule.onNodeWithText("音訊（MP3）").assertIsDisplayed()
        composeRule.onNodeWithText("影片（MP4）").assertIsDisplayed()
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasText("影片設定"))
        composeRule.onNodeWithText("影片設定").assertIsDisplayed()
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasText("範本"))
        composeRule.onNodeWithText("範本").assertIsDisplayed()
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasText("標題卡"))
        composeRule.onNodeWithText("標題卡").assertIsDisplayed()
        composeRule.onNodeWithTag("render-screen").performScrollToNode(hasText("開始渲染"))
        composeRule.onNodeWithText("開始渲染").assertIsDisplayed()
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
