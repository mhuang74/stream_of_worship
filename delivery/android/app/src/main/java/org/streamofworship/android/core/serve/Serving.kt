package org.streamofworship.android.core.serve

import android.content.Context
import android.content.Intent
import androidx.annotation.StringRes
import androidx.core.content.ContextCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.streamofworship.android.R
import java.io.IOException

/**
 * [address] is the bare IPv4 of this phone, not `host:port`, so the readiness issue can compare it
 * against a freshly observed [lanIpv4] and notice a Wi-Fi change. [url] is what the TV is given.
 */
internal data class ServingState(val running: Boolean = false, val address: String? = null) {
    val serverAddress: String? get() = address?.let { "$it:$ServePort" }
    val url: String? get() = serverAddress?.let { "http://$it" }
}

internal enum class ServingFailure(@StringRes val messageRes: Int) {
    NoAccount(R.string.serve_error_no_account),
    NoWifiAddress(R.string.serve_error_no_wifi),
    PortBusy(R.string.serve_error_port_busy),
}

/** Process-wide serving flag the Downloads panel reads and the foreground service writes. */
internal object Serving {
    private val mutableState = MutableStateFlow(ServingState())
    val state: StateFlow<ServingState> = mutableState.asStateFlow()

    fun start(context: Context) {
        val app = context.applicationContext
        ContextCompat.startForegroundService(app, Intent(app, ArtifactServerService::class.java))
    }

    fun stop(context: Context) {
        val app = context.applicationContext
        mutableState.value = ServingState()
        app.stopService(Intent(app, ArtifactServerService::class.java))
    }

    /** Restarts serving so a stale Wi-Fi address is replaced by the current one. */
    fun restart(context: Context) {
        stop(context)
        start(context)
    }

    internal fun update(state: ServingState) {
        mutableState.value = state
    }
}

/**
 * Start/stop state machine behind [ArtifactServerService]: every prerequisite is a lambda so the
 * transitions can be exercised without a device, and every outcome lands on [onState].
 */
internal class ServingSession(
    private val accountId: () -> String?,
    private val lanAddress: () -> String?,
    private val copiesFor: (String) -> VideoResolver,
    private val port: Int = ServePort,
    private val onFailure: (ServingFailure) -> Unit = {},
    private val onState: (ServingState) -> Unit = {},
) {
    private var server: ArtifactServer? = null

    val running: Boolean get() = server != null

    fun start(): Boolean {
        if (server != null) return true
        val account = accountId() ?: return fail(ServingFailure.NoAccount)
        val address = lanAddress() ?: return fail(ServingFailure.NoWifiAddress)
        val created = ArtifactServer(port, copiesFor(account))
        try {
            created.start()
        } catch (_: IOException) {
            created.close()
            return fail(ServingFailure.PortBusy)
        }
        server = created
        onState(ServingState(running = true, address = address))
        return true
    }

    fun stop() {
        server?.close()
        server = null
        onState(ServingState())
    }

    private fun fail(failure: ServingFailure): Boolean {
        onState(ServingState())
        onFailure(failure)
        return false
    }
}
