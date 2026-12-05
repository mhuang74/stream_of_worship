package org.streamofworship.android.core.design

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import org.streamofworship.android.R

enum class BadgeTone { Ok, Warn, Bad, Muted }

private val BadgeTone.textColor: Color
    get() =
        when (this) {
            BadgeTone.Ok -> SowColors.Ok
            BadgeTone.Warn -> SowColors.Warn
            BadgeTone.Bad -> SowColors.Bad
            BadgeTone.Muted -> SowColors.Fg3
        }

private val BadgeTone.softColor: Color
    get() =
        when (this) {
            BadgeTone.Ok -> SowColors.OkSoft
            BadgeTone.Warn -> SowColors.WarnSoft
            BadgeTone.Bad -> SowColors.BadSoft
            BadgeTone.Muted -> SowColors.Surface3
        }

private val BadgeTone.borderColor: Color
    get() =
        when (this) {
            BadgeTone.Ok -> SowColors.OkBorder
            BadgeTone.Warn -> SowColors.WarnBorder
            BadgeTone.Bad -> SowColors.BadBorder
            BadgeTone.Muted -> SowColors.Line
        }

@Composable
fun SowPageHead(
    title: String,
    subtitle: String? = null,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier =
            modifier
                .fillMaxWidth()
                .padding(start = SowDims.Space16, end = SowDims.Space16, top = SowDims.Space20, bottom = SowDims.Space12),
    ) {
        Text(text = title, style = SowType.PageTitle, color = SowColors.Fg)
        if (subtitle != null) {
            Spacer(Modifier.height(SowDims.Space4))
            Text(text = subtitle, style = SowType.Meta)
        }
    }
}

@Composable
fun SowFilterChip(
    label: String,
    selected: Boolean,
    enabled: Boolean = true,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val shape = RoundedCornerShape(percent = 50)
    val border = if (selected) SowColors.CueBorder else SowColors.Line
    val textColor =
        when {
            !enabled -> SowColors.Fg3
            selected -> SowColors.Cue
            else -> SowColors.Fg2
        }
    Box(
        modifier =
            modifier
                .height(44.dp)
                .background(color = if (selected) SowColors.CueSoft else Color.Transparent, shape = shape)
                .border(width = 1.dp, color = border, shape = shape)
                .selectable(selected = selected, enabled = enabled, role = Role.Button, onClick = onClick)
                .padding(horizontal = SowDims.Space16),
        contentAlignment = Alignment.Center,
    ) {
        Text(text = label, style = SowType.ButtonSmall, color = textColor)
    }
}

@Composable
fun SowBadge(
    text: String,
    tone: BadgeTone,
    modifier: Modifier = Modifier,
) {
    val shape = RoundedCornerShape(percent = 50)
    Row(
        modifier =
            modifier
                .background(tone.softColor, shape)
                .border(1.dp, tone.borderColor, shape)
                .padding(horizontal = 9.dp, vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Box(Modifier.size(6.dp).background(tone.textColor, CircleShape))
        Text(text = text, style = SowType.Badge, color = tone.textColor)
    }
}

@Composable
fun SowPanel(
    title: String,
    subtitle: String? = null,
    badge: (@Composable () -> Unit)? = null,
    action: (@Composable () -> Unit)? = null,
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(
        modifier = modifier.fillMaxWidth().padding(top = SowDims.Space16),
        color = SowColors.Surface,
        shape = RoundedCornerShape(SowDims.RadiusMd),
        border = androidx.compose.foundation.BorderStroke(1.dp, SowColors.LineSoft),
    ) {
        Column(modifier = Modifier.padding(SowDims.Space16)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(text = title, style = SowType.PanelTitle, color = SowColors.Fg)
                if (badge != null) {
                    Spacer(Modifier.width(SowDims.Space8))
                    badge()
                }
                Spacer(Modifier.weight(1f))
                action?.invoke()
            }
            if (subtitle != null) {
                Spacer(Modifier.height(SowDims.Space4))
                Text(text = subtitle, style = SowType.Meta)
            }
            Spacer(Modifier.height(SowDims.Space8))
            content()
        }
    }
}

@Composable
fun SowRow(
    label: String,
    note: String? = null,
    state: String? = null,
    stateOff: Boolean = false,
    onClick: (() -> Unit)? = null,
    showDivider: Boolean = true,
    trailing: (@Composable () -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    Column(modifier = modifier.fillMaxWidth()) {
        Row(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
                    .heightIn(min = 60.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(text = label, style = SowType.RowLabel, color = SowColors.Fg)
                if (note != null) {
                    Spacer(Modifier.height(SowDims.Space4))
                    Text(text = note, style = SowType.Meta)
                }
            }
            if (state != null) {
                Spacer(Modifier.width(SowDims.Space12))
                Text(
                    text = state,
                    style = SowType.ConsoleName,
                    color = if (stateOff) SowColors.Fg3 else SowColors.Cue,
                    textAlign = TextAlign.End,
                )
            }
            if (trailing != null) {
                Spacer(Modifier.width(SowDims.Space12))
                trailing()
            }
        }
        if (showDivider) {
            Box(Modifier.fillMaxWidth().height(1.dp).background(SowColors.LineSoft))
        }
    }
}

@Composable
fun SowPrimaryButton(
    text: String,
    onClick: () -> Unit,
    enabled: Boolean = true,
    block: Boolean = false,
    minHeight: Dp = 48.dp,
    modifier: Modifier = Modifier,
) {
    Button(
        onClick = onClick,
        enabled = enabled,
        shape = RoundedCornerShape(SowDims.RadiusMd),
        colors =
            ButtonDefaults.buttonColors(
                containerColor = SowColors.Cue,
                contentColor = SowColors.CueInk,
                disabledContainerColor = SowColors.Surface3,
                disabledContentColor = SowColors.Fg3,
            ),
        modifier =
            modifier
                .heightIn(min = minHeight)
                .then(if (block) Modifier.fillMaxWidth() else Modifier),
    ) {
        Text(text = text, style = SowType.Button)
    }
}

@Composable
fun SowGhostButton(
    text: String,
    onClick: () -> Unit,
    enabled: Boolean = true,
    block: Boolean = false,
    minHeight: Dp = 48.dp,
    small: Boolean = false,
    modifier: Modifier = Modifier,
) {
    OutlinedButton(
        onClick = onClick,
        enabled = enabled,
        shape = RoundedCornerShape(SowDims.RadiusMd),
        colors =
            ButtonDefaults.outlinedButtonColors(
                containerColor = Color.Transparent,
                contentColor = SowColors.Fg,
                disabledContentColor = SowColors.Fg3,
            ),
        border = androidx.compose.foundation.BorderStroke(1.dp, SowColors.Line),
        contentPadding =
            if (small) {
                androidx.compose.foundation.layout.PaddingValues(horizontal = SowDims.Space12, vertical = SowDims.Space4)
            } else {
                androidx.compose.foundation.layout.PaddingValues(horizontal = SowDims.Space16, vertical = SowDims.Space8)
            },
        modifier =
            modifier
                .heightIn(min = if (small) 44.dp else minHeight)
                .then(if (block) Modifier.fillMaxWidth() else Modifier),
    ) {
        Text(text = text, style = if (small) SowType.ButtonSmall else SowType.Button)
    }
}

@Composable
fun SowSwitch(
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

@Composable
fun SowProgress(
    percent: Int?,
    small: Boolean = false,
    modifier: Modifier = Modifier,
) {
    val height = if (small) 4.dp else 6.dp
    if (percent == null) {
        LinearProgressIndicator(
            modifier = modifier.fillMaxWidth().height(height),
            color = SowColors.Cue,
            trackColor = SowColors.Surface3,
            strokeCap = StrokeCap.Round,
        )
    } else {
        Box(
            modifier =
                modifier
                    .fillMaxWidth()
                    .height(height)
                    .background(SowColors.Surface3, RoundedCornerShape(percent = 50)),
        ) {
            Box(
                Modifier
                    .fillMaxHeight()
                    .fillMaxWidth(percent.coerceIn(0, 100) / 100f)
                    .background(SowColors.Cue, RoundedCornerShape(percent = 50)),
            )
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SowSheet(
    title: String,
    onDismiss: () -> Unit,
    content: @Composable ColumnScope.() -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = SowColors.Surface,
        scrimColor = Color(0x9E05070B),
        shape = RoundedCornerShape(topStart = SowDims.RadiusLg, topEnd = SowDims.RadiusLg),
        dragHandle = null,
    ) {
        Column(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .fillMaxHeight(0.84f)
                    .padding(horizontal = SowDims.Space16)
                    .padding(bottom = SowDims.Space16),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                Text(text = title, style = SowType.SheetTitle, color = SowColors.Fg, modifier = Modifier.weight(1f))
                IconButton(onClick = onDismiss, modifier = Modifier.size(44.dp)) {
                    Icon(Icons.Outlined.Close, contentDescription = stringResource(R.string.action_close), tint = SowColors.Fg2)
                }
            }
            content()
        }
    }
}

@Composable
fun SowConfirm(
    title: String,
    body: String,
    confirmLabel: String,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
    cancelLabel: String = stringResource(R.string.action_cancel),
) {
    Dialog(onDismissRequest = onDismiss) {
        Surface(
            modifier = Modifier.widthIn(max = 342.dp).fillMaxWidth(),
            color = SowColors.Surface,
            shape = RoundedCornerShape(SowDims.RadiusLg),
            border = androidx.compose.foundation.BorderStroke(1.dp, SowColors.Line),
        ) {
            Column(modifier = Modifier.padding(SowDims.Space20)) {
                Text(text = title, style = SowType.SheetTitle, color = SowColors.Fg)
                Spacer(Modifier.height(SowDims.Space8))
                Text(text = body, style = SowType.Body, color = SowColors.Fg2)
                Spacer(Modifier.height(SowDims.Space20))
                Row(horizontalArrangement = Arrangement.spacedBy(SowDims.Space8)) {
                    SowGhostButton(
                        text = cancelLabel,
                        onClick = onDismiss,
                        block = true,
                        modifier = Modifier.weight(1f),
                    )
                    SowPrimaryButton(
                        text = confirmLabel,
                        onClick = onConfirm,
                        block = true,
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }
    }
}
