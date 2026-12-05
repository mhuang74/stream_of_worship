package org.streamofworship.android.feature.worship

import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import org.streamofworship.android.R
import org.streamofworship.android.core.design.SowColors
import org.streamofworship.android.core.design.SowDims
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowSheet
import org.streamofworship.android.core.design.SowType
import org.streamofworship.android.core.device.ShieldState

/** One label for the same state everywhere the shield is surfaced. Armed wins over missing access. */
@Composable
internal fun shieldStateLabel(shield: ShieldState): String =
    when {
        shield.armed -> stringResource(R.string.shield_state_armed)
        !shield.access -> stringResource(R.string.shield_state_needs_access)
        else -> stringResource(R.string.shield_state_off)
    }

/**
 * The single shield sheet: Settings, the worship readiness check, and the controller all open it.
 * It states exactly which interruptions Android silences and what can still get through.
 */
@Composable
internal fun ShieldSheet(
    shield: ShieldState,
    setActive: Boolean,
    onArm: () -> Unit,
    onDisarm: () -> Unit,
    onOpenAccess: () -> Unit,
    onDismiss: () -> Unit,
) {
    SowSheet(title = stringResource(R.string.shield_title), onDismiss = onDismiss) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .verticalScroll(rememberScrollState()),
        ) {
            Text(text = shieldStateLabel(shield), style = SowType.ConsoleName, color = SowColors.Fg2)
            Spacer(Modifier.height(SowDims.Space12))
            ShieldBullet(R.string.shield_bullet_chimes)
            ShieldBullet(R.string.shield_bullet_calls)
            ShieldBullet(R.string.shield_bullet_alarms)
            ShieldBullet(R.string.shield_bullet_vibration)
            Spacer(Modifier.height(SowDims.Space12))
            Text(text = stringResource(R.string.shield_caveat), style = SowType.Meta)
            if (!shield.access) {
                Spacer(Modifier.height(SowDims.Space8))
                Text(text = stringResource(R.string.shield_access_note), style = SowType.Meta)
            }
        }
        Spacer(Modifier.height(SowDims.Space12))
        when {
            !shield.access ->
                SowGhostButton(
                    text = stringResource(R.string.shield_allow_access),
                    onClick = onOpenAccess,
                    block = true,
                    modifier = Modifier.testTag("shield-access"),
                )
            shield.armed -> {
                if (setActive) {
                    Text(
                        text = stringResource(R.string.shield_blocked_active),
                        style = SowType.Meta,
                        modifier = Modifier.testTag("shield-blocked"),
                    )
                    Spacer(Modifier.height(SowDims.Space8))
                }
                SowGhostButton(
                    text = stringResource(R.string.shield_disarm),
                    onClick = onDisarm,
                    enabled = !setActive,
                    block = true,
                    modifier = Modifier.testTag("shield-disarm"),
                )
            }
            else ->
                SowGhostButton(
                    text = stringResource(R.string.shield_arm),
                    onClick = onArm,
                    block = true,
                    modifier = Modifier.testTag("shield-arm"),
                )
        }
    }
}

@Composable
private fun ShieldBullet(
    @StringRes textRes: Int,
) {
    Row(modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Text(text = "•", style = SowType.Body, color = SowColors.Fg3)
        Spacer(Modifier.width(SowDims.Space8))
        Text(
            text = stringResource(textRes),
            style = SowType.Body,
            color = SowColors.Fg2,
            modifier = Modifier.weight(1f),
        )
    }
}
