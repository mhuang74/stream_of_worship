package org.streamofworship.android.core.session

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.Job
import org.streamofworship.android.core.network.ApiError
import org.streamofworship.android.core.network.ApiErrorKind
import org.streamofworship.android.core.network.ApiException
import org.streamofworship.android.core.network.CurrentSession

sealed interface AuthState {
    data object Restoring : AuthState

    data object Unauthenticated : AuthState

    data class Authenticated(
        val session: CurrentSession,
    ) : AuthState

    data class Offline(val accountId: String) : AuthState

    data class Error(
        val error: ApiError,
    ) : AuthState
}

interface AuthController {
    val authState: StateFlow<AuthState>

    fun restoreSession()

    fun signIn(
        email: String,
        password: String,
    )

    fun register(
        name: String,
        email: String,
        password: String,
    )

    fun signOut()

    /**
     * Reflect a server-side session invalidation (e.g. a 401 on any protected request) back to
     * the auth gate so protected screens return to the login screen instead of trapping the
     * user on stale authenticated content. Does not perform a network sign-out call.
     */
    fun onSessionExpired()
}

class AuthSessionManager(
    private val repository: AuthRepository,
    private val scope: CoroutineScope,
    private val offlineAccount: OfflineAccountStore? = null,
    private val hasNetwork: () -> Boolean = { true },
) : AuthController {
    private val mutableAuthState = MutableStateFlow<AuthState>(AuthState.Restoring)
    override val authState: StateFlow<AuthState> = mutableAuthState.asStateFlow()
    private var authRequest: Job? = null

    override fun restoreSession() {
        if (authRequest?.isActive == true) return
        val accountId = offlineAccount?.read()
        if (accountId != null && !hasNetwork()) {
            mutableAuthState.value = AuthState.Offline(accountId)
            return
        }
        authRequest = scope.launch {
            runCatching { repository.restoreSession() }
                .onSuccess { session ->
                    if (session == null) {
                        offlineAccount?.clear()
                        mutableAuthState.value = AuthState.Unauthenticated
                    } else {
                        verify(session)
                    }
                }.onFailure { error ->
                    if (error is kotlinx.coroutines.CancellationException) throw error
                    val apiError = error.toApiError()
                    val accountId = offlineAccount?.read()
                    val unavailable = apiError.kind in setOf(ApiErrorKind.Network, ApiErrorKind.Server, ApiErrorKind.Malformed)
                    mutableAuthState.value =
                        if (unavailable && accountId != null) AuthState.Offline(accountId)
                        else AuthState.Error(apiError)
                }
        }
    }

    override fun signIn(
        email: String,
        password: String,
    ) {
        mutableAuthState.value = AuthState.Restoring
        authRequest?.cancel()
        authRequest = scope.launch {
            runCatching { repository.signIn(email = email, password = password) }
                .onSuccess(::verify)
                .onFailure(::showError)
        }
    }

    override fun register(
        name: String,
        email: String,
        password: String,
    ) {
        mutableAuthState.value = AuthState.Restoring
        authRequest?.cancel()
        authRequest = scope.launch {
            runCatching { repository.register(name = name, email = email, password = password) }
                .onSuccess(::verify)
                .onFailure(::showError)
        }
    }

    override fun signOut() {
        offlineAccount?.clear()
        authRequest?.cancel()
        if (mutableAuthState.value is AuthState.Offline) {
            repository.clearSession()
            mutableAuthState.value = AuthState.Unauthenticated
            return
        }
        mutableAuthState.value = AuthState.Restoring
        authRequest = scope.launch {
            runCatching { repository.signOut() }
            mutableAuthState.value = AuthState.Unauthenticated
        }
    }

    override fun onSessionExpired() {
        if (mutableAuthState.value is AuthState.Authenticated || mutableAuthState.value is AuthState.Offline) {
            offlineAccount?.clear()
            authRequest?.cancel()
            mutableAuthState.value = AuthState.Unauthenticated
        }
    }

    private fun verify(session: CurrentSession) {
        offlineAccount?.write(session.user.id)
        mutableAuthState.value = AuthState.Authenticated(session)
    }

    private fun showError(error: Throwable) {
        if (error is kotlinx.coroutines.CancellationException) throw error
        mutableAuthState.value = AuthState.Error(error.toApiError())
    }

    private fun Throwable.toApiError(): ApiError =
        when (this) {
            is ApiException -> error
            else ->
                ApiError(
                    message = message ?: "Authentication failed.",
                    kind = ApiErrorKind.Unknown,
                )
        }
}
