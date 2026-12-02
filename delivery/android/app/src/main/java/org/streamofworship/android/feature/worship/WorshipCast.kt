package org.streamofworship.android.feature.worship

import android.content.Context
import com.google.android.gms.cast.CastMediaControlIntent
import com.google.android.gms.cast.framework.CastContext
import com.google.android.gms.cast.framework.CastOptions
import com.google.android.gms.cast.framework.CastSession
import com.google.android.gms.cast.framework.CastState
import com.google.android.gms.cast.framework.CastStateListener
import com.google.android.gms.cast.framework.OptionsProvider
import com.google.android.gms.cast.framework.SessionManagerListener
import com.google.android.gms.cast.framework.SessionProvider
import com.google.android.gms.cast.framework.media.CastMediaOptions
import com.google.android.gms.cast.framework.media.NotificationOptions
import java.util.concurrent.Executors

class WorshipCastOptions : OptionsProvider {
    override fun getCastOptions(context: Context): CastOptions {
        val notifications = NotificationOptions.Builder()
            .setTargetActivityClassName("org.streamofworship.android.MainActivity")
            .build()
        return CastOptions.Builder()
            .setReceiverApplicationId(CastMediaControlIntent.DEFAULT_MEDIA_RECEIVER_APPLICATION_ID)
            .setResumeSavedSession(true)
            .setEnableReconnectionService(true)
            .setCastMediaOptions(CastMediaOptions.Builder().setNotificationOptions(notifications).build())
            .build()
    }

    override fun getAdditionalSessionProviders(context: Context): List<SessionProvider>? = null
}

internal enum class TvDiscovery { Checking, Available, None, Unsupported }

internal val castExecutor = Executors.newSingleThreadExecutor()

internal class WorshipCast(
    context: Context,
    private val onDiscovery: (TvDiscovery) -> Unit,
    private val onConnected: (CastSession, Boolean) -> Unit,
    private val onDisconnected: (CastSession) -> Unit,
) : SessionManagerListener<CastSession>, CastStateListener {
    private var cast: CastContext? = null
    private var closed = false
    val session get() = cast?.sessionManager?.currentCastSession

    init {
        runCatching { CastContext.getSharedInstance(context, castExecutor) }
            .onFailure { onDiscovery(TvDiscovery.Unsupported) }
            .onSuccess { task ->
                task.addOnSuccessListener { instance ->
                    if (!closed) {
                        cast = instance
                        instance.addCastStateListener(this)
                        instance.sessionManager.addSessionManagerListener(this, CastSession::class.java)
                        onCastStateChanged(instance.castState)
                        session?.takeIf { it.isConnected }?.let { onConnected(it, false) }
                    }
                }.addOnFailureListener { if (!closed) onDiscovery(TvDiscovery.Unsupported) }
            }
    }

    fun disconnect(stopReceiver: Boolean) {
        cast?.sessionManager?.endCurrentSession(stopReceiver)
    }

    fun close() {
        closed = true
        cast?.removeCastStateListener(this)
        cast?.sessionManager?.removeSessionManagerListener(this, CastSession::class.java)
    }

    override fun onCastStateChanged(state: Int) {
        onDiscovery(if (state == CastState.NO_DEVICES_AVAILABLE) TvDiscovery.None else TvDiscovery.Available)
    }

    override fun onSessionStarted(session: CastSession, sessionId: String) = onConnected(session, true)
    override fun onSessionResumed(session: CastSession, wasSuspended: Boolean) = onConnected(session, false)
    override fun onSessionStartFailed(session: CastSession, error: Int) = onDisconnected(session)
    override fun onSessionResumeFailed(session: CastSession, error: Int) = onDisconnected(session)
    override fun onSessionEnded(session: CastSession, error: Int) = onDisconnected(session)
    override fun onSessionSuspended(session: CastSession, reason: Int) = onDisconnected(session)
    override fun onSessionStarting(session: CastSession) = Unit
    override fun onSessionResuming(session: CastSession, sessionId: String) = Unit
    override fun onSessionEnding(session: CastSession) = Unit
}
