package org.streamofworship.android.core.navigation

import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import org.streamofworship.android.core.config.AppConfig
import org.streamofworship.android.core.device.DeviceSettings
import org.streamofworship.android.core.device.ShieldState
import org.streamofworship.android.core.network.SowApiClientFactory
import org.streamofworship.android.core.session.AndroidSecureSessionCookieStore
import org.streamofworship.android.core.session.AuthController
import org.streamofworship.android.data.offline.FileOfflineCacheRepository
import org.streamofworship.android.data.render.HttpRenderRepository
import org.streamofworship.android.data.render.RenderApi
import org.streamofworship.android.data.songsets.HttpSongsetsRepository
import org.streamofworship.android.data.songsets.SongsetsApi
import org.streamofworship.android.feature.auth.LoginScreen
import org.streamofworship.android.feature.auth.rememberAuthController
import org.streamofworship.android.feature.downloads.DownloadsRoute
import org.streamofworship.android.feature.render.RenderScreen
import org.streamofworship.android.feature.render.RenderViewModel
import org.streamofworship.android.feature.settings.SettingsScreen
import org.streamofworship.android.feature.worship.WorshipScreen
import org.streamofworship.android.feature.worship.WorshipViewModel

@Composable
internal fun SowNavGraph(
    worship: WorshipViewModel,
    settings: DeviceSettings,
    accountLabel: String,
    onLanguageTag: (String?) -> Unit,
    onKeepAwake: (Boolean) -> Unit,
    onWifiOnlyDownloads: (Boolean) -> Unit,
    shield: ShieldState,
    setActive: Boolean,
    onArmShield: () -> Unit,
    onDisarmShield: () -> Unit,
    onOpenShieldAccess: () -> Unit,
    authController: AuthController?,
    onSignOut: () -> Unit,
    modifier: Modifier = Modifier,
    navController: NavHostController = rememberNavController(),
    startRoute: SowRoute = SowNavigation.startDestination,
) {
    NavHost(
        navController = navController,
        startDestination = startRoute.pattern,
        modifier = modifier,
    ) {
        composable(SowRoute.Worship.pattern) {
            WorshipScreen(
                worship,
                onRender = { navController.navigate(SowRoute.Render.createRoute(it)) },
            )
        }
        composable(SowRoute.Downloads.pattern) { DownloadsRoute(worship) }
        composable(SowRoute.Settings.pattern) {
            SettingsScreen(
                settings = settings,
                accountLabel = accountLabel,
                onLanguageTag = onLanguageTag,
                onKeepAwakeChange = onKeepAwake,
                onWifiOnlyDownloadsChange = onWifiOnlyDownloads,
                onSignOut = onSignOut,
                shield = shield,
                setActive = setActive,
                onArmShield = onArmShield,
                onDisarmShield = onDisarmShield,
                onOpenShieldAccess = onOpenShieldAccess,
            )
        }
        composable(SowRoute.Render.pattern) { backStackEntry ->
            val songsetId = backStackEntry.arguments?.getString("songsetId").orEmpty()
            val dependencies = rememberRenderDependencies(authController)
            val viewModel =
                remember(
                    songsetId,
                    dependencies.songsetsRepository,
                    dependencies.renderRepository,
                    dependencies.offlineCacheRepository,
                ) {
                    RenderViewModel(
                        songsetId = songsetId,
                        songsetsRepository = dependencies.songsetsRepository,
                        renderRepository = dependencies.renderRepository,
                        offlineCacheRepository = dependencies.offlineCacheRepository,
                    )
                }
            RenderScreen(viewModel = viewModel, onBack = { navController.popBackStack() })
        }
        composable(SowRoute.Login.pattern) {
            val controller = authController ?: rememberAuthController()
            LoginScreen(
                loading = false,
                formError = null,
                onSubmit = controller::signIn,
                onRegisterClick = {},
            )
        }
    }
}

private data class RenderDependencies(
    val songsetsRepository: HttpSongsetsRepository,
    val renderRepository: HttpRenderRepository,
    val offlineCacheRepository: FileOfflineCacheRepository,
)

@Composable
private fun rememberRenderDependencies(authController: AuthController? = null): RenderDependencies {
    val context = LocalContext.current.applicationContext
    return remember(context, authController) {
        val cookieStore = AndroidSecureSessionCookieStore(context)
        val client =
            SowApiClientFactory.create(
                config = AppConfig.fromBuildConfig(),
                cookieStore = cookieStore,
                onUnauthorized = authController?.let { controller -> { controller.onSessionExpired() } },
                sessionState = authController?.let { controller -> { controller.authState.value } },
            )
        RenderDependencies(
            songsetsRepository = HttpSongsetsRepository(client.create<SongsetsApi>()),
            renderRepository = HttpRenderRepository(client.create<RenderApi>()),
            offlineCacheRepository = FileOfflineCacheRepository(context),
        )
    }
}
