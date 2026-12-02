# Publishing changelog updates

The draft workflow runs Monday at 09:17 Taipei time. Use **Actions → Draft changelog → Run workflow** on `main` for an extra run. The dry-run option reports candidate and entry counts and validates the generated content before any branch is pushed. An open draft stays available for editing until it is merged or closed.

## One-time setup

1. Register a private GitHub App and install it on this repository only. Give it **Contents: Read and write** and **Pull requests: Read and write** repository permissions. Disable webhooks for the app. Set the `SOW_CHANGELOG_APP_ID` Actions variable and the `SOW_CHANGELOG_APP_PRIVATE_KEY` Actions secret.
2. Set the `SOW_CHANGELOG_LLM_BASE_URL` and `SOW_CHANGELOG_LLM_MODEL` Actions variables, and put a dedicated provider key in the `SOW_CHANGELOG_LLM_API_KEY` Actions secret. Use the HTTPS OpenAI-compatible API base URL, including any version path. The chosen model must support Chat Completions JSON object mode.
3. Create the `changelog:include` and `changelog:skip` repository labels. On direct commits, use an optional `Changelog: include` or `Changelog: skip` trailer. Skip takes precedence if both signals are present.
4. Verify that both Vercel projects include source files outside their root directory and the marketing project's Git deployment is enabled on `main`. The webapp uses its existing migration and deployment hook. Production may update at different times because each project builds independently.
5. After the workflow is on `main`, run it in dry-run mode. With eligible source changes, this exercises model access. Turn off dry-run to open a review PR for the next real release.

## Review a draft

1. Check the cited changes and verify they are live for the audience described. Adjust the month to when users got the change and review the Traditional Chinese copy against the app’s labels. Draft PRs are visible in the public repository.
2. Edit `content.json`, keeping IDs stable. Set `highlightId` to the entry you want featured on both homepages. To defer a change, remove its draft entry and add its source reference to `review-state.json` under `deferred`. A future draft can consider that source again even after the checkpoint advances.
3. Run `pnpm --filter @sow/changelog generate` and commit the generated `CHANGELOG.md` with your changes. If the draft contains no usable entries, close it. The next run starts from the last merged checkpoint.
4. Mark the PR ready and merge once CI passes. After both deployments complete, check the [public changelog](https://streamofworship.com/changelog), its [Traditional Chinese page](https://streamofworship.com/zh-Hant/changelog), and the [webapp changelog](https://app.streamofworship.com/changelog). Check the highlight link on both homepages.

If drafting fails, check the Actions log and rerun the job after correcting the reported problem. If a push succeeded before PR creation failed, the rerun uses a fresh draft branch, and the unused branch can be deleted.
