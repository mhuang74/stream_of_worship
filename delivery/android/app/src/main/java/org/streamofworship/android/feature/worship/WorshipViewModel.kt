package org.streamofworship.android.feature.worship

import android.content.Context
import android.net.Uri
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.streamofworship.android.core.config.AppConfig
import org.streamofworship.android.core.network.NetworkAvailability
import org.streamofworship.android.core.network.SowApiClientFactory
import org.streamofworship.android.core.session.AndroidSecureSessionCookieStore
import org.streamofworship.android.core.session.AuthController
import org.streamofworship.android.core.session.AuthState
import org.streamofworship.android.data.offline.WorshipCopies
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipCopyIndex
import org.streamofworship.android.data.offline.WorshipRender
import org.streamofworship.android.data.playback.HttpPlaybackRepository
import org.streamofworship.android.data.playback.PlaybackApi
import org.streamofworship.android.data.songsets.HttpSongsetsRepository
import org.streamofworship.android.data.songsets.SongsetsApi

internal data class WorshipVersionChoice(val downloaded: WorshipCopy, val latest: WorshipRender)

internal data class WorshipState(
    val online: Boolean = false,
    val all: Boolean = false,
    val rendered: List<WorshipRender> = emptyList(),
    val copies: WorshipCopyIndex = WorshipCopyIndex(),
    val loadingPage: Boolean = false,
    val more: Boolean = false,
    val catalogError: String? = null,
    val error: String? = null,
    val preparing: Boolean = false,
    val requestingDownload: Set<String> = emptySet(),
    val choice: WorshipVersionChoice? = null,
    val source: WorshipSource? = null,
    val showController: Boolean = false,
)

internal class WorshipViewModel(
    context: Context,
    private val auth: AuthController,
) : ViewModel() {
    private val app = context.applicationContext
    private val config = AppConfig.fromBuildConfig()
    private val client = SowApiClientFactory.create(
        config,
        AndroidSecureSessionCookieStore(app),
        onUnauthorized = auth::onSessionExpired,
        sessionState = { auth.authState.value },
    )
    private val songsets = HttpSongsetsRepository(client.create<SongsetsApi>())
    private val media = HttpPlaybackRepository(client.create<PlaybackApi>())
    private val network = NetworkAvailability(app)
    private var connected = network.isAvailable()
    private var accountId: String? = null
    private var store: WorshipCopies? = null
    private var reconciler: Job? = null
    private var page: Job? = null
    private var operation: Job? = null
    private val downloads = mutableMapOf<String, Job>()
    private val copiesChanged = Channel<Unit>(Channel.CONFLATED)
    private var offset = 0
    @Volatile private var pinnedCopy: String? = null

    val state = MutableStateFlow(WorshipState())
    val playback = WorshipPlayback(app, viewModelScope, media, ::canStream)

    init {
        viewModelScope.launch {
            auth.authState.collect { snapshot ->
                val account = snapshot.accountId()
                if (accountId != account) {
                    closeAccount()
                    accountId = account
                    if (account != null) {
                        val copies = WorshipCopies(app, config.normalizedApiBaseUrl, account)
                        store = copies
                        reconciler = launch {
                            while (true) {
                                reconcile(copies)
                                if (state.value.copies.pending.any { it.error == null }) delay(750)
                                else copiesChanged.receive()
                            }
                        }
                    }
                }
                updateConnectivity()
            }
        }
        viewModelScope.launch {
            network.changes.collect { available ->
                val restored = !connected && available
                connected = available
                if (restored && auth.authState.value is AuthState.Offline) auth.restoreSession()
                updateConnectivity()
            }
        }
    }

    fun showAll(all: Boolean) {
        state.value = state.value.copy(all = all)
        if (all && offset == 0 && canStream()) loadPage()
    }

    fun loadPage(reset: Boolean = false) {
        if (!canStream() || page?.isActive == true) return
        if (reset) offset = 0
        state.value = state.value.copy(loadingPage = true, catalogError = null)
        page = viewModelScope.launch {
            try {
                val result = songsets.listWorshipSongsets(limit = 30, offset = offset)
                val renders = result.songsets.mapNotNull {
                    val id = it.latestCompletedVideoRenderId ?: if (it.lastCompletedRenderHasVideo) it.lastCompletedRenderJobId else null
                    id?.let { id -> WorshipRender(it.id, it.name, id) }
                }
                state.value = state.value.copy(
                    rendered = if (offset == 0) renders else (state.value.rendered + renders).distinctBy { it.songsetId },
                    more = result.songsets.isNotEmpty() && offset + result.songsets.size < result.total,
                )
                offset += result.songsets.size
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                state.value = state.value.copy(catalogError = "Could not refresh rendered Songsets.")
            } finally {
                state.value = state.value.copy(loadingPage = false)
            }
        }
    }

    fun download(render: WorshipRender) {
        val copies = store ?: return
        if (!canStream() || downloads[render.songsetId]?.isActive == true) return
        state.value = state.value.copy(requestingDownload = state.value.requestingDownload + render.songsetId, error = null)
        downloads[render.songsetId] = viewModelScope.launch {
            try {
                val video = media.renderedVideoUrl(render.jobId)
                val chapters = media.renderedChaptersUrl(render.jobId)
                if (copies !== store || !canStream()) return@launch
                copies.enqueue(render, video.url, chapters.url)
                copiesChanged.trySend(Unit)
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                state.value = state.value.copy(error = "Could not prepare the download. Try again.")
            } finally {
                if (copies === store) state.value = state.value.copy(requestingDownload = state.value.requestingDownload - render.songsetId)
            }
        }
    }

    fun remove(songsetId: String, keepReady: Boolean = false) {
        val copies = store ?: return
        val previous = downloads[songsetId]
        previous?.cancel()
        downloads[songsetId] = viewModelScope.launch {
            previous?.join()
            try {
                copies.remove(songsetId, keepReady) { pinnedCopy }
                copiesChanged.trySend(Unit)
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                state.value = state.value.copy(error = "Could not remove the Offline Copy.")
            }
        }
    }

    fun chooseVersion(songsetId: String) {
        val snapshot = state.value
        if (snapshot.preparing) return
        if (snapshot.source != null) {
            state.value = snapshot.copy(showController = true)
            return
        }
        val copy = snapshot.copies.ready.find { it.render.songsetId == songsetId }
        val latest = snapshot.rendered.find { it.songsetId == songsetId }
        if (copy != null && latest != null && copy.render.jobId != latest.jobId && canStream()) {
            state.value = snapshot.copy(choice = WorshipVersionChoice(copy, latest), error = null)
        } else if (copy != null) {
            start(copy.render, copy)
        } else if (latest != null) {
            start(latest)
        }
    }

    fun dismissChoice() {
        state.value = state.value.copy(choice = null)
    }

    fun checkCopies() {
        copiesChanged.trySend(Unit)
    }

    fun start(render: WorshipRender, copy: WorshipCopy? = null) {
        val copies = store ?: return
        if (auth.authState.value.accountId() != accountId || state.value.source != null || operation?.isActive == true) return
        state.value = state.value.copy(choice = null, preparing = true, error = null)
        pinnedCopy = copy?.key
        operation = viewModelScope.launch {
            try {
                val source = if (copy != null) {
                    val (video, manifest) = copies.open(copy)
                    WorshipSource(render, manifest, Uri.fromFile(video), copy)
                } else {
                    check(canStream()) { "Connect to the internet or choose an Offline Copy." }
                    val url = media.renderedVideoUrl(render.jobId)
                    WorshipSource(render, media.chapters(render.jobId), Uri.parse(url.url), null)
                }
                if (copies !== store || auth.authState.value.accountId() != accountId) return@launch
                playback.start(source)
                state.value = state.value.copy(source = source, showController = true)
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                pinnedCopy = null
                playback.finish()
                state.value = state.value.copy(error = error.message ?: "Could not open this Render.")
            } finally {
                if (copies === store) state.value = state.value.copy(preparing = false)
            }
        }
    }

    fun showController(visible: Boolean) {
        state.value = state.value.copy(showController = visible)
    }

    fun finish() {
        playback.finish()
        pinnedCopy = null
        state.value = state.value.copy(source = null, showController = false)
        checkCopies()
    }

    fun reconnect() = auth.restoreSession()

    private fun canStream(): Boolean {
        val session = auth.authState.value as? AuthState.Authenticated
        return session != null && session.session.user.id == accountId && connected
    }

    private fun updateConnectivity() {
        val online = canStream()
        if (online == state.value.online) return
        state.value = state.value.copy(online = online)
        if (online) loadPage(reset = true)
    }

    private suspend fun reconcile(copies: WorshipCopies) {
        try {
            val current = copies.reconcile { pinnedCopy }
            if (copies === store) state.value = state.value.copy(copies = current)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            if (copies === store) state.value = state.value.copy(error = "Could not check Offline Copies on this device.")
        }
    }

    private fun closeAccount() {
        store = null
        page?.cancel()
        page = null
        reconciler?.cancel()
        operation?.cancel()
        operation = null
        downloads.values.forEach(Job::cancel)
        downloads.clear()
        offset = 0
        playback.finish()
        pinnedCopy = null
        state.value = WorshipState()
    }

    override fun onCleared() {
        closeAccount()
        playback.close()
    }
}

internal fun AuthState.accountId(): String? =
    when (this) {
        is AuthState.Authenticated -> session.user.id
        is AuthState.Offline -> accountId
        else -> null
    }
