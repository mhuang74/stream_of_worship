"""Editable 1280 × 720 motion graphics for both localized cuts."""

from functools import lru_cache
from math import sin
from pathlib import Path
from subprocess import check_output

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 1280, 720
LEFT, RIGHT = 120, 1160
INK = "#f7f6ff"
MUTED = "#bbc6df"
PANEL = "#172137"
ROW = "#222e48"
BORDER = "#455476"
LILAC = "#e1d4ff"
LILAC_BG = "#39345b"
MINT = "#a3edda"
MINT_BG = "#153e42"
BLUE = "#a8ccff"
BLUE_BG = "#233d63"

LABELS = {
    "en": {
        "catalog": "Song catalog",
        "set": "Your songset",
        "add": "Add",
        "arrange": "Arrange",
        "bridge": "Bridge",
        "pre": "Pre-chorus",
        "intro": "Intro",
        "verse": "Verse",
        "chorus": "Chorus",
        "duplicate": "Duplicate",
        "remove": "Remove",
        "start": "Starts here",
        "transition": "Generated Transition",
        "version": "Version 1",
        "generating": "Generating…",
        "ready": "Ready",
        "use": "Use",
        "using": "In use",
        "preview": "Preview",
        "playing": "Playing preview",
        "instrumental": "Instrumental",
        "render": "Generate lyrics video",
    },
    "zh-Hant": {
        "catalog": "詩歌目錄",
        "set": "你的歌單",
        "add": "加入",
        "arrange": "編排",
        "bridge": "橋段",
        "pre": "預副歌",
        "intro": "前奏",
        "verse": "主歌",
        "chorus": "副歌",
        "duplicate": "複製",
        "remove": "移除",
        "start": "從這裡開始",
        "transition": "生成轉場",
        "version": "版本 1",
        "generating": "生成中…",
        "ready": "已完成",
        "use": "使用",
        "using": "使用中",
        "preview": "試聽",
        "playing": "試聽中",
        "instrumental": "器樂",
        "render": "製作歌詞影片",
    },
}


def ramp(value, start, end):
    x = min(1, max(0, (value - start) / (end - start)))
    return x * x * (3 - 2 * x)


def gradient(width, height, colors, center=(0.8, 0.15)):
    y, x = np.ogrid[0 : 1 : complex(height), 0 : 1 : complex(width)]
    distance = np.sqrt((x - center[0]) ** 2 + (y - center[1]) ** 2)
    glow = np.maximum(1 - distance * 0.84, 0)[..., None]
    start, end = (np.array(color) for color in colors)
    image = start + (end - start) * glow**1.9
    # Stable fine grain prevents banding in the encoded gradient.
    grain = np.random.default_rng(10).uniform(-0.67, 0.67, (height, width, 1))
    return Image.fromarray(np.uint8(np.clip(image + grain, 0, 255)))


class Motion:
    def __init__(self, storyboard, scratch):
        self.story = storyboard
        self.background = gradient(WIDTH, HEIGHT, [(13, 18, 34), (46, 43, 84)])
        self.lyric_background = gradient(854, 383, [(17, 50, 60), (71, 87, 127)], (0.76, 0.07))
        overlay = Image.new("RGBA", self.lyric_background.size)
        draw = ImageDraw.Draw(overlay)
        draw.ellipse((580, -260, 1130, 190), fill=(185, 238, 227, 20))
        draw.polygon(
            [(0, 302), (210, 262), (414, 309), (667, 232), (854, 271), (854, 383), (0, 383)],
            fill=(11, 27, 44, 140),
        )
        draw.polygon(
            [(0, 327), (172, 311), (466, 343), (703, 291), (854, 329), (854, 383), (0, 383)],
            fill=(10, 18, 34, 150),
        )
        self.lyric_background.paste(overlay, mask=overlay.getchannel("A"))
        geist = (
            Path(__file__).resolve().parents[1]
            / "node_modules"
            / "@fontsource-variable"
            / "geist"
            / "files"
            / "geist-latin-wght-normal.woff2"
        )
        self.geist = scratch / "Geist.ttf"
        with TTFont(geist) as font:
            font.flavor = None
            font.save(self.geist)

    @lru_cache(maxsize=64)
    def font(self, size, bold, chinese):
        if chinese:
            style = "Bold" if bold else "Regular"
            file, index = check_output(
                ["fc-match", "-f", "%{file}\n%{index}", f"Noto Sans CJK TC:style={style}"],
                text=True,
            ).splitlines()
            return ImageFont.truetype(file, size, index=int(index))
        font = ImageFont.truetype(self.geist, size)
        font.set_variation_by_axes([690 if bold else 490])
        return font

    @lru_cache(maxsize=192)
    def text_mask(self, text, size, bold):
        chinese = any("\u3000" <= character <= "\uffef" for character in text)
        font = self.font(size, bold, chinese)
        left, top, right, bottom = font.getbbox(text)
        mask = Image.new("L", (right - left, bottom - top))
        ImageDraw.Draw(mask).text((-left, -top), text, font=font, fill=255)
        return mask

    def text(self, x, y, text, size=36, color=INK, bold=False, anchor="lm"):
        mask = self.text_mask(text, size, bold)
        offset = {"lm": 0, "mm": mask.width / 2, "rm": mask.width}[anchor]
        self.image.paste(color, (round(x - offset), round(y - mask.height / 2)), mask)

    def box(self, x, y, w, h, color, radius=16, outline=None, width=2):
        self.draw.rounded_rectangle((x, y, x + w, y + h), radius, color, outline, width)

    def pill(self, x, y, w, name, fill=ROW, ink=INK, size=34, outline=None):
        self.box(x, y, w, 60, fill, 13, outline)
        self.text(x + w / 2, y + 30, name, size, ink, True, "mm")

    def panel(self, x, y, w, h):
        self.box(x, y + 8, w, h, "#10182b", 24)
        self.box(x, y, w, h, PANEL, 24, BORDER)

    def triangle(self, x, y, color):
        self.draw.polygon([(x, y - 12), (x + 20, y), (x, y + 12)], fill=color)

    def point(self, x, y, age):
        if not -0.25 <= age <= 0.58:
            return
        radius = 16 + 15 * ramp(age, 0, 0.58)
        self.draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=INK, width=3)
        self.draw.polygon(
            [(x, y), (x + 6, y + 26), (x + 11, y + 19), (x + 20, y + 16)],
            fill=INK,
            outline="#151c36",
            width=2,
        )

    def catalog(self, age):
        self.panel(LEFT, 166, 540, 386)
        self.panel(684, 166, 476, 386)
        self.text(150, 210, self.labels["catalog"], 36, bold=True)
        self.text(714, 210, self.labels["set"], 36, bold=True)
        for index, (song, added_at, tint) in enumerate(
            zip(self.songs, (1.55, 3.62), (LILAC, MINT))
        ):
            y = 249 + index * 100
            self.box(148, y, 484, 78, ROW, 13)
            self.text(168, y + 39, song, 37, tint, True)
            if age >= added_at:
                self.box(486, y + 9, 126, 60, MINT_BG, 13)
                self.draw.line([(535, y + 38), (545, y + 48), (563, y + 28)], MINT, 5)
            else:
                self.pill(486, y + 9, 126, f"+ {self.labels['add']}", LILAC_BG, INK, 32)
            self.point(552, y + 39, age - added_at)
            self.box(711, y, 422, 78, "#151e32", 13, BORDER)
            reveal = ramp(age, added_at, added_at + 0.36)
            if reveal:
                offset = (1 - reveal) * 36
                self.box(711 + offset, y, 422 - offset, 78, ROW, 13)
                self.text(735 + offset, y + 39, str(index + 1), 32, tint, True)
                self.text(789 + offset, y + 39, song, 38, tint, True)
        self.pill(928, 467, 204, self.labels["arrange"], LILAC, "#262044")
        self.point(1028, 495, age - 6.72)

    def repeat(self, age):
        self.panel(LEFT, 166, RIGHT - LEFT, 386)
        self.text(154, 210, self.labels["arrange"], 38, bold=True)
        self.text(1124, 210, self.songs[0], 34, LILAC, True, "rm")
        self.box(154, 259, 972, 122, ROW)
        self.text(184, 292, "01", 26, LILAC)
        self.text(240, 322, self.labels["bridge"], 44, LILAC, True)
        self.pill(868, 290, 226, "+ " + self.labels["duplicate"], LILAC_BG, LILAC)
        self.point(1000, 321, age - 4.4)
        reveal = ramp(age, 4.4, 4.9)
        if reveal:
            slide = 28 * (1 - reveal)
            self.box(154, 398 + slide, 972, 122, LILAC_BG, 16, LILAC)
            self.text(184, 431 + slide, "02", 26, LILAC)
            self.text(240, 460 + slide, self.labels["bridge"], 44, LILAC, True)
            self.draw.arc((1061, 441 + slide, 1098, 478 + slide), -28, 284, LILAC, 4)
            self.draw.polygon(
                [(1080, 433 + slide), (1096, 444 + slide), (1079, 448 + slide)], fill=LILAC
            )

    def trim(self, age):
        self.panel(LEFT, 166, RIGHT - LEFT, 386)
        self.text(154, 210, self.labels["arrange"], 38, bold=True)
        self.text(1124, 210, self.songs[1], 34, MINT, True, "rm")
        removed = 0
        for index, (label, cut) in enumerate([("intro", 1.5), ("verse", 2.55), ("pre", 8.0)]):
            collapse = ramp(age, cut + 0.14, cut + 0.47)
            y = 252 + 91 * (index - removed)
            removed += collapse
            active = label == "pre"
            if collapse == 1:
                continue
            if collapse:
                self.box(154, y, 972, 76 * (1 - collapse), "#402d46", 10)
                continue
            self.box(154, y, 972, 76, MINT_BG if active else ROW, 13, MINT if active else None)
            self.text(184, y + 38, self.labels[label], 41, MINT if active else INK, True)
            if active and age >= 3.05:
                self.pill(812, y + 8, 281, self.labels["start"], MINT, "#11352f")
            if not active:
                self.pill(865, y + 8, 226, "× " + self.labels["remove"], "#40334d", "#ffdbec")
                self.point(987, y + 38, age - cut)

    def timeline(self, y, play=None):
        labels = ("bridge", "instrumental", "pre")
        names = (self.songs[0], "", self.songs[1])
        colors = ((LILAC_BG, LILAC), (BLUE_BG, BLUE), (MINT_BG, MINT))
        edges = (154, 442, 833, 1126)
        for index, (name, label, (bg, fg)) in enumerate(zip(names, labels, colors)):
            x, right = edges[index : index + 2]
            self.box(x, y, right - x - 5, 126, bg, 13, fg if play == index else None, 4)
            if name:
                self.text(x + 19, y + 33, name, 30, fg)
            self.text(
                (x + right) / 2, y + (70 if name else 52), self.labels[label], 37, fg, True, "mm"
            )
            for bar in range(20):
                height = 6 + 8 * abs(sin(index * 1.6 + bar * 1.64))
                bx = x + 20 + bar * (right - x - 45) / 19
                self.draw.line((bx, y + 105 - height, bx, y + 105 + height), fg, 3)
        return edges

    def transition(self, age):
        self.panel(LEFT, 166, RIGHT - LEFT, 386)
        self.text(154, 210, self.labels["transition"], 39, bold=True)
        self.timeline(252)
        self.box(154, 405, 972, 106, ROW)
        self.text(184, 439, self.labels["version"], 36, bold=True)
        self.text(
            184,
            483,
            self.labels["ready"] if age >= 3.5 else self.labels["generating"],
            30,
            MINT if age >= 3.5 else MUTED,
        )
        if age < 3.5:
            progress = 0.2 + 0.8 * ramp(age, 0, 3.5)
            self.box(635, 451, 438, 12, BORDER, 6)
            self.box(635, 451, 438 * progress, 12, BLUE, 6)
            return
        self.pill(645, 429, 195, self.labels["using" if age >= 5.75 else "use"], MINT, "#11352f")
        self.box(856, 429, 236, 60, BLUE_BG, 13)
        self.triangle(882, 459, BLUE)
        self.text(986, 459, self.labels["preview"], 36, BLUE, True, "mm")
        self.point(742, 460, age - 5.75)
        self.point(960, 460, age - 8.72)

    def handoff(self, age):
        self.panel(LEFT, 166, RIGHT - LEFT, 386)
        self.triangle(154, 211, INK)
        self.text(188, 211, self.labels["playing"], 37, bold=True)
        self.text(1124, 211, self.scene[self.locale]["caption"], 34, MUTED, True, "rm")
        markers = self.story["handoff"]
        progress = np.interp(age + markers[0], markers, [0, 1, 2, 3])
        edges = self.timeline(252, min(2, int(progress)))
        x = np.interp(progress, (0, 1, 2, 3), edges)
        self.draw.line((x, 245, x, 388), INK, 4)
        self.draw.ellipse((x - 8, 237, x + 8, 253), INK)

    def tv(self, age):
        if age < 1.8:
            self.panel(LEFT, 166, RIGHT - LEFT, 386)
            self.timeline(219)
            self.pill(399, 408, 482, self.labels["render"], LILAC, "#262044", 39)
            self.point(640, 437, age - 1.49)
            return
        self.box(177, 151, 926, 423, "#0e1527", 24, BLUE, 2)
        self.image.paste(self.lyric_background, (213, 170))
        self.draw.line((254, 574, 227, 599), BORDER, 8)
        self.draw.line((1026, 574, 1053, 599), BORDER, 8)
        lyrics = self.story["lyrics"]
        pair = 2 * (age >= 6.0)
        self.text(640, 317, lyrics[pair], 68, INK, True, "mm")
        self.text(640, 413, lyrics[pair + 1], 61, "#dbedff", True, "mm")

    def close(self, age):
        self.text(640, 291, "Stream of Worship", 90, INK, True, "mm")
        self.text(640, 401, self.scene[self.locale]["title"], 52, LILAC, True, "mm")
        self.draw.line((540, 472, 740, 472), BORDER, 2)

    def frame(self, locale, time, *, draft=False):
        self.scene = next(scene for scene in self.story["scenes"] if time < scene["until"])
        self.locale = locale
        self.labels = LABELS[locale]
        self.songs = self.story["songs"][locale]
        self.image = self.background.copy()
        self.draw = ImageDraw.Draw(self.image)
        if self.scene["id"] != "close":
            self.text(LEFT, 102, self.scene[locale]["title"], 67, bold=True)
        getattr(self, self.scene["id"])(time - self.scene["at"])
        self.draw.line((LEFT, 618, RIGHT, 618), BORDER, 3)
        edge = LEFT + (RIGHT - LEFT) * time / self.story["duration"]
        self.draw.line((LEFT, 618, edge, 618), LILAC, 4)
        if draft:
            self.text(RIGHT, 42, "DRAFT · 無旁白", 24, MUTED, True, "rm")
        return self.image
