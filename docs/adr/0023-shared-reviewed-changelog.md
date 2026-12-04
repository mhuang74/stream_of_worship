# Publish one reviewed changelog across both sites

Stream of Worship publishes the same bilingual Changelog Entries in the webapp and on the static marketing site. A review PR is the publication boundary because code on main, feature availability, and catalog availability can differ. The approved entries live in a shared workspace package and generate the repository’s English changelog, so both sites can build the archive and the selected homepage highlight from the same revision.

The webapp uses the saved Locale for this editorial copy, as it does for UI text in ADR 0004. Catalog titles and lyrics retain their original wording.

## Status

Accepted.

## Context

The webapp and the marketing site need the same bilingual release notes: features, fixes, and catalog changes that users can actually see. Writing them twice guarantees drift, and the two sites deploy independently besides.

A merged feature is not the same event as a shipped feature. Code can land on `main` behind a flag, and catalog availability is a data operation that happens on its own schedule. A changelog driven by merges would announce work users cannot use yet, and one scraped from git history would read like a commit log rather than a product update.

## Decision

- One shared workspace package, `@sow/changelog`, holds both the published copy and the components that render it.
- `content.json` is canonical: entry IDs, availability months, categories, source references, and `highlightId`.
- A scheduled GitHub Actions workflow drafts entries from merged work and opens a pull request; nothing publishes until a human reviews that PR.
- `review-state.json` records the checkpoint (the last `main` commit considered) and any deferred sources, so drafting is idempotent and re-runnable.
- Both sites build the archive and the highlight from the same package revision, so they cannot disagree about published entries.
- `CHANGELOG.md` is generated from `content.json` rather than maintained by hand.

## Consequences

- A merged feature stays out of the changelog until its review PR merges; reviewers must confirm production availability and pick the availability month.
- Changelog-only changes redeploy both sites: the webapp through its deploy hook in `.github/workflows/deploy.yml`, the marketing site through Vercel Git integration and its `@sow/changelog` workspace dependency.
- Reviewers carry a small editorial contract: stable entry IDs, a correct availability month, and exactly one existing highlight.
- Regenerating `CHANGELOG.md` is a repository step with a CI check (`node delivery/changelog/scripts/markdown.mjs --check`), so hand edits to the generated file fail the build.
