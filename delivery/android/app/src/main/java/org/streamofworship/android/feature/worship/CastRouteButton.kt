package org.streamofworship.android.feature.worship

import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.unit.dp
import androidx.mediarouter.app.MediaRouteButton
import com.google.android.gms.cast.framework.CastButtonFactory

/**
 * The Cast route picker. One instance per surface that offers it — the console header and the
 * readiness sheet's `Reconnect` fix — so the picker is never a hidden dependency of a dialog.
 */
@Composable
internal fun CastRouteButton(modifier: Modifier = Modifier.size(52.dp)) {
    AndroidView(
        factory = { context ->
            MediaRouteButton(context).also {
                it.contentDescription = "Choose a Cast TV"
                CastButtonFactory.setUpMediaRouteButton(context, castExecutor, it)
            }
        },
        modifier = modifier,
    )
}
