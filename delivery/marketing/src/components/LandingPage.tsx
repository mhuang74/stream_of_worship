import Link from "next/link";
import { ChangelogHighlight } from "@sow/changelog";
import { t, type Locale } from "@/messages";
import { APP_URL } from "@/lib/urls";
import { SiteHeader } from "@/components/SiteHeader";
import { SiteFooter } from "@/components/SiteFooter";
import { SongsetSignupForm } from "@/components/SongsetSignupForm";
import { ArrangementDemo } from "@/components/ArrangementDemo";
import { MarketingDemoVideo } from "@/components/MarketingDemoVideo";
import { ArrowUpRight, FileMusic, Video, Cast } from "lucide-react";

const ARRANGED_SONGSET_URL = "https://app.streamofworship.com/share/SSxJTYf37X-eEgNZ-CoTPrz7";

const FEATURES = [
  { icon: FileMusic, titleKey: "home.signedOut.feature.build", descKey: "home.signedOut.feature.buildDesc" },
  { icon: Video, titleKey: "home.signedOut.feature.render", descKey: "home.signedOut.feature.renderDesc" },
  { icon: Cast, titleKey: "home.signedOut.feature.cast", descKey: "home.signedOut.feature.castDesc" },
] as const;

const STEPS = [
  { titleKey: "home.signedOut.step1", descKey: "home.signedOut.step1Desc" },
  { titleKey: "home.signedOut.step2", descKey: "home.signedOut.step2Desc" },
  { titleKey: "home.signedOut.step3", descKey: "home.signedOut.step3Desc" },
  { titleKey: "home.signedOut.step4", descKey: "home.signedOut.step4Desc" },
] as const;

export function LandingPage({ locale }: { locale: Locale }) {
  return (
    <div className="flex flex-col min-h-[60vh]">
      <SiteHeader locale={locale} path="/" />

      {/* Hero */}
      <section className="gradient-hero border-b border-border">
        <div className="mx-auto max-w-6xl px-4 py-12 md:py-20 grid lg:grid-cols-2 gap-10 items-center">
          <div className="space-y-6">
            <span className="inline-flex items-center gap-1.5 rounded-full border border-border bg-background/80 px-3 py-1 text-xs font-medium text-muted-foreground">
              <span className="text-base leading-none">✦</span> {t(locale, "home.signedOut.heroTag")}
            </span>
            <h1 className="text-4xl md:text-5xl font-bold tracking-tight leading-tight">
              {t(locale, "home.signedOut.heroTitleLead")}
              <br />
              <span className="gradient-text">
                {t(locale, "home.signedOut.heroTitleAccent")}
              </span>
            </h1>
            <p className="text-muted-foreground text-lg max-w-md">
              {t(locale, "home.signedOut.heroDescription")}
            </p>
            <div className="max-w-md">
              <SongsetSignupForm locale={locale} />
              <p className="mt-3 px-1 text-xs text-muted-foreground">
                {t(locale, "home.signedOut.ctaFooter")}
                {" · "}
                <Link
                  href={`${APP_URL}/register`}
                  className="font-medium text-foreground underline-offset-4 hover:underline"
                >
                  {t(locale, "home.signedOut.ctaAccountLink")}
                </Link>
              </p>
            </div>
          </div>

          <ArrangementDemo locale={locale} />
        </div>
      </section>

      <section id="arrangement-editor" className="border-b border-border">
        <div className="mx-auto grid max-w-6xl gap-6 px-4 py-12 md:grid-cols-2 md:items-center md:gap-10 md:py-16">
          <div className="space-y-3">
            <h2 className="text-3xl font-bold">{t(locale, "home.arrangement.title")}</h2>
            <p className="max-w-lg text-muted-foreground">
              {t(locale, "home.arrangement.description")}
            </p>
            <div className="space-y-1">
              <h3 className="font-semibold">{t(locale, "home.arrangement.transitionsTitle")}</h3>
              <p className="max-w-lg text-muted-foreground">
                {t(locale, "home.arrangement.transitionsDescription")}
              </p>
            </div>
          </div>
          <div className="rounded-xl border border-border bg-muted/50 p-5">
            <a
              href={ARRANGED_SONGSET_URL}
              className="inline-flex items-center gap-2 font-semibold underline underline-offset-4"
            >
              {t(locale, "home.arrangement.sample")}
              <ArrowUpRight aria-hidden="true" className="size-4 shrink-0" />
            </a>
            <p className="mt-2 text-sm text-muted-foreground">
              {t(locale, "home.arrangement.sampleDescription")}
            </p>
          </div>
        </div>
      </section>

      {/* Features */}
      <section id="features" className="mx-auto max-w-6xl px-4 py-16">
        <div className="text-center mb-10">
          <h2 className="text-3xl font-bold">{t(locale, "home.signedOut.featuresTitle")}</h2>
          <p className="text-muted-foreground mt-2 max-w-2xl mx-auto">
            {t(locale, "home.signedOut.featuresDescription")}
          </p>
        </div>
        <div className="grid md:grid-cols-3 gap-6">
          {FEATURES.map((feature) => {
            const Icon = feature.icon;
            return (
              <div key={feature.titleKey} className="rounded-xl border border-border bg-card p-6 transition-shadow hover:shadow-md">
                <div className="size-10 rounded-lg bg-muted flex items-center justify-center mb-4">
                  <Icon className="size-5 text-muted-foreground" />
                </div>
                <h3 className="font-semibold mb-2">{t(locale, feature.titleKey)}</h3>
                <p className="text-sm text-muted-foreground">{t(locale, feature.descKey)}</p>
              </div>
            );
          })}
        </div>
      </section>

      {/* Demo video */}
      <section id="demo" className="mx-auto max-w-6xl px-4 py-16">
        <div className="text-center mb-10">
          <h2 className="text-3xl font-bold">{t(locale, "home.signedOut.demoTitle")}</h2>
          <p className="text-muted-foreground mt-2 max-w-2xl mx-auto">
            {t(locale, "home.signedOut.demoDescription")}
          </p>
        </div>
        <div className="mx-auto max-w-3xl">
          <MarketingDemoVideo locale={locale} />
          <p className="mt-6 text-center">
            <Link
              href={`${APP_URL}/register`}
              className="inline-flex min-h-11 items-center gap-2 font-semibold underline underline-offset-4"
            >
              {t(locale, "home.signedOut.demoRegister")}
              <ArrowUpRight aria-hidden="true" className="size-4 shrink-0" />
            </Link>
          </p>
        </div>
      </section>

      {/* How it works */}
      <section id="how-it-works" className="bg-muted/50 border-y border-border">
        <div className="mx-auto max-w-6xl px-4 py-16">
          <h2 className="text-3xl font-bold text-center mb-10">
            {t(locale, "home.signedOut.howItWorksTitle")}
          </h2>
          <div className="grid md:grid-cols-4 gap-6">
            {STEPS.map((step, index) => (
              <div key={step.titleKey} className="text-center">
                <div className="mx-auto size-10 rounded-full bg-primary text-primary-foreground font-semibold flex items-center justify-center mb-3">
                  {index + 1}
                </div>
                <h3 className="font-semibold mb-1">{t(locale, step.titleKey)}</h3>
                <p className="text-sm text-muted-foreground">{t(locale, step.descKey)}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <div className="mx-auto w-full max-w-3xl px-4 pt-10">
        <ChangelogHighlight locale={locale} href={locale === "en" ? "/changelog" : "/zh-Hant/changelog"} />
      </div>

      {/* Bottom CTA */}
      <section className="mx-auto w-full max-w-6xl px-4 py-16 text-center">
        <h2 className="text-3xl font-bold mb-2">{t(locale, "home.signedOut.ctaBottomTitle")}</h2>
        <p className="text-muted-foreground mb-8 max-w-xl mx-auto">
          {t(locale, "home.signedOut.ctaBottomDesc")}
        </p>
        <div className="mx-auto max-w-md">
          <SongsetSignupForm locale={locale} />
          <p className="mt-3 px-1 text-xs text-muted-foreground">
            {t(locale, "home.signedOut.ctaFooter")}
            {" · "}
            <Link
              href={`${APP_URL}/register`}
              className="font-medium text-foreground underline-offset-4 hover:underline"
            >
              {t(locale, "home.signedOut.ctaAccountLink")}
            </Link>
          </p>
        </div>
      </section>

      <SiteFooter locale={locale} />
    </div>
  );
}
