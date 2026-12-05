# Marketing demo production

## Webapp demo

The browser recording uses **Friday Worship - Arranged** (`2ZV5SHjAzw7ceJE-nREs2`). Film the catalog and Arrangement Step edits on a disposable Songset. Open the original Songset to show the selected four-beat Generated Transition from **我揚聲敬拜** to **祢的救恩**. Use the selected version’s **Preview** to capture the outgoing bridge, the 3.62-second transition, and the incoming pre-chorus with their synchronized playhead. Open **Worship** on the original Songset and use its completed three-song Lyrics Video for the full-screen ending. Set the webapp language to English or Traditional Chinese before recording each cut, and keep the account controls out of the recording.

The English audition uses ElevenLabs voice `49GHemjSs7Dp4fi77m6O` on the opening and transition scenes. Listen to those clips before recording the other English lines. Traditional Chinese uses the animation’s Taiwanese Mandarin narrator and cached takes with a new opening for the songs featured here. The renderer reads character timestamps from the [ElevenLabs speech timing API](https://elevenlabs.io/docs/api-reference/text-to-speech/convert-with-timestamps) and converts them to WebVTT cues.

```sh
uv run delivery/marketing/demo/render_webapp.py --audition --output /tmp/sow-webapp-audition
```

Edit the footage into the following files under each locale in a local footage directory. The cuts total 66 seconds. Include the existing call to action over the fullscreen lyrics in the closing clip.

| Source | Duration | Footage |
| --- | ---: | --- |
| `catalog.mp4` | 12 s | Pick both songs on the disposable Songset. |
| `repeat.mp4` | 10 s | Duplicate the bridge and save. |
| `trim.mp4` | 9 s | Remove the steps before the pre-chorus and save. |
| `transition.mp4` | 10 s | Show the selected version and its Preview button. |
| `handoff.mp4` | 11 s | Keep the real Preview audio and playhead in sync at normal speed. |
| `tv.mp4` | 10 s | Open Worship and play the completed Lyrics Video. |
| `close.mp4` | 4 s | Continue full-screen lyrics with the call to action. |
| `poster.png` | | Use a legible frame from the Arrangement Editor. |

```sh
uv run delivery/marketing/demo/render_webapp.py --footage /tmp/sow-webapp-footage --locale en
uv run delivery/marketing/demo/render_webapp.py --footage /tmp/sow-webapp-footage --locale zh-Hant
```

The final encode uses 1280 × 720 H.264 with AAC and checks the 8 MB cap. Only the handoff clip contributes source audio. Listen through that passage at normal speed and verify that the captions and playhead stay in sync. The release files use the `webapp-en` and `webapp-zh-Hant` stems under `../public/demo/`. Keep raw footage, ElevenLabs takes, and credentials outside the static export.

## Animated overview

[Storyboard](storyboard.json) holds the shared 54-second timeline, both localized scripts, and the original Traditional Chinese lyrics for the TV scene. [Motion graphics](motion.py) draw the catalog, arrangement controls, transition, and TV scene. [Score](music.py) contains the original piano and bell parts. The handoff changes parts at the same times the preview playhead crosses the section boundaries.

From the repository root, install the workspace packages with `pnpm install`. The render also needs `uv`, FFmpeg with libx264 and AAC, Fontconfig, and Noto Sans CJK TC. It reads Geist from the marketing package. Narration uses ElevenLabs Multilingual v2 with [Talia](https://elevenlabs.io/docs/help-center/product/voices/my-voices/what-are-default-voices) and [Yu’s Mandarin voice](https://www.reddit.com/r/ElevenLabs/comments/1hzpuer/new_to_community_sharing_my_taiwanese_accent_voice/).

```sh
# Audition both voices before publishing. This requires Text to Speech access.
uv run delivery/marketing/demo/render.py --audition --output /tmp/sow-demo-review

# Render the narrated videos, captions, and posters for the static export.
uv run delivery/marketing/demo/render.py
```

The renderer reads `ELEVENLABS_API_KEY` from `/opt/sow/.env`. It caches each voice take and its character timing under `~/.cache/sow-demo`. Pass `--mandarin-voice VOICE_ID` for a different Taiwanese Mandarin voice and `--cache PATH` to choose a different cache. The source and static export contain no credentials. To check edits locally, pass `--draft --output /tmp/sow-demo-draft` for a watermarked cut with music and provisional captions, or `--narration-only --output /tmp/sow-demo-review` for the voiced mixes and captions without video.

Publication assets go in `../public/demo/` as `en` and `zh-Hant`. Each locale has a 1280 × 720 H.264/AAC MP4, a WebVTT caption track based on actual narration timing, and a WebP poster. The render checks the 8 MB limit per video. After rendering, review both cuts with sound and captions, then build the marketing site and verify playback on both exported landing pages.
