package org.streamofworship.android.feature.worship

import android.content.Context
import android.net.Uri
import androidx.annotation.StringRes
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import org.streamofworship.android.R
import org.streamofworship.android.core.config.AppConfig
import org.streamofworship.android.core.design.SowToasts
import org.streamofworship.android.core.model.SongsetSummary
import org.streamofworship.android.core.network.NetworkAvailability
import org.streamofworship.android.core.network.SowApiClientFactory
import org.streamofworship.android.core.serve.Serving
import org.streamofworship.android.core.session.AndroidSecureSessionCookieStore
import org.streamofworship.android.core.session.AuthController
import org.streamofworship.android.core.session.AuthState
import org.streamofworship.android.data.offline.WorshipCopies
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.offline.WorshipCopyIndex
import org.streamofworship.android.data.offline.WorshipRender
import org.streamofworship.android.data.playback.HttpPlaybackRepository
import org.streamofworship.android.data.playback.PlaybackApi
import org.streamofworship.android.data.render.HttpRenderRepository
import org.streamofworship.android.data.render.RenderApi
import org.streamofworship.android.data.render.RenderJob
import org.streamofworship.android.data.songsets.HttpSongsetsRepository
import org.streamofworship.android.data.songsets.SongsetsApi

internal enum class WorshipFilter { OnDevice, All }

internal data class WorshipState(
    val online: Boolean = false,
    val filter: WorshipFilter = WorshipFilter.OnDevice,
    val songsets: List<SongsetSummary> = emptyList(),
    val copies: WorshipCopyIndex = WorshipCopyIndex(),
    val jobs: Map<String, RenderJob> = emptyMap(),
    val loadingPage: Boolean = false,
    val more: Boolean = false,
    val catalogError: String? = null,
    val error: String? = null,
    val preparing: Boolean = false,
    val requestingDownload: Set<String> = emptySet(),
    val source: WorshipSource? = null,
    val showController: Boolean = false,
) {
    val fullScreen: Boolean get() = showController && source != null
}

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
    private val render = HttpRenderRepository(client.create<RenderApi>())
    private val network = NetworkAvailability(app)
    private var connected = network.isAvailable()
    private var accountId: String? = null
    private var store: WorshipCopies? = null
    private var reconciler: Job? = null
    private var page: Job? = null
    private var jobsPoll: Job? = null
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
                    val previous = accountId
                    closeAccount()
                    // Sign-out, session expiry and account switch drop the LAN server; Back and
                    // finishing the activity must not, so this is not part of closeAccount().
                    if (previous != null) Serving.stop(app)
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

    fun setFilter(filter: WorshipFilter) {
        if (state.value.filter == filter) return
        state.value = state.value.copy(filter = filter)
        if (filter == WorshipFilter.All && offset == 0 && canStream()) loadPage()
    }

    fun loadPage(reset: Boolean = false) {
        if (!canStream() || page?.isActive == true) return
        if (reset) offset = 0
        state.value = state.value.copy(loadingPage = true, catalogError = null)
        page = viewModelScope.launch {
            try {
                val result = songsets.listSongsets(limit = 30, offset = offset)
                val previous = state.value.songsets
                state.value = state.value.copy(
                    songsets =
                        if (offset == 0) {
                            result.songsets
                        } else {
                            (previous + result.songsets).distinctBy { it.id }
                        },
                    more = result.songsets.isNotEmpty() && offset + result.songsets.size < result.total,
                )
                offset += result.songsets.size
                ensureJobPolling()
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                state.value = state.value.copy(catalogError = text(R.string.worship_catalog_error))
            } finally {
                state.value = state.value.copy(loadingPage = false)
            }
        }
    }

    fun download(render: WorshipRender) {
        if (render.songsetId == state.value.source?.render?.songsetId) {
            SowToasts.show(text(R.string.worship_active_copy_blocked))
            return
        }
        val copies = store ?: return
        if (!canStream()) {
            SowToasts.show(text(R.string.worship_error_offline))
            return
        }
        if (downloads[render.songsetId]?.isActive == true) return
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
                state.value = state.value.copy(error = text(R.string.worship_error_download))
            } finally {
                if (copies === store) state.value = state.value.copy(requestingDownload = state.value.requestingDownload - render.songsetId)
            }
        }
    }

    fun remove(songsetId: String, keepReady: Boolean = false) {
        if (songsetId == state.value.source?.render?.songsetId) {
            SowToasts.show(text(R.string.worship_active_copy_blocked))
            return
        }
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
                state.value = state.value.copy(error = text(R.string.worship_error_remove))
            }
        }
    }

    /** Re-opens the controller for the set already loaded; never starts or reloads playback. */
    fun openConsole(songsetId: String) {
        if (state.value.source?.render?.songsetId != songsetId) return
        state.value = state.value.copy(showController = true)
    }

    fun checkCopies() {
        copiesChanged.trySend(Unit)
    }

    /** Starts the Offline Copy of [songsetId]: the only catalog path that begins playback. */
    fun start(songsetId: String) {
        val snapshot = state.value
        if (snapshot.source?.render?.songsetId == songsetId) {
            openConsole(songsetId)
            return
        }
        if (snapshot.source != null) return
        val copy = snapshot.copies.ready.find { it.render.songsetId == songsetId } ?: return
        open(copy)
    }

    private fun open(copy: WorshipCopy) {
        val copies = store ?: return
        if (auth.authState.value.accountId() != accountId || state.value.source != null || operation?.isActive == true) return
        state.value = state.value.copy(preparing = true, error = null)
        pinnedCopy = copy.key
        operation = viewModelScope.launch {
            try {
                val (video, manifest) = copies.open(copy)
                val source = WorshipSource(copy.render, manifest, Uri.fromFile(video), copy)
                if (copies !== store || auth.authState.value.accountId() != accountId) return@launch
                playback.start(source)
                state.value = state.value.copy(source = source, showController = true)
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                pinnedCopy = null
                playback.finish()
                state.value = state.value.copy(error = text(R.string.worship_error_open))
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

    fun clearError() {
        state.value = state.value.copy(error = null)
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

    /**
     * Polls active render jobs so a row stops showing `Rendering` on its own. The reference is
     * cleared before the refresh, so the reloaded page can start a poll for a newer job.
     */
    private fun ensureJobPolling() {
        if (jobsPoll?.isActive == true || !canStream()) return
        if (renderPollTargets(state.value.songsets, state.value.jobs).isEmpty()) return
        val poller = RenderJobPoller(render)
        jobsPoll = viewModelScope.launch {
            val terminal = poller.poll(
                targets = { renderPollTargets(state.value.songsets, state.value.jobs) },
                onJob = { songsetId, job -> state.value = state.value.copy(jobs = state.value.jobs + (songsetId to job)) },
            )
            if (jobsPoll === coroutineContext[Job]) jobsPoll = null
            if (terminal) {
                loadPage(reset = true)
                checkCopies()
            }
        }
    }

    private suspend fun reconcile(copies: WorshipCopies) {
        try {
            val current = copies.reconcile { pinnedCopy }
            if (copies === store) state.value = state.value.copy(copies = current)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            if (copies === store) state.value = state.value.copy(error = text(R.string.worship_error_check_copies))
        }
    }

    private fun text(@StringRes id: Int): String = app.getString(id)

    private fun closeAccount() {
        store = null
        page?.cancel()
        page = null
        jobsPoll?.cancel()
        jobsPoll = null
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
