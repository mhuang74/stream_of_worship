import { readFileSync, writeFileSync } from "node:fs";
import {
  assert, contentPath, markdownPath, readJson, renderMarkdown, reviewStatePath, validateState,
} from "./content.mjs";

const state = readJson(reviewStatePath);
validateState(state);
const content = readJson(contentPath);
const markdown = renderMarkdown(content);
const publishedSources = new Set(content.entries.flatMap(({ sources }) => sources));
assert(state.deferred.every((source) => !publishedSources.has(source)), "Remove published sources from the deferred list");

if (process.argv.includes("--check")) {
  assert(readFileSync(markdownPath, "utf8") === markdown, "Run pnpm --filter @sow/changelog generate to update CHANGELOG.md");
} else {
  writeFileSync(markdownPath, markdown);
}
