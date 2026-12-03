import { readFileSync, writeFileSync } from "node:fs";

export const contentPath = new URL("../content.json", import.meta.url);
export const reviewStatePath = new URL("../review-state.json", import.meta.url);
export const markdownPath = new URL("../../../CHANGELOG.md", import.meta.url);

export const categories = { feature: "Features", fix: "Bug fixes", content: "Content updates" };
const repository = "https://github.com/mhuang74/stream_of_worship";
const idPattern = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const shaPattern = /^[a-f0-9]{40}$/;
const sourcePattern = /^(?:pr:[1-9]\d*|commit:[a-f0-9]{40})$/;
const monthPattern = /^[2-9]\d{3}-(?:0[1-9]|1[0-2])$/;

export function assert(condition, message) {
  if (!condition) throw new Error(message);
}

export function readJson(path) {
  return JSON.parse(readFileSync(path, "utf8"));
}

export function writeJson(path, value) {
  writeFileSync(path, JSON.stringify(value, null, 2) + "\n");
}

export function validateState(state) {
  assert(shaPattern.test(state?.checkpoint), "Expected a full changelog checkpoint commit SHA");
  assert(
    Array.isArray(state.deferred) && state.deferred.every((id) => sourcePattern.test(id)) &&
      new Set(state.deferred).size === state.deferred.length,
    "Expected unique deferred PR or commit references",
  );
}

export function validateCopy(entry) {
  for (const locale of ["en", "zh-Hant"]) {
    for (const [field, max] of [["title", 120], ["summary", 900]]) {
      const value = entry?.[locale]?.[field];
      assert(
        typeof value === "string" && value.trim() && value.length <= max && !/[\n\r<>\[\]]/.test(value),
        `Invalid ${locale} ${field}: use a single line of customer-facing copy`,
      );
    }
  }
  assert(/\p{Script=Han}/u.test(entry["zh-Hant"].summary), "Expected a Traditional Chinese summary");
}

export function validateContent(content) {
  assert(Array.isArray(content?.entries), "Expected changelog entries");
  const ids = new Set();
  for (const entry of content.entries) {
    assert(idPattern.test(entry.id) && typeof entry.id === "string" && !ids.has(entry.id), `Invalid or duplicate entry ID: ${entry.id}`);
    ids.add(entry.id);
    assert(monthPattern.test(entry.month) && Object.hasOwn(categories, entry.category), `Invalid month or category: ${entry.id}`);
    validateCopy(entry);
    assert(
      Array.isArray(entry.sources) && entry.sources.length > 0 &&
        entry.sources.every((source) => sourcePattern.test(source)) &&
        new Set(entry.sources).size === entry.sources.length,
      `Invalid or duplicate sources: ${entry.id}`,
    );
  }
  assert(ids.has(content.highlightId), "Select a homepage highlight from the changelog entries");
}

export function sourceLink(source) {
  const [kind, id] = source.split(":");
  return kind === "pr" ? `[#${id}](${repository}/pull/${id})` : `[${id.slice(0, 7)}](${repository}/commit/${id})`;
}

export function renderMarkdown(content) {
  validateContent(content);
  const format = new Intl.DateTimeFormat("en", { month: "long", year: "numeric", timeZone: "UTC" });
  const months = [...new Set(content.entries.map(({ month }) => month))].sort().reverse();
  const lines = [
    "# Stream of Worship Webapp Changelog",
    "",
    "What's new in Stream of Worship and the song catalog, starting with the first webapp version in May 2026.",
  ];

  for (const month of months) {
    lines.push("", `## ${format.format(new Date(`${month}-01T00:00:00Z`))}`);
    for (const [category, label] of Object.entries(categories)) {
      const entries = content.entries.filter((entry) => entry.month === month && entry.category === category);
      if (!entries.length) continue;
      lines.push("", `### ${label}`, "");
      for (const { en, sources } of entries) {
        lines.push(`- **${en.title}.** ${en.summary} ${sources.map(sourceLink).join(" ")}`);
      }
    }
  }
  return lines.join("\n") + "\n";
}
