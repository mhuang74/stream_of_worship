package org.streamofworship.android.core.network

import androidx.compose.runtime.Composable
import androidx.compose.ui.res.stringResource
import org.streamofworship.android.R

@Composable
fun ApiError.displayText(): String =
    when (kind) {
        ApiErrorKind.Network -> stringResource(R.string.auth_error_network)
        ApiErrorKind.Server -> stringResource(R.string.auth_error_server)
        ApiErrorKind.Malformed -> stringResource(R.string.auth_error_malformed)
        ApiErrorKind.Unauthorized -> stringResource(R.string.auth_error_unauthorized)
        ApiErrorKind.Validation -> message
        ApiErrorKind.Unknown -> message.ifBlank { stringResource(R.string.auth_error_unknown) }
    }
