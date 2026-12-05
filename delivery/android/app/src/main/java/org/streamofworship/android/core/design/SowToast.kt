package org.streamofworship.android.core.design

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import java.util.concurrent.atomic.AtomicLong

internal const val ToastVisibleMillis = 2_800L

internal data class ToastMessage(
    val id: Long,
    val text: String,
)

internal object SowToasts {
    private val mutableMessages =
        MutableSharedFlow<ToastMessage>(
            extraBufferCapacity = 8,
            onBufferOverflow = BufferOverflow.DROP_OLDEST,
        )
    private val nextId = AtomicLong(0)

    val messages: SharedFlow<ToastMessage> = mutableMessages.asSharedFlow()

    fun show(message: String) {
        mutableMessages.tryEmit(ToastMessage(nextId.incrementAndGet(), message))
    }
}

@Composable
internal fun SowToastHost(
    messages: Flow<ToastMessage> = SowToasts.messages,
    modifier: Modifier = Modifier,
    visibleMillis: Long = ToastVisibleMillis,
) {
    var current by remember { mutableStateOf<ToastMessage?>(null) }
    var visible by remember { mutableStateOf(false) }

    LaunchedEffect(messages) {
        messages.collect { message ->
            current = message
            visible = true
        }
    }
    LaunchedEffect(current?.id) {
        if (current != null) {
            delay(visibleMillis)
            visible = false
        }
    }

    AnimatedVisibility(
        visible = visible && current != null,
        enter = fadeIn(tween(SowDims.MotionBase)) + slideInVertically(tween(SowDims.MotionBase)) { -it },
        exit = fadeOut(tween(SowDims.MotionFast)) + slideOutVertically(tween(SowDims.MotionFast)) { -it },
        modifier = modifier,
    ) {
        current?.let { message ->
            Text(
                text = message.text,
                style = SowType.ButtonSmall,
                color = SowColors.Fg,
                modifier =
                    Modifier
                        .background(SowColors.Surface3, RoundedCornerShape(SowDims.RadiusMd))
                        .border(1.dp, SowColors.Line, RoundedCornerShape(SowDims.RadiusMd))
                        .padding(horizontal = 16.dp, vertical = 12.dp)
                        .semantics { liveRegion = LiveRegionMode.Polite },
            )
        }
    }
}
