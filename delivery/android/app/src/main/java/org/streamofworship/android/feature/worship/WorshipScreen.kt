@file:kotlin.OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package org.streamofworship.android.feature.worship

import android.content.Intent
import android.net.Uri
import android.os.SystemClock
import androidx.activity.compose.BackHandler
import androidx.annotation.OptIn
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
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
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.PlayerView
import org.streamofworship.android.R
import org.streamofworship.android.core.config.AppConfig
import org.streamofworship.android.core.design.BadgeTone
import org.streamofworship.android.core.design.SowBadge
import org.streamofworship.android.core.design.SowColors
import org.streamofworship.android.core.design.SowConfirm
import org.streamofworship.android.core.design.SowEmptyState
import org.streamofworship.android.core.design.SowErrorState
import org.streamofworship.android.core.design.SowFilterChip
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowLoadingState
import org.streamofworship.android.core.design.SowPageHead
import org.streamofworship.android.core.design.SowPrimaryButton
import org.streamofworship.android.core.design.SowProgress
import org.streamofworship.android.core.design.SowToasts
import org.streamofworship.android.core.design.SowType
import org.streamofworship.android.core.serve.Serving
import org.streamofworship.android.data.offline.WorshipRender
import org.streamofworship.android.data.playback.PlaybackManifest
import org.streamofworship.android.SowApplication
import org.streamofworship.android.core.device.InterruptionShield
import org.streamofworship.android.core.device.ShieldState
import org.streamofworship.android.feature.player.configureSowPlayerView

@Composable
internal fun WorshipScreen(
    viewModel: WorshipViewModel,
    onRender: (String) -> Unit = {},
) {
    val state by viewModel.state.collectAsState()
    val context = LocalContext.current
    val shield = remember(context) { (context.applicationContext as SowApplication).shield }
    val shieldState by shield.state.collectAsState()
    // Returning to the catalog — after submitting a Render, or from another tab — must not show
    // stale rows: refresh the page and let the ViewModel restart job polling for active renders.
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(lifecycleOwner) {
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            viewModel.loadPage(reset = true)
        }
    }
    val source = state.source
    if (source != null && state.showController) {
        BackHandler { viewModel.showController(false) }
        WorshipController(source, state.online, viewModel, shield, shieldState)
    } else {
        WorshipCatalog(state, viewModel, shield, shieldState, onRender)
    }
}

@Composable
private fun WorshipCatalog(
    state: WorshipState,
    viewModel: WorshipViewModel,
    shield: InterruptionShield,
    shieldState: ShieldState,
    onRender: (String) -> Unit,
) {
    var removal by rememberSaveable { mutableStateOf<String?>(null) }
    var confirmEndCurrent by rememberSaveable { mutableStateOf<String?>(null) }
    val transport by viewModel.playback.transport.collectAsState()
    val preflight by viewModel.playback.preflight.state.collectAsState()
    val castConnected by viewModel.playback.castConnected.collectAsState()
    val discovery by viewModel.playback.discovery.collectAsState()
    val serving by Serving.state.collectAsState()
    val readiness = state.readiness
    val playing =
        freshPlayingSongset(
            state.source?.render?.songsetId,
            transport,
            SystemClock.elapsedRealtime(),
        )
    val rows = worshipRows(state, playingOnTvSongsetId = playing)
    val context = LocalContext.current
    val config = remember { AppConfig.fromBuildConfig() }
    val preview: (String) -> Unit = { songsetId ->
        val intent = Intent(Intent.ACTION_VIEW, Uri.parse(previewUrl(config.normalizedApiBaseUrl, songsetId)))
        runCatching { context.startActivity(intent) }
            .onFailure { SowToasts.show(context.getString(R.string.worship_preview_unavailable)) }
    }
    LaunchedEffect(state.error) {
        state.error?.let {
            SowToasts.show(it)
            viewModel.clearError()
        }
    }
    val onDevice = state.filter == WorshipFilter.OnDevice
    LazyColumn(modifier = Modifier.fillMaxSize()) {
        item {
            SowPageHead(
                title = stringResource(R.string.tab_worship),
                subtitle = stringResource(R.string.worship_subtitle),
            )
            Row(
                modifier = Modifier.padding(horizontal = 16.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                SowFilterChip(
                    label = stringResource(R.string.worship_filter_on_device),
                    selected = onDevice,
                    onClick = { viewModel.setFilter(WorshipFilter.OnDevice) },
                )
                SowFilterChip(
                    label = stringResource(R.string.worship_filter_all),
                    selected = !onDevice,
                    onClick = { viewModel.setFilter(WorshipFilter.All) },
                )
            }
            Text(
                text = stringResource(R.string.worship_preview_note),
                style = SowType.Meta,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp),
            )
            if (!state.online) {
                Text(
                    text = stringResource(
                        if (onDevice) R.string.worship_offline_on_device else R.string.worship_offline_all,
                    ),
                    style = SowType.Meta,
                    modifier = Modifier.padding(horizontal = 16.dp),
                )
                if (onDevice) {
                    TextButton(onClick = viewModel::reconnect) { Text(stringResource(R.string.worship_reconnect)) }
                }
            }
            if (state.preparing) {
                val preparingLabel = stringResource(R.string.worship_preparing)
                SowProgress(
                    percent = null,
                    modifier =
                        Modifier.padding(horizontal = 16.dp).semantics {
                            contentDescription = preparingLabel
                        },
                )
            }
        }
        if (state.catalogError != null) {
            item {
                Box(Modifier.padding(horizontal = 16.dp)) {
                    SowErrorState(
                        title = stringResource(R.string.worship_catalog_error_title),
                        message = state.catalogError.orEmpty(),
                        actionLabel = stringResource(R.string.worship_retry),
                        onAction = { viewModel.loadPage(reset = true) },
                    )
                }
            }
        } else if (rows.isEmpty()) {
            item {
                if (state.loadingPage) {
                    Box(Modifier.padding(horizontal = 16.dp)) {
                        SowLoadingState(stringResource(R.string.worship_loading))
                    }
                } else {
                    Box(Modifier.padding(horizontal = 16.dp)) {
                        SowEmptyState(
                            title = stringResource(
                                if (onDevice) R.string.worship_empty_on_device_title else R.string.worship_empty_all_title,
                            ),
                            message = stringResource(
                                if (onDevice) R.string.worship_empty_on_device else R.string.worship_empty_all,
                            ),
                        )
                    }
                }
            }
        }
        itemsIndexed(rows, key = { _, row -> row.songsetId }) { index, row ->
            WorshipSetRow(
                row = row,
                viewModel = viewModel,
                onRender = onRender,
                onPreview = { preview(row.songsetId) },
                onRemove = { removal = row.songsetId },
                confirmEndCurrent = { confirmEndCurrent = it },
            )
            if (state.filter == WorshipFilter.All &&
                state.more &&
                !state.loadingPage &&
                index >= rows.lastIndex - 2
            ) {
                LaunchedEffect(rows.size) { viewModel.loadPage() }
            }
        }
        item { Spacer(Modifier.size(8.dp)) }
    }
    if (readiness != null) {
        val row = rows.firstOrNull { it.songsetId == readiness.songsetId }
        val inputs =
            readiness.toInputs(
                castConnected = castConnected,
                castAvailable = discovery in listOf(TvDiscovery.Available, TvDiscovery.None),
                serving = serving,
                shield = shieldState,
                online = state.online,
                latestVideoJobId = row?.latestVideoJobId,
                renderFailed = row?.renderFailed == true,
            )
        val checks = readinessChecks(inputs)
        val context = LocalContext.current
        // Everything the sheet reads can change while it is open; keep the request in step.
        LaunchedEffect(
            readiness.songsetId,
            readiness.copy?.render?.jobId,
            readiness.manifest,
            castConnected,
            viewModel.playback.connectedDeviceId,
            serving.address,
        ) {
            viewModel.syncPreflight()
        }
        ReadinessSheet(
            view = readiness,
            checks = checks,
            preflight = preflight,
            targetMillis = readiness.manifest?.let(::preflightTargetMillis) ?: 0,
            otherSetActive = state.source != null,
            onFix = { fix ->
                when (fix) {
                    ReadinessFix.Download -> {
                        readiness.copy?.render?.let(viewModel::download)
                        viewModel.closeReadiness()
                    }
                    ReadinessFix.RenderNow, ReadinessFix.RetryRender -> {
                        viewModel.closeReadiness()
                        onRender(readiness.songsetId)
                    }
                    ReadinessFix.TurnOnServing -> Serving.restart(context)
                    ReadinessFix.ArmShield -> shield.arm()
                    ReadinessFix.AllowShieldAccess -> shield.openAccessSettings(context)
                    // The embedded Cast route picker is the reconnect control.
                    ReadinessFix.Reconnect -> Unit
                }
            },
            onTest = viewModel::testTv,
            onCancelTest = viewModel::cancelPreflight,
            onStart = viewModel::startFromReadiness,
            onVolume = viewModel::changePreflightVolume,
            onDismiss = viewModel::closeReadiness,
        )
    }
    confirmEndCurrent?.let { songsetId ->
        SowConfirm(
            title = stringResource(R.string.readiness_end_current_title),
            body = stringResource(R.string.readiness_end_current_body),
            confirmLabel = stringResource(R.string.readiness_end_current),
            onConfirm = {
                confirmEndCurrent = null
                // The same acknowledged sequence the console runs: end the set, then restore the
                // interruption filter this app armed, before preparing another set.
                viewModel.finish()
                shield.restore()
                viewModel.openReadiness(songsetId)
            },
            onDismiss = { confirmEndCurrent = null },
        )
    }
    removal?.let { songsetId ->
        SowConfirm(
            title = stringResource(R.string.downloads_remove_title),
            body = stringResource(R.string.downloads_remove_body),
            confirmLabel = stringResource(R.string.downloads_remove),
            onConfirm = {
                removal = null
                viewModel.remove(songsetId)
            },
            onDismiss = { removal = null },
        )
    }
}

@Composable
private fun WorshipSetRow(
    row: WorshipRow,
    viewModel: WorshipViewModel,
    onRender: (String) -> Unit,
    onPreview: () -> Unit,
    onRemove: () -> Unit,
    confirmEndCurrent: (String) -> Unit,
) {
    val primary = rowPrimaryAction(row)
    val secondary = rowSecondaryAction(row)
    val busy = primary.isBusy() || secondary?.isBusy() == true
    val onAction: (RowAction) -> Unit = { action ->
        when (action.kind) {
            RowActionKind.OpenConsole -> viewModel.openConsole(row.songsetId)
            RowActionKind.Worship -> {
                if (row.otherSourceActive) confirmEndCurrent(row.songsetId)
                else viewModel.openReadiness(row.songsetId)
            }
            RowActionKind.Download -> row.latestVideoJobId?.let {
                viewModel.download(WorshipRender(row.songsetId, row.title, it))
            }
            RowActionKind.RetryDownload -> row.download?.render?.let(viewModel::download)
            RowActionKind.Render, RowActionKind.RetryRender -> onRender(row.songsetId)
            RowActionKind.Downloading, RowActionKind.Rendering -> Unit
        }
    }
    val meta =
        listOfNotNull(
            row.songs?.let { stringResource(R.string.worship_meta_songs, it) },
            row.durationMillis?.let { mmss(it) },
            row.copyBytes?.let { stringResource(R.string.worship_meta_size, gb(it)) },
        ).joinToString(" · ")
    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) {
        Row(verticalAlignment = Alignment.Top) {
            Column(
                modifier = Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(
                    text = row.title,
                    style = SowType.RowLabel,
                    color = SowColors.Fg,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                if (meta.isNotEmpty()) Text(text = meta, style = SowType.Meta)
                val badges = rowBadges(row)
                if (badges.isNotEmpty()) {
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        badges.forEach { badge -> SowBadge(text = badgeLabel(badge), tone = badgeTone(badge)) }
                    }
                }
            }
            Column(
                horizontalAlignment = Alignment.End,
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                RowActionButton(action = primary, onClick = { onAction(primary) })
                secondary?.let { action -> RowActionButton(action = action, onClick = { onAction(action) }) }
            }
        }
        if (busy) {
            Spacer(Modifier.height(6.dp))
            SowProgress(percent = (secondary?.takeIf { it.isBusy() } ?: primary).percent, small = true)
        }
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.End,
        ) {
            if (row.copy != null || row.download != null) {
                TextButton(onClick = onRemove) { Text(stringResource(R.string.downloads_remove)) }
            }
            TextButton(onClick = onPreview) { Text(stringResource(R.string.worship_preview)) }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(SowColors.LineSoft))
    }
}

@Composable
private fun RowActionButton(
    action: RowAction,
    onClick: () -> Unit,
) {
    val label = actionLabel(action)
    when (action.kind) {
        RowActionKind.OpenConsole, RowActionKind.Worship ->
            SowPrimaryButton(
                text = label,
                onClick = onClick,
                enabled = action.enabled,
                minHeight = 44.dp,
                modifier = Modifier.widthIn(min = 104.dp),
            )
        else -> SowGhostButton(text = label, onClick = onClick, enabled = action.enabled, small = true)
    }
}

private fun RowAction.isBusy(): Boolean =
    kind == RowActionKind.Downloading || kind == RowActionKind.Rendering

@Composable
private fun actionLabel(action: RowAction): String =
    when (action.kind) {
        RowActionKind.OpenConsole -> stringResource(R.string.worship_action_open_console)
        RowActionKind.Worship -> stringResource(R.string.worship_action_worship)
        RowActionKind.Download -> stringResource(R.string.worship_action_download)
        RowActionKind.RetryDownload -> stringResource(R.string.worship_action_retry_download)
        RowActionKind.Render -> stringResource(R.string.worship_action_render)
        RowActionKind.RetryRender -> stringResource(R.string.worship_action_retry_render)
        RowActionKind.Downloading ->
            action.percent?.let { stringResource(R.string.worship_action_downloading_percent, it) }
                ?: stringResource(R.string.worship_action_downloading)
        RowActionKind.Rendering ->
            action.percent?.let { stringResource(R.string.worship_action_rendering_percent, it) }
                ?: stringResource(R.string.worship_action_rendering)
    }

@Composable
private fun badgeLabel(badge: RowBadge): String =
    when (badge.kind) {
        RowBadgeKind.OnDevice -> stringResource(R.string.worship_badge_on_device)
        RowBadgeKind.PlayingOnTv -> stringResource(R.string.worship_badge_playing_on_tv)
        RowBadgeKind.DownloadFailed -> stringResource(R.string.worship_badge_download_failed)
        RowBadgeKind.Downloading ->
            badge.percent?.let { stringResource(R.string.worship_badge_downloading_percent, it) }
                ?: stringResource(R.string.worship_badge_downloading)
        RowBadgeKind.Rendering ->
            badge.percent?.let { stringResource(R.string.worship_badge_rendering_percent, it) }
                ?: stringResource(R.string.worship_badge_rendering)
        RowBadgeKind.RenderFailed -> stringResource(R.string.worship_badge_render_failed)
        RowBadgeKind.OutOfDate -> stringResource(R.string.worship_badge_out_of_date)
        RowBadgeKind.ReadyToDownload -> stringResource(R.string.worship_badge_ready_to_download)
        RowBadgeKind.NotRendered -> stringResource(R.string.worship_badge_not_rendered)
    }

private fun badgeTone(badge: RowBadge): BadgeTone =
    when (badge.kind) {
        RowBadgeKind.OnDevice, RowBadgeKind.PlayingOnTv -> BadgeTone.Ok
        RowBadgeKind.DownloadFailed, RowBadgeKind.RenderFailed -> BadgeTone.Bad
        RowBadgeKind.Downloading,
        RowBadgeKind.Rendering,
        RowBadgeKind.OutOfDate,
        RowBadgeKind.ReadyToDownload,
        -> BadgeTone.Warn
        RowBadgeKind.NotRendered -> BadgeTone.Muted
    }

@Composable
@OptIn(UnstableApi::class)
private fun WorshipController(
    source: WorshipSource,
    online: Boolean,
    viewModel: WorshipViewModel,
    shield: InterruptionShield,
    shieldState: ShieldState,
) {
    val playback = viewModel.playback
    val transport by playback.transport.collectAsState()
    val player by playback.localPlayer.collectAsState()
    val discovery by playback.discovery.collectAsState()
    val castConnected by playback.castConnected.collectAsState()
    val context = LocalContext.current
    val view = LocalView.current
    DisposableEffect(view) {
        val previous = view.keepScreenOn
        view.keepScreenOn = true
        onDispose { view.keepScreenOn = previous }
    }
    var confirmStopped by rememberSaveable { mutableStateOf(false) }
    var jumpPicker by rememberSaveable { mutableStateOf(false) }
    var showShield by rememberSaveable { mutableStateOf(false) }
    // End set is the last moment the app can prove it owns the filter, so restore before leaving.
    val endSet: () -> Unit = {
        viewModel.finish()
        shield.restore()
    }
    val phone = transport.output == PlaybackOutput.Phone
    val tv = transport.output == PlaybackOutput.Tv
    val controls = (phone || tv) && !transport.busy
    // Seeking and jumping need a proven position; a stale receiver reply cannot place a cue.
    val navigation = controls && (phone || transport.positionFresh)
    val cuesStale = tv && !transport.positionFresh
    val manifest = source.manifest
    LazyColumn(
        modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                TextButton(onClick = { viewModel.showController(false) }) { Text("‹ Worship") }
                Spacer(Modifier.weight(1f))
                TextButton(
                    onClick = { showShield = true },
                    modifier = Modifier.testTag("console-shield"),
                ) {
                    Text("${stringResource(R.string.settings_shield)} · ${shieldStateLabel(shieldState)}")
                }
                if (phone && online && discovery in listOf(TvDiscovery.Available, TvDiscovery.None)) {
                    if (castConnected) {
                        TextButton(onClick = playback::playOnTv, enabled = !transport.busy) { Text("Play on TV") }
                    } else {
                        CastRouteButton()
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
            PositionScrubber(transport, navigation, playback::seek)
            if (controls || phone || tv) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { playback.seek(transport.position - 10_000) },
                        enabled = navigation,
                        modifier = Modifier.weight(1f).heightIn(min = 52.dp),
                    ) { Text("−10 sec") }
                    Button(
                        onClick = playback::togglePlayback,
                        enabled = controls,
                        modifier = Modifier.weight(1.2f).heightIn(min = 52.dp),
                    ) { Text(if (transport.playing) "Pause" else "Resume") }
                    OutlinedButton(
                        onClick = { playback.seek(transport.position + 10_000) },
                        enabled = navigation,
                        modifier = Modifier.weight(1f).heightIn(min = 52.dp),
                    ) { Text("+10 sec") }
                }
                OutlinedButton(
                    onClick = { jumpPicker = true },
                    enabled = navigation,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
                ) { Text("Jump to cue") }
            }
            if (tv) {
                TextButton(onClick = playback::stopCasting, enabled = !transport.busy) { Text("Stop Casting") }
            }
            if (cuesStale) Text(stringResource(R.string.console_cues_stale), style = MaterialTheme.typography.bodyMedium)
            if (tv && transport.buffering) Text(stringResource(R.string.console_buffering), style = MaterialTheme.typography.bodyMedium)
            transport.error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            when (transport.output) {
                PlaybackOutput.Reconnecting -> Button(onClick = { confirmStopped = true }) { Text("Resume on phone") }
                PlaybackOutput.HandBack -> Button(onClick = { playback.resumeOnPhone(false) }, enabled = !transport.busy) {
                    Text("Resume on phone")
                }
                PlaybackOutput.Phone -> {
                    if (transport.error != null) TextButton(onClick = playback::retryPhone, enabled = !transport.busy) { Text("Retry playback") }
                    TextButton(onClick = endSet, enabled = !transport.busy) { Text("End Worship") }
                }
                else -> Unit
            }
            if (transport.output == PlaybackOutput.HandBack) TextButton(onClick = endSet) { Text("End Worship") }
            if (tv && castConnected) TextButton(onClick = endSet, modifier = Modifier.testTag("console-end-worship")) { Text("End Worship") }
        }
        item { Spacer(Modifier.size(8.dp)) }
    }
    if (showShield) {
        ShieldSheet(
            shield = shieldState,
            setActive = true,
            onArm = { shield.arm() },
            onDisarm = { shield.restore() },
            onOpenAccess = { shield.openAccessSettings(context) },
            onDismiss = { showShield = false },
        )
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
private fun PositionScrubber(transport: WorshipTransport, enabled: Boolean, onSeek: (Long) -> Unit) {
    var scrub by remember { mutableStateOf<Float?>(null) }
    val fraction = (transport.position.toDouble() / transport.duration.coerceAtLeast(1)).toFloat().coerceIn(0f, 1f)
    val elapsed = scrub?.let { (it * transport.duration).toLong() } ?: transport.position
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        Text("${mmss(elapsed)} elapsed")
        Text("${mmss(transport.duration - elapsed)} remaining")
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
                                    Text(mmss(time))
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
