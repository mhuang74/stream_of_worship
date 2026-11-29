"""Acceptance tests: the projection safe area and the title card layout."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image, ImageDraw

from sow_render_worker.frame_renderer import (
    FONT_FAMILY_PATHS,
    VIDEO_TEMPLATES,
    FrameRenderer,
    SegmentInfo,
    TitleCardConfig,
    _CONTENT_BOTTOM_FRACTION,
    _LYRIC_BAND_TOP_FRACTION,
    _LYRIC_PREVIEW_WIDTH_FRACTION,
    _TITLE_LYRIC_GAP,
    _TITLE_Y,
)

SAFE_BOTTOM_1080 = int(1080 * _CONTENT_BOTTOM_FRACTION)  # 720
LYRIC_BAND_TOP_1080 = int(1080 * _LYRIC_BAND_TOP_FRACTION)  # 162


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


@pytest.fixture
def chocolate_font(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "fonts" / "ChocolateClassicalSans-Regular.ttf"
    monkeypatch.setitem(FONT_FAMILY_PATHS, "test_chocolate", [str(path)])
    return "test_chocolate"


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

    def test_two_row_phrase_keeps_the_next_line_preview(self):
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

        sung, preview = renderer._fit_lyric_block(1080, lyrics[0].text, "下一句")
        assert preview is not None
        assert sung.font_size == 136 and len(sung.lines) == 2

        rows = _glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        # Two sung rows, then the dimmer preview row: the preview is never dropped
        # for a wrapped phrase.
        assert len(_band_heights(rows)) == len(sung.lines) + 1
        assert max(rows) < SAFE_BOTTOM_1080

    def test_three_row_xl_line_shrinks_instead_of_overflowing(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset="XL")
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics([(0.0, "祢的話在我心 使我腳步不偏離 直到永遠阿們讚美")])
        img = Image.new("RGB", (1920, 1080), bg)

        renderer.render_lyrics(lyrics, 1.0, ImageDraw.Draw(img), 1920, 1080)

        rows = _glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        assert min(rows) >= LYRIC_BAND_TOP_1080
        assert max(rows) < SAFE_BOTTOM_1080
        sung, _ = renderer._fit_lyric_block(1080, lyrics[0].text)
        assert sung.font_size < renderer._lyric_font_size
        # The XL size really would have overflowed the band, so the shrink is what fits it.
        xl_rows = renderer._wrapped_lyric_lines(lyrics[0].text)
        band = renderer._lyric_available_height(1080)
        assert band == SAFE_BOTTOM_1080 - LYRIC_BAND_TOP_1080
        assert len(xl_rows) * int(round(renderer._lyric_font_size * 1.3)) > band
        assert len(sung.lines) == 3
        assert sung.height <= band

    def test_preview_dropped_only_when_the_floor_cannot_fit_it(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        text = "字" * 280

        sung, preview = renderer._fit_lyric_block(1080, text, "下一句")
        # The sung line already sits on the 48 px floor; only then does the preview go.
        assert preview is None
        assert sung.font_size == 48 and len(sung.lines) == 8
        assert sung.height <= renderer._lyric_available_height(1080)

        img = Image.new("RGB", (1920, 1080), bg)
        renderer.render_lyrics(
            _make_lyrics([(0.0, text)]), 1.0, ImageDraw.Draw(img), 1920, 1080
        )
        rows = _glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        assert max(rows) < SAFE_BOTTOM_1080

    def test_next_line_preview_wraps_at_eighty_percent_of_sung_width(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])

        assert renderer._preview_target_width_px == int(
            round(_LYRIC_PREVIEW_WIDTH_FRACTION * renderer._lyric_target_width_px)
        )
        # The pre-change 640 px target wrapped this to two rows.
        assert len(renderer._wrapped_preview_lines("字" * 15)) == 1

    def test_lyric_top_is_pinned_across_short_and_long_phrases(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics([(0.0, "敬拜耶穌"), (3.0, "萬膝都要跪拜 萬口都要承認")])
        band_top = renderer._lyric_band_top(1080)

        for moment in (1.0, 4.0):
            img = Image.new("RGB", (1920, 1080), bg)
            renderer.render_lyrics(lyrics, moment, ImageDraw.Draw(img), 1920, 1080)
            rows = _glyph_rows(img, bg)
            assert rows, "no pixels drawn"
            assert abs(min(rows) - band_top) <= 2, (moment, min(rows), band_top)

    def test_next_line_preview_rendered_for_two_row_phrases(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset="L")
        bg = VIDEO_TEMPLATES["midnight"].background_color
        current = "黑夜籠罩 似乎不見光 陰間繩索纏繞著我們"
        upcoming = "求祢睜眼看 側耳聽禱告 祢百姓在這裡祈求"
        lyrics = _make_lyrics([(0.0, current), (4.0, upcoming)])
        img = Image.new("RGB", (1920, 1080), bg)

        renderer.render_lyrics(lyrics, 1.0, ImageDraw.Draw(img), 1920, 1080)

        sung, preview = renderer._fit_lyric_block(1080, current, upcoming)
        assert preview is not None
        assert sung.font_size == 116
        assert len(sung.lines) == 2
        rows = _glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        # Two sung rows plus two preview rows.
        assert len(_band_heights(rows)) == len(sung.lines) + 2
        assert max(rows) < SAFE_BOTTOM_1080

    def test_preview_skips_a_blank_lrc_line_to_the_next_sung_line(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics([(0.0, "第一句"), (2.0, ""), (6.0, "第三句")])
        img = Image.new("RGB", (1920, 1080), bg)

        draw = ImageDraw.Draw(img)
        with patch.object(draw, "text", wraps=draw.text) as paint:
            renderer.render_lyrics(lyrics, 1.0, draw, 1920, 1080)

        assert [call.args[1] for call in paint.call_args_list] == ["第一句", "第三句"]

    @pytest.mark.parametrize("standalone_preview", [False, True])
    def test_oversized_lyrics_draw_every_word_inside_safe_area(self, standalone_preview):
        size = (1280, 720)
        renderer = FrameRenderer(VIDEO_TEMPLATES["midnight"], resolution=size)
        text = " ".join(f"word{i:03}" for i in range(600))
        if standalone_preview:
            lyrics = _make_lyrics([(0.0, ""), (2.0, text)])
        else:
            lyrics = _make_lyrics([(0.0, text), (2.0, "Preview")])
        img = Image.new("RGB", size, renderer.template.background_color)
        draw = ImageDraw.Draw(img)
        with patch.object(draw, "text", wraps=draw.text) as paint:
            top = renderer.render_lyrics(lyrics, 1.0, draw, *size, tempo_bpm=120)

        assert " ".join(call.args[1] for call in paint.call_args_list) == text
        assert paint.call_args_list[0].kwargs["font"].size < 48
        left, ink_top, right, bottom = _ink_bbox(img)
        assert 0 <= left < right <= size[0]
        assert 0 <= top <= ink_top < bottom <= 480
        if standalone_preview:
            assert top == renderer._lyric_band_top(720)

    @pytest.mark.parametrize("tall_sung", [False, True])
    def test_tall_glyphs_count_toward_fit_and_preview_offset(self, chocolate_font, tall_sung):
        size = (1280, 720)
        renderer = FrameRenderer(
            VIDEO_TEMPLATES["midnight"], resolution=size, font_family=chocolate_font
        )
        tall = "A" + "\u0302" * 8 + "\u0323" * 8
        sung_text = tall if tall_sung else " ".join(["讚美稱頌祢直到永遠"] * 3)
        preview_text = "Preview" if tall_sung else tall
        img = Image.new("RGB", size, renderer.template.background_color)
        draw = ImageDraw.Draw(img)
        with patch.object(draw, "text", wraps=draw.text) as paint:
            renderer.render_lyrics(
                _make_lyrics([(0.0, sung_text), (2.0, preview_text)]), 1.0, draw, *size
            )

        sung_last, preview = paint.call_args_list[-2:]
        assert preview.args[1] == preview_text
        sung_bottom = draw.textbbox(*sung_last.args, font=sung_last.kwargs["font"], anchor="mt")[3]
        preview_bottom = draw.textbbox(*preview.args, font=preview.kwargs["font"], anchor="mt")[3]
        assert preview.args[0][1] - sung_bottom >= round(0.7 * sung_last.kwargs["font"].size)
        assert preview_bottom <= 480
        assert _ink_bbox(img)[3] <= 480

    def test_sung_layout_stays_stable_through_blank_interval(self):
        size = (1920, 1080)
        renderer = FrameRenderer(VIDEO_TEMPLATES["midnight"], font_size_preset="L")
        lyrics = _make_lyrics(
            [
                (0.0, "黑夜籠罩 似乎不見光 陰間繩索纏繞著我們"),
                (2.0, ""),
                (8.0, "求祢睜眼看 側耳聽禱告 祢百姓在這裡祈求"),
            ]
        )
        img = Image.new("RGB", size, renderer.template.background_color)
        draw = ImageDraw.Draw(img)
        layouts = []
        for moment in (1.0, 3.0, 6.25):
            with patch.object(draw, "text") as paint:
                renderer.render_lyrics(lyrics, moment, draw, *size, tempo_bpm=120)
            layouts.append(paint.call_args_list)

        live, preview_hidden, fading = layouts
        assert len(live) == len(fading) == 4
        assert preview_hidden == live[:2]
        for before, after in zip(live, fading, strict=True):
            assert before.args == after.args
            assert before.kwargs["font"] == after.kwargs["font"]
            assert before.kwargs["fill"] != after.kwargs["fill"]

    def test_sung_fallback_checks_one_pixel_and_reports_impossible_layout(self):
        renderer = FrameRenderer(VIDEO_TEMPLATES["midnight"])
        sung, preview = renderer._fit_lyric_block(3, "A", "B")
        assert sung.font_size == 1
        assert preview is None

        with pytest.raises(ValueError, match="Sung lyric cannot fit.*at 1 px"):
            renderer._fit_lyric_block(1, "A")
        with pytest.raises(ValueError, match="Standalone lyric preview cannot fit.*at 1 px"):
            renderer._fit_standalone_preview(1, "B")


class TestSongTitleAndIntroSafeArea:
    def test_title_stays_eight_pixels_above_pinned_lyrics(self, chocolate_font):
        renderer = FrameRenderer(
            VIDEO_TEMPLATES["midnight"], resolution=(1280, 720), font_family=chocolate_font
        )
        title = "A" + "\u0302" * 8 + "\u0323" * 8
        segment = SegmentInfo("1", "song", 0, title, duration_seconds=10)
        band_top = renderer._lyric_band_top(720)
        assert _TITLE_Y + renderer._get_font(38).getbbox(title, anchor="mt")[3] > band_top

        with renderer.render_frame([], [segment], 1.0) as frame:
            _, top, _, bottom = _ink_bbox(frame)
        assert top == _TITLE_Y
        assert bottom + _TITLE_LYRIC_GAP <= band_top

    def test_title_is_hidden_when_raised_lyrics_need_its_space(self, chocolate_font):
        renderer = FrameRenderer(
            VIDEO_TEMPLATES["midnight"], resolution=(1280, 720), font_family=chocolate_font
        )
        segment = SegmentInfo("1", "song", 0, "Song title", duration_seconds=10)
        lyrics = _make_lyrics([(0.0, "字" * 150)])
        with renderer.render_frame(lyrics, [segment], 1.0) as frame:
            assert _ink_bbox(frame)[1] < _TITLE_Y
            assert renderer.template.text_color not in set(frame.getdata())

    def test_five_intro_rows_are_centered_in_safe_area_slots(self, chocolate_font):
        size = (1280, 720)
        renderer = FrameRenderer(
            VIDEO_TEMPLATES["midnight"],
            font_size_preset="XL",
            resolution=size,
            font_family=chocolate_font,
        )
        tall = "A" + "\u0302" * 8 + "\u0323" * 8
        segment = SegmentInfo("1", "song", 0, "Title", "Album", tall, "Lyricist")
        img = Image.new("RGB", size, renderer.template.background_color)
        draw = ImageDraw.Draw(img)
        with patch.object(draw, "text", wraps=draw.text) as paint:
            assert renderer.render_intro_info(segment, 1.0, 10.0, draw, *size) == 255

        assert len(paint.call_args_list) == 5
        for i, call in enumerate(paint.call_args_list):
            _, top, _, bottom = draw.textbbox(
                *call.args, font=call.kwargs["font"], anchor=call.kwargs["anchor"]
            )
            assert i * 96 <= top < bottom <= (i + 1) * 96
            assert abs((bottom + top) / 2 - (i + 0.5) * 96) <= 1
        assert _ink_bbox(img)[3] <= 480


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
