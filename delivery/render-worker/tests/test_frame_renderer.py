from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image, ImageChops, ImageDraw

from sow_render_worker.frame_renderer import (
    FONT_FAMILY_PATHS,
    FONT_SIZE_PRESETS,
    VIDEO_TEMPLATES,
    FontFamily,
    FontSizePreset,
    FrameRenderer,
    GlueWindowInfo,
    SegmentInfo,
    TitleCardConfig,
    VideoTemplate,
    VideoTemplateName,
    VisualState,
    _DEFAULT_MAX_CACHE_ENTRIES,
    _get_bool_env,
    _get_int_env,
    has_lyric_content,
    _load_font,
    _normalize_lyric_text,
    _split_lyric_phrase,
)
from sow_render_worker.lrc_parser import GlobalLRCLine


def _make_lyrics(times_and_texts, item_id="seg1", offset=0.0):
    return [
        GlobalLRCLine(
            text=t,
            local_time_seconds=ts,
            global_time_seconds=ts + offset,
            item_id=item_id,
        )
        for ts, t in times_and_texts
    ]


def _make_segment(
    song_title="Test Song",
    id="seg1",
    start=0.0,
    duration=60.0,
    album=None,
    composer=None,
    lyricist=None,
    tempo=None,
):
    return SegmentInfo(
        id=id,
        song_id="song1",
        position=0,
        song_title=song_title,
        song_album_name=album,
        song_composer=composer,
        song_lyricist=lyricist,
        start_time_seconds=start,
        duration_seconds=duration,
        tempo_bpm=tempo,
    )


FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / "webapp"
    / "src"
    / "test"
    / "fixtures"
    / "tc-songset.cross_language.json"
)


def _load_tc_fixture() -> dict:
    with FIXTURE_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def _tc_frame_inputs() -> tuple[dict, list[SegmentInfo], list[GlobalLRCLine], list[GlueWindowInfo]]:
    """Build the renderer's inputs straight from the cross-language fixture."""
    fixture = _load_tc_fixture()
    timeline = fixture["expectedTimeline"]

    segments = [
        SegmentInfo(
            id=segment["itemId"],
            song_id=song["songId"],
            position=song["position"],
            song_title=segment["songTitle"],
            start_time_seconds=segment["startSeconds"],
            duration_seconds=segment["durationSeconds"],
            tempo_bpm=song["analysis"]["tempoBpm"],
        )
        for song, segment in zip(fixture["songs"], timeline["segments"])
    ]

    lyrics = [
        GlobalLRCLine(
            text=line["text"],
            local_time_seconds=line["localSeconds"],
            global_time_seconds=line["globalSeconds"],
            item_id=song["itemId"],
        )
        for song in fixture["songs"]
        for line in song["lyrics"]
    ]

    windows = [
        GlueWindowInfo(
            to_item_id=window["toItemId"],
            start_seconds=window["startSeconds"],
            end_seconds=window["endSeconds"],
        )
        for window in timeline["glueWindows"]
    ]
    return fixture, segments, lyrics, windows


def _ink_bbox(img: Image.Image) -> tuple[int, int, int, int] | None:
    background = Image.new("RGB", img.size, img.getpixel((0, 0)))
    return ImageChops.difference(img, background).getbbox()


class TestVideoTemplate:
    def test_frozen_dataclass(self):
        t = VideoTemplate(
            name="midnight",
            background_color=(20, 20, 30),
            text_color=(200, 200, 200),
            highlight_color=(255, 255, 255),
            font_size=48,
            resolution=(1920, 1080),
        )
        with pytest.raises(AttributeError):
            t.name = "other"

    def test_fields(self):
        t = VideoTemplate(
            name="midnight",
            background_color=(20, 20, 30),
            text_color=(200, 200, 200),
            highlight_color=(255, 255, 255),
            font_size=48,
            resolution=(1920, 1080),
        )
        assert t.name == "midnight"
        assert t.background_color == (20, 20, 30)
        assert t.text_color == (200, 200, 200)
        assert t.highlight_color == (255, 255, 255)
        assert t.font_size == 48
        assert t.resolution == (1920, 1080)


class TestFontSizePresets:
    def test_all_presets_defined(self):
        assert set(FONT_SIZE_PRESETS.keys()) == {"S", "M", "L", "XL"}

    def test_preset_values(self):
        assert FONT_SIZE_PRESETS["S"] == 32
        assert FONT_SIZE_PRESETS["M"] == 48
        assert FONT_SIZE_PRESETS["L"] == 64
        assert FONT_SIZE_PRESETS["XL"] == 80


class TestVideoTemplates:
    def test_all_templates_defined(self):
        assert set(VIDEO_TEMPLATES.keys()) == {
            "midnight",
            "sanctuary",
            "still_waters",
            "daylight",
        }

    def test_midnight_template(self):
        t = VIDEO_TEMPLATES["midnight"]
        assert t.name == "midnight"
        assert t.background_color == (16, 24, 39)
        assert t.text_color == (195, 195, 193)
        assert t.highlight_color == (255, 255, 255)
        assert t.font_size == 48
        assert t.resolution == (1920, 1080)

    def test_sanctuary_template(self):
        t = VIDEO_TEMPLATES["sanctuary"]
        assert t.name == "sanctuary"
        assert t.background_color == (33, 31, 28)
        assert t.text_color == (206, 197, 181)
        assert t.highlight_color == (255, 255, 255)

    def test_still_waters_template(self):
        t = VIDEO_TEMPLATES["still_waters"]
        assert t.name == "still_waters"
        assert t.background_color == (18, 40, 32)
        assert t.text_color == (193, 200, 189)
        assert t.highlight_color == (255, 255, 255)

    def test_daylight_template(self):
        t = VIDEO_TEMPLATES["daylight"]
        assert t.name == "daylight"
        assert t.background_color == (245, 240, 230)
        assert t.text_color == (79, 84, 90)
        assert t.highlight_color == (20, 17, 12)

    def test_all_templates_have_1080p(self):
        for name, t in VIDEO_TEMPLATES.items():
            assert t.resolution == (1920, 1080), f"{name} resolution mismatch"


class TestSegmentInfo:
    def test_frozen_dataclass(self):
        s = SegmentInfo(id="1", song_id="s1", position=0, song_title="Test")
        with pytest.raises(AttributeError):
            s.id = "2"

    def test_optional_fields_default_none(self):
        s = SegmentInfo(id="1", song_id="s1", position=0, song_title="Test")
        assert s.song_album_name is None
        assert s.song_composer is None
        assert s.song_lyricist is None
        assert s.tempo_bpm is None

    def test_all_fields(self):
        s = SegmentInfo(
            id="1",
            song_id="s1",
            position=2,
            song_title="Song",
            song_album_name="Album",
            song_composer="Composer",
            song_lyricist="Lyricist",
            start_time_seconds=10.0,
            duration_seconds=180.0,
            tempo_bpm=120.0,
        )
        assert s.song_album_name == "Album"
        assert s.start_time_seconds == 10.0
        assert s.tempo_bpm == 120.0


class TestTitleCardConfig:
    def test_frozen_dataclass(self):
        c = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Test", "Song 1", "Song 2"),
            total_duration_seconds=300.0,
        )
        with pytest.raises(AttributeError):
            c.enabled = False

    def test_fields(self):
        c = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("My Set", "Song 1", "Song 2", "Song 3"),
            total_duration_seconds=600.0,
        )
        assert c.lines == ("My Set", "Song 1", "Song 2", "Song 3")
        assert c.total_duration_seconds == 600.0


class TestFrameRendererInit:
    def test_default_font_size_preset(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer.font_size_preset == "M"
        assert renderer.base_font_size == 48

    def test_custom_font_size_preset(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset="L")
        assert renderer.base_font_size == 64

    def test_default_resolution_from_template(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer.resolution == (1920, 1080)

    def test_custom_resolution(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], resolution=(1280, 720))
        assert renderer.resolution == (1280, 720)

    def test_get_base_font_size(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset="XL")
        assert renderer.get_base_font_size() == 80


class TestCompositeOverBackground:
    def test_returns_foreground_at_full_alpha(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["sanctuary"])

        assert renderer._composite_over_background((255, 240, 220), 255) == (255, 240, 220)

    def test_returns_background_at_zero_alpha(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["sanctuary"])

        assert renderer._composite_over_background((255, 240, 220), 0) == (
            VIDEO_TEMPLATES["sanctuary"].background_color
        )

    def test_clamps_alpha_below_zero_and_above_255(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["sanctuary"])

        assert renderer._composite_over_background((255, 240, 220), -1) == (
            VIDEO_TEMPLATES["sanctuary"].background_color
        )
        assert renderer._composite_over_background((255, 240, 220), 256) == (255, 240, 220)

    def test_mid_blend_uses_background_instead_of_black_scale(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["sanctuary"])
        foreground = VIDEO_TEMPLATES["sanctuary"].highlight_color

        result = renderer._composite_over_background(foreground, 128)

        assert result == (144, 143, 141)
        assert result != tuple(int(channel * 128 / 255) for channel in foreground)


class TestVideoTemplatesAndFontSizes:
    def test_available_templates(self):
        assert set(VIDEO_TEMPLATES) == {"midnight", "sanctuary", "still_waters", "daylight"}

    def test_template_existing(self):
        t = VIDEO_TEMPLATES["midnight"]
        assert t.name == "midnight"

    def test_template_fallback_to_midnight(self):
        t = VIDEO_TEMPLATES.get("nonexistent", VIDEO_TEMPLATES["midnight"])
        assert t.name == "midnight"

    def test_font_size_presets(self):
        assert FONT_SIZE_PRESETS["S"] == 32
        assert FONT_SIZE_PRESETS["M"] == 48
        assert FONT_SIZE_PRESETS["L"] == 64
        assert FONT_SIZE_PRESETS["XL"] == 80


class TestFitText:
    def test_text_fits_within_width(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        result = renderer.fit_text(draw, "Hi", 48, 1920)
        assert result == 48

    def test_text_exceeds_width_scales_down(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        long_text = "A" * 200
        result = renderer.fit_text(draw, long_text, 80, 500)
        assert result < 80

    def test_returns_integer(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        result = renderer.fit_text(draw, "Test text", 48, 1000)
        assert isinstance(result, int)


class TestGetMargin:
    def test_returns_positive_value(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        margin = renderer.get_margin(draw, 48)
        assert margin > 0

    def test_larger_font_larger_margin(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        margin_small = renderer.get_margin(draw, 32)
        margin_large = renderer.get_margin(draw, 64)
        assert margin_large > margin_small


class TestNormalizeLyricText:
    def test_collapses_repeated_spaces(self):
        assert (
            _normalize_lyric_text("祢的話在我心  使我腳步不偏離") == "祢的話在我心 使我腳步不偏離"
        )

    def test_collapses_tabs_nbsp_and_ideographic_space(self):
        assert _normalize_lyric_text("\t主啊\u3000\u00a0 我要跟隨祢 ") == "主啊 我要跟隨祢"

    def test_blank_inputs_normalize_to_empty(self):
        assert _normalize_lyric_text("") == ""
        assert _normalize_lyric_text("   ") == ""
        assert _normalize_lyric_text("\u3000\t") == ""


class TestHasLyricContent:
    def test_non_str_and_blank_return_false(self):
        assert not has_lyric_content(None)
        assert not has_lyric_content(123)
        assert not has_lyric_content("   ")
        assert not has_lyric_content("\u3000")
        assert has_lyric_content(" 主 ")


class TestWrapLyricText:
    def test_two_phrases_split_into_two_lines(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer._wrapped_lyric_lines("祢的話在我心  使我腳步不偏離") == (
            "祢的話在我心",
            "使我腳步不偏離",
        )

    def test_short_phrases_pack_onto_one_line(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer._wrapped_lyric_lines("喔耶穌 喔耶穌") == ("喔耶穌 喔耶穌",)

    def test_space_free_phrase_over_target_keeps_its_own_line(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer._wrapped_lyric_lines("和散那歸於至高神主耶穌") == (
            "和散那歸於至高神主耶穌",
        )

    def test_phrase_wider_than_frame_splits_into_balanced_chunks(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        target, _ = renderer._line_width_limits(renderer._lyric_font_size)
        assert _split_lyric_phrase(
            "和散那歸於至高神主耶穌",
            renderer._lyric_font_size,
            target,
            renderer.font_family,
        ) == (
            "和散那歸於至",
            "高神主耶穌",
        )

    def test_punctuation_is_preferred_break_point(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert _split_lyric_phrase(
            "因祢捨命，我回到父神面前",
            renderer._lyric_font_size,
            8 * renderer._lyric_font_size,
            renderer.font_family,
        ) == (
            "因祢捨命，",
            "我回到父神面前",
        )

    def test_blank_text_returns_empty_tuple(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer._wrapped_lyric_lines("   ") == ()

    def test_lyric_font_size_is_fixed_per_renderer(self):
        assert FrameRenderer(template=VIDEO_TEMPLATES["midnight"])._lyric_font_size == 96
        assert (
            FrameRenderer(
                template=VIDEO_TEMPLATES["midnight"],
                font_size_preset="XL",
                resolution=(1280, 720),
            )._lyric_font_size
            == 106
        )


class TestRenderFrame:
    def test_returns_pil_image(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 7.0)
        assert isinstance(result, Image.Image)

    def test_image_dimensions(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 7.0)
        assert result.size == (1920, 1080)

    def test_custom_resolution(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], resolution=(1280, 720))
        lyrics = _make_lyrics([(5.0, "Hello")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 7.0)
        assert result.size == (1280, 720)

    def test_background_color_applied(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        result = renderer.render_frame([], [], 0.0)
        pixel = result.getpixel((0, 0))
        assert pixel == (16, 24, 39)

    def test_no_matching_segment(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        result = renderer.render_frame(lyrics, [], 7.0)
        assert isinstance(result, Image.Image)

    def test_before_first_lyric_shows_intro(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(10.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0, composer="Test Composer")
        result = renderer.render_frame(lyrics, [segment], 2.0)
        assert isinstance(result, Image.Image)

    def test_at_lyric_time(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 5.0)
        assert isinstance(result, Image.Image)

    def test_between_lyrics(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 7.0)
        assert isinstance(result, Image.Image)

    def test_after_all_lyrics(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 15.0)
        assert isinstance(result, Image.Image)

    def test_multiple_segments(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics_song1 = _make_lyrics([(5.0, "Hello")], item_id="seg1", offset=0.0)
        lyrics_song2 = _make_lyrics([(5.0, "World")], item_id="seg2", offset=60.0)
        lyrics = lyrics_song1 + lyrics_song2
        seg1 = _make_segment(id="seg1", song_title="Song 1", start=0.0, duration=60.0)
        seg2 = _make_segment(id="seg2", song_title="Song 2", start=60.0, duration=60.0)
        result = renderer.render_frame(lyrics, [seg1, seg2], 65.0)
        assert isinstance(result, Image.Image)

    def test_chinese_lyrics(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "讚美之泉"), (10.0, "哈利路亞")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 7.0)
        assert isinstance(result, Image.Image)


class TestRenderIntroInfo:
    def test_short_gap_skips_intro(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        segment = _make_segment(start=0.0, duration=60.0, composer="Test")
        result = renderer.render_intro_info(segment, 0.5, 2.0, draw, 1920, 1080)
        assert result == 0

    def test_normal_gap_returns_alpha(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        segment = _make_segment(start=0.0, duration=60.0, composer="Test Composer")
        result = renderer.render_intro_info(segment, 1.0, 10.0, draw, 1920, 1080)
        assert result == 255

    def test_fade_out_reduces_alpha(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        segment = _make_segment(start=0.0, duration=60.0, composer="Test Composer")
        alpha_start = renderer.render_intro_info(segment, 5.0, 10.0, draw, 1920, 1080)
        alpha_later = renderer.render_intro_info(segment, 8.0, 10.0, draw, 1920, 1080)
        assert alpha_later < alpha_start

    def test_after_fade_returns_zero(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        segment = _make_segment(start=0.0, duration=60.0, composer="Test Composer")
        result = renderer.render_intro_info(segment, 9.5, 10.0, draw, 1920, 1080)
        assert result == 0

    def test_info_lines_with_chinese_labels(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        segment = _make_segment(
            start=0.0,
            duration=60.0,
            album="Test Album",
            composer="Test Composer",
            lyricist="Test Lyricist",
        )
        result = renderer.render_intro_info(segment, 1.0, 10.0, draw, 1920, 1080)
        assert result == 255

    def test_only_mandatory_line_still_renders(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        segment = SegmentInfo(
            id="1",
            song_id="s1",
            position=0,
            song_title="",
            song_album_name=None,
            song_composer=None,
            song_lyricist=None,
            start_time_seconds=0.0,
            duration_seconds=60.0,
        )
        result = renderer.render_intro_info(segment, 1.0, 10.0, draw, 1920, 1080)
        assert result == 255

    def test_sqrt_based_fade(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080))
        draw = ImageDraw.Draw(img)
        segment = _make_segment(start=0.0, duration=60.0, composer="Test")
        alpha_at_half_fade = renderer.render_intro_info(segment, 6.0, 10.0, draw, 1920, 1080)
        import math

        info_duration = 10.0 - 4.0 - 3.0
        fade_duration = 4.0
        fade_progress = (6.0 - info_duration) / fade_duration
        expected = math.floor(255 * (1.0 - math.sqrt(fade_progress)))
        assert alpha_at_half_fade == expected


class TestRenderLyrics:
    def test_renders_current_line(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        img = Image.new("RGB", (1920, 1080), bg)
        draw = ImageDraw.Draw(img)
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        renderer.render_lyrics(lyrics, 7.0, draw, 1920, 1080)
        blank = Image.new("RGB", (1920, 1080), bg)
        assert list(img.getdata()) != list(blank.getdata())

    def test_before_first_lyric_no_render(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        img = Image.new("RGB", (1920, 1080), bg)
        draw = ImageDraw.Draw(img)
        lyrics = _make_lyrics([(5.0, "Hello")])
        renderer.render_lyrics(lyrics, 2.0, draw, 1920, 1080)
        blank = Image.new("RGB", (1920, 1080), bg)
        assert list(img.getdata()) == list(blank.getdata())

    def test_after_last_lyric_shows_last(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        img = Image.new("RGB", (1920, 1080), bg)
        draw = ImageDraw.Draw(img)
        lyrics = _make_lyrics([(5.0, "Hello")])
        renderer.render_lyrics(lyrics, 8.0, draw, 1920, 1080)
        blank = Image.new("RGB", (1920, 1080), bg)
        assert list(img.getdata()) != list(blank.getdata())

    def test_last_lyric_fade_out(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        img_before = Image.new("RGB", (1920, 1080), bg)
        draw_before = ImageDraw.Draw(img_before)
        lyrics = _make_lyrics([(5.0, "Hello")])
        renderer.render_lyrics(lyrics, 8.0, draw_before, 1920, 1080)

        img_after = Image.new("RGB", (1920, 1080), bg)
        draw_after = ImageDraw.Draw(img_after)
        renderer.render_lyrics(lyrics, 50.0, draw_after, 1920, 1080)

        blank = Image.new("RGB", (1920, 1080), bg)
        assert list(img_before.getdata()) != list(blank.getdata())
        assert list(img_after.getdata()) == list(blank.getdata())

    def test_next_line_rendered(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        img = Image.new("RGB", (1920, 1080), bg)
        draw = ImageDraw.Draw(img)
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        renderer.render_lyrics(lyrics, 5.0, draw, 1920, 1080)
        blank = Image.new("RGB", (1920, 1080), bg)
        assert list(img.getdata()) != list(blank.getdata())

    def test_chinese_lyrics(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        img = Image.new("RGB", (1920, 1080), bg)
        draw = ImageDraw.Draw(img)
        lyrics = _make_lyrics([(5.0, "讚美之泉"), (10.0, "哈利路亞")])
        renderer.render_lyrics(lyrics, 7.0, draw, 1920, 1080)
        blank = Image.new("RGB", (1920, 1080), bg)
        assert list(img.getdata()) != list(blank.getdata())

    def test_blank_current_line_no_preview_outside_four_beat_window(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        img = Image.new("RGB", (1920, 1080), bg)
        draw = ImageDraw.Draw(img)
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (40.0, "World")])

        with patch.object(renderer, "_render_next_lyric_preview") as mock_preview:
            renderer.render_lyrics(lyrics, 17.0, draw, 1920, 1080, tempo_bpm=120.0)

        blank = Image.new("RGB", (1920, 1080), bg)
        mock_preview.assert_not_called()
        assert list(img.getdata()) == list(blank.getdata())

    def test_blank_current_line_preview_inside_four_beat_window(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080), VIDEO_TEMPLATES["midnight"].background_color)
        draw = ImageDraw.Draw(img)
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (13.0, "World")])

        with patch.object(renderer, "_render_next_lyric_preview") as mock_preview:
            renderer.render_lyrics(lyrics, 11.25, draw, 1920, 1080, tempo_bpm=120.0)

        mock_preview.assert_called_once()
        assert mock_preview.call_args.args[0].text == "World"
        assert mock_preview.call_args.args[1] == 64

    def test_blank_preview_fade_in_alpha(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (13.0, "World")])

        assert renderer._compute_blank_preview_alpha(lyrics, 11.0, 1, 120.0) == 0
        assert renderer._compute_blank_preview_alpha(lyrics, 11.25, 1, 120.0) == 64
        assert renderer._compute_blank_preview_alpha(lyrics, 11.5, 1, 120.0) == 128

    def test_blank_preview_skips_future_blank_lines(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (12.0, ""), (14.0, "World")])

        assert renderer._compute_blank_preview_alpha(lyrics, 12.25, 1, 120.0) == 64

    def test_blank_preview_uses_default_tempo_fallback(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (14.0, "World")])

        assert renderer._compute_blank_preview_alpha(lyrics, 10.55, 1, None) == 0
        assert renderer._compute_blank_preview_alpha(lyrics, 10.6, 1, 0.0) > 0

    def test_blank_previous_lyric_holds_then_fades(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, "")])

        assert renderer._compute_blank_previous_fade_alpha(lyrics, 11.0, 1) == 255
        assert 0 < renderer._compute_blank_previous_fade_alpha(lyrics, 14.0, 1) < 255
        assert renderer._compute_blank_previous_fade_alpha(lyrics, 16.0, 1) == 0

    def test_consecutive_blank_previous_fade_stays_anchored_to_first_blank(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (13.0, ""), (20.0, "World")])

        alpha_from_first_blank = renderer._compute_blank_previous_fade_alpha(lyrics, 14.0, 1)
        alpha_from_later_blank = renderer._compute_blank_previous_fade_alpha(lyrics, 14.0, 2)

        assert 0 < alpha_from_later_blank < 255
        assert alpha_from_later_blank == alpha_from_first_blank

    def test_blank_previous_and_preview_can_overlap(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (13.0, "World")])

        previous_alpha = renderer._compute_blank_previous_fade_alpha(lyrics, 11.25, 1)
        preview_alpha = renderer._compute_blank_preview_alpha(lyrics, 11.25, 1, 120.0)

        assert previous_alpha == 255
        assert preview_alpha == 64

    def test_trailing_blank_holds_then_fades_last_sung_line(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, "")])

        img_hold = Image.new("RGB", (1920, 1080), bg)
        renderer.render_lyrics(lyrics, 11.0, ImageDraw.Draw(img_hold), 1920, 1080)
        img_faded = Image.new("RGB", (1920, 1080), bg)
        renderer.render_lyrics(lyrics, 16.0, ImageDraw.Draw(img_faded), 1920, 1080)
        blank = Image.new("RGB", (1920, 1080), bg)

        assert list(img_hold.getdata()) != list(blank.getdata())
        assert list(img_faded.getdata()) == list(blank.getdata())

    def test_fading_lyric_pixels_never_dip_below_template_background(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["sanctuary"])
        bg = VIDEO_TEMPLATES["sanctuary"].background_color
        img = Image.new("RGB", (1920, 1080), bg)
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, "")])

        renderer.render_lyrics(lyrics, 14.0, ImageDraw.Draw(img), 1920, 1080)

        changed_pixels = [pixel for pixel in img.getdata() if pixel != bg]
        assert changed_pixels
        for pixel in changed_pixels:
            assert pixel[0] >= bg[0]
            assert pixel[1] >= bg[1]
            assert pixel[2] >= bg[2]

    @pytest.mark.parametrize(
        ("text", "alpha"),
        [
            ("World", 0),
            ("", 128),
            ("   ", 128),
            ("\u3000", 128),
            (None, 128),
            (123, 128),
        ],
    )
    def test_next_lyric_preview_guard_skips_non_renderable_text(self, text, alpha):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        img = Image.new("RGB", (1920, 1080), VIDEO_TEMPLATES["midnight"].background_color)
        draw = ImageDraw.Draw(img)
        draw_text = MagicMock()
        draw.text = draw_text
        line = GlobalLRCLine(
            text=text,
            local_time_seconds=10.0,
            global_time_seconds=10.0,
            item_id="seg1",
        )

        renderer._render_next_lyric_preview(line, alpha, draw, 1920, 300)

        draw_text.assert_not_called()


class TestRenderLyricsMultiLine:
    @staticmethod
    def _glyph_rows(img, bg):
        return [
            y
            for y in range(img.height)
            if any(img.getpixel((x, y)) != bg for x in range(0, 1920, 4))
        ]

    @staticmethod
    def _band_heights(rows):
        bands: list[list[int]] = []
        for y in rows:
            if bands and y - bands[-1][-1] == 1:
                bands[-1].append(y)
            else:
                bands.append([y])
        return [len(band) for band in bands]

    def test_long_line_renders_two_rows_at_lyric_size(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        lyrics = _make_lyrics([(0.0, "祢的話在我心  使我腳步不偏離")])
        img = Image.new("RGB", (1920, 1080), bg)
        renderer.render_lyrics(lyrics, 1.0, ImageDraw.Draw(img), 1920, 1080)

        rows = self._glyph_rows(img, bg)
        assert rows, "no pixels drawn"
        drawn = set(rows)
        gaps = [y for y in range(rows[0], rows[-1]) if y not in drawn]
        assert gaps, "expected a blank gap between the two wrapped lines"
        assert len(self._band_heights(rows)) == 2

    def test_short_and_long_lines_use_the_same_glyph_height(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        bg = VIDEO_TEMPLATES["midnight"].background_color
        font = renderer._get_font(renderer._lyric_font_size)
        bbox = font.getbbox("中")
        expected_height = bbox[3] - bbox[1]

        def band_heights(text):
            img = Image.new("RGB", (1920, 1080), bg)
            renderer.render_lyrics(
                _make_lyrics([(0.0, text)]), 1.0, ImageDraw.Draw(img), 1920, 1080
            )
            return self._band_heights(self._glyph_rows(img, bg))

        # 2, 11 and 20 (wide enough that per-line shrinking would be visible) characters
        for text in ("主啊", "和散那歸於至高神主耶穌", "哈利路亞讚美祢名直到永遠哈利路亞讚美祢"):
            heights = band_heights(text)
            assert heights, f"no pixels drawn for {text!r}"
            for height in heights:
                assert abs(height - expected_height) <= 4, (text, heights, expected_height)


class TestRenderTitleCard:
    def test_returns_pil_image(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Test Set", "Song 1", "Song 2", "Song 3"),
            total_duration_seconds=300.0,
        )
        result = renderer.render_title_card(config)
        assert isinstance(result, Image.Image)

    def test_image_dimensions(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Test Set", "Song 1", "Song 2", "Song 3"),
            total_duration_seconds=300.0,
        )
        result = renderer.render_title_card(config)
        assert result.size == (1920, 1080)

    def test_background_color(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Test Set", "Song 1", "Song 2", "Song 3"),
            total_duration_seconds=300.0,
        )
        result = renderer.render_title_card(config)
        pixel = result.getpixel((0, 0))
        assert pixel == (16, 24, 39)

    def test_duration_format(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Test Set", "Song 1", "Song 2", "Song 3"),
            total_duration_seconds=125.0,
        )
        result = renderer.render_title_card(config)
        assert isinstance(result, Image.Image)

    def test_chinese_songset_name(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("讚美之泉詩歌集", "歌曲一", "歌曲二", "歌曲三", "歌曲四", "歌曲五"),
            total_duration_seconds=600.0,
        )
        result = renderer.render_title_card(config)
        assert isinstance(result, Image.Image)

    def test_sanctuary_template(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["sanctuary"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Warm Set", "Song 1", "Song 2"),
            total_duration_seconds=180.0,
        )
        result = renderer.render_title_card(config)
        pixel = result.getpixel((0, 0))
        assert pixel == (33, 31, 28)


class TestLoadFont:
    def test_load_font_returns_font(self):
        from PIL import ImageFont

        font = _load_font(48)
        assert font is not None

    def test_load_font_different_sizes(self):
        font_small = _load_font(12)
        font_large = _load_font(100)
        assert font_small is not None
        assert font_large is not None


class TestFrameRendererIntegration:
    def test_full_render_pipeline(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics(
            [
                (5.0, "First line"),
                (10.0, "Second line"),
                (15.0, "Third line"),
            ]
        )
        segments = [_make_segment(start=0.0, duration=60.0)]

        for t in [0.0, 3.0, 7.0, 12.0, 20.0]:
            result = renderer.render_frame(lyrics, segments, t)
            assert isinstance(result, Image.Image)
            assert result.size == (1920, 1080)

    def test_title_card_and_frames(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["daylight"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Daylight Set", "Song 1", "Song 2", "Song 3", "Song 4"),
            total_duration_seconds=240.0,
        )
        title_card = renderer.render_title_card(config)
        assert title_card.size == (1920, 1080)

        lyrics = _make_lyrics([(5.0, "Hello")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        frame = renderer.render_frame(lyrics, segments, 7.0)
        assert frame.size == (1920, 1080)

    def test_all_templates_produce_valid_frames(self):
        lyrics = _make_lyrics([(5.0, "Test")])
        segments = [_make_segment(start=0.0, duration=60.0)]

        for name in VIDEO_TEMPLATES:
            renderer = FrameRenderer(template=VIDEO_TEMPLATES[name])
            result = renderer.render_frame(lyrics, segments, 7.0)
            assert result.size == (1920, 1080)

    def test_all_font_presets_produce_valid_frames(self):
        lyrics = _make_lyrics([(5.0, "Test")])
        segments = [_make_segment(start=0.0, duration=60.0)]

        for preset in ["S", "M", "L", "XL"]:
            renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_size_preset=preset)
            result = renderer.render_frame(lyrics, segments, 7.0)
            assert result.size == (1920, 1080)


class TestGetBoolEnv:
    def test_true_values(self):
        for val in ("1", "true", "True", "TRUE", "yes", "on"):
            with patch.dict("os.environ", {"TEST_VAR": val}):
                assert _get_bool_env("TEST_VAR", False) is True

    def test_false_values(self):
        for val in ("0", "false", "False", "FALSE", "no", "off"):
            with patch.dict("os.environ", {"TEST_VAR": val}):
                assert _get_bool_env("TEST_VAR", True) is False

    def test_missing_returns_default(self):
        with patch.dict("os.environ", {}, clear=True):
            assert _get_bool_env("MISSING_VAR", True) is True
            assert _get_bool_env("MISSING_VAR", False) is False

    def test_empty_returns_default(self):
        with patch.dict("os.environ", {"TEST_VAR": ""}):
            assert _get_bool_env("TEST_VAR", True) is True

    def test_invalid_returns_default(self):
        with patch.dict("os.environ", {"TEST_VAR": "maybe"}):
            assert _get_bool_env("TEST_VAR", True) is True


class TestGetIntEnv:
    def test_valid_integer(self):
        with patch.dict("os.environ", {"TEST_VAR": "42"}):
            assert _get_int_env("TEST_VAR", 0) == 42

    def test_missing_returns_default(self):
        with patch.dict("os.environ", {}, clear=True):
            assert _get_int_env("MISSING_VAR", 99) == 99

    def test_empty_returns_default(self):
        with patch.dict("os.environ", {"TEST_VAR": ""}):
            assert _get_int_env("TEST_VAR", 99) == 99

    def test_invalid_returns_default(self):
        with patch.dict("os.environ", {"TEST_VAR": "abc"}):
            assert _get_int_env("TEST_VAR", 99) == 99


class TestQuantizeAlpha:
    def test_255_returns_255(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer._quantize_alpha(255) == 255

    def test_0_returns_0(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer._quantize_alpha(0) == 0

    def test_quantizes_to_step_boundary(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        step = renderer._alpha_step_size
        assert renderer._quantize_alpha(step - 1) == 0
        assert renderer._quantize_alpha(step) == step
        assert renderer._quantize_alpha(step + 1) == step
        assert renderer._quantize_alpha(2 * step - 1) == step
        assert renderer._quantize_alpha(2 * step) == 2 * step

    def test_custom_step_size(self):
        with patch.dict("os.environ", {"SOW_FADE_ALPHA_STEPS": "4"}):
            renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
            assert renderer._alpha_step_size == 64
            assert renderer._quantize_alpha(63) == 0
            assert renderer._quantize_alpha(64) == 64
            assert renderer._quantize_alpha(127) == 64
            assert renderer._quantize_alpha(128) == 128
            assert renderer._quantize_alpha(254) == 192


class TestVisualState:
    def test_intro_phase(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(10.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0, composer="Test")
        state = renderer._resolve_visual_state(lyrics, [segment], 2.0)
        assert state.intro_alpha == 255
        assert state.current_lyric_index == -1
        assert state.segment_id == "seg1"

    def test_lyric_phase(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segment = _make_segment(start=0.0, duration=60.0)
        state = renderer._resolve_visual_state(lyrics, [segment], 7.0)
        assert state.intro_alpha == 0
        assert state.current_lyric_index == 0
        assert state.current_title == "Test Song"

    def test_no_segment(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        state = renderer._resolve_visual_state(lyrics, [], 7.0)
        assert state.segment_id == ""
        assert state.current_title == ""
        assert state.current_lyric_index == -1

    def test_no_lyrics(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        segment = _make_segment(start=0.0, duration=60.0)
        state = renderer._resolve_visual_state([], [segment], 7.0)
        assert state.current_lyric_index == -1
        assert state.current_song_lyrics == []

    def test_last_lyric_fade(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        state = renderer._resolve_visual_state(lyrics, [segment], 50.0)
        assert state.is_last_lyric_faded is True
        assert state.current_lyric_index == -1

    def test_segment_transition(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics_song1 = _make_lyrics([(5.0, "Hello")], item_id="seg1", offset=0.0)
        lyrics_song2 = _make_lyrics([(5.0, "World")], item_id="seg2", offset=60.0)
        lyrics = lyrics_song1 + lyrics_song2
        seg1 = _make_segment(id="seg1", song_title="Song 1", start=0.0, duration=60.0)
        seg2 = _make_segment(id="seg2", song_title="Song 2", start=60.0, duration=60.0)
        state = renderer._resolve_visual_state(lyrics, [seg1, seg2], 65.0)
        assert state.segment_id == "seg2"
        assert state.current_title == "Song 2"

    def test_repeated_song_uses_its_own_occurrence_lyrics(self):
        # The same Song occupies two Items: each occurrence owns its own lyric
        # lines, so occurrence 2's lines never join occurrence 1's bucket.
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        occurrence_1 = _make_lyrics([(5.0, "First time"), (10.0, "Same words")], item_id="seg1")
        occurrence_2 = _make_lyrics(
            [(5.0, "Second time"), (10.0, "Same words")], item_id="seg2", offset=60.0
        )
        lyrics = occurrence_1 + occurrence_2
        seg1 = _make_segment(id="seg1", song_title="Same Song", start=0.0, duration=60.0)
        seg2 = _make_segment(id="seg2", song_title="Same Song", start=60.0, duration=60.0)

        state = renderer._resolve_visual_state(lyrics, [seg1, seg2], 67.0)
        assert state.segment_id == "seg2"
        assert state.current_title == "Same Song"
        assert [line.text for line in state.current_song_lyrics] == ["Second time", "Same words"]
        assert state.current_lyric_index == 0

        # Occurrence 1's own last line is last, so it fades out before its
        # segment ends instead of being held for occurrence 2's lines.
        end_of_occurrence_1 = renderer._resolve_visual_state(lyrics, [seg1, seg2], 50.0)
        assert end_of_occurrence_1.segment_id == "seg1"
        assert end_of_occurrence_1.is_last_lyric_faded is True
        assert end_of_occurrence_1.current_lyric_index == -1


class TestComputeCacheKey:
    def test_same_state_same_key(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        state1 = renderer._resolve_visual_state(lyrics, [segment], 7.0)
        state2 = renderer._resolve_visual_state(lyrics, [segment], 7.5)
        assert renderer._compute_cache_key(state1) == renderer._compute_cache_key(state2)

    def test_different_segment_different_key(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics_song1 = _make_lyrics([(5.0, "Hello")], item_id="seg1", offset=0.0)
        lyrics_song2 = _make_lyrics([(5.0, "World")], item_id="seg2", offset=60.0)
        lyrics = lyrics_song1 + lyrics_song2
        seg1 = _make_segment(id="seg1", song_title="Song 1", start=0.0, duration=60.0)
        seg2 = _make_segment(id="seg2", song_title="Song 2", start=60.0, duration=60.0)
        state1 = renderer._resolve_visual_state(lyrics, [seg1, seg2], 7.0)
        state2 = renderer._resolve_visual_state(lyrics, [seg1, seg2], 65.0)
        assert renderer._compute_cache_key(state1) != renderer._compute_cache_key(state2)

    def test_different_lyric_index_different_key(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segment = _make_segment(start=0.0, duration=60.0)
        state1 = renderer._resolve_visual_state(lyrics, [segment], 6.0)
        state2 = renderer._resolve_visual_state(lyrics, [segment], 11.0)
        assert renderer._compute_cache_key(state1) != renderer._compute_cache_key(state2)

    def test_no_lyrics_key(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        state = renderer._resolve_visual_state([], [], 0.0)
        key = renderer._compute_cache_key(state)
        assert key == ("noto_serif_tc", "", "", -1, 0, 255, 0, False)

    def test_blank_preview_alpha_changes_cache_key(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(0.0, "Hello"), (10.0, ""), (13.0, "World")])
        segment = _make_segment(start=0.0, duration=60.0, tempo=120.0)

        state_before = renderer._resolve_visual_state(lyrics, [segment], 10.5)
        state_fading = renderer._resolve_visual_state(lyrics, [segment], 11.25)
        state_visible = renderer._resolve_visual_state(lyrics, [segment], 11.5)

        assert state_before.preview_alpha == 0
        assert state_fading.preview_alpha == 64
        assert state_visible.preview_alpha == 128
        assert renderer._compute_cache_key(state_before) != renderer._compute_cache_key(
            state_fading
        )
        assert renderer._compute_cache_key(state_fading) != renderer._compute_cache_key(
            state_visible
        )


class TestFrameCache:
    def test_cache_hit_on_repeated_call(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        result1 = renderer.render_frame_bytes(lyrics, [segment], 7.0)
        result2 = renderer.render_frame_bytes(lyrics, [segment], 7.0)
        assert result1 == result2
        stats = renderer.get_cache_stats()
        assert stats["hits"] == 1
        assert stats["misses"] == 1

    def test_cache_miss_on_different_state(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segment = _make_segment(start=0.0, duration=60.0)
        renderer.render_frame_bytes(lyrics, [segment], 6.0)
        renderer.render_frame_bytes(lyrics, [segment], 11.0)
        stats = renderer.get_cache_stats()
        assert stats["misses"] == 2
        assert stats["hits"] == 0

    def test_lru_eviction(self):
        with patch.dict("os.environ", {"SOW_MAX_CACHE_ENTRIES": "2"}):
            renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
            lyrics = _make_lyrics([(5.0, "A"), (10.0, "B"), (15.0, "C")])
            segment = _make_segment(start=0.0, duration=60.0)
            renderer.render_frame_bytes(lyrics, [segment], 6.0)
            renderer.render_frame_bytes(lyrics, [segment], 11.0)
            renderer.render_frame_bytes(lyrics, [segment], 16.0)
            stats = renderer.get_cache_stats()
            assert stats["entries"] <= 2

    def test_render_frame_bytes_matches_render_frame_tobytes(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        img = renderer.render_frame(lyrics, [segment], 7.0)
        frame_bytes = renderer.render_frame_bytes(lyrics, [segment], 7.0)
        assert frame_bytes == img.tobytes()

    def test_clear_cache(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        renderer.render_frame_bytes(lyrics, [segment], 7.0)
        renderer.render_frame_bytes(lyrics, [segment], 7.0)
        renderer.clear_cache()
        stats = renderer.get_cache_stats()
        assert stats["entries"] == 0
        assert stats["hits"] == 0
        assert stats["misses"] == 0


class TestCacheDisabled:
    def test_no_caching_when_disabled(self):
        with patch.dict("os.environ", {"SOW_FRAME_CACHE_ENABLED": "false"}):
            renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
            assert renderer._cache_enabled is False
            lyrics = _make_lyrics([(5.0, "Hello")])
            segment = _make_segment(start=0.0, duration=60.0)
            renderer.render_frame_bytes(lyrics, [segment], 7.0)
            renderer.render_frame_bytes(lyrics, [segment], 7.0)
            stats = renderer.get_cache_stats()
            assert stats["entries"] == 0
            assert stats["hits"] == 0
            assert stats["misses"] == 0

    def test_render_frame_bytes_returns_correct_bytes_when_disabled(self):
        with patch.dict("os.environ", {"SOW_FRAME_CACHE_ENABLED": "false"}):
            renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
            lyrics = _make_lyrics([(5.0, "Hello")])
            segment = _make_segment(start=0.0, duration=60.0)
            result = renderer.render_frame_bytes(lyrics, [segment], 7.0)
            assert isinstance(result, bytes)
            assert len(result) == 1920 * 1080 * 3


class TestFrameCachePerformance:
    def test_cache_speedup(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "讚美之泉"), (10.0, "哈利路亞")])
        segments = [_make_segment(start=0.0, duration=60.0)]

        renderer.render_frame_bytes(lyrics, segments, 7.0)

        import time

        start = time.monotonic()
        for _ in range(100):
            renderer.render_frame_bytes(lyrics, segments, 7.0)
        cached_elapsed = time.monotonic() - start

        renderer_uncached = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        renderer_uncached._cache_enabled = False
        start = time.monotonic()
        for _ in range(100):
            renderer_uncached.render_frame_bytes(lyrics, segments, 7.0)
        uncached_elapsed = time.monotonic() - start

        assert cached_elapsed < uncached_elapsed


class TestRenderFrameBytesBackwardCompat:
    def test_render_frame_returns_image(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        result = renderer.render_frame(lyrics, [segment], 7.0)
        assert isinstance(result, Image.Image)

    def test_render_frame_bytes_returns_bytes(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        result = renderer.render_frame_bytes(lyrics, [segment], 7.0)
        assert isinstance(result, bytes)

    def test_bytes_match_image_tobytes(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello"), (10.0, "World")])
        segment = _make_segment(start=0.0, duration=60.0)
        for t in [0.0, 3.0, 7.0, 12.0, 20.0]:
            renderer.clear_cache()
            img = renderer.render_frame(lyrics, [segment], t)
            frame_bytes = renderer.render_frame_bytes(lyrics, [segment], t)
            assert frame_bytes == img.tobytes()


class TestFontFamily:
    def test_font_family_paths_defined(self):
        assert "lxgw_wenkai_tc" in FONT_FAMILY_PATHS
        assert "chocolate_classical_sans" in FONT_FAMILY_PATHS
        assert "chiron_goround_tc" in FONT_FAMILY_PATHS
        assert "noto_serif_tc" in FONT_FAMILY_PATHS

    def test_each_family_has_vendored_and_fallback_paths(self):
        for family, paths in FONT_FAMILY_PATHS.items():
            assert len(paths) >= 2, f"{family} should have vendored + fallback paths"
            assert any("vendor" in p for p in paths), f"{family} should have vendored path"

    def test_unknown_family_falls_back_to_noto_serif_tc(self):
        font = _load_font(48, "unknown_family")
        assert font is not None

    def test_load_font_with_family(self):
        font = _load_font(48, "noto_serif_tc")
        assert font is not None

    def test_default_font_family_renders_cjk_at_one_em(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        font = _load_font(renderer._lyric_font_size, renderer.font_family)
        assert font.getlength("中") == pytest.approx(renderer._lyric_font_size), (
            "lyric wrap metrics assume 1em per CJK glyph; "
            "vendored fonts are missing or not reachable from FONT_FAMILY_PATHS"
        )

    def test_load_font_with_each_family(self):
        for family in FONT_FAMILY_PATHS:
            font = _load_font(48, family)
            assert font is not None

    def test_frame_renderer_accepts_font_family(self):
        renderer = FrameRenderer(
            template=VIDEO_TEMPLATES["midnight"],
            font_family="lxgw_wenkai_tc",
        )
        assert renderer.font_family == "lxgw_wenkai_tc"

    def test_frame_renderer_default_font_family(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        assert renderer.font_family == "noto_serif_tc"

    def test_frame_renderer_passes_family_to_load_font(self):
        renderer = FrameRenderer(
            template=VIDEO_TEMPLATES["midnight"],
            font_family="chiron_goround_tc",
        )
        font = renderer._get_font(48)
        assert font is not None

    def test_render_with_each_font_family(self):
        lyrics = _make_lyrics([(5.0, "讚美之泉")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        for family in FONT_FAMILY_PATHS:
            renderer = FrameRenderer(
                template=VIDEO_TEMPLATES["midnight"],
                font_family=family,
            )
            result = renderer.render_frame(lyrics, segments, 7.0)
            assert isinstance(result, Image.Image)
            assert result.size == (1920, 1080)

    def test_cache_key_includes_font_family(self):
        renderer_a = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_family="lxgw_wenkai_tc")
        renderer_b = FrameRenderer(template=VIDEO_TEMPLATES["midnight"], font_family="noto_serif_tc")
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        state_a = renderer_a._resolve_visual_state(lyrics, [segment], 7.0)
        state_b = renderer_b._resolve_visual_state(lyrics, [segment], 7.0)
        key_a = renderer_a._compute_cache_key(state_a)
        key_b = renderer_b._compute_cache_key(state_b)
        assert key_a != key_b


class TestRGBMode:
    def test_render_frame_impl_creates_rgb_image(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segments = [_make_segment(start=0.0, duration=60.0)]
        result = renderer.render_frame(lyrics, segments, 7.0)
        assert result.mode == "RGB"

    def test_render_title_card_creates_rgb_image(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        config = TitleCardConfig(
            enabled=True,
            duration_seconds=5.0,
            lines=("Test Set", "Song 1"),
            total_duration_seconds=300.0,
        )
        result = renderer.render_title_card(config)
        assert result.mode == "RGB"

    def test_img_close_after_tobytes_cache_path(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyrics = _make_lyrics([(5.0, "Hello")])
        segment = _make_segment(start=0.0, duration=60.0)
        with patch.object(Image.Image, "close", autospec=True) as mock_close:
            renderer.render_frame_bytes(lyrics, [segment], 7.0)
            mock_close.assert_called()

    def test_img_close_after_tobytes_no_cache_path(self):
        with patch.dict("os.environ", {"SOW_FRAME_CACHE_ENABLED": "false"}):
            renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
            lyrics = _make_lyrics([(5.0, "Hello")])
            segment = _make_segment(start=0.0, duration=60.0)
            with patch.object(Image.Image, "close", autospec=True) as mock_close:
                renderer.render_frame_bytes(lyrics, [segment], 7.0)
                mock_close.assert_called()


class TestDefaultMaxCacheEntries:
    def test_default_max_cache_entries_200(self):
        assert _DEFAULT_MAX_CACHE_ENTRIES == 200


class TestGlueWindowVisualState:
    """Glue time (uncovered by any Song segment) shows the incoming Song's
    ordinary pre-roll title and no lyric line at all."""

    def test_midpoint_shows_only_incoming_title(self):
        fixture, segments, lyrics, windows = _tc_frame_inputs()
        timeline = fixture["expectedTimeline"]
        midpoint = timeline["midpointFrame"]
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])

        state = renderer._resolve_visual_state(
            lyrics, segments, midpoint["timeSeconds"], glue_windows=windows
        )

        assert state.segment_id == timeline["segments"][1]["itemId"]
        assert state.current_title == midpoint["expectedTitle"]
        assert state.current_segment is not None
        assert state.current_segment.song_title == midpoint["expectedTitle"]
        assert state.current_song_lyrics == []
        assert state.current_lyric_index == -1
        assert state.intro_alpha == 0
        assert state.preview_alpha == 0
        assert state.fade_alpha == 255

        img = renderer.render_frame(
            lyrics, segments, midpoint["timeSeconds"], glue_windows=windows
        )
        bbox = _ink_bbox(img)
        assert bbox is not None, "the incoming title must be drawn"

        lyric_top = renderer._lyric_band_top(img.height)
        assert bbox[1] >= 0
        assert bbox[3] < lyric_top, "no lyric ink may appear in the lyric band"

        # Pixel-identical to the existing pre-roll title frame at B's own
        # start: same title style, same CJK font, no lyrics.
        reference = renderer.render_frame(lyrics, segments, windows[0].end_seconds)
        assert img.tobytes() == reference.tobytes()

        # The incoming title stays legible through the whole window and no
        # lyric ink ever enters the lyric band.
        for offset in (0.0, 0.25, 0.5, 0.99):
            window_time = (
                windows[0].start_seconds
                + (windows[0].end_seconds - windows[0].start_seconds) * offset
            )
            window_frame = renderer.render_frame(
                lyrics, segments, window_time, glue_windows=windows
            )
            window_bbox = _ink_bbox(window_frame)
            assert window_bbox is not None
            assert window_bbox[3] < lyric_top
            assert window_frame.tobytes() == reference.tobytes()
            window_frame.close()

        img.close()
        reference.close()

    def test_incoming_first_lyric_appears_at_shifted_global_time(self):
        fixture, segments, lyrics, _windows = _tc_frame_inputs()
        first_lyric = fixture["expectedTimeline"]["firstLyricGlobalSeconds"]["item-b"]
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        lyric_top = renderer._lyric_band_top(1080)

        before = renderer.render_frame(lyrics, segments, first_lyric - 0.001)
        at = renderer.render_frame(lyrics, segments, first_lyric)

        before_bbox = _ink_bbox(before)
        at_bbox = _ink_bbox(at)
        assert before_bbox is not None and before_bbox[3] < lyric_top
        assert at_bbox is not None and at_bbox[3] >= lyric_top
        before.close()
        at.close()

    def test_title_uses_existing_cjk_font_loading_path(self):
        fixture, segments, lyrics, windows = _tc_frame_inputs()
        midpoint = fixture["expectedTimeline"]["midpointFrame"]
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])

        with patch(
            "sow_render_worker.frame_renderer._load_font", wraps=_load_font
        ) as loader:
            renderer.render_frame(
                lyrics, segments, midpoint["timeSeconds"], glue_windows=windows
            )

        families = [call.args[1] for call in loader.call_args_list if len(call.args) > 1]
        assert renderer.font_family in families
        assert FONT_FAMILY_PATHS[renderer.font_family][0].endswith(
            "NotoSerifTC-Regular.ttf"
        )

    def test_no_extra_title_card_in_glue(self):
        fixture, segments, lyrics, windows = _tc_frame_inputs()
        midpoint = fixture["expectedTimeline"]["midpointFrame"]
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])

        with patch.object(renderer, "render_title_card") as title_card:
            renderer.render_frame(
                lyrics, segments, midpoint["timeSeconds"], glue_windows=windows
            )

        title_card.assert_not_called()

    def test_window_boundaries_and_segment_precedence(self):
        _, segments, lyrics, windows = _tc_frame_inputs()
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        window = windows[0]

        at_start = renderer._resolve_visual_state(
            lyrics, segments, window.start_seconds, glue_windows=windows
        )
        assert at_start.current_title == "祢的信實廣大"
        assert at_start.current_song_lyrics == []

        just_before = renderer._resolve_visual_state(
            lyrics, segments, window.start_seconds - 0.001, glue_windows=windows
        )
        assert just_before.current_title == "清晨的讚美"
        assert just_before.current_song_lyrics, "outgoing Song keeps its lyrics"

        at_end = renderer._resolve_visual_state(
            lyrics, segments, window.end_seconds, glue_windows=windows
        )
        assert at_end.current_title == "祢的信實廣大"
        assert at_end.current_song_lyrics, "B's own segment state must be ordinary"

        overlapping = GlueWindowInfo(
            to_item_id="item-b", start_seconds=0.0, end_seconds=12.0
        )
        inside_segment = renderer._resolve_visual_state(
            lyrics, segments, 5.0, glue_windows=[overlapping]
        )
        assert inside_segment.current_title == "清晨的讚美"
        assert inside_segment.current_song_lyrics, "a covering segment always wins"

    def test_unknown_incoming_falls_back_to_start_time_then_ordinary(self):
        _, segments, lyrics, windows = _tc_frame_inputs()
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])

        # No id match, but the window end matches B's start: still B's title.
        by_start = GlueWindowInfo(
            to_item_id="missing", start_seconds=12.0, end_seconds=15.0
        )
        state = renderer._resolve_visual_state(
            lyrics, segments, 13.5, glue_windows=[by_start]
        )
        assert state.current_title == "祢的信實廣大"

        # Neither an id nor a start match: ordinary (blank) gap behaviour.
        unmatched = GlueWindowInfo(
            to_item_id="missing", start_seconds=13.0, end_seconds=14.0
        )
        state = renderer._resolve_visual_state(
            lyrics, segments, 13.5, glue_windows=[unmatched]
        )
        assert state.current_title == ""
        assert state.current_song_lyrics == []

    def test_ordinary_gap_byte_identical_without_windows(self):
        fixture, segments, lyrics, windows = _tc_frame_inputs()
        ordinary_start = fixture["expectedTimeline"]["ordinaryGapComparison"][
            "wouldBeStartSecondsWithoutGlue"
        ]
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])

        legacy = renderer.render_frame_bytes(lyrics, segments, ordinary_start)
        explicit_empty = renderer.render_frame_bytes(
            lyrics, segments, ordinary_start, glue_windows=()
        )
        far_away_window = renderer.render_frame_bytes(
            lyrics,
            segments,
            ordinary_start,
            glue_windows=[GlueWindowInfo("item-b", 100.0, 103.0)],
        )
        blank = FrameRenderer(template=VIDEO_TEMPLATES["midnight"]).render_frame_bytes(
            [], [], ordinary_start
        )

        assert legacy == explicit_empty == far_away_window == blank

        # Every ordinary time remains byte-identical when the real windows are
        # configured: only times strictly inside the Glue may change.
        window_start = windows[0].start_seconds
        window_end = windows[0].end_seconds
        ordinary_times = [
            0.0,
            3.0,
            window_start - 0.001,
            window_end,
            20.0,
            30.0,
        ]
        for ordinary_time in ordinary_times:
            assert renderer.render_frame_bytes(
                lyrics, segments, ordinary_time, glue_windows=windows
            ) == renderer.render_frame_bytes(lyrics, segments, ordinary_time)

    def test_multi_glue_each_window_shows_its_own_incoming_title(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        segments = [
            SegmentInfo("a", "sa", 0, "第一首", start_time_seconds=0.0, duration_seconds=10.0),
            SegmentInfo("b", "sb", 1, "第二首", start_time_seconds=12.0, duration_seconds=10.0),
            SegmentInfo("c", "sc", 2, "第三首", start_time_seconds=25.0, duration_seconds=10.0),
        ]
        lyrics = [
            GlobalLRCLine("啊", 0.5, 0.5, "a"),
            GlobalLRCLine("哦", 0.5, 12.5, "b"),
            GlobalLRCLine("嗯", 0.5, 25.5, "c"),
        ]
        windows = [
            GlueWindowInfo("b", 10.0, 12.0),
            GlueWindowInfo("c", 22.0, 25.0),
        ]

        first = renderer.render_frame(lyrics, segments, 11.0, glue_windows=windows)
        second = renderer.render_frame(lyrics, segments, 23.5, glue_windows=windows)

        assert _ink_bbox(first) is not None
        assert _ink_bbox(second) is not None
        assert first.tobytes() != second.tobytes()
        assert first.tobytes() == renderer.render_frame(lyrics, segments, 12.0).tobytes()
        assert second.tobytes() == renderer.render_frame(lyrics, segments, 25.0).tobytes()
        assert _ink_bbox(first)[3] < renderer._lyric_band_top(first.height)
        assert _ink_bbox(second)[3] < renderer._lyric_band_top(second.height)
        first.close()
        second.close()

    def test_glue_state_participates_in_cache_key(self):
        renderer = FrameRenderer(template=VIDEO_TEMPLATES["midnight"])
        segments = [
            SegmentInfo("a", "sa", 0, "第一首", start_time_seconds=0.0, duration_seconds=10.0),
            SegmentInfo("b", "sb", 1, "第二首", start_time_seconds=12.0, duration_seconds=10.0),
            SegmentInfo("c", "sc", 2, "第三首", start_time_seconds=25.0, duration_seconds=10.0),
        ]
        windows = [
            GlueWindowInfo("b", 10.0, 12.0),
            GlueWindowInfo("c", 22.0, 25.0),
        ]

        state_b = renderer._resolve_visual_state([], segments, 11.0, glue_windows=windows)
        state_c = renderer._resolve_visual_state([], segments, 23.5, glue_windows=windows)

        assert renderer._compute_cache_key(state_b) != renderer._compute_cache_key(state_c)

        bytes_b = renderer.render_frame_bytes([], segments, 11.0, glue_windows=windows)
        bytes_c = renderer.render_frame_bytes([], segments, 23.5, glue_windows=windows)
        assert bytes_b != bytes_c
