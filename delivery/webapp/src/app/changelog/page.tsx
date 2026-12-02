import { Changelog, changelogMetadata } from "@sow/changelog";
import { resolveUserLocale } from "@/lib/i18n/server";

export async function generateMetadata() {
  return changelogMetadata(await resolveUserLocale());
}

export default async function Page() {
  return <Changelog locale={await resolveUserLocale()} />;
}
