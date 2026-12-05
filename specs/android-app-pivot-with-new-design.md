# Android app → “Worship Playback” prototype

## Context

Modify `delivery/android` (Kotlin/Compose) so it becomes the prototype in `/home/mhuang/tmp/android_prototype/index.html`: a phone that **only plays** worship sets — tabs **Worship / Downloads / Settings**, a **Readiness** gate, a **Console** that drives the TV, and the dark ink + amber design system app-wide. The prototype’s Next.js/React target line is the OpenDesign export template; this repo’s client is Compose, so the prototype is the visual + behavioural contract and Compose is the implementation.

Locked by the user: Compose target; playback-only pivot (delete Songsets/Share/Player screens); app-wide dark theme; keep a Render form with webapp-consistent fields; implement a **real** phone-hosted artifact server for Cast; replace Settings content; real Do-Not-Disturb interruption shield; **strict** readiness gate (Offline Copy + chapters + Cast + serving + shield); prototype-fidelity console; foreground service for serving; keep confirm-then-resume-on-phone recovery (audio + cues, no video); delete every feature the prototype does not contain (`docs/adr` note included).

Copy, spacing, colours, and states come from `index.html`. Anchors in that file: product tokens 247–292, surfaces 294–312, type/chrome 320–334, songset list 335–365, buttons 366–389, panels/rows 390–430, progress 431–439, readiness 440–477, console 478–594, tab bar 595–612, sheet/confirm/lock/toast 613–711, data + state machine 1018–1553, actions/sheets 1554–1765, settings markup 765–835.

Do **not** port: the handset shell (frame, punch-hole, fake status bar, gesture indicator), the prototype-only annotation paragraph at the bottom of Settings, or the 6× demo clock.

## Approach

Order matters: theme → primitives → navigation → data → server/shield → screens → deletions → tests. Each step compiles against the previous.

### 1. Design tokens, theme, system bars

Rewrite `core/design/SowTheme.kt`:

- `object SowColors` with exact ARGB tokens: `Ink 0xFF0B0E13`, `Surface 0xFF141922`, `Surface2 0xFF1B2230`, `Surface3 0xFF242D3C`, `Line 0xFF2C3546`, `LineSoft 0xFF212A37`, `Fg 0xFFF1F3F6`, `Fg2 0xFFB7C1CE`, `Fg3 0xFF909BAA`, `Cue 0xFFF6B445`, `CueInk 0xFF1A1205`, `CueSoft = Cue.copy(alpha = .14f)`, `CueBorder = Cue.copy(alpha = .55f)`, `Ok 0xFF62C48F`, `Warn 0xFFF0A44A`, `Bad 0xFFEE8078`, plus `OkSoft/WarnSoft/BadSoft` at alpha `.12f` and their borders at `.32f`.
- `darkColorScheme(primary = Cue, onPrimary = CueInk, secondary = Surface3, onSecondary = Fg, background = Ink, onBackground = Fg, surface = Surface, onSurface = Fg, surfaceVariant = Surface2, onSurfaceVariant = Fg3, outline = Line, outlineVariant = LineSoft, error = Bad, onError = Ink, surfaceContainerHigh = Surface2, surfaceContainerHighest = Surface3)`. `SowTheme` passes it to `MaterialTheme`; delete `SowLightColorScheme`.
- `object SowType` TextStyles (sp, weight): `PageTitle 28/700`, `ScreenTitle 22/700`, `PanelTitle 15/700`, `SheetTitle 18/700`, `RowLabel 16/600`, `Body 15/400`, `Meta 13/400 Fg3`, `Badge 12/600`, `ConsoleName 13/650`, `ConsoleMeta 12/600`, `TimerMain 13/600`, `TimerSub 12/400 Fg3@0.82`, `TabLabel 12/600`, `SongChipIndex 10/700 letterSpacing .08em`, `LyricNow 30/600 FontFamily.Serif Cue lineHeight 1.4`, `LyricNext 20/500 FontFamily.Serif Fg3 lineHeight 1.45`. Keep `SowTypography` mapping Material roles to these so retained Material components (FilterChip, Button, AlertDialog, Switch, Checkbox) inherit.
- `object SowDims`: spacing 4/8/12/16/20/24/32 dp; radii `Sm 10.dp`, `Md 14.dp`, `Lg 18.dp`; motion 160/240/340 ms.

`MainActivity`: `enableEdgeToEdge(statusBarStyle = SystemBarStyle.dark(Color.TRANSPARENT), navigationBarStyle = SystemBarStyle.dark(Color.TRANSPARENT))`. `res/values/styles.xml` and `res/values-v27/styles.xml`: `windowLightStatusBar=false`, `windowLightNavigationBar=false`, `windowBackground=#0B0E13`, `colorAccent=#F6B445`.

Restyle `core/design/SowStates.kt` (keep `SowLoadingState/SowErrorState/SowEmptyState` signatures used by auth/render) onto `Surface`, `LineSoft`, `Fg2`: Surface panel radius `Md`, border 1 dp `LineSoft`, title `RowLabel`, body `Meta`, padding 20/28, gap 12.

### 2. Shared UI primitives — new `core/design/Components.kt`

Exact components, each matching the CSS anchors above:

- `SowPageHead(title, subtitle)` — horizontal 16 dp, top 20, bottom 12; title `PageTitle`, subtitle `Meta`.
- `SowFilterChip(label, selected, enabled, onClick)` — pill, 44 dp height, 16 dp horizontal, 13/600; idle border `Line` + `Fg2`; selected bg `CueSoft`, border `CueBorder`, text `Cue`.
- `SowBadge(text, tone: BadgeTone)` — pill, padding 3×9, 12/600, 6 dp dot before text; tone → fg/12 % bg/32 % border (`Ok`, `Warn`, `Bad`, `Muted = Fg3`).
- `SowPanel(title, badge: (@Composable () -> Unit)?, subtitle, action: (@Composable () -> Unit)?, content)` — bg `Surface`, 1 dp `LineSoft`, radius `Md`, padding 16, top margin 16.
- `SowRow(label, note, state, stateOff = false, onClick, trailing: (@Composable () -> Unit)?)` — min height 60, bottom hairline `LineSoft` (last row none), label `RowLabel`, note `Meta`, state 13/650 `Cue` or `Fg3`.
- `SowPrimaryButton(text, onClick, enabled = true, block = false, minHeight = 48.dp)` — `Cue`/`CueInk`, radius `Md`, 15/650; disabled `Surface3`/`Fg3`.
- `SowGhostButton(...)` — transparent, border `Line`, text `Fg`; small variant 44 dp / 13 sp.
- `SowProgress(percent: Int?)` — 6 dp pill track `Surface3`, fill `Cue`; indeterminate uses `percent = null`; small variant height 4.
- `SowSheet(title, onDismiss, content)` — `ModalBottomSheet` in `Surface`, top radius `Lg`, max height 84 %, scrim `0x9E05070B`, header: title `SheetTitle` + 44 dp close icon, body horizontal 16 / bottom 20. Use Material3 `ModalBottomSheet` with `containerColor = Surface`, `dragHandle = null`.
- `SowConfirm(title, body, confirmLabel, onConfirm, onDismiss)` — `Dialog` with `Surface` max width 342 dp, padding 20, radius `Lg`, border `Line`; actions 2 cols, ghost Cancel + primary confirm.
- `SowToastHost()` — top overlay, 12 dp inset, `Surface3` bg, `Line` border, radius `Md`, padding 12×16, 13/600 `Fg`, visible 2800 ms, slide/fade 240 ms; `LiveRegionMode.Polite`.
- `object SowToasts { fun show(message: String) }` — app-wide `MutableSharedFlow<String>(extraBufferCapacity = 8)`; screens and `WorshipViewModel` call it.

Tab bar: `core/design/SowTabBar.kt` — 3 equal columns, top hairline, `Ink` bg, 4/8/8 dp padding, 56 dp min height tabs, icon 22 dp, label `TabLabel`; selected: label `Fg`, icon `Cue`; unselected `Fg3`.

### 3. Navigation shell

`core/navigation/SowRoute.kt`:

- Routes: `Login("login")`, `Worship("worship")`, `Downloads("downloads")`, `Settings("settings")`, `Render("render/{songsetId}")`. Delete `Songsets`, `SongsetDetail`, `Player`, `Share`.
- `SowBottomNavDestinations = [Worship(MusicNote), Downloads(Download), Settings(Tune)]` (material-icons-extended already present).
- `SowRoute.Render.createRoute(songsetId)` → `"render/<encoded>"`; delete the other builders.

`SowApp` (`core/design/SowApp.kt`):

- Keep the auth gate. `account != null` always renders one nav graph, `startRoute = SowRoute.Worship`, online or offline.
- `showBottomBar = !(selected == SowRoute.Worship.pattern && worshipState.fullScreen)` where `fullScreen` is the new `WorshipState` property (readiness or console). Downloading/offline does not hide the bar.
- Keep `SowShell` but swap its `NavigationBar` for `SowTabBar`, and add `SowToastHost()` in a `Box` around the content.
- Refresh the shield on resume: `LifecycleEventObserver` in `SowApp` calling `(context.applicationContext as SowApplication).shield.refresh()`.

`core/navigation/SowNavGraph.kt`:

- Signature `SowNavGraph(navController, authController, worship: WorshipViewModel, onSignOut: () -> Unit, modifier)`. Delete the `worshipContent` lambda and `SongsetsDependencies` members that only served deleted screens (songs, share, settings repositories).
- Destinations: Worship → `WorshipScreen(worship, onRender = { navController.navigate(SowRoute.Render.createRoute(it)) })`; Downloads → `DownloadsScreen(worship, onRender = …)`; Settings → `SettingsScreen(accountLabel = accountLabel, onSignOut = onSignOut)`; Render → existing `RenderViewModel` + restyled `RenderScreen(onBack = popBackStack)`; Login → existing. Pass `accountLabel: String` into `SowNavGraph` from `SowApp` (computed as in step 10).
- Build `WorshipViewModel` once in `SowApp` (already done) and pass it down; do not construct a second instance in a route.

### 4. Worship data model — `feature/worship/WorshipViewModel.kt`

Replace `WorshipState` with:

```kotlin
internal enum class WorshipFilter { OnDevice, All }

internal data class WorshipState(
    val online: Boolean = false,
    val filter: WorshipFilter = WorshipFilter.All,
    val songsets: List<SongsetSummary> = emptyList(),
    val copies: WorshipCopyIndex = WorshipCopyIndex(),
    val jobs: Map<String, RenderJob> = emptyMap(),
    val loadingPage: Boolean = false,
    val more: Boolean = false,
    val catalogError: String? = null,
    val error: String? = null,
    val preparing: Boolean = false,
    val requestingDownload: Set<String> = emptySet(),
    val source: WorshipSource? = null,
    val readinessFor: String? = null,
    val showController: Boolean = false,
) {
    val fullScreen: Boolean get() = readinessFor != null || (source != null && showController)
}
```

Behaviour:

- `loadPage(reset)` uses **`listSongsets`** (unfiltered), limit 30; keep every summary (do not drop sets without a completed video). `more`/`offset` unchanged. Auto-paginate from the list (Worship screen triggers `loadPage()` when the last 3 rows are composed); no “Load more” button.
- New private `renderRepository = HttpRenderRepository(client.create<RenderApi>())`. While any loaded summary has `renderState == Rendering` or a `latestRenderJobId` with `status` Queued/Running from `jobs`, poll `getRenderJob(latestRenderJobId)` every 2 s into `jobs`; when a job reaches Completed/Failed/Canceled, call `loadPage(reset = true)` and `checkCopies()`.
- `setFilter(WorshipFilter)`; `openReadiness(songsetId)`, `closeReadiness()`; `leaveConsole()` (pause when playing, `showController = false`, toast when partially played).
- `download(render)` / `remove(songsetId)` / `checkCopies()` / `reconnect()` / `finish()` / `showController(Boolean)` keep their current semantics.
- Delete `chooseVersion`, `dismissChoice`, `WorshipVersionChoice`, and the version-choice dialog. A copy is authoritative for worship; a newer completed video render surfaces in Downloads “On this device” as an **Update** action.
- `fun startWorship()`: target = `readinessFor`; if `playback.transport.value` already holds this set (same `source.render.songsetId`): output `Tv` and position > 0 → `showController(true)`; output `HandBack`/`Reconnecting` → reload on the TV at `position`; otherwise toggle playback if paused, then `showController(true)`. Otherwise open the copy via `copies.open(copy)` (existing code), compute `val contentUrl = "http://" + checkNotNull(ServingState.address.value) + "/video/" + Uri.encode(render.jobId)` and call `playback.startOnTv(source, contentUrl, 0, fallbackUrl = { media.castVideoUrl(render.jobId).url.takeIf { canStream() } })`; then set `source`, `showController = true`, `readinessFor = null`, toast `"Casting to ${playback.transport.value.tvName ?: "the TV"}"`.
- `startWorship` re-validates the gate with `readinessChecks(...)`; if not ready it only refreshes state (no start).
- Keep the account-scoped reset/`closeAccount` logic; reset `filter`/`jobs` there too.

Rows + mapping (new `feature/worship/WorshipRows.kt`, pure and testable):

```kotlin
internal data class WorshipRow(
    val songsetId: String, val title: String, val songs: Int?, val durationMillis: Long?,
    val copy: WorshipCopy?, val download: WorshipDownload?, val renderState: RenderState?,
    val job: RenderJob?, val latestVideoJobId: String?, val online: Boolean,
)
internal enum class BadgeTone { Ok, Warn, Bad, Muted }
internal data class RowBadge(val text: String, val tone: BadgeTone)
internal enum class RowActionKind { Worship, Download, Render, Busy }
internal data class RowAction(val label: String, val kind: RowActionKind, val enabled: Boolean)
internal fun worshipRows(state: WorshipState): List<WorshipRow>
internal fun rowBadges(row: WorshipRow): List<RowBadge>
internal fun rowAction(row: WorshipRow): RowAction
internal fun renderPercent(job: RenderJob?): Int?   // elapsed/estimated → else phaseIndex/totalPhases → else null
```

`worshipRows`: All → loaded summaries in server order, enriched by copy/pending/job; OnDevice → `copies.ready` rows (all copies), using a loaded summary when present, else `songs = null`, `durationMillis = null`.

Badges (order as listed): copy → `"On device · works offline"` Ok; pending download with error → `"Download failed"` Bad; pending download → `"Downloading ${pct}%"` Warn (`"Downloading…"` when null); Rendering → `"Rendering ${pct}%"` Warn; Failed → `"Render failed"` Bad; Stale → `"Out of date"` Warn; Fresh/no copy → `"Ready to download"` Warn; Unrendered/absent → `"Not rendered yet"` Muted.

Action: copy → `Worship` primary enabled; pending error → `Retry download` ghost; pending → `Downloading` Busy disabled with label `"${pct}%"` when known; Rendering → Busy disabled `"${pct}%"`; Failed → `Retry render` ghost (navigates to Render); `latestVideoJobId != null` and no copy → `Download` ghost (enabled only when `online`); otherwise → `Render` ghost (enabled only when `online`). Map plain `Stale`/`Fresh` with no video job to `Render`.

Meta line: `"$songs songs · ${mmss((durationSeconds * 1000).toLong())}"` plus `" · ${gb} GB"` for a copy; `songs`/`durationSeconds` come from the loaded `SongsetSummary` (`itemCount`, `durationSeconds`); omit the songs part when the summary is absent.

New `feature/worship/Format.kt`: `internal fun mmss(millis: Long): String` (`MM:SS`) and `internal fun gb(bytes: Long): String` (`"%.1f"`, `Locale.US`). Delete the private `formatTime` duplicate in `WorshipScreen.kt`.

#### Catalog UI — rewrite the list part of `feature/worship/WorshipScreen.kt`

`WorshipScreen(viewModel, onRender: (String) -> Unit)` is the dispatcher: `state.readinessFor != null` → `ReadinessScreen`; `state.source != null && state.showController` → `ConsoleScreen`; otherwise the catalog. Keep the two `BackHandler`s (readiness closes, console pauses + returns).

Catalog layout: `LazyColumn` horizontal 16 dp, items separated by a hairline (`SowRow`/`SetRow` draws its own bottom hairline, so the list uses no extra gap); header item = `SowPageHead("Worship", "Sets that play without a connection")` + chip row `On this device` / `All sets` (selected by `state.filter`, `All sets` disabled when `!state.online`). Rows are `worshipRows(state)` rendered as an 18/650 title (2 lines max, ellipsis), meta `Meta`, badge row (`SowBadge` per badge, 6 dp gaps, wrapping), `SowProgress` small when rendering/downloading with a known percent, and the row action on the right (`SowPrimaryButton` for `Worship`, `SowGhostButton` otherwise, `minWidth 104.dp`).

States: loading first page → `SowLoadingState("Loading sets")`; `catalogError != null` → inline `SowErrorState` with `actionLabel = "Retry"`, keeping already-loaded rows below; empty All → `"No sets yet. Build one in the web app, then render and download it here."`; empty On device → the prototype empty copy `"No sets downloaded yet. Switch to All sets and download one — a downloaded set keeps playing even when the Wi-Fi drops."` with bold `All sets` replaced by plain text (no rich text); `state.preparing` → linear progress item with `contentDescription = "Opening the Offline Copy"`; `state.error` → toast via `SowToasts.show` (do not add a banner; ADR 0003 forbids proactive connectivity banners).

Auto-pagination: when `state.filter == All` and the last composed index ≥ `songsets.size - 3`, call `loadPage()` if `state.more && !state.loadingPage`.

Every icon-only control gets a `contentDescription`; progress bars carry `ProgressBarRangeInfo`/`contentDescription`; the tab bar items expose their label text. No decorative prototype chrome.

### 5. Readiness gate — new `feature/worship/Readiness.kt`

```kotlin
internal enum class ReadinessFix { Download, Render, RetryRender, Cast, Server, Shield }
internal data class ReadinessCheck(val label: String, val note: String, val ok: Boolean, val fix: ReadinessFix?)
internal data class ReadinessResult(val checks: List<ReadinessCheck>, val attention: Int) { val ready get() = attention == 0 }
internal fun readinessChecks(row: WorshipRow, castDevice: String?, serving: Boolean, serverAddress: String?, shieldArmed: Boolean): ReadinessResult
```

Five checks, prototype copy/order:

1. `Video on this device` — copy present: `"${gb} GB · plays from local storage"`; else `"Not downloaded yet — the phone would have to stream it"`; fix `Download` (only when `latestVideoJobId != null` and `online`).
2. `Lyric chapter manifest` — copy present: `"Cues for every line are ready"`; Rendering: `"Render is still running"`; Failed: `"The last render failed"`; else `"Needs a render before it can play"`; fix `Render` / `RetryRender` (null while Rendering).
3. `Cast receiver` — `"$device · connected on this Wi-Fi"` or `"Not connected"`; fix `Cast`.
4. `Local artifact server` — `"http://$serverAddress · this Wi-Fi only"` or `"Off — the TV has nothing to fetch from"`; fix `Server`.
5. `Interruption shield` — `"Calls, chimes and alarms stay silent"` or `"A ring or a chime can cut into the set"`; fix `Shield`.

`startWorship` is only enabled when `ready`; the fix rows render `SowGhostButton` with labels `Download`, `Render now`/`Retry render`, `Reconnect`, `Turn on`, `Arm shield`.

New `feature/worship/ReadinessScreen.kt` (full screen, tab bar hidden): sub-head (44 dp back icon + `Before you start`), body (`h2` = set title, meta = `"$songs songs · $mmss"` + `" · X GB on device"`, checks list, note card), footer with `btn-start` 60 dp `Start worship` / `Resume worship`; while any check fails the button is disabled and reads `Fix the checks above` (prototype copy). The screen derives `row` and `readinessChecks(...)` in composition from collected `state`, `playback.castConnected`, `ServingState.running/address`, and `shield.state` — never from a cached snapshot, so fixes update the gate immediately.

Fix actions: Download → `viewModel.download(...)`; Render/Retry → `onRender(songsetId)`; Cast → `CastChooser.show()`; Server → `Serving.start(context)`; Shield → if `shield.state.value.access` false then `shield.openAccessSettings(context)` else `shield.arm()` and `shield.refresh()`.

Note text: `"Everything is ready. Playback stays on this phone — a dropped connection changes nothing."` or `"N checks need attention before this set can start."` / `"1 check needs attention before this set can start."`.

`CastChooser` lives in `feature/worship/WorshipCast.kt`: `internal object CastChooser { fun attach(button: MediaRouteButton); fun show() }` and `internal @Composable fun CastChooserButton()`. The button registers the created `MediaRouteButton` via `attach`; `show()` calls its `showDialog()` and is a no-op when unattached. Settings’ `Cast receiver` row and the readiness `Reconnect` fix both use it (replacing the old private `CastButton` in `WorshipScreen.kt`).

### 6. Start on TV + local serving — `feature/worship/WorshipPlayback.kt`

- Add `suspend fun startOnTv(source: WorshipSource, contentUrl: String, position: Long = 0, fallbackUrl: (suspend () -> String?)? = null)`. Same `MediaInfo` builder as today’s `playOnTv`, but `setContentUrl(contentUrl)` and `setCurrentTime(position)`, `autoplay = true`, and no phone binding. On `result.mediaError != null`: if `fallbackUrl` returns a URL, reload once with it and `SowToasts.show("The TV could not fetch from this phone — streaming from the cloud")`; if that also fails → `putPlaybackOnHold(HandBack, "The TV could not play this Render.")`.
- Delete `playOnTv`, `stopCasting`, `changeTvVolume`, the `tvVolume` field, and the public `localPlayer` flow. Keep `start` (phone recovery only), `bindPhone`, `preparePhone`, `resumeOnPhone`, `retryPhone`, `togglePlayback`, `seek`, `finish`, `close`, `discovery`, `castConnected`, `transport`.
- `WorshipTransport` loses `tvVolume`.
- `finish()` releases the receiver and phone player; it does not touch `Serving` or the shield (both are explicit user state).

### 6b. Device state — new `core/device/`

```kotlin
data class DeviceSettings(val keepAwake: Boolean = true, val wifiOnlyDownloads: Boolean = true)

class DeviceSettingsStore(context: Context) {
    val settings: StateFlow<DeviceSettings>
    fun setKeepAwake(value: Boolean)
    fun setWifiOnlyDownloads(value: Boolean)
}

internal data class ShieldState(val access: Boolean = false, val armed: Boolean = false)

class InterruptionShield(context: Context) {
    val state: StateFlow<ShieldState>
    fun refresh()
    fun arm(): Boolean      // false when policy access is missing
    fun disarm()
    fun openAccessSettings()
}
```

- `DeviceSettingsStore`: `SharedPreferences` file `sow_device_settings`, keys `keep_awake` / `wifi_only_downloads`, both default `true`; `MutableStateFlow` updated on every setter.
- `InterruptionShield`: `NotificationManager.isNotificationPolicyAccessGranted` → `access`; `armed = access && currentInterruptionFilter != INTERRUPTION_FILTER_ALL`; `arm()` calls `setInterruptionFilter(INTERRUPTION_FILTER_PRIORITY)` and returns false on `SecurityException`/missing access; `disarm()` calls `setInterruptionFilter(INTERRUPTION_FILTER_ALL)`; `openAccessSettings()` starts `Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS`. No polling timer — `refresh()` runs on app `ON_RESUME` (wired in `SowApp`) and after arm/disarm.
- `SowApplication`: `val deviceSettings by lazy { DeviceSettingsStore(this) }`, `val shield by lazy { InterruptionShield(this) }`.

### 7. Phone-hosted artifact server

New `core/serve/LanAddress.kt`: `internal fun lanIpv4(context: Context): String?` — via `ConnectivityManager.activeNetwork` + `LinkProperties.linkAddresses`, first `Inet4Address` that is not loopback.

New `core/serve/ArtifactServer.kt`:

```kotlin
internal class ArtifactServer(
    private val port: Int = 8090,
    private val resolve: suspend (songsetId: String) -> File?,
) : Closeable {
    val boundPort: Int           // actual port after start (supports port = 0)
    fun start()                  // ServerSocket(port, 8) on 0.0.0.0, accept loop on Dispatchers.IO
    override fun close()
}
```

Wire protocol: `GET|HEAD /video/<url-decoded songsetId>`; `200` with `Content-Type: video/mp4`, `Content-Length`, `Accept-Ranges: bytes`; `206` + `Content-Range: bytes a-b/total` for a single `Range: bytes=a-b`/`bytes=a-`; `404` when `resolve` returns null; `405` other methods; `Connection: close`. Read headers up to 8 KiB, time out each socket at 5 s, never log.

New `core/serve/ArtifactServerService.kt` (foreground) + `core/serve/Serving.kt`:

```kotlin
object ServingState {
    val running = MutableStateFlow(false)
    val address = MutableStateFlow<String?>(null)   // "192.168.1.24:8090"
}
object Serving {
    fun start(context: Context)   // startForegroundService; no-op + SowToasts when lanIpv4() == null
    fun stop(context: Context)
}
```

Service: `onStartCommand` → resolve LAN IP, `AppConfig.fromBuildConfig().normalizedApiBaseUrl`, `AndroidOfflineAccountStore(this, base).read()`; build `WorshipCopies(this, base, accountId)`; start `ArtifactServer(8090) { id -> copies.videoFor(id) }`; set `ServingState.running/address`; `startForeground(id, notification, FOREGROUND_SERVICE_TYPE_DATA_SYNC)`. Notification: channel `serving`, ongoing, title `"Serving to TV"`, text `"http://ip:8090"`, action `Stop` → `ACTION_STOP`. On destroy/stop: close server, clear state, `stopForeground(STOP_FOREGROUND_REMOVE)`.

Failure paths: account id null → `SowToasts.show("Sign in to serve this phone to the TV")` and do not start; `lanIpv4` null → `"Join the Wi-Fi the TV is on"`; bind error (port in use) → `"Could not start serving — port 8090 is busy"`; in all cases `ServingState.running` stays false and the service `stopSelf()`s. `onStartCommand` returns `START_STICKY`: when Android restarts the service with a null intent, rebuild the server and address the same way. Starting serving also requires `POST_NOTIFICATIONS` on API 33+: request it from the Downloads screen with `rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission())` before `Serving.start`; if denied, still start (the foreground service still runs; its notification is supplied by the system).

`data/offline/WorshipCopies.kt`: add `suspend fun videoFor(songsetId: String): File?` — inside `transaction`, find `ready` copy with that songsetId, require `filesMatch`, return `file(key, Video)`; null otherwise.

`AndroidManifest.xml`: add `FOREGROUND_SERVICE_DATA_SYNC` and `POST_NOTIFICATIONS` permissions and
`<service android:name=".core.serve.ArtifactServerService" android:exported="false" android:foregroundServiceType="dataSync" />`.

`core/download/AndroidArtifactDownloadScheduler.kt`: replace hard-coded `.setAllowedOverMetered(true)` with `.setAllowedOverMetered(!deviceSettings.wifiOnlyDownloads)` read from `(appContext as SowApplication).deviceSettings`.

### 8. Console — `feature/worship/ConsoleScreen.kt` (+ `ConsoleLogic.kt`)

`ConsoleScreen(viewModel)`: reads `viewModel.state.source!!`, `viewModel.playback.transport`, `viewModel.playback.castConnected`, `(context.applicationContext as SowApplication).shield` and `…deviceSettings`. TV name = `transport.tvName ?: "the TV"`. Keep-screen-awake: `val keep by deviceSettings.settings.collectAsState(); DisposableEffect(keep.keepAwake) { view.localView.keepScreenOn = keep.keepAwake; onDispose { view.localView.keepScreenOn = false } }` (prototype’s “Keep screen awake” setting, default on).

Pure logic in `ConsoleLogic.kt` (testable):

```kotlin
internal data class ConsoleView(
    val lyricNow: String, val lyricNext: String,
    val songIndex: Int, val songTitle: String,
    val songElapsedMillis: Long, val songDurationMillis: Long,
    val songLeftMillis: Long, val setLeftMillis: Long, val setFraction: Float,
)
internal fun consoleView(manifest: PlaybackManifest, positionMillis: Long): ConsoleView
internal fun previousLinePosition(manifest: PlaybackManifest, positionMillis: Long): Long
internal fun nextLinePosition(manifest: PlaybackManifest, positionMillis: Long): Long
internal fun previousSongPosition(manifest: PlaybackManifest, positionMillis: Long): Long  // >6 s into the song → its start, else previous song start (clamped at 0)
internal fun nextSongPosition(manifest: PlaybackManifest, positionMillis: Long): Long        // next chapter start, else total
```

`lyricNow` = last non-blank `PlaybackLine` with `startMillis <= position` across all chapters (holds through gaps); `lyricNext` = next non-blank line, `"— end of set —"` when none. `songIndex` = chapter containing position (last chapter at the very end). Use `mmss` from `Format.kt`.

Layout, top to bottom (exact CSS sizes from anchors): header (back, console name `ConsoleName` truncated, tv status `ConsoleMeta` with 6 dp dot: `"$device · this Wi-Fi"` Ok / `"Receiver disconnected"` Bad, shield button 56×44 `CueSoft`), body (song rail; lyric box centred with `LyricNow`/`LyricNext`; `pos-row` `"Song N of M · title"`; timer two lines: `"$songLeft left in song"` / `"$setLeft left in set"`, `"song $pos / $dur"` / `"set $pos / $dur"`; `SowProgress(fraction)`), footer (transport main: Prev line / 104 dp circular play / Next line; row of Prev song / Restart / Next song; row of Jump to line / Lock).

- Song chips: `"SONG ${n}"` + chapter title; current chapter `CueSoft`/`Cue`; click → seek chapter start.
- Prev/next line, prev/next song, play/pause via `playback.seek` / `playback.togglePlayback`.
- Restart sheet: `From the beginning` (00:00) + `From Song N` rows (`title · mm:ss`); choosing opens confirm `"Restart from $label?"` / `"Playback on $device jumps back to $mmss. The screen at the front follows straight away."` / `Restart there` → seek + toast.
- Jump sheet: sections per chapter, rows time + lyric; current line highlighted; click → seek; close.
- Shield sheet: extract `internal @Composable fun ShieldSheet(onDismiss: () -> Unit)` into `feature/worship/ShieldSheet.kt` and use it from both Settings and the console shield button. Copy exactly: lead (`"This phone stays silent for as long as a set is playing."` / `"Nothing is silenced right now — a chime or a call can reach the room."`), the 4 bullets (`Notification chimes and banner alerts`; `Incoming calls ring silently and show as a missed call afterwards`; `Alarms, timers and calendar alerts`; `Vibration everywhere except this screen`), note `Always allowed: calls from your starred contacts, and system emergency alerts. Both are Android rules this app cannot silence.`, and button `Disarm until the set ends` / `Arm the shield` (`shield.disarm()` / `shield.arm()`, then toast + re-render). If access is not granted the primary button reads `Allow notifications to be silenced` and opens `shield.openAccessSettings(context)`.
- Lock: overlay (scrim `0xF006080C`, title `Controls locked`, body, 232 dp hold card with 8 dp bar). `pointerInput` `detectTapGestures(onPress = …)`: animate 0→1 over 900 ms, unlock at 1; release resets. `BackHandler(enabled = locked) {}`. Toast `"Controls unlocked"`.
- Recovery strip above the transport when `output != Tv` or `error != null`: output text (Phone/Transferring/Reconnecting/HandBack), error text `Bad`, `Resume on phone`, `Retry playback` (Phone only), `End set` (Phone/HandBack). `Resume on phone` calls `playback.resumeOnPhone(false)` when `output == HandBack`; when `output == Reconnecting` it first opens the confirm `"Has playback stopped on the TV?"` / `"Check the TV before resuming on the phone. The TV may still be playing."` / `TV has stopped` → `playback.resumeOnPhone(true)`, with `Keep reconnecting` as the dismiss.
- Leaving: header back calls `viewModel.leaveConsole()`, which pauses the cast (`togglePlayback` when playing), sets `showController = false`, and toasts `"Paused — pick the set again to resume where you left off"` when `0 < position < duration`. `End set` calls `viewModel.finish()`.

No video surface, no scrubber, no ±10 s, no volume.

### 9. Downloads — `feature/downloads/DownloadsScreen.kt`

`DownloadsScreen(viewModel: WorshipViewModel, onRender: (String) -> Unit)`. Reads the shared `WorshipViewModel` plus `ServingState`, `playback.castConnected`, `SowApplication` device settings. Three panels, prototype order:

1. **Serve to Google Cast** — badge `Serving` Ok / `Off` Muted; sub `"http://$ip:8090 · only this Wi-Fi, no broadband needed"` or `"Off — the TV has nothing to fetch from"`; row `Devices on this address` / `"1 receiver · $device"` or `"None while the server is off"`, state `"1 connected"` / `"Offline"`; button `Stop serving` / `Start serving`.
2. **On this device** — badge `"${usedGb} GB"` Ok; sub `"Video and chapter cues stored locally · ${freeGb} GB available"` (free space via `StatFs(context.noBackupFilesDir.absolutePath)`) or `"Nothing downloaded yet"`; one row per copy: name, `"$songs songs · $mmss · X GB"`, buttons `Update` (when `latestCompletedVideoRenderId != copy.render.jobId`, `online`) and `Remove`; Remove → confirm `"Remove the offline copy?"` / `"“${name}” stops playing when the Wi-Fi is down. You can download it again before the next service."` / `Remove`, then toast `"Removed — X GB freed"`. Empty: `"Download a set from Worship so the service survives a dropped connection."`.
3. **Renders** — badge `"$waiting waiting"` Warn (sets without a copy); sub exact prototype copy; one row per set without a copy: name, stage, right side. Stage map for `RenderJob.phase`: `Preparing → "Preparing"`, `MixingAudio → "Mixing audio"`, `RenderingFrames → "Rendering frames"`, `EncodingVideo → "Encoding video"`, `Uploading → "Uploading"`, `Completed → "Finalising"`; null phase with `status == Rendering` → `"Rendering"`; Failed → `"Last attempt failed"`; `latestVideoJobId != null` → `"Rendered · not downloaded"`; else `"Not rendered"`. Right: rendering → `"$pct%"`; else ghost button `Download` (video job present) / `Retry` (failed) / `Render` (unrendered or stale). Rendering rows also show `SowProgress(pct)` small. Empty: `"Every set has a finished render."`.

Actions reuse `viewModel.download` and `onRender(songsetId)`; no new ViewModel.

### 10. Settings — rewrite `feature/settings/SettingsScreen.kt`

Signature `SettingsScreen(accountLabel: String, onSignOut: () -> Unit, modifier: Modifier = Modifier)`; no ViewModel. `SowApp` computes `accountLabel` as `(authState as? AuthState.Authenticated)?.session?.user?.let { user -> user.name?.let { "$it · ${user.email}" } ?: user.email } ?: "Offline"`, and passes `onSignOut = { Serving.stop(context); authController.signOut() }`; the “Signed in as” row note is `accountLabel`, its state is `Team`. Sections:

- **Full Stream of Worship** panel — title `Full Stream of Worship`, sub `Songset construction, generated transitions, lyric editing, sharing and the song catalog stay in the web app.`, primary block button `Open streamofworship.com` (+ external icon) → `Intent(ACTION_VIEW, "https://streamofworship.com")`.
- **During playback** panel — rows:
  - `Interruption shield` / `Calls, chimes and alarms stay silent while a set plays` / state `Armed` / `Off` / `Needs access` (Muted) → opens the same shield sheet.
  - `Keep screen awake` / `The console will not dim in the middle of a song` / `On`/`Off` → `deviceSettings.setKeepAwake`.
  - `Cast receiver` / `Phone and TV must share this Wi-Fi` / friendly name or `Disconnected`; row tap opens the Cast chooser (`MediaRouteButton.showDialog()` via a zero-size `AndroidView`), and an inline `CastChooserButton()` is shown as the trailing affordance.
  - `Downloads over Wi-Fi only` / `Never spends mobile data on a render` / `On`/`Off` → `deviceSettings.setWifiOnlyDownloads`.
- **App** panel — `Version` / `Worship Playback only` / `BuildConfig.VERSION_NAME`; `Signed in as` / signed-in email / `Team`; ghost `Sign out` row.
- No prototype annotation note; no server-settings editors, save button, or validation messages.

### 11. Render form parity + dark restyle — `feature/render/RenderScreen.kt`

Fields (webapp parity, labels from `delivery/webapp/src/lib/i18n/messages/render.ts`): `Output Options` — `Audio (MP3)` + `Mixed audio with transitions`, `Video (MP4)` + `Lyrics video with audio` as switches bound to `config.audioEnabled`/`videoEnabled`; `Video Settings` — `Template`, `Resolution`, `Font Size`, `Font Family` as the existing chip rows; `Title Card` — `Include title card` switch, `Duration` chips `5 seconds`/`10 seconds`/`15 seconds` bound to `titleCardDurationSeconds`, `Custom title card text` multiline bound to `titleCardLines` (one line per entry). Keep the existing lyric preview block, restyled with `Cue`/`Fg`/serif.

After submit: status card with status label, percent/progress (`SowProgress`), error text, `Cancel render`, `Retry`, and a `Done` ghost button that pops back. Remove `onPlay`/`onDownload` parameters and their UI (Play/Download/Audio-only artifact controls); keep the artifact-size line. Keep `SowLoadingState(label = "Loading render settings")` and `SowErrorState` for the load phase (they are already token-restyled); delete the old top-level header text block in favour of `SowPageHead("Render", songsetName)` with a 44 dp back icon.

### 12. Deletions (clean cutover — no dead code)

Delete source files: `feature/songsets/SongsetsScreens.kt`, `feature/songsets/SongsetsViewModels.kt`, `feature/share/{AndroidShareIntents,ShareApi,ShareModels,ShareRepository,ShareScreen,ShareViewModel}.kt`, `feature/player/{PlayerScreen,PlayerViewModel,LyricsPanel,SowPlayerView,Media3PlayerController,PlayerController,VideoExoPlayerFactory,PlaybackWakeLock}.kt`, `data/songs/{SongsApi,SongsRepository}.kt`, `data/settings/{SettingsApi,SettingsModels,SettingsRepository}.kt`, `feature/settings/{SettingsViewModel,SettingsValidation}.kt`.

Keep `feature/player/SowPlaybackService.kt` (phone recovery + system transport) and all of `data/{render,playback,offline}`, `feature/auth`.

Trim `data/songsets`: keep `listSongsets`, `getSongset`, and their DTOs; delete `listWorshipSongsets` and every create/update/delete/duplicate/item CRUD method from `SongsetsApi`, `SongsetsRepository`, `HttpSongsetsRepository`. Delete the `listWorshipSongsets` test case.

Delete tests: `feature/songsets/SongsetsScreensTest.kt`, `feature/songsets/SongsetsViewModelTest.kt`, `feature/share/ShareViewModelTest.kt`, `feature/player/{PlayerScreenTest,PlayerViewModelTest,LyricsPanelTest,SowPlayerViewTest,Media3PlayerControllerTest,VideoExoPlayerFactoryTest}.kt`, `feature/settings/{SettingsScreenTest,SettingsViewModelTest,SettingsValidationTest}.kt`, `data/settings/SettingsRepositoryTest.kt`, `data/songs/SongsRepositoryTest.kt`.

Retained files that reference deleted symbols must be edited in the same commit: `SowRoute.kt`, `SowNavGraph.kt`, `SowApp.kt`, `WorshipScreen.kt`, `RenderScreen.kt`, `SowShellTest.kt`, `SowRouteTest.kt`, `SongsetsRepositoryTest.kt`, `RenderScreenTest.kt`. `RenderViewModel` does not reference the deleted settings/share layers; it keeps `SongsetsRepository.getSongset`, `RenderRepository`, and `OfflineCacheRepository`.

### 13. Tests

New:
- `core/serve/ArtifactServerTest.kt` — port 0, temp 10-byte file: `GET /video/job-1` → 200 + `Content-Length: 10` + exact bytes; `HEAD` → no body; `Range: bytes=2-5` → 206 + `Content-Range: bytes 2-5/10` + 4 bytes; `GET /video/missing` → 404; `POST` → 405.
- `feature/worship/WorshipRowsTest.kt` — badge/action table: copy, pending+pct, pending error, rendering+pct, failed, stale, fresh-no-copy, unrendered, offline disabled; `renderPercent` from elapsed/estimated and from phaseIndex/totalPhases.
- `feature/worship/ReadinessTest.kt` — five checks, all green → `ready`, each missing input → attention 1 and the matching fix/note.
- `feature/worship/ConsoleLogicTest.kt` — lyric hold across gaps, next line at set end, prev/next song 6 s rule, `previousSongPosition` clamp at 0, `nextSongPosition` = total at last song, fraction 0/1.

Update: `SowRouteTest` (patterns `login, worship, downloads, settings, render/{songsetId}`; bottom nav `Worship, Downloads, Settings`; render builder encoding), `SowShellTest` (tab labels + click Downloads → `SowRoute.Downloads`), `SongsetsRepositoryTest` (list only), `RenderScreenTest` (new switch/duration labels), `WorshipTransportTest` unchanged.

### 14. Docs

- `docs/adr/0024-android-playback-only-app.md`: the app plays sets and does not build them (Songsets/Share/Player removed); strict Readiness gate (Offline Copy + chapters + Cast + serving + shield); the TV plays the Offline Copy from a phone-hosted HTTP server over the LAN, with signed cloud URL as fallback; DND-based interruption shield.
- `CONTEXT.md` glossary: **Serving** — the phone-hosted LAN server that delivers an Offline Copy’s Lyrics Video to the Cast receiver during Projection. **Readiness Gate** — the five pre-start checks (Offline Copy, chapter manifest, Cast receiver, Serving, interruption shield) a Songset must pass before Worship Playback starts.

## Critical files & anchors

- `/home/mhuang/tmp/android_prototype/index.html` — visual + interaction contract; CSS 247–711, JS 1018–1765.
- `delivery/android/app/src/main/java/org/streamofworship/android/feature/worship/WorshipScreen.kt` — current catalog/readiness/controller to be split into `WorshipScreen`, `ReadinessScreen`, `ConsoleScreen`.
- `…/feature/worship/WorshipViewModel.kt` — account-scoped copies/download state stays; list source and gate state change.
- `…/feature/worship/WorshipPlayback.kt` — `startOnTv` replaces `playOnTv`; recovery path kept.
- `…/data/offline/WorshipCopies.kt` — `videoFor` exposes the verified file to the server.
- `…/core/navigation/SowNavGraph.kt`, `…/core/design/SowApp.kt` — three-tab shell and shared ViewModel wiring.

## Verification

Working directory `delivery/android` for all commands.

1. `./gradlew testDebugUnitTest` — must pass; includes the four new test classes and the updated shell/route/repository/render tests. Expected observable: `ArtifactServerTest` proves 200/HEAD/206/404/405; `ReadinessTest` proves the gate blocks on any missing check.
2. `./gradlew assembleDebug` — compiles app, new service, manifest entries.
3. `./gradlew lintDebug` — no new errors (report pre-existing warnings only).
4. Device/emulator pass (`./gradlew installDebug`), comparing against `index.html` opened at the same CSS size (390×844):
   - Worship tab shows each seeded songset with the mapped badge/action; “Rendering N%” moves without a manual refresh; toggling `On this device` shows only copies.
   - A set with no copy: Start worship is disabled and the readiness note says `2 checks need attention…` (video + manifest); fix buttons download/render.
   - `Start serving` shows an ongoing “Serving to TV” notification; from a laptop on the same Wi-Fi `curl -I http://<phone-ip>:8090/video/<jobId>` returns `200`/`206` and `Content-Type: video/mp4`; on the TV the Receiver loads the local URL (fallback toast appears if it cannot).
   - Readiness turns green only with copy + Cast connected + serving + DND armed; Start casts and the console shows the current lyric advancing, correct song/set timers, working prev/next line, restart confirm, jump sheet, and lock/hold-to-unlock (900 ms).
   - Cast disconnect mid-set shows the recovery strip; `Resume on phone` after confirming plays audio + cues with no video surface.
   - Settings rows persist across process death (keep awake, Wi-Fi-only downloads), Version shows `BuildConfig.VERSION_NAME`, signed-in email is real, sign out returns to Login.
   - Wi-Fi-only on: start a download with mobile data as the only network → `DownloadManager` queues rather than spending metered data.

## Assumptions & contingencies

- Default Media Receiver accepts `http://<private-ip>:8090/...`. If the TV refuses it (`LOAD` media error), `startOnTv` automatically retries the signed R2 URL once and toasts; if the TV then also fails, the console shows the error strip with `Resume on phone` — start treating `Local artifact server` as advisory only if field testing shows the receiver cannot fetch LAN HTTP at all.
- `NotificationManager.setInterruptionFilter` works only with granted policy access; revoking it mid-set flips the shield to `Needs access`, which blocks new starts until re-granted.
- `SongsetSummary.latestCompletedVideoRenderId` may be null on old data while a copy exists; treat the copy as current (no Update button) and keep worship enabled.
- The unfiltered `listSongsets` endpoint replaces the ADR-0003 “rendered only” worship list; the `On this device` filter is the ADR’s default view, satisfying its intent.
