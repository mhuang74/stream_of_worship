package org.streamofworship.android.feature.downloads

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import org.streamofworship.android.R
import org.streamofworship.android.core.design.BadgeTone
import org.streamofworship.android.core.design.SowBadge
import org.streamofworship.android.core.design.SowConfirm
import org.streamofworship.android.core.design.SowEmptyState
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowPageHead
import org.streamofworship.android.core.design.SowPanel
import org.streamofworship.android.core.design.SowRow
import org.streamofworship.android.core.serve.Serving
import org.streamofworship.android.core.serve.ServingState
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.feature.worship.WorshipViewModel
import org.streamofworship.android.feature.worship.gb

@Composable
internal fun DownloadsScreen(
    copies: List<WorshipCopy>,
    serving: ServingState,
    onStartServing: () -> Unit,
    onStopServing: () -> Unit,
    onRemove: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    var pending by rememberSaveable { mutableStateOf<String?>(null) }
    Column(modifier = modifier.fillMaxSize().testTag("downloads-screen")) {
        SowPageHead(
            title = stringResource(R.string.downloads_title),
            subtitle = stringResource(R.string.downloads_subtitle),
        )
        SowPanel(
            title = stringResource(R.string.downloads_serve_title),
            subtitle =
                serving.url?.let { stringResource(R.string.downloads_serve_address, it) }
                    ?: stringResource(R.string.downloads_serve_off_note),
            badge = {
                SowBadge(
                    text = stringResource(if (serving.running) R.string.downloads_serve_on else R.string.downloads_serve_off),
                    tone = if (serving.running) BadgeTone.Ok else BadgeTone.Muted,
                )
            },
            action = {
                SowGhostButton(
                    text = stringResource(if (serving.running) R.string.downloads_serve_stop else R.string.downloads_serve_start),
                    onClick = if (serving.running) onStopServing else onStartServing,
                    small = true,
                    modifier = Modifier.testTag("downloads-serve-toggle"),
                )
            },
            modifier = Modifier.padding(horizontal = 16.dp),
        ) {}
        if (copies.isEmpty()) {
            Box(Modifier.padding(horizontal = 16.dp)) {
                SowEmptyState(
                    title = stringResource(R.string.downloads_empty_title),
                    message = stringResource(R.string.downloads_empty_message),
                )
            }
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
                verticalArrangement = Arrangement.spacedBy(0.dp),
            ) {
                items(copies, key = { it.render.songsetId }) { copy ->
                    SowRow(
                        label = copy.render.title,
                        note = stringResource(R.string.downloads_copy_meta, gb(copy.videoBytes + copy.chaptersBytes)),
                        trailing = {
                            SowGhostButton(
                                text = stringResource(R.string.downloads_remove),
                                onClick = { pending = copy.render.songsetId },
                                small = true,
                                modifier = Modifier.testTag("downloads-remove-${copy.render.songsetId}"),
                            )
                        },
                    )
                }
            }
        }
    }
    pending?.let { songsetId ->
        SowConfirm(
            title = stringResource(R.string.downloads_remove_title),
            body = stringResource(R.string.downloads_remove_body),
            confirmLabel = stringResource(R.string.downloads_remove),
            onConfirm = {
                pending = null
                onRemove(songsetId)
            },
            onDismiss = { pending = null },
        )
    }
}

@Composable
internal fun DownloadsRoute(worship: WorshipViewModel) {
    val state by worship.state.collectAsState()
    val serving by Serving.state.collectAsState()
    val context = LocalContext.current
    // The service starts either way; the permission only decides whether its notification shows.
    val notificationPermission =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { Serving.start(context) }
    LaunchedEffect(Unit) { worship.checkCopies() }
    DownloadsScreen(
        copies = state.copies.ready,
        serving = serving,
        onStartServing = {
            val needsPermission =
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                    ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) !=
                    PackageManager.PERMISSION_GRANTED
            if (needsPermission) notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS) else Serving.start(context)
        },
        onStopServing = { Serving.stop(context) },
        onRemove = { worship.remove(it) },
    )
}
