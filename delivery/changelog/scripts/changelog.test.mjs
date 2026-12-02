import assert from "node:assert/strict";
import test from "node:test";
import { contentPath, readJson, renderMarkdown, reviewStatePath, validateState } from "./content.mjs";
import { composeDraft, modelParameters, parseDraft } from "./draft.mjs";
import { eligible, groupSources, taipeiMonth } from "./sources.mjs";

const source = {
  id: "pr:999999501",
  month: "2027-01",
  flags: ["include"],
  files: ["docs/adr/example.md"],
  include: true,
};
const entry = {
  category: "fix",
  en: { title: "More reliable playback", summary: "Playback resumes after a short interruption." },
  "zh-Hant": { title: "播放更穩定", summary: "短暫中斷後，播放會自動繼續。" },
  sources: [source.id],
};

test("groups rebased PR commits without losing neighboring direct commits", () => {
  const commits = [
    { sha: "a", id: "commit:a", files: ["delivery/webapp/a"], flags: [] },
    { sha: "b", id: "commit:b", files: ["delivery/render-worker/b"], flags: ["include"] },
    { sha: "c", id: "commit:c", files: ["reports/c.md"], flags: [] },
  ];
  const metadata = [{
    number: 501, base: { ref: "main" }, merge_commit_sha: "a", merged_at: "2026-12-31T16:01:00Z",
    labels: [{ name: "changelog:skip" }],
  }];
  const [pr, direct] = groupSources(commits, new Map([["a", metadata], ["b", metadata]]));
  assert.equal(pr.id, "pr:501");
  assert.equal(pr.month, "2027-01");
  assert.deepEqual(pr.files, ["delivery/webapp/a", "delivery/render-worker/b"]);
  assert.equal(direct.id, "commit:c");
  assert.equal(eligible(pr, new Set(), new Set()), false);
  assert.equal(eligible(direct, new Set(), new Set()), true);
  assert.equal(taipeiMonth("2026-12-31T15:59:59Z"), "2026-12");
});

test("applies include, skip, previously published and deferred source rules", () => {
  assert.equal(eligible(source, new Set(), new Set()), true);
  assert.equal(eligible(source, new Set([source.id]), new Set()), false);
  const unmarked = { ...source, flags: [] };
  assert.equal(eligible(unmarked, new Set(), new Set()), false);
  assert.equal(eligible(unmarked, new Set(), new Set([source.id])), true);
  assert.equal(eligible({ ...source, flags: ["include", "skip"] }, new Set(), new Set([source.id])), false);
});

test("rejects invalid model output and permits a genuine no-op", () => {
  const empty = '{"entries":[]}';
  assert.deepEqual(parseDraft(empty, [{ ...source, include: false }]), []);
  assert.throws(() => parseDraft(empty, [source]), /omitted/);
  assert.throws(() => parseDraft(JSON.stringify({ entries: [{ ...entry, sources: ["pr:999"] }] }), [source]), /unknown/);
  assert.throws(() => parseDraft(JSON.stringify({ entries: [{ ...entry, "zh-Hant": undefined }] }), [source]), /invalid zh-Hant/i);
  assert.throws(() => parseDraft(JSON.stringify({ entries: [entry, entry] }), [source]), /repeated/);
});

test("uses one approved archive and keeps deferred sources for later drafts", () => {
  const content = readJson(contentPath);
  assert.ok(content.entries.length >= 31);
  const state = readJson(reviewStatePath);
  validateState(state);
  const reviewed = { ...state, deferred: [source.id, "pr:502"] };
  const tip = "a".repeat(40);
  assert.equal(composeDraft(content, reviewed, tip, [], [source]), null);
  assert.equal(reviewed.checkpoint, state.checkpoint);
  const draft = composeDraft(content, reviewed, tip, parseDraft(JSON.stringify({ entries: [entry] }), [source]), [source]);
  assert.deepEqual(draft.state, { checkpoint: tip, deferred: ["pr:502"] });
  assert.equal(draft.content.highlightId, "change-pr-999999501");
  assert.match(renderMarkdown(draft.content), /## January 2027/);
});

test("matches the SOW model reasoning suffix convention", () => {
  assert.deepEqual(modelParameters("example:low"), { model: "example", reasoning_effort: "low" });
  assert.deepEqual(modelParameters("example:free"), { model: "example:free" });
});
