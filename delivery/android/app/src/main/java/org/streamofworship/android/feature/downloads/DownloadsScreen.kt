package org.streamofworship.android.feature.downloads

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
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import org.streamofworship.android.R
import org.streamofworship.android.core.design.SowConfirm
import org.streamofworship.android.core.design.SowEmptyState
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowPageHead
import org.streamofworship.android.core.design.SowRow
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.feature.worship.WorshipViewModel
import java.util.Locale

@Composable
fun DownloadsScreen(
    copies: List<WorshipCopy>,
    onRemove: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    var pending by rememberSaveable { mutableStateOf<String?>(null) }
    Column(modifier = modifier.fillMaxSize().testTag("downloads-screen")) {
        SowPageHead(
            title = stringResource(R.string.downloads_title),
            subtitle = stringResource(R.string.downloads_subtitle),
        )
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
    LaunchedEffect(Unit) { worship.checkCopies() }
    DownloadsScreen(
        copies = state.copies.ready,
        onRemove = { worship.remove(it) },
    )
}

private fun gb(bytes: Long): String = String.format(Locale.US, "%.1f", bytes / 1_000_000_000.0)
