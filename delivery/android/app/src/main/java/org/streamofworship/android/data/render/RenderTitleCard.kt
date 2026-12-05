package org.streamofworship.android.data.render

/**
 * Canonical title-card lines: each line trimmed, leading/trailing blanks dropped,
 * interior blanks kept (they add space), matching the webapp's normalizeTitleCardLines.
 */
internal fun normalizeTitleCardLines(lines: List<String>): List<String> {
    val cleaned = lines.map { it.trim() }
    val first = cleaned.indexOfFirst { it.isNotEmpty() }
    if (first == -1) return emptyList()
    var last = cleaned.lastIndex
    while (last > first && cleaned[last].isEmpty()) last -= 1
    return cleaned.subList(first, last + 1).toList()
}
