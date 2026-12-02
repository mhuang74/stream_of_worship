# 0022. Share Generated Transition edge treatment between Audition and Render

**Status** Accepted

Staged Generated Transition takes can meet their arranged Recordings at different levels or with audible cuts. The listening review found that a 30 ms equal-power overlap with two-sided level matching improved the average rating from 2.63/5 to 4.38/5. A 120 ms overlap worked better at one Outro and rushed one Intro, so each edge has its own control.

Audition, including Generated Transition Preview, and new Renders apply the same versioned treatment to adjacent arranged clips. Version 1 measures up to 200 ms of stereo audio on each side. When both sides measure at least −50 dBFS, it splits the difference with a 6 dB cap per side and tapers the adjustment back to unity over up to 750 ms. Each side reserves at most half of the adjacent clip and excludes any region already reserved for an ordinary crossfade. The selected 30 or 120 ms overlap must fit in full. Otherwise the treatment applies up to 10 ms of linear ramps at the splice. A stereo-linked peak guard applies within the replacement PCM patch.

The actual overlap shortens the timeline. Two 120 ms overlaps at a Junction bring the incoming Recording forward by 240 ms. Lyrics, chapters, and seek positions follow those shifted clips. Preview includes the full audio span. Transition graphics use the interval between the overlaps. Title Card and Outro lyric holds use their existing rules. The worker mixes the patches before loudness normalization so the MP3 and Lyrics Video share one mix.

The Songset stores edge lengths in JSONB. The Intro and Outro settings belong to the Songset. Junction settings follow the outgoing Songset Item when the take changes. Missing settings resolve to 30 ms. Edits to in-use edges mark the Render stale through the Songset-level timestamp and leave the Item timestamps used by queued snapshots intact. A Render freezes the treatment version, applicable edge lengths, and staged audio in its existing snapshot. The worker uses the original hard splices for snapshots without version fields. The chapters manifest records the treatment version so rendered playback can use the right timeline when deriving Section Labels.

Apply migration 0036 and deploy the compatible Render worker before the web app writes version 1 snapshots. The production deploy workflow already waits for the worker update before deploying the web app. Listen to the production-staged ElevenLabs and SimDPS comparison clips and measure preparation on mobile Safari, Android Chrome, and the Render worker before rollout.
