package org.streamofworship.android.feature.worship

import android.content.Context
import android.os.Looper
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Shadows.shadowOf
import org.streamofworship.android.core.network.AuthSession
import org.streamofworship.android.core.network.AuthUser
import org.streamofworship.android.core.network.CurrentSession
import org.streamofworship.android.core.serve.Serving
import org.streamofworship.android.core.serve.ServingState
import org.streamofworship.android.core.session.AuthController
import org.streamofworship.android.core.session.AuthState

@RunWith(AndroidJUnit4::class)
class WorshipViewModelTest {
    private val context = ApplicationProvider.getApplicationContext<Context>()

    @Before
    fun clearState() {
        Serving.update(ServingState())
    }

    @Test
    fun `signing out stops serving to the tv`() {
        Serving.update(ServingState(running = true, address = "192.168.1.24"))
        val auth = FakeAuthController(AuthState.Offline("acc-1"))

        WorshipViewModel(context, auth)
        shadowOf(Looper.getMainLooper()).idle()
        servingStillOn()

        auth.snapshot.value = AuthState.Unauthenticated
        shadowOf(Looper.getMainLooper()).idle()

        assertEquals(ServingState(), Serving.state.value)
    }

    @Test
    fun `going offline keeps serving`() {
        Serving.update(ServingState(running = true, address = "192.168.1.24"))
        val auth = FakeAuthController(AuthState.Authenticated(session("acc-1")))

        WorshipViewModel(context, auth)
        shadowOf(Looper.getMainLooper()).idle()

        auth.snapshot.value = AuthState.Offline("acc-1")
        shadowOf(Looper.getMainLooper()).idle()

        assertEquals(ServingState(running = true, address = "192.168.1.24"), Serving.state.value)
    }

    private fun servingStillOn() {
        assertEquals(ServingState(running = true, address = "192.168.1.24"), Serving.state.value)
    }

    private fun session(userId: String): CurrentSession =
        CurrentSession(
            user = AuthUser(id = userId, email = "a@b.test", name = "A"),
            session = AuthSession(id = "s-1"),
        )

    private class FakeAuthController(
        initial: AuthState,
    ) : AuthController {
        val snapshot = MutableStateFlow(initial)
        override val authState: StateFlow<AuthState> = snapshot

        override fun restoreSession() = Unit

        override fun signIn(
            email: String,
            password: String,
        ) = Unit

        override fun register(
            name: String,
            email: String,
            password: String,
        ) = Unit

        override fun signOut() = Unit

        override fun onSessionExpired() = Unit
    }
}
