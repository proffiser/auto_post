"""Verified gallery/crop steps used by the existing profile editor."""
from __future__ import annotations

import asyncio
import re

from app.services.vmos_avatar_media import AvatarError
from app.services.vmos_avatar_match import gallery_match, editor_avatar_matches
from app.services.vmos_native_identity import native_editor_handle

GALLERY = ("Недавнее", "Recent", "Recents", "All media", "Все файлы", "Tous les fichiers")
CROP = ("Обрезать", "Crop", "Recadrer")
NEXT = {"Далее", "Далее (1)", "Next", "Next (1)", "Suivant", "Suivant (1)", "OK"}
SAVE = {"Сохранить", "Save", "Enregistrer"}


def bounds(node):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
    if not match:
        raise AvatarError("AVATAR_UI_UNRECOGNIZED", "Не удалось определить кнопку в галерее.")
    return tuple(map(int, match.groups()))


def next_action(nodes):
    actions = [n for n in nodes if n.get("text") in NEXT and n.get("enabled") == "true"
               and n.get("class") == "android.widget.Button" and bounds(n)[1] > 1800]
    if not actions:
        raise AvatarError("AVATAR_SELECTION_UNCONFIRMED", "TikTok не показал кнопку подтверждения выбранного фото.")
    boxes = [bounds(n) for n in actions]
    left, top = max(b[0] for b in boxes), max(b[1] for b in boxes)
    right, bottom = min(b[2] for b in boxes), min(b[3] for b in boxes)
    if left >= right or top >= bottom:
        raise AvatarError("AVATAR_UI_UNRECOGNIZED", "TikTok показал неоднозначные кнопки выбора фото.")
    return {"bounds": f"[{left},{top}][{right},{bottom}]"}


async def allow_gallery(phone, current):
    text = current.text.casefold()
    if not ("tiktok" in text and any(word in text for word in ("фото и видео", "photos and videos"))):
        return current
    focus = await phone.vmos.phone_command(phone.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
    if "permissioncontroller/" not in focus:
        raise AvatarError("AVATAR_PERMISSION_UNRECOGNIZED", "Не удалось подтвердить системный запрос доступа к фото.")
    allow = next((line for label in ("РАЗРЕШИТЬ КО ВСЕМ", "Allow all", "Allow access to all photos")
                  if (line := current.find(label, min_y=900))), None)
    if allow is None:
        raise AvatarError("AVATAR_PERMISSION_REQUIRED", "TikTok не получил доступ к выбранному аватару в галерее.")
    await phone._screen_tap(*allow.center)
    after = await phone._screen()
    if after.find("РАЗРЕШИТЬ КО ВСЕМ") or after.find("Allow all"):
        raise AvatarError("AVATAR_PERMISSION_REQUIRED", "Android не подтвердил доступ TikTok к галерее.")
    return after


async def save_crop(phone, before_save=None):
    nodes = await phone._native_nodes()
    checkboxes = [n for n in nodes if n.get("class") == "android.widget.CheckBox"
                  and n.get("enabled") == "true"]
    if len(checkboxes) != 1:
        raise AvatarError("AVATAR_STORY_UNCONFIRMED", "Не удалось проверить отключение публикации аватара в историю.")
    if checkboxes[0].get("checked") == "true":
        await phone._native_tap(checkboxes[0])
        nodes = await phone._native_nodes()
        checkboxes = [n for n in nodes if n.get("class") == "android.widget.CheckBox"
                      and n.get("enabled") == "true"]
    if len(checkboxes) != 1 or checkboxes[0].get("checked") != "false":
        raise AvatarError("AVATAR_STORY_UNCONFIRMED", "Не удалось отключить публикацию фото в историю.")
    buttons = [n for n in nodes if n.get("class") == "android.widget.Button"
               and n.get("text") in SAVE and n.get("enabled") == "true"]
    if len(buttons) != 1:
        raise AvatarError("AVATAR_SAVE_UNAVAILABLE", "TikTok не показал сохранение аватара без публикации в историю.")
    if before_save:
        await before_save()
    await phone._native_tap(buttons[0])


async def apply_avatar(phone, expected_handle, image, *, before_save=None, force=False):
    from app.services.vmos_profile_phone import TikTokAccountMismatch
    await phone.open_editor(expected_handle)
    nodes = await phone._native_nodes()
    expected = expected_handle.strip().lstrip("@").casefold()
    if native_editor_handle(nodes) != expected:
        raise TikTokAccountMismatch(native_editor_handle(nodes) or "")
    size = await phone.vmos.phone_command(phone.pad_code, "wm size")
    sizes = re.findall(r"(\d+)x(\d+)", size)
    if not sizes or tuple(map(int, sizes[-1])) not in {(1080, 2340), (1080, 2400)}:
        raise AvatarError("AVATAR_UI_UNRECOGNIZED", "Неизвестный размер экрана для смены аватара.")
    native_height = int(sizes[-1][1])

    async def matches(nodes, current):
        camera = [n for n in nodes if n.get("content-desc") in {"Камера", "Camera", "Appareil photo"}
                  and n.get("enabled") == "true"]
        if len(camera) != 1:
            return False
        x1, y1, x2, y2 = bounds(camera[0])
        center = ((x1 + x2) // 2, round((y1 + y2) / 2 * 2400 / native_height))
        return await asyncio.to_thread(editor_avatar_matches, current.image, image, center)

    current = await phone._screen()
    if not force and await matches(nodes, current):
        return
    photos = [n for n in nodes if n.get("text") in {"Изменить фото", "Change photo", "Changer de photo"}
              and n.get("enabled") == "true"]
    if len(photos) != 1:
        raise AvatarError("AVATAR_UI_UNRECOGNIZED", "TikTok не показал кнопку смены аватара.")
    await phone._native_tap(photos[0])
    sheet = await phone._screen()
    gallery = next((line for label in ("Выбрать из галереи", "Загрузить фото", "Select from gallery",
                                      "Sélectionner dans la galerie")
                    if (line := sheet.find(label, min_y=1000))), None)
    if gallery is None:
        raise AvatarError("AVATAR_UI_UNRECOGNIZED", "TikTok не показал выбор фото из галереи.")
    await phone._screen_tap(*gallery.center)
    current = await allow_gallery(phone, await phone._screen())
    if not any(current.find(label, max_y=300) for label in GALLERY):
        raise AvatarError("AVATAR_GALLERY_UNRECOGNIZED", "TikTok не открыл галерею телефона.")
    match = await asyncio.to_thread(gallery_match, current.image, image)
    await phone._screen_tap(*match.center)
    for _ in range(3):
        current = await phone._screen()
        if any(current.find(label, max_y=300) for label in CROP):
            break
        nodes = await phone._native_nodes()
        if not any(n.get("text") in {"Выбрать", "Выбрано", "Select", "Selected", "Sélectionner"}
                   or n.get("text") in NEXT for n in nodes):
            raise AvatarError("AVATAR_SELECTION_UNCONFIRMED", "TikTok не подтвердил выбор нужного изображения.")
        await phone._native_tap(next_action(nodes))
    else:
        raise AvatarError("AVATAR_CROP_UNRECOGNIZED", "TikTok не открыл обрезку выбранного аватара.")
    await save_crop(phone, before_save)
    for attempt in range(6):
        await asyncio.sleep(2)
        nodes = await phone._native_nodes()
        actual = native_editor_handle(nodes)
        if actual:
            if actual != expected:
                raise TikTokAccountMismatch(actual)
            current = await phone._screen()
            if await matches(nodes, current):
                return
        elif attempt == 1:
            # Some TikTok builds return to the profile instead of its editor.
            # Reopening only reads saved values; never replay Save.
            await phone.open_editor(expected_handle)
    raise AvatarError("AVATAR_SAVE_UNCONFIRMED", "TikTok не подтвердил сохранение выбранного аватара. Повторное сохранение не запускалось.")
