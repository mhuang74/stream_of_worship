package org.streamofworship.android.core.design

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectable
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import org.streamofworship.android.core.navigation.BottomNavDestination
import org.streamofworship.android.core.navigation.SowBottomNavDestinations
import org.streamofworship.android.core.navigation.SowRoute
import androidx.compose.ui.res.stringResource

@Composable
fun SowTabBar(
    selectedRoutePattern: String,
    onNavigate: (SowRoute) -> Unit,
    modifier: Modifier = Modifier,
    destinations: List<BottomNavDestination> = SowBottomNavDestinations,
) {
    Column(modifier = modifier.fillMaxWidth().background(SowColors.Ink)) {
        Box(Modifier.fillMaxWidth().height(1.dp).background(SowColors.Line))
        Row(
            modifier =
                Modifier
                    .fillMaxWidth()
                    .padding(start = 4.dp, end = 8.dp, top = 8.dp, bottom = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            destinations.forEach { destination ->
                val selected = destination.route.pattern == selectedRoutePattern
                val color = if (selected) SowColors.Fg else SowColors.Fg3
                Column(
                    modifier =
                        Modifier
                            .weight(1f)
                            .heightIn(min = 56.dp)
                            .selectable(
                                selected = selected,
                                role = Role.Tab,
                                onClick = { onNavigate(destination.route) },
                            )
                            .testTag("sow-tab-${destination.route.pattern}"),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.Center,
                ) {
                    Icon(
                        imageVector = destination.icon,
                        contentDescription = null,
                        tint = if (selected) SowColors.Cue else SowColors.Fg3,
                        modifier = Modifier.size(22.dp),
                    )
                    Text(
                        text = stringResource(destination.labelRes),
                        style = SowType.TabLabel,
                        color = color,
                    )
                }
            }
        }
    }
}
