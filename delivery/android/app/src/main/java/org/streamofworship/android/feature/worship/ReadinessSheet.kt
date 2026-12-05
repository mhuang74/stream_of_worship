package org.streamofworship.android.feature.worship

import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import org.streamofworship.android.R
import org.streamofworship.android.core.design.SowColors
import org.streamofworship.android.core.design.SowDims
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowPrimaryButton
import org.streamofworship.android.core.design.SowProgress
import org.streamofworship.android.core.design.SowRow
import org.streamofworship.android.core.design.SowSheet
import org.streamofworship.android.core.design.SowType

/**
 * The per-set readiness gate. Five checks prove the video, its lyric manifest, the receiver, this
 * phone's artifact server and the interruption shield; only then does `Test TV` play the set on the
 * TV, and only a confirmed `Ready` test enables `Start worship`.
 */
@Composable
internal fun ReadinessSheet(
    view: ReadinessView,
    checks: List<ReadinessCheck>,
    preflight: TvPreflight,
    targetMillis: Long,
    otherSetActive: Boolean,
    onFix: (ReadinessFix) -> Unit,
    onTest: () -> Unit,
    onCancelTest: () -> Unit,
    onStart: () -> Unit,
    onVolume: (Double) -> Unit,
    onDismiss: () -> Unit,
) {
    val testEnabled = readinessTestEnabled(checks, otherSetActive)
    SowSheet(title = stringResource(R.string.worship_readiness), onDismiss = onDismiss) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .verticalScroll(rememberScrollState()),
        ) {
            Text(text = view.title, style = SowType.ConsoleName, color = SowColors.Fg2)
            Spacer(Modifier.height(SowDims.Space12))
            checks.forEach { check ->
                SowRow(
                    label = stringResource(check.kind.labelRes()),
                    state = stringResource(if (check.passed) R.string.readiness_check_passed else R.string.readiness_check_failed),
                    stateOff = !check.passed,
                    trailing = check.fix?.let { fix -> { FixControl(check.kind, fix, check.fixEnabled, onFix) } },
                )
            }
            if (view.inspecting) {
                Spacer(Modifier.height(SowDims.Space12))
                SowProgress(percent = null)
            }
            Spacer(Modifier.height(SowDims.Space12))
            Text(text = stringResource(R.string.readiness_test_note), style = SowType.Meta)
            val failed = readinessFailedCount(checks)
            if (failed > 0) {
                Spacer(Modifier.height(SowDims.Space8))
                Text(
                    text =
                        if (failed == 1) {
                            stringResource(R.string.readiness_failed_one)
                        } else {
                            stringResource(R.string.readiness_failed_many, failed)
                        },
                    style = SowType.Meta,
                )
            }
            if (otherSetActive) {
                Spacer(Modifier.height(SowDims.Space8))
                Text(
                    text = stringResource(R.string.readiness_other_set),
                    style = SowType.Meta,
                    modifier = Modifier.testTag("readiness-other-set"),
                )
            }
            Spacer(Modifier.height(SowDims.Space12))
            when (preflight.state) {
                TvPreflightState.Idle -> {
                    if (failed == 0) Text(text = stringResource(R.string.readiness_before_test), style = SowType.Body)
                }
                TvPreflightState.Testing -> TestingBlock(view, preflight, targetMillis, onCancelTest, onVolume)
                TvPreflightState.Ready -> Text(text = stringResource(R.string.readiness_after_test), style = SowType.Body)
                TvPreflightState.Failed ->
                    Text(
                        text = preflight.error ?: stringResource(R.string.readiness_test_failed),
                        style = SowType.Body,
                        color = SowColors.Bad,
                    )
            }
        }
        Spacer(Modifier.height(SowDims.Space12))
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(SowDims.Space8)) {
            SowGhostButton(
                text = stringResource(
                    if (preflight.state == TvPreflightState.Failed) R.string.readiness_retry_test else R.string.readiness_test_tv,
                ),
                onClick = onTest,
                enabled = testEnabled,
                block = true,
                modifier = Modifier.weight(1f).testTag("readiness-test"),
            )
            SowPrimaryButton(
                text = stringResource(R.string.worship_action_worship),
                onClick = onStart,
                enabled = preflight.state == TvPreflightState.Ready && testEnabled,
                block = true,
                modifier = Modifier.weight(1f).testTag("readiness-start"),
            )
        }
    }
}

@Composable
private fun TestingBlock(
    view: ReadinessView,
    preflight: TvPreflight,
    targetMillis: Long,
    onCancelTest: () -> Unit,
    onVolume: (Double) -> Unit,
) {
    val percent =
        if (targetMillis > 0) {
            (preflight.positionMillis * 100 / targetMillis).toInt().coerceIn(0, 100)
        } else {
            null
        }
    Text(text = stringResource(R.string.readiness_testing), style = SowType.ConsoleName, color = SowColors.Fg2)
    Spacer(Modifier.height(SowDims.Space8))
    SowProgress(percent = percent)
    Spacer(Modifier.height(SowDims.Space8))
    Text(text = view.manifest?.currentCueAt(preflight.positionMillis)?.text ?: "—", style = SowType.Body)
    Text(
        text = "${mmss(preflight.positionMillis)} / ${mmss(targetMillis)}",
        style = SowType.Meta,
    )
    if (preflight.buffering) {
        Text(text = stringResource(R.string.console_buffering), style = SowType.Meta)
    }
    Spacer(Modifier.height(SowDims.Space8))
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(SowDims.Space8)) {
        SowGhostButton(
            text = stringResource(R.string.readiness_volume_down),
            onClick = { onVolume(-0.05) },
            small = true,
            modifier = Modifier.testTag("readiness-volume-down"),
        )
        preflight.volumePercent?.let { Text(text = "$it%", style = SowType.ConsoleName) }
        SowGhostButton(
            text = stringResource(R.string.readiness_volume_up),
            onClick = { onVolume(0.05) },
            small = true,
            modifier = Modifier.testTag("readiness-volume-up"),
        )
        Spacer(Modifier.width(SowDims.Space8))
        SowGhostButton(
            text = stringResource(R.string.readiness_cancel_test),
            onClick = onCancelTest,
            enabled = !preflight.cancelling,
            small = true,
            modifier = Modifier.testTag("readiness-cancel-test"),
        )
    }
}

@Composable
private fun FixControl(
    kind: ReadinessCheckKind,
    fix: ReadinessFix,
    enabled: Boolean,
    onFix: (ReadinessFix) -> Unit,
) {
    if (fix == ReadinessFix.Reconnect) {
        // The Cast route picker is the reconnect control everywhere else in the app.
        CastRouteButton(modifier = Modifier.size(52.dp).testTag("readiness-reconnect"))
        return
    }
    SowGhostButton(
        text = stringResource(fix.labelRes()),
        onClick = { onFix(fix) },
        enabled = enabled,
        small = true,
        modifier = Modifier.testTag("readiness-fix-${kind.name}"),
    )
}

@StringRes
private fun ReadinessCheckKind.labelRes(): Int =
    when (this) {
        ReadinessCheckKind.Video -> R.string.readiness_check_video
        ReadinessCheckKind.Chapters -> R.string.readiness_check_chapters
        ReadinessCheckKind.CastReceiver -> R.string.readiness_check_cast
        ReadinessCheckKind.ArtifactServer -> R.string.readiness_check_serving
        ReadinessCheckKind.Shield -> R.string.readiness_check_shield
    }

@StringRes
private fun ReadinessFix.labelRes(): Int =
    when (this) {
        ReadinessFix.Download -> R.string.worship_action_download
        ReadinessFix.RenderNow -> R.string.readiness_fix_render_now
        ReadinessFix.RetryRender -> R.string.worship_action_retry_render
        ReadinessFix.Reconnect -> R.string.worship_reconnect
        ReadinessFix.TurnOnServing -> R.string.readiness_fix_turn_on
        ReadinessFix.ArmShield -> R.string.shield_arm
        ReadinessFix.AllowShieldAccess -> R.string.shield_allow_access
    }
