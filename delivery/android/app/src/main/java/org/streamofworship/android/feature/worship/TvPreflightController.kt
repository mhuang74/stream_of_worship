package org.streamofworship.android.feature.worship

import android.content.Context
import android.net.Uri
import android.os.SystemClock
import com.google.android.gms.cast.MediaInfo
import com.google.android.gms.cast.MediaLoadRequestData
import com.google.android.gms.cast.MediaMetadata
import com.google.android.gms.cast.MediaStatus
import com.google.android.gms.cast.framework.CastSession
import com.google.android.gms.cast.framework.media.RemoteMediaClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import org.streamofworship.android.R
import org.streamofworship.android.core.design.SowToasts
import org.streamofworship.android.data.playback.PlaybackManifest

/**
 * Runs the audible TV preflight: loads the Offline Copy from this phone's artifact server at 00:00,
 * waits for the receiver to reach the second non-blank lyric line, pauses, and only then reports
 * [TvPreflightState.Ready]. The operator can start a set only from that state, so the first thing
 * the congregation hears has already proven sound, volume and LAN reachability.
 *
 * Every publish is guarded by [generation]: a cancelled, replaced or superseded test never writes
 * state, so a slow receiver reply cannot resurrect a stale verdict.
 */
internal class TvPreflightController(
    private val context: Context,
    private val scope: CoroutineScope,
    private val session: () -> CastSession?,
    private val now: () -> Long = { SystemClock.elapsedRealtime() },
    private val toast: (String) -> Unit = { SowToasts.show(it) },
) {
    private val mutableState = MutableStateFlow(TvPreflight())
    val state: StateFlow<TvPreflight> = mutableState.asStateFlow()

    private var request: TvPreflightRequest? = null
    private var job: Job? = null
    private var stopJob: Job? = null
    private var client: RemoteMediaClient? = null
    private var generation = 0

    @Volatile private var freshAt = 0L

    private val callback =
        object : RemoteMediaClient.Callback() {
            override fun onStatusUpdated() = markFresh(generation)
        }

    /**
     * Stores the request. Identical invalidation keys keep the current verdict, so an unchanged
     * readiness screen reuses `Ready` instead of dropping back to `Idle`.
     */
    fun prepare(request: TvPreflightRequest) {
        this.request = request
        val current = mutableState.value
        if (current.matches(request.songsetId, request.renderJobId, request.castDeviceId, request.serverAddress)) return
        if (current.state.holdsProbe()) cancel()
        generation++
        job?.cancel()
        job = null
        detach()
        mutableState.value =
            TvPreflight(
                songsetId = request.songsetId,
                renderJobId = request.renderJobId,
                castDeviceId = request.castDeviceId,
                serverAddress = request.serverAddress,
            )
    }

    /** Starts the test on [cloudUrl] if the LAN fetch fails once; null means LAN only. */
    fun test(cloudUrl: String?) {
        val current = request ?: return
        if (mutableState.value.state == TvPreflightState.Testing) return
        val manifest = current.manifest
        val serverAddress = current.serverAddress
        val castDeviceId = current.castDeviceId
        val castSession = session()?.takeIf { it.isConnected }
        val connected = castSession?.castDevice?.deviceId
        val remote = castSession?.remoteMediaClient
        val ids =
            TvPreflight(
                songsetId = current.songsetId,
                renderJobId = current.renderJobId,
                castDeviceId = castDeviceId,
                serverAddress = serverAddress,
            )
        if (manifest == null || serverAddress == null || castDeviceId == null || connected != castDeviceId || remote == null) {
            mutableState.value =
                ids.copy(state = TvPreflightState.Failed, error = context.getString(R.string.readiness_connect_tv))
            return
        }
        client = remote
        val generation = ++this.generation
        mutableState.value =
            ids.copy(
                state = TvPreflightState.Testing,
                durationMillis = manifest.totalDurationMillis,
                volumePercent = castSession.volumePercent(),
                buffering = true,
                error = null,
                usedCloud = false,
                cancelling = false,
            )
        job?.cancel()
        remote.registerCallback(callback)
        job = scope.launch { runTest(generation, current, remote, manifest, serverAddress, cloudUrl) }
    }

    fun cancel() {
        val current = mutableState.value
        // Ready means the receiver is paused mid-set on the probe frame; Start replaces it, so stop
        // it now rather than leaving a stranger half-played set on the TV.
        if (current.state == TvPreflightState.Ready) {
            client?.let { runCatching { it.stop() } }
            detach()
            mutableState.value =
                TvPreflight(
                    songsetId = current.songsetId,
                    renderJobId = current.renderJobId,
                    castDeviceId = current.castDeviceId,
                    serverAddress = current.serverAddress,
                )
            return
        }
        val ids =
            TvPreflight(
                songsetId = current.songsetId,
                renderJobId = current.renderJobId,
                castDeviceId = current.castDeviceId,
                serverAddress = current.serverAddress,
            )
        if (current.state != TvPreflightState.Testing) {
            mutableState.value = ids
            return
        }
        val generation = ++this.generation
        job?.cancel()
        job = null
        mutableState.value = current.copy(cancelling = true, buffering = false)
        val active = client
        if (active == null) {
            detach()
            mutableState.value = ids
            return
        }
        // Keep the callback registered: the idle confirmation arrives through it, and detaching
        // first would make every cancel report that the TV never confirmed the stop.
        runCatching { active.stop() }
        stopJob?.cancel()
        stopJob =
            scope.launch {
                val deadline = now() + PreflightCancelConfirmMillis
                var confirmed = false
                var lastRequestAt = 0L
                while (now() < deadline) {
                    if (active.playerState == MediaStatus.PLAYER_STATE_IDLE || session()?.isConnected != true) {
                        confirmed = true
                        break
                    }
                    val tick = now()
                    if (tick - lastRequestAt >= 500L) {
                        lastRequestAt = tick
                        runCatching { active.requestStatus() }
                    }
                    delay(100)
                }
                detach()
                if (generation != this@TvPreflightController.generation) return@launch
                mutableState.value =
                    if (confirmed) {
                        ids
                    } else {
                        ids.copy(error = context.getString(R.string.readiness_test_cancel_failed))
                    }
            }
    }

    /** Preflight-only volume trim: the live console never exposes a TV volume control. */
    fun changeVolume(delta: Double) {
        val current = mutableState.value
        if (current.state != TvPreflightState.Testing && current.state != TvPreflightState.Ready) return
        val castSession = session()?.takeIf { it.isConnected } ?: return
        val volume = (castSession.volume + delta).coerceIn(0.0, 1.0)
        runCatching { castSession.setVolume(volume) }
        mutableState.value = current.copy(volumePercent = (volume * 100).toInt())
    }

    fun close() {
        generation++
        job?.cancel()
        job = null
        stopJob?.cancel()
        stopJob = null
        val active = client
        val probeLoaded = mutableState.value.state.holdsProbe()
        detach()
        if (probeLoaded && active != null) runCatching { active.stop() }
        request = null
        mutableState.value = TvPreflight()
    }

    private suspend fun runTest(
        generation: Int,
        request: TvPreflightRequest,
        client: RemoteMediaClient,
        manifest: PlaybackManifest,
        serverAddress: String,
        cloudUrl: String?,
    ) {
        var deadline = now() + PreflightTimeoutMillis
        var loadAt = 0L
        var pauseAt = 0L
        var pauseSent = false
        var loadFailed = false
        var cloudTried = false
        var usingCloud = false
        var lastStatusAt = 0L
        var duration = manifest.totalDurationMillis
        val target = preflightTargetMillis(manifest)

        fun startLoad(url: String) {
            loadAt = now()
            freshAt = 0L
            pauseAt = 0L
            pauseSent = false
            loadFailed = false
            deadline = now() + PreflightTimeoutMillis
            try {
                val media =
                    MediaInfo.Builder(request.renderJobId)
                        .setContentUrl(url)
                        .setContentType("video/mp4")
                        .setStreamType(MediaInfo.STREAM_TYPE_BUFFERED)
                        .setStreamDuration(manifest.totalDurationMillis)
                        .setMetadata(
                            MediaMetadata(MediaMetadata.MEDIA_TYPE_MOVIE).apply {
                                putString(MediaMetadata.KEY_TITLE, request.title)
                            },
                        ).build()
                client.load(
                    MediaLoadRequestData.Builder()
                        .setMediaInfo(media)
                        .setCurrentTime(0)
                        .setAutoplay(true)
                        .build(),
                ).setResultCallback { result ->
                    if (!result.status.isSuccess || result.mediaError != null) loadFailed = true
                }
            } catch (_: Exception) {
                loadFailed = true
            }
        }

        startLoad("http://$serverAddress/video/${Uri.encode(request.renderJobId)}")
        while (true) {
            if (generation != this.generation) return
            val tick = now()
            if (tick >= deadline) {
                conclude(generation, client, context.getString(R.string.readiness_test_timeout))
                return
            }
            if (session()?.isConnected != true) {
                // A lost receiver is not a LAN fetch failure, so it fails outright instead of
                // consuming the single cloud retry that exists for an unreachable phone server.
                conclude(generation, client, context.getString(R.string.readiness_test_failed))
                return
            }
            if (loadFailed) {
                if (!cloudTried && cloudUrl != null) {
                    // The phone's LAN server is unreachable, so prove the TV can still fetch the
                    // cloud copy. The toast says so; usedCloud stays false until the test passes.
                    cloudTried = true
                    usingCloud = true
                    toast(context.getString(R.string.readiness_cloud_fallback))
                    startLoad(cloudUrl)
                } else {
                    conclude(generation, client, context.getString(R.string.readiness_test_failed))
                    return
                }
            }
            if (tick - lastStatusAt >= 1_000L) {
                lastStatusAt = tick
                try {
                    client.requestStatus().setResultCallback { result ->
                        if (result.status.isSuccess) markFresh(generation)
                    }
                } catch (_: Exception) {
                    loadFailed = true
                }
            }
            if (generation != this.generation) return
            val streamDuration = client.streamDuration
            if (streamDuration > 0) duration = streamDuration
            mutableState.value =
                mutableState.value.copy(
                    positionMillis = client.approximateStreamPosition.coerceAtLeast(0),
                    durationMillis = duration,
                    buffering = client.isBuffering,
                    volumePercent = session()?.volumePercent() ?: mutableState.value.volumePercent,
                )
            val fresh = freshAt > 0 && freshAt >= loadAt
            if (fresh && client.playerState == MediaStatus.PLAYER_STATE_IDLE && client.idleReason == MediaStatus.IDLE_REASON_ERROR) {
                loadFailed = true
                continue
            }
            val position = client.approximateStreamPosition.coerceAtLeast(0)
            // A pause is irreversible for the operator, so require a proven position past the target
            // rather than accepting the SDK's extrapolation between replies.
            if (fresh && freshAt >= loadAt && !pauseSent && position >= target) {
                pauseSent = true
                pauseAt = now()
                try {
                    client.pause()
                } catch (_: Exception) {
                    loadFailed = true
                }
            }
            if (pauseSent && freshAt >= pauseAt && client.playerState == MediaStatus.PLAYER_STATE_PAUSED) {
                ready(generation, client, usingCloud)
                return
            }
            delay(250)
        }
    }

    private fun markFresh(generation: Int) {
        if (generation != this.generation) return
        val request = this.request ?: return
        val media = client?.mediaStatus?.mediaInfo ?: return
        if (media.contentId != request.renderJobId) return
        freshAt = now()
    }

    private fun ready(
        generation: Int,
        client: RemoteMediaClient,
        usedCloud: Boolean,
    ) {
        if (generation != this.generation) return
        val position = client.approximateStreamPosition.coerceAtLeast(0)
        // The callback is no longer needed, but this client is: it is the only handle that can stop
        // the paused probe when the operator dismisses the sheet without starting.
        runCatching { client.unregisterCallback(callback) }
        job = null
        mutableState.value =
            mutableState.value.copy(
                state = TvPreflightState.Ready,
                usedCloud = usedCloud,
                error = null,
                positionMillis = position,
                buffering = false,
                cancelling = false,
            )
    }

    private fun conclude(
        generation: Int,
        client: RemoteMediaClient,
        error: String,
    ) {
        if (generation != this.generation) return
        // Leave the receiver idle rather than paused on a half-played probe; never auto-reload.
        runCatching { client.stop() }
        detach()
        job = null
        mutableState.value =
            mutableState.value.copy(
                state = TvPreflightState.Failed,
                usedCloud = false,
                error = error,
                buffering = false,
                cancelling = false,
            )
    }

    private fun detach() {
        client?.let { runCatching { it.unregisterCallback(callback) } }
        client = null
    }

    private fun CastSession.volumePercent(): Int = (volume * 100).toInt()
}
