package org.streamofworship.android.core.design

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp

@Composable
fun SowLoadingState(
    label: String,
    body: String? = null,
    modifier: Modifier = Modifier,
) {
    StatePanel(
        modifier = modifier.testTag("sow-loading-state"),
        icon = null,
        title = label,
        body = body,
        action = null,
    ) {
        CircularProgressIndicator(color = SowColors.Cue, modifier = Modifier.size(28.dp))
    }
}

@Composable
fun SowErrorState(
    title: String,
    message: String,
    modifier: Modifier = Modifier,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    StatePanel(
        modifier = modifier.testTag("sow-error-state"),
        icon = Icons.Outlined.ErrorOutline,
        iconTint = SowColors.Bad,
        title = title,
        body = message,
        action =
            if (actionLabel != null && onAction != null) {
                { SowGhostButton(text = actionLabel, onClick = onAction) }
            } else {
                null
            },
    )
}

@Composable
fun SowEmptyState(
    title: String,
    message: String,
    modifier: Modifier = Modifier,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    StatePanel(
        modifier = modifier.testTag("sow-empty-state"),
        icon = Icons.Outlined.Inbox,
        iconTint = SowColors.Fg3,
        title = title,
        body = message,
        action =
            if (actionLabel != null && onAction != null) {
                { SowPrimaryButton(text = actionLabel, onClick = onAction) }
            } else {
                null
            },
    )
}

@Composable
private fun StatePanel(
    title: String,
    body: String?,
    icon: ImageVector?,
    modifier: Modifier = Modifier,
    action: (@Composable () -> Unit)?,
    iconTint: androidx.compose.ui.graphics.Color = SowColors.Fg3,
    leading: (@Composable () -> Unit)? = null,
) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        color = SowColors.Surface,
        shape = RoundedCornerShape(SowDims.RadiusMd),
        border = BorderStroke(1.dp, SowColors.LineSoft),
    ) {
        Column(
            modifier = Modifier.padding(PaddingValues(horizontal = 20.dp, vertical = 28.dp)),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            leading?.invoke()
            if (icon != null) {
                Icon(imageVector = icon, contentDescription = null, tint = iconTint)
            }
            Text(text = title, style = SowType.RowLabel, color = SowColors.Fg, textAlign = TextAlign.Center)
            if (body != null) {
                Text(text = body, style = SowType.Meta, textAlign = TextAlign.Center)
            }
            action?.invoke()
        }
    }
}
