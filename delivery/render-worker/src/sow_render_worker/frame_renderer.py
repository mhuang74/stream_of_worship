from __future__ import annotations

import logging
import math
import os
import re
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from PIL import Image, ImageDraw, ImageFont

from sow_render_worker.lrc_parser import (
    GlobalLRCLine,
    estimate_last_lyric_duration,
    group_lyrics_by_item,
)

logger = logging.getLogger(__name__)

VideoTemplateName = Literal["midnight", "sanctuary", "still_waters", "daylight"]
FontSizePreset = Literal["S", "M", "L", "XL"]
FontFamily = Literal[
    "lxgw_wenkai_tc",
    "chocolate_classical_sans",
    "chiron_goround_tc",
    "noto_serif_tc",
]

_DEFAULT_FADE_ALPHA_STEPS = 16
_DEFAULT_MAX_CACHE_ENTRIES = 200
_DEFAULT_CACHE_ENABLED = True
DEFAULT_TEMPO_BPM = 70.0
_BLANK_PREVIEW_ALPHA = 128
_BLANK_PREVIEW_FADE_SECONDS = 0.5
_BLANK_PREVIOUS_HOLD_SECONDS = 2.0
_BLANK_PREVIOUS_FADE_SECONDS = 4.0

_LYRIC_MAX_LINE_EM = 10
_LYRIC_LINE_SPACING = 1.3
_LYRIC_PREVIEW_GAP_EM = 0.7
_WHITESPACE_RUN_RE = re.compile(r"\s+")

#: Everything the congregation reads stays above this fraction of the frame
#: height; the lower third can be hidden on a projection screen.
_CONTENT_BOTTOM_FRACTION = 2.0 / 3.0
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
#: An over-tall lyric block shrinks in these steps down to the floor, so the
#: sung line never reaches into the lower third or over the song title.
_LYRIC_MIN_FONT_SIZE = 48
_LYRIC_FONT_SHRINK_STEP = 4
#: Title-card insets per side: 6 % of the frame width, and 6 % of the frame
#: height inside the projection safe area.
_TITLE_CARD_SIDE_MARGIN_FRACTION = 0.06
_TITLE_CARD_VERTICAL_MARGIN_FRACTION = 0.06
_TITLE_CARD_HEADING_SCALE = 2
_TITLE_CARD_HEADING_BODY_GAP = 20
_TITLE_CARD_MIN_BODY_FONT_SIZE = 16
_TITLE_CARD_LINE_SPACING = 1.2
_TITLE_CARD_HEADING_GAP = 1.5
_PUNCTUATION_BREAK_RE = re.compile(r"(?<=[，、。！？；：,.!?;:])")


def _get_bool_env(name: str, default: bool) -> bool:
    val = os.environ.get(name, "").strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def _get_int_env(name: str, default: int) -> int:
    val = os.environ.get(name, "")
    if val.strip():
        try:
            return int(val)
        except ValueError:
            pass
    return default


@dataclass(frozen=True)
class VideoTemplate:
    name: VideoTemplateName
    background_color: tuple[int, int, int]
    text_color: tuple[int, int, int]
    highlight_color: tuple[int, int, int]
    font_size: int
    resolution: tuple[int, int]


@dataclass(frozen=True)
class SegmentInfo:
    id: str
    song_id: str
    position: int
    song_title: str
    song_album_name: str | None = None
    song_composer: str | None = None
    song_lyricist: str | None = None
    start_time_seconds: float = 0.0
    duration_seconds: float = 0.0
    tempo_bpm: float | None = None


@dataclass(frozen=True)
class GlueWindowInfo:
    """Uncovered timeline span filled by a staged Glue (AI transition).

    ``start_seconds`` is the outgoing Song's end; ``end_seconds`` is the
    incoming Song's start. Inside the window there is no Song segment, so the
    renderer shows the incoming Song's ordinary title line only.
    """

    to_item_id: str
    start_seconds: float
    end_seconds: float


@dataclass(frozen=True)
class TitleCardConfig:
    enabled: bool
    duration_seconds: float
    lines: tuple[str, ...]
    total_duration_seconds: float


@dataclass(frozen=True)
class VisualState:
    segment_id: str
    current_title: str
    current_segment: SegmentInfo | None
    current_song_lyrics: list[GlobalLRCLine]
    current_lyric_index: int
    intro_alpha: int
    fade_alpha: int
    preview_alpha: int
    tempo_bpm: float | None
    is_last_lyric_faded: bool
    current_time: float


FONT_SIZE_PRESETS: dict[FontSizePreset, int] = {
    "S": 32,
    "M": 48,
    "L": 64,
    "XL": 80,
}

VIDEO_TEMPLATES: dict[VideoTemplateName, VideoTemplate] = {
    # text_color = song title, next-line preview, title-card body;
    # highlight_color = the lyric line currently being sung.
    "midnight": VideoTemplate(
        name="midnight",
        background_color=(16, 24, 39),  # #101827
        text_color=(195, 195, 193),  # #C3C3C1
        highlight_color=(255, 255, 255),  # #FFFFFF
        font_size=48,
        resolution=(1920, 1080),
    ),
    "sanctuary": VideoTemplate(
        name="sanctuary",
        background_color=(33, 31, 28),  # #211F1C
        text_color=(206, 197, 181),  # #CEC5B5
        highlight_color=(255, 255, 255),
        font_size=48,
        resolution=(1920, 1080),
    ),
    "still_waters": VideoTemplate(
        name="still_waters",
        background_color=(18, 40, 32),  # #122820
        text_color=(193, 200, 189),  # #C1C8BD
        highlight_color=(255, 255, 255),
        font_size=48,
        resolution=(1920, 1080),
    ),
    "daylight": VideoTemplate(
        name="daylight",
        background_color=(245, 240, 230),  # #F5F0E6
        text_color=(79, 84, 90),  # #4F545A
        highlight_color=(20, 17, 12),  # #14110C
        font_size=48,
        resolution=(1920, 1080),
    ),
}

_SANS_SERIF_FONT_PATHS = [
    # Where the Lambda image's google-noto-sans-cjk-ttc-fonts package installs.
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
]

FONT_FAMILY_PATHS: dict[str, list[str]] = {
    "lxgw_wenkai_tc": [
        "/usr/share/fonts/truetype/vendor/LXGWWenKaiTC-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    ],
    "chocolate_classical_sans": [
        "/usr/share/fonts/truetype/vendor/ChocolateClassicalSans-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    ],
    "chiron_goround_tc": [
        "/usr/share/fonts/truetype/vendor/ChironGoRoundTC-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    ],
    "noto_serif_tc": [
        "/usr/share/fonts/truetype/vendor/NotoSerifTC-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    ],
}


@lru_cache(maxsize=128)
def _load_font(
    size: int,
    font_family: str = "noto_serif_tc",
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    paths = FONT_FAMILY_PATHS.get(font_family, FONT_FAMILY_PATHS["noto_serif_tc"])
    for path in paths:
        try:
            font = ImageFont.truetype(path, size)
            logger.debug("Loaded font: %s (size=%d, family=%s)", path, size, font_family)
            return font
        except (OSError, IOError):
            continue
    for path in _SANS_SERIF_FONT_PATHS:
        try:
            font = ImageFont.truetype(path, size)
            logger.debug("Loaded fallback font: %s (size=%d, family=%s)", path, size, font_family)
            return font
        except (OSError, IOError):
            continue
    try:
        font = ImageFont.truetype("sans-serif", size)
        logger.debug("Loaded font: sans-serif (size=%d, family=%s)", size, font_family)
        return font
    except (OSError, IOError):
        font = ImageFont.load_default(size=size)
        logger.warning(
            "No TrueType font found, using default font (size=%d, family=%s)", size, font_family
        )
        return font
    except TypeError:
        font = ImageFont.load_default()
        logger.warning(
            "No TrueType font found, using default font (size=%d, family=%s)", size, font_family
        )
        return font


def _normalize_lyric_text(text: str) -> str:
    """Collapse every whitespace run (spaces, tabs, NBSP, U+3000) to one ASCII space."""
    return _WHITESPACE_RUN_RE.sub(" ", text).strip()


def has_lyric_content(text: object) -> bool:
    """True when text is a str with at least one non-whitespace character."""
    return isinstance(text, str) and bool(_WHITESPACE_RUN_RE.sub("", text))


@lru_cache(maxsize=1024)
def _wrap_lyric_text(
    text: str,
    font_size: int,
    target_width_px: int,
    max_width_px: int,
    font_family: str,
) -> tuple[str, ...]:
    """Wrap one lyric line into rendered lines at space boundaries.

    Phrases are packed greedily while the measured width stays within ``target_width_px``. A single
    phrase wider than the target keeps its own line as long as it is within ``max_width_px``; only a
    phrase wider than the frame is hard-split (punctuation first, then balanced chunks).
    """
    normalized = _normalize_lyric_text(text)
    if not normalized:
        return ()
    font = _load_font(font_size, font_family)
    lines: list[str] = []
    current = ""
    for phrase in normalized.split(" "):
        if not phrase:
            continue
        candidate = f"{current} {phrase}" if current else phrase
        if font.getlength(candidate) <= target_width_px:
            current = candidate
            continue
        if current:
            lines.append(current)
            current = ""
        if font.getlength(phrase) <= max_width_px:
            current = phrase
            continue
        pieces = _split_lyric_phrase(phrase, font_size, max_width_px, font_family)
        lines.extend(pieces[:-1])
        current = pieces[-1]
    if current:
        lines.append(current)
    return tuple(lines)


@lru_cache(maxsize=1024)
def _split_lyric_phrase(
    phrase: str,
    font_size: int,
    max_width_px: int,
    font_family: str,
) -> tuple[str, ...]:
    """Split a phrase wider than the frame: after CJK punctuation, then into balanced chunks."""
    font = _load_font(font_size, font_family)
    pieces: list[str] = []
    for segment in _PUNCTUATION_BREAK_RE.split(phrase):
        if segment:
            pieces.extend(_split_segment_balanced(segment, font, max_width_px))
    return tuple(pieces)


def _split_segment_balanced(
    segment: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    max_width_px: int,
) -> list[str]:
    if len(segment) <= 1 or font.getlength(segment) <= max_width_px:
        return [segment]
    parts = max(2, math.ceil(font.getlength(segment) / max_width_px))
    size = math.ceil(len(segment) / parts)
    chunks = [segment[i : i + size] for i in range(0, len(segment), size)]
    return [
        piece for chunk in chunks for piece in _split_segment_balanced(chunk, font, max_width_px)
    ]


class FrameRenderer:
    def __init__(
        self,
        template: VideoTemplate,
        font_size_preset: FontSizePreset = "M",
        resolution: tuple[int, int] | None = None,
        font_family: str = "noto_serif_tc",
    ):
        self.template = template
        self.font_size_preset = font_size_preset
        self.resolution = resolution or template.resolution
        self.base_font_size = FONT_SIZE_PRESETS[font_size_preset]
        self.font_family = font_family

        self._lyric_font_size = self._compute_lyric_font_size(self.resolution[0])
        (
            self._lyric_target_width_px,
            self._lyric_max_width_px,
        ) = self._line_width_limits(self._lyric_font_size)
        self._preview_target_width_px = int(
            round(_LYRIC_PREVIEW_WIDTH_FRACTION * self._lyric_target_width_px)
        )
        _, self._preview_max_width_px = self._line_width_limits(self.base_font_size)

        self._cache_enabled = _get_bool_env("SOW_FRAME_CACHE_ENABLED", _DEFAULT_CACHE_ENABLED)
        self._fade_alpha_steps = min(
            256, max(2, _get_int_env("SOW_FADE_ALPHA_STEPS", _DEFAULT_FADE_ALPHA_STEPS))
        )
        self._max_cache_entries = max(
            1, _get_int_env("SOW_MAX_CACHE_ENTRIES", _DEFAULT_MAX_CACHE_ENTRIES)
        )
        self._frame_cache: OrderedDict[tuple, bytes] = OrderedDict()
        self._cache_hits = 0
        self._cache_misses = 0
        self._alpha_step_size = 256 // self._fade_alpha_steps

        logger.info(
            "FrameRenderer init: template=%s, font_size=%s, resolution=%dx%d, font_family=%s, "
            "cache_enabled=%s, fade_alpha_steps=%d, max_entries=%d, "
            "lyric_font_size=%d, lyric_target_px=%d, lyric_max_px=%d",
            self.template.name,
            self.font_size_preset,
            self.resolution[0],
            self.resolution[1],
            self.font_family,
            self._cache_enabled,
            self._fade_alpha_steps,
            self._max_cache_entries,
            self._lyric_font_size,
            self._lyric_target_width_px,
            self._lyric_max_width_px,
        )

    def get_base_font_size(self) -> int:
        return self.base_font_size

    def _line_width_limits(self, font_size: int) -> tuple[int, int]:
        """Return (readability target width, hard width limit) in pixels for a font size."""
        margin = math.ceil(_load_font(font_size, self.font_family).getlength("中"))
        return _LYRIC_MAX_LINE_EM * font_size, self.resolution[0] - 2 * margin

    def _compute_lyric_font_size(self, width: int) -> int:
        """One lyric font size per video: as large as the preset asks, capped so 10 em fit."""
        size = min(self.base_font_size * 2, width // (_LYRIC_MAX_LINE_EM + 2))
        size = max(size, self.base_font_size)
        while size > self.base_font_size:
            margin = math.ceil(_load_font(size, self.font_family).getlength("中"))
            if width - 2 * margin >= _LYRIC_MAX_LINE_EM * size:
                break
            size -= 1
        return size

    def _get_font(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        return _load_font(size, self.font_family)

    def fit_text(
        self,
        draw: ImageDraw.ImageDraw,
        text: str,
        target_font_size: int,
        max_width: int,
    ) -> int:
        font = self._get_font(target_font_size)
        bbox = draw.textbbox((0, 0), text, font=font)
        text_width = bbox[2] - bbox[0]
        if text_width <= max_width:
            return target_font_size
        scale = max_width / text_width
        return math.floor(target_font_size * scale)

    def get_margin(
        self,
        draw: ImageDraw.ImageDraw,
        font_size: int,
    ) -> float:
        font = self._get_font(font_size)
        bbox = draw.textbbox((0, 0), "中", font=font)
        return bbox[2] - bbox[0]

    def clear_cache(self) -> None:
        self._frame_cache.clear()
        self._cache_hits = 0
        self._cache_misses = 0

    def get_cache_stats(self) -> dict[str, int]:
        return {
            "entries": len(self._frame_cache),
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "max_entries": self._max_cache_entries,
        }

    def _quantize_alpha(self, alpha: int) -> int:
        if alpha >= 255:
            return 255
        return (alpha // self._alpha_step_size) * self._alpha_step_size

    def _composite_over_background(
        self,
        foreground: tuple[int, int, int],
        alpha: int,
    ) -> tuple[int, int, int]:
        clamped_alpha = min(255, max(0, alpha))
        return tuple(
            int(background + (channel - background) * clamped_alpha / 255)
            for channel, background in zip(foreground, self.template.background_color)
        )

    def _wrapped_lyric_lines(self, text: str) -> tuple[str, ...]:
        return _wrap_lyric_text(
            text,
            self._lyric_font_size,
            self._lyric_target_width_px,
            self._lyric_max_width_px,
            self.font_family,
        )

    def _wrapped_preview_lines(self, text: str) -> tuple[str, ...]:
        return _wrap_lyric_text(
            text,
            self.base_font_size,
            self._preview_target_width_px,
            self._preview_max_width_px,
            self.font_family,
        )

    def _preview_line_height(self) -> int:
        return int(round(self.base_font_size * _LYRIC_LINE_SPACING))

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

    def _lyric_block_top(self, height: int, block_height: int) -> int:
        """Top of the lyric block: the band top for every phrase, raised only if the block
        is taller than the band, so no ink ever crosses the 2/3 bottom."""
        return max(
            0, min(self._lyric_band_top(height), self._lyric_band_bottom(height) - block_height)
        )

    def _render_lyric_lines(
        self,
        text: str,
        alpha: int,
        color: tuple[int, int, int],
        draw: ImageDraw.ImageDraw,
        width: int,
        top_y: int,
        font_size: int | None = None,
    ) -> int:
        """Draw a wrapped lyric block; return the y coordinate just past its last line."""
        size = font_size or self._lyric_font_size
        lines = _wrap_lyric_text(
            text, size, self._lyric_target_width_px, self._lyric_max_width_px, self.font_family
        )
        if not lines:
            return top_y
        font = self._get_font(size)
        fill_color = self._composite_over_background(color, alpha)
        line_height = int(round(size * _LYRIC_LINE_SPACING))
        for index, line in enumerate(lines):
            draw.text(
                (width // 2, top_y + index * line_height),
                line,
                fill=fill_color,
                font=font,
                anchor="mt",
            )
        return top_y + len(lines) * line_height

    def _compute_intro_alpha(
        self,
        segment: SegmentInfo,
        current_time: float,
        first_lyric_time: float,
    ) -> int:
        segment_start = segment.start_time_seconds
        gap_duration = first_lyric_time - segment_start

        if current_time >= first_lyric_time or gap_duration < 3.0:
            return 0

        if gap_duration < 7.0:
            info_duration = gap_duration * 0.6
            fade_duration = gap_duration * 0.4
        else:
            fade_duration = 4.0
            title_only_duration = 3.0
            info_duration = gap_duration - fade_duration - title_only_duration

        time_into_gap = current_time - segment_start

        if time_into_gap >= info_duration + fade_duration:
            return 0

        if time_into_gap < info_duration:
            return 255

        fade_progress = (time_into_gap - info_duration) / fade_duration
        return math.floor(255 * (1.0 - math.sqrt(fade_progress)))

    def _compute_last_lyric_fade_alpha(
        self,
        song_lyrics: list[GlobalLRCLine],
        current_time: float,
        current_index: int,
    ) -> int:
        if current_index != len(song_lyrics) - 1:
            return 255

        max_display = estimate_last_lyric_duration(song_lyrics)
        elapsed_since_last_lyric = current_time - song_lyrics[current_index].global_time_seconds

        fade_duration = 7.0
        margin = 1.3
        fade_start_threshold = max_display * margin

        if elapsed_since_last_lyric > fade_start_threshold + fade_duration:
            return 0
        elif elapsed_since_last_lyric > fade_start_threshold:
            fade_progress = min(
                1.0,
                (elapsed_since_last_lyric - fade_start_threshold) / fade_duration,
            )
            return math.floor(255 * (1.0 - math.sqrt(fade_progress)))

        return 255

    def _find_previous_non_blank_index(
        self,
        song_lyrics: list[GlobalLRCLine],
        current_index: int,
    ) -> int:
        for i in range(current_index - 1, -1, -1):
            if has_lyric_content(song_lyrics[i].text):
                return i
        return -1

    def _find_next_non_blank_index(
        self,
        song_lyrics: list[GlobalLRCLine],
        current_index: int,
    ) -> int:
        for i in range(current_index + 1, len(song_lyrics)):
            if has_lyric_content(song_lyrics[i].text):
                return i
        return -1

    def _find_blank_run_start_index(
        self,
        song_lyrics: list[GlobalLRCLine],
        current_index: int,
    ) -> int:
        for i in range(current_index - 1, -1, -1):
            if has_lyric_content(song_lyrics[i].text):
                return i + 1
        return 0

    def _compute_blank_previous_fade_alpha(
        self,
        song_lyrics: list[GlobalLRCLine],
        current_time: float,
        current_index: int,
    ) -> int:
        if current_index < 0 or current_index >= len(song_lyrics):
            return 0
        if has_lyric_content(song_lyrics[current_index].text):
            return 0
        if self._find_previous_non_blank_index(song_lyrics, current_index) < 0:
            return 0

        blank_run_start_index = self._find_blank_run_start_index(song_lyrics, current_index)
        elapsed = current_time - song_lyrics[blank_run_start_index].global_time_seconds
        if elapsed < _BLANK_PREVIOUS_HOLD_SECONDS:
            return 255

        fade_elapsed = elapsed - _BLANK_PREVIOUS_HOLD_SECONDS
        if fade_elapsed >= _BLANK_PREVIOUS_FADE_SECONDS:
            return 0

        fade_progress = max(0.0, fade_elapsed / _BLANK_PREVIOUS_FADE_SECONDS)
        return math.floor(255 * (1.0 - math.sqrt(fade_progress)))

    def _compute_blank_preview_alpha(
        self,
        song_lyrics: list[GlobalLRCLine],
        current_time: float,
        current_index: int,
        tempo_bpm: float | None,
    ) -> int:
        if current_index < 0 or current_index >= len(song_lyrics):
            return 0
        if has_lyric_content(song_lyrics[current_index].text):
            return 0

        next_index = self._find_next_non_blank_index(song_lyrics, current_index)
        if next_index < 0:
            return 0

        bpm = tempo_bpm if tempo_bpm and tempo_bpm > 0 else DEFAULT_TEMPO_BPM
        four_beat_window_seconds = 4 * 60 / bpm
        preview_start = song_lyrics[next_index].global_time_seconds - four_beat_window_seconds
        if current_time < preview_start:
            return 0

        preview_elapsed = current_time - preview_start
        return min(
            _BLANK_PREVIEW_ALPHA,
            math.floor(_BLANK_PREVIEW_ALPHA * preview_elapsed / _BLANK_PREVIEW_FADE_SECONDS),
        )

    def _resolve_glue_visual_state(
        self,
        segments: list[SegmentInfo],
        current_time: float,
        glue_windows: Sequence[GlueWindowInfo],
    ) -> VisualState | None:
        """State for uncovered Glue time: incoming title only, never lyrics.

        Only consulted when no Song segment covers ``current_time``; a segment
        always wins if both were to match.
        """
        for window in glue_windows:
            if not (window.start_seconds <= current_time < window.end_seconds):
                continue

            incoming = next(
                (segment for segment in segments if segment.id == window.to_item_id),
                None,
            )
            if incoming is None:
                incoming = next(
                    (
                        segment
                        for segment in segments
                        if abs(segment.start_time_seconds - window.end_seconds) <= 1e-6
                    ),
                    None,
                )
            if incoming is None:
                return None

            tempo_bpm = (
                incoming.tempo_bpm
                if incoming.tempo_bpm is not None and incoming.tempo_bpm > 0
                else None
            )
            return VisualState(
                segment_id=incoming.id,
                current_title=incoming.song_title or "Unknown",
                current_segment=incoming,
                # No outgoing or incoming lyric line renders inside the Glue.
                current_song_lyrics=[],
                current_lyric_index=-1,
                intro_alpha=0,
                fade_alpha=255,
                preview_alpha=0,
                tempo_bpm=tempo_bpm,
                is_last_lyric_faded=False,
                current_time=current_time,
            )
        return None

    def _resolve_visual_state(
        self,
        lyrics: list[GlobalLRCLine],
        segments: list[SegmentInfo],
        current_time: float,
        glue_windows: Sequence[GlueWindowInfo] = (),
    ) -> VisualState:
        current_title = ""
        current_segment: SegmentInfo | None = None
        tempo_bpm: float | None = None

        for segment in segments:
            segment_start = segment.start_time_seconds
            segment_end = segment_start + segment.duration_seconds
            if segment_start <= current_time < segment_end:
                current_title = segment.song_title or "Unknown"
                current_segment = segment
                if segment.tempo_bpm and segment.tempo_bpm > 0:
                    tempo_bpm = segment.tempo_bpm
                break

        if current_segment is None and glue_windows:
            glue_state = self._resolve_glue_visual_state(segments, current_time, glue_windows)
            if glue_state is not None:
                return glue_state

        # Lyrics are keyed by Songset Item, not by Song: a repeated Song has one
        # bucket per occurrence, so the last-line fade and the blank-gap windows
        # are computed from this occurrence's lines only.
        lyrics_by_item = group_lyrics_by_item(lyrics)
        current_song_lyrics = (
            lyrics_by_item.get(current_segment.id, []) if current_segment else []
        )

        intro_alpha = 0
        if current_segment and current_song_lyrics:
            first_lyric_time = current_song_lyrics[0].global_time_seconds
            if current_time < first_lyric_time:
                intro_alpha = self._compute_intro_alpha(
                    current_segment, current_time, first_lyric_time
                )

        current_lyric_index = -1
        fade_alpha = 255
        preview_alpha = 0
        is_last_lyric_faded = False

        if current_song_lyrics and current_time >= current_song_lyrics[0].global_time_seconds:
            for i, line in enumerate(current_song_lyrics):
                if line.global_time_seconds <= current_time:
                    current_lyric_index = i
                else:
                    break

            if current_lyric_index >= 0:
                current_line = current_song_lyrics[current_lyric_index]
                if has_lyric_content(current_line.text):
                    is_last = current_lyric_index == len(current_song_lyrics) - 1
                    if is_last:
                        fade_alpha = self._compute_last_lyric_fade_alpha(
                            current_song_lyrics, current_time, current_lyric_index
                        )
                        if fade_alpha <= 0:
                            is_last_lyric_faded = True
                            current_lyric_index = -1
                else:
                    fade_alpha = self._compute_blank_previous_fade_alpha(
                        current_song_lyrics, current_time, current_lyric_index
                    )
                    preview_alpha = self._compute_blank_preview_alpha(
                        current_song_lyrics, current_time, current_lyric_index, tempo_bpm
                    )

        return VisualState(
            segment_id=current_segment.id if current_segment else "",
            current_title=current_title,
            current_segment=current_segment,
            current_song_lyrics=current_song_lyrics,
            current_lyric_index=current_lyric_index,
            intro_alpha=intro_alpha,
            fade_alpha=fade_alpha,
            preview_alpha=preview_alpha,
            tempo_bpm=tempo_bpm,
            is_last_lyric_faded=is_last_lyric_faded,
            current_time=current_time,
        )

    def _compute_cache_key(self, state: VisualState) -> tuple:
        quantized_intro = self._quantize_alpha(state.intro_alpha) if state.intro_alpha > 0 else 0
        quantized_fade = self._quantize_alpha(state.fade_alpha) if state.fade_alpha < 255 else 255
        quantized_preview = (
            self._quantize_alpha(state.preview_alpha) if state.preview_alpha > 0 else 0
        )

        return (
            self.font_family,
            state.segment_id,
            state.current_title,
            state.current_lyric_index,
            quantized_intro,
            quantized_fade,
            quantized_preview,
            state.is_last_lyric_faded,
        )

    def render_frame(
        self,
        lyrics: list[GlobalLRCLine],
        segments: list[SegmentInfo],
        current_time: float,
        _state: VisualState | None = None,
        glue_windows: Sequence[GlueWindowInfo] = (),
    ) -> Image.Image:
        state = _state or self._resolve_visual_state(
            lyrics, segments, current_time, glue_windows=glue_windows
        )
        return self._render_frame_impl(state)

    def render_frame_bytes(
        self,
        lyrics: list[GlobalLRCLine],
        segments: list[SegmentInfo],
        current_time: float,
        glue_windows: Sequence[GlueWindowInfo] = (),
    ) -> bytes:
        state = self._resolve_visual_state(
            lyrics, segments, current_time, glue_windows=glue_windows
        )

        if self._cache_enabled:
            cache_key = self._compute_cache_key(state)
            if cache_key in self._frame_cache:
                self._cache_hits += 1
                self._frame_cache.move_to_end(cache_key)
                return self._frame_cache[cache_key]

            self._cache_misses += 1
            img = self._render_frame_impl(state)
            frame_bytes = img.tobytes()
            img.close()

            self._frame_cache[cache_key] = frame_bytes
            if len(self._frame_cache) > self._max_cache_entries:
                self._frame_cache.popitem(last=False)

            return frame_bytes

        img = self._render_frame_impl(state)
        frame_bytes = img.tobytes()
        img.close()
        return frame_bytes

    def render_held_lyric(self, segment: SegmentInfo, line: GlobalLRCLine | None) -> bytes:
        if line is None:
            return self.render_frame_bytes([], [], 0)
        state = VisualState(
            segment_id=segment.id,
            current_title=segment.song_title,
            current_segment=segment,
            current_song_lyrics=[line],
            current_lyric_index=0,
            intro_alpha=0,
            fade_alpha=255,
            preview_alpha=0,
            tempo_bpm=segment.tempo_bpm,
            is_last_lyric_faded=False,
            current_time=line.global_time_seconds,
        )
        with self._render_frame_impl(state) as image:
            return image.tobytes()

    def _render_frame_impl(self, state: VisualState) -> Image.Image:
        width, height = self.resolution
        img = Image.new("RGB", (width, height), self.template.background_color)
        draw = ImageDraw.Draw(img)

        current_title = state.current_title
        current_segment = state.current_segment
        current_song_lyrics = state.current_song_lyrics
        current_time = state.current_time

        intro_info_alpha = 0

        if current_segment and current_song_lyrics and state.intro_alpha > 0:
            intro_info_alpha = self.render_intro_info(
                current_segment,
                current_time,
                current_song_lyrics[0].global_time_seconds,
                draw,
                width,
                height,
            )

        if current_title and intro_info_alpha == 0:
            text_r, text_g, text_b = self.template.text_color
            title_font_size_target = math.floor(self.base_font_size * _TITLE_FONT_SCALE)
            margin = self.get_margin(draw, title_font_size_target)
            title_font_size = self.fit_text(
                draw, current_title, title_font_size_target, width - margin * 2
            )
            font = self._get_font(title_font_size)
            draw.text(
                (width // 2, _TITLE_Y),
                current_title,
                fill=(text_r, text_g, text_b),
                font=font,
                anchor="mt",
            )

        if current_song_lyrics:
            first_lyric_time = current_song_lyrics[0].global_time_seconds
            if current_time >= first_lyric_time:
                self.render_lyrics(
                    current_song_lyrics,
                    current_time,
                    draw,
                    width,
                    height,
                    tempo_bpm=state.tempo_bpm,
                )

        return img

    def render_intro_info(
        self,
        segment: SegmentInfo,
        current_time: float,
        first_lyric_time: float,
        draw: ImageDraw.ImageDraw,
        width: int,
        height: int,
    ) -> int:
        alpha = self._compute_intro_alpha(segment, current_time, first_lyric_time)
        if alpha <= 0:
            return 0

        segment_start = segment.start_time_seconds
        gap_duration = first_lyric_time - segment_start

        if gap_duration < 7.0:
            info_duration = gap_duration * 0.6
            fade_duration = gap_duration * 0.4
            title_only_duration = 0.0
        else:
            fade_duration = 4.0
            title_only_duration = 3.0
            info_duration = gap_duration - fade_duration - title_only_duration

        time_into_gap = current_time - segment_start

        if time_into_gap >= info_duration + fade_duration:
            return 0

        info_lines: list[str] = []

        if segment.song_title:
            info_lines.append(f"歌曲：{segment.song_title}")
        if segment.song_album_name:
            info_lines.append(f"專輯：{segment.song_album_name}")
        if segment.song_composer:
            info_lines.append(f"作曲：{segment.song_composer}")
        if segment.song_lyricist:
            info_lines.append(f"作詞：{segment.song_lyricist}")
        info_lines.append("讚美之泉音樂事工")

        if not info_lines:
            return 0

        line_height = self.base_font_size * 1.3
        total_height = len(info_lines) * line_height
        band_bottom = self._lyric_band_bottom(height)
        base_y = min(height / 2 - total_height / 2, band_bottom - total_height)
        base_y = max(0.0, base_y)

        intro_font_size = math.floor(self.base_font_size * 0.9)
        margin = self.get_margin(draw, intro_font_size)
        max_width = width - margin * 2

        for i, line in enumerate(info_lines):
            fitted_size = self.fit_text(draw, line, intro_font_size, max_width)
            font = self._get_font(fitted_size)
            fill_color = self._composite_over_background(self.template.text_color, alpha)
            y_pos = base_y + i * line_height + line_height / 2
            draw.text(
                (width // 2, int(y_pos)),
                line,
                fill=fill_color,
                font=font,
                anchor="mm",
            )

        return alpha

    def render_lyrics(
        self,
        song_lyrics: list[GlobalLRCLine],
        current_time: float,
        draw: ImageDraw.ImageDraw,
        width: int,
        height: int,
        tempo_bpm: float | None = None,
    ) -> None:
        current_index = -1
        for i, line in enumerate(song_lyrics):
            if line.global_time_seconds <= current_time:
                current_index = i
            else:
                break

        last_lyric_time = song_lyrics[-1].global_time_seconds
        if current_index == -1 and current_time > last_lyric_time:
            current_index = len(song_lyrics) - 1

        if current_index < 0:
            return

        current_line = song_lyrics[current_index]
        is_last_lyric = current_index == len(song_lyrics) - 1

        if not has_lyric_content(current_line.text):
            previous_index = self._find_previous_non_blank_index(song_lyrics, current_index)
            previous_alpha = self._compute_blank_previous_fade_alpha(
                song_lyrics, current_time, current_index
            )
            preview_alpha = self._compute_blank_preview_alpha(
                song_lyrics, current_time, current_index, tempo_bpm
            )
            next_index = self._find_next_non_blank_index(song_lyrics, current_index)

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

            # A preview with no sung row above it must start at the block top, so the
            # gap is only real when the previous line is drawn.
            gap = (
                int(round(_LYRIC_PREVIEW_GAP_EM * lyric_size))
                if include_preview and previous_lines
                else 0
            )
            block_height = len(previous_lines) * int(round(lyric_size * _LYRIC_LINE_SPACING)) + gap
            if include_preview:
                block_height += len(preview_lines) * self._preview_line_height()
            top_y = self._lyric_block_top(height, block_height)

            next_top = top_y
            if previous_lines:
                next_top = self._render_lyric_lines(
                    song_lyrics[previous_index].text,
                    previous_alpha,
                    self.template.highlight_color,
                    draw,
                    width,
                    top_y,
                    font_size=lyric_size,
                )
            if include_preview:
                self._render_next_lyric_preview(
                    song_lyrics[next_index], preview_alpha, draw, width, next_top + gap
                )
            return

        fade_alpha = self._compute_last_lyric_fade_alpha(song_lyrics, current_time, current_index)
        is_last_lyric_faded = is_last_lyric and fade_alpha <= 0

        if is_last_lyric_faded:
            return

        next_index = self._find_next_non_blank_index(song_lyrics, current_index)
        next_line = song_lyrics[next_index] if next_index >= 0 else None

        next_alpha = 128
        if is_last_lyric and fade_alpha < 255:
            fade_progress = 1.0 - fade_alpha / 255.0
            next_alpha = math.floor(128 * (1 - fade_progress))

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

    def _render_next_lyric_preview(
        self,
        next_line: GlobalLRCLine,
        next_alpha: int,
        draw: ImageDraw.ImageDraw,
        width: int,
        top_y: int,
    ) -> None:
        if next_alpha <= 0 or not has_lyric_content(next_line.text):
            return

        lines = self._wrapped_preview_lines(next_line.text)
        if not lines:
            return
        font = self._get_font(self.base_font_size)
        fill_color = self._composite_over_background(self.template.text_color, next_alpha)
        line_height = self._preview_line_height()
        for index, line in enumerate(lines):
            draw.text(
                (width // 2, top_y + index * line_height),
                line,
                fill=fill_color,
                font=font,
                anchor="mt",
            )

    def _title_card_layout(
        self,
        lines: tuple[str, ...],
        heading_size: int,
        body_size: int,
        available_width: int,
        draw: ImageDraw.ImageDraw,
    ) -> tuple[list[tuple[bool, str, int, int]], int]:
        """Lay the title card out inside the safe width.

        Returns ``(ops, total_height)`` where each op is
        ``(is_text, text, font_size, advance_px)``. Text rows are wrapped, never
        shrunk; a blank entry contributes exactly one line of spacing.
        """
        ops: list[tuple[bool, str, int, int]] = []
        total_height = 0
        for index, entry in enumerate(lines):
            is_heading = index == 0
            size = heading_size if is_heading else body_size
            font = self._get_font(size)
            spacing = int(size * _TITLE_CARD_LINE_SPACING)
            wrapped = _wrap_lyric_text(
                entry, size, available_width, available_width, self.font_family
            )
            if not wrapped:
                ops.append((False, "", size, spacing))
                total_height += spacing
            for row in wrapped:
                bbox = draw.textbbox((0, 0), row, font=font)
                advance = (bbox[3] - bbox[1]) + spacing
                ops.append((True, row, size, advance))
                total_height += advance
            if is_heading and len(lines) > 1:
                heading_gap = int(body_size * _TITLE_CARD_HEADING_GAP)
                ops.append((False, "", body_size, heading_gap))
                total_height += heading_gap
        return ops, total_height

    def _trim_title_card_ops(
        self,
        ops: list[tuple[bool, str, int, int]],
        total_height: int,
        available_height: int,
        available_width: int,
        draw: ImageDraw.ImageDraw,
    ) -> tuple[list[tuple[bool, str, int, int]], int]:
        """Keep the title card inside the band, marking any cut with an ellipsis.

        The API allows 20 entries of 200 characters, which overruns the band even
        at the floor font size. Rows past the band are dropped so nothing is drawn
        in the reserved lower third, and the last kept text row is re-wrapped with
        a trailing ellipsis so the truncation is visible instead of silent.
        """
        if total_height <= available_height:
            return ops, total_height

        kept: list[tuple[bool, str, int, int]] = []
        used = 0
        for op in ops:
            if used + op[3] > available_height:
                break
            kept.append(op)
            used += op[3]

        last_text = next(
            (index for index in range(len(kept) - 1, -1, -1) if kept[index][0]), None
        )
        if last_text is not None:
            _, text, size, advance = kept[last_text]
            ellipsized = self._ellipsize_row(text, size, available_width)
            if ellipsized != text:
                bbox = draw.textbbox((0, 0), ellipsized, font=self._get_font(size))
                new_advance = (bbox[3] - bbox[1]) + int(size * _TITLE_CARD_LINE_SPACING)
                if used - advance + new_advance <= available_height:
                    kept[last_text] = (True, ellipsized, size, new_advance)
                    used += new_advance - advance

        logger.warning(
            "Title card overflows the safe band at the minimum size:"
            " drawing %d of %d text rows",
            sum(1 for op in kept if op[0]),
            sum(1 for op in ops if op[0]),
        )
        return kept, used

    def _ellipsize_row(self, text: str, size: int, available_width: int) -> str:
        """Shorten one already-wrapped row so it ends in an ellipsis within the width."""
        font = self._get_font(size)
        candidate = text
        while candidate and font.getlength(candidate + "…") > available_width:
            candidate = candidate[:-1]
        return candidate + "…" if candidate else "…"

    def render_title_card(self, config: TitleCardConfig) -> Image.Image:
        width, height = self.resolution
        img = Image.new("RGB", (width, height), self.template.background_color)
        draw = ImageDraw.Draw(img)

        text_r, text_g, text_b = self.template.text_color

        if not config.lines:
            return img

        side = int(width * _TITLE_CARD_SIDE_MARGIN_FRACTION)
        vertical = int(height * _TITLE_CARD_VERTICAL_MARGIN_FRACTION)
        band_top = vertical
        band_bottom = self._lyric_band_bottom(height) - vertical
        available_width = width - 2 * side
        available_height = band_bottom - band_top

        heading_size = self.base_font_size * _TITLE_CARD_HEADING_SCALE
        body_size = heading_size - _TITLE_CARD_HEADING_BODY_GAP

        while True:
            ops, total_height = self._title_card_layout(
                config.lines, heading_size, body_size, available_width, draw
            )
            if total_height <= available_height or body_size <= _TITLE_CARD_MIN_BODY_FONT_SIZE:
                break
            heading_size -= 2
            body_size = max(
                _TITLE_CARD_MIN_BODY_FONT_SIZE, heading_size - _TITLE_CARD_HEADING_BODY_GAP
            )

        ops, total_height = self._trim_title_card_ops(
            ops, total_height, available_height, available_width, draw
        )

        # Centre in the safe band.
        y = band_top + max(0, (available_height - total_height) // 2)
        for is_text, text, size, advance in ops:
            if is_text:
                draw.text(
                    (width // 2, y),
                    text,
                    fill=(text_r, text_g, text_b),
                    font=self._get_font(size),
                    anchor="mt",
                )
            y += advance

        return img
