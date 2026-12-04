# Stream of Worship

A seamless Chinese worship music transition system: songs are analyzed (tempo, key, structure) and strung into smooth transitions. Users build songsets, render audio/video, and manage a song library.

## Language

### Locale
The display language of the webapp's UI — one of `English` or `繁體中文` (Traditional Chinese) — chosen per user account. The Locale affects **UI text only**: the song catalog, lyrics, and rendered audio/video output are always Traditional Chinese regardless of the Locale, because that is how the catalog and lyrics are stored.
_Avoid_: language, display language, translation

### Marketing

**Lead**:
An email address captured on the marketing site before signup, existing only in Brevo until converted to a User by signing up. A Lead is not an account — conversion is the act of signup. Whether an email belongs to a Lead or a registered User is never distinguishable from the client.
_Avoid_: contact, subscriber, prospect

**Changelog Entry**:
A reviewed bilingual update about a feature, fix, or catalog improvement available to Stream of Worship users, grouped by the month it became available.

**Changelog Source**:
A merged pull request or direct commit that a Changelog Entry cites; each source is considered at most once unless explicitly deferred.
_Avoid_: change, commit, item

**Changelog Checkpoint**:
The main commit through which Changelog Sources have been considered; sources after it are eligible for the next draft.
_Avoid_: cursor, marker

**Changelog Highlight**:
The single Changelog Entry featured on the webapp dashboard and the marketing landing page.
_Avoid_: featured entry, banner

### Catalog

**Song**:
A catalog entry scraped from sop.org containing the metadata of a hymn — title, composer, lyricist, album, musical key, and lyrics. A Song has no audio of its own.
_Avoid_: track, piece, hymn entry

**Recording**:
A hash-addressed audio file bound to a Song, carrying its analysis results (tempo, key, beats, sections), lyrics status, and R2 asset URLs. One Song may have many Recordings.
_Avoid_: track, audio, file

**Instrumental Stem**:
The vocal-free separation of a Recording's audio. The Standard Glue path requires it; a Recording without one cannot generate a Glue.
_Avoid_: backing track, karaoke track

**Vocal Stem**:
The isolated vocal separation of a Recording's audio, with or without its de-reverbed variant. Used by lyrics extraction and alignment.
_Avoid_: acapella, vocals track

**SongComponent**:
A detected structural segment of a Recording — such as a chorus, verse, or bridge — with per-segment musical features (BPM, key, energy) and an entry/exit role for transition planning. Admin-side only; users never interact with it directly.
_Avoid_: section, part, segment

**VocalPosture**:
A 3-value classification of a song component's lyrical addressee: "To God", "About God", "To Congregation". Admin-side only; persisted at the component and recording level but not surfaced in the webapp.
_Avoid_: voice, perspective, address

> Three "section" concepts exist in the codebase and are easily confused:
> - `Song.sections` — scraped lyric sections from sop.org (lyric structure).
> - `Recording.sections` — allin1 analysis section labels (audio structure boundaries).
> - `song_components` — fully-featured detected components with features and roles (the SongComponent above).

### Songset & Transitions

**Songset Item**:
One occurrence of a Song inside a Songset, with its own position, Recording choice, outgoing Transition settings, and optional Song Arrangement. The same Song may occupy several Items, each counting toward the Songset cap. The Item owns the Junction to its next visible Item.
_Avoid_: entry, row, track, clip

**Songset**:
An ordered list of Songset Items a user curates and renders into a seamless audio/video deliverable.
_Avoid_: playlist
_Avoid_: 詩歌集 (old mechanical zh-Hant UI term; replaced by 敬拜歌單 per docs/translation-guidelines.md)

**Transition**:
The changeover between adjacent songs in a Songset, controlled by five parameters: gapBeats, crossfadeEnabled, crossfadeDurationSeconds, keyShiftSemitones, and tempoRatio.
_Avoid_: crossfade, segue, bridge

**Junction**:
The boundary owned by an outgoing Songset Item and its next visible incoming Item. A Junction is addressed by the outgoing item's id; the last item has no Junction. Only an effective Glue changes a Junction's ordinary gap and crossfade.
_Avoid_: transition point, seam, boundary

**Glue**:
A generated instrumental segment that joins two arranged Songs or opens or closes a Songset. The user-facing terms are **Generated Transition** in English and **生成轉場** in Traditional Chinese.
_Avoid_: generated bridge, segue, fill

**Generated Transition Edge**:
An audio splice between a Generated Transition and the adjacent arranged Recording. A take at a Junction has two edges. A take at a Songset Intro or Outro has one edge next to its Recording.

**Edge Crossfade**:
The overlap and level treatment where a Generated Transition meets an arranged Recording. Each Junction has a separately adjustable crossfade into and out of the Generated Transition. A Songset Intro has one into its Recording and a Songset Outro has one into its Generated Transition. The length belongs to the location across changes of take.

**Glue Descriptor**:
The canonical content-addressed identity of one Junction's generation inputs: the v2 payload of model, prompt version, excerpt seconds, beats, incoming tempo, and both sides' Recording content hash and Arrangement Steps. Two Junctions with byte-identical canonical descriptor JSON share one descriptor key; titles, Lyrics, ids, locale, and labels never enter it.
_Avoid_: glue key, cache key, hash

**Glue Excerpt**:
A worker-built canonical 12 s (or shorter when the side is shorter) arranged audio slice of one Junction side, cached per user by its logical excerpt key. An excerpt is upload input for the generation provider, not a take.
_Avoid_: clip, sample, snippet

**Glue Take**:
The immutable audio result of a Glue Job. A take belongs to the Junction, Songset Intro, or Songset Outro that generated it. The user can listen to a stale take or delete its saved audio once it is no longer selected.
_Avoid_: generation, attempt

**Glue Job**:
One confirmed request to generate a Glue Take for a Junction, Songset Intro, or Songset Outro. A Glue Job has one generation mode, one quota reservation, one seed, and at most one resulting Glue Take. The allowance is consumed when a take becomes ready.

**Glue Slot**:
One of up to three places for an active generation or a retained ready Generated Transition Version at one Junction, Songset Intro, or Songset Outro. Failed or cancelled requests are dismissible history outside that limit.
_Avoid in UI_: slot

**Generated Transition Version**:
An active generation or ready Glue Take at one Junction, Songset Intro, or Songset Outro. A ready version has its own length in beats and becomes the selection when the user chooses **Use**.

**In-use Version**:
The version selected for Audition and Render. It must match the current songs and arrangement to render. **Turn off** clears the selection and retains the version.

**Songset Copy**:
An independent Songset created from another Songset's current state by Duplicate or Copy to my account. It carries the ordered Songset Items, chosen Recordings, Song Arrangements, Transition parameters, and the in-use Generated Transition at each Junction, Songset Intro, and Songset Outro. It does not carry render history, other retained Glue Takes, or share links.
_Avoid_: clone, fork, import

**Fast Generation**:
Generation through ElevenLabs. A failed request leaves the Fast allowance available.

**Standard Generation**:
Generation through Modal, with RunPod as a fallback. Each service receives at most one submission per request.

**Glue Completion Notice**:
An unread notice of a ready or failed generation that links to the affected target. Opening it clears the notice. The version or failure remains available at the target.

**Songset Intro**:
An optional generated instrumental immediately before the first Song Arrangement in a Songset. The Songset owns the setting and suspends it when its first item has no valid saved arrangement.

**Songset Outro**:
An optional generated instrumental immediately after the last Song Arrangement in a Songset. The Songset owns the setting and suspends it when its last item has no valid saved arrangement.

**First Lyrics Hold**:
The first arranged Song's opening lyric screen displayed from the start of the Songset Intro or a four-beat silent lead-in until the first sung line. It belongs to lyrics-video presentation.

**Provider Attempt**:
One service's work toward completing a Glue Job. A Glue Job may have several Provider Attempts and publishes the result of its first verified success.
_Avoid_: generation, task, request, paid job

**Seam Inpaint**:
Newly generated music that occupies the seam between two adjacent songs, produced by conditioning a music model on the recorded material immediately before and after that seam. A Seam Inpaint replaces the silent gap rather than fading one recording into the other, and leaves both songs' arranged material intact.
_Avoid_: AI transition, generated bridge, stitch, audio imprint

**Seam Fill**:
The audio that occupies the gap between two adjacent Songs in a rendered Songset. A Seam Fill is either real material taken from one of the two recordings (a Tail Extension) or newly generated music (a Seam Inpaint); it is not a fade between the Songs.
_Avoid_: bridge, transition bed, stitch

**Tail Extension**:
A Seam Fill made by continuing the outgoing Song's own recording past its arrangement cut, so the listener hears that Song finish rather than silence or new music.
_Avoid_: ring-out, outro pad, post-roll

**Boundary Key**:
The musical key a Song leaves through (its exit component) or arrives through (its entry component) — the transition between adjacent songs is judged on exit(A) vs entry(B), falling back to whole-Song key when a boundary component is missing.
_Avoid_: component key, per-section key

**Boundary BPM**:
The tempo at a Song's entry or exit component. Adjacent-song tempo compatibility (and the opener-floor / closer-ceiling checks) read these boundary values first, falling back to whole-song tempo.
_Avoid_: section BPM, per-segment tempo

**Energy Arc**:
The energy trajectory a Songset traces from opener to closer, judged ordinally against the other candidates in the pool (a Song arrives with its entry component's energy and leaves through its exit component's). The Energy Arc shapes intensity within the Worship Arc's phases; it never overrides the phase order.
_Avoid_: energy curve, dB arc

**Theme**:
A fixed 12-value vocabulary classifying a song's worship theme: 讚美, 感恩, 敬拜, 奉獻, 認罪, 差遣, 信心, 祈禱, 復興, 聖靈, 十字架, 跟隨. Each theme maps to a Worship Arc phase; a ThemeAnchor is the reference embedding used to classify a song's themes by cosine similarity. At the recording level, the theme is aggregated from component-level classifications (most frequent, with chorus-preference tie-breaking) and persisted as `recordings.theme`.
_Avoid_: tag, category, label

**Song Arrangement**:
A Songset Item's ordered, repeatable sequence of Arrangement Steps. An untouched item has no custom Song Arrangement; resetting restores the full Recording without creating a catalog Recording or reusable song variant.
_Avoid_: song version, section sequence

**Audition**:
Browser-built playback of a Songset timeline from saved or draft arrangements; used while editing and by the Listen action; loudness differs from a Render because no loudness normalization is applied.
_Avoid_: preview (unqualified), preview mix, client render

**Worship Playback**:
The two-screen controller experience for a completed Render, started from a Songset row's Worship action; distinct from the **Worship Page** at `/worship`, which lists Songsets.
_Avoid_: play, playback page

**Arrangement Step**:
One use of a detected Recording section in a Song Arrangement. Repeating a section creates another Step without increasing the Songset's song count. A Step carries an optional `manualBounds` marker when the user reviewed and accepted its bounds. A Songset-local inferred Intro is also a Step: it has a null section index, starts at zero, and ends at the first LRC timestamp. Both the inferred Intro and manual bounds belong only to the Songset Item and are never written to catalog Recording analysis.
_Avoid_: song version, section sequence

**Arrange Mode**:
The explicit state in which a Song Arrangement's Steps can be restructured — reordered, added, duplicated, removed, or re-bounded. Every other time the Arrangement Editor is read-only; leaving with unsaved changes asks to discard them.
_Avoid_: edit mode, locked arrangement

**Worship Arc**:
The fixed five-phase liturgy every Songset is constructed against: 讚美 (Call) → 感恩 (Thanksgiving) → 敬拜 (Worship) → 奉獻 (Response) → 差遣 (Commission). A Songset's songs are chosen to follow this arc. The arc is invariant; per-song-count templates select which phases appear (2 songs: Call→Response; 3: Call→Worship→Commission; 4: Call→Worship→Response→Commission; 5: full arc). Currently defined for 2-5 song sets.
_Avoid_: set list, service order, liturgy

### Render

**Render**:
The process of producing an audio (MP3) and/or video (MP4) deliverable with a chapters manifest from a Songset, stored in Cloudflare R2.
_Avoid_: export, encode, output

**Lyrics Video**:
The MP4 a Render produces: the Songset's audio with time-synced Lyrics and the current Song's title, an optional Title Card at the start, and a five-second end fade to blank.
_Avoid_: video render, karaoke video

**Title Card**:
The opening card of a Lyrics Video: a heading line plus optional body lines, either the user's custom text or, by default, the Songset name and its Song titles.
_Avoid_: intro slide, cover

**Safe Area**:
The top two-thirds of a Lyrics Video frame. Every drawn element (Lyrics, next-line preview, Song title, per-Song intro information, Title Card) stays inside it, because the lower third can be hidden on a projection screen.
_Avoid_: safe zone, margin, content box, lower third

**Next-line Preview**:
The upcoming Lyric line of a Lyrics Video, drawn smaller and dimmer beneath the sung line so the congregation can prepare. It is always shown inside the Safe Area and is never allowed to displace the sung line below legibility.
_Avoid_: subtitle, lookahead, upcoming line

**Video Template**:
A named colour scheme for a Lyrics Video: background, secondary text colour, and the highlight used for the current sung line (Midnight, Sanctuary, Still Waters, Daylight).
_Avoid_: theme, colour scheme, skin

### Projection

**Projection**:
The webapp's two-screen worship playback model: an operator controls playback on a controller screen while a synchronized lyrics video plays chrome-free on a second projection screen (a TV or projector) via the W3C Presentation API. Casting the lyrics video to the big screen is what lets worship flow without interruption.
_Avoid_: casting (generic), screen mirroring, chromecast, second screen

### Lyrics

**Lyrics**:
Time-synced lyrics for a Recording, with timestamps in [mm:ss.xx] format. The canonical version is curated by admins; users may create personal overrides.
_Avoid_: LRC, official LRC, synced lyrics

**Lyrics Feedback**:
A per-user signal about a Recording's Lyrics: positive (the user verifies the lyrics serve them) or negative with a reason from a fixed vocabulary — lyrics missing, timing wrong, text wrong, or other. One feedback per user per Recording; retractable and switchable by the user, resolvable by admins. Advisory input for curating the canonical Lyrics — it never changes pipeline state directly.
_Avoid_: report, complaint, vote, LRC feedback

**Lyrics Review**:
An admin's assessment of a Recording's canonical Lyrics against its audio, expressed through Lyrics Feedback. Reviewing does not edit the Lyrics or change the Recording's publication state.
_Avoid_: lyrics editing, approval, publication

**Gap Placeholder**:
An intentionally blank, timestamped Lyrics line marking a long instrumental passage (gap > 12 beats); rendered as a blank screen moment rather than lingering lyrics. Inserted deterministically after LLM correction (see ADR-0008) — the LLM never emits them.
_Avoid_: empty line, spacer

### Offline

**Offline**:
The device has no usable network path to the webapp's server — determined by connectivity state (see below), not merely by an interface being down. In Offline, playback and navigation serve from device-cached copies (artifact cache, document cache).
_Avoid_: airplane mode (that's one way to cause it), no internet (vague), disconnected (ambiguous)

**Offline Copy**:
A songset's media and chapters the user has downloaded for offline playback, created by Download for Offline and removed by Remove from offline. A copy can go stale when the songset renders again after the copy was made; Re-download for Offline refreshes it. Listed on the Worship page (`/worship`).
_Avoid_: cached songset, offline download (the action, not the thing), local copy

**Worship Page**:
The nav surface (`/worship`) listing every songset with a rendered lyrics video. Its default filter, Ready for Offline Worship, shows only songsets with an Offline Copy; the All toggle shows every rendered songset, each row carrying its own caching affordance (Download for Offline / Remove from offline). Also the app's offline redirect target and the controller's exit route.
_Avoid_: offline page, downloads page

**Connectivity**:
The app-level judgment of whether the server is reachable, maintained as a single shared state: `Online` (navigator.onLine true AND a health probe succeeds), `Offline` (navigator.onLine false — the OS verdict is definitive downward), or `Unknown` (probe in flight, never run, or inconclusive). Unknown is treated as Offline for all offline affordances (fail toward offline), with one deliberate exception: the controller's cache-first boot branch gates on definitive Offline only. Not the same as navigator.onLine, which reports interface state and can claim Online while Airplane-style no-route conditions persist.
_Avoid_: network status, online flag, navigator.onLine (implementation detail)

### User State

**Favorite**:
A song a user has marked as personally preferred via a toggle on the song, feeding the pool they build songsets from. Favoriting a song requires the song to be Completed; unfavoriting is free.
_Avoid_: like, save, starred, bookmark

**Completion**:
The state of a song whose user has heard at least 90% of its duration at any point. Permanent once earned, and the only prerequisite for Favoriting a song.
_Avoid_: listened, played, heard, watched
