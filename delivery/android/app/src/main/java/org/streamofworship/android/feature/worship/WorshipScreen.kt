package org.streamofworship.android.feature.worship

import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.activity.compose.BackHandler
import androidx.annotation.OptIn
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.PlayerView
import androidx.mediarouter.app.MediaRouteButton
import com.google.android.gms.cast.framework.CastButtonFactory
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipRender
import org.streamofworship.android.data.playback.PlaybackManifest
import org.streamofworship.android.feature.player.configureSowPlayerView
import java.util.Locale

@Composable
internal fun WorshipScreen(viewModel: WorshipViewModel, signOut: (() -> Unit)? = null) {
    val state by viewModel.state.collectAsState()
    val source = state.source
    if (source != null && state.showController) {
        BackHandler { viewModel.showController(false) }
        WorshipController(source, state.online, viewModel)
    } else {
        WorshipCatalog(state, viewModel, signOut)
    }
}

@Composable
private fun WorshipCatalog(state: WorshipState, viewModel: WorshipViewModel, signOut: (() -> Unit)?) {
    var readiness by rememberSaveable { mutableStateOf(false) }
    var removal by rememberSaveable { mutableStateOf<String?>(null) }
    val copies = state.copies.ready.associateBy { it.render.songsetId }
    val pending = state.copies.pending.associateBy { it.render.songsetId }
    val rendered = state.rendered.associateBy { it.songsetId }
    val all = state.all && state.online
    val rows = if (all) state.rendered else state.copies.ready.map { it.render }
    val statusRows = (state.copies.pending.map { it.render } + state.rendered.filter {
        it.songsetId in state.requestingDownload
    }).distinctBy { it.songsetId }.filter { download -> rows.none { it.songsetId == download.songsetId } }
    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth().padding(top = 12.dp)) {
                Text("Worship", style = MaterialTheme.typography.headlineMedium, modifier = Modifier.weight(1f))
                TextButton(onClick = { viewModel.checkCopies(); readiness = true }) { Text("Readiness check") }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = !all, onClick = { viewModel.showAll(false) }, label = { Text("Ready for Offline Worship") })
                FilterChip(selected = all, onClick = { viewModel.showAll(true) }, enabled = state.online, label = { Text("All") })
            }
            if (state.source != null) {
                Button(onClick = { viewModel.showController(true) }) { Text("Return to Worship") }
            }
            if (!state.online) {
                Text("Offline Copies are available on this phone.")
                if (signOut != null) {
                    Row {
                        TextButton(onClick = viewModel::reconnect) { Text("Reconnect") }
                        TextButton(onClick = signOut) { Text("Sign out") }
                    }
                }
            } else {
                TextButton(onClick = { viewModel.loadPage(reset = true) }, enabled = !state.loadingPage) { Text("Refresh") }
            }
            if (state.preparing) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth().semantics { contentDescription = "Opening selected Render" })
            }
            state.error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            state.catalogError?.takeIf { state.online }?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        }
        if (rows.isEmpty() && (!all || !state.loadingPage)) {
            item { Text(if (all) "No rendered Songsets." else "No Offline Copies yet.") }
        }
        items(rows + statusRows, key = { it.songsetId }) { render ->
            val id = render.songsetId
            val copy = copies[id]
            val latest = rendered[id]
            val download = pending[id]
            val requesting = id in state.requestingDownload
            Card(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(render.title, style = MaterialTheme.typography.titleLarge)
                    if (copy != null) Text("Ready for Offline Worship", style = MaterialTheme.typography.bodyMedium)
                    if (download?.error != null) Text(download.error, color = MaterialTheme.colorScheme.error)
                    if ((download != null && download.error == null) || requesting) {
                        val percent = download?.progress
                        Text(if (percent == null) "Downloading…" else "Downloading · $percent%")
                        if (percent == null) LinearProgressIndicator(Modifier.fillMaxWidth())
                        else LinearProgressIndicator(progress = { percent / 100f }, modifier = Modifier.fillMaxWidth())
                    }
                    if (copy != null || latest != null && state.online) {
                        Button(onClick = { viewModel.chooseVersion(id) }, enabled = !state.preparing && state.source == null) {
                            Text("Start Worship")
                        }
                    }
                    val canDownload = state.online && !requesting && (download == null || download.error != null)
                    val update = latest?.takeIf { it.jobId != copy?.render?.jobId }
                    val target = download?.takeIf { it.error != null }?.let { update ?: it.render } ?: update
                    if (canDownload && target != null) {
                        OutlinedButton(onClick = { viewModel.download(target) }) {
                            Text(when {
                                download?.error != null -> "Retry download"
                                copy != null -> "Download Latest Render"
                                else -> "Download for Offline"
                            })
                        }
                    }
                    if (download != null || requesting) {
                        TextButton(onClick = { viewModel.remove(id, keepReady = true) }) {
                            Text(if (download?.error == null) "Cancel download" else "Dismiss download error")
                        }
                    }
                    if (copy != null) {
                        TextButton(onClick = { removal = id }) { Text("Remove Offline Copy") }
                    }
                }
            }
        }
        if (state.loadingPage && all) item { LinearProgressIndicator(Modifier.fillMaxWidth()) }
        if (all && state.more && !state.loadingPage) {
            item { OutlinedButton(onClick = { viewModel.loadPage() }) { Text("Load more Songsets") } }
        }
        item { Spacer(Modifier.size(8.dp)) }
    }

    state.choice?.let { choice ->
        AlertDialog(
            onDismissRequest = viewModel::dismissChoice,
            title = { Text("Choose a Render") },
            text = { Text("A newer Lyrics Video is available for ${choice.latest.title}.") },
            confirmButton = {
                TextButton(onClick = { viewModel.start(choice.latest) }, enabled = state.online) { Text("Latest Render") }
            },
            dismissButton = {
                TextButton(onClick = { viewModel.start(choice.downloaded.render, choice.downloaded) }) { Text("Downloaded version") }
            },
        )
    }
    removal?.let { id ->
        AlertDialog(
            onDismissRequest = { removal = null },
            title = { Text("Remove Offline Copy?") },
            text = { Text(copies[id]?.render?.title.orEmpty()) },
            confirmButton = {
                TextButton(onClick = { viewModel.remove(id); removal = null }) { Text("Remove") }
            },
            dismissButton = { TextButton(onClick = { removal = null }) { Text("Cancel") } },
        )
    }
    if (readiness) ReadinessCheck(state.copies.ready, viewModel.playback, onClose = { readiness = false })
}

@Composable
private fun ReadinessCheck(copies: List<WorshipCopy>, playback: WorshipPlayback, onClose: () -> Unit) {
    val discovery by playback.discovery.collectAsState()
    val context = LocalContext.current
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text("Readiness check") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(if (copies.isEmpty()) "Offline Copies · None ready" else "Offline Copies · ${copies.size} ready")
                Text(when (discovery) {
                    TvDiscovery.Checking -> "Cast TV · Checking"
                    TvDiscovery.Available -> "Cast TV · Available"
                    TvDiscovery.None -> "Cast TV · No devices found"
                    TvDiscovery.Unsupported -> "Cast TV · Unavailable on this phone"
                })
                OutlinedButton(onClick = { openDoNotDisturb(context) }) { Text("Do Not Disturb settings") }
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text("Done") } },
    )
}

private fun openDoNotDisturb(context: Context) {
    val actions = listOf("android.settings.ZEN_MODE_SETTINGS", Settings.ACTION_ZEN_MODE_PRIORITY_SETTINGS, Settings.ACTION_SETTINGS)
    for (action in actions) {
        if (runCatching { context.startActivity(Intent(action)) }.isSuccess) return
    }
}

@Composable
@OptIn(UnstableApi::class)
private fun WorshipController(source: WorshipSource, online: Boolean, viewModel: WorshipViewModel) {
    val playback = viewModel.playback
    val transport by playback.transport.collectAsState()
    val player by playback.localPlayer.collectAsState()
    val discovery by playback.discovery.collectAsState()
    val castConnected by playback.castConnected.collectAsState()
    val view = LocalView.current
    DisposableEffect(view) {
        val previous = view.keepScreenOn
        view.keepScreenOn = true
        onDispose { view.keepScreenOn = previous }
    }
    var confirmStopped by rememberSaveable { mutableStateOf(false) }
    var jumpPicker by rememberSaveable { mutableStateOf(false) }
    val phone = transport.output == PlaybackOutput.Phone
    val tv = transport.output == PlaybackOutput.Tv
    val controls = (phone || tv) && !transport.busy
    val manifest = source.manifest
    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                TextButton(onClick = { viewModel.showController(false) }) { Text("‹ Worship") }
                Spacer(Modifier.weight(1f))
                if (phone && online && discovery in listOf(TvDiscovery.Available, TvDiscovery.None)) {
                    if (castConnected) {
                        TextButton(onClick = playback::playOnTv, enabled = !transport.busy) { Text("Play on TV") }
                    } else {
                        CastButton()
                    }
                }
            }
            Text(source.render.title, style = MaterialTheme.typography.headlineSmall)
            val output = when (transport.output) {
                PlaybackOutput.Phone -> if (source.copy == null) "Playing on phone" else "On phone · Offline Copy"
                PlaybackOutput.Transferring -> "Connecting playback to ${transport.tvName ?: "TV"}…"
                PlaybackOutput.Tv -> "Casting to ${transport.tvName ?: "TV"}"
                PlaybackOutput.Reconnecting -> "Reconnecting to ${transport.tvName ?: "TV"}…"
                PlaybackOutput.HandBack -> "Ready to resume on phone"
            }
            Text(output, style = MaterialTheme.typography.bodyMedium)
        }
        if (phone) {
            item {
                AndroidView(
                    factory = { PlayerView(it) },
                    update = { it.configureSowPlayerView(player, useController = false) },
                    onRelease = { it.player = null },
                    modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f),
                )
            }
        }
        item {
            val chapter = manifest.worshipChapterAt(transport.position)
            chapter?.let { Text(it.title, style = MaterialTheme.typography.titleMedium) }
            val current = manifest.currentCueAt(transport.position)
            val next = manifest.nextCueAt(transport.position)
            Text(current?.text ?: "—", style = MaterialTheme.typography.headlineSmall)
            next?.let { Text("Next · ${it.text}", style = MaterialTheme.typography.bodyLarge) }
        }
        item {
            PositionScrubber(transport, controls, playback::seek)
            if (controls || phone || tv) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { playback.seek(transport.position - 10_000) },
                        enabled = controls,
                        modifier = Modifier.weight(1f).heightIn(min = 52.dp),
                    ) { Text("−10 sec") }
                    Button(
                        onClick = playback::togglePlayback,
                        enabled = controls,
                        modifier = Modifier.weight(1.2f).heightIn(min = 52.dp),
                    ) { Text(if (transport.playing) "Pause" else "Resume") }
                    OutlinedButton(
                        onClick = { playback.seek(transport.position + 10_000) },
                        enabled = controls,
                        modifier = Modifier.weight(1f).heightIn(min = 52.dp),
                    ) { Text("+10 sec") }
                }
                OutlinedButton(
                    onClick = { jumpPicker = true },
                    enabled = controls,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
                ) { Text("Jump to cue") }
            }
            if (tv) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { playback.changeTvVolume(-0.05) }, modifier = Modifier.heightIn(min = 48.dp)) {
                        Text("Volume −")
                    }
                    transport.tvVolume?.let { Text("$it%") }
                    OutlinedButton(onClick = { playback.changeTvVolume(0.05) }, modifier = Modifier.heightIn(min = 48.dp)) {
                        Text("Volume +")
                    }
                }
                TextButton(onClick = playback::stopCasting, enabled = !transport.busy) { Text("Stop Casting") }
            }
            transport.error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            when (transport.output) {
                PlaybackOutput.Reconnecting -> Button(onClick = { confirmStopped = true }) { Text("Resume on phone") }
                PlaybackOutput.HandBack -> Button(onClick = { playback.resumeOnPhone(false) }, enabled = !transport.busy) {
                    Text("Resume on phone")
                }
                PlaybackOutput.Phone -> {
                    if (transport.error != null) TextButton(onClick = playback::retryPhone, enabled = !transport.busy) { Text("Retry playback") }
                    TextButton(onClick = viewModel::finish, enabled = !transport.busy) { Text("End Worship") }
                }
                else -> Unit
            }
            if (transport.output == PlaybackOutput.HandBack) TextButton(onClick = viewModel::finish) { Text("End Worship") }
        }
        item { Spacer(Modifier.size(8.dp)) }
    }
    if (jumpPicker && controls) {
        JumpPicker(manifest, onClose = { jumpPicker = false }, onJump = { playback.seek(it); jumpPicker = false })
    }
    if (confirmStopped && transport.output == PlaybackOutput.Reconnecting) {
        AlertDialog(
            onDismissRequest = { confirmStopped = false },
            title = { Text("Has playback stopped on the TV?") },
            text = { Text("Check the TV before resuming on the phone. The TV may still be playing.") },
            confirmButton = {
                TextButton(onClick = { confirmStopped = false; playback.resumeOnPhone(true) }) { Text("TV has stopped") }
            },
            dismissButton = { TextButton(onClick = { confirmStopped = false }) { Text("Keep reconnecting") } },
        )
    }
}

@Composable
private fun CastButton() {
    AndroidView(
        factory = { context ->
            MediaRouteButton(context).also {
                it.contentDescription = "Choose a Cast TV"
                CastButtonFactory.setUpMediaRouteButton(context, castExecutor, it)
            }
        },
        modifier = Modifier.size(52.dp),
    )
}

@Composable
private fun PositionScrubber(transport: WorshipTransport, enabled: Boolean, onSeek: (Long) -> Unit) {
    var scrub by remember { mutableStateOf<Float?>(null) }
    val fraction = (transport.position.toDouble() / transport.duration.coerceAtLeast(1)).toFloat().coerceIn(0f, 1f)
    val elapsed = scrub?.let { (it * transport.duration).toLong() } ?: transport.position
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        Text("${formatTime(elapsed)} elapsed")
        Text("${formatTime(transport.duration - elapsed)} remaining")
    }
    Slider(
        value = scrub ?: fraction,
        onValueChange = { scrub = it },
        onValueChangeFinished = {
            scrub?.let { if (enabled) onSeek((it * transport.duration).toLong()) }
            scrub = null
        },
        enabled = enabled && transport.duration > 0,
        modifier = Modifier.semantics { contentDescription = "Playback position" },
    )
}

private enum class JumpKind(val label: String) { Song("Song"), Section("Section"), Lyric("Lyric") }

@Composable
private fun JumpPicker(manifest: PlaybackManifest, onClose: () -> Unit, onJump: (Long) -> Unit) {
    var kind by rememberSaveable { mutableStateOf(JumpKind.Song) }
    val kinds = JumpKind.entries.filter {
        when (it) {
            JumpKind.Song -> true
            JumpKind.Section -> manifest.chapters.any { chapter -> chapter.sections.isNotEmpty() }
            JumpKind.Lyric -> manifest.chapters.any { chapter -> chapter.lines.isNotEmpty() }
        }
    }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text("Jump to cue") },
        text = {
            Column {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    kinds.forEach { tab ->
                        FilterChip(selected = kind == tab, onClick = { kind = tab }, label = { Text(tab.label) })
                    }
                }
                LazyColumn(Modifier.heightIn(max = 370.dp)) {
                    manifest.chapters.forEach { chapter ->
                        val entries = when (kind) {
                            JumpKind.Song -> listOf(chapter.title to chapter.startMillis)
                            JumpKind.Section -> chapter.sections.map { it.label to it.startMillis }
                            JumpKind.Lyric -> chapter.lines.map { it.text to it.startMillis }
                        }
                        if (entries.isNotEmpty() && kind != JumpKind.Song) {
                            item { Text(chapter.title, style = MaterialTheme.typography.titleSmall, modifier = Modifier.padding(top = 10.dp)) }
                        }
                        items(entries) { (label, time) ->
                            TextButton(onClick = { onJump(time) }, modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Text(label, modifier = Modifier.weight(1f))
                                    Text(formatTime(time))
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text("Close") } },
    )
}

private fun formatTime(millis: Long): String {
    val seconds = millis.coerceAtLeast(0) / 1000
    return String.format(Locale.getDefault(), "%d:%02d", seconds / 60, seconds % 60)
}
