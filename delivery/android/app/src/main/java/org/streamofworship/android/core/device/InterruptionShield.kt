package org.streamofworship.android.core.device

import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.provider.Settings
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * What the app can truthfully say about Android's interruption filter.
 *
 * [armed] is any non-ALL filter, whoever set it. [owned] is stricter: the app itself moved the
 * filter from ALL to NONE in this process, so only then may [InterruptionShield.restore] undo it.
 */
internal data class ShieldState(
    val access: Boolean = false,
    val armed: Boolean = false,
    val owned: Boolean = false,
)

/** The slice of [NotificationManager] the shield needs, so the state machine stays testable. */
internal interface InterruptionPolicy {
    val access: Boolean
    val currentFilter: Int

    fun setFilter(filter: Int)
}

internal class AndroidInterruptionPolicy(context: Context) : InterruptionPolicy {
    private val manager: NotificationManager = context.applicationContext.getSystemService(NotificationManager::class.java)

    override val access: Boolean
        get() = manager.isNotificationPolicyAccessGranted

    override val currentFilter: Int
        get() = manager.currentInterruptionFilter

    override fun setFilter(filter: Int) {
        manager.setInterruptionFilter(filter)
    }
}

/**
 * Owns Android's interruption filter. It only ever changes the filter when this process armed it
 * from ALL; a filter some other app or the user set is reported but never touched.
 */
internal class InterruptionShield(private val policy: InterruptionPolicy) {
    private val mutableState = MutableStateFlow(ShieldState())
    private var armedFrom: Int? = null

    val state: StateFlow<ShieldState> = mutableState.asStateFlow()

    /** Re-reads access and the filter, e.g. after returning from the system access screen. */
    fun refresh() {
        publish()
    }

    /**
     * Silences interruptions where Android allows it. Returns whether the shield is now armed,
     * which includes filters this app did not set ([ShieldState.owned] stays false for those).
     */
    fun arm(): Boolean {
        if (!policy.access) {
            publish(access = false)
            return false
        }
        return when (policy.currentFilter) {
            NotificationManager.INTERRUPTION_FILTER_ALL -> {
                val applied = runCatching { policy.setFilter(NotificationManager.INTERRUPTION_FILTER_NONE) }
                if (applied.isSuccess) {
                    armedFrom = NotificationManager.INTERRUPTION_FILTER_ALL
                    // The system's filter read can lag the request; report what we just asked for.
                    publish(filter = NotificationManager.INTERRUPTION_FILTER_NONE)
                } else {
                    publish()
                }
                applied.isSuccess
            }
            NotificationManager.INTERRUPTION_FILTER_NONE -> {
                publish()
                true
            }
            NotificationManager.INTERRUPTION_FILTER_UNKNOWN -> {
                // Android knows nothing about the current filter, so nothing is confirmed silenced.
                armedFrom = null
                publish()
                false
            }
            else -> {
                // PRIORITY / ALARMS: already quieter than ALL, but not this app's doing.
                armedFrom = null
                publish()
                true
            }
        }
    }

    /** Undoes only an app-owned ALL -> NONE change. Used by Disarm, End set, and sign-out. */
    fun restore() {
        val filter = policy.currentFilter
        if (armedFrom == NotificationManager.INTERRUPTION_FILTER_ALL && filter == NotificationManager.INTERRUPTION_FILTER_NONE) {
            if (policy.access) {
                val applied = runCatching { policy.setFilter(NotificationManager.INTERRUPTION_FILTER_ALL) }
                if (applied.isSuccess) {
                    armedFrom = null
                    publish(filter = NotificationManager.INTERRUPTION_FILTER_ALL)
                    return
                }
            }
        } else if (filter == NotificationManager.INTERRUPTION_FILTER_ALL) {
            armedFrom = null
        }
        publish()
    }

    /** Opens the system screen that grants notification-policy access. */
    fun openAccessSettings(context: Context) {
        runCatching {
            context.startActivity(
                Intent(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            )
        }
    }

    private fun publish(
        access: Boolean = policy.access,
        filter: Int = policy.currentFilter,
    ) {
        // Ownership only survives while the filter this process set is still in place.
        if (filter != NotificationManager.INTERRUPTION_FILTER_NONE) armedFrom = null
        // UNKNOWN means the filter is unavailable, not quieter: never claim silenced.
        val squelched =
            filter != NotificationManager.INTERRUPTION_FILTER_ALL &&
                filter != NotificationManager.INTERRUPTION_FILTER_UNKNOWN
        mutableState.value =
            ShieldState(
                access = access,
                armed = squelched,
                owned = armedFrom != null,
            )
    }
}
