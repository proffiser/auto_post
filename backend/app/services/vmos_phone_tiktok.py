"""Guarded TikTok actions using VMOS phone controls, not provider templates.

The account is verified in TikTok before any action. A publish tap is the
point of no return: failures after it must be reconciled, never retried.
"""

from __future__ import annotations

import asyncio
import random
import re
import httpx
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from time import monotonic
from urllib.parse import unquote, urlsplit

from app.services.tiktok_publisher import public_video_detail
from app.services.vmos_cloud import (MediaProviderUnavailable, VMOSCloudClient,
                                     VMOSCloudError, media_provider_unavailable)
from app.services.vmos_android_profiles import open_profile, validate_package, TIKTOK_PACKAGE
from app.services.vmos_profile_phone import (Node, ProfilePhone, TikTokAccountMismatch,
                                             TikTokAccountMissing, _pencil_profile_visible,
                                             _screen_handle)
from app.services.vmos_screen import PhoneScreen, screen as read_screen


class PhonePublishUncertain(VMOSCloudError):
    """The publish button may have been pressed; a retry could duplicate it."""


class MusicRightsRequired(PhonePublishUncertain):
    """An explicit music consent is needed before completing the staged post."""


class PhoneSubmissionIncomplete(PhonePublishUncertain):
    """The staged editor/dialog did not transition to an accepted submission."""


class TikTokLoginRequired(VMOSCloudError):
    """The phone opened TikTok's sign-in screen instead of an account."""


class WarmupInterrupted(VMOSCloudError):
    """A scheduled publication needs the phone; this session is not counted."""


def _copied_tiktok_link(text: str) -> str | None:
    """Reconstruct only a TikTok short link from the scrolled search field."""
    match = re.search(r"(?:vm\.tiktok\.com|\.com)/([A-Za-z0-9]{6,20})/", text, re.I)
    return f"https://vm.tiktok.com/{match.group(1)}/" if match else None


def _visible_for_you_feed(current: PhoneScreen) -> bool:
    """Require both the feed header and TikTok's bottom navigation."""
    header = any(current.find(label, max_y=320) for label in
                 ("For You", "Pour toi", "Для вас", "Рекомендации")) or any(
        word.text.casefold() == "for" and 600 <= word.center[0] <= 820
        and word.center[1] < 320 for word in current.words
    )
    profile = any((line := current.find(label, min_y=2200, max_y=2390))
                  and line.center[0] >= 700 for label in
                  ("Profile", "Profil", "Профиль"))
    other_tab = any(current.find(label, min_y=2200, max_y=2390) for label in
                    ("Home", "Accueil", "Главная", "Friends", "Amis", "Друзья",
                     "Inbox", "Messagerie", "Входящие"))
    return bool(header and profile and other_tab)


def _visible_submission_feed(current: PhoneScreen, *, recover_inbox: bool = False) -> bool:
    if _visible_for_you_feed(current):
        return True
    header = any(current.find(label, max_y=320) for label in ("Друзья", "Friends", "Amis"))
    profile = any((line := current.find(label, min_y=2200)) and line.center[0] >= 700
                  for label in ("Профиль", "Profile", "Profil"))
    home = any(current.find(label, min_y=2200) for label in ("Главная", "Home", "Accueil"))
    inbox = any(current.find(label, min_y=2200) for label in ("Входящие", "Inbox", "Messagerie"))
    if header and profile and home and not inbox and recover_inbox and current.image:
        selected = next((line for label in ("Друзья", "Friends", "Amis")
                         if (line := current.find(label, min_y=2300))), None)
        if selected is not None:
            from io import BytesIO
            from PIL import Image
            try:
                with Image.open(BytesIO(current.image)) as image:
                    pixels = image.convert("RGB").crop((selected.left, selected.top, selected.right, selected.bottom)).getdata()
                    undimmed = image.size == (1080, 2400) and sum(min(pixel) > 225 for pixel in pixels) > 100
                if undimmed:
                    text = current.region_text((650, 2340, 865, 2390), languages="rus+eng+fra")
                    inbox = text.strip().casefold() in {"входящие", "inbox", "messagerie"}
            except (VMOSCloudError, OSError, ValueError):
                pass
    if header and profile and home and inbox:
        return True
    # The Friends feed can omit its header after an upload. Require every
    # navigation label and its uniquely white, selected Friends tab; a dimmed
    # modal or a profile page must not be mistaken for an accepted transition.
    labels = []
    for names, left, right in ((('Главная', 'Home', 'Accueil'), 0, 215),
                               (('Друзья', 'Friends', 'Amis'), 216, 432),
                               (('Входящие', 'Inbox', 'Messagerie'), 648, 864),
                               (('Профиль', 'Profile', 'Profil'), 865, 1080)):
        line = next((line for name in names
                     if (line := current.find(name, min_y=2300, max_y=2390))
                     and left <= line.center[0] <= right
                     and 0 < line.right - line.left < 270
                     and 0 < line.bottom - line.top < 90), None)
        if line is None:
            return False
        labels.append(line)
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(current.image)) as image:
            if image.size != (1080, 2400):
                return False
            rgb = image.convert('RGB')
            white = [sum(min(pixel) > 225 for pixel in rgb.crop(
                (line.left, line.top, line.right, line.bottom)).getdata()) for line in labels]
    except (OSError, ValueError):
        return False
    return white[1] >= 50 and all(white[i] < white[1] / 3 for i in (0, 2, 3))


def _is_camera_screen(current: PhoneScreen) -> bool:
    nav = any(current.find(label, min_y=2100) for label in
              ("КАМЕРА", "KAMEPA", "ЭФИР", "ТВОРЧЕСТВО", "Все эффекты"))
    if not nav:
        nav = bool(current.find("ПУБЛИКАЦИЯ", min_y=2100)
                   and current.find("ШАБЛОНЫ", min_y=2100)
                   and current.find("Добавить муз", max_y=350)
                   and current.image
                   and current.red_pixels((420, 1740, 660, 2200)) > 10000)
    return bool(nav and (current.find("ФОТО", min_y=1500, max_y=1900)
                        or (current.image and current.red_pixels((420, 1740, 660, 2200)) > 10000)))


def _empty_friends_submission_feed(current: PhoneScreen) -> bool:
    """The observed undimmed empty Friends page, even if OCR misses Inbox."""
    if not (current.find("Друзья", max_y=320)
            and current.find("Найдите друзей", min_y=600, max_y=1200)
            and current.find("Пригласить друзей", min_y=1200, max_y=1800)
            and current.find("Главная", min_y=2300, max_x=230)
            and (profile := current.find("Профиль", min_y=2300)) and profile.center[0] >= 850
            and current.image):
        return False
    from io import BytesIO
    from PIL import Image
    try:
        with Image.open(BytesIO(current.image)) as image:
            if image.size != (1080, 2400):
                return False
            pixels = image.convert("RGB").crop((200, 1070, 880, 1100)).getdata()
            return sum(min(pixel) > 225 for pixel in pixels) > 18000
    except (OSError, ValueError):
        return False


class TikTokPhone:
    def __init__(self, vmos: VMOSCloudClient, pad_code: str, handle: str,
                 *, android_user_id: int | None = None,
                 package_name: str | None = None,
                 expected_video_size: int | None = None,
                 expected_video_sha256: str | None = None,
                 music_rights_confirmed: bool = False,
                 on_publish_progress: Callable[[str, dict], Awaitable[None]] | None = None) -> None:
        self.vmos = vmos
        self.pad_code = pad_code
        self.handle = handle.strip().lstrip("@")
        self.android_user_id = android_user_id
        self.package_name = validate_package(package_name) if package_name else (
            TIKTOK_PACKAGE if android_user_id is not None else None
        )
        self.expected_video_size = expected_video_size
        self.expected_video_sha256 = expected_video_sha256
        self.music_rights_confirmed = music_rights_confirmed
        self.profile = ProfilePhone(vmos, pad_code, **(
            {"package_name": self.package_name} if self.package_name else {}
        ))
        # A matching share-link redirect is useful for later server-side
        # verification when TikTok temporarily refuses the public page.
        self.candidate_video_url: str | None = None
        self.phone_review_proof: dict = {}
        self.on_publish_progress = on_publish_progress

    async def _publish_checkpoint(self, phase: str, **evidence) -> None:
        self.phone_review_proof.update(evidence, publish_phase=phase)
        if self.on_publish_progress is not None:
            await self.on_publish_progress(phase, dict(self.phone_review_proof))

    async def _foreground(self) -> None:
        for attempt in range(3):
            result = await self.vmos.phone_command(
                self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus"
            )
            focused = re.search(r"\bu(\d+)\s+([A-Za-z0-9_.]+)/", result)
            packages = {self.package_name} if self.package_name else {
                "com.ss.android.ugc.trill", "com.zhiliaoapp.musically"
            }
            if focused and focused[2] in packages and (
                self.android_user_id is None or int(focused[1]) == self.android_user_id
            ):
                return
            if focused and focused[2] in {"com.android.permissioncontroller", "com.google.android.permissioncontroller"}:
                await self._allow_publish_permissions()
            if self.android_user_id is None:
                legacy_focus = re.search(r"mCurrentFocus=([A-Za-z0-9_.]+)/", result)
                if legacy_focus and legacy_focus[1] in packages:
                    return
                if self.package_name is None and any(
                    re.search(r"(?<![A-Za-z0-9_.])" + re.escape(package) + r"(?=/|\s|$)", result)
                    for package in packages
                ):
                    return
            if attempt < 2:
                await asyncio.sleep(2)
        raise VMOSCloudError("На телефоне не открыт TikTok")

    async def _find(self, label: str, *, min_y: int = 0) -> Node | None:
        return next((node for node in await self.profile.nodes(label)
                     if node.enabled and node.bounds[1] >= min_y
                     and (node.text == label or node.description == label)), None)

    async def _wait(self, label: str, *, min_y: int = 0, seconds: int = 12) -> Node:
        for _ in range(seconds):
            node = await self._find(label, min_y=min_y)
            if node is not None:
                return node
            await asyncio.sleep(1)
        raise VMOSCloudError(f"TikTok не показал элемент «{label}»")

    async def _find_any(self, *labels: str, min_y: int = 0) -> Node | None:
        for label in labels:
            node = await self._find(label, min_y=min_y)
            if node is not None:
                return node
        if hasattr(self.vmos, "screenshot"):
            current = await read_screen(self.vmos, self.pad_code)
            for label in labels:
                line = current.find(label, min_y=min_y)
                if line is not None:
                    return Node(line.text, "", "ocr", True, True,
                                (line.left, line.top, line.right, line.bottom))
            if (min_y >= 1800 and any(label in labels for label in ("Далее", "Next", "Suivant"))
                    and (current.image or current.find("Выбрать", max_y=300)
                         or current.find("Автомонтаж", min_y=1800))):
                # TikTok's bright preview/editor button is frequently absent
                # from whole-screen OCR, even though it is clearly visible.
                # Confirm both the button colour and its text in a small crop.
                box = (450, 2180, 960, 2350)
                if current.red_pixels(box) > 1000:
                    button = await asyncio.to_thread(
                        current.region_text, box, languages="rus+fra+eng"
                    )
                    if re.search(r"\b(?:Далее|Next|Suivant)\b", button, re.I):
                        return Node("Далее", "", "ocr", True, True, box)
            if "Эту публикацию могут просматривать все" in labels:
                start = current.find("Эту публикацию могут просматривать", min_y=1200,
                                     max_y=1800)
                ending = current.find("все", min_y=1200, max_y=1800)
                if start and ending and 0 <= ending.center[1] - start.center[1] < 130:
                    return Node("Эту публикацию могут просматривать все", "", "ocr",
                                True, True, (start.left, start.top, ending.right, ending.bottom))
            if "Publier" in labels and min_y >= 1200:
                public = current.find("Tout le monde peut voir cette", min_y=650, max_y=1450)
                if public and current.red_pixels((470, 2190, 900, 2330)) > 1000:
                    button = await asyncio.to_thread(current.region_text,
                                                     (450, 2190, 920, 2340))
                    if re.search(r"\bPublier\b", button, re.I):
                        return Node("Publier", "", "ocr", True, True,
                                    (470, 2190, 900, 2340))
        return None

    async def _wait_any(self, *labels: str, min_y: int = 0, seconds: int = 12) -> Node:
        for _ in range(seconds):
            node = await self._find_any(*labels, min_y=min_y)
            if node is not None:
                return node
            await asyncio.sleep(1)
        raise VMOSCloudError(f"TikTok не показал элемент «{' / '.join(labels)}»")

    async def _tap(self, x: int, y: int, pause: float = 1.5) -> None:
        await self.vmos.phone_tap(self.pad_code, x, y)
        await asyncio.sleep(pause)

    async def _switch_account(self, actual_handle: str) -> bool:
        if hasattr(self.vmos, "screenshot"):
            visible = await self.profile.visible_nodes()
            if not any(node.text or node.description for node in visible):
                await self.profile.switch_account_visual(actual_handle, self.handle)
                return await self.verify_account(allow_switch=False)
        # The editor was opened during identity verification. Return to the
        # profile and use only a labelled switch control or the exact current
        # username in the profile header; never tap a guessed coordinate.
        await self.profile.back()
        nodes = await self.profile.visible_nodes()
        labels = {"Переключить аккаунт", "Сменить аккаунт", "Switch account", "Switch accounts"}
        switch = next((n for n in nodes if n.enabled and
                       (n.text in labels or n.description in labels)), None)
        if switch is None:
            current = actual_handle.casefold()
            switch = next((n for n in nodes if n.enabled and n.clickable and
                           n.bounds[1] < 400 and
                           (n.text.lstrip("@").casefold() == current or
                            n.description.lstrip("@").casefold() == current)), None)
        if switch is None:
            raise VMOSCloudError("Не найден переключатель TikTok; выберите аккаунт вручную")
        await self.profile.tap(switch)
        wanted = self.handle.casefold()
        target = None
        for attempt in range(3):
            nodes = await self.profile.visible_nodes()
            target = next((n for n in nodes if n.enabled and
                           (n.text.lstrip("@").casefold() == wanted or
                            n.description.lstrip("@").casefold() == wanted)), None)
            if target is not None:
                break
            if attempt < 2:
                await asyncio.sleep(1)
        if target is None:
            if hasattr(self.vmos, "screenshot"):
                await self.profile.select_switcher_account_visual(self.handle)
                return await self.verify_account(allow_switch=False)
            raise TikTokAccountMissing("Нужный TikTok-аккаунт не найден на телефоне")
        await self.profile.tap(target)
        await asyncio.sleep(2)
        return await self.verify_account(allow_switch=False)

    async def _native_camera_nodes(self, current: PhoneScreen) -> list[dict[str, str]] | None:
        if not current.image or not callable(getattr(self.vmos, "phone_command", None)):
            return None
        from app.services.vmos_native_identity import read_native_profile_nodes
        try:
            nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
        except VMOSCloudError:
            return None
        if any(n.get("resource-id", "").endswith("/viewpager_choose_media") for n in nodes):
            # The gallery sheet can leave camera nodes in the hierarchy below it.
            return None
        labels = {n.get("text", "").strip().casefold() for n in nodes if n.get("enabled", "true") == "true"}
        photo_mode = labels.intersection({"фото", "фотографии", "photo", "photos"})
        camera_nav = labels.intersection({"камера", "camera", "caméra"}) or {
            "публикация", "шаблоны",
        }.issubset(labels)
        if not photo_mode or not camera_nav:
            return None
        capture = []
        for n in nodes:
            box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds", ""))
            if not box or n.get("class") != "android.widget.Button" or n.get("clickable") != "true" or n.get("enabled", "true") != "true":
                continue
            left,top,right,bottom = map(int, box.groups())
            if 300 <= left < 450 and 600 <= right <= 780 and 1500 <= top < bottom <= 2200 and bottom-top >= 200:
                capture.append(n)
        return nodes if len(capture) == 1 else None

    async def _close_camera(self, *, nodes: list[dict[str, str]] | None = None) -> None:
        """Close the recognized camera using its actual native close control."""
        if not callable(getattr(self.vmos, "phone_command", None)):
            await self.profile.back()
            return
        from app.services.vmos_native_identity import read_native_profile_nodes
        if nodes is None:
            nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
        candidates = []
        for node in nodes:
            box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
            if node.get("clickable") != "true" or node.get("enabled", "true") != "true" or not box:
                continue
            left, top, right, bottom = map(int, box.groups())
            if 0 <= left < right <= 200 and 100 <= top < bottom <= 350:
                candidates.append(node)
        if len(candidates) != 1:
            raise VMOSCloudError("TikTok не показал однозначную кнопку закрытия камеры")
        await self.profile._native_tap(candidates[0])

    async def _verify_visible_profile(self, *, allow_switch: bool) -> bool | None:
        """Verify the exact account from the visible TikTok profile first.

        VMOS shell/UIAutomator commands can fail even while the app is open.
        A screenshot with both the own-profile action and @handle is enough
        to identify the account without depending on those commands.
        """
        current = await read_screen(self.vmos, self.pad_code)
        for attempt in range(5):
            if await self._dismiss_notification_intro(current):
                current = await read_screen(self.vmos, self.pad_code)
                continue
            if await self.profile.dismiss_optional_data_prompt(current):
                current = await read_screen(self.vmos, self.pad_code)
                continue
            own_profile = any(current.find(label, min_y=400, max_y=1150)
                              for label in ("Partager le profil", "Share profile",
                                            "Поделиться профилем"))
            # TikTok removes the setup cards after a name or avatar is saved,
            # while the owner-only "Add bio" control remains on this build.
            setup_profile = current.find("Добавить описание", min_y=450, max_y=750) is not None
            if (setup_profile or own_profile) and not current.has_handle(self.handle):
                # OCR can confuse glyphs in a real handle. The setup layout
                # must still prove the exact native header and owner controls.
                from app.services.vmos_native_identity import read_native_profile_owner
                try:
                    actual = await read_native_profile_owner(
                        self.vmos, self.pad_code,
                        **({"package": self.package_name} if self.package_name else {}),
                    )
                except VMOSCloudError:
                    actual = None
                if actual is not None:
                    if actual != self.handle.casefold():
                        raise TikTokAccountMismatch(actual)
                    return False
            if ((setup_profile and current.has_handle(self.handle))
                    or await self.profile._pencil_matches(current, self.handle)):
                return False
            if own_profile:
                if current.has_handle(self.handle):
                    return False
                actual = _screen_handle(current)
                if actual:
                    if not allow_switch:
                        raise TikTokAccountMismatch(actual)
                    return await self._switch_account(actual)
            if current.find("Недавнее", max_y=350):
                # A previous pre-publish failure can leave TikTok's media
                # picker open. Return to the app before checking identity.
                await self.profile.back()
                current = await read_screen(self.vmos, self.pad_code)
                continue
            if _is_camera_screen(current):
                await self._close_camera()
                current = await read_screen(self.vmos, self.pad_code)
                continue
            profile_tab = next((line for label in ("Profil", "Profile", "Профиль")
                if (line := current.find_word(label, min_y=2200, max_y=2390)
                    or current.find(label, min_y=2200, max_y=2390)) and line.center[0] >= 700), None)
            home_tab = any(current.find(label, min_y=2200) for label in ("Главная", "Home", "Accueil"))
            inbox_tab = any(current.find(label, min_y=2200) for label in ("Входящие", "Inbox", "Messagerie"))
            if profile_tab and home_tab and not inbox_tab and current.image:
                # Whole-frame OCR can miss this small footer label over a
                # playing feed. Recover the same required anchor, preserving
                # the native-coordinate path on 2340px Android screens.
                try:
                    inbox_text = await asyncio.to_thread(current.region_text, (650, 2340, 865, 2390), languages="rus+eng+fra")
                    inbox_tab = inbox_text.strip().casefold() in {"входящие", "inbox", "messagerie"}
                except (VMOSCloudError, OSError, ValueError):
                    pass
            if (profile_tab and home_tab and inbox_tab and current.image
                    and callable(getattr(self.vmos, "phone_command", None))):
                # The frame reader normalizes 2340px phones to 2400px. Use
                # native input coordinates for the observed bottom tab; vendor
                # touch can ignore labels which fall beyond the real screen.
                size = await self.vmos.phone_command(self.pad_code, "wm size")
                sizes = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", size)
                if not sizes or tuple(map(int, sizes[-1])) not in ((1080, 2340), (1080, 2400)):
                    raise VMOSCloudError("Не удалось подтвердить размер экрана TikTok")
                width, height = map(int, sizes[-1])
                x = round(profile_tab.center[0] * width / 1080)
                y = round(profile_tab.center[1] * height / 2400)
                await self.vmos.phone_command(self.pad_code, f"input tap {x} {y}")
                await asyncio.sleep(1)
                # Business profiles can hide the handle from OCR. Require
                # exact native identity together with owner-only controls.
                from app.services.vmos_native_identity import read_native_profile_owner
                try:
                    actual = await read_native_profile_owner(self.vmos, self.pad_code,
                        **({"package": self.package_name} if self.package_name else {}))
                except VMOSCloudError:
                    actual = None
                if actual is not None:
                    if actual != self.handle.casefold():
                        raise TikTokAccountMismatch(actual)
                    return False
                current = await read_screen(self.vmos, self.pad_code)
                continue
            if profile_tab is None and self.android_user_id is not None and callable(
                getattr(self.vmos, "phone_command", None)
            ):
                # A restored media picker can render over the camera surface.
                # Only its exact bound Android activity permits a Back action.
                focus = await self.vmos.phone_command(
                    self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1",
                )
                picker = (rf"\bu{self.android_user_id} "
                          + re.escape(self.package_name or TIKTOK_PACKAGE)
                          + r"/com\.ss\.android\.ugc\.aweme\.shortvideo\.mvtemplate\.choosemedia\.MvChoosePhotoActivity(?:\s|\})")
                saa = (rf"\bu{self.android_user_id} "
                       + re.escape(self.package_name or TIKTOK_PACKAGE)
                       + r"/com\.ss\.android\.ugc\.aweme\.adaptation\.saa\.SAAActivity(?:\s|\})")
                visible_picker = (any(current.find(label, max_y=200) for label in ("Все", "Bce", "All"))
                                  and current.gallery_video_tab()
                                  and current.find("Фото", min_y=200, max_y=350))
                # Link inspection can be interrupted with search or a public
                # video still open. Neither screen exposes a Profile tab.
                # Leave only these read-only activities in the exact bound
                # app/user; never back out of a staged publication editor.
                inspected = (rf"\bu{self.android_user_id} "
                             + re.escape(self.package_name or TIKTOK_PACKAGE)
                             + r"/com\.ss\.android\.ugc\.aweme\.(?:search\.pages\.core\.ui\.activity\.SearchResultActivity|detail\.ui\.DetailActivity)(?:\s|\})")
                if isinstance(focus, str) and re.search(inspected, focus):
                    await self.profile.back()
                    current = await read_screen(self.vmos, self.pad_code)
                    continue
                if isinstance(focus, str) and (re.search(picker, focus)
                                              or (visible_picker and re.search(saa, focus))):
                    await self.profile.back()
                    current = await read_screen(self.vmos, self.pad_code)
                    continue
            native_camera = await self._native_camera_nodes(current)
            if native_camera is not None:
                await self._close_camera(nodes=native_camera)
                current = await read_screen(self.vmos, self.pad_code)
                continue
            profile_tab = next((line for label in ("Profil", "Profile", "Профиль")
                                if (line := current.find(label, min_y=2200, max_y=2390))
                                and line.center[0] >= 700), None)
            if profile_tab is None and current.find("Входящие", max_y=200):
                # On this build OCR sometimes misses the bottom navigation
                # label while the Inbox title is clear. The verified Inbox
                # layout has the Profile tab at bottom right.
                await self._tap(830, 2300, pause=1)
                current = await read_screen(self.vmos, self.pad_code)
                continue
            if profile_tab is None:
                if attempt < 4:
                    await asyncio.sleep(1)
                    current = await read_screen(self.vmos, self.pad_code)
                    continue
                break
            await self._tap(*profile_tab.center, pause=1)
            current = await read_screen(self.vmos, self.pad_code)
        return None

    async def verify_account(self, *, allow_switch: bool = True) -> bool:
        if self.android_user_id is not None or self.package_name:
            try:
                await open_profile(self.vmos, self.pad_code, self.android_user_id or 0,
                                   **({"package_name": self.package_name}
                                      if self.package_name != TIKTOK_PACKAGE else {}))
            except VMOSCloudError:
                # A restored camera screen can request media permissions before
                # Android reports TikTok as resumed. Reuse the guarded handler;
                # profile identity must still be verified below.
                await self._allow_publish_permissions()
                from app.services.vmos_android_profiles import foreground_profile
                if await foreground_profile(
                    self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE,
                ) != (self.android_user_id or 0):
                    raise
            # A different account in an isolated Android profile means the
            # binding is stale. Never switch accounts inside that profile.
            if (self.android_user_id or 0) > 0 or self.package_name not in (None, TIKTOK_PACKAGE):
                allow_switch = False
        if hasattr(self.vmos, "screenshot"):
            await self.profile.dismiss_known_prompt()
            observed = await self._verify_visible_profile(allow_switch=allow_switch)
            if observed is not None:
                return observed
        try:
            await self._foreground()
        except VMOSCloudError:
            if self.package_name is not None or self.android_user_id is not None:
                raise
            installed = await self.vmos.phone_command(
                self.pad_code, "pm list packages | grep -E 'com.ss.android.ugc.trill|com.zhiliaoapp.musically'"
            )
            package = ("com.zhiliaoapp.musically" if "com.zhiliaoapp.musically" in installed
                       else "com.ss.android.ugc.trill")
            await self.vmos.phone_command(
                self.pad_code,
                f"monkey -p {package} -c android.intent.category.LAUNCHER 1",
            )
            await asyncio.sleep(4)
        await self._foreground()
        focus = await self.vmos.phone_command(
            self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus"
        )
        if "account.login" in focus or "SignUpActivity" in focus:
            raise TikTokLoginRequired("TikTok на телефоне вышел из аккаунта; нужен повторный вход")
        # Some localized TikTok builds expose only a handful of empty Android
        # accessibility nodes. The profile editor then uses OCR-verified
        # screenshots, including an exact handle check before any action.
        if hasattr(self.vmos, "screenshot"):
            visible = await self.profile.visible_nodes()
            if not any(node.text or node.description for node in visible):
                current = await read_screen(self.vmos, self.pad_code)
                own_profile = current.has_handle(self.handle) and any(
                    current.find(label, min_y=400, max_y=1150) is not None
                    for label in ("Partager le profil", "Share profile", "Поделиться профилем")
                )
                if own_profile:
                    return False
                try:
                    await self.profile.open_editor(self.handle)
                except TikTokAccountMismatch as exc:
                    if not allow_switch:
                        raise
                    return await self._switch_account(exc.actual_handle)
                return True
        # A newly created profile can show a blank edit button in the current
        # TikTok build. The own-profile tab plus the exact handle and share
        # action still identify the active account without opening the editor.
        profile_tab = (await self._find("Профиль", min_y=1800)
                       or await self._find("Profile", min_y=1800))
        if profile_tab is not None:
            await self.profile.tap(profile_tab)
            handle = "@" + self.handle
            for attempt in range(3):
                handle_visible = any(node.text.casefold() == handle.casefold()
                                     for node in await self.profile.nodes(handle))
                if handle_visible:
                    for label in ("Поделиться профилем", "Share profile"):
                        if any(node.description == label for node in await self.profile.nodes(label)):
                            return False
                if attempt < 2:
                    await asyncio.sleep(2)
            # An account with no visible Edit profile label still exposes its
            # own @handle on the profile. This also covers English UI builds.
            nodes = await self.profile.visible_nodes()
            if any(n.description in {"Поделиться профилем", "Share profile"}
                   for n in nodes):
                current = next((n.text[1:] for n in nodes if n.enabled and
                                n.bounds[1] < 1000 and
                                re.fullmatch(r"@[A-Za-z0-9._]{1,24}", n.text)), None)
                if current and current.casefold() != self.handle.casefold():
                    if not allow_switch:
                        raise TikTokAccountMismatch(current)
                    return await self._switch_account(current)
        try:
            await self.profile.open_editor(self.handle)
        except TikTokAccountMismatch as exc:
            if not allow_switch:
                raise
            return await self._switch_account(exc.actual_handle)
        return True

    async def open_feed(self) -> None:
        if await self.verify_account():
            await self.profile.back()
        for _ in range(2):
            if hasattr(self.vmos, "screenshot"):
                await self.profile.dismiss_known_prompt()
            home = await self._find_any("Главная", "Home", "Accueil", min_y=1800)
            if home is not None:
                await self.profile.tap(home)
            elif hasattr(self.vmos, "screenshot"):
                current = await read_screen(self.vmos, self.pad_code)
                home_label = next((
                    found for label in ("Accueil", "Home", "Главная")
                    if (found := current.find(label, min_y=2200, max_y=2390, max_x=220)) is not None
                ), None)
                profile_label = next((
                    found for label in ("Profil", "Profile", "Профиль")
                    if (found := current.find(label, min_y=2200, max_y=2390)) is not None
                ), None)
                if home_label is None or profile_label is None:
                    raise VMOSCloudError("TikTok не показал вкладку «Главная»")
                await self.vmos.phone_tap(self.pad_code, *home_label.center)
                await asyncio.sleep(1)
            else:
                raise VMOSCloudError("TikTok не показал вкладку «Главная»")
            if not hasattr(self.vmos, "screenshot"):
                break
            await self.profile.dismiss_known_prompt()
            opened = await read_screen(self.vmos, self.pad_code)
            still_on_profile = opened.has_handle(self.handle) and any(
                opened.find(label, min_y=700, max_y=1100)
                for label in ("Partager le profil", "Share profile", "Поделиться профилем")
            )
            if not still_on_profile:
                break
        else:
            raise VMOSCloudError("TikTok остался на экране профиля")
        await self._foreground()

    async def _copy_current_video_link(self) -> bool:
        """Copy the current feed video's URL without reading or storing the clipboard.

        The rightmost share control has no accessibility label in the current
        VMOS TikTok build. Only use its observed position on a verified feed;
        never tap a blind coordinate on a dialog or another screen.
        """
        if not hasattr(self.vmos, "screenshot"):
            return False
        current = await read_screen(self.vmos, self.pad_code)
        if not _visible_for_you_feed(current):
            return False
        if (current.find("Photo", min_y=1800, max_y=2100)
                or current.find("Фото", min_y=1800, max_y=2100)
                or current.find("Реклама", min_y=2100, max_y=2250)):
            return False

        share = await self._find_any("Share", "Partager", "Поделиться", min_y=1400)
        if share is not None and share.bounds[0] >= 800:
            target = share.center
        else:
            # On the tested 1080x2400 TikTok layout this is the share/menu
            # slot below bookmark, far away from Like and Follow controls.
            target = (990, current.video_menu_y() or 1915)
        await self._tap(*target, pause=.6)
        sheet = await read_screen(self.vmos, self.pad_code)
        opened = any(sheet.find(label, min_y=1150, max_y=1800) for label in
                     ("Share to", "Partager", "Поделиться", "Отправить"))
        if not opened:
            if not _visible_for_you_feed(sheet):
                await self.open_feed()
            return False
        link = next((line for label in ("Copy link", "Copier le", "Копировать ссылку", "Ссылка")
                     if (line := sheet.find(label, min_y=1750, max_y=2300))), None)
        if link is None:
            await self.profile.back()
            return False
        await self._tap(*link.center, pause=.5)
        after = await read_screen(self.vmos, self.pad_code)
        if any(after.find(label, min_y=1150, max_y=1800) for label in
               ("Share to", "Partager", "Поделиться", "Отправить")):
            await self.profile.back()
            return False
        on_feed = _visible_for_you_feed(after)
        if not on_feed:
            await self.open_feed()
        return on_feed

    async def warmup(self, *, video_count: int = 30,
                     duration_seconds: int | None = None,
                     stop_if: Callable[[], Awaitable[bool]] | None = None,
                     on_started: Callable[[datetime, int], Awaitable[None]] | None = None) -> tuple[int, int, int]:
        """Watch a real 10–15 minute feed session; count only completed views."""
        if not 1 <= video_count <= 60:
            raise ValueError("Недопустимое число роликов прогрева")
        duration = duration_seconds if duration_seconds is not None else random.randint(600, 900)
        if duration < 1:
            raise ValueError("Недопустимая длительность прогрева")
        await self.open_feed()
        started = datetime.now(UTC)
        if on_started is not None:
            await on_started(started, duration)
        watched = copied = 0
        deadline = asyncio.get_running_loop().time() + duration
        candidates = range(2, video_count - 2)
        copy_at = set(random.sample(candidates, k=min(len(candidates), random.randint(1, 2))))
        for index in range(video_count):
            if stop_if is not None and await stop_if():
                raise WarmupInterrupted("Прогрев уступил телефон запланированной публикации")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            # The last clip gets all remaining time, so a completed session
            # cannot be logged after only a handful of quick swipes.
            slots = video_count - index
            delay = remaining if slots == 1 else min(remaining, random.uniform(
                max(8, remaining / slots * .65), max(9, remaining / slots * 1.35)))
            await asyncio.sleep(delay)
            await self._foreground()
            watched += 1
            if index in copy_at and deadline - asyncio.get_running_loop().time() > 20:
                if stop_if is not None and await stop_if():
                    raise WarmupInterrupted("Прогрев уступил телефон запланированной публикации")
                try:
                    copied += int(await self._copy_current_video_link())
                except TikTokLoginRequired:
                    raise
                except VMOSCloudError:
                    # A changing share UI must not invalidate completed views.
                    await self.open_feed()
            if index + 1 < video_count and asyncio.get_running_loop().time() < deadline:
                await self.vmos.phone_command(self.pad_code,
                                              "input swipe 540 1800 540 570 310")
        elapsed = int((datetime.now(UTC) - started).total_seconds())
        await self.verify_account()
        if elapsed < duration - 5 or watched < 1:
            raise VMOSCloudError("Сеанс прогрева прервался до завершения")
        return elapsed, watched, copied

    async def _verify_video_in_gallery(self, filename: str) -> None:
        result = await self.vmos.phone_command(
            self.pad_code,
            "content query --uri content://media/external/video/media "
            "--projection _id:_display_name --sort '_id DESC' | head -n 1",
        )
        if media_provider_unavailable(result):
            if (self.expected_video_size is not None and self.expected_video_sha256
                    and await self.vmos.phone_video_matches(
                        self.pad_code, filename, self.expected_video_size,
                        self.expected_video_sha256)):
                return
            raise MediaProviderUnavailable()
        if f"_display_name={filename}" not in result:
            raise VMOSCloudError("Переданное видео не стало первым файлом галереи")

    async def _native_copied_link(self) -> str | None:
        """Prefer exact input text: OCR can omit a character of a short code."""
        try:
            fields = await self.profile.nodes("android.widget.EditText")
        except VMOSCloudError:
            return None
        for field in fields:
            if field.kind != "android.widget.EditText":
                continue
            match = re.search(r"https?://(?:vt|vm)\.tiktok\.com/[A-Za-z0-9]{6,20}/", field.text)
            if match:
                return match[0]
        return None

    async def _tap_clipboard_chip(self, chip) -> None:
        """Keep a screenshot-derived keyboard point in the right coordinate space."""
        x, y = chip.center
        if not (0 < x < 1080 and 1400 <= y <= 1850
                and any(PhoneScreen((chip,)).find(prefix) for prefix in
                        ("https://vt.tikt", "https://vm.tikt", "https://www.tiktok"))):
            raise VMOSCloudError("Не подтверждена кнопка вставки ссылки TikTok")
        if self.android_user_id is None:
            await self._tap(x, y, pause=.3)
            return
        await self._foreground()
        size = await self.vmos.phone_command(self.pad_code, "wm size")
        dimensions = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", size)
        if not dimensions or tuple(map(int, dimensions[-1])) not in {(1080, 2340), (1080, 2400)}:
            raise VMOSCloudError("Не удалось подтвердить размер экрана вставки ссылки")
        width, height = map(int, dimensions[-1])
        await self.vmos.phone_command(self.pad_code, f"input tap {round(x*width/1080)} {round(y*height/2400)}")
        await asyncio.sleep(.3)

    async def _native_public_grid_tile(self, tab_y: int) -> dict[str, str] | None:
        """Public media cells are long-clickable frames; the draft cover is not."""
        if not callable(getattr(self.vmos, "phone_command", None)):
            return None
        from app.services.vmos_native_identity import read_native_profile_nodes
        try:
            nodes = await read_native_profile_nodes(
                self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
        except VMOSCloudError:
            return None
        cells = {}
        for node in nodes:
            bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
            if (not bounds or node.get("class") != "android.widget.FrameLayout"
                    or node.get("clickable") != "true" or node.get("long-clickable") != "true"
                    or node.get("enabled", "true") != "true"):
                continue
            left, top, right, bottom = map(int, bounds.groups())
            if (0 <= left < right <= 1080 and tab_y - 80 <= top < bottom <= 2400
                    and 260 <= right-left <= 400 and 200 <= bottom-top <= 800
                    and any(abs(left-column) <= 30 for column in (0, 360, 720))):
                cells[(top, left)] = node
        if not cells:
            return None
        # Native geometry must never authorize a tap in another Android copy.
        await self._foreground()
        first_top = min(top for top, _ in cells)
        first_row = [(left, node) for (top, left), node in cells.items() if abs(top-first_top) <= 15]
        return min(first_row, key=lambda item: item[0])[1]

    async def _settled_video_menu(self, current: PhoneScreen) -> int | None:
        """The owner's caption balloon can move the menu after a grid tap."""
        previous = current.video_menu_y()
        for _ in range(4):
            await asyncio.sleep(.7)
            current = await read_screen(self.vmos, self.pad_code)
            position = current.video_menu_y()
            if position is not None and position == previous:
                return position
            previous = position
        return None

    async def _share_url(self, posted_after: datetime,
                         expected_caption: str | None = None, *,
                         selected_video: bool = False, verify_public: bool = True,
                         refresh_grid: bool = False) -> str | None:
        # Pixel's French TikTok build exposes no useful accessibility tree.
        # Copy from the *video* share sheet, then paste into TikTok search so
        # OCR can read the short code. Never infer success from the profile count.
        if not hasattr(self.vmos, "screenshot"):
            return None
        self.candidate_video_url = None
        self.phone_review_proof.pop("candidate_url", None)

        verified_editor_owner = False

        current = await read_screen(self.vmos, self.pad_code)
        share_profile = ("Partager le profil", "Share profile", "Поделиться профилем")
        if (not selected_video and self.android_user_id is not None
                and any(current.find(label, min_y=2150) for label in
                        ("Просмотры:", "Views:", "Vues :", "Узнайте, кто смотрел", "See who viewed"))):
            # Reopening the app can restore its published-video detail page,
            # which has no Profile tab. Leave only that exact bound activity;
            # the owner and public grid are still verified below.
            focus = await self.vmos.phone_command(
                self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
            if not re.search(rf"\bu{self.android_user_id} " + re.escape(self.package_name or TIKTOK_PACKAGE)
                             + r"/com\.ss\.android\.ugc\.aweme\.detail\.ui\.DetailActivity\b", focus):
                return None
            await self.profile.back()
            current = await read_screen(self.vmos, self.pad_code)
        if not selected_video and not current.has_handle(self.handle):
            if await self.verify_account():
                await self.profile.back()
                # The exact editor username was just verified. Some isolated
                # business profiles omit their username/owner controls from
                # the native header, while OCR drops its underscores.
                if (self.android_user_id or 0) > 0:
                    await self._foreground()
                    verified_editor_owner = True
            current = await read_screen(self.vmos, self.pad_code)
        native_owner_verified = False
        own_grid_selected = False
        if (not selected_video and not current.has_handle(self.handle)
                and callable(getattr(self.vmos, "phone_command", None))
                and current.selected_profile_tab(500) is not None):
            from app.services.vmos_native_identity import read_native_profile_owner
            owner = await read_native_profile_owner(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
            native_owner_verified = (owner == self.handle.casefold()
                                     or owner is None and verified_editor_owner)
            if not native_owner_verified:
                return None
        share_visible = any(current.find(label) for label in share_profile)
        if not selected_video and (share_visible or _pencil_profile_visible(current, self.handle) or native_owner_verified):
            if not current.has_handle(self.handle) and not native_owner_verified:
                return None
            if refresh_grid:
                # A completed upload does not always refresh an already-open
                # owner grid. Ask for current posts before choosing its first
                # tile; the copied URL still must pass owner/time validation.
                if not callable(getattr(self.vmos, "phone_command", None)):
                    return None
                await self.vmos.phone_command(self.pad_code, "input swipe 540 650 540 1750 340")
                await asyncio.sleep(2)
                current = await read_screen(self.vmos, self.pad_code)
                if not current.has_handle(self.handle):
                    if not native_owner_verified:
                        return None
                    from app.services.vmos_native_identity import read_native_profile_owner
                    native_owner_verified = (await read_native_profile_owner(
                        self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
                        == self.handle.casefold())
                    if not native_owner_verified:
                        return None
            hide = next((line for label in ("Masquer", "Скрыть", "Hide")
                         if (line := current.find(label, min_y=700, max_y=1900))), None)
            if hide is not None:
                await self._tap(*hide.center)
                current = await read_screen(self.vmos, self.pad_code)
                if any(current.find(label, min_y=700, max_y=1900)
                       for label in ("Masquer", "Скрыть", "Hide")):
                    return None
            share = next((line for label in share_profile
                          if (line := current.find(label, min_y=700, max_y=1150))), None)
            if share is None and not _pencil_profile_visible(current, self.handle) and not native_owner_verified:
                return None
            # The compact owner profile has an unlabeled pencil instead of a
            # Share profile button. Its grid underline is still measurable.
            tab_anchor = share.bottom if share is not None else 500
            selected_tab = current.selected_profile_tab(tab_anchor)
            if selected_tab is None:
                return None
            if selected_tab[0] != 0:
                # TikTok remembers the last profile tab. Only the leftmost
                # public-post grid can be used to confirm a new publication.
                await self._tap(170, selected_tab[1] - 60)
                current = await read_screen(self.vmos, self.pad_code)
                public_tab = current.selected_profile_tab(tab_anchor)
                if (not current.has_handle(self.handle) and not native_owner_verified) or not public_tab or public_tab[0] != 0:
                    return None
                selected_tab = public_tab
            self.phone_review_proof.update(owner_handle_verified=True, public_grid_verified=True)
            own_grid_selected = True
            native_tile = await self._native_public_grid_tile(selected_tab[1])
            if native_tile is not None:
                await self.profile._native_tap(native_tile)
            else:
                tile_y = current.public_grid_tile_y(selected_tab[1])
                if tile_y is None:
                    return None
                # Promo cards can push the draft label below the profile tabs.
                drafts = current.find("Черновики", min_y=selected_tab[1],
                                      max_y=tile_y, max_x=350)
                tile_x = 450 if drafts is not None else 150
                await self._tap(tile_x, tile_y)
            # The copied link still requires exact owner and creation-time checks.
            current = await read_screen(self.vmos, self.pad_code)
        # TikTok can show the profile for several seconds after a grid tap.
        # Wait for the owner-facing views footer before reading the video menu.
        for attempt in range(5):
            if (self.android_user_id is not None and (selected_video or own_grid_selected)
                    and self.phone_review_proof.get("owner_handle_verified") is True
                    and self.phone_review_proof.get("public_grid_verified") is True
                    and current.video_menu_y() is not None
                    and not any(current.find(label, min_y=2150) for label in ("Просмотры", "Views", "Vues"))):
                await self._foreground()
                footer = await asyncio.to_thread(current.region_text, (110, 2280, 540, 2395), languages="rus+eng+fra")
                if re.fullmatch(r"(?:просмотры|views|vues)\s*:\s*[0-9][0-9\s.,kmbкм]*", footer.strip().casefold()):
                    break
            if not current.image or any(current.find(label, min_y=2150) for label in
                   ("Просмотры", "Views", "Vues")) or ((selected_video or own_grid_selected) and any(
                       current.find(label, min_y=2150) for label in
                       ("Узнайте, кто смотрел", "See who viewed"))):
                break
            if attempt < 4:
                await asyncio.sleep(1)
                current = await read_screen(self.vmos, self.pad_code)
        else:
            # A profile card or gallery can also contain three bright dots.
            # Return from an opened video before a later account check.
            if not current.has_handle(self.handle):
                await self.profile.back()
            return None
        menu_y = current.video_menu_y()
        for _ in range(3):
            if menu_y is not None:
                break
            await asyncio.sleep(.7)
            current = await read_screen(self.vmos, self.pad_code)
            menu_y = current.video_menu_y()
        if menu_y is None:
            await self.profile.back()
            return None
        if own_grid_selected and self.android_user_id is not None:
            menu_y = await self._settled_video_menu(current)
            if menu_y is None:
                await self.profile.back()
                return None
        await self._tap(990, menu_y)
        try:
            copy_target = None
            for _ in range(3):
                sheet = await read_screen(self.vmos, self.pad_code)
                copy = next((line for label in ("Copier le", "Copy link", "Копировать ссылку", "Ссылка")
                             if (line := sheet.find(label, min_y=1850, max_y=2200))), None)
                if copy is not None:
                    copy_target = (sheet.copy_link_icon(copy) if "Ссылка" in copy.text
                                   else copy.center)
                if copy_target is not None:
                    break
                await asyncio.sleep(.7)
            if copy_target is None:
                return None
            await self._tap(*copy_target)
            for _ in range(3):
                copied = await read_screen(self.vmos, self.pad_code)
                if not copied.find("Copier le", min_y=1500):
                    break
                await asyncio.sleep(.7)
            else:
                return None
            # Search provides an editable field even when Android's clipboard
            # API returns no URL for this app.
            await self._tap(420, 150)
            for _ in range(3):
                search = await read_screen(self.vmos, self.pad_code)
                if any(search.find(label, max_y=350) for label in
                       ("Rechercher", "Search", "Поиск")):
                    break
                await asyncio.sleep(.7)
            else:
                return None
            await self._tap(250, 125, pause=.3)
            # Search remembers the previous query. In secondary Android
            # users shell Paste can be ignored, leaving that old URL intact.
            # Clear it before pasting this video's newly copied link.
            await self.vmos.phone_command(self.pad_code, "input keycombination 113 29")
            await self.vmos.phone_command(self.pad_code, "input keyevent 67")
            isolated_clipboard = (self.android_user_id or 0) > 0
            if not isolated_clipboard:
                await self.vmos.phone_command(self.pad_code, "input keyevent 279")
            # TikTok scrolls a pasted URL inside the search field. The former
            # 690px crop cut off the final character and slash of short links.
            short = None
            clipboard_chip_used = False
            for _ in range(3):
                # Shell Paste can read user 0's clipboard while TikTok is in
                # another Android user. Only that user's observed keyboard
                # chip is allowed to populate its fresh, empty search field.
                short = (await self._native_copied_link()
                         if not isolated_clipboard or clipboard_chip_used else None)
                if short is not None:
                    break
                pasted = await read_screen(self.vmos, self.pad_code)
                if not clipboard_chip_used:
                    # Android's shell paste can be ignored in a secondary user.
                    # Gboard exposes the just-copied link as an observed chip.
                    chip = next((line for label in ("https://vt.tikt", "https://vm.tikt", "https://www.tiktok")
                                 if (line := pasted.find(label, min_y=1400, max_y=1850))), None)
                    if chip is not None:
                        await self._tap_clipboard_chip(chip)
                        clipboard_chip_used = True
                        short = await self._native_copied_link()
                        if short is not None:
                            break
                        pasted = await read_screen(self.vmos, self.pad_code)
                if isolated_clipboard and not clipboard_chip_used:
                    await asyncio.sleep(.7)
                    continue
                for box in ((125, 70, 820, 200), (150, 85, 840, 175)):
                    field_text = await asyncio.to_thread(pasted.region_text, box)
                    short = _copied_tiktok_link(field_text)
                    if short is not None:
                        break
                if short is not None:
                    break
                await asyncio.sleep(.7)
            if short is None:
                return None
            try:
                async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                    response = await client.get(short)
            except httpx.HTTPError:
                return None
            if response.status_code not in {301, 302, 303, 307, 308}:
                return None
            target = urlsplit(unquote(response.headers.get("location", "")))
            if target.scheme != "https" or target.hostname not in {"www.tiktok.com", "tiktok.com"}:
                return None
            match = re.fullmatch(r"/@([A-Za-z0-9._]+)/video/(\d+)", target.path)
            if match is None or match.group(1).casefold() != self.handle.casefold():
                return None
            created = datetime.fromtimestamp(int(match.group(2)) >> 32, UTC)
            if not posted_after-timedelta(minutes=2) <= created <= datetime.now(UTC)+timedelta(minutes=2):
                return None
            self.candidate_video_url = f"https://www.tiktok.com{target.path}"
            self.phone_review_proof.update(candidate_url=self.candidate_video_url,
                                           checked_at=datetime.now(UTC).isoformat())
            if not verify_public:
                return self.candidate_video_url
            detail = await asyncio.to_thread(public_video_detail, match.group(2), self.handle)
            if detail is None:
                return None
            canonical, caption, created_at = detail
            if not posted_after - timedelta(minutes=2) <= created_at <= datetime.now(UTC) + timedelta(minutes=2):
                return None
            if expected_caption and re.sub(r"\s+", " ", caption).strip() != re.sub(
                r"\s+", " ", expected_caption
            ).strip():
                return None
            return canonical
        finally:
            # Search has no bottom profile tab. Leave TikTok on its own
            # profile so the next warmup/publish can verify the account.
            # A timed-out metrics read must yield immediately. The publisher
            # opens and verifies its bound profile before interacting with it.
            task = asyncio.current_task()
            if not (task is not None and task.cancelling()):
                try:
                    for _ in range(5):
                        ending = await read_screen(self.vmos, self.pad_code)
                        if native_owner_verified and ending.selected_profile_tab(500) is not None:
                            from app.services.vmos_native_identity import read_native_profile_owner
                            ending_owner = await read_native_profile_owner(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
                            if ending_owner == self.handle.casefold() or ending_owner is None and verified_editor_owner:
                                await self._foreground()
                                break
                        if ending.has_handle(self.handle) and (any(
                            ending.find(label) for label in share_profile
                        ) or _pencil_profile_visible(ending, self.handle)):
                            break
                        if ending.find("Copier le", min_y=1500):
                            await self.profile.back()
                        elif ending.find("Rechercher", max_y=350):
                            await self._tap(70, 150, pause=.3)
                        else:
                            await self.profile.back()
                except VMOSCloudError:
                    pass

    async def _wait_for_public_url(self, posted_after: datetime, caption: str) -> str | None:
        """TikTok can keep a new clip in upload/processing for several minutes."""
        try:
            # Per-request timeouts do not bound five complete UI flows. Yield
            # the phone after a finite budget; a later review never reuploads.
            async with asyncio.timeout(420):
                last_error: VMOSCloudError | None = None
                failures = 0
                for attempt in range(5):
                    try:
                        url = await self._share_url(posted_after, expected_caption=caption, refresh_grid=True)
                    except VMOSCloudError as exc:
                        last_error = exc
                        failures += 1
                        url = None
                    if url:
                        return url
                    if self.candidate_video_url:
                        match = re.search(r"/video/(\d+)$", self.candidate_video_url)
                        if match and posted_after-timedelta(minutes=2) <= datetime.fromtimestamp(
                                int(match[1]) >> 32, UTC) <= datetime.now(UTC)+timedelta(minutes=2):
                            return None
                    if attempt < 4:
                        await asyncio.sleep(20)
                if failures == 5 and last_error is not None:
                    raise last_error
        except TimeoutError:
            self.phone_review_proof["link_read_timed_out"] = True
            # A VMOS command already accepted before cancellation can finish
            # remotely. Keep this task's device lease during its command
            # timeout so it cannot act on the next account's screen.
            await asyncio.sleep(180)
            return None
        return None

    async def _publish_button(self) -> tuple[int, int]:
        """Locate a visible red Publish control before the irreversible tap."""
        self._native_publish_target = None
        current = await read_screen(self.vmos, self.pad_code)
        top = (700, 65, 1040, 165)
        if current.red_pixels(top) > 5000:
            text = current.region_text(top, languages="rus+eng").casefold()
            if "опубликовать" in text or "post" in text:
                return 870, 115
            text = current.region_text(top).casefold()
            if "publier" in text or "post" in text:
                return 870, 115
        bottom = await self._find_any("Опубликовать", "Post", "Publier", min_y=1800)
        if (bottom and bottom.bounds[0] >= 500
                and current.red_pixels((600, 2100, 1030, 2380)) > 5000):
            # UIAutomator bounds use the physical display; OCR and vendor
            # touch use the normalized screenshot. Preserve that provenance.
            if (bottom.kind == "android.widget.Button" and bottom.clickable
                    and self.android_user_id is not None
                    and callable(getattr(self.vmos, "phone_command", None))):
                self._native_publish_target = bottom.center
            return bottom.center
        raise VMOSCloudError("TikTok не показал кнопку публикации")

    async def _close_caption_suggestions(self) -> bool:
        """Use TikTok's own Back after Android Back only hides the keyboard."""
        if self.android_user_id is None:
            return False
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(
            self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
        visible = [n for n in nodes if n.get("enabled", "true") == "true"]
        labels = {n.get("text", "").strip().casefold() for n in visible}
        caption = any(n.get("class") == "android.widget.EditText"
                      and "#" in n.get("text", "") for n in visible)
        if (not caption or not labels.intersection({"хэштеги", "hashtags"})
                or not labels.intersection({"упомянуть", "mention", "mentions"})):
            return False
        back = []
        for n in visible:
            if (n.get("class") != "android.widget.Button" or n.get("clickable") != "true"
                    or n.get("content-desc", "").strip().casefold() not in {"назад", "back", "retour"}):
                continue
            box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds", ""))
            if box:
                x1, y1, x2, y2 = map(int, box.groups())
                if 0 <= x1 < x2 <= 180 and 0 <= y1 < y2 <= 250:
                    back.append(n)
        if len(back) != 1:
            return False
        await self._foreground()
        await self.profile._native_tap(back[0])
        return True

    async def _restore_publish_form_after_caption(self) -> None:
        """Close the keyboard/hashtag suggestions without losing the caption."""
        unknown_screen_back = False
        caption_editor_closed = False
        for transition in range(6):
            current = await read_screen(self.vmos, self.pad_code)
            keyboard = (current.find("Русский", min_y=1800)
                        or current.find("English", min_y=1800))
            keyboard_hidden = False
            if callable(getattr(self.vmos, "phone_command", None)):
                state = await self.vmos.phone_command(
                    self.pad_code, "dumpsys input_method | grep -m1 mInputShown || true")
                match = re.search(r"\bmInputShown\s*=\s*(true|false)\b", state)
                if match:
                    keyboard = match[1] == "true"
                    keyboard_hidden = not keyboard
            final_form = any(current.find(label, min_y=650, max_y=1650) for label in
                             ("Эту публикацию могут", "Everyone can view this post",
                              "Everyone can view this video", "Tout le monde peut voir cette"))
            # A long caption can put its hashtags below y=850 on the final
            # form. Those are not search suggestions; Back would leave the
            # prepared publication. An actual keyboard still takes priority.
            if final_form and not keyboard:
                return
            # The app's caption Back can return to the video editor while
            # retaining the caption. Recognize its observed Next control
            # before probing Publish: native dumps of a playing preview can
            # stall or fail, and another Back would leave the prepared video.
            editor_next = next((line for label in ("Далее", "Next", "Suivant")
                                if (line := current.find(label, min_y=1800))
                                and line.text.strip().casefold() == label.casefold()
                                and line.left >= 600), None)
            if (not keyboard and editor_next and current.image
                    and current.red_pixels((550, 2100, 1050, 2390)) > 5000):
                await self._foreground()
                await self._tap(*editor_next.center)
                continue
            if keyboard_hidden:
                # Hashtags in a completed caption can extend below the old
                # OCR privacy row. A native-hidden keyboard and a verified
                # Post control identify the form without navigating Back.
                try:
                    await self._publish_button()
                    return
                except VMOSCloudError:
                    pass
            suggestions = any(line.text.lstrip().startswith("#") and line.center[1] > 850
                              for line in current.lines)
            if keyboard_hidden and suggestions and self.android_user_id is not None:
                if caption_editor_closed:
                    raise VMOSCloudError("TikTok не закрыл редактор подписи; повторное нажатие остановлено")
                if await self._close_caption_suggestions():
                    caption_editor_closed = True
                    continue
            if keyboard or suggestions:
                # TikTok keeps a red Post button above the keyboard. Its
                # presence does not mean the final form (including consent)
                # is visible. Close editing before checking that button.
                if transition == 5:
                    break
                await self.profile.back()
                continue
            if hasattr(self.vmos, "screenshot"):
                try:
                    await self._publish_button()
                    return
                except VMOSCloudError:
                    pass
            # Observe the result of the last permitted transition before
            # failing. Do not perform a final Back/Next and discard its result.
            if transition == 5:
                break
            editor_hint = (current.find("Добав", max_y=350)
                           or current.find("Add", max_y=350)
                           or current.find("Автомонтаж", min_y=1800))
            red_next = bool(current.image) and current.red_pixels((550, 2100, 1050, 2390)) > 5000
            next_text = (await asyncio.to_thread(current.region_text,
                         (450, 2150, 950, 2350), languages="rus+eng")) if red_next else ""
            if editor_hint or re.search(r"\b(?:Далее|Next|Suivant)\b", next_text, re.I):
                next_button = await self._find_any("Далее", "Next", "Suivant", min_y=1800)
                if next_button is not None and next_button.bounds[0] >= 600:
                    await self.profile.tap(next_button)
                elif red_next and re.search(r"\b(?:Далее|Next|Suivant)\b", next_text, re.I):
                    # OCR may miss white text on TikTok's bright Next button.
                    await self._tap(790, 2290)
                else:
                    raise VMOSCloudError("TikTok не показал переход к публикации")
                continue
            if not unknown_screen_back:
                # The keyboard can be visible while OCR misses its language
                # row, especially on a playing video. One Back closes it.
                unknown_screen_back = True
                await self.profile.back()
                continue
            raise VMOSCloudError("Не удалось закрыть подсказки подписи TikTok")
        raise VMOSCloudError("TikTok не вернулся к форме публикации")

    async def _handle_ad_disclosure(self, caption: str) -> bool:
        """Complete TikTok's disclosure flow for an explicitly tagged ad."""
        current = await read_screen(self.vmos, self.pad_code)
        title = next((line for label in ("Включите пометку о", "content disclosure",
                                         "Turn on the content", "disclosure setting",
                                         "commercial content", "Label your content")
                      if (line := current.find(label, min_y=700, max_y=1200))), None)
        if title is None:
            return False
        if not re.search(r"(?<!\w)#ad\b", caption, re.I) or not current.find("#ad", min_y=800, max_y=1500):
            raise VMOSCloudError("TikTok запросил пометку рекламы; проверьте подпись")
        enable = (current.find("Включить", min_y=1200, max_y=1550)
                  or current.find("Turn on", min_y=1200, max_y=1550))
        if enable is None:
            raise VMOSCloudError("TikTok не показал включение пометки рекламы")
        await self._tap(*enable.center)
        settings_screen = await read_screen(self.vmos, self.pad_code)
        if not settings_screen.find("Disclosure and ads setting", max_y=250):
            raise VMOSCloudError("TikTok не открыл настройки рекламы")
        branded = settings_screen.find("Branded content", min_y=850, max_y=1150)
        if branded is None:
            toggle = settings_screen.find("Disclose commercial content", min_y=350, max_y=550)
            if toggle is None:
                raise VMOSCloudError("TikTok не показал коммерческую пометку")
            await self._tap(935, toggle.center[1])
            settings_screen = await read_screen(self.vmos, self.pad_code)
            branded = settings_screen.find("Branded content", min_y=850, max_y=1150)
        if branded is None:
            raise VMOSCloudError("TikTok не показал тип рекламного контента")
        if not settings_screen.find("Brand partnership", min_y=1050, max_y=1450):
            await self._tap(*branded.center)
            settings_screen = await read_screen(self.vmos, self.pad_code)
        if not settings_screen.find("Brand partnership", min_y=1050, max_y=1450):
            raise VMOSCloudError("TikTok не подтвердил брендированный контент")
        save = settings_screen.find("Save", min_y=2150, max_y=2350)
        if save is None:
            raise VMOSCloudError("TikTok не показал сохранение пометки рекламы")
        await self._tap(*save.center)
        warning = await read_screen(self.vmos, self.pad_code)
        if not warning.find("Paid", min_y=1050, max_y=1300):
            raise VMOSCloudError("TikTok не подтвердил платное партнёрство")
        proceed = warning.find("Continue", min_y=1400, max_y=1550)
        if proceed is None:
            raise VMOSCloudError("TikTok не показал подтверждение рекламы")
        await self._tap(*proceed.center)
        final = await read_screen(self.vmos, self.pad_code)
        if not any(final.find(label, min_y=650, max_y=1650) for label in
                   ("Эту публикацию могут", "Everyone can view this post",
                    "Everyone can view this video", "Tout le monde peut voir cette")):
            raise VMOSCloudError("TikTok не вернулся к публичной публикации")
        return True

    async def _allow_publish_permissions(self, current: PhoneScreen | None = None) -> PhoneScreen | None:
        """Allow required TikTok media permissions and deny optional access."""
        if not hasattr(self.vmos, "screenshot"):
            return None
        from app.services.vmos_android_profiles import dismiss_notification_permission
        for _ in range(8):
            current = current or await read_screen(self.vmos, self.pad_code)
            if await self._dismiss_camera_shortcut_prompt(current):
                current = None
                continue
            if await dismiss_notification_permission(
                self.vmos, self.pad_code, current, android_user_id=self.android_user_id,
            ):
                current = None
                continue
            text = re.sub(r"\s+", " ", current.text.casefold()).replace("'", "").replace("’", "")
            camera_or_mic = any(label in text for label in (
                "снимать фото и видео", "take pictures and record video",
                "записывать аудио", "record audio", "enregistrer des vidéos",
                "fotos te maken", "audio op te nemen", "audio opnemen",
            ))
            media = any(label in text for label in (
                "доступ к фото и видео", "access photos and videos",
                "access to photos and videos", "фото и видео на устройстве",
                "fotos en videos",
            ))
            if "tiktok" not in text or not (camera_or_mic or media):
                return current
            focus = await self.vmos.phone_command(
                self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus",
            )
            match = re.search(r"\bu(\d+)\s+(com\.(?:google\.)?android\.permissioncontroller)/", focus)
            if not match:
                focus = await self.vmos.phone_command(
                    self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1",
                )
                match = re.search(r"\bu(\d+)\s+(com\.(?:google\.)?android\.permissioncontroller)/", focus)
            if not match or (self.android_user_id is not None and int(match[1]) != self.android_user_id):
                raise VMOSCloudError("Не удалось подтвердить системный запрос разрешений нужной копии TikTok")
            labels = ("ПРИ ИСПОЛЬЗОВАНИИ ПРИЛОЖЕНИЯ", "While using the app",
                      "Lorsque vous utilisez l'application",
                      "TIJDENS GEBRUIK VAN DE APP") if camera_or_mic else (
                          "РАЗРЕШИТЬ КО ВСЕМ", "Allow all", "Allow access to all photos",
                      )
            allow = next((line for label in labels
                          if (line := current.find(label, min_y=900, max_y=2250))), None)
            if allow is None:
                # Android can wrap a single permission button across OCR
                # lines. Its system resource ID remains unambiguous.
                from app.services.vmos_native_identity import read_native_profile_nodes
                nodes = await read_native_profile_nodes(self.vmos, self.pad_code, match[2])
                resources = ({"permission_allow_foreground_only_button"} if camera_or_mic
                             else {"permission_allow_all_button", "permission_allow_button"})
                buttons = [n for n in nodes if n.get("class") == "android.widget.Button"
                           and n.get("enabled", "true") == "true"
                           and n.get("resource-id", "").rsplit("/", 1)[-1] in resources]
                if len(buttons) != 1:
                    raise VMOSCloudError("Android не показал разрешение доступа TikTok к камере или галерее")
                await self.profile._native_tap(buttons[0])
            else:
                await self._tap(*allow.center, pause=1)
            current = None
        raise VMOSCloudError("Android не завершил запросы разрешений TikTok")

    async def _native_gallery_video_control(self) -> dict[str, str] | None:
        """Exact gallery tab from accessibility when OCR missed its label."""
        if not callable(getattr(self.vmos, "phone_command", None)):
            return None
        from app.services.vmos_native_identity import read_native_profile_nodes
        try:
            nodes = await read_native_profile_nodes(
                self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE,
            )
        except VMOSCloudError:
            return None
        labels = {"видео", "video", "videos", "vidéos"}
        matches = []
        for node in nodes:
            if node.get("enabled", "true") != "true" or not any(
                node.get(key, "").strip().casefold() in labels for key in ("text", "content-desc")
            ):
                continue
            box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
            if box:
                left, top, right, bottom = map(int, box.groups())
                if 0 <= left < right <= 1080 and 170 <= top < bottom <= 400 and right-left <= 500:
                    matches.append(node)
        # A tab exposes both its labeled container and its child TextView.
        # Prefer the container, including its selected (non-clickable) state.
        tabs = [n for n in matches if n.get("class") in
                {"android.widget.FrameLayout", "android.widget.Button", "android.view.View"}
                and n.get("content-desc", "").strip().casefold() in labels]
        if tabs:
            return tabs[0] if len(tabs) == 1 else None
        return matches[0] if len(matches) == 1 else None

    async def _open_gallery_from_camera(self) -> None:
        if hasattr(self.vmos, "screenshot"):
            async def is_gallery(current: PhoneScreen) -> bool:
                if current.find("Недавнее", max_y=350):
                    return True
                header = any(current.find(label, max_y=200) for label in ("Все", "Bce", "All"))
                all_tab = any(current.find(label, min_y=200, max_y=350, max_x=350)
                              for label in ("Все", "Bce", "All"))
                photo = current.find("Фото", min_y=200, max_y=350)
                if not (header and all_tab and current.gallery_video_tab()
                        and photo and photo.center[0] >= 700
                        and callable(getattr(self.vmos, "phone_command", None))):
                    return False
                # This alternate picker belongs to the exact bound TikTok copy.
                # Similar tab labels in another app/user are not sufficient.
                focus = await self.vmos.phone_command(
                    self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
                picker = (rf"\bu{self.android_user_id or 0} "
                          + re.escape(self.package_name or TIKTOK_PACKAGE)
                          + r"/com\.ss\.android\.ugc\.aweme\.(?:shortvideo\.mvtemplate\.choosemedia\.MvChoosePhotoActivity|adaptation\.saa\.SAAActivity)(?:\s|\})")
                return isinstance(focus, str) and re.search(picker, focus) is not None

            current = None
            for attempt in range(4):
                current = await read_screen(self.vmos, self.pad_code)
                current = await self._allow_publish_permissions(current)
                if await is_gallery(current):
                    break
                camera_nav = next((line for label in (
                    "ТВОРЧЕСТВО", "Все эффекты", "КАМЕРА", "KAMEPA", "ЭФИР",
                ) if (line := current.find(label, min_y=2100))), None)
                modern_camera = _is_camera_screen(current)
                native_camera = None if modern_camera else await self._native_camera_nodes(current)
                if not modern_camera and native_camera is None:
                    # Camera animation/first-use controls can hide the owner
                    # header before camera labels or the native tree settle.
                    # Re-read the same bound app without tapping an unknown
                    # screen; the foreground check rejects another copy/app.
                    if attempt < 3:
                        await self._foreground()
                        await asyncio.sleep(1)
                        continue
                    raise VMOSCloudError("TikTok не показал распознанную камеру загрузки видео")
                native_gallery = None
                if callable(getattr(self.vmos, "phone_command", None)):
                    from app.services.vmos_native_identity import read_native_profile_nodes
                    if native_camera is not None:
                        nodes = native_camera
                    else:
                        try:
                            nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
                        except VMOSCloudError:
                            nodes = []
                    controls = []
                    for node in nodes:
                        box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
                        if box and node.get("clickable") == "true" and node.get("enabled", "true") == "true":
                            controls.append((node, tuple(map(int, box.groups()))))
                    capture = [b for n,b in controls if n.get("class") == "android.widget.Button"
                               and 300 <= b[0] < 450 and 600 <= b[2] <= 780
                               and 1500 <= b[1] < b[3] <= 2200 and b[3]-b[1] >= 200]
                    named_gallery = [n for n,b in controls
                                     if n.get("resource-id", "").rsplit("/", 1)[-1] == "upload_hot_area"
                                     and 0 <= b[0] < b[2] <= 1080 and 1500 <= b[1] < b[3] <= 2350
                                     and 100 <= b[2]-b[0] <= 350 and 100 <= b[3]-b[1] <= 350]
                    if len(named_gallery) == 1:
                        native_gallery = named_gallery[0]
                    elif len(capture) == 1 and not named_gallery:
                        center = (capture[0][1]+capture[0][3])/2
                        galleries = [n for n,b in controls if n.get("class") == "android.widget.FrameLayout"
                                     and 700 <= b[0] < b[2] <= 1080 and 1500 <= b[1] < b[3] <= 2200
                                     and 100 <= b[2]-b[0] <= 350 and 100 <= b[3]-b[1] <= 350
                                     and abs((b[1]+b[3])/2-center) <= 200]
                        if len(galleries) == 1:
                            native_gallery = galleries[0]
                if native_gallery is not None:
                    await self.profile._native_tap(native_gallery)
                else:
                    if camera_nav is None or not current.find("ФОТО", min_y=1500, max_y=1900):
                        raise VMOSCloudError("TikTok не показал однозначный вход в галерею камеры")
                    # The alternate camera places its gallery at bottom left.
                    await self._tap(90, camera_nav.center[1] - 12)
                current = None
                break
            filter_tapped = False
            for _ in range(5):
                gallery = current or await read_screen(self.vmos, self.pad_code)
                current = None
                gallery = await self._allow_publish_permissions(gallery)
                if await is_gallery(gallery):
                    if gallery.gallery_video_tab_selected():
                        return
                    video = gallery.gallery_video_tab()
                    native = await self._native_gallery_video_control() if video is None or filter_tapped else None
                    if native and native.get("selected") == "true":
                        return
                    if not filter_tapped and video is not None:
                        await self._tap(*video.center)
                        filter_tapped = True
                    elif not filter_tapped and native is not None:
                        await self.profile._native_tap(native)
                        filter_tapped = True
                await asyncio.sleep(1)
            raise VMOSCloudError("TikTok не открыл галерею видео")
        await self._tap(885, 1890)

    async def _select_first_gallery_video(self) -> None:
        """Select the verified first file even when a picker notice moves its row."""
        if not self.android_user_id or not callable(getattr(self.vmos, "phone_command", None)):
            await self._tap(180, 510)
            return
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(
            self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
        cells = {}
        for node in nodes:
            if (node.get("class") != "android.widget.FrameLayout"
                    or node.get("clickable") != "true" or node.get("enabled", "true") != "true"):
                continue
            box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
            if not box:
                continue
            left, top, right, bottom = map(int, box.groups())
            if (0 <= left < right <= 1080 and 300 <= top < bottom <= 2200
                    and 260 <= right-left <= 400 and 200 <= bottom-top <= 800
                    and any(abs(left-column) <= 30 for column in (0, 360, 720))):
                cells[(top, left)] = node
        if not cells:
            raise VMOSCloudError("TikTok не показал плитку проверенного видео в галерее")
        first_top = min(top for top, _ in cells)
        first = [node for (top, left), node in cells.items() if abs(top-first_top) <= 20 and left <= 30]
        if len(first) != 1:
            raise VMOSCloudError("TikTok не показал однозначный первый файл галереи")
        await self._foreground()
        await self.profile._native_tap(first[0])

    async def _wait_caption_tail(self, caption: str, *, attempts: int = 8) -> bool:
        words = re.findall(r"\w+", caption)
        if not words:
            return False
        expected = words[-1].casefold()
        for attempt in range(attempts):
            visible = await read_screen(self.vmos, self.pad_code)
            caption_words = (word.casefold()
                             for line in visible.lines if 180 <= line.center[1] < 850
                             for word in re.findall(r"\w+", line.text))
            if any(SequenceMatcher(None, expected, word).ratio() >= 0.8
                   for word in caption_words):
                return True
            if attempt + 1 < attempts:
                await asyncio.sleep(1)
        return False

    async def _advance_to_publish_form(self) -> None:
        preview_next = await self._wait_any("Далее", "Next", "Suivant", min_y=1800)
        await self._tap(*preview_next.center)
        # TikTok can open the publish form directly from the video preview.
        # Only a verified editor screen needs a second Next tap.
        try:
            await self._publish_button()
            return
        except VMOSCloudError:
            editor_next = await self._wait_any("Далее", "Next", "Suivant", min_y=1800)
            await self._tap(*editor_next.center)

    async def _focus_caption_field(self) -> None:
        fields = await self.profile.nodes("android.widget.EditText")
        field = next((n for n in fields if n.kind == "android.widget.EditText"), None)
        if field is not None:
            await self.profile.tap(field)
            return
        if not hasattr(self.vmos, "screenshot"):
            raise VMOSCloudError("TikTok не показал поле подписи")
        form = await read_screen(self.vmos, self.pad_code)
        placeholder = await asyncio.to_thread(
            form.region_text, (20, 180, 580, 370), languages="rus+eng"
        )
        if (not form.find("Хэштеги", min_y=600, max_y=900)
                or "Добавьте описание" not in placeholder):
            raise VMOSCloudError("TikTok не показал пустое поле подписи")
        # The preview label over the thumbnail is often missed by OCR. The
        # hashtags row, placeholder and red Publish button identify this form.
        await self._publish_button()
        await self._tap(200, 250)

    async def _confirm_inline_music_rights(self) -> None:
        """Some builds put the required music checkbox on the publish form."""
        if not hasattr(self.vmos, "screenshot"):
            return
        current = await read_screen(self.vmos, self.pad_code)
        text = re.sub(r"\s+", " ", current.text.casefold())
        music = ("музык" in text and "прав" in text) or ("music" in text and "rights" in text)
        if not music:
            return
        if not self.music_rights_confirmed:
            raise MusicRightsRequired("TikTok требует подтверждение прав на музыку в форме публикации")
        await self._publish_button()
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
        native_text = " ".join(n.get("text", "") for n in nodes).casefold()
        if not (("музык" in native_text and "прав" in native_text and "принимаю" in native_text)
                or ("music" in native_text and "rights" in native_text and "accept" in native_text)):
            raise PhoneSubmissionIncomplete("Не удалось проверить подтверждение прав на музыку в форме")
        boxes = [n for n in nodes if (n.get("checkable") == "true" or n.get("class") == "android.widget.CheckBox")
                 and n.get("enabled", "true") == "true"]
        if len(boxes) != 1 or boxes[0].get("checked") not in {"true", "false"}:
            raise PhoneSubmissionIncomplete("TikTok не показал однозначный флажок прав на музыку")
        if boxes[0]["checked"] == "false":
            await self._publish_checkpoint("inline_music_confirmation")
            await self.profile._native_tap(boxes[0])
            updated = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
            checked = [n for n in updated if (n.get("checkable") == "true" or n.get("class") == "android.widget.CheckBox")
                       and n.get("enabled", "true") == "true"]
            if len(checked) != 1 or checked[0].get("checked") != "true":
                raise PhoneSubmissionIncomplete("TikTok не подтвердил включение флажка прав на музыку")
        await self._publish_checkpoint("inline_music_accepted", music_rights_verified=True)

    async def _dismiss_friends_feed_intro(self, current: PhoneScreen) -> bool:
        """Dismiss only the informational Friends sheet after an acknowledged send."""
        text = re.sub(r"\s+", " ", current.text.casefold())
        if not ("посмотрите публикации друзей" in text
                and "рекомендовать ваш аккаунт другим" in text):
            return False
        if (self.android_user_id is None or not all(self.phone_review_proof.get(k) is True
                for k in ("submit_intent", "publish_tap_acknowledged"))):
            return False
        if self.phone_review_proof.get("friends_intro_dismissed"):
            raise PhoneSubmissionIncomplete("TikTok не закрыл подсказку ленты друзей; повторное нажатие остановлено")
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(
            self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
        native_text = re.sub(r"\s+", " ", " ".join(n.get("text", "") for n in nodes).casefold())
        if not ("посмотрите публикации друзей" in native_text
                and "рекомендовать ваш аккаунт другим" in native_text):
            raise PhoneSubmissionIncomplete("Подсказка ленты друзей изменилась")
        buttons = []
        for node in nodes:
            if (node.get("class") != "android.widget.Button" or node.get("enabled") != "true"
                    or node.get("clickable") != "true"
                    or node.get("text", "").strip().casefold() not in {"ok", "ок"}):
                continue
            box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
            if box:
                x1, y1, x2, y2 = map(int, box.groups())
                if 0 <= x1 < x2 <= 1080 and 2000 <= y1 < y2 <= 2400:
                    buttons.append(node)
        if len(buttons) != 1:
            raise PhoneSubmissionIncomplete("TikTok не показал однозначную кнопку закрытия подсказки друзей")
        await self._foreground()
        await self._publish_checkpoint("friends_intro_dismissed", friends_intro_dismissed=True)
        await self.profile._native_tap(buttons[0])
        return True

    async def _dismiss_camera_shortcut_prompt(self, current: PhoneScreen) -> bool:
        """Decline only the bound launcher request for TikTok's camera shortcut."""
        if (not current.find("Add to Home screen", min_y=600, max_y=1200)
                or not current.find("TikTok-camera", min_y=800, max_y=1500)
                or self.android_user_id is None):
            return False
        if self.phone_review_proof.get("camera_shortcut_declined"):
            raise VMOSCloudError("Android не закрыл запрос ярлыка; повторное нажатие остановлено")
        focus = await self.vmos.phone_command(
            self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
        expected = (rf"\bu{self.android_user_id} com\.android\.(?:mxLauncher3|launcher3)"
                    + r"/com\.android\.launcher3\.dragndrop\.AddItemActivity\b")
        if not isinstance(focus, str) or not re.search(expected, focus):
            raise VMOSCloudError("Не подтверждён системный запрос ярлыка назначенной копии TikTok")
        decline = [line for line in current.lines if line.text.strip().casefold()
                   in {"annuleren", "cancel", "отмена"}
                   and 1000 <= line.center[1] <= 2100 and line.center[0] < 550]
        if len(decline) != 1:
            raise VMOSCloudError("Android не показал однозначную отмену создания ярлыка")
        await self._publish_checkpoint("camera_shortcut_declined", camera_shortcut_declined=True)
        await self._tap(*decline[0].center)
        return True

    async def _dismiss_notification_intro(self, current: PhoneScreen) -> bool:
        """Decline TikTok's own notification introduction, never an auth dialog."""
        notice_text = re.sub(r"\s+", " ", " ".join(
            line.text for line in current.lines if 1400 <= line.center[1] <= 1850)).casefold()
        post_notice = ("первых реакциях" in notice_text and "новую публикацию" in notice_text
                       and current.find("Получать уведомления", min_y=2000, max_y=2300))
        if post_notice and self.android_user_id is not None:
            if self.phone_review_proof.get("post_notifications_declined"):
                raise VMOSCloudError("TikTok не закрыл предложение уведомлений о публикации")
            close = [line for line in current.lines if line.text.strip().casefold() in {"x", "х", "×"}
                     and 850 <= line.center[0] <= 1020 and 1300 <= line.center[1] <= 1550]
            if (len(close) > 1 or not current.image
                    or current.red_pixels((100, 2100, 1000, 2300)) <= 5000):
                raise VMOSCloudError("Не подтверждена кнопка закрытия уведомлений о публикации")
            await self._foreground()
            if not close:
                from app.services.vmos_native_identity import read_native_profile_nodes
                nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE)
                targets = [node for node in nodes if node.get("resource-id") == (self.package_name or TIKTOK_PACKAGE) + ":id/e_w"
                           and node.get("clickable") == "true" and node.get("enabled") == "true"
                           and (box := re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", "")))
                           and 850 <= int(box[1]) < int(box[3]) <= 1080
                           and 1100 <= int(box[2]) < int(box[4]) <= 1550]
                if len(targets) != 1:
                    raise VMOSCloudError("Не подтверждена кнопка закрытия уведомлений о публикации")
                await self._publish_checkpoint("post_notifications_declined", post_notifications_declined=True)
                await self.profile._native_tap(targets[0])
                return True
            size = await self.vmos.phone_command(self.pad_code, "wm size")
            dimensions = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", size)
            if not dimensions or tuple(map(int, dimensions[-1])) not in {(1080, 2340), (1080, 2400)}:
                raise VMOSCloudError("Не подтверждён размер экрана уведомлений")
            width, height = map(int, dimensions[-1]);x, y = close[0].center
            await self._publish_checkpoint("post_notifications_declined", post_notifications_declined=True)
            await self.vmos.phone_command(self.pad_code, f"input tap {round(x*width/1080)} {round(y*height/2400)}")
            await asyncio.sleep(.5)
            return True
        title = current.find("Включить уведомления?", min_y=1500, max_y=2200)
        if title is None or title.text.strip().casefold() != "включить уведомления?":
            return False
        if self.android_user_id is None:
            return False
        if self.phone_review_proof.get("notification_intro_declined"):
            raise VMOSCloudError("TikTok не закрыл предложение уведомлений; повторное нажатие остановлено")
        decline = [line for line in current.lines
                   if line.text.strip().casefold() == "не сейчас"
                   and 2100 <= line.center[1] <= 2390 and line.center[0] < 550]
        if (len(decline) != 1 or not current.image
                or current.red_pixels((550, 2190, 1030, 2380)) <= 5000):
            raise VMOSCloudError("TikTok не показал однозначный отказ от уведомлений")
        await self._foreground()
        await self._publish_checkpoint("notification_intro_declined", notification_intro_declined=True)
        await self._tap(*decline[0].center)
        return True

    async def _complete_publish_confirmations(self) -> None:
        """Finish a bounded chain of known dialogs without repeating Publish."""
        if not hasattr(self.vmos, "screenshot"):
            confirm = await self._find_any("Опубликовать", "Post", "Publier", min_y=1200)
            if confirm and confirm.bounds[1] < 1800:
                await self.profile.tap(confirm)
            return
        from app.services.vmos_native_identity import read_native_profile_nodes
        from app.services.vmos_android_profiles import dismiss_notification_permission
        seen: set[str] = set()
        upload_deadline = None
        missing_progress_reads = 0
        for observation in range(180):
            if upload_deadline is None and observation >= 12:
                break
            if upload_deadline is not None and monotonic() >= upload_deadline:
                raise PhoneSubmissionIncomplete("TikTok продолжает загрузку; повторная отправка остановлена")
            current = await read_screen(self.vmos, self.pad_code)
            if await self._dismiss_camera_shortcut_prompt(current):
                continue
            if await dismiss_notification_permission(
                    self.vmos, self.pad_code, current, android_user_id=self.android_user_id):
                await self._publish_checkpoint("optional_permissions_declined", optional_permissions_declined=True)
                continue
            if await self._dismiss_notification_intro(current):
                continue
            text = re.sub(r"\s+", " ", current.text.casefold())
            restricted = ("temporarily prevented from posting" in text
                          or "временно запрещено публиковать" in text
                          or "публикация временно запрещена" in text)
            if restricted:
                await self._publish_checkpoint("platform_posting_restricted", platform_posting_restricted=True)
                raise PhoneSubmissionIncomplete("TikTok временно запретил публикации из-за нарушений Правил сообщества")
            # This optional consent can cover an upload already in progress.
            # Reuse the narrow, verified decline handler; never grant access or
            # mistake the modal for a failed send and repeat Publish.
            if await self.profile.dismiss_optional_data_prompt(current):
                await self._publish_checkpoint("optional_data_declined", optional_data_declined=True)
                continue
            if await self._dismiss_friends_feed_intro(current):
                continue
            if (self.phone_review_proof.get("publish_tap_acknowledged") is True
                    and _empty_friends_submission_feed(current)):
                await self._foreground()
                progress_text = await asyncio.to_thread(
                    current.region_text, (35, 295, 165, 355), languages="eng")
                percent = re.search(r"(?<!\d)(100|[0-9]{1,2})\s*%", progress_text)
                marker = percent is not None or "%" in progress_text or current.find("%", max_y=450, max_x=230)
                if marker:
                    if upload_deadline is None:
                        upload_deadline = monotonic() + 600
                    missing_progress_reads = 0
                    value = int(percent[1]) if percent else None
                    if (not self.phone_review_proof.get("upload_in_progress")
                            or self.phone_review_proof.get("upload_progress") != value):
                        await self._publish_checkpoint("uploading", upload_in_progress=True, upload_progress=value)
                    await asyncio.sleep(2)
                    continue
                if upload_deadline is not None:
                    missing_progress_reads += 1
                    if missing_progress_reads < 2:
                        await asyncio.sleep(2)
                        continue
                    await self._publish_checkpoint("upload_completed", upload_in_progress=False, upload_completed=True)
                return
            public = ("публичное видео" in text and "публичный аккаунт" in text) or (
                "public video" in text and "public account" in text
            )
            music = ("музык" in text and ("прав" in text or "подтверждени" in text)) or (
                "music" in text and "rights" in text and "confirm" in text
            )
            if not public and not music:
                # Some builds open the just-submitted video directly instead
                # of returning to the feed. Its owner-only views footer is an
                # accepted transition, not yet proof of a public publication.
                # The following link reader still checks owner and creation
                # time before the scheduler can mark the send published.
                own_views = any(current.find(label, min_y=2150) for label in
                                ("Просмотры:", "Views:", "Vues :",
                                 "Узнайте, кто смотрел ваши", "See who viewed your"))
                if (own_views and self.android_user_id is not None
                        and self.phone_review_proof.get("submit_intent") is True
                        and self.phone_review_proof.get("publish_tap_acknowledged") is True
                        and callable(getattr(self.vmos, "phone_command", None))):
                    focus = await self.vmos.phone_command(
                        self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
                    if re.search(rf"\bu{self.android_user_id} "
                                 + re.escape(self.package_name or TIKTOK_PACKAGE)
                                 + r"/com\.ss\.android\.ugc\.aweme\.detail\.ui\.DetailActivity\b", focus):
                        await self._publish_checkpoint("own_video_visible", own_video_visible=True)
                        return
                # An unchanged form, an error or an unknown screen is not
                # acceptance. In particular, do not launch the profile here:
                # leaving the editor can turn the staged upload into a draft.
                owner = current.has_handle(self.handle) and (
                    _pencil_profile_visible(current, self.handle) or any(
                        current.find(label) for label in
                        ("Поделиться профилем", "Share profile", "Partager le profil",
                         "Добавить описание")))
                upload = re.search(r"(?:загрузка|публикуется|uploading|posting)\s*\d{1,3}\s*%", text)
                form = any(label in text for label in (
                    "эту публикацию могут", "everyone can view this", "tout le monde peut voir",
                    "добавьте описание", "add description", "ajouter une description"))
                drafts = re.search(r"(?:черновики|drafts)\s*[:：]?\s*(\d+)", text)
                before = self.phone_review_proof.get("draft_count_before")
                if (owner and not upload and type(before) is int and drafts
                        and int(drafts[1]) > before):
                    await self._publish_checkpoint("draft_saved", draft_saved_only=True)
                    raise PhoneSubmissionIncomplete("В TikTok появился новый черновик вместо завершённой публикации")
                accepted_feed = _visible_submission_feed(
                    current, recover_inbox=self.android_user_id is not None
                    and self.phone_review_proof.get("publish_tap_acknowledged") is True)
                if not form and (owner or accepted_feed or upload):
                    return
                # The final form itself has a Drafts button. Its presence
                # cannot prove the video was saved rather than submitted.
                if not form and "черновики" in text and not current.has_handle(self.handle):
                    raise PhoneSubmissionIncomplete("Ролик остался в черновиках TikTok; публикация не подтверждена")
                if form:
                    await asyncio.sleep(2)
                    continue
                # Rendering/upload transitions can be unlabeled for a while.
                # Observe within the same finite budget; never tap Publish
                # again or leave a possibly staged editor to inspect a profile.
                await asyncio.sleep(2)
                continue
            gate = "music_rights" if music else "public_visibility"
            if gate in seen:
                raise PhoneSubmissionIncomplete("TikTok не завершил подтверждение публикации; повторная отправка остановлена")
            if music and not self.music_rights_confirmed:
                raise MusicRightsRequired("TikTok запрашивает подтверждение прав на музыку для этого видео")
            nodes = await read_native_profile_nodes(
                self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE,
            )
            native_text = re.sub(r"\s+", " ", " ".join(n.get("text", "") for n in nodes).casefold())
            if music:
                if "музык" not in native_text and "music" not in native_text:
                    raise PhonePublishUncertain("Экран подтверждения музыки изменился")
                boxes = [n for n in nodes if (n.get("checkable") == "true"
                         or n.get("class") == "android.widget.CheckBox")
                         and n.get("enabled", "true") == "true"]
                if len(boxes) > 1 or (boxes and boxes[0].get("checked") not in {"true", "false"}):
                    raise PhonePublishUncertain("TikTok не показал однозначное подтверждение прав на музыку")
                if boxes and boxes[0]["checked"] == "false":
                    await self.profile._native_tap(boxes[0])
                    nodes = await read_native_profile_nodes(
                        self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE,
                    )
                    checked = [n for n in nodes if (n.get("checkable") == "true"
                               or n.get("class") == "android.widget.CheckBox")
                               and n.get("enabled", "true") == "true"]
                    if len(checked) != 1 or checked[0].get("checked") != "true":
                        raise PhonePublishUncertain("TikTok не подтвердил выбор прав на музыку")
                labels = {"опубликовать видео", "post video", "publier la vidéo"}
            else:
                if not (("публичное видео" in native_text and "публичный аккаунт" in native_text)
                        or ("public video" in native_text and "public account" in native_text)):
                    raise PhonePublishUncertain("Экран публичной публикации изменился")
                labels = {"опубликовать", "post", "publier"}
            buttons = [n for n in nodes if n.get("class") == "android.widget.Button"
                       and n.get("enabled") == "true"
                       and n.get("text", "").strip().casefold() in labels]
            if len(buttons) != 1:
                raise PhonePublishUncertain("TikTok не показал однозначную кнопку подтверждения публикации")
            seen.add(gate)
            await self._publish_checkpoint(gate + "_confirmation")
            await self.profile._native_tap(buttons[0])
            await asyncio.sleep(1)
        raise PhoneSubmissionIncomplete("TikTok не подтвердил завершение отправки; повторное нажатие остановлено")

    async def _open_create_camera(self) -> None:
        if not hasattr(self.vmos, "screenshot"):
            await self._tap(540, 2290)
            return
        from app.services.vmos_native_identity import read_native_profile_nodes, native_profile_owner
        await self._foreground()
        try:
            nodes = await read_native_profile_nodes(
                self.vmos, self.pad_code, self.package_name or TIKTOK_PACKAGE,
            )
        except VMOSCloudError:
            # Some builds expose no useful tree. Anchor the central button to
            # the visible navigation labels on the verified owner profile.
            current = await read_screen(self.vmos, self.pad_code)
            profile = next((line for label in ("Профиль", "Profile", "Profil")
                            if (line := current.find(label, min_y=2200))
                            and line.center[0] >= 750), None)
            home = next((current.find(label, min_y=2200) for label in
                         ("Главная", "Home", "Accueil") if current.find(label, min_y=2200)), None)
            if not current.has_handle(self.handle) or profile is None or home is None:
                raise VMOSCloudError("TikTok не показал кнопку создания на нужном профиле") from None
            await self._tap(540, profile.center[1] - 35)
            return
        if native_profile_owner(nodes) != self.handle.casefold():
            raise VMOSCloudError("Перед созданием видео не подтверждён нужный профиль TikTok")
        uploads = [n for n in nodes if n.get("text", "").strip() == "Загрузить"
                   and n.get("enabled", "true") == "true"]
        if len(uploads) == 1:
            # The empty owner profile exposes a direct upload entry. It can
            # open the same media picker without initializing the camera.
            await self.profile._native_tap(uploads[0])
            await asyncio.sleep(1.5)
            return
        buttons = [n for n in nodes if n.get("class") == "android.widget.Button"
                   and n.get("enabled", "true") == "true" and n.get("clickable") == "true"
                   and n.get("content-desc", "").strip().casefold() in {"создать", "create", "créer"}]
        if len(buttons) != 1:
            raise VMOSCloudError("TikTok не показал однозначную кнопку создания видео")
        await self.profile._native_tap(buttons[0])
        await asyncio.sleep(1.5)

    async def publish(self, *, filename: str, caption: str) -> str | None:
        if not re.fullmatch(r"autopost-[1-9][0-9]*(?:-[1-9][0-9]*)?\.mp4", filename):
            raise ValueError("Недопустимое имя видео")
        await self._verify_video_in_gallery(filename)
        self.phone_review_proof.update(
            source_match_verified=bool(self.expected_video_sha256 and self.expected_video_size),
            source_sha256=self.expected_video_sha256,
        )
        await self._publish_checkpoint("validating_source", source_filename=filename)
        if await self.verify_account():
            await self.profile.back()
        if hasattr(self.vmos, "screenshot"):
            current = await read_screen(self.vmos, self.pad_code)
            tab = current.selected_profile_tab(500)
            if tab and tab[0] == 0 and current.public_grid_tile_y(tab[1]) is not None:
                text = re.sub(r"\s+", " ", current.text.casefold())
                drafts = re.search(r"(?:черновики|drafts)\s*[:：]?\s*(\d+)", text)
                if drafts:
                    self.phone_review_proof["draft_count_before"] = int(drafts[1])
                elif not re.search(r"черновики|drafts", text):
                    self.phone_review_proof["draft_count_before"] = 0
        await self._publish_checkpoint("opening_create")
        await self._open_create_camera()
        await self._foreground()
        await self._publish_checkpoint("opening_gallery")
        await self._open_gallery_from_camera()
        await self._publish_checkpoint("gallery_ready")
        await self._verify_video_in_gallery(filename)
        await self._publish_checkpoint("selecting_source", source_selected=True)
        await self._select_first_gallery_video()
        await self._advance_to_publish_form()
        # A first-use location prompt may block the publication form.
        if await self._find("OK"):
            await self.profile.tap(await self._wait("OK"))
        await self._publish_button()
        if await self._find_any("Эту публикацию могут просматривать все",
                                "Everyone can view this post",
                                "Everyone can view this video",
                                "Tout le monde peut voir cette") is None:
            raise VMOSCloudError("TikTok не подтвердил публичную видимость ролика")
        self.phone_review_proof["audience_everyone_verified"] = True
        await self._publish_checkpoint("editing_caption")
        if caption:
            await self._focus_caption_field()
            await self.vmos.phone_input_text(self.pad_code, caption)
            fields = await self.profile.nodes("android.widget.EditText")
            exact_text = any(n.kind == "android.widget.EditText" and caption in n.text
                             for n in fields)
            if not exact_text and hasattr(self.vmos, "screenshot"):
                exact_text = await self._wait_caption_tail(caption)
            if not exact_text:
                raise VMOSCloudError("TikTok не подтвердил полную подпись; публикация не началась")
            if hasattr(self.vmos, "screenshot"):
                await self._publish_checkpoint("restoring_publish_form")
                await self._restore_publish_form_after_caption()
        from app.services.vmos_submission_evidence import caption_digest
        self.phone_review_proof.update(caption_verified=True, caption_sha256=caption_digest(caption))
        await self._confirm_inline_music_rights()
        await self._publish_checkpoint("form_ready")
        # Finding the control is a read. Failure here must never be recorded
        # as a completed tap.
        publish_button = await self._publish_button()
        native_target = getattr(self, "_native_publish_target", None)
        if native_target is not None:
            await self._foreground()
        # From here any timeout has an unknown outcome; never auto-retry.
        try:
            posted_after = datetime.now(UTC)
            await self._publish_checkpoint("submit_intent", submit_intent=True,
                                           posted_after=posted_after.isoformat(),
                                           submit_input_channel="native" if native_target else "vendor")
            if native_target is not None:
                await self.vmos.phone_command(
                    self.pad_code, f"input tap {native_target[0]} {native_target[1]}")
                await asyncio.sleep(4)
            else:
                await self._tap(*publish_button, pause=4)
            await self._publish_checkpoint("submit_acknowledged", publish_tap_acknowledged=True)
            if hasattr(self.vmos, "screenshot") and await self._handle_ad_disclosure(caption):
                await self._tap(*await self._publish_button(), pause=4)
            await self._complete_publish_confirmations()
            await self._publish_checkpoint("submission_accepted", submit_completed=True)
            await asyncio.sleep(8)
            await self._foreground()
            await self._publish_checkpoint("reading_public_link")
            return await self._wait_for_public_url(posted_after, caption)
        except PhonePublishUncertain:
            raise
        except Exception as exc:  # noqa: BLE001 — every post-tap error is uncertain
            raise PhonePublishUncertain("Результат публикации на телефоне не подтверждён") from exc
