package org.streamofworship.android.feature.worship

import org.streamofworship.android.core.device.ShieldState
import org.streamofworship.android.core.serve.ServingState
import org.streamofworship.android.data.offline.WorshipCopy
import org.streamofworship.android.data.playback.PlaybackManifest

/**
 * The five things a set must prove before the operator may test the TV: the video and lyric
 * manifest on this phone, a connected receiver, the LAN artifact server the receiver fetches from,
 * and the interruption shield. Pure data, so every combination is testable without a device.
 */
internal enum class ReadinessCheckKind { Video, Chapters, CastReceiver, ArtifactServer, Shield }

/** The one action that resolves a failing check. */
internal enum class ReadinessFix {
    Download,
    RenderNow,
    RetryRender,
    Reconnect,
    TurnOnServing,
    ArmShield,
    AllowShieldAccess,
}

internal data class ReadinessCheck(
    val kind: ReadinessCheckKind,
    val fix: ReadinessFix? = null,
    val fixEnabled: Boolean = true,
) {
    val passed: Boolean get() = fix == null
}

/** Everything the gate reads. The media checks share one decision because one fix repairs both. */
internal data class ReadinessInputs(
    val copyPresent: Boolean,
    val videoPresent: Boolean,
    val manifestReadable: Boolean,
    val castConnected: Boolean,
    val castAvailable: Boolean,
    val servingRunning: Boolean,
    val servingAddressCurrent: Boolean,
    val copyServable: Boolean,
    val shieldArmed: Boolean,
    val shieldAccess: Boolean,
    val online: Boolean,
    val hasCompletedVideoJob: Boolean,
    val renderFailed: Boolean,
)

/** Exactly five checks, in the order the sheet shows them. */
internal fun readinessChecks(inputs: ReadinessInputs): List<ReadinessCheck> {
    // The video and the manifest are one Offline Copy: either both are trustworthy or neither is.
    val mediaOk = inputs.copyPresent && inputs.videoPresent && inputs.manifestReadable
    val mediaFix =
        when {
            mediaOk -> null
            inputs.hasCompletedVideoJob -> ReadinessFix.Download
            inputs.renderFailed -> ReadinessFix.RetryRender
            else -> ReadinessFix.RenderNow
        }
    // Every media fix needs the server; only a re-download needs a Render that already exists.
    val mediaFixEnabled =
        when (mediaFix) {
            null -> true
            ReadinessFix.Download -> inputs.online && inputs.hasCompletedVideoJob
            else -> inputs.online
        }
    val servingOk = inputs.servingRunning && inputs.servingAddressCurrent && inputs.copyServable
    return listOf(
        ReadinessCheck(ReadinessCheckKind.Video, mediaFix, mediaFixEnabled),
        ReadinessCheck(ReadinessCheckKind.Chapters, mediaFix, mediaFixEnabled),
        ReadinessCheck(
            ReadinessCheckKind.CastReceiver,
            fix = if (inputs.castConnected) null else ReadinessFix.Reconnect,
            fixEnabled = inputs.castAvailable,
        ),
        ReadinessCheck(
            ReadinessCheckKind.ArtifactServer,
            fix = if (servingOk) null else ReadinessFix.TurnOnServing,
            // Turning the server on is always worth offering: a stale Wi-Fi address is repaired too.
            fixEnabled = true,
        ),
        ReadinessCheck(
            ReadinessCheckKind.Shield,
            fix =
                when {
                    inputs.shieldArmed -> null
                    inputs.shieldAccess -> ReadinessFix.ArmShield
                    else -> ReadinessFix.AllowShieldAccess
                },
            fixEnabled = true,
        ),
    )
}

internal fun readinessFailedCount(checks: List<ReadinessCheck>): Int = checks.count { !it.passed }

/** The TV test is only meaningful when every check passes and no other set owns the receiver. */
internal fun readinessTestEnabled(
    checks: List<ReadinessCheck>,
    otherSetActive: Boolean,
): Boolean = checks.all { it.passed } && !otherSetActive

/**
 * The gate's live view of one set. [servingAddressCurrent] records whether the LAN address captured
 * when the gate opened still matches this phone's Wi-Fi address, so a Wi-Fi change fails the
 * artifact-server check instead of silently serving an unreachable URL.
 */
internal data class ReadinessView(
    val songsetId: String,
    val title: String,
    val copy: WorshipCopy?,
    val videoPresent: Boolean = false,
    val manifest: PlaybackManifest? = null,
    val servable: Boolean = false,
    val servingAddressCurrent: Boolean = false,
    val inspecting: Boolean = true,
)

internal fun ReadinessView.toInputs(
    castConnected: Boolean,
    castAvailable: Boolean,
    serving: ServingState,
    shield: ShieldState,
    online: Boolean,
    latestVideoJobId: String?,
    renderFailed: Boolean,
): ReadinessInputs =
    ReadinessInputs(
        copyPresent = copy != null,
        videoPresent = videoPresent,
        manifestReadable = manifest != null,
        castConnected = castConnected,
        castAvailable = castAvailable,
        servingRunning = serving.running,
        servingAddressCurrent = serving.running && servingAddressCurrent,
        copyServable = servable && copy != null,
        shieldArmed = shield.armed,
        shieldAccess = shield.access,
        online = online,
        hasCompletedVideoJob = copy != null || latestVideoJobId != null,
        renderFailed = renderFailed,
    )
