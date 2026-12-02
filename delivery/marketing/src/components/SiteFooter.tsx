import Link from "next/link";
import { t, type Locale } from "@/messages";

export function SiteFooter({ locale }: { locale: Locale }) {
  return (
    <footer className="border-t border-border">
      <div className="mx-auto max-w-6xl px-4 py-6 flex flex-wrap items-center justify-between gap-3 text-sm text-muted-foreground">
        <span>{t(locale, "brand.name")}</span>
        <Link href={locale === "en" ? "/changelog" : "/zh-Hant/changelog"} className="hover:underline">
          {t(locale, "nav.changelog")}
        </Link>
        <span>© {new Date().getFullYear()}</span>
      </div>
    </footer>
  );
}
