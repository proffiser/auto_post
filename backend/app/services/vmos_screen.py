"""Bounded OCR of a VMOS screenshot for TikTok builds with no UI tree.

This is a fallback to accessibility, not a general-purpose visual agent. Every
tap made from OCR must be preceded and followed by an explicit screen check.
"""

from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass
import io
import os
import re
import subprocess
import unicodedata

from PIL import Image, ImageChops, ImageStat

from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError


def _fold(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    return re.sub(r"\s+", " ", "".join(c for c in value if not unicodedata.combining(c))).strip()


@dataclass(frozen=True)
class ScreenLine:
    text: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2


@dataclass(frozen=True)
class PhoneScreen:
    lines: tuple[ScreenLine, ...]
    image: bytes = b""
    words: tuple[ScreenLine, ...] = ()

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    def find(self, phrase: str, *, min_y: int = 0, max_y: int = 2400,
             max_x: int = 1080) -> ScreenLine | None:
        wanted = _fold(phrase)
        return next((line for line in self.lines
                     if wanted in _fold(line.text) and
                     min_y <= line.center[1] <= max_y and line.left <= max_x), None)

    def find_word(self, word: str, *, min_y: int = 0, max_y: int = 2400) -> ScreenLine | None:
        wanted = _fold(word)
        return next((item for item in self.words if _fold(item.text) == wanted and
                     min_y <= item.center[1] <= max_y), None)

    def has_handle(self, handle: str) -> bool:
        wanted = "@" + handle.strip().lstrip("@").casefold()
        return any(re.search(re.escape(wanted) + r"(?![a-z0-9._])",
                             _fold(line.text).replace(" ", "")) is not None
                   for line in self.lines)

    def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        if not self.image:
            raise VMOSCloudError("Нет снимка для проверки экрана")
        with Image.open(io.BytesIO(self.image)) as source:
            if source.size != (1080, 2400):
                raise VMOSCloudError("Неожиданный размер экрана телефона")
            return source.convert("RGB").getpixel((x, y))

    def video_menu_y(self) -> int | None:
        """Locate TikTok's three-dot menu; its height varies with the video UI."""
        if not self.image:
            return None
        with Image.open(io.BytesIO(self.image)) as source:
            if source.size != (1080, 2400):
                return None
            pixels = source.convert("RGB").load()
            runs: list[list[int]] = []
            run: list[int] = []
            for y in range(1500, 2110):
                # A five-point sample also matches the comment bubble's
                # outline on this TikTok build. Measure complete bright blobs
                # so a tap never opens comments instead of the share menu.
                segments: list[tuple[int, int]] = []
                start: int | None = None
                for x in range(950, 1041):
                    red, green, blue = pixels[x, y]
                    bright = min(red, green, blue) > 210
                    if bright and start is None:
                        start = x
                    elif not bright and start is not None:
                        if 6 <= x - start <= 22:
                            segments.append((start, x - 1))
                        start = None
                if start is not None and 6 <= 1041 - start <= 22:
                    segments.append((start, 1040))
                found = len(segments) == 3 and all(
                    15 < (segments[index + 1][0] + segments[index + 1][1]
                          - segments[index][0] - segments[index][1]) / 2 < 35
                    for index in (0, 1)
                )
                if found:
                    run.append(y)
                    continue
                if 5 <= len(run) <= 22:
                    runs.append(run)
                run = []
            if 5 <= len(run) <= 22:
                runs.append(run)
            if not runs:
                return None
            # The comment bubble can also contain three bright dots. The
            # share menu is the lowest matching control in the video sidebar.
            lowest = max(runs, key=lambda run: run[-1])
            return lowest[len(lowest) // 2]

    def red_pixels(self, box: tuple[int, int, int, int]) -> int:
        with Image.open(io.BytesIO(self.image)) as source:
            pixels = source.convert("RGB").crop(box).getdata()
            return sum(1 for red, green, blue in pixels
                       if red > 155 and red > green * 1.45 and red > blue * 1.25)

    def gallery_video_tab(self) -> ScreenLine | None:
        """Use the actual word, not the midpoint of an entire grouped tab row."""
        labels = {_fold(name) for name in ("Видео", "Video", "Videos", "Vidéos", "Bugeo")}
        words = [word for word in self.words
                 if _fold(word.text) in labels and 180 <= word.center[1] <= 350]
        if len(words) == 1:
            return words[0]
        if words:
            return None
        lines = [line for line in self.lines
                 if _fold(line.text) in labels and 180 <= line.center[1] <= 350]
        return lines[0] if len(lines) == 1 else None

    def gallery_video_tab_selected(self) -> bool:
        """Check the underline of TikTok's Video filter without OCR on thumbnails."""
        if not self.image:
            return False
        label = self.gallery_video_tab()
        if label is None:
            return False
        with Image.open(io.BytesIO(self.image)) as source:
            if source.size != (1080, 2400):
                return False
            pixels = source.convert("RGB").load()
            center = label.center[0]
            for y in range(329, 338):
                underline = sum(max(pixels[x, y]) < 80
                                for x in range(max(0, center - 60), min(1080, center + 60)))
                if underline > 100:
                    return True
        return False

    def selected_profile_tab(self, share_bottom: int) -> tuple[int, int] | None:
        """Locate TikTok's short black underline under the selected profile tab.

        The profile may reopen on its private/stories tab. Checking this marker
        before opening a tile prevents us from treating a private item as the
        newest public post. Coordinates are in the normalized 1080x2400 frame.
        """
        if not self.image:
            return None
        with Image.open(io.BytesIO(self.image)) as source:
            if source.size != (1080, 2400):
                return None
            pixels = source.convert("RGB").load()
            sectors = ((80, 260), (350, 530), (620, 800), (890, 1070))

            def dark_run(left: int, right: int, y: int) -> int:
                return sum(1 for x in range(left, right)
                           if max(pixels[x, y]) < 80)

            for y in range(max(0, share_bottom + 150),
                           min(2392, share_bottom + 440)):
                for index, (left, right) in enumerate(sectors):
                    width = dark_run(left, right, y)
                    # On Samsung's Russian build the first dark video tile
                    # begins immediately below the selected-tab underline.
                    # The row above is the reliable separator.
                    if 90 <= width <= 150 and dark_run(left, right, y - 2) < 40:
                        return index, y
        return None

    def public_grid_tile_y(self, tab_y: int) -> int | None:
        """Find a safe point inside the first row of public video thumbnails.

        TikTok sometimes inserts a full-width card between the tab underline
        and the grid. A fixed offset from the tab can tap that card instead of
        a video. Adjacent thumbnails have sustained visual differences across
        both column boundaries; the card does not.
        """
        if not self.image:
            return None
        with Image.open(io.BytesIO(self.image)) as source:
            if source.size != (1080, 2400):
                return None
            pixels = source.convert("RGB").load()

            def contrast(start: int) -> float:
                total = 0
                for y in range(start, start + 40):
                    for left, right in ((340, 380), (700, 740)):
                        a, b = pixels[left, y], pixels[right, y]
                        total += sum(abs(a[channel] - b[channel]) for channel in range(3))
                return total / 80

            for y in range(tab_y + 140, min(tab_y + 550, 1700), 20):
                if y + 120 >= 2200:
                    break
                if all(contrast(y + offset) > 100 for offset in (0, 40, 80)):
                    return y + 80
            # Similar creatives can make adjacent tiles look almost identical.
            # On the verified three-column grid, white separators remain
            # visible while pixels on both sides belong to the thumbnails.
            for y in range(tab_y + 140, min(tab_y + 550, 1700), 20):
                if y + 80 >= 2200:
                    break
                if all(
                    all(min(pixels[x, y + offset]) > 235
                        for x in (359, 360, 719, 720))
                    and sum(max(pixels[x, y + offset]) < 220
                            for x in (350, 367, 710, 727)) >= 3
                    for offset in (0, 30, 60)
                ):
                    return y + 80
        return None

    def copy_link_icon(self, label: ScreenLine) -> tuple[int, int] | None:
        """Locate the blue TikTok link icon above a share-sheet label."""
        if not self.image:
            return label.center
        icon_y = label.top - 100
        icon_x = label.center[0]
        if not 0 <= icon_x < 1080 or not 0 <= icon_y - 30 < 2400:
            return None
        with Image.open(io.BytesIO(self.image)) as source:
            if source.size != (1080, 2400):
                return None
            pixels = source.convert("RGB").load()
            blue = 0
            for y in (icon_y - 30, icon_y):
                for x in (icon_x - 35, icon_x, icon_x + 35):
                    if not 0 <= x < 1080:
                        continue
                    red, green, value = pixels[x, y]
                    if red < 120 and 60 < green < 180 and value > 180 and value > green + 45:
                        blue += 1
            return (icon_x, icon_y) if blue >= 2 else None

    def region_text(self, box: tuple[int, int, int, int], *, languages: str = "fra+eng") -> str:
        """Read a high-contrast button missed by the whole-screen OCR pass."""
        if not self.image:
            raise VMOSCloudError("Нет снимка для проверки кнопки")
        with Image.open(io.BytesIO(self.image)) as source:
            if source.size != (1080, 2400):
                raise VMOSCloudError("Неожиданный размер экрана телефона")
            cropped = io.BytesIO()
            source.crop(box).save(cropped, format="PNG")
        try:
            result = subprocess.run(
                ["tesseract", "stdin", "stdout", "-l", languages, "--psm", "7"],
                input=cropped.getvalue(), stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=10, check=False,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise VMOSCloudError("Не удалось прочитать кнопку на экране") from exc
        if result.returncode:
            raise VMOSCloudError("Не удалось прочитать кнопку на экране")
        return result.stdout.decode("utf-8", "replace")

    def avatar_difference(self, other: PhoneScreen) -> float:
        box = (420, 300, 660, 540)
        with Image.open(io.BytesIO(self.image)) as left, \
             Image.open(io.BytesIO(other.image)) as right:
            delta = ImageChops.difference(left.convert("RGB").crop(box),
                                          right.convert("RGB").crop(box))
            return sum(ImageStat.Stat(delta).mean) / 3


def _recognize(image: bytes) -> PhoneScreen:
    try:
        with Image.open(io.BytesIO(image)) as source:
            if source.size not in ((1080, 2340), (1080, 2400)):
                raise VMOSCloudError("Неожиданный размер экрана телефона")
            if source.size == (1080, 2340):
                # VMOS can return the phone's native 19.5:9 frame even when
                # 1080x2400 was requested. Touch coordinates and the rest of
                # the screen reader use the requested 1080x2400 space.
                normalized = io.BytesIO()
                source.resize((1080, 2400), Image.Resampling.BILINEAR).save(
                    normalized, format="PNG",
                )
                image = normalized.getvalue()
    except (OSError, ValueError) as exc:
        raise VMOSCloudError("Некорректный снимок телефона") from exc
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "fra+eng+rus", "--psm", "11", "tsv"],
            input=image, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=20, check=False,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VMOSCloudError("Не удалось распознать экран телефона") from exc
    if result.returncode:
        raise VMOSCloudError("Не удалось распознать экран телефона")
    groups: dict[tuple[str, str, str], list[tuple[int, int, int, int, str]]] = {}
    # Tesseract emits literal text, not CSV-quoted fields. A recognized quote
    # must not consume later rows and hide navigation/confirmation labels.
    for row in csv.DictReader(io.StringIO(result.stdout.decode("utf-8", "replace")),
                              delimiter="\t", quoting=csv.QUOTE_NONE):
        word = (row.get("text") or "").strip()
        try:
            confidence = float(row.get("conf") or -1)
            left, top = int(row["left"]), int(row["top"])
            width, height = int(row["width"]), int(row["height"])
        except (TypeError, ValueError):
            continue
        if not word or confidence < 35 or width < 1 or height < 1:
            continue
        key = (row["block_num"], row["par_num"], row["line_num"])
        groups.setdefault(key, []).append((left, top, left + width, top + height, word))
    lines = []
    single_words = []
    for words in groups.values():
        words.sort(key=lambda item: item[0])
        single_words.extend(ScreenLine(word[4], *word[:4]) for word in words)
        lines.append(ScreenLine(
            " ".join(word[4] for word in words),
            min(word[0] for word in words), min(word[1] for word in words),
            max(word[2] for word in words), max(word[3] for word in words),
        ))
    lines.sort(key=lambda line: (line.top, line.left))
    single_words.sort(key=lambda line: (line.top, line.left))
    return PhoneScreen(tuple(lines), image, tuple(single_words))


async def screen(vmos: VMOSCloudClient, pad_code: str) -> PhoneScreen:
    image = await vmos.screenshot(pad_code)
    return await asyncio.to_thread(_recognize, image)
