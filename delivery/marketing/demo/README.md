# Marketing demo production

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
