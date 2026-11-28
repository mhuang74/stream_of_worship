/** True when the user typed at least one non-blank line. */
export function hasCustomTitleCardText(lines: readonly string[]): boolean {
  return lines.some((line) => line.trim().length > 0)
}

/**
 * Canonical lines: CRLF dropped, each line trimmed, leading/trailing blanks
 * dropped, interior blanks kept because the card renders them as spacing.
 */
export function normalizeTitleCardLines(lines: readonly string[]): string[] {
  const cleaned = lines.map((line) => line.replace(/\r$/, "").trim())
  const first = cleaned.findIndex((line) => line.length > 0)
  if (first === -1) return []
  let last = cleaned.length - 1
  while (last > first && cleaned[last].length === 0) last -= 1
  return cleaned.slice(first, last + 1)
}
