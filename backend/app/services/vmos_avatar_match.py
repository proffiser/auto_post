"""Match the selected image itself, independent of gallery order/MediaStore."""
from __future__ import annotations

import io
import math
from dataclasses import dataclass

from PIL import Image, ImageOps

from app.services.vmos_avatar_media import AvatarError


def load_image(data: bytes) -> Image.Image:
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > 25_000_000:
                raise ValueError()
            source.load()
            return ImageOps.exif_transpose(source).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise AvatarError("AVATAR_IMAGE_INVALID", "Выбранное изображение не удалось открыть.") from None


def distance(actual: Image.Image, reference: Image.Image, *, ring=False, circle=False) -> float:
    actual = actual.resize((32, 32), Image.Resampling.LANCZOS).convert("L")
    reference = reference.resize((32, 32), Image.Resampling.LANCZOS).convert("L")
    a, b = list(actual.getdata()), list(reference.getdata())
    indices = [i for i in range(1024)
               if (not (circle or ring) or math.hypot(i % 32 - 15.5, i // 32 - 15.5) < 14.5)
               and (not ring or math.hypot(i % 32 - 15.5, i // 32 - 15.5) > 7)]
    left, right = [a[i] for i in indices], [b[i] for i in indices]
    mean_a, mean_b = sum(left) / len(left), sum(right) / len(right)
    std_a = (sum((v - mean_a) ** 2 for v in left) / len(left)) ** .5
    std_b = (sum((v - mean_b) ** 2 for v in right) / len(right)) ** .5
    if min(std_a, std_b) < 6:
        # Flat-colour images cannot be identified safely among empty cells.
        return 255
    scale = std_b / std_a
    return sum(abs((x - mean_a) * scale - (y - mean_b)) for x, y in zip(left, right)) / len(left)


@dataclass(frozen=True)
class ImageMatch:
    box: tuple[int, int, int, int]
    score: float

    @property
    def center(self):
        a, b, c, d = self.box
        return (a + c) // 2, (b + d) // 2


def gallery_match(screenshot: bytes, reference: bytes) -> ImageMatch:
    screen, image = load_image(screenshot), load_image(reference)
    if screen.size != (1080, 2400):
        raise AvatarError("AVATAR_GALLERY_UNRECOGNIZED", "Неизвестный размер галереи телефона.")
    reference = ImageOps.fit(image, (64, 64))
    matches = []
    # Both observed galleries are supported. Vertical coordinates are searched
    # because Android's 2340px frame is normalized to 2400px for screenshots.
    for columns, stride, width in ((4, 270, 270), (3, 364, 352)):
        for ratio in (1, 2400 / 2340):
            height = round(width * ratio)
            for column in range(columns):
                x = column * stride
                for y in range(180, 2050 - height, 8):
                    margin = round(width * .08)
                    box = (x + margin, y + margin, x + width - margin, y + height - margin)
                    # Compare equivalent interiors, excluding tile borders and
                    # selection indicators in their top corners.
                    ref = reference.crop((5, 5, 59, 59))
                    score = distance(screen.crop(box), ref)
                    matches.append(ImageMatch((x, y, x + width, y + height), score))
    matches.sort(key=lambda m: m.score)
    best = matches[0]
    # Refine y to avoid making a match depend on an eight-pixel grid.
    x1, y1, x2, y2 = best.box
    margin = round((x2 - x1) * .08)
    for delta in range(-7, 8):
        score = distance(screen.crop((x1 + margin, y1 + delta + margin,
                                     x2 - margin, y2 + delta - margin)),
                         reference.crop((5, 5, 59, 59)))
        if score < best.score:
            best = ImageMatch((x1, y1 + delta, x2, y2 + delta), score)
    # Gallery thumbnails can have an inset border and a slightly stretched
    # height. Refine geometry within the same tile, retaining the image-match
    # threshold and checking competing tiles with the same precision.
    candidates = [best]
    for match in matches:
        if all(math.dist(match.center, m.center) > (m.box[2] - m.box[0]) * .65
               for m in candidates):
            candidates.append(match)
        if len(candidates) == 4:
            break
    refined = []
    for candidate in candidates:
        box = candidate.box
        limits = [(value - 8, value + 8) for value in box]
        for _ in range(2):
            for coordinate in range(4):
                for value in range(limits[coordinate][0], limits[coordinate][1] + 1, 2):
                    trial = list(box)
                    trial[coordinate] = value
                    left, top, right, bottom = trial
                    if left < 0 or right > screen.width:
                        continue
                    mx, my = round((right - left) * .08), round((bottom - top) * .08)
                    score = distance(screen.crop((left + mx, top + my, right - mx, bottom - my)),
                                     reference.crop((5, 5, 59, 59)))
                    if score < candidate.score:
                        candidate = ImageMatch(tuple(trial), score)
                        box = candidate.box
        refined.append(candidate)
    matches = sorted(refined, key=lambda m: m.score)
    best = matches[0]
    distinct = next((m for m in matches
                     if math.dist(m.center, best.center) > (x2 - x1) * .65), None)
    if best.score > 18 or distinct and distinct.score - best.score < 5:
        raise AvatarError("AVATAR_IMAGE_NOT_IDENTIFIED",
                          "Не удалось однозначно найти выбранный аватар в галерее. Случайное фото не выбрано.")
    return best


def editor_avatar_matches(screenshot: bytes, reference: bytes, center: tuple[int, int]) -> bool:
    screen, image = load_image(screenshot), load_image(reference)
    template = ImageOps.fit(image, (64, 64))
    cx, cy = center
    # Read the avatar around its native camera overlay, excluding that overlay
    # and the circle boundary. Contrast normalization handles TikTok's dimming.
    return any(distance(screen.crop((cx - width // 2, cy - height // 2,
                                     cx + width // 2, cy + height // 2)), template, ring=True) < 20
               for width in (300, 310, 320, 330, 340)
               for height in (width, round(width * 2400 / 2340)))
