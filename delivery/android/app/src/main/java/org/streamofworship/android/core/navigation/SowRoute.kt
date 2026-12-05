package org.streamofworship.android.core.navigation

import androidx.annotation.StringRes
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material.icons.outlined.MusicNote
import androidx.compose.material.icons.outlined.Tune
import androidx.compose.ui.graphics.vector.ImageVector
import org.streamofworship.android.R

sealed class SowRoute(val pattern: String) {
    data object Login : SowRoute("login")
    data object Worship : SowRoute("worship")
    data object Downloads : SowRoute("downloads")
    data object Settings : SowRoute("settings")
    data object Render : SowRoute("render/{songsetId}")

    companion object {
        /** Evaluated on demand: eager initialization would capture nested objects mid-`<clinit>`. */
        val all: List<SowRoute>
            get() = listOf(Login, Worship, Downloads, Settings, Render)
    }
}

data class BottomNavDestination(
    val route: SowRoute,
    val icon: ImageVector,
    @StringRes val labelRes: Int,
)

val SowBottomNavDestinations =
    listOf(
        BottomNavDestination(SowRoute.Worship, Icons.Outlined.MusicNote, R.string.tab_worship),
        BottomNavDestination(SowRoute.Downloads, Icons.Outlined.Download, R.string.tab_downloads),
        BottomNavDestination(SowRoute.Settings, Icons.Outlined.Tune, R.string.tab_settings),
    )

fun SowRoute.Render.createRoute(songsetId: String): String = "render/${songsetId.encodeRouteSegment()}"

private fun String.encodeRouteSegment(): String =
    replace("%", "%25").replace("/", "%2F").replace("?", "%3F").replace("#", "%23")
