package org.streamofworship.android.feature.worship

import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.SystemClock
import androidx.core.content.ContextCompat
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.google.android.gms.cast.MediaInfo
import com.google.android.gms.cast.MediaLoadRequestData
import com.google.android.gms.cast.MediaMetadata
import com.google.android.gms.cast.MediaSeekOptions
import com.google.android.gms.cast.MediaStatus
import com.google.android.gms.cast.framework.CastSession
import com.google.android.gms.cast.framework.media.RemoteMediaClient
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipRender
import org.streamofworship.android.data.playback.HttpPlaybackRepository
import org.streamofworship.android.data.playback.PlaybackManifest
import org.streamofworship.android.feature.player.SowPlaybackService
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

internal enum class PlaybackOutput { Phone, Transferring, Tv, Reconnecting, HandBack }

internal data class WorshipSource(
    val render: WorshipRender,
    val manifest: PlaybackManifest,
    val phoneUri: Uri,
    val copy: WorshipCopy?,
)

internal data class WorshipTransport(
    val output: PlaybackOutput = PlaybackOutput.Phone,
    val position: Long = 0,
    val duration: Long = 0,
    val playing: Boolean = false,
    val tvName: String? = null,
    val error: String? = null,
    val busy: Boolean = false,
    val lastStatusAtMillis: Long = 0L,
    // True only while a receiver reply proves the position; a stale position must not drive cues.
    val positionFresh: Boolean = false,
    val mediaSource: TvMediaSource? = null,
    val buffering: Boolean = false,
    val finished: Boolean = false,
) {
    fun canResumeOnPhone(tvStopped: Boolean): Boolean =
        !busy && (output == PlaybackOutput.HandBack || (output == PlaybackOutput.Reconnecting && tvStopped))
}

/** Where the TV is fetching from: this phone's artifact server, or the cloud fallback URL. */
internal enum class TvMediaSource { Lan, Cloud }

/** A receiver status older than this can no longer be trusted for position or playing state. */
internal const val CueStaleAfterMillis = 3_000L

internal fun WorshipTransport.cuesStale(nowMillis: Long): Boolean =
    output == PlaybackOutput.Tv &&
        (lastStatusAtMillis <= 0L || nowMillis - lastStatusAtMillis > CueStaleAfterMillis)

internal class WorshipPlayback(
    context: Context,
    private val scope: CoroutineScope,
    private val repository: HttpPlaybackRepository,
    private val canStream: () -> Boolean,
) {
    private val executor = ContextCompat.getMainExecutor(context)
    private val token = SessionToken(context, ComponentName(context, SowPlaybackService::class.java))
    private var controllerFuture: com.google.common.util.concurrent.ListenableFuture<MediaController>? = null
    private var phone: MediaController? = null
    private var receiver: CastSession? = null
    private var remote: RemoteMediaClient? = null
    private var transfer: Job? = null
    private var selected: WorshipSource? = null
    // Set once the receiver confirms this Render is loaded, so an unconfirmed status during
    // `load` is never mistaken for another sender taking over the media.
    private var tvMediaConfirmed = false
    val transport = MutableStateFlow(WorshipTransport())
    val discovery = MutableStateFlow(TvDiscovery.Checking)
    val localPlayer = MutableStateFlow<Player?>(null)
    val castConnected = MutableStateFlow(false)
    private val cast = WorshipCast(context, { discovery.value = it }, ::connected, ::disconnected)

    /** The audible TV test the readiness gate runs; one instance per playback owner. */
    internal val preflight by lazy {
        TvPreflightController(context.applicationContext, scope, { cast.session?.takeIf { it.isConnected } })
    }

    internal val connectedDeviceId: String?
        get() = cast.session?.takeIf { it.isConnected }?.castDevice?.deviceId

    private val phoneListener = object : Player.Listener {
        override fun onEvents(player: Player, events: Player.Events) = syncPhone()
        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
            if (transport.value.output == PlaybackOutput.Phone && selected != null) {
                transport.value = transport.value.copy(error = "Phone playback was interrupted.")
            }
        }
    }
    private val remoteListener = object : RemoteMediaClient.Callback() {
        override fun onStatusUpdated() = syncTv(freshStatus = true)
    }

    private var lastStatusRequestAtMillis = 0L

    init {
        scope.launch {
            while (true) {
                if (transport.value.output == PlaybackOutput.Phone) syncPhone() else syncTv()
                requestTvStatus()
                delay(250)
            }
        }
    }

    /**
     * Asks the receiver for a status at most once a second while the TV owns playback, so the badge
     * and the cues track a receiver that stopped, stalled or finished on its own. The Cast SDK
     * requires the main thread.
     */
    private fun requestTvStatus() {
        if (transport.value.output !in listOf(PlaybackOutput.Transferring, PlaybackOutput.Tv, PlaybackOutput.Reconnecting)) return
        if (receiver?.isConnected != true) return
        val now = SystemClock.elapsedRealtime()
        if (lastStatusRequestAtMillis != 0L && now - lastStatusRequestAtMillis < 1_000L) return
        val client = activeRemote() ?: remote ?: return
        lastStatusRequestAtMillis = now
        scope.launch(Dispatchers.Main) {
            client.requestStatus().setResultCallback { if (it.status.isSuccess) syncTv(freshStatus = true) }
        }
    }

    suspend fun start(source: WorshipSource) {
        check(selected == null)
        bindPhone()
        selected = source
        transport.value = WorshipTransport(duration = source.manifest.totalDurationMillis)
        preparePhone(source, source.phoneUri, 0)
    }

    private suspend fun bindPhone() {
        if (phone?.isConnected == true) return
        val future = MediaController.Builder(contextForController, token).buildAsync()
        controllerFuture = future
        val controller = suspendCancellableCoroutine { continuation ->
            future.addListener({
                if (continuation.isActive) {
                    runCatching { future.get() }
                        .onSuccess { continuation.resume(it) }
                        .onFailure { continuation.resumeWithException(it) }
                }
            }, executor)
            continuation.invokeOnCancellation { MediaController.releaseFuture(future) }
        }
        phone = controller
        localPlayer.value = controller
        controller.addListener(phoneListener)
    }

    private val contextForController = context.applicationContext

    private fun preparePhone(source: WorshipSource, uri: Uri, position: Long) {
        val player = checkNotNull(phone)
        player.setMediaItem(
            MediaItem.Builder()
                .setUri(uri)
                .setMediaId(source.render.jobId)
                .setMediaMetadata(androidx.media3.common.MediaMetadata.Builder().setTitle(source.render.title).build())
                .build(),
            position,
        )
        player.prepare()
        player.play()
    }

    fun playOnTv() {
        val session = cast.session?.takeIf { it.isConnected } ?: return
        val source = selected ?: return
        val client = session.remoteMediaClient ?: return
        if (transport.value.output != PlaybackOutput.Phone || transfer?.isActive == true || !canStream()) return
        transport.value = transport.value.copy(busy = true, error = null)
        transfer = scope.launch {
            try {
                val signed = repository.castVideoUrl(source.render.jobId)
                check(selected === source && canStream() && cast.session === session && session.isConnected) {
                    "The TV disconnected before playback could transfer."
                }
                val position = phone?.currentPosition ?: transport.value.position
                val autoPlay = phone?.playWhenReady == true
                receiver = session
                transport.value = transport.value.copy(
                    output = PlaybackOutput.Transferring,
                    position = position,
                    playing = false,
                    tvName = session.castDevice?.friendlyName,
                    busy = false,
                    // This path loads the signed R2 URL, not the phone's artifact server.
                    mediaSource = TvMediaSource.Cloud,
                )
                // Clearing the local item also prevents Android media controls from resuming it.
                silencePhone()
                tvMediaConfirmed = false
                attachRemote(client)
                val media = MediaInfo.Builder(source.render.jobId)
                    .setContentUrl(signed.url)
                    .setContentType("video/mp4")
                    .setStreamType(MediaInfo.STREAM_TYPE_BUFFERED)
                    .setStreamDuration(source.manifest.totalDurationMillis)
                    .setMetadata(MediaMetadata(MediaMetadata.MEDIA_TYPE_MOVIE).apply {
                        putString(MediaMetadata.KEY_TITLE, source.render.title)
                    })
                    .build()
                client.load(MediaLoadRequestData.Builder()
                    .setMediaInfo(media)
                    .setCurrentTime(position)
                    .setAutoplay(autoPlay)
                    .build())
                    .setResultCallback { result ->
                        if (selected !== source || receiver !== session || transport.value.output != PlaybackOutput.Transferring) return@setResultCallback
                        if (result.status.isSuccess) {
                            transport.value = transport.value.copy(output = PlaybackOutput.Tv)
                            syncTv()
                        } else if (result.mediaError != null) {
                            putPlaybackOnHold(PlaybackOutput.HandBack, "The TV could not play this Render.")
                        } else {
                            putPlaybackOnHold(PlaybackOutput.Reconnecting, "Waiting for the TV to confirm playback.")
                            client.requestStatus()
                        }
                    }
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                val state = transport.value
                val output = if (state.output == PlaybackOutput.Transferring) PlaybackOutput.Reconnecting else state.output
                transport.value = state.copy(output = output, busy = false, error = "Could not start playback on the TV.")
            }
        }
    }

    fun stopCasting() {
        val client = activeRemote() ?: return
        val source = selected ?: return
        syncTv()
        transport.value = transport.value.copy(busy = true)
        client.stop().setResultCallback { result ->
            if (selected !== source) return@setResultCallback
            if (result.status.isSuccess) {
                putPlaybackOnHold(PlaybackOutput.HandBack)
                cast.disconnect(true)
            } else if (transport.value.output != PlaybackOutput.HandBack) {
                putPlaybackOnHold(PlaybackOutput.Reconnecting, "The TV did not confirm that playback stopped.")
                client.requestStatus()
            }
        }
    }

    fun resumeOnPhone(tvStopped: Boolean) {
        val source = selected ?: return
        val state = transport.value
        if (!state.canResumeOnPhone(tvStopped)) return
        putPlaybackOnHold(PlaybackOutput.HandBack)
        cast.disconnect(false)
        launchPhoneRecovery(source, state.position)
    }

    fun retryPhone() {
        val source = selected ?: return
        val state = transport.value
        if (state.output == PlaybackOutput.Phone && !state.busy) launchPhoneRecovery(source, state.position)
    }

    private fun launchPhoneRecovery(source: WorshipSource, position: Long) {
        transport.value = transport.value.copy(busy = true, error = null)
        transfer = scope.launch {
            try {
                val uri = if (source.copy != null) source.phoneUri else {
                    check(canStream()) { "Connect to the internet to resume this Render." }
                    Uri.parse(repository.renderedVideoUrl(source.render.jobId).url)
                }
                bindPhone()
                receiver = null
                tvMediaConfirmed = false
                attachRemote(null)
                transport.value =
                    transport.value.copy(
                        output = PlaybackOutput.Phone,
                        tvName = null,
                        busy = false,
                        mediaSource = null,
                        positionFresh = false,
                        buffering = false,
                    )
                preparePhone(source, uri, position)
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                transport.value = transport.value.copy(busy = false, error = error.message ?: "Could not resume on the phone.")
            }
        }
    }

    fun togglePlayback() {
        when (transport.value.output) {
            PlaybackOutput.Phone -> phone?.let {
                if (it.playWhenReady) it.pause() else {
                    if (it.playbackState == Player.STATE_ENDED) it.seekTo(0)
                    it.play()
                }
            }
            PlaybackOutput.Tv -> activeRemote()?.let {
                if (transport.value.playing) it.pause() else it.play()
            }
            else -> Unit
        }
    }

    fun seek(position: Long) {
        val target = position.coerceIn(0, transport.value.duration.coerceAtLeast(0))
        when (transport.value.output) {
            PlaybackOutput.Phone -> phone?.seekTo(target)
            PlaybackOutput.Tv -> activeRemote()?.seek(MediaSeekOptions.Builder().setPosition(target).build())
            else -> Unit
        }
    }

    fun finish() {
        val hadReceiver = receiver != null
        transfer?.cancel()
        selected = null
        receiver = null
        tvMediaConfirmed = false
        lastStatusRequestAtMillis = 0L
        attachRemote(null)
        silencePhone()
        transport.value = WorshipTransport()
        if (hadReceiver) cast.disconnect(true)
    }

    fun close() {
        preflight.close()
        finish()
        cast.close()
        phone?.removeListener(phoneListener)
        controllerFuture?.let(MediaController::releaseFuture)
    }

    private fun silencePhone() {
        phone?.pause()
        phone?.clearMediaItems()
    }

    private fun syncPhone() {
        val player = phone ?: return
        val source = selected ?: return
        val state = transport.value
        if (state.output != PlaybackOutput.Phone || player.currentMediaItem?.mediaId != source.render.jobId) return
        transport.value = state.copy(
            position = player.currentPosition,
            playing = player.playWhenReady && player.playbackState != Player.STATE_ENDED,
            duration = player.duration.takeIf { it > 0 } ?: source.manifest.totalDurationMillis,
        )
    }

    private fun activeRemote(): RemoteMediaClient? =
        remote?.takeIf { receiver?.isConnected == true && it.mediaInfo?.contentId == selected?.render?.jobId }

    private fun syncTv(freshStatus: Boolean = false) {
        val state = transport.value
        if (state.output != PlaybackOutput.Tv && !(state.output == PlaybackOutput.Reconnecting && freshStatus)) return
        val source = selected ?: return
        if (receiver?.isConnected != true) return
        val client = remote ?: return
        val contentId = client.mediaInfo?.contentId
        if (contentId == source.render.jobId) {
            tvMediaConfirmed = true
        } else if (contentId != null && tvMediaConfirmed) {
            // Another Cast sender replaced the media. Hand back without touching their playback.
            putPlaybackOnHold(PlaybackOutput.HandBack, "The TV started playing a different video.")
            return
        } else {
            return
        }
        if (client.playerState == MediaStatus.PLAYER_STATE_IDLE) {
            when (client.idleReason) {
                MediaStatus.IDLE_REASON_ERROR -> putPlaybackOnHold(PlaybackOutput.HandBack, "The TV could not continue playback.")
                MediaStatus.IDLE_REASON_CANCELED, MediaStatus.IDLE_REASON_INTERRUPTED -> putPlaybackOnHold(PlaybackOutput.HandBack)
                MediaStatus.IDLE_REASON_FINISHED -> {
                    // A finished set is not a lost one: record the end before handing back.
                    transport.value = state.copy(
                        playing = false,
                        position = state.duration,
                        positionFresh = false,
                        buffering = false,
                        finished = true,
                    )
                    putPlaybackOnHold(PlaybackOutput.HandBack, "Playback finished on the TV.")
                }
            }
            return
        }
        if (client.playerState !in listOf(MediaStatus.PLAYER_STATE_PLAYING, MediaStatus.PLAYER_STATE_PAUSED, MediaStatus.PLAYER_STATE_BUFFERING)) return
        val now = SystemClock.elapsedRealtime()
        val last = if (freshStatus) now else state.lastStatusAtMillis
        // A reply older than CueStaleAfterMillis can only be extrapolated so far; past that the cues
        // freeze on the last proven position instead of drifting ahead of the TV.
        val fresh = last > 0 && now - last <= CueStaleAfterMillis
        val position =
            when {
                // Buffering reports where the receiver actually stalled; extrapolating a stall would
                // run the cues past the frame the TV is showing.
                freshStatus -> client.approximateStreamPosition
                fresh && client.isBuffering -> state.position
                fresh -> client.approximateStreamPosition
                else -> state.position
            }
        transport.value = state.copy(
            output = if (state.busy) state.output else PlaybackOutput.Tv,
            position = position.coerceAtLeast(0),
            duration = client.streamDuration.takeIf { it > 0 } ?: state.duration,
            playing = if (fresh) client.isPlaying || client.isBuffering else state.playing,
            error = if (state.output == PlaybackOutput.Reconnecting) null else state.error,
            lastStatusAtMillis = last,
            positionFresh = fresh,
            buffering = if (fresh) client.isBuffering else state.buffering,
        )
    }

    private fun attachRemote(client: RemoteMediaClient?) {
        remote?.unregisterCallback(remoteListener)
        remote = client
        client?.registerCallback(remoteListener)
    }

    private fun connected(session: CastSession, newSession: Boolean) {
        castConnected.value = true
        if (transport.value.output == PlaybackOutput.Reconnecting &&
            receiver?.sessionId?.let { it == session.sessionId } == true
        ) {
            receiver = session
            attachRemote(session.remoteMediaClient)
            remote?.requestStatus()?.setResultCallback { if (it.status.isSuccess) syncTv(freshStatus = true) }
        } else if (newSession && selected != null) {
            playOnTv()
        }
    }

    private fun disconnected(session: CastSession) {
        castConnected.value = false
        if (receiver !== session) return
        attachRemote(null)
        if (transport.value.output in listOf(PlaybackOutput.Tv, PlaybackOutput.Transferring)) {
            putPlaybackOnHold(PlaybackOutput.Reconnecting)
        }
    }

    private fun putPlaybackOnHold(output: PlaybackOutput, error: String? = null) {
        transport.value =
            transport.value.copy(
                output = output,
                playing = false,
                busy = false,
                error = error,
                lastStatusAtMillis = 0L,
                // Nothing is proven about the receiver once we hand back, so cues stop advancing.
                positionFresh = false,
                buffering = false,
            )
    }
}
