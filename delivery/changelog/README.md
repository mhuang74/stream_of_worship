# Publishing changelog updates

The draft workflow runs Monday at 09:17 Taipei time. Use **Actions → Draft changelog → Run workflow** on `main` for an extra run. The dry-run option (the manual default) reports candidate and entry counts and validates the generated content before any branch is pushed; it writes no files and opens no PR. An open draft stays available for editing until it is merged or closed.

The full architecture — eligibility rules, model call, validation limits, and published surfaces — is in [DEVELOPER.md § Product Changelog](../../DEVELOPER.md#product-changelog).

## How it works

- `review-state.json` records a `checkpoint` commit; only `main` first-parent commits after it are considered.
- Each merged PR (or bare commit) becomes a source, with product-path changes, labels, and `Changelog:` trailers deciding eligibility. Skip beats include.
- Eligible sources go to the model in batches of 24, and the draft is validated before anything is written.
- A draft PR on `automation/changelog/<run-id>-<attempt>` proposes changes to `content.json`, `review-state.json`, and the generated `CHANGELOG.md`.
- Merging the review PR is the only publication path: it advances the checkpoint, and both sites pick up the same `content.json`.

## Files

| File | Role |
|---|---|
| `content.json` | Canonical published entries, IDs, months, categories, source references, and `highlightId`. |
| `review-state.json` | `checkpoint` (last considered main commit) and `deferred` source IDs. |
| `index.tsx` | `Changelog` and `ChangelogHighlight` components imported by both sites. |
| `scripts/` | `sources.mjs`, `draft.mjs`, `content.mjs`, `markdown.mjs`, and tests. |
| `CHANGELOG.md` | Generated English archive at the repository root. |

## One-time setup

1. Register a private GitHub App and install it on this repository only. Give it **Contents: Read and write** and **Pull requests: Read and write** repository permissions. Disable webhooks for the app. Set the `SOW_CHANGELOG_APP_ID` Actions variable and the `SOW_CHANGELOG_APP_PRIVATE_KEY` Actions secret.
2. Set the `SOW_CHANGELOG_LLM_BASE_URL` and `SOW_CHANGELOG_LLM_MODEL` Actions variables, and put a dedicated provider key in the `SOW_CHANGELOG_LLM_API_KEY` Actions secret. Use the HTTPS OpenAI-compatible API base URL, including any version path. The chosen model must support Chat Completions JSON object mode. `SOW_CHANGELOG_LLM_MODEL` may carry a reasoning suffix such as `model:low` (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, or `max`).
3. Create the `changelog:include` and `changelog:skip` repository labels. On direct commits, use an optional `Changelog: include` or `Changelog: skip` trailer. Skip takes precedence if both signals are present.
4. In Vercel, enable **Include source files outside of the Root Directory in the Build Step** for both projects so they can read `delivery/changelog/`, and confirm the marketing project's Git deployment is enabled on `main`. The webapp uses its existing migration and `VERCEL_DEPLOY_HOOK_URL` path. Because `@sow/changelog` is a `workspace:*` dependency, Vercel's monorepo dependency detection redeploys both sites on changelog-only commits when **Skip deployment** is enabled.
5. After the workflow is on `main`, run it manually in dry-run mode. With eligible source changes, this exercises model access. Turn off dry-run to open the first review PR.

Production may update at different times because each project builds independently.

## Review a draft

1. Check the cited changes and verify they are live for the audience described. Adjust the month to when users got the change and review the Traditional Chinese copy against the app's labels. Draft PRs are visible in the public repository.
2. Edit `content.json`, keeping entry IDs stable — a published ID never changes — and set `highlightId` to an entry that exists in the file. To defer a change, remove its draft entry and add its source reference (`pr:<n>` or `commit:<sha>`) to `review-state.json` under `deferred`. A future draft can consider that source again even after the checkpoint advances; a deferred source must be merged into `main` to be re-fetched.
3. Run `pnpm --filter @sow/changelog generate` and commit the regenerated `CHANGELOG.md` with your changes.
4. If the draft contains no usable entries, close it. The checkpoint does not advance, so the next run starts from the same place.
5. Mark the PR ready and merge once CI passes.
6. After both deployments complete, check the [public changelog](https://streamofworship.com/changelog), its [Traditional Chinese page](https://streamofworship.com/zh-Hant/changelog), and the [webapp changelog](https://app.streamofworship.com/changelog). Check the highlight link on both homepages.

If a push succeeded before PR creation failed, the rerun uses a fresh draft branch, and the unused branch can be deleted.

## Local checks

```bash
pnpm --filter @sow/changelog check     # verify CHANGELOG.md matches content.json
pnpm --filter @sow/changelog test      # run the changelog script tests
pnpm --filter @sow/changelog generate  # regenerate CHANGELOG.md from content.json
```

## Troubleshooting

| Symptom | Cause & fix |
|---|---|
| Model request fails | Check `SOW_CHANGELOG_LLM_BASE_URL`, `SOW_CHANGELOG_LLM_MODEL`, and `SOW_CHANGELOG_LLM_API_KEY`. The base URL must be HTTPS and include any version path, the model must support JSON object mode, and a request that takes longer than 120 seconds fails. |
| `Changelog checkpoint is not on main's first-parent history` | `review-state.json.checkpoint` is stale or points at a non-`main` commit. Set it to the last merged checkpoint. |
| `Deferred PR is not merged into main` / `Deferred commit is not on main` | A `deferred` source is no longer reachable from `main`. Merge it or remove it from the array. |
| Workflow exits immediately | An open `automation/changelog/*` PR exists. Close or merge it before the next run. |
| CI says to regenerate `CHANGELOG.md` | Run `pnpm --filter @sow/changelog generate` and commit the result. |
| One site updated before the other | Expected. The webapp deploy hook and the marketing Vercel deployment finish independently. |
