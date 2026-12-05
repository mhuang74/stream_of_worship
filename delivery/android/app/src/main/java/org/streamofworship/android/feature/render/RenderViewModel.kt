package org.streamofworship.android.feature.render

import androidx.annotation.StringRes
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.streamofworship.android.R
import org.streamofworship.android.core.model.SongsetDetail
import org.streamofworship.android.core.model.SongsetMaxDurationSeconds
import org.streamofworship.android.core.model.SongsetMaxSongs
import org.streamofworship.android.data.offline.CompletedRenderArtifacts
import org.streamofworship.android.data.offline.OfflineArtifactMetadata
import org.streamofworship.android.data.offline.OfflineCacheRepository
import org.streamofworship.android.data.render.ActiveRenderConflictException
import org.streamofworship.android.data.render.ArtifactSizes
import org.streamofworship.android.data.render.RenderFormConfig
import org.streamofworship.android.data.render.RenderJob
import org.streamofworship.android.data.render.RenderJobStatus
import org.streamofworship.android.data.render.RenderRepository
import org.streamofworship.android.data.render.normalizeTitleCardLines
import org.streamofworship.android.data.songsets.SongsetsRepository

data class RenderUiState(
    val songset: SongsetDetail? = null,
    val config: RenderFormConfig = RenderFormConfig(),
    val currentJob: RenderJob? = null,
    val reviewableJob: RenderJob? = null,
    val artifactSizes: ArtifactSizes? = null,
    val isLoadingSongset: Boolean = false,
    val isSubmitting: Boolean = false,
    val isPolling: Boolean = false,
    val retryCount: Int = 0,
    val offlineArtifacts: List<OfflineArtifactMetadata> = emptyList(),
    val requiresPreviousRenderConfirmation: Boolean = false,
    @StringRes val validationMessageRes: Int? = null,
    val serverMessage: String? = null,
    @StringRes val fallbackMessageRes: Int? = null,
) {
    val canStartRender: Boolean
        get() = validationError(config, songset) == null && !isSubmitting

    val completedJob: RenderJob?
        get() = currentJob?.takeIf { it.status == RenderJobStatus.Completed }

    val hasArtifacts: Boolean
        get() = currentJob?.hasPlayableArtifacts == true

    /**
     * Resolves the playable completed render that the Review affordance routes users to.
     * Falls back to [reviewableJob] when the latest render job is a non-completed terminal
     * status (failed/cancelled), so users can still reach a previously completed render's
     * playback/download even after a subsequent failure.
     */
    val reviewableCompletedJob: RenderJob?
        get() = currentJob?.takeIf { it.hasPlayableArtifacts } ?: reviewableJob?.takeIf { it.hasPlayableArtifacts }
}

class RenderViewModel(
    private val songsetId: String,
    private val songsetsRepository: SongsetsRepository,
    private val renderRepository: RenderRepository,
    private val offlineCacheRepository: OfflineCacheRepository? = null,
    private val scope: CoroutineScope? = null,
    private val pollIntervalMillis: Long = 2_000,
    private val retryDelayMillis: Long = 1_000,
    private val maxRetries: Int = 10,
    private val maxBackoffMillis: Long = 30_000,
) : ViewModel() {
    private val mutableState = MutableStateFlow(RenderUiState())
    val uiState: StateFlow<RenderUiState> = mutableState
    private var pollJob: Job? = null

    private val launchScope: CoroutineScope
        get() = scope ?: viewModelScope

    fun load() {
        launchScope.launch {
            mutableState.update {
                it.copy(isLoadingSongset = true, serverMessage = null, fallbackMessageRes = null)
            }
            runCatching { songsetsRepository.getSongset(songsetId) }
                .onSuccess { songset ->
                    mutableState.update {
                        it.copy(
                            songset = songset,
                            isLoadingSongset = false,
                            requiresPreviousRenderConfirmation = songset.lastCompletedRenderJobId != null,
                        )
                    }
                    songset.latestRenderJobId?.let { jobId -> startPolling(jobId) }
                }.onFailure { error ->
                    mutableState.update {
                        it.copy(
                            isLoadingSongset = false,
                            serverMessage = error.message,
                            fallbackMessageRes = R.string.render_error_load,
                        )
                    }
                }
        }
    }

    fun updateConfig(config: RenderFormConfig) {
        mutableState.update {
            it.copy(config = config, validationMessageRes = validationError(config, it.songset))
        }
    }

    fun requestRender() {
        val state = mutableState.value
        val validation = validationError(state.config, state.songset)
        if (validation != null) {
            mutableState.update { it.copy(validationMessageRes = validation) }
            return
        }
        if (state.requiresPreviousRenderConfirmation) {
            mutableState.update {
                it.copy(validationMessageRes = R.string.render_validation_confirm_previous)
            }
            return
        }
        submitRender()
    }

    fun confirmPreviousRenderAndStart() {
        val state = mutableState.value
        val validation = validationError(state.config, state.songset)
        if (validation != null) {
            mutableState.update { it.copy(validationMessageRes = validation) }
            return
        }
        mutableState.update {
            it.copy(requiresPreviousRenderConfirmation = false, validationMessageRes = null)
        }
        submitRender()
    }

    fun startPolling(
        jobId: String,
        initialMessage: String? = null,
    ) {
        pollJob?.cancel()
        pollJob =
            launchScope.launch {
                mutableState.update {
                    it.copy(
                        isPolling = true,
                        retryCount = 0,
                        serverMessage = initialMessage,
                        fallbackMessageRes = null,
                    )
                }
                var retries = 0
                // Track whether the initial conflict message has been shown for exactly one
                // iteration so it does not persist for the entire render lifetime.
                var firstResponse = true
                while (true) {
                    val result = runCatching { renderRepository.getRenderJob(jobId) }
                    val job = result.getOrNull()
                    if (job != null) {
                        retries = 0
                        mutableState.update {
                            it.copy(
                                currentJob = job,
                                isPolling = job.isActive,
                                retryCount = 0,
                                serverMessage = if (firstResponse && initialMessage != null) it.serverMessage else null,
                                fallbackMessageRes = null,
                            )
                        }
                        firstResponse = false
                        if (!job.isActive) {
                            if (job.status == RenderJobStatus.Completed) {
                                loadArtifactSizes(job.id)
                            }
                            maybeLoadReviewableJob(jobId, job)
                            break
                        }
                        delay(pollIntervalMillis)
                    } else {
                        retries += 1
                        if (retries > maxRetries) {
                            mutableState.update {
                                it.copy(
                                    isPolling = false,
                                    retryCount = retries,
                                    serverMessage = result.exceptionOrNull()?.message,
                                    fallbackMessageRes = R.string.render_error_status_retry,
                                )
                            }
                            break
                        }
                        val backoff =
                            (retryDelayMillis * (1L shl (retries - 1).coerceAtMost(5)))
                                .coerceAtMost(maxBackoffMillis)
                        mutableState.update {
                            it.copy(
                                isPolling = true,
                                retryCount = retries,
                                serverMessage = result.exceptionOrNull()?.message,
                                fallbackMessageRes = R.string.render_error_status_unavailable,
                            )
                        }
                        delay(backoff)
                    }
                }
            }
    }

    fun stopPolling() {
        pollJob?.cancel()
        pollJob = null
        mutableState.update { it.copy(isPolling = false) }
    }

    fun cancelRender() {
        val jobId = mutableState.value.currentJob?.id ?: return
        launchScope.launch {
            runCatching { renderRepository.cancelRenderJob(jobId) }
                .onSuccess { cancelled ->
                    stopPolling()
                    mutableState.update {
                        it.copy(currentJob = cancelled, serverMessage = null, fallbackMessageRes = null)
                    }
                }.onFailure { error ->
                    mutableState.update {
                        it.copy(
                            serverMessage = error.message,
                            fallbackMessageRes = R.string.render_error_cancel,
                        )
                    }
                }
        }
    }

    fun retryPolling() {
        mutableState.value.currentJob?.id?.let { startPolling(it) }
    }

    private fun submitRender() {
        if (mutableState.value.isSubmitting) return
        mutableState.update {
            it.copy(
                isSubmitting = true,
                validationMessageRes = null,
                serverMessage = null,
                fallbackMessageRes = null,
            )
        }
        launchScope.launch {
            runCatching { renderRepository.createRenderJob(songsetId, mutableState.value.config) }
                .onSuccess { job ->
                    mutableState.update { it.copy(isSubmitting = false, currentJob = job) }
                    startPolling(job.id)
                }.onFailure { error ->
                    if (error is ActiveRenderConflictException && error.conflict.jobId != null) {
                        mutableState.update {
                            it.copy(
                                isSubmitting = false,
                                serverMessage = error.conflict.message,
                                fallbackMessageRes = null,
                            )
                        }
                        startPolling(error.conflict.jobId, initialMessage = error.conflict.message)
                    } else {
                        mutableState.update {
                            it.copy(
                                isSubmitting = false,
                                serverMessage = error.message,
                                fallbackMessageRes = R.string.render_error_request,
                            )
                        }
                    }
                }
        }
    }

    private fun loadArtifactSizes(jobId: String) {
        launchScope.launch {
            runCatching { renderRepository.getArtifactSizes(jobId) }
                .onSuccess { sizes ->
                    val artifacts =
                        offlineCacheRepository?.markCompletedArtifacts(
                            CompletedRenderArtifacts(
                                renderJobId = jobId,
                                audioAvailable = sizes.mp3SizeBytes != null,
                                videoAvailable = sizes.mp4SizeBytes != null,
                            ),
                        ).orEmpty()
                    mutableState.update { it.copy(artifactSizes = sizes, offlineArtifacts = artifacts) }
                }
                .onFailure { error ->
                    mutableState.update {
                        it.copy(
                            serverMessage = error.message,
                            fallbackMessageRes = R.string.render_error_artifacts,
                        )
                    }
                }
        }
    }

    /**
     * When the latest render job ended in a non-completed terminal state (failed/cancelled)
     * and a previously completed render exists on the songset, fetch its detail so the
     * Review/Play affordances route users to the still-valid completed artifacts instead of
     * being disabled behind the failed job.
     */
    private fun maybeLoadReviewableJob(
        latestJobId: String,
        latestJob: RenderJob,
    ) {
        if (latestJob.hasPlayableArtifacts) {
            mutableState.update { it.copy(reviewableJob = latestJob) }
            return
        }
        val completedId =
            mutableState.value.songset?.lastCompletedRenderJobId
                ?.takeIf { it != latestJobId }
                ?: run {
                    mutableState.update { it.copy(reviewableJob = null) }
                    return
                }
        launchScope.launch {
            runCatching { renderRepository.getRenderJob(completedId) }
                .onSuccess { job ->
                    val reviewable = job.takeIf { it.hasPlayableArtifacts }
                    mutableState.update { state -> state.copy(reviewableJob = reviewable) }
                }
                .onFailure { mutableState.update { state -> state.copy(reviewableJob = null) } }
        }
    }

    override fun onCleared() {
        stopPolling()
        super.onCleared()
    }
}

fun validationError(
    config: RenderFormConfig,
    songset: SongsetDetail?,
): Int? {
    val titleCardLines = normalizeTitleCardLines(config.titleCardLines)
    return when {
        !config.audioEnabled && !config.videoEnabled -> R.string.render_validation_outputs
        songset == null -> null
        songset.items.size > SongsetMaxSongs -> R.string.render_validation_too_many_songs
        (songset.durationSeconds ?: 0.0) > SongsetMaxDurationSeconds ->
            R.string.render_validation_too_long
        config.includeTitleCard && config.titleCardDurationSeconds !in 5..15 ->
            R.string.render_validation_title_card_duration
        config.includeTitleCard && titleCardLines.any { it.length > 200 } ->
            R.string.render_validation_title_card_line_length
        config.includeTitleCard && titleCardLines.size > 20 ->
            R.string.render_validation_title_card_lines
        else -> null
    }
}
