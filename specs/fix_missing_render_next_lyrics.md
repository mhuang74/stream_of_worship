# Render the next-line preview on every lyric line

## Context

Since PR 357 introduced the projection safe area, a rendered Lyrics Video shows the next Lyric line
only when the sung phrase wraps to a single row. At 1080p with the L preset the lyric band is
`0.33h … 2/3h` = 356…720 = **364 px**, while a 2-row phrase plus a 1-row preview needs **505 px**, so
`render_lyrics` drops the preview. Song 祢的救恩 and 當祢走進我們當中 wrap every phrase to 2 rows, so
they never show a preview (verified frame-by-frame on render job `eiy_k-_Evxrj5bbQnuBdY`: 2398
sampled frames, preview band present only in 我揚聲敬拜, max ink bottom 668 px).

End state: every non-final, non-blank Lyric line renders its next line in the smaller, dimmer
preview type, with the sung line at the same height for the whole video, and nothing drawn below the
2/3 bottom.

Measured layout facts at 1080p / L (`base=64`, lyric `128 px`, preview line height `83 px`, preview
gap `90 px`):

| Block | Height | Fits 364 px band? |
|---|---|---|
| 1 sung row + 1 preview row | 339 | yes |
| 2 sung rows + 1 preview row | 505 | no → preview dropped |
| 2 sung rows + 2 preview rows | 588 | no → preview dropped |

## Decisions (fixed by the user; implement exactly)

1. **Lyric band grows upward.** Top = 15 % of the frame height, or clear of the Song title,
   whichever is lower; bottom stays `2/3 h`. At 1080p that is 162…720 (558 px available). At 720p
   the band top is 108 for preset M (372 px), and rises to 115 for L and 129 for XL so the title's
   ink never collides with the first lyric row.
2. **The whole block is fitted, not just the sung rows.** The sung font shrinks in 4 px steps from
   the lyric size down to the 48 px floor until sung rows + gap + preview rows fit the band. The
   preview is dropped only when the block still does not fit at the floor — the sung line always
   outranks it.
3. **Pinned top.** Every lyric block starts at the band top for the entire video, so the sung line
   never moves. Short phrases simply leave the lower part of the band empty. The only exception is
   a block taller than the band even without a preview: it rises above the band top (down to y=0)
   so that no ink ever crosses the 2/3 bottom.
4. **Preview type stays at the preset's base size** and wraps at **80 % of the sung block's width**
   (0.8 × 10 em), so it reads as the smaller line. At 720p with the L/XL presets the sung line may
   shrink below the preview size; that inversion is accepted rather than dropping the preview.

## Approach

### 1. Band constants (`delivery/render-worker/src/sow_render_worker/frame_renderer.py`, ~lines 40-60)

Delete `_LYRIC_TOP_FRACTION = 0.33` (no remaining production use; grep confirms only tests hardcode
0.33). Add next to `_CONTENT_BOTTOM_FRACTION`:

```python
#: Every lyric block starts here — just under the Song title — and never moves, so the
#: sung line's position is stable for the whole video.
_LYRIC_BAND_TOP_FRACTION = 0.15
#: The Song title's own band: drawn at this y at this fraction of the preset size. A lyric
#: block never starts closer than the gap below the title's ink.
_TITLE_Y = 50
_TITLE_FONT_SCALE = 0.8
_TITLE_LINE_HEIGHT_FACTOR = 1.1
_TITLE_LYRIC_GAP = 8
#: The next-line preview wraps at this fraction of the sung block's width, so it always
#: reads as the smaller line.
_LYRIC_PREVIEW_WIDTH_FRACTION = 0.8
```

### 2. Preview wrap width (`FrameRenderer.__init__`, ~lines 360-368)

Replace

```python
        (
            self._preview_target_width_px,
            self._preview_max_width_px,
        ) = self._line_width_limits(self.base_font_size)
```

with

```python
        self._preview_target_width_px = int(
            round(_LYRIC_PREVIEW_WIDTH_FRACTION * self._lyric_target_width_px)
        )
        _, self._preview_max_width_px = self._line_width_limits(self.base_font_size)
```

`_line_width_limits` stays as-is (still used for the lyric limits and the preview's hard cap).

### 3. Band helpers (`_lyric_band_bottom`, `_lyric_available_height`, new `_lyric_band_top`, ~lines 493-524)

```python
    def _lyric_band_top(self, height: int) -> int:
        """Top of the lyric band: 15 % of the frame, or clear of the Song title."""
        title_bottom = _TITLE_Y + math.ceil(
            self.base_font_size * _TITLE_FONT_SCALE * _TITLE_LINE_HEIGHT_FACTOR
        )
        return max(int(height * _LYRIC_BAND_TOP_FRACTION), title_bottom + _TITLE_LYRIC_GAP)

    def _lyric_band_bottom(self, height: int) -> int:
        return int(height * _CONTENT_BOTTOM_FRACTION)

    def _lyric_available_height(self, height: int) -> int:
        """Height of the band the whole lyric block — sung rows plus preview — fits in."""
        return self._lyric_band_bottom(height) - self._lyric_band_top(height)
```

### 4. Fit the whole block (`_fit_lyric_block`, ~lines 503-516)

New signature and body; the third element tells the caller whether the preview survived:

```python
    def _fit_lyric_block(
        self,
        height: int,
        text: str,
        preview_lines: tuple[str, ...] = (),
    ) -> tuple[int, tuple[str, ...], bool]:
        """Largest sung size whose whole block — sung rows plus preview — fits the band.

        Returns ``(font_size, sung_rows, include_preview)``. The sung line outranks the
        preview, so the preview is dropped only when even the 48 px floor cannot fit it.
        """
        available = self._lyric_available_height(height)
        preview_height = len(preview_lines) * self._preview_line_height()

        def block_height(rows: tuple[str, ...], size: int) -> int:
            gap = int(round(_LYRIC_PREVIEW_GAP_EM * size)) if preview_lines else 0
            return len(rows) * int(round(size * _LYRIC_LINE_SPACING)) + gap + preview_height

        size = self._lyric_font_size
        while True:
            lines = _wrap_lyric_text(
                text, size, self._lyric_target_width_px, self._lyric_max_width_px, self.font_family
            )
            if block_height(lines, size) <= available:
                return size, lines, bool(preview_lines)
            if size <= _LYRIC_MIN_FONT_SIZE:
                return size, lines, False
            size = max(_LYRIC_MIN_FONT_SIZE, size - _LYRIC_FONT_SHRINK_STEP)
```

### 5. Pinned top (`_lyric_block_top`, ~lines 518-524)

```python
    def _lyric_block_top(self, height: int, block_height: int) -> int:
        """Top of the lyric block: the band top for every phrase, raised only if the block
        is taller than the band, so no ink ever crosses the 2/3 bottom."""
        return max(
            0, min(self._lyric_band_top(height), self._lyric_band_bottom(height) - block_height)
        )
```

### 6. `render_lyrics` — both branches (`~lines 1042-1165`)

In the **blank-current-line** branch replace the block from `preview_lines = (` through
`next_top = top_y` with:

```python
            preview_lines = (
                self._wrapped_preview_lines(song_lyrics[next_index].text)
                if next_index >= 0 and preview_alpha > 0
                else ()
            )
            previous_lines: tuple[str, ...] = ()
            lyric_size = self._lyric_font_size
            include_preview = bool(preview_lines)
            if previous_index >= 0 and previous_alpha > 0:
                lyric_size, previous_lines, include_preview = self._fit_lyric_block(
                    height, song_lyrics[previous_index].text, preview_lines
                )

            gap = int(round(_LYRIC_PREVIEW_GAP_EM * lyric_size)) if include_preview else 0
            block_height = (
                len(previous_lines) * int(round(lyric_size * _LYRIC_LINE_SPACING)) + gap
            )
            if include_preview:
                block_height += len(preview_lines) * self._preview_line_height()
            top_y = self._lyric_block_top(height, block_height)

            next_top = top_y
```

and change its draw guard from `if preview_lines:` to `if include_preview:`.

In the **sung-line** branch replace the block from `preview_lines = (` through the end of the method
with:

```python
        preview_lines = (
            self._wrapped_preview_lines(next_line.text)
            if next_line is not None and next_alpha > 0 and has_lyric_content(next_line.text)
            else ()
        )
        lyric_size, current_lines, include_preview = self._fit_lyric_block(
            height, current_line.text, preview_lines
        )

        gap = int(round(_LYRIC_PREVIEW_GAP_EM * lyric_size)) if include_preview else 0
        block_height = len(current_lines) * int(round(lyric_size * _LYRIC_LINE_SPACING)) + gap
        if include_preview:
            block_height += len(preview_lines) * self._preview_line_height()
        top_y = self._lyric_block_top(height, block_height)

        next_top = self._render_lyric_lines(
            current_line.text,
            fade_alpha,
            self.template.highlight_color,
            draw,
            width,
            top_y,
            font_size=lyric_size,
        )
        if include_preview:
            self._render_next_lyric_preview(next_line, next_alpha, draw, width, next_top + gap)
```

Delete both now-obsolete `if preview_lines and not self._lyric_block_fits(...)` blocks and the two
comments beginning "The sung line is what matters; the next-line preview is the only expendable
row". `_lyric_block_fits` then has no production caller — delete it too (tests use
`_lyric_available_height` instead).

### 7. Title draw uses the constants (`_render_frame_impl`, ~lines 936-953)

`math.floor(self.base_font_size * 0.8)` becomes
`math.floor(self.base_font_size * _TITLE_FONT_SCALE)` and the draw position `(width // 2, 50)`
becomes `(width // 2, _TITLE_Y)`.

### 8. Update the tests that pin the old band top

`delivery/render-worker/tests/test_frame_renderer.py`:

- line ~1500 `lyric_top = int(img.height * 0.33)` → `lyric_top = renderer._lyric_band_top(img.height)`
- line ~1532 `lyric_top = int(1080 * 0.33)` → `lyric_top = renderer._lyric_band_top(1080)`
- lines ~1694-1695 `int(first.height * 0.33)` / `int(second.height * 0.33)` →
  `renderer._lyric_band_top(first.height)` / `renderer._lyric_band_top(second.height)`

`delivery/render-worker/tests/test_glue_journey.py`:

- lines ~644, 649, 650 `int(frame.height * 0.33)` etc. → `renderer._lyric_band_top(frame.height)` /
  `renderer._lyric_band_top(before.height)` / `renderer._lyric_band_top(at.height)`.

`delivery/render-worker/tests/test_safe_area_and_title_card.py`:

- Replace `LYRIC_BAND_TOP_1080 = int(1080 * 0.33)  # 356` with
  `LYRIC_BAND_TOP_1080 = int(1080 * _LYRIC_BAND_TOP_FRACTION)  # 162` and import
  `_LYRIC_BAND_TOP_FRACTION`, `_LYRIC_PREVIEW_WIDTH_FRACTION` from `sow_render_worker.frame_renderer`.
- `test_tall_block_drops_preview_and_stays_in_band` → rename
  `test_two_row_phrase_keeps_the_next_line_preview`; same input and XL renderer; unpack
  `size, current_rows, include_preview = renderer._fit_lyric_block(1080, lyrics[0].text, renderer._wrapped_preview_lines("下一句"))`,
  then assert `include_preview`, `len(_band_heights(rows)) == len(current_rows) + 1` (2 sung rows +
  1 preview row), and `max(rows) < SAFE_BOTTOM_1080`.
- `test_three_row_xl_line_shrinks_instead_of_overflowing`: change the input to a phrase long enough
  to wrap to 3 rows at XL (`"祢的話在我心使我腳步不偏離直到永遠阿們讚美"`), unpack the 3-tuple,
  keep `assert size < renderer._lyric_font_size`, `assert band == SAFE_BOTTOM_1080 - LYRIC_BAND_TOP_1080`,
  `assert min(rows) >= LYRIC_BAND_TOP_1080`, `assert max(rows) < SAFE_BOTTOM_1080`.
- `test_preview_dropped_when_band_is_full` → replace with
  `test_preview_dropped_only_when_the_floor_cannot_fit_it`: default preset, text `"字" * 200`, preview
  `("下一句",)`; assert `include_preview is False`, that the sung-only block still fits
  (`len(lines) * int(round(size * 1.3)) <= renderer._lyric_available_height(1080)`), and render the
  frame to assert `max(_glyph_rows(img, bg)) < SAFE_BOTTOM_1080`.

Add these tests to the same file (class `TestLyricSafeArea`):

- `test_next_line_preview_wraps_at_eighty_percent_of_sung_width`: default renderer;
  `assert renderer._preview_target_width_px == int(round(_LYRIC_PREVIEW_WIDTH_FRACTION * renderer._lyric_target_width_px))`
  and `assert len(renderer._wrapped_preview_lines("字" * 15)) == 1`.
- `test_lyric_top_is_pinned_across_short_and_long_phrases`: default renderer, lyrics
  `[(0.0, "敬拜耶穌"), (3.0, "萬膝都要跪拜 萬口都要承認")]`, render at t=1 and t=4 into blank images
  via `renderer.render_lyrics(...)`, compute `_glyph_rows` for each and split into bands; assert the
  first band of both frames starts at `renderer._lyric_band_top(1080)` (±2 px) — the sung block does
  not move between a 1-row and a 2-row phrase.
- `test_next_line_preview_rendered_for_two_row_phrases` (the regression): 1080p, preset L, lyrics
  `[(0.0, "黑夜籠罩 似乎不見光 陰間繩索纏繞著我們"), (4.0, "求祢睜眼看 側耳聽禱告 祢百姓在這裡祈求")]`;
  render at t=1; assert `include_preview` from
  `_fit_lyric_block(1080, current, renderer._wrapped_preview_lines(next))`, assert
  `len(_band_heights(rows)) == len(sung_rows) + len(renderer._wrapped_preview_lines(next))` (2 sung
  rows + 2 preview rows at 1080p/L, i.e. the block that used to be dropped), and
  `max(rows) < SAFE_BOTTOM_1080`.

### 9. Record the decision

Create `docs/adr/0020-lyric-preview-always-visible.md` (single paragraph, repo ADR style):

> # Lyrics always show the next line
>
> A Lyrics Video always draws the next Lyric line in the smaller, dimmer preview type: the lyric
> block starts just under the Song title (15 % of the frame height) and the whole block — sung rows
> plus preview rows — is fitted into the top-two-thirds Safe Area by shrinking the sung type to a
> 48 px floor, with the preview wrapping at 80 % of the sung block's width. PR 357 kept the block
> inside the Safe Area by dropping the preview whenever a phrase wrapped to two rows, which removed
> the preview from every line of songs whose phrases wrap (measured on songset 2ZV5SHjAzw7ceJE-nREs2
> at 1080p/L); pinning the block to the old one-third anchor instead would have shrunk the sung line
> to 84 px or below, smaller than the preview's own 64 px, so the block anchors under the title and
> never moves within a video.

Add a glossary entry to `CONTEXT.md` under `### Render`, after **Safe Area**:

```md
**Next-line Preview**:
The upcoming Lyric line of a Lyrics Video, drawn smaller and dimmer beneath the sung line so the
congregation can prepare. It is always shown inside the Safe Area and is never allowed to displace
or shrink the sung line below legibility.
_Avoid_: subtitle, lookahead, upcoming line
```

## Critical files & anchors

| File | Anchor | Why |
|---|---|---|
| `delivery/render-worker/src/sow_render_worker/frame_renderer.py` | `_LYRIC_TOP_FRACTION` (line ~46), `__init__` preview limits (~360), `_fit_lyric_block`/`_lyric_block_top`/`_lyric_available_height` (~493-524), `render_lyrics` (~1042-1165), title draw in `_render_frame_impl` (~936-953) | the whole change |
| `delivery/render-worker/tests/test_safe_area_and_title_card.py` | `TestLyricSafeArea` (line 57-127) | assertions that encode the old preview-dropping policy |
| `delivery/render-worker/tests/test_frame_renderer.py` | lines 1500, 1532, 1694-1695 | `0.33` used as a proxy for the band top |
| `delivery/render-worker/tests/test_glue_journey.py` | lines 644-650 | same proxy |
| `docs/adr/0019-lyrics-video-safe-area-and-end-fade.md` | lines 1-3 | decision being revised (leave the file untouched; 0020 records the reversal) |

## Verification

Prerequisite for the layout script: the Lambda image copies `delivery/render-worker/fonts/` to
`/usr/share/fonts/truetype/vendor/`, which does not exist on a dev host. Point the renderer at the
repo fonts in the script with
`frame_renderer.FONT_FAMILY_PATHS["lxgw_wenkai_tc"] = [str(Path("delivery/render-worker/fonts/LXGWWenKaiTC-Regular.ttf").resolve())]`
followed by `frame_renderer._load_font.cache_clear()`.

1. **Targeted suites** (from `delivery/render-worker`):
   `uv run --extra dev pytest tests/test_safe_area_and_title_card.py tests/test_frame_renderer.py tests/test_glue_journey.py -v`
   → all pass; the new regression tests fail on the pre-change code (preview band absent for a 2-row
   phrase) and pass after.
2. **Full worker suite** (from `delivery/render-worker`): `uv run --extra dev pytest tests/ -v`
   → passes, including `tests/test_video_end_fade_e2e.py` (real FFmpeg encode through the changed
   layout).
3. **Real-songset proof** (throwaway heredoc script, delete nothing from the repo; run from the repo
   root with `PYTHONPATH=delivery/render-worker/src`). Fetch the three LRCs from R2 keys
   `f8cfc4464e96/lyrics.lrc`, `50f6419044cb/lyrics.lrc`, `863331f713b5/lyrics.lrc` (bucket in
   `SOW_R2_BUCKET`, credentials in `SOW_R2_*`), parse them with
   `sow_render_worker.lrc_parser.parse_lrc`, and for each line build the `GlobalLRCLine` list the
   player would show. With
   `FrameRenderer(VIDEO_TEMPLATES["midnight"], font_size_preset="L", font_family="lxgw_wenkai_tc")`
   call `render_lyrics(...)` on a blank 1920×1080 image for every line and assert per song:
   - every frame's ink bottom < 720 and its first band starts at `renderer._lyric_band_top(1080)` = 162;
   - every non-final non-blank line keeps its preview: the number of ink bands equals
     `len(_fit_lyric_block(1080, text, preview_rows)[1]) + len(preview_rows)` (print per-song counts;
     the expected outcome is every line of all three songs, including 祢的救恩 and
     當祢走進我們當中, which show none today);
   - the sung font stays at 128 px except the lines whose next phrase wraps to two preview rows
     (116 px).
   Then write two PNGs (one 祢的救恩 line, one 當祢走進我們當中 line) and view them: sung rows plus a
   dimmer preview row, all above the 2/3 line, slate `#101827` background.
4. **Default config sanity** (720p / M, the app defaults, no font monkeypatch needed beyond step 3's):
   same script with `resolution=(1280, 720), font_size_preset="M"` → zero dropped previews, ink
   bottom < 480, band top 108.
5. After the change, run `graphify update .` from the repo root (AGENTS.md requirement).

## Assumptions & contingencies

- The preview stays at the preset's base size, so at 720p with L/XL the sung line can end up smaller
  than the preview (17 of 31 lines at 720p/XL). This is accepted; if a later review rejects it, the
  fallback is to drop the preview only on those lines by stopping the shrink at `base_font_size`
  instead of 48 — a two-line change in `_fit_lyric_block`'s floor.
- If `uv run --extra dev pytest` cannot resolve fonts in the sandbox, the layout numbers shift by a
  few px (Noto Serif CJK fallback keeps 1 em CJK advance), but every assertion above is written as a
  relation, not a pixel constant, except `_lyric_band_top` (162 at 1080p, arithmetic) and the 80 %
  preview width (arithmetic).
- The 2/3 bottom stays a hard rule for every state, including `render_held_lyric`, the intro
  information block and the title card; only lyric placement changed, so their existing tests are
  expected to keep passing unchanged.
