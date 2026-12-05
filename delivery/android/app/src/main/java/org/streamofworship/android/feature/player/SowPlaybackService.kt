package org.streamofworship.android.feature.player

import android.app.PendingIntent
import android.content.Intent
import androidx.media3.common.C
import androidx.media3.common.AudioAttributes
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService

/**
 * Foreground service hosting the playback [MediaSession] so the system can publish the
 * lock-screen / notification transport controls and so audio continues in the background.
 *
 * Worship attaches its video surface through a MediaController while the service keeps
 * ownership of the player across activity recreation and screen lock.
 */
class SowPlaybackService : MediaSessionService() {
    private var mediaSession: MediaSession? = null

    override fun onCreate() {
        super.onCreate()
        val player =
            ExoPlayer
                .Builder(this)
                .setAudioAttributes(AudioAttributes.DEFAULT, true)
                .setHandleAudioBecomingNoisy(true)
                .build()
                .apply {
                    setWakeMode(C.WAKE_MODE_NETWORK)
                }
        val sessionActivity = Intent(this, org.streamofworship.android.MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
        val builder = MediaSession.Builder(this, player)
        builder.setSessionActivity(PendingIntent.getActivity(this, 0, sessionActivity, PendingIntent.FLAG_IMMUTABLE))
        mediaSession = builder.build()
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = mediaSession

    override fun onTaskRemoved(rootIntent: Intent?) {
        val player = mediaSession?.player
        if (
            player == null ||
            !player.playWhenReady ||
            player.mediaItemCount == 0 ||
            player.playbackState == Player.STATE_IDLE ||
            player.playbackState == Player.STATE_ENDED
        ) {
            stopSelf()
        }
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        mediaSession?.run {
            player.release()
            release()
        }
        mediaSession = null
        super.onDestroy()
    }
}
