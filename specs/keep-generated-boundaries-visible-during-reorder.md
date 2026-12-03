# Keep Generated Intro and Outro visible during reorder

## Confirmed behavior

On QA, both boundary rows disappear after a song reorder and return collapsed when the Generated Transition version list refreshes. A browser test with the reorder and version responses delayed independently reproduced both parts of the behavior. A fresh load of the saved order showed both rows.

The editor applies the new order optimistically. It hides each boundary row while the version response still identifies the previous first or last song. When the refreshed version data arrives, the boundary row mounts with its default collapsed state. [PR #389](https://github.com/mhuang74/stream_of_worship/pull/389) added the version refresh after reordering.

For the tested songset, reversing the order made the Outro compatible and restored the selected inter-song transition. Both Intro versions stayed stale because the first song's arrangement cuts changed after generation.

## Implementation

- Keep each eligible boundary row mounted under its stable songset-level Intro or Outro identity. Preserve its expanded or collapsed state when the adjacent song changes.
- While the reorder is saving or version data still refers to the previous boundary item, keep the row visible, show a refreshing status, and disable version actions. Resume normal controls only after the order has settled and the version data matches the current boundary item.
- If the version refresh fails, keep the row visible and offer **Retry**. Retry the version read for the saved order. If the reorder itself fails, restore the previous order and its matching controls.
- Use the existing arrangement eligibility and version compatibility checks. **Use** requires a compatible version, and whole-songset **Listen** includes only compatible selected versions.

## Verification

- Editor regression test that expands both rows, reverses the songs, and delays the reorder and version responses independently. Assert that both rows stay visible and expanded, version actions stay disabled while the data is pending, and the current versions and actions appear when matching data arrives. Covered by `SongsetEditorClient.test.tsx` → "keeps both boundary rows expanded and disabled while the reorder and versions settle".
- Failed version refresh with a successful retry, and a failed reorder that restores the previous order and controls. Covered by the same file → "retries a failed version refresh without repeating the reorder" and "restores the previous order and controls when the reorder fails".
- Drag reorder in the QA Songset Editor at a mobile viewport (390×844), with the version read delayed 3 s. Both rows stayed visible and expanded, showed the refreshing status, and disabled Listen, Use, and Delete until the matching payload arrived; after it arrived the statuses cleared and the controls re-enabled without a remount. Only the boundary whose edge item actually changed shows the status — reversing a two-song songset flags both, dragging the first song of a three-song songset flags only the Intro.

### Browser QA gaps

- The failed-refresh **Retry** control was not reproduced live: the app's service worker answers `/api/songsets/:id/glue-slots` past request interception, so a scripted 503 never reaches the hook and the row never enters the failed state. Retry is covered by the regression test only (version read call 2 fails, Retry issues call 3, and the reorder endpoint stays at one call).
- Whole-songset **Listen** prepares glue per item window, so a boundary take's `/api/glues/<takeId>/audio` request appears when playback reaches that window. The Intro row's in-use take was observed requested (`53e8fb4a…` matched that songset's Intro target `inUseTakeId`); the Outro take's request needs playback to reach the last item and was not captured.
- **Use** was exercised live: selecting the unpicked Outro version flipped `inUseTakeId` and the row's in-use badge, and the original selection was restored afterwards.
- Compatibility filtering for playback is the resolver's existing rule, not a new check: `effectiveGlueOutgoing` in `src/lib/arrangements.ts` keeps a take only when the server resolved it as an effective ready take, so stale, disabled, or unavailable versions never reach the audition timeline or the render.
