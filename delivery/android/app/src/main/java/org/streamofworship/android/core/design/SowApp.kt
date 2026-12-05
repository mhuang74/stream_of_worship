package org.streamofworship.android.core.design

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import org.streamofworship.android.R
import org.streamofworship.android.SowApplication
import org.streamofworship.android.core.device.AppLanguage
import org.streamofworship.android.core.device.DeviceSettingsStore
import org.streamofworship.android.core.navigation.SowNavGraph
import org.streamofworship.android.core.navigation.SowNavigation
import org.streamofworship.android.core.navigation.SowRoute
import org.streamofworship.android.core.session.AuthState
import org.streamofworship.android.feature.auth.AuthenticatedAppGate
import org.streamofworship.android.feature.auth.rememberAuthController
import org.streamofworship.android.feature.worship.WorshipViewModel
import org.streamofworship.android.feature.worship.accountId

@Composable
fun SowApp() {
    SowTheme {
        Surface(modifier = Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            val authController = rememberAuthController()
            val authState by authController.authState.collectAsState()
            val context = LocalContext.current.applicationContext
            val worship = viewModel { WorshipViewModel(context, authController) }
            val worshipState by worship.state.collectAsState()
            val deviceSettingsStore = remember(context) { DeviceSettingsStore(context) }
            val settings by deviceSettingsStore.settings.collectAsState()
            val shield = remember(context) { (context.applicationContext as SowApplication).shield }
            val shieldState by shield.state.collectAsState()
            LaunchedEffect(shield) { shield.refresh() }
            // Returning from the system access screen is the only way policy access can change.
            val lifecycleOwner = LocalLifecycleOwner.current
            DisposableEffect(lifecycleOwner, shield) {
                val observer =
                    LifecycleEventObserver { _, event ->
                        if (event == Lifecycle.Event.ON_RESUME) shield.refresh()
                    }
                lifecycleOwner.lifecycle.addObserver(observer)
                onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
            }
            val account = authState.accountId()
            // Losing the account — sign-out and an expired session alike — must not leave an
            // app-owned NONE armed behind the login gate, where no shield UI can undo it.
            LaunchedEffect(account) {
                if (account == null) shield.restore()
            }
            if (account == null) {
                AuthenticatedAppGate(authController = authController, restoreOnEntry = false) {}
            } else {
                key(account) {
                    val navController = rememberNavController()
                    val backStackEntry by navController.currentBackStackEntryAsState()
                    val selected = backStackEntry?.destination?.route ?: SowNavigation.startDestination.pattern
                    val accountLabel =
                        when (val state = authState) {
                            is AuthState.Authenticated ->
                                state.session.user.name?.takeIf { it.isNotBlank() } ?: state.session.user.email
                            is AuthState.Offline -> stringResource(R.string.settings_account_offline)
                            else -> ""
                        }
                    SowShell(
                        selectedRoutePattern = selected,
                        showBottomBar = SowNavigation.showTabBar(selected, worshipState.fullScreen),
                        onNavigate = { route ->
                            navController.navigate(route.pattern) {
                                popUpTo(navController.graph.findStartDestination().id) {
                                    saveState = true
                                }
                                launchSingleTop = true
                                restoreState = true
                            }
                        },
                    ) {
                        Box(Modifier.fillMaxSize()) {
                            SowNavGraph(
                                worship = worship,
                                settings = settings,
                                accountLabel = accountLabel,
                                onLanguageTag = { tag ->
                                    deviceSettingsStore.setLanguageTag(tag)
                                    AppLanguage.apply(tag)
                                },
                                onKeepAwake = deviceSettingsStore::setKeepAwake,
                                onWifiOnlyDownloads = deviceSettingsStore::setWifiOnlyDownloads,
                                shield = shieldState,
                                setActive = worshipState.source != null,
                                onArmShield = { shield.arm() },
                                onDisarmShield = { shield.restore() },
                                onOpenShieldAccess = { shield.openAccessSettings(context) },
                                authController = authController,
                                onSignOut = authController::signOut,
                                modifier = Modifier.fillMaxSize(),
                                navController = navController,
                                startRoute = SowNavigation.startDestination,
                            )
                            SowToastHost(modifier = Modifier.align(Alignment.TopCenter).padding(top = 12.dp))
                        }
                    }
                }
            }
        }
    }
}

@Composable
fun SowShell(
    modifier: Modifier = Modifier,
    selectedRoutePattern: String = SowRoute.Worship.pattern,
    onNavigate: (SowRoute) -> Unit = {},
    showBottomBar: Boolean = true,
    content: @Composable () -> Unit = {},
) {
    Scaffold(
        modifier = modifier.testTag("sow-shell"),
        containerColor = MaterialTheme.colorScheme.background,
        bottomBar = {
            if (showBottomBar) {
                SowTabBar(selectedRoutePattern = selectedRoutePattern, onNavigate = onNavigate)
            }
        },
    ) { paddingValues ->
        Box(
            modifier =
                Modifier
                    .fillMaxSize()
                    .padding(paddingValues),
        ) {
            content()
        }
    }
}
