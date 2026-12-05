package org.streamofworship.android.feature.settings

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import org.streamofworship.android.BuildConfig
import org.streamofworship.android.R
import org.streamofworship.android.core.design.SowColors
import org.streamofworship.android.core.design.SowDims
import org.streamofworship.android.core.design.SowGhostButton
import org.streamofworship.android.core.design.SowPageHead
import org.streamofworship.android.core.design.SowPanel
import org.streamofworship.android.core.design.SowRow
import org.streamofworship.android.core.design.SowSheet
import org.streamofworship.android.core.device.AppLanguageOption
import org.streamofworship.android.core.device.DeviceSettings

@Composable
fun SettingsScreen(
    settings: DeviceSettings,
    accountLabel: String,
    onLanguageTag: (String?) -> Unit,
    onKeepAwakeChange: (Boolean) -> Unit,
    onWifiOnlyDownloadsChange: (Boolean) -> Unit,
    onSignOut: () -> Unit,
    modifier: Modifier = Modifier,
) {
    var showLanguage by rememberSaveable { mutableStateOf(false) }
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .testTag("settings-screen"),
    ) {
        SowPageHead(
            title = stringResource(R.string.settings_title),
            subtitle = stringResource(R.string.settings_subtitle),
        )
        Column(modifier = Modifier.padding(horizontal = 16.dp)) {
            SowPanel(title = stringResource(R.string.settings_during_playback)) {
                SowRow(
                    label = stringResource(R.string.settings_keep_awake),
                    note = stringResource(R.string.settings_keep_awake_note),
                    trailing = {
                        SowSwitch(
                            checked = settings.keepAwake,
                            onCheckedChange = onKeepAwakeChange,
                            modifier = Modifier.testTag("settings-keep-awake"),
                        )
                    },
                )
                SowRow(
                    label = stringResource(R.string.settings_wifi_only),
                    note = stringResource(R.string.settings_wifi_only_note),
                    showDivider = false,
                    trailing = {
                        SowSwitch(
                            checked = settings.wifiOnlyDownloads,
                            onCheckedChange = onWifiOnlyDownloadsChange,
                            modifier = Modifier.testTag("settings-wifi-only"),
                        )
                    },
                )
            }
            SowPanel(title = stringResource(R.string.settings_language)) {
                SowRow(
                    label = stringResource(R.string.settings_language),
                    note = stringResource(R.string.settings_language_note),
                    state = stringResource(AppLanguageOption.fromTag(settings.languageTag).labelRes),
                    onClick = { showLanguage = true },
                    showDivider = false,
                    modifier = Modifier.testTag("settings-language"),
                )
            }
            SowPanel(title = stringResource(R.string.settings_app)) {
                SowRow(
                    label = stringResource(R.string.settings_version),
                    state = BuildConfig.VERSION_NAME,
                )
                SowRow(
                    label = stringResource(R.string.settings_account),
                    state = accountLabel,
                    showDivider = false,
                )
                Spacer(Modifier.height(SowDims.Space16))
                SowGhostButton(
                    text = stringResource(R.string.settings_sign_out),
                    onClick = onSignOut,
                    block = true,
                    modifier = Modifier.testTag("settings-sign-out"),
                )
            }
            Spacer(Modifier.height(SowDims.Space24))
        }
    }
    if (showLanguage) {
        SowSheet(
            title = stringResource(R.string.settings_language),
            onDismiss = { showLanguage = false },
        ) {
            AppLanguageOption.entries.forEach { option ->
                SowRow(
                    label = stringResource(option.labelRes),
                    onClick = {
                        showLanguage = false
                        onLanguageTag(option.tag)
                    },
                    modifier = Modifier.testTag("settings-language-${option.name.lowercase()}"),
                )
            }
        }
    }
}

@Composable
private fun SowSwitch(
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    Switch(
        checked = checked,
        onCheckedChange = onCheckedChange,
        colors =
            SwitchDefaults.colors(
                checkedThumbColor = SowColors.CueInk,
                checkedTrackColor = SowColors.Cue,
                checkedBorderColor = SowColors.Cue,
                uncheckedThumbColor = SowColors.Fg3,
                uncheckedTrackColor = SowColors.Surface3,
                uncheckedBorderColor = SowColors.Line,
            ),
        modifier = modifier,
    )
}
