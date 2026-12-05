package org.streamofworship.android.core.serve

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import org.streamofworship.android.R
import org.streamofworship.android.core.config.AppConfig
import org.streamofworship.android.core.design.SowToasts
import org.streamofworship.android.core.session.AndroidOfflineAccountStore
import org.streamofworship.android.data.offline.WorshipCopies

/**
 * Holds the LAN artifact server for as long as the user keeps serving. The service is started and
 * stopped only from the Downloads panel (or sign-out here, or an explicit Stop action); Back,
 * screen lock and finishing the activity never stop it.
 */
class ArtifactServerService : Service() {
    private var session: ServingSession? = null
    private var wifiLock: WifiManager.WifiLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val channel =
            NotificationChannel(
                ChannelId,
                getString(R.string.serve_notification_channel),
                NotificationManager.IMPORTANCE_LOW,
            )
        getSystemService(NotificationManager::class.java)?.createNotificationChannel(channel)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopServing()
            stopSelf()
            return START_NOT_STICKY
        }
        // Every command re-posts the notification: a sticky restart arrives with a null intent.
        startForegroundCompat(notification(Serving.state.value))
        if (session != null) return START_STICKY
        val config = AppConfig.fromBuildConfig()
        val base = config.normalizedApiBaseUrl
        val accounts = AndroidOfflineAccountStore(this, base)
        val created =
            ServingSession(
                accountId = accounts::read,
                lanAddress = { lanIpv4(this) },
                copiesFor = { account ->
                    val copies = WorshipCopies(this, base, account)
                    val resolver: VideoResolver = { id -> copies.videoFor(id) }
                    resolver
                },
                onFailure = { SowToasts.show(getString(it.messageRes)) },
                onState = { state ->
                    Serving.update(state)
                    refreshNotification(state)
                },
            )
        session = created
        if (!created.start()) {
            stopServing()
            stopSelf()
            return START_NOT_STICKY
        }
        acquireWifiLock()
        return START_STICKY
    }

    override fun onDestroy() {
        stopServing()
        super.onDestroy()
    }

    private fun startForegroundCompat(notification: Notification) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NotificationId, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        } else {
            startForeground(NotificationId, notification)
        }
    }

    private fun notification(state: ServingState): Notification {
        val stop =
            PendingIntent.getService(
                this,
                0,
                Intent(this, ArtifactServerService::class.java).setAction(ACTION_STOP),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
        return NotificationCompat
            .Builder(this, ChannelId)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle(getString(R.string.serve_notification_title))
            .setContentText(state.url ?: getString(R.string.serve_notification_off))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .addAction(0, getString(R.string.serve_notification_stop), stop)
            .build()
    }

    private fun refreshNotification(state: ServingState) {
        if (!state.running) return
        if (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            return
        }
        NotificationManagerCompat.from(this).notify(NotificationId, notification(state))
    }

    private fun acquireWifiLock() {
        val lock =
            getSystemService(WifiManager::class.java)?.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, WifiLockTag)
                ?: return
        lock.setReferenceCounted(false)
        lock.acquire()
        wifiLock = lock
    }

    private fun stopServing() {
        session?.stop()
        session = null
        wifiLock?.release()
        wifiLock = null
        Serving.update(ServingState())
        stopForeground(STOP_FOREGROUND_REMOVE)
    }

    companion object {
        const val ACTION_STOP = "org.streamofworship.android.action.STOP_SERVING"

        private const val ChannelId = "serving"
        private const val NotificationId = 8090
        private const val WifiLockTag = "sow:serving"
    }
}
