# Stream of Worship Webapp Changelog

What's new in Stream of Worship and the song catalog, starting with the first webapp version in May 2026.

## December 2026

### Features

- **Smoother Generated Transitions.** Choose a 30 ms or 120 ms crossfade wherever a Generated Transition meets a song. Between songs, you can set the entrance and exit separately. Audition, transition previews, and new renders use the same fades and level matching. [#385](https://github.com/mhuang74/stream_of_worship/pull/385)

### Content updates

- **Restored instrumental and vocal audio.** Restored missing instrumental or vocal audio for 16 verified recordings and 182 recordings under review. The instrumental audio supports Standard Generated Transitions. [#382](https://github.com/mhuang74/stream_of_worship/pull/382) [#370](https://github.com/mhuang74/stream_of_worship/pull/370)

## November 2026

### Features

- **Arrange songs section by section.** Use **Arrange** to add, trim, reorder, or repeat verses, choruses, and other sections. Preview your cuts and the handoff to neighboring songs before rendering. You can also add the same song more than once or duplicate an item with its arrangement. [#289](https://github.com/mhuang74/stream_of_worship/pull/289) [#291](https://github.com/mhuang74/stream_of_worship/pull/291) [#324](https://github.com/mhuang74/stream_of_worship/pull/324)
- **Hear the whole songset before rendering.** Open **Listen** to audition your arrangements and transitions in the browser. Seek by song and follow lyrics grouped by section. Open **Worship** to play a completed render. [#301](https://github.com/mhuang74/stream_of_worship/pull/301)
- **Generated Transitions.** Add a short instrumental passage between the sections you’ve arranged, so the music keeps flowing when you trim one song’s outro and skip the next song’s intro. You can also add a **Songset Intro** or **Songset Outro** where enabled. Pick a length in beats, preview versions with nearby audio, and choose which version to use. Generation can run in the background, and the Inbox tells you when a version is ready or a request fails. [#325](https://github.com/mhuang74/stream_of_worship/pull/325) [#348](https://github.com/mhuang74/stream_of_worship/pull/348) [#356](https://github.com/mhuang74/stream_of_worship/pull/356) [#363](https://github.com/mhuang74/stream_of_worship/pull/363)
- **More options for lyrics videos.** Choose from Midnight, Sanctuary, Still Waters, and Daylight. Title cards support multiple lines and 5-, 10-, or 15-second durations. Videos leave the lower third clear for projection and fade to a blank screen at the end. An arranged opening can show the first lyric during the generated intro or a four-beat silent lead-in. [#326](https://github.com/mhuang74/stream_of_worship/pull/326) [#356](https://github.com/mhuang74/stream_of_worship/pull/356) [#357](https://github.com/mhuang74/stream_of_worship/pull/357)

### Bug fixes

- **Arrangement fixes on mobile.** Kept arrangement controls reachable on phones, stopped the lyrics from pulling the editor away from where you were reading, and fixed missing pickup lines at some section starts. [#310](https://github.com/mhuang74/stream_of_worship/pull/310)
- **Lyrics video timing fixes.** Fixed transition markers drifting out of sync when a render begins with a title card. Restored the upcoming lyric in rendered videos and added an ellipsis when title-card text is cut short. [#330](https://github.com/mhuang74/stream_of_worship/pull/330) [#358](https://github.com/mhuang74/stream_of_worship/pull/358) [#362](https://github.com/mhuang74/stream_of_worship/pull/362)
- **Transition retries and Inbox fixes.** Made failed transition requests easier to retry and kept the arrangement editor open while changing transition settings. Fixed Inbox navigation so notices open the right part of the songset, and added individual dismissal. [#331](https://github.com/mhuang74/stream_of_worship/pull/331) [#365](https://github.com/mhuang74/stream_of_worship/pull/365) [#366](https://github.com/mhuang74/stream_of_worship/pull/366) [#372](https://github.com/mhuang74/stream_of_worship/pull/372)

### Content updates

- **Arrangement for 26 more recordings.** Repaired timed section data so **Arrange** became available for 26 more existing recordings, including 這是耶和華所定日子 and 愛的約定. [#292](https://github.com/mhuang74/stream_of_worship/pull/292)

## October 2026

### Features

- **Discover songs from Listen.** Search the catalog and load more keyword results, revisit **Songs in My Songsets**, or browse **Discovery** for songs the community is using. Select several Favorites at once to start a new songset. [#257](https://github.com/mhuang74/stream_of_worship/pull/257)
- **Clearer lyrics and feedback.** Add an optional note when reporting a lyrics problem. Long Chinese lyrics now wrap at phrase boundaries where possible, keeping the text size consistent across typical lines. [#262](https://github.com/mhuang74/stream_of_worship/pull/262) [#274](https://github.com/mhuang74/stream_of_worship/pull/274)

### Bug fixes

- **Lyrics panel fixes.** Kept the lyrics panel open while you interact with other controls or open the feedback dialog. Resolved reports clear from the lyrics view. [#256](https://github.com/mhuang74/stream_of_worship/pull/256) [#263](https://github.com/mhuang74/stream_of_worship/pull/263)

### Content updates

- **More lyrics organized by section.** Added section-organized lyric text for 128 catalog recordings under review and rebuilt it for 212 more. Newly generated lyrics remain playable during review and earn the **Verified** badge after approval. [#241](https://github.com/mhuang74/stream_of_worship/pull/241) [#270](https://github.com/mhuang74/stream_of_worship/pull/270)

## September 2026

### Features

- **Worship offline.** Find songsets on the **Worship** page and download completed audio or video renders for offline playback. Shared songsets also gained support for audio-only playback and offline downloads. [#209](https://github.com/mhuang74/stream_of_worship/pull/209) [#216](https://github.com/mhuang74/stream_of_worship/pull/216) [#217](https://github.com/mhuang74/stream_of_worship/pull/217)
- **Follow lyrics and manage songsets.** Follow the active line in the lyrics panel or report missing, mistimed, or incorrect lyrics from the player. Rename a songset directly in its editor and see worship themes beneath its name. [#189](https://github.com/mhuang74/stream_of_worship/pull/189) [#196](https://github.com/mhuang74/stream_of_worship/pull/196) [#200](https://github.com/mhuang74/stream_of_worship/pull/200) [#201](https://github.com/mhuang74/stream_of_worship/pull/201)

### Bug fixes

- **Better fullscreen playback on phones.** Improved fullscreen playback on phones with tap-to-show controls and a rotation hint. Lyrics scroll a page at a time when the active line leaves the visible area. [#191](https://github.com/mhuang74/stream_of_worship/pull/191) [#225](https://github.com/mhuang74/stream_of_worship/pull/225)

### Content updates

- **Taiwanese wording and timed lyrics.** Refreshed Traditional Chinese wording throughout the app for readers in Taiwan. New timed lyrics can clear the screen during long instrumental breaks. [#192](https://github.com/mhuang74/stream_of_worship/pull/192) [#199](https://github.com/mhuang74/stream_of_worship/pull/199)

## August 2026

### Features

- **Favorites and faster songset lookup.** Save familiar songs to **Favorites** and find them at the top of the song picker. Open lyrics from the player, find which songsets already contain the current song, or search your songset list directly. [#136](https://github.com/mhuang74/stream_of_worship/pull/136) [#137](https://github.com/mhuang74/stream_of_worship/pull/137) [#141](https://github.com/mhuang74/stream_of_worship/pull/141)
- **Language, dashboard, and account updates.** Switch the webapp between English and Traditional Chinese. The dashboard brings your recent songsets, favorites, and community songs together. Account settings gained email verification and password reset. [#144](https://github.com/mhuang74/stream_of_worship/pull/144) [#146](https://github.com/mhuang74/stream_of_worship/pull/146) [#165](https://github.com/mhuang74/stream_of_worship/pull/165)

### Bug fixes

- **Search and playback fixes.** Returning from a songset restores your previous search and page. Opening the worship controller stops the song already playing in the player bar. [#145](https://github.com/mhuang74/stream_of_worship/pull/145) [#147](https://github.com/mhuang74/stream_of_worship/pull/147)

### Content updates

- **Worship themes and album names.** Added worship-theme labels to songs and songsets, with a multi-select **Theme** filter in the song picker. The songset editor also shows album names. [#148](https://github.com/mhuang74/stream_of_worship/pull/148) [#159](https://github.com/mhuang74/stream_of_worship/pull/159) [#161](https://github.com/mhuang74/stream_of_worship/pull/161)

## July 2026

### Features

- **Search by musical key and tempo.** Filter song searches by multiple musical keys and tempo ranges. Album series sort numerically, making related albums easier to find. [#125](https://github.com/mhuang74/stream_of_worship/pull/125) [#128](https://github.com/mhuang74/stream_of_worship/pull/128) [#131](https://github.com/mhuang74/stream_of_worship/pull/131)

### Content updates

- **More playable recordings and clearer keys.** Opened browsing and playback to recordings with lyrics still under review and marked reviewed recordings **Verified**. Improved the musical key shown for songs and flagged cases where the catalog and recording analysis disagree. [#124](https://github.com/mhuang74/stream_of_worship/pull/124) [#126](https://github.com/mhuang74/stream_of_worship/pull/126)

## June 2026

### Features

- **Share a live songset link.** Share a live, read-only link to a songset. People with the link can open the current songset and play its latest completed render. [#91](https://github.com/mhuang74/stream_of_worship/pull/91) [#93](https://github.com/mhuang74/stream_of_worship/pull/93)
- **Chromecast and more render options.** Project lyrics videos through Chromecast and control playback from your device. Re-render a songset with new settings, compare them with the previous render, and choose from four video font styles. [#84](https://github.com/mhuang74/stream_of_worship/pull/84) [#85](https://github.com/mhuang74/stream_of_worship/pull/85) [#95](https://github.com/mhuang74/stream_of_worship/pull/95) [#117](https://github.com/mhuang74/stream_of_worship/pull/117)

### Bug fixes

- **Search and projection fixes.** Improved Chinese keyword matches and the order of **Describe** search results. Fixed shared playback and kept seeking in sync between the controller and the projection screen. [#87](https://github.com/mhuang74/stream_of_worship/pull/87) [#92](https://github.com/mhuang74/stream_of_worship/pull/92) [#100](https://github.com/mhuang74/stream_of_worship/pull/100) [#119](https://github.com/mhuang74/stream_of_worship/pull/119) [#121](https://github.com/mhuang74/stream_of_worship/pull/121)
- **Better lyric timing and render errors.** Preserved timed gaps between lyrics, smoothed lyric fades, and showed the reason when a render failed. [#106](https://github.com/mhuang74/stream_of_worship/pull/106) [#107](https://github.com/mhuang74/stream_of_worship/pull/107) [#111](https://github.com/mhuang74/stream_of_worship/pull/111)

## May 2026

### Features

- **First webapp version.** Build a songset in your browser, drag songs into order, adjust and preview transitions, and render a continuous MP3 or synced lyrics video. Control projection from your phone and save completed renders for offline use. [#65](https://github.com/mhuang74/stream_of_worship/pull/65) [#66](https://github.com/mhuang74/stream_of_worship/pull/66)
- **Downloads, title cards, and song discovery.** Download audio or video from the songset menu, add custom title-card lines, and use **Describe** to find songs by theme or idea with matching lyric excerpts. [#70](https://github.com/mhuang74/stream_of_worship/pull/70) [#76](https://github.com/mhuang74/stream_of_worship/pull/76)

### Bug fixes

- **Early playback and render fixes.** Fixed title-card and lyric timing, restored offline downloads, and prevented duplicate render requests from repeated taps. [#69](https://github.com/mhuang74/stream_of_worship/pull/69) [#72](https://github.com/mhuang74/stream_of_worship/pull/72) [#80](https://github.com/mhuang74/stream_of_worship/pull/80)
