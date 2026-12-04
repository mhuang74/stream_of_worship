# Stream of Worship Android — Features and Capabilities

Native Android client for the Stream of Worship delivery workflows, describing app version `0.2.0`.
It talks only to the webapp JSON APIs (Better Auth session cookie plus `/api/...` endpoints) and never
connects to PostgreSQL, Cloudflare R2, or AWS SQS directly.

Platform: minSdk 26 (Android 8.0), target/compile SDK 35, Kotlin + Jetpack Compose, Material 3.

Setup, build, networking, and troubleshooting live in [README.md](README.md).

## Screens and navigation

| Screen | Route | Entry point |
| --- | --- | --- |
| Login | `login` | Registered route; day-to-day sign-in is rendered by the auth gate before the nav graph exists, so it is not a user-reachable destination. |
| Songsets | `songsets` | Bottom bar; start destination for a signed-in user. |
| Songset detail | `songsets/{songsetId}` | Tapping a songset row in the list. |
| Render | `songsets/{songsetId}/render` | The `Render` button on songset detail. |
| Player | `player/{jobId}/{artifact}` | `Play` on a completed render, or `Review` in the previous-render confirmation. |
| Share | `share/{token}` | `Download` on a completed render. |
| Settings | `settings` | Bottom bar. |
| Worship | `worship` | Bottom bar. |

The bottom bar has three destinations: Songsets, Worship, and Settings. `Worship` renders full-screen
while its controller is open, hiding the bottom bar. A signed-in user starts on `songsets`; an Offline
session starts directly on the Worship screen with the nav graph replaced entirely.

## Accounts and sessions

- **Sign in** with email and password against Better Auth.
- **Create account** with name, email, password, and password confirmation. Local validation:
  email must match `^[^\s@]+@[^\s@]+\.[^\s@]+$`, password at least 8 characters, confirmation must
  match, and name must not be blank.
- **Session restore** on launch.
- **Sign out** clears the stored session.

The session cookie is persisted through `EncryptedSharedPreferences` (AES256_GCM master key) with a
plain-preference fallback when the encrypted store cannot be created. Any 401 on a protected request
clears the cookies and returns the user to sign-in — the `core/network/SowApiClient.kt` interceptor
calls `AuthController.onSessionExpired`.

**Offline session.** The signed-in account id is stored per server origin
(`AndroidOfflineAccountStore`, keyed by a SHA-256 of the origin). When the network is down and a stored
account exists, the app enters `AuthState.Offline` and shows the Worship screen's offline copy list with
`Reconnect` and `Sign out`.

UI language is English only.

## Songsets

**List** — paginated 20 per page with `Load more`, pull-to-refresh, and a `Refresh` action. Create
(name + description; a blank name is rejected), duplicate (named `Copy of <name>`), and delete
(optimistic, rolled back on failure). The render-state chip maps `unrendered → Not rendered`,
`rendering → Rendering`, `failed → Failed` (showing the server error message), `stale → Stale`, and
`fresh → Fresh`.

**Detail** — edit and save the description, reorder items with up/down, remove an item, and add songs
from the catalog. Client-side mirrors of server limits: 5 songs per songset and a 25-minute total
duration ("Duration exceeds 25 minutes."). Each row shows the song title, effective musical key
(falling back to the analysis key), BPM, and album/duration metadata.

**Song picker** — browse the catalog, full-text search across title/album/composer/lyrics, and
semantic search via the `Describe` action (`POST /api/songs/search/semantic`). Only recordings with
visibility `published` or `review` are listed or added; a song with no visible recording cannot be
added, and the picker shows "Songset is full." at 5 songs.

**Per-item transition editor** with client validation — gap beats (must be a number), crossfade toggle
plus duration (must be a number ≥ 0), key shift (−12…+12 semitones), tempo ratio (> 0). Every edit
marks the songset Stale optimistically and rolls back on server failure.

Arrangement editing, lyric review, Glue/Generated Transitions, and lyric feedback are web-only and are
not present in the app.

## Render

Form contents with exact option values:

- **Outputs** — audio MP3 toggle and video MP4 toggle; at least one is required.
- **Template** — `Midnight`, `Sanctuary`, `Still Waters`, `Daylight`.
- **Resolution** — `720p`, `1080p`.
- **Font size** — `S` (32 px), `M` (48 px), `L` (64 px), `XL` (80 px).
- **Font family** — Traditional (`lxgw_wenkai_tc`), Elegant (`chiron_goround_tc`), Modern
  (`chocolate_classical_sans`), Classic (`noto_serif_tc`).
- **Title card** — checkbox with 5/10/15-second duration and custom lines (≤ 20 lines, ≤ 200
  characters each).

Behaviour:

- Submit, then poll `GET /api/render-jobs/{id}` every 2 s with exponential backoff (max 10 retries,
  30 s cap) and a `Retry` status action.
- A 409 conflict resumes polling the existing job and shows the server message.
- `Cancel render` while queued or running.
- A completed job shows phase, MP3/MP4 sizes, and `Play` / `Download`.
- A songset with a previous completed render requires explicit confirmation — `Review` (opens the
  completed render's player) or `Start new`.
- Video renders play in-app; audio-only renders show an `Audio only` chip and offer `Download` only.

## Playback (render player)

In-app video playback of a completed MP4 via an in-process Media3 ExoPlayer
(`VideoExoPlayerFactory`). Controls: play/pause, ±10 s, previous/next chapter, progress bar, lyrics
toggle, and fullscreen.

**Lyrics panel** — every chapter is listed, only the current chapter's lines are expanded, the current
line is highlighted, past lines are dimmed, tapping a chapter or line seeks to it, and the panel
auto-scrolls on chapter change only.

**Fullscreen** hides the system bars (restored transiently on swipe), and system back exits fullscreen
before leaving the screen.

Playback pauses when the app goes to the background and holds a partial wake lock while playing.
Rotation keeps the position and does not auto-resume. Cached artifact playback is preferred when
present (`Playing cached artifact`); an expired signed URL shows `Playback link expired` with a
`Retry` that re-mints it; a media3 decoder failure shows a retry/dismiss error panel; a 5-second
advisory appears when the device falls back to software decoding.

The `player/{jobId}/{artifact}` route accepts `video` or `audio`, but the only navigation into it
passes `video`: the artifact is chosen by a private `RenderJob.preferredPlaybackArtifact()` in
`feature/render/RenderScreen.kt`, which returns `PlaybackArtifact.Video` or null. Audio renders are
never played in-app.

## Worship playback and Offline Copies

The primary use case, as the flow it is:

1. **Catalog.** The Worship screen defaults to the `Ready for Offline Worship` filter, with an `All`
   filter for every songset that has a completed video render. Actions: `Start Worship`,
   download/`Retry download`/`Cancel download`, and `Remove Offline Copy` behind a confirmation.
2. **Downloading** stores the MP4 **and** its chapters JSON under app-private `noBackupFilesDir`,
   scoped by a SHA-256 of server origin + account id, and tracked in an atomically written
   `copies.json`. Progress is reported as a percentage. Completion is verified with
   `MediaMetadataRetriever` (has video, has audio, duration > 0) plus chapter-shape checks before the
   copy is marked ready. Files are pruned unless ready or currently pinned for playback. Interrupted or
   failed downloads surface "Download interrupted…" / "Could not verify both files…" and are
   retryable.
3. **Starting.** A ready copy plays from the file; without one the app mints a signed video URL and
   streams. If a newer render exists for the songset, a `Choose a Render` dialog offers `Latest Render`
   (network) or `Downloaded version`.
4. **Controller.** 16:9 video surface, chapter title, current lyric cue and next cue, scrubber with
   elapsed/remaining, ±10 s, `Pause`/`Resume`, `Jump to cue` (Song / Section / Lyric tabs),
   `End Worship`, and the screen kept on.
   **Cast:** `CastButton` (MediaRouteButton), `Play on TV` (transfers position and play state via the
   default Cast media receiver), TV volume ±5 %, `Stop Casting`, reconnect handling with an explicit
   "Has playback stopped on the TV?" confirmation before `Resume on phone`. Offline mode hides Cast and
   network-dependent actions.
5. **Readiness check dialog** — count of ready offline copies, Cast TV discovery state (Checking /
   Available / No devices found / Unavailable on this phone), and a shortcut to Do Not Disturb
   settings.

Offline Copies belong to a specific render job and stay until replaced or removed.

## Sharing

Create a share link for a completed render (render-scoped), toggle `Allow downloads`, and send the URL
through the Android chooser with `Send link`. `Prepare downloads` mints signed URLs with `attachment`
disposition and enqueues them through DownloadManager, tracked in offline metadata — only the artifact
kinds that exist are requested, with per-kind errors reported together.

The screen is reached from Render → `Download`, and the route parameter is named `token` but carries the
render job id.

## Settings

Editable in the app: auto-cache renders toggle, default template, default resolution, default font size,
and default font family. `Save` validates and shows a `Saved` confirmation; `Sign out` ends the session.

All of these are account settings stored by the webapp (`GET`/`PUT /api/settings`), so they are shared
with the web UI. The app does not itself act on `offlineAutoCache` or on the other account fields.

The remaining `UserSettings` fields — default gap beats, default key shift semitones, lyrics loop window
seconds, and timing review font — are read and re-sent unchanged but have no editor in the Android UI.
Client-side bounds still apply on save: template, resolution, and font must be one of the listed values;
gap 0-16 beats; key shift −6…+6; loop window 1-30 s; timing font one of `sans`/`mono`/`serif`.

## Build variants and distribution

- `debug` (`org.streamofworship.android.debug`), `staging` (`.staging`), `release`.
- API base URL comes from Gradle properties `sow.apiBaseUrl.debug|staging|release` and must start with
  `http://` or `https://`.
- `scripts/deploy_debug.sh` builds, installs to a chosen device/user, and defaults to
  `https://app.streamofworship.com`.
- The `Android App Build` workflow runs `testDebugUnitTest lintDebug assembleDebug`, uploads
  `sow-android-debug-apk`, and publishes the `android-debug-latest` prerelease.

`versionName` and `versionCode` live in `app/build.gradle.kts` and are the changelog's anchor. The debug
and staging suffixes yield `0.2.0-debug` and `0.2.0-staging`.

## Not in the app (web-only)

| Capability | Note |
| --- | --- |
| Arrangement editing and whole-songset preview | Web-only. |
| LRC/lyrics review and lyrics feedback | Web-only. |
| Glue / Generated Transition editing and edge crossfade | No Glue support in the app at all. |
| Song library admin and catalog scraping | Admin CLI / webapp only. |
| Account dashboard and favorites | Webapp only. |
| Locale switch | English UI only. |
| Share-link listing and revocation | The client can create links but has no screen for listing or revoking them; `ShareRepository.listShares` exists and is unused by any ViewModel. |
| Push notifications | Not implemented. |
| Editing while offline | Offline mode is playback-only. |
| Audio-only render playback | Download only; the player is video-only. |
