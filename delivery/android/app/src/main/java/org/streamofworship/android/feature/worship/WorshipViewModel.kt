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
import org.streamofworship.android.core.serve.lanIpv4
import org.streamofworship.android.core.session.AndroidSecureSessionCookieStore
import org.streamofworship.android.core.session.AuthController
import org.streamofworship.android.core.session.AuthState
import org.streamofworship.android.data.offline.CastFallbackCredential
import org.streamofworship.android.data.offline.CastFallbackStore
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
import java.time.OffsetDateTime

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
    val readiness: ReadinessView? = null,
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
    private var castFallback: CastFallbackStore? = null
    private var inspect: Job? = null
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
                        castFallback = CastFallbackStore(app, config.normalizedApiBaseUrl, account)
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

    /**
     * Opens the readiness gate for [songsetId]. The LAN address is captured here so a later Wi-Fi
     * change fails the artifact-server check instead of silently serving an unreachable URL.
     */
    fun openReadiness(songsetId: String) {
        if (store == null || state.value.source != null) return
        val copies = store ?: return
        // A set with no Offline Copy still opens the gate: Download, Render now and Retry render are
        // the fixes for exactly that state, so refusing to open would hide them.
        val copy = state.value.copies.ready.firstOrNull { it.render.songsetId == songsetId }
        val title =
            copy?.render?.title
                ?: state.value.songsets.firstOrNull { it.id == songsetId }?.name
                ?: return
        val serving = Serving.state.value
        val view =
            ReadinessView(
                songsetId = songsetId,
                title = title,
                copy = copy,
                servingAddressCurrent = serving.address != null && serving.address == lanIpv4(app),
                inspecting = copy != null,
            )
        state.value = state.value.copy(readiness = view)
        inspect?.cancel()
        if (copy == null) {
            syncPreflight()
            return
        }
        inspect = viewModelScope.launch {
            try {
                val inspection = copies.inspect(copy)
                val servable = copies.videoFor(copy.render.jobId) != null
                if (copies !== store) return@launch
                val current = state.value.readiness ?: return@launch
                if (current.copy?.key != copy.key) return@launch
                state.value =
                    state.value.copy(
                        readiness =
                            current.copy(
                                videoPresent = inspection.video,
                                manifest = inspection.manifest,
                                servable = servable,
                                inspecting = false,
                            ),
                    )
                syncPreflight()
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                if (copies !== store) return@launch
                val current = state.value.readiness ?: return@launch
                state.value = state.value.copy(readiness = current.copy(inspecting = false))
            }
        }
    }

    /**
     * Re-derives the preflight request from the current readiness view; idempotent. Also re-reads
     * the served address, so pressing `Turn on` (which restarts the artifact server) clears the
     * artifact-server check without closing and reopening the sheet.
     */
    fun syncPreflight() {
        val view = state.value.readiness ?: return
        val copy = view.copy ?: return
        val serving = Serving.state.value
        val addressCurrent = serving.address != null && serving.address == lanIpv4(app)
        if (addressCurrent != view.servingAddressCurrent) {
            state.value = state.value.copy(readiness = view.copy(servingAddressCurrent = addressCurrent))
        }
        playback.preflight.prepare(
            TvPreflightRequest(
                songsetId = view.songsetId,
                renderJobId = copy.render.jobId,
                title = copy.render.title,
                manifest = view.manifest,
                castDeviceId = playback.connectedDeviceId,
                serverAddress = Serving.state.value.serverAddress,
            ),
        )
    }

    fun closeReadiness() {
        // Dismissing the sheet after a passing test is the common exit: the receiver is paused
        // mid-song on the probe frame and must be stopped, exactly as during a running test.
        if (playback.preflight.state.value.state.holdsProbe()) playback.preflight.cancel()
        inspect?.cancel()
        state.value = state.value.copy(readiness = null)
    }

    /** Runs the audible TV test. The cloud URL is only used if the LAN fetch fails once. */
    fun testTv() {
        val view = state.value.readiness ?: return
        val copy = view.copy ?: return
        if (view.manifest == null || state.value.source != null) return
        if (playback.preflight.state.value.state == TvPreflightState.Testing) return
        syncPreflight()
        viewModelScope.launch {
            val cloudUrl = mintOrReadCloudUrl(copy.render.jobId)
            // Minting is a network round trip: the operator may have dismissed the sheet, and
            // starting a test then would play the TV unasked.
            if (state.value.readiness?.copy?.key != copy.key) return@launch
            if (playback.preflight.state.value.state == TvPreflightState.Testing) return@launch
            playback.preflight.test(cloudUrl)
        }
    }

    fun cancelPreflight() = playback.preflight.cancel()

    fun changePreflightVolume(delta: Double) = playback.preflight.changeVolume(delta)

    /**
     * Starts the set the gate proved ready. `Ready` is enforced here and by the sheet, not inside
     * [start], because this method cancels the test before starting playback.
     */
    fun startFromReadiness() {
        val view = state.value.readiness ?: return
        val copy = view.copy ?: return
        val preflight = playback.preflight.state.value
        if (preflight.state != TvPreflightState.Ready || preflight.songsetId != view.songsetId) return
        if (state.value.source != null) return
        refreshCredentialIfNeeded(copy.render.jobId)
        playback.preflight.cancel()
        inspect?.cancel()
        state.value = state.value.copy(readiness = null)
        start(view.songsetId)
    }

    /**
     * The cloud fallback URL for [renderJobId], minted when possible and otherwise read back from
     * the last successful mint. Never blocks Start: a missing URL only means LAN-only preflight.
     */
    private suspend fun mintOrReadCloudUrl(renderJobId: String): String? {
        val fallback = castFallback ?: return null
        val stored = fallback.read()
        val reusable = stored?.takeIf { it.renderJobId == renderJobId }?.url
        // A credential with time left is already good for the fallback; minting again wastes a
        // request and only risks replacing a working URL with a failed one.
        if (reusable != null &&
            stored.expiresAtEpochMillis - System.currentTimeMillis() >= CloudCredentialRefreshMillis
        ) {
            return reusable
        }
        if (!canStream()) return reusable
        return try {
            val signed = media.castVideoUrl(renderJobId)
            val expiresAt = runCatching { OffsetDateTime.parse(signed.expiresAt).toInstant().toEpochMilli() }.getOrNull()
            if (expiresAt != null) {
                fallback.write(CastFallbackCredential(renderJobId, signed.url, expiresAt))
            }
            signed.url
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            reusable
        }
    }

    /** Refreshes the fallback credential in the background when it is close to expiring. */
    private fun refreshCredentialIfNeeded(renderJobId: String) {
        if (!canStream()) return
        viewModelScope.launch {
            val fallback = castFallback ?: return@launch
            val stored = fallback.read()
            if (stored != null &&
                stored.renderJobId == renderJobId &&
                stored.expiresAtEpochMillis - System.currentTimeMillis() >= CloudCredentialRefreshMillis
            ) {
                return@launch
            }
            mintOrReadCloudUrl(renderJobId)
        }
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
            if (copies === store) {
                val changed = current != state.value.copies
                state.value = state.value.copy(copies = current)
                // A removed or replaced copy's credential must not outlive it.
                if (changed) castFallback?.prune(current.ready.map { it.render.jobId }.toSet())
            }
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            if (copies === store) state.value = state.value.copy(error = text(R.string.worship_error_check_copies))
        }
    }

    private fun text(@StringRes id: Int): String = app.getString(id)

    private fun closeAccount() {
        castFallback?.let { store -> viewModelScope.launch { store.clear() } }
        castFallback = null
        inspect?.cancel()
        inspect = null
        playback.preflight.cancel()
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
