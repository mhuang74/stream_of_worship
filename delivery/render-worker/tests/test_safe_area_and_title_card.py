"""Acceptance tests: the projection safe area and the title card layout."""

from __future__ import annotations

from PIL import Image, ImageDraw

from sow_render_worker.frame_renderer import (
    VIDEO_TEMPLATES,
    FrameRenderer,
    TitleCardConfig,
    _CONTENT_BOTTOM_FRACTION,
)

SAFE_BOTTOM_1080 = int(1080 * _CONTENT_BOTTOM_FRACTION)  # 720
LYRIC_BAND_TOP_1080 = int(1080 * 0.33)  # 356


def _ink_bbox(img: Image.Image) -> tuple[int, int, int, int] | None:
    background = Image.new("RGB", img.size, img.getpixel((0, 0)))
    from PIL import ImageChops

    return ImageChops.difference(img, background).getbbox()


def _glyph_rows(img: Image.Image, bg: tuple[int, int, int]) -> list[int]:
    return [
        y
        for y in range(img.height)
        if any(img.getpixel((x, y)) != bg for x in range(0, img.width, 4))
    ]


def _band_heights(rows: list[int]) -> list[int]:
    bands: list[list[int]] = []
    for y in rows:
        if bands and y - bands[-1][-1] == 1:
            bands[-1].append(y)
        else:
            bands.append([y])
    return [len(band) for band in bands]


def _make_lyrics(pairs):
    from sow_render_worker.lrc_parser import GlobalLRCLine

    return [
        GlobalLRCLine(
            text=text, local_time_seconds=time, global_time_seconds=time, item_id="1"
        )
        for time, text in pairs
    ]


def _card(lines: tuple[str, ...]) -> TitleCardConfig:
    return TitleCardConfig(
        enabled=True,
        duration_seconds=5.0,
        lines=lines,
        total_duration_seconds=180.0,
    )


class TestLyricSafeArea:
    def test_lyric_block_never_below_two_thirds(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics([(0.0, "祢的話在我心  使我腳步不偏離"), (3.0, "下一句")])
        img = Image.new("RGB", (1920, 1080), bg)

        renderer.render_lyrics(lyrics, 1.0, ImageDraw.Draw(img), 1920, 1080)

        rows = _glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        assert max(rows) < SAFE_BOTTOM_1080

    def test_tall_block_drops_preview_and_stays_in_band(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset="XL")
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics(
            [
                (0.0, "祢的話在我心  使我腳步不偏離"),
                (3.0, "下一句"),
            ]
        )
        img = Image.new("RGB", (1920, 1080), bg)

        renderer.render_lyrics(lyrics, 1.0, ImageDraw.Draw(img), 1920, 1080)

        rows = _glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        assert max(rows) < SAFE_BOTTOM_1080
        # Only the sung line's rows survive: the preview was the expendable row.
        current_rows = renderer._fit_lyric_block(1080, lyrics[0].text)[1]
        assert len(current_rows) == 2
        assert len(_band_heights(rows)) == len(current_rows)

    def test_three_row_xl_line_shrinks_instead_of_overflowing(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset="XL")
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics([(0.0, "祢的話在我心使我腳步不偏離直到永遠")])
        img = Image.new("RGB", (1920, 1080), bg)

        renderer.render_lyrics(lyrics, 1.0, ImageDraw.Draw(img), 1920, 1080)

        rows = _glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        assert min(rows) >= LYRIC_BAND_TOP_1080
        assert max(rows) < SAFE_BOTTOM_1080
        size, lines = renderer._fit_lyric_block(1080, lyrics[0].text)
        assert size < renderer._lyric_font_size
        # The XL size really would have overflowed the band, so the shrink is what fits it.
        xl_rows = renderer._wrapped_lyric_lines(lyrics[0].text)
        band = renderer._lyric_available_height(1080)
        assert band == SAFE_BOTTOM_1080 - LYRIC_BAND_TOP_1080
        assert len(xl_rows) * int(round(renderer._lyric_font_size * 1.3)) > band
        assert len(lines) * int(round(size * 1.3)) <= band

    def test_preview_dropped_when_band_is_full(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset="XL")
        # A 2-row sung line plus a preview exceeds the 364 px band at XL.
        text = "祢的話在我心使我腳步不偏離"
        size, lines = renderer._fit_lyric_block(1080, text)
        block = len(lines) * int(round(size * 1.3)) + int(
            round(0.7 * size)
        ) + renderer._preview_line_height()
        assert block > renderer._lyric_available_height(1080)


class TestTitleCardSafeArea:
    def test_title_card_respects_six_percent_margins(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        heading = "主日敬拜讚美之泉詩歌集年度感恩聚會特別篇"  # 20 CJK chars
        img = renderer.render_title_card(_card((heading, "歌曲一")))

        bbox = _ink_bbox(img)
        assert bbox is not None
        left, top, right, bottom = bbox
        side = int(1920 * 0.06)
        assert left >= side - 2
        assert right <= 1920 - side + 2
        assert bottom < SAFE_BOTTOM_1080
        band_top = int(1080 * 0.06)
        band_bottom = SAFE_BOTTOM_1080 - band_top
        centre = (top + bottom) / 2
        assert abs(centre - (band_top + band_bottom) / 2) < 40

    def test_title_card_long_entry_wraps_at_body_size(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        body = "祢的慈愛比生命更好我要一生一世讚美祢直到萬代永不止息哈利路亞"
        img = renderer.render_title_card(_card(("標題", body)))

        rows = _glyph_rows(img, bg)
        heights = _band_heights(rows)
        assert len(heights) >= 3  # heading + at least two body rows
        body_height = heights[-1]
        for height in heights[1:]:
            assert abs(height - body_height) <= 4
        # Body type was not shrunk to make the long entry fit.
        assert body_height > 20

    def test_title_card_blank_entry_adds_spacing(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        plain = renderer.render_title_card(_card(("標題", "內容")))
        spaced = renderer.render_title_card(_card(("標題", "", "內容")))

        plain_rows = _glyph_rows(plain, bg)
        spaced_rows = _glyph_rows(spaced, bg)
        assert len(_band_heights(plain_rows)) == 2
        assert len(_band_heights(spaced_rows)) == 2
        body_height = _band_heights(spaced_rows)[-1]
        plain_gap = _band_gap(plain_rows)
        spaced_gap = _band_gap(spaced_rows)
        assert spaced_gap > plain_gap
        assert spaced_gap - plain_gap >= body_height

    def test_title_card_overflow_never_draws_in_the_lower_third(self):
        """The API allows 20 entries of 200 characters: cut rows inside the band, visibly."""
        lines = tuple("字" * 200 for _ in range(20))

        for resolution in ((1920, 1080), (1280, 720)):
            renderer = FrameRenderer(
                template=VIDEO_TEMPLATES["midnight"], resolution=resolution
            )
            bg = VIDEO_TEMPLATES["midnight"].background_color
            draw = ImageDraw.Draw(Image.new("RGB", resolution, bg))
            side = int(resolution[0] * 0.06)
            vertical = int(resolution[1] * 0.06)
            available_height = renderer._lyric_band_bottom(resolution[1]) - 2 * vertical

            ops, total = renderer._title_card_layout(
                lines, renderer.base_font_size * 2, renderer.base_font_size * 2 - 20,
                resolution[0] - 2 * side, draw,
            )
            assert total > available_height, "this input must overflow to prove the cut"

            kept, used = renderer._trim_title_card_ops(
                ops, total, available_height, resolution[0] - 2 * side, draw
            )
            assert used <= available_height
            assert kept[-1][1].endswith("…"), kept[-1]

            img = renderer.render_title_card(_card(lines))
            rows = _glyph_rows(img, bg)
            assert rows, "no pixels drawn"
            assert max(rows) < renderer._lyric_band_bottom(resolution[1])


def _band_gap(rows: list[int]) -> int:
    bands: list[list[int]] = []
    for y in rows:
        if bands and y - bands[-1][-1] == 1:
            bands[-1].append(y)
        else:
            bands.append([y])
    assert len(bands) == 2, bands
    return bands[1][0] - bands[0][-1]
