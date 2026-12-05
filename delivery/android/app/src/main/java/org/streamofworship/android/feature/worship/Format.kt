package org.streamofworship.android.feature.worship

import java.util.Locale

/** `mm:ss` for a non-negative duration, e.g. `04:07`. */
internal fun mmss(millis: Long): String {
    val seconds = millis.coerceAtLeast(0) / 1000
    return String.format(Locale.US, "%02d:%02d", seconds / 60, seconds % 60)
}

/** Gigabytes with one decimal, e.g. `1.4`. */
internal fun gb(bytes: Long): String = String.format(Locale.US, "%.1f", bytes.coerceAtLeast(0) / 1_000_000_000.0)
