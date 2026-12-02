package org.streamofworship.android.core.design

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.lifecycle.viewmodel.compose.viewModel
import org.streamofworship.android.core.navigation.SowBottomNavDestinations
import org.streamofworship.android.core.navigation.SowNavGraph
import org.streamofworship.android.core.navigation.SowRoute
import org.streamofworship.android.core.session.AuthState
import org.streamofworship.android.feature.auth.AuthenticatedAppGate
import org.streamofworship.android.feature.auth.rememberAuthController
import org.streamofworship.android.feature.worship.WorshipScreen
import org.streamofworship.android.feature.worship.WorshipViewModel
import org.streamofworship.android.feature.worship.accountId

@Composable
fun SowApp() {
    SowTheme {
        val authController = rememberAuthController()
        val authState by authController.authState.collectAsState()
        val context = LocalContext.current.applicationContext
        val worship = viewModel { WorshipViewModel(context, authController) }
        val worshipState by worship.state.collectAsState()
        val account = authState.accountId()
        if (account == null) {
            AuthenticatedAppGate(authController = authController, restoreOnEntry = false) {}
        } else {
            key(account) {
                val navController = rememberNavController()
                val backStackEntry by navController.currentBackStackEntryAsState()
                val offline = authState is AuthState.Offline
                val startRoute = remember { if (offline) SowRoute.Worship else SowRoute.Songsets }
                val selected = backStackEntry?.destination?.route ?: startRoute.pattern
                SowShell(
                    selectedRoutePattern = selected,
                    showBottomBar = !offline && !(selected == SowRoute.Worship.pattern && worshipState.showController),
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
                    if (offline) {
                        WorshipScreen(worship, signOut = authController::signOut)
                    } else {
                        SowNavGraph(
                            navController = navController,
                            authController = authController,
                            modifier = Modifier.fillMaxSize(),
                            startRoute = startRoute,
                            worshipContent = { WorshipScreen(worship) },
                        )
                    }
                }
            }
        }
    }
}

@Composable
fun SowShell(
    modifier: Modifier = Modifier,
    selectedRoutePattern: String = "songsets",
    onNavigate: (SowRoute) -> Unit = {},
    showBottomBar: Boolean = true,
    content: @Composable () -> Unit = { SowNavGraph(Modifier.fillMaxSize()) },
) {
    Scaffold(
        modifier = modifier.testTag("sow-shell"),
        containerColor = MaterialTheme.colorScheme.background,
        bottomBar = {
            if (showBottomBar) {
                NavigationBar(
                    containerColor = MaterialTheme.colorScheme.surface,
                    tonalElevation = 0.dp,
                ) {
                    SowBottomNavDestinations.forEach { destination ->
                        SowNavigationBarItem(
                            selected = destination.route.pattern == selectedRoutePattern,
                            label = destination.route.title,
                            icon = { Icon(destination.icon, contentDescription = null) },
                            onClick = { onNavigate(destination.route) },
                        )
                    }
                }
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

@Composable
private fun RowScope.SowNavigationBarItem(
    selected: Boolean,
    label: String,
    icon: @Composable () -> Unit,
    onClick: () -> Unit,
) {
    NavigationBarItem(
        selected = selected,
        onClick = onClick,
        icon = icon,
        label = { Text(label) },
    )
}
