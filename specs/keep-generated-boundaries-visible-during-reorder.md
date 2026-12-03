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

- Add an editor regression test that expands both rows, reverses the songs, and delays the reorder and version responses independently. Assert that both rows stay visible and expanded, version actions stay disabled while the data is pending, and the current versions and actions appear when matching data arrives.
- Exercise a failed version refresh and a successful retry. Confirm the rows remain visible and the retry does not repeat the reorder. Exercise a failed reorder and confirm the previous order and controls return.
- Retest drag reorder in the QA Songset Editor at a mobile viewport. Verify that compatible versions offer **Use** and that selected compatible audio appears in whole-songset **Listen**.
