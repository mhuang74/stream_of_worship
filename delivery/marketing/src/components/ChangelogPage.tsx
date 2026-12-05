import { Changelog, changelogMetadata } from "@sow/changelog";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import { SITE_URL } from "@/lib/urls";
import type { Locale } from "@/messages";

export function marketingChangelogMetadata(locale: Locale) {
  const languages = { en: `${SITE_URL}/changelog`, "zh-Hant": `${SITE_URL}/zh-Hant/changelog` };
  return {
    ...changelogMetadata(locale),
    alternates: { canonical: languages[locale], languages },
  };
}

export function ChangelogPage({ locale }: { locale: Locale }) {
  return (
    <>
      <SiteHeader locale={locale} path="/changelog" />
      <main>
        <Changelog locale={locale} />
      </main>
      <SiteFooter locale={locale} />
    </>
  );
}
