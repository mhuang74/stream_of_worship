export function secondsPerBeat(tempoBpm?: number | null): number {
  return tempoBpm != null && Number.isFinite(tempoBpm) && tempoBpm > 0 ? 60 / tempoBpm : 1;
}

export function formatBeatCount(beats: number, locale: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(beats);
}
