import type { TranslationKey } from "@/lib/i18n/messages";
import type { ResolvedGlueTake } from "./resolve";

export function glueTakeVersionLabel(
  t: (key: TranslationKey) => string,
  take: Pick<ResolvedGlueTake, "ordinal" | "beats">
): string {
  const version = t("glue.takes.option").replace("{ordinal}", String(take.ordinal));
  return take.beats == null
    ? version
    : `${version} · ${t("glue.beatsOption").replace("{beats}", String(take.beats))}`;
}
