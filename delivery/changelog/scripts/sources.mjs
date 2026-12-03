import { execFileSync } from "node:child_process";
import { assert } from "./content.mjs";

const productPath = /^(?:delivery\/(?:webapp|render-worker|simdps-worker)\/|ops\/(?:admin-cli|analysis-service)\/|(?:docs\/)?reports\/)/;
const git = (...args) => execFileSync("git", args, { encoding: "utf8", maxBuffer: 32 * 1024 * 1024 }).trim();
const gh = (path) => JSON.parse(execFileSync("gh", ["api", "--paginate", "--slurp", path], {
  encoding: "utf8",
  maxBuffer: 16 * 1024 * 1024,
})).flat();

const monthFormat = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Taipei", year: "numeric", month: "2-digit",
});

export function taipeiMonth(date) {
  const parts = new Map(monthFormat.formatToParts(new Date(date)).map(({ type, value }) => [type, value]));
  return `${parts.get("year")}-${parts.get("month")}`;
}

function commitInfo(sha) {
  const [date, title, body, ...trailers] = git("show", "-s", "--format=%cI%x00%s%x00%b%x00%(trailers:key=Changelog,valueonly)", sha).split("\0");
  const files = git("diff", "--name-only", "-z", `${sha}^1`, sha).split("\0").filter(Boolean);
  return {
    id: `commit:${sha}`, sha, month: taipeiMonth(date), title, body, files,
    flags: trailers.join("\n").split(/\s+/).map((flag) => flag.toLowerCase())
      .filter((flag) => flag === "include" || flag === "skip"),
  };
}

function prInfo(pr) {
  return {
    id: `pr:${pr.number}`, sha: pr.merge_commit_sha, month: taipeiMonth(pr.merged_at),
    title: pr.title, body: pr.body ?? "",
    flags: pr.labels.map(({ name }) => name.toLowerCase()).filter((name) => name.startsWith("changelog:"))
      .map((name) => name.slice("changelog:".length)),
  };
}

export function groupSources(commits, associatedPrs) {
  const shas = new Set(commits.map(({ sha }) => sha));
  const sources = new Map();
  for (const commit of commits) {
    const pr = associatedPrs.get(commit.sha)?.find((item) =>
      item.base.ref === "main" && item.merged_at && shas.has(item.merge_commit_sha),
    );
    const info = pr ? prInfo(pr) : commit;
    const group = sources.get(info.id) ?? { ...info, files: [], flags: [] };
    group.files.push(...commit.files);
    group.flags.push(...info.flags, ...commit.flags);
    sources.set(info.id, group);
  }
  return [...sources.values()];
}

export function eligible(source, published, deferred) {
  return !published.has(source.id) && !source.flags.includes("skip") && (
    source.flags.includes("include") || deferred.has(source.id) || source.files.some((path) => productPath.test(path))
  );
}

export function collectSources(checkpoint, tip, deferred, repository) {
  const commits = git("log", "--first-parent", "--format=%H", tip).split("\n");
  const offset = commits.indexOf(checkpoint);
  assert(offset >= 0, "Changelog checkpoint is not on main's first-parent history");
  const range = commits.slice(0, offset).map(commitInfo);
  const associated = new Map();
  for (const commit of range) {
    associated.set(commit.sha, gh(`repos/${repository}/commits/${commit.sha}/pulls?per_page=100`));
  }

  const sources = groupSources(range, associated);
  const current = new Set(sources.map(({ id }) => id));
  for (const id of deferred) {
    if (current.has(id)) continue;
    const [kind, ref] = id.split(":");
    if (kind === "pr") {
      const [pr] = gh(`repos/${repository}/pulls/${ref}`);
      assert(pr.base.ref === "main" && pr.merged_at && commits.includes(pr.merge_commit_sha), `Deferred PR is not merged into main: ${id}`);
      sources.push({ ...prInfo(pr), files: commitInfo(pr.merge_commit_sha).files });
    } else {
      assert(commits.includes(ref), `Deferred commit is not on main: ${id}`);
      sources.push(commitInfo(ref));
    }
  }
  return sources;
}

export function modelInput(source) {
  const files = [...new Set(source.files)];
  const report = files.find((path) => /^(?:docs\/)?reports\/.*\.md$/.test(path));
  const addedReport = report && git("diff", "--diff-filter=AMR", "--no-ext-diff", "--unified=0", `${source.sha}^1`, source.sha, "--", report)
    .split("\n").filter((line) => /^\+(?!\+\+)/.test(line)).map((line) => line.slice(1)).join("\n");
  return {
    id: source.id,
    month: source.month,
    include: source.flags.includes("include"),
    title: source.title.slice(0, 300),
    description: source.body.slice(0, 2600),
    files: files.slice(0, 40),
    report: addedReport ? addedReport.slice(0, 2200) : undefined,
  };
}
