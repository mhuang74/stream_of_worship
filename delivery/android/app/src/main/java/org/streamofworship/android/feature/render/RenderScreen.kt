package org.streamofworship.android.feature.render

import androidx.annotation.StringRes
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import org.streamofworship.android.R
import org.streamofworship.android.core.design.BadgeTone
import org.streamofworship.android.core.design.SowBadge
import org.streamofworship.android.core.design.SowColors
import org.streamofworship.android.core.design.SowDims
import org.streamofworship.android.core.design.SowErrorState
import org.streamofworship.android.core.design.SowFilterChip
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowLoadingState
import org.streamofworship.android.core.design.SowPageHead
import org.streamofworship.android.core.design.SowPanel
import org.streamofworship.android.core.design.SowPrimaryButton
import org.streamofworship.android.core.design.SowProgress
import org.streamofworship.android.core.design.SowRow
import org.streamofworship.android.core.design.SowSwitch
import org.streamofworship.android.core.design.SowType
import org.streamofworship.android.core.model.SongsetMaxSongs
import org.streamofworship.android.data.offline.OfflineArtifactKind
import org.streamofworship.android.data.offline.OfflineArtifactMetadata
import org.streamofworship.android.data.offline.OfflineArtifactStatus
import org.streamofworship.android.data.render.ArtifactSizes
import org.streamofworship.android.data.render.RenderFontFamily
import org.streamofworship.android.data.render.RenderFontSize
import org.streamofworship.android.data.render.RenderFormConfig
import org.streamofworship.android.data.render.RenderJob
import org.streamofworship.android.data.render.RenderJobStatus
import org.streamofworship.android.data.render.RenderPhase
import org.streamofworship.android.data.render.RenderResolution
import org.streamofworship.android.data.render.RenderTemplate
import org.streamofworship.android.data.render.RenderTitleCardDurations
import org.streamofworship.android.data.render.renderPercent

@Composable
fun RenderScreen(
    viewModel: RenderViewModel,
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val state by viewModel.uiState.collectAsState()
    LaunchedEffect(viewModel) {
        if (state.songset == null && !state.isLoadingSongset) viewModel.load()
    }
    DisposableEffect(viewModel) {
        onDispose { viewModel.stopPolling() }
    }

    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .testTag("render-screen"),
    ) {
        Row(verticalAlignment = Alignment.Top) {
            IconButton(
                onClick = onBack,
                modifier = Modifier.padding(start = SowDims.Space4, top = SowDims.Space12).size(44.dp),
            ) {
                Icon(
                    Icons.AutoMirrored.Outlined.ArrowBack,
                    contentDescription = stringResource(R.string.render_back),
                    tint = SowColors.Fg2,
                )
            }
            SowPageHead(
                title = stringResource(R.string.render_title),
                subtitle = state.songset?.name,
                modifier = Modifier.weight(1f),
            )
        }
        Column(modifier = Modifier.padding(horizontal = SowDims.Space16)) {
            if (state.isLoadingSongset) {
                SowLoadingState(label = stringResource(R.string.render_loading))
            }
            state.songset?.let { songset ->
                Text(
                    stringResource(
                        R.string.render_meta,
                        songset.items.size,
                        formatDuration(songset.durationSeconds),
                    ),
                    style = SowType.Meta,
                    modifier = Modifier.padding(vertical = SowDims.Space8),
                )
            }
            state.validationMessageRes?.let { res ->
                Text(
                    stringResource(res, SongsetMaxSongs),
                    color = SowColors.Bad,
                    style = SowType.Meta,
                    modifier =
                        Modifier
                            .padding(vertical = SowDims.Space8)
                            .testTag("render-validation-message"),
                )
            }
            val errorText = state.serverMessage ?: state.fallbackMessageRes?.let { stringResource(it) }
            if (errorText != null) {
                val actionLabelRes =
                    when {
                        state.currentJob != null -> R.string.render_retry_status
                        state.songset == null -> R.string.render_retry
                        else -> null
                    }
                val onAction =
                    when {
                        state.currentJob != null -> viewModel::retryPolling
                        state.songset == null -> viewModel::load
                        else -> null
                    }
                SowErrorState(
                    title = stringResource(R.string.render_update_title),
                    message = errorText,
                    actionLabel = actionLabelRes?.let { stringResource(it) },
                    onAction = onAction,
                )
            }

            RenderForm(
                config = state.config,
                isSubmitting = state.isSubmitting,
                hasPreviousRender = state.requiresPreviousRenderConfirmation,
                onConfigChange = viewModel::updateConfig,
                onSubmit = viewModel::requestRender,
                onConfirmPrevious = viewModel::confirmPreviousRenderAndStart,
            )

            state.currentJob?.let { job ->
                RenderStatusPanel(
                    job = job,
                    sizes = state.artifactSizes,
                    offlineArtifacts = state.offlineArtifacts,
                    isPolling = state.isPolling,
                    retryCount = state.retryCount,
                    showRetry = !state.requiresPreviousRenderConfirmation,
                    onCancel = viewModel::cancelRender,
                    onRetry = viewModel::requestRender,
                    onDone = onBack,
                )
            }
            Spacer(Modifier.height(SowDims.Space24))
        }
    }
}

@Composable
fun RenderForm(
    config: RenderFormConfig,
    isSubmitting: Boolean,
    hasPreviousRender: Boolean,
    onConfigChange: (RenderFormConfig) -> Unit,
    onSubmit: () -> Unit,
    onConfirmPrevious: () -> Unit,
) {
    Column {
        SowPanel(title = stringResource(R.string.render_output_title)) {
            ToggleRow(
                title = stringResource(R.string.render_output_audio),
                subtitle = stringResource(R.string.render_output_audio_note),
                checked = config.audioEnabled,
                onCheckedChange = { onConfigChange(config.copy(audioEnabled = it)) },
                testTag = "render-audio-toggle",
            )
            ToggleRow(
                title = stringResource(R.string.render_output_video),
                subtitle = stringResource(R.string.render_output_video_note),
                checked = config.videoEnabled,
                onCheckedChange = { onConfigChange(config.copy(videoEnabled = it)) },
                showDivider = false,
                testTag = "render-video-toggle",
            )
        }

        if (config.videoEnabled) {
            SowPanel(title = stringResource(R.string.render_video_title)) {
                Column(verticalArrangement = Arrangement.spacedBy(SowDims.Space16)) {
                    ChoiceRow(
                        title = stringResource(R.string.render_template),
                        options = RenderTemplate.entries.map { it.value to stringResource(it.labelRes()) },
                        selected = config.template,
                        onSelected = { onConfigChange(config.copy(template = it)) },
                    )
                    ChoiceRow(
                        title = stringResource(R.string.render_resolution),
                        options = RenderResolution.entries.map { it.value to stringResource(it.labelRes()) },
                        selected = config.resolution,
                        onSelected = { onConfigChange(config.copy(resolution = it)) },
                    )
                    ChoiceRow(
                        title = stringResource(R.string.render_font_size),
                        options = RenderFontSize.entries.map { it.value to stringResource(it.labelRes()) },
                        selected = config.fontSizePreset,
                        onSelected = { onConfigChange(config.copy(fontSizePreset = it)) },
                    )
                    ChoiceRow(
                        title = stringResource(R.string.render_font_family),
                        options = RenderFontFamily.entries.map { it.value to stringResource(it.labelRes()) },
                        selected = config.fontFamily,
                        onSelected = { onConfigChange(config.copy(fontFamily = it)) },
                    )
                    Column(
                        modifier =
                            Modifier
                                .fillMaxWidth()
                                .background(SowColors.Surface2, RoundedCornerShape(SowDims.RadiusMd))
                                .padding(SowDims.Space16),
                        verticalArrangement = Arrangement.spacedBy(SowDims.Space8),
                    ) {
                        Text("耶和華是我的牧者", style = SowType.LyricNow)
                        Text("我必不至缺乏", style = SowType.LyricNext)
                    }
                }
            }
        }

        SowPanel(title = stringResource(R.string.render_title_card_title)) {
            SowRow(
                label = stringResource(R.string.render_title_card_include),
                showDivider = config.includeTitleCard,
                trailing = {
                    SowSwitch(
                        checked = config.includeTitleCard,
                        onCheckedChange = { onConfigChange(config.copy(includeTitleCard = it)) },
                        modifier = Modifier.testTag("render-title-card-toggle"),
                    )
                },
            )
            if (config.includeTitleCard) {
                Spacer(Modifier.height(SowDims.Space12))
                ChoiceRow(
                    title = stringResource(R.string.render_title_card_duration),
                    options =
                        RenderTitleCardDurations.map {
                            it.toString() to stringResource(R.string.render_title_card_seconds, it)
                        },
                    selected = config.titleCardDurationSeconds.toString(),
                    onSelected = { onConfigChange(config.copy(titleCardDurationSeconds = it.toInt())) },
                )
                Spacer(Modifier.height(SowDims.Space12))
                OutlinedTextField(
                    value = config.titleCardLines.joinToString("\n"),
                    onValueChange = { text ->
                        onConfigChange(
                            config.copy(titleCardLines = text.replace("\r\n", "\n").lines()),
                        )
                    },
                    label = { Text(stringResource(R.string.render_title_card_custom)) },
                    supportingText = { Text(stringResource(R.string.render_title_card_hint)) },
                    minLines = 3,
                    shape = RoundedCornerShape(SowDims.RadiusMd),
                    colors =
                        OutlinedTextFieldDefaults.colors(
                            focusedTextColor = SowColors.Fg,
                            unfocusedTextColor = SowColors.Fg,
                            focusedContainerColor = SowColors.Surface2,
                            unfocusedContainerColor = SowColors.Surface2,
                            cursorColor = SowColors.Cue,
                            focusedBorderColor = SowColors.Cue,
                            unfocusedBorderColor = SowColors.Line,
                            focusedLabelColor = SowColors.Cue,
                            unfocusedLabelColor = SowColors.Fg3,
                            focusedSupportingTextColor = SowColors.Fg3,
                            unfocusedSupportingTextColor = SowColors.Fg3,
                        ),
                    modifier = Modifier.fillMaxWidth().testTag("render-title-card-lines"),
                )
            }
        }

        if (hasPreviousRender) {
            SowPanel(title = stringResource(R.string.render_previous_title)) {
                Text(stringResource(R.string.render_previous_notice), style = SowType.Meta)
                Spacer(Modifier.height(SowDims.Space12))
                SowPrimaryButton(
                    text = stringResource(R.string.render_previous_start),
                    onClick = onConfirmPrevious,
                    enabled = !isSubmitting,
                    block = true,
                )
            }
        } else {
            Spacer(Modifier.height(SowDims.Space16))
            SowPrimaryButton(
                text = stringResource(if (isSubmitting) R.string.render_starting else R.string.render_start),
                onClick = onSubmit,
                enabled = !isSubmitting && (config.audioEnabled || config.videoEnabled),
                block = true,
                minHeight = 52.dp,
                modifier = Modifier.fillMaxWidth().testTag("render-start-button"),
            )
        }
    }
}

@Composable
private fun RenderStatusPanel(
    job: RenderJob,
    sizes: ArtifactSizes?,
    offlineArtifacts: List<OfflineArtifactMetadata>,
    isPolling: Boolean,
    retryCount: Int,
    showRetry: Boolean,
    onCancel: () -> Unit,
    onRetry: () -> Unit,
    onDone: () -> Unit,
) {
    SowPanel(title = stringResource(R.string.render_status_title)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(SowDims.Space8),
        ) {
            Text(
                stringResource(job.status.labelRes()),
                style = SowType.RowLabel,
                color = SowColors.Fg,
                modifier = Modifier.testTag("render-job-status"),
            )
            if (isPolling) {
                SowBadge(stringResource(R.string.render_status_polling), BadgeTone.Muted)
            }
            if (retryCount > 0) {
                SowBadge(
                    stringResource(R.string.render_status_retry_count, retryCount),
                    BadgeTone.Warn,
                )
            }
        }
        job.phase?.let { phase ->
            Spacer(Modifier.height(SowDims.Space8))
            Text(
                stringResource(
                    R.string.render_phase_progress,
                    stringResource(phase.labelRes()),
                    job.phaseIndex ?: 0,
                    job.totalPhases ?: 0,
                ),
                style = SowType.Meta,
            )
        }
        job.errorMessage?.let { message ->
            Spacer(Modifier.height(SowDims.Space8))
            Text(
                message,
                style = SowType.Meta,
                color = SowColors.Bad,
                modifier = Modifier.testTag("render-job-error"),
            )
        }
        if (job.isActive) {
            val percent = renderPercent(job)
            val description =
                if (percent != null) {
                    stringResource(R.string.render_progress_description, percent)
                } else {
                    stringResource(R.string.render_progress_indeterminate)
                }
            Spacer(Modifier.height(SowDims.Space12))
            SowProgress(
                percent = percent,
                modifier =
                    Modifier
                        .fillMaxWidth()
                        .semantics { contentDescription = description }
                        .testTag("render-progress"),
            )
            if (percent != null) {
                Spacer(Modifier.height(SowDims.Space8))
                Text(stringResource(R.string.render_progress_percent, percent), style = SowType.Meta)
            }
        }
        if (job.hasPlayableArtifacts) {
            Spacer(Modifier.height(SowDims.Space12))
            Text(
                artifactLabel(sizes, job, stringResource(R.string.render_artifacts_ready)),
                style = SowType.Meta,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.testTag("render-artifact-availability"),
            )
            if (offlineArtifacts.isNotEmpty()) {
                val copies =
                    offlineArtifacts.map {
                        "${stringResource(it.kind.labelRes())}: ${stringResource(it.status.labelRes())}"
                    }
                Text(
                    copies.joinToString(" • "),
                    style = SowType.Meta,
                    modifier = Modifier.testTag("render-offline-cache-state"),
                )
            }
        } else if (job.status == RenderJobStatus.Completed) {
            Spacer(Modifier.height(SowDims.Space12))
            Text(
                stringResource(R.string.render_artifacts_missing),
                style = SowType.Meta,
                color = SowColors.Bad,
            )
        }
        Spacer(Modifier.height(SowDims.Space12))
        Column(verticalArrangement = Arrangement.spacedBy(SowDims.Space8)) {
            if (job.isActive) {
                SowGhostButton(
                    text = stringResource(R.string.render_status_cancel),
                    onClick = onCancel,
                    block = true,
                    modifier = Modifier.testTag("render-cancel-button"),
                )
            }
            if ((job.status == RenderJobStatus.Failed || job.status == RenderJobStatus.Cancelled) && showRetry) {
                SowGhostButton(
                    text = stringResource(R.string.render_retry),
                    onClick = onRetry,
                    block = true,
                    modifier = Modifier.testTag("render-retry-button"),
                )
            }
            if (!job.isActive) {
                SowGhostButton(
                    text = stringResource(R.string.render_status_done),
                    onClick = onDone,
                    block = true,
                    modifier = Modifier.testTag("render-done-button"),
                )
            }
        }
    }
}

@Composable
private fun ToggleRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    testTag: String,
    showDivider: Boolean = true,
) {
    SowRow(
        label = title,
        note = subtitle,
        showDivider = showDivider,
        trailing = {
            SowSwitch(
                checked = checked,
                onCheckedChange = onCheckedChange,
                modifier = Modifier.testTag(testTag),
            )
        },
    )
}

@Composable
private fun ChoiceRow(
    title: String,
    options: List<Pair<String, String>>,
    selected: String,
    onSelected: (String) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(title, style = SowType.RowLabel, color = SowColors.Fg)
        options.chunked(2).forEach { rowOptions ->
            Row(horizontalArrangement = Arrangement.spacedBy(SowDims.Space8), modifier = Modifier.fillMaxWidth()) {
                rowOptions.forEach { (value, label) ->
                    SowFilterChip(
                        label = label,
                        selected = selected == value,
                        onClick = { onSelected(value) },
                        modifier = Modifier.weight(1f).testTag("render-choice-$value"),
                    )
                }
                if (rowOptions.size == 1) {
                    Spacer(Modifier.weight(1f))
                }
            }
        }
    }
}

@StringRes
private fun RenderTemplate.labelRes(): Int =
    when (this) {
        RenderTemplate.Midnight -> R.string.render_template_midnight
        RenderTemplate.Sanctuary -> R.string.render_template_sanctuary
        RenderTemplate.StillWaters -> R.string.render_template_still_waters
        RenderTemplate.Daylight -> R.string.render_template_daylight
    }

@StringRes
private fun RenderResolution.labelRes(): Int =
    when (this) {
        RenderResolution.Hd720 -> R.string.render_resolution_720p
        RenderResolution.FullHd1080 -> R.string.render_resolution_1080p
    }

@StringRes
private fun RenderFontFamily.labelRes(): Int =
    when (this) {
        RenderFontFamily.Traditional -> R.string.render_font_family_traditional
        RenderFontFamily.Elegant -> R.string.render_font_family_elegant
        RenderFontFamily.Modern -> R.string.render_font_family_modern
        RenderFontFamily.Classic -> R.string.render_font_family_classic
    }

@StringRes
private fun RenderFontSize.labelRes(): Int =
    when (this) {
        RenderFontSize.Small -> R.string.render_font_size_small
        RenderFontSize.Medium -> R.string.render_font_size_medium
        RenderFontSize.Large -> R.string.render_font_size_large
        RenderFontSize.ExtraLarge -> R.string.render_font_size_extra_large
    }

@StringRes
private fun RenderJobStatus.labelRes(): Int =
    when (this) {
        RenderJobStatus.Queued -> R.string.render_status_queued
        RenderJobStatus.Running -> R.string.render_status_running
        RenderJobStatus.Completed -> R.string.render_status_completed
        RenderJobStatus.Failed -> R.string.render_status_failed
        RenderJobStatus.Cancelled -> R.string.render_status_cancelled
    }

@StringRes
private fun RenderPhase.labelRes(): Int =
    when (this) {
        RenderPhase.Preparing -> R.string.render_phase_preparing
        RenderPhase.MixingAudio -> R.string.render_phase_mixing_audio
        RenderPhase.RenderingFrames -> R.string.render_phase_rendering_frames
        RenderPhase.EncodingVideo -> R.string.render_phase_encoding_video
        RenderPhase.Uploading -> R.string.render_phase_uploading
        RenderPhase.Completed -> R.string.render_phase_completed
    }

@StringRes
private fun OfflineArtifactKind.labelRes(): Int =
    when (this) {
        OfflineArtifactKind.Audio -> R.string.render_artifact_audio
        OfflineArtifactKind.Video -> R.string.render_artifact_video
        OfflineArtifactKind.Chapters -> R.string.render_artifact_chapters
    }

@StringRes
private fun OfflineArtifactStatus.labelRes(): Int =
    when (this) {
        OfflineArtifactStatus.Available -> R.string.render_artifact_available
        OfflineArtifactStatus.Queued -> R.string.render_artifact_queued
        OfflineArtifactStatus.Cached -> R.string.render_artifact_cached
        OfflineArtifactStatus.Failed -> R.string.render_artifact_failed
        OfflineArtifactStatus.Stale -> R.string.render_artifact_stale
    }

private fun artifactLabel(
    sizes: ArtifactSizes?,
    job: RenderJob,
    fallback: String,
): String {
    val audio = job.mp3R2Key?.let { "MP3 ${sizes?.mp3SizeBytes?.formatBytes().orEmpty()}".trim() }
    val video = job.mp4R2Key?.let { "MP4 ${sizes?.mp4SizeBytes?.formatBytes().orEmpty()}".trim() }
    return listOfNotNull(audio, video).joinToString(" • ").ifBlank { fallback }
}

private fun Long.formatBytes(): String =
    when {
        this >= 1_048_576 -> "${this / 1_048_576} MB"
        this >= 1_024 -> "${this / 1_024} KB"
        else -> "$this B"
    }

private fun formatDuration(seconds: Double?): String {
    val total = seconds?.toInt() ?: return "0:00"
    val minutes = total / 60
    val remainder = total % 60
    return "$minutes:${remainder.toString().padStart(2, '0')}"
}
