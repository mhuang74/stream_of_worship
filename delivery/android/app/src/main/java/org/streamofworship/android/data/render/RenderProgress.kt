package org.streamofworship.android.data.render

internal fun renderPercent(job: RenderJob?): Int? {
    if (job == null) return null
    val elapsed = job.elapsedSeconds
    val estimated = job.estimatedTotalSeconds
    if (elapsed != null && estimated != null && estimated > 0) {
        return (elapsed / estimated * 100).toInt().coerceIn(0, 99)
    }
    val index = job.phaseIndex
    val total = job.totalPhases
    if (index != null && total != null && total > 0) {
        return (index.toDouble() / total * 100).toInt().coerceIn(0, 99)
    }
    return null
}
