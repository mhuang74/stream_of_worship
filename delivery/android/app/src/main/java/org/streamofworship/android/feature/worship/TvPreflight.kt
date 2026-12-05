package org.streamofworship.android.feature.worship

import org.streamofworship.android.data.playback.PlaybackManifest

/** The audible TV test the readiness gate runs before the operator may start a set. */
internal enum class TvPreflightState { Idle, Testing, Ready, Failed }

/**
 * Whether the receiver still holds the probe frame from this test. `Ready` counts: the probe is
 * paused mid-set on the TV until Start replaces it, so every path that closes the gate must stop it
 * instead of leaving a half-played set on the screen.
 */
internal fun TvPreflightState.holdsProbe(): Boolean =
    this == TvPreflightState.Testing || this == TvPreflightState.Ready

/**
 * Everything the readiness sheet and the runner need to know about the current test. The four ids
 * are the invalidation keys: when any of them changes, a `Ready` result no longer describes the TV
 * that will play this set, so it is discarded.
 */
internal data class TvPreflight(
    val songsetId: String? = null,
    val renderJobId: String? = null,
    val castDeviceId: String? = null,
    val serverAddress: String? = null,
    val state: TvPreflightState = TvPreflightState.Idle,
    val usedCloud: Boolean = false,
    val error: String? = null,
    val positionMillis: Long = 0L,
    val durationMillis: Long = 0L,
    val volumePercent: Int? = null,
    val buffering: Boolean = false,
    val cancelling: Boolean = false,
) {
    fun matches(
        songsetId: String?,
        renderJobId: String?,
        castDeviceId: String?,
        serverAddress: String?,
    ): Boolean =
        this.songsetId == songsetId &&
            this.renderJobId == renderJobId &&
            this.castDeviceId == castDeviceId &&
            this.serverAddress == serverAddress
}

internal data class TvPreflightRequest(
    val songsetId: String,
    val renderJobId: String,
    val title: String,
    val manifest: PlaybackManifest?,
    val castDeviceId: String?,
    val serverAddress: String?,
)

internal const val PreflightTimeoutMillis = 30_000L
internal const val PreflightCancelConfirmMillis = 5_000L
internal const val CloudCredentialRefreshMillis = 30 * 60 * 1000L

/** Fallback target when a manifest has no second non-blank lyric line to stop on. */
private const val PreflightFallbackMillis = 5_000L

/**
 * The position the test must reach before it pauses: the second non-blank lyric line, so the
 * operator hears the opening and can confirm the TV's sound and volume. Fewer than two lines falls
 * back to five seconds, clamped to the Render's own length.
 */
internal fun preflightTargetMillis(manifest: PlaybackManifest): Long {
    val lines =
        manifest.chapters
            .flatMap { it.lines }
            .filter { it.text.isNotBlank() }
            .sortedBy { it.startMillis }
    return lines.getOrNull(1)?.startMillis ?: minOf(manifest.totalDurationMillis, PreflightFallbackMillis)
}
