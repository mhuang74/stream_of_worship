# Changelog

All notable changes to the Stream of Worship Android app are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Localized dark shell: English and Traditional Chinese resources with an in-app Language setting
  (`System default` / `English` / `繁體中文`) applied through per-app locales, plus a generated locale
  config.
- On-device Settings screen for keep-awake and Wi-Fi-only downloads, persisted in
  `sow_device_settings`.
- Single replacement toast host for transient confirmations.
- Downloads tab listing verified Offline Copies with their on-device size and removal behind a
  confirmation.

### Changed

- Navigation is playback-only: `login`, `worship`, `downloads`, `settings`, `render/{songsetId}`. Both
  online and Offline cold starts land on Worship, with one nav graph instead of an offline branch.
- App-wide dark design tokens and shared primitives replace the light Material theme, with dark system
  bars and edge-to-edge layout.
- Render keeps its form and artifact status but no longer offers Play or Download.

### Removed

- Songsets list/detail screens, the render player, and the share screen, along with their routes
  (`songsets`, `songsets/{songsetId}`, `songsets/{songsetId}/render`, `player/{jobId}/{artifact}`,
  `share/{token}`).
- The server-backed settings screen and its `/api/settings` client.

### Changed (previous)

- `scripts/deploy_debug.sh` now defaults to the production webapp origin
  (`https://app.streamofworship.com`) instead of a local/LAN URL.

## [0.2.0] - 2026-12-03

### Added

- Lyrics panel on the render player: every chapter listed, current chapter's lines expanded, current
  line highlighted, tap a chapter or line to seek.
- Immersive fullscreen video, with system back exiting fullscreen before leaving the screen.
- Playback error panel with retry/dismiss and a software-decoder advisory.
- Songset rows and song search results show the effective musical key, falling back to the analysis
  key.
- Worship playback: rendered-songset catalog (`Ready for Offline Worship` / `All`), Start Worship,
  controller with chapter and lyric cues, ±10 s, scrubber, Jump to cue, End Worship.
- Offline Copies: download a render's MP4 and chapters, verified and tracked on device, playable with
  no network; new-render chooser, retry/cancel, removal, and readiness check.
- Google Cast transfer from the phone controller to a TV, with volume, Stop Casting, reconnect and
  resume-on-phone handling.

### Changed

- Video templates are now `Midnight`, `Sanctuary`, `Still Waters`, and `Daylight`
  (replacing Dark / Gradient Warm / Gradient Blue).
- Title card duration options are now 5/10/15 seconds (was 5-30 in 5-second steps).
- Lyrics and title-card content are constrained to the safe area (top two-thirds of the frame).
- Video playback enables Media3 decoder fallback and prefers extension renderers, so renders the
  device cannot decode in hardware still play in software.
- Recordings with visibility `review` are listed and usable alongside `published` ones.

### Fixed

- Songset item positions stay consistent with server-side gaps after delete/reorder, and repeated
  songs no longer drift.
- The lyrics video surfaces correctly instead of a blank player (in-process ExoPlayer bound to
  `PlayerView`), and rotation re-binds a fresh controller without autoplay.
- Stale player state is cleared on release.

## [0.1.0] - 2026-06-25

### Added

- Project scaffold: Kotlin DSL Gradle project, single Compose app module, three build variants, theme,
  shell navigation, shared loading/error/empty states, JVM tests.
- Accounts: Better Auth email sign-in, registration, sign-out, session restore, encrypted session
  cookie persistence, typed API error mapping.
- Songsets: list/create/duplicate/delete, detail editing, description, add/remove/reorder items,
  full-text search, semantic search, optimistic updates with rollback, 5-song and 25-minute limits.
- Render: audio/video submission, template/resolution/font/title-card configuration, phase polling
  with retry and conflict handling, cancellation, artifact sizes.
- Playback, sharing, settings: Media3 video playback with signed URLs and chapters, wake lock,
  share-link creation and Android share intents, user settings editing.
- Offline resilience: app-private offline artifact metadata, DownloadManager-backed downloads,
  cached-playback and expired-URL states.
- Quality gates: Kover coverage scope, lint/assemble acceptance run, README plus GitHub Actions debug
  APK workflow publishing `android-debug-latest`.
