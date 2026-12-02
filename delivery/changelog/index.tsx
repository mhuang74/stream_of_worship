import { Fragment } from "react";
import content from "./content.json";

type Locale = "en" | "zh-Hant";

const labels = {
  en: {
    title: "Changelog",
    description: "See what’s new in Stream of Worship and the song catalog.",
    latest: "What’s new",
    feature: "Features",
    fix: "Bug fixes",
    content: "Content updates",
  },
  "zh-Hant": {
    title: "更新紀錄",
    description: "查看 Stream of Worship 與曲庫的最新更新。",
    latest: "最新消息",
    feature: "新功能",
    fix: "問題修正",
    content: "內容更新",
  },
} as const;

const categories = ["feature", "fix", "content"] as const;
const months = [...new Set(content.entries.map(({ month }) => month))].sort().reverse();

export function changelogMetadata(locale: Locale) {
  const { title, description } = labels[locale];
  return { title, description };
}

function Summary({ text }: { text: string }) {
  return (
    <p className="mt-1 text-muted-foreground">
      {text.split(/(\*\*[^*]+\*\*)/).map((part, index) =>
        index % 2 ? <strong key={index}>{part.slice(2, -2)}</strong> : <Fragment key={index}>{part}</Fragment>,
      )}
    </p>
  );
}

export function Changelog({ locale }: { locale: Locale }) {
  const copy = labels[locale];
  const format = new Intl.DateTimeFormat(locale, { month: "long", year: "numeric", timeZone: "UTC" });

  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-10 sm:px-6">
      <h1 className="text-3xl font-bold tracking-tight sm:text-4xl">{copy.title}</h1>
      <p className="mt-3 text-muted-foreground">{copy.description}</p>
      {months.map((month) => (
        <section key={month} className="mt-8 border-t border-border pt-6">
          <h2 className="text-2xl font-semibold">
            <time dateTime={month}>{format.format(new Date(`${month}-01T00:00:00Z`))}</time>
          </h2>
          {categories.map((category) => {
            const entries = content.entries.filter((entry) =>
              entry.month === month && entry.category === category,
            );
            if (!entries.length) return null;

            return (
              <section key={category} className="mt-5">
                <h3 className="font-semibold text-primary">{copy[category]}</h3>
                <ul className="mt-3 space-y-4">
                  {entries.map((entry) => (
                    <li id={entry.id} key={entry.id} className="scroll-mt-28">
                      <h4 className="font-semibold">{entry[locale].title}</h4>
                      <Summary text={entry[locale].summary} />
                    </li>
                  ))}
                </ul>
              </section>
            );
          })}
        </section>
      ))}
    </div>
  );
}

export function ChangelogHighlight({ locale, href }: { locale: Locale; href: string }) {
  const entry = content.entries.find(({ id }) => id === content.highlightId);
  if (!entry) return null;

  return (
    <section className="rounded-xl border border-border bg-card px-4 py-4 sm:px-5">
      <h2 className="text-sm font-semibold text-primary">{labels[locale].latest}</h2>
      <a className="mt-1 inline-block font-semibold underline underline-offset-4" href={`${href}#${entry.id}`}>
        {entry[locale].title}
      </a>
      <Summary text={entry[locale].summary} />
    </section>
  );
}
