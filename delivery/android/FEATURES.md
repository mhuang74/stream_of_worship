# Stream of Worship Android — Features and Capabilities

Native Android client for the Stream of Worship delivery workflows, describing app version `0.3.0`.
It talks only to the webapp JSON APIs (Better Auth session cookie plus `/api/...` endpoints) and never
connects to PostgreSQL, Cloudflare R2, or AWS SQS directly.

Platform: minSdk 26 (Android 8.0), target/compile SDK 35, Kotlin + Jetpack Compose, Material 3.

Setup, build, networking, and troubleshooting live in [README.md](README.md).

## Screens and navigation

| Screen | Route | Entry point |
| --- | --- | --- |
| Login | `login` | Registered route; day-to-day sign-in is rendered by the auth gate before the nav graph exists, so it is not a user-reachable destination. |
| Worship | `worship` | Bottom bar; start destination of every cold start, signed-in or Offline. |
| Downloads | `downloads` | Bottom bar; verified Offline Copies on this phone. |
| Settings | `settings` | Bottom bar. |
| Render | `render/{songsetId}` | Registered route; no screen links to it yet, so it is not user-reachable in this build. |

The bottom bar has three destinations: Worship, Downloads, and Settings. `Worship` renders full-screen
while its controller is open, hiding the bottom bar. There is a single nav graph: a signed-in session
and an Offline session both start on `worship`.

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
account exists, the app enters `AuthState.Offline` and starts on the same Worship screen, which offers
`Reconnect`; signing out lives on the Settings tab.

**Language.** The interface ships in English and Traditional Chinese (`values/` and
`values-zh-rTW/`), applied through per-app locales (`AppCompatDelegate.setApplicationLocales`) from the
persisted Language setting; `System default` clears the override.

## Songset authoring

Songset list, detail, song picker, per-item transition editing, create/duplicate/delete, and semantic
search have no Android screens in this build; the product is playback-first. The songsets API client
stays for the Render screen's songset read, and the songs client remains with its repository tests but
is unused by any screen.

Arrangement editing, lyric review, Glue/Generated Transitions, and lyric feedback are web-only.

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
- A completed job shows phase, MP3/MP4 sizes, and offline artifact status.
- A songset with a previous completed render requires explicit confirmation with `Start new`.
- The screen has no Play or Download actions: the Player and Share destinations they led to were
  deleted with the playback-only route cutover. The remaining Render restyle is tracked separately.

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
   Available / No devices found / Unavailable on this phone), and the interruption shield state
   (`Armed` / `Off` / `Needs access`) that opens the same shield sheet as Settings. The controller
   header carries the same row.

Offline Copies belong to a specific render job and stay until replaced or removed.

## Settings

Playback and app preferences are stored on device in `sow_device_settings`
(`core/device/DeviceSettings.kt`) and never leave the phone:

- **Keep screen awake** — persisted `keepAwake` flag (default on). Stored only for now; the playback
  path that reads it is not wired yet, so the Worship controller keeps the screen on unconditionally.
- **Wi-Fi-only downloads** — persisted `wifiOnlyDownloads` flag (default on). Also stored only: the
  DownloadManager enqueues do not consult it yet.
- **Language** — `System default`, `English`, or `繁體中文`; stored as a BCP-47 tag and applied through
  per-app locales. A missing or blank tag means system default.
- **Interruption shield** — a truthful, reversible layer over Android's interruption filter
  (`core/device/InterruptionShield.kt`), one shared sheet for Settings, the readiness check and the
  worship controller. It needs notification-policy access (`ACCESS_NOTIFICATION_POLICY`). With access,
  `Arm shield` sets `INTERRUPTION_FILTER_NONE` only when the filter was `ALL`, and the sheet states
  exactly what that silences: notification chimes and banners, calls ringing silently where Android
  permits, alarms/timers/calendar alerts, and all vibration. It also states that emergency alerts,
  call audio and manufacturer behavior can still bypass the controls. A filter someone else set
  (`PRIORITY` / `ALARMS` / `NONE`) is reported as armed but never claimed or undone. Disarm, `End set`
  and sign-out restore `ALL` only for an app-owned `ALL → NONE` change; ownership lives in memory, so
  after process death the app reports the filter without claiming it.
- **App** — read-only version name and account label, plus `Sign out`, which ends the session.

The former server-backed settings screen (`GET`/`PUT /api/settings`, auto-cache toggles and render
defaults) is gone; those values are configured in the webapp.

## Build variants and distribution

- `debug` (`org.streamofworship.android.debug`), `staging` (`.staging`), `release`.
- API base URL comes from Gradle properties `sow.apiBaseUrl.debug|staging|release` and must start with
  `http://` or `https://`.
- `scripts/deploy_debug.sh` builds, installs to a chosen device/user, and defaults to
  `https://app.streamofworship.com`.
- The `Android App Build` workflow runs `testDebugUnitTest lintDebug assembleDebug`, uploads
  `sow-android-debug-apk`, and publishes the `android-debug-latest` prerelease.

`versionName` and `versionCode` live in `app/build.gradle.kts` and are the changelog's anchor. The debug
and staging suffixes yield `0.3.0-debug` and `0.3.0-staging`.

## Not in the app (web-only)

| Capability | Note |
| --- | --- |
| Arrangement editing and whole-songset preview | Web-only. |
| LRC/lyrics review and lyrics feedback | Web-only. |
| Glue / Generated Transition editing and edge crossfade | No Glue support in the app at all. |
| Song library admin and catalog scraping | Admin CLI / webapp only. |
| Account dashboard and favorites | Webapp only. |
| Songset authoring | List, detail, song picker, and transition editing are webapp-only. |
| Sharing and share links | The Share screen and its repository were deleted with the playback-only cutover; links are created in the webapp. |
| Push notifications | Not implemented. |
| Editing while offline | Offline mode is playback-only. |
| Audio-only render playback | There is no in-app render player; Worship playback is video-only. |
