package org.streamofworship.android.core.navigation

object SowNavigation {
    /** Both online and offline cold starts land on Worship. */
    val startDestination: SowRoute = SowRoute.Worship

    fun showTabBar(
        selectedRoutePattern: String,
        fullScreen: Boolean,
    ): Boolean = !(selectedRoutePattern == SowRoute.Worship.pattern && fullScreen)
}
