"""Guarded Instagram actions on a bound VMOS Android profile.

The visible Instagram handle is checked before any profile mutation or post.
Screens that cannot be identified stop the action instead of guessing a tap.
"""

from __future__ import annotations

import asyncio
from difflib import SequenceMatcher
from io import BytesIO
import re
from html import unescape
from collections.abc import Callable

from PIL import Image, ImageOps

from app.services.vmos_avatar_match import distance, gallery_match, load_image
from app.services.vmos_avatar_media import AvatarError

from app.services.vmos_cloud import (VMOSCloudClient, VMOSCloudError,
                                     media_provider_unavailable)
from app.services.vmos_screen import PhoneScreen, screen as read_screen
from app.services.vmos_android_profiles import (activate_profile_user, dismiss_notification_permission,
                                              _is_instagram_notification_request)


PACKAGE = "com.instagram.android"
_HANDLE = re.compile(r"[A-Za-z0-9._]{1,30}")
_COMPONENT = re.compile(r"com\.instagram\.android/[A-Za-z0-9_.$]+")
_XML_ATTR = re.compile(r'([\w-]+)="([^"]*)"')


def _for_you_reels_feed(current: PhoneScreen, *, require_header: bool = True) -> bool:
    """Recognize observed Reels headers and their undimmed selected footer."""
    headers = (("Для вас", "Друзья"), ("For you", "Friends"), ("Pour vous", "Amis"),
               ("Reels", "Друзья"), ("Reels", "Friends"))
    header = any(current.find(first, max_y=250) and current.find(second, max_y=250)
                 for first, second in headers)
    if not current.image:
        return False
    try:
        with Image.open(BytesIO(current.image)) as image:
            if image.size != (1080, 2400):
                return False
            rgb = image.convert("RGB")
            selected = sum(min(pixel) > 225 for pixel in rgb.crop((270, 2140, 380, 2260)).getdata())
            home = sum(min(pixel) > 225 for pixel in rgb.crop((55, 2140, 165, 2260)).getdata())
    except (OSError, ValueError):
        return False
    if selected < 2000 or selected <= 2 * home:
        return False
    if require_header and not header:
        # Whole-screen sparse OCR can miss white header text over a bright
        # playing video. Re-read only the observed header after validating
        # the selected, undimmed footer; the header remains mandatory.
        try:
            text=re.sub(r'\s+',' ',current.region_text((200,100,970,235),languages='rus+eng')).casefold()
        except VMOSCloudError:
            return False
        header=any(first.casefold() in text and second.casefold() in text
            for first,second in headers)
        if not header:
            # The classic Reels title is narrower than the newer tab pair.
            # Mixed-language OCR over a playing video can lose this English
            # word; read only its observed location after footer validation.
            for box in ((250,120,500,205), (260,130,480,200)):
                try:
                    title = current.region_text(box, languages='eng').strip()
                except VMOSCloudError:
                    continue
                if re.match(r'^reels\b', title, re.I):
                    header = True
                    break
    return header or not require_header


def _bound_main_activity(focus: str, package_name: str, android_user_id: int) -> bool:
    """Recognize observed main screens only in the exact assigned app copy."""
    activities=(".activity.MainTabActivity",package_name+".activity.MainTabActivity",
                "com.instagram.mainactivity.InstagramMainActivity")
    pattern=(r"\bu"+re.escape(str(android_user_id))+" "+re.escape(package_name)
             +r"/(?:"+"|".join(re.escape(value) for value in activities)+r")(?=\s|\})")
    return isinstance(focus,str) and bool(re.search(pattern,focus))


def _native_home_feed(nodes: list[dict], package_name: str) -> bool:
    """Observed home feed, independent of the Reels tab's visual treatment."""
    prefix=package_name+':id/'
    ids={node.get('resource-id') for node in nodes}
    if not {prefix+name for name in ('action_bar_title_view','row_feed_profile_header',
            'row_feed_photo_profile_name','media_group')} <= ids:
        return False
    if any(node.get('class')=='android.widget.EditText' and node.get('enabled')!='false' for node in nodes):
        return False
    for index,name in enumerate(('feed_tab','clips_tab','direct_tab','search_tab','profile_tab')):
        matches=[node for node in nodes if node.get('resource-id')==prefix+name]
        if len(matches)!=1 or matches[0].get('clickable')!='true' or matches[0].get('enabled')!='true':
            return False
        box=re.fullmatch(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]',matches[0].get('bounds',''))
        if not box:
            return False
        left,top,right,bottom=map(int,box.groups())
        if not (index*216<=left<right<=(index+1)*216 and 1800<=top<bottom<=2400 and bottom-top<=250):
            return False
    return True


class InstagramAccountMissing(VMOSCloudError):
    """The requested account is not the one selected in Instagram."""


class InstagramPublishUncertain(VMOSCloudError):
    """The Share button was tapped; a retry could create a duplicate post."""


class InstagramSecurityChallenge(VMOSCloudError):
    """An observed human-verification screen requires manual takeover."""

    def __init__(self, message: str | None = None):
        super().__init__(message or "Instagram требует подтвердить, что вы — человек. Пройдите проверку вручную на телефоне.")


class InstagramPhone:
    def __init__(self, vmos: VMOSCloudClient, pad_code: str, handle: str,
                 *, android_user_id: int | None = None,
                 package_name: str | None = None,
                 expected_video_size: int | None = None,
                 expected_video_sha256: str | None = None) -> None:
        self.vmos = vmos
        self.pad_code = pad_code
        self.handle = handle.strip().lstrip("@")
        self.android_user_id = android_user_id if android_user_id is not None else 0
        self.package_name=package_name or PACKAGE
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+",self.package_name):
            raise ValueError("Недопустимый пакет Instagram")
        self.component_pattern=re.compile(re.escape(self.package_name)+r"/[A-Za-z0-9_.$]+")
        self.expected_video_size = expected_video_size
        self.expected_video_sha256 = expected_video_sha256
        self.candidate_video_url: str | None = None
        self.phone_review_proof: dict = {}
        self.on_publish_progress = None
        if not _HANDLE.fullmatch(self.handle):
            raise ValueError("Укажите логин Instagram без @")

    async def _screen(self) -> PhoneScreen:
        current = await read_screen(self.vmos, self.pad_code)
        if self.expected_video_sha256:
            current = await self._allow_reel_permissions(current)
        if _is_instagram_notification_request(current.text):
            if await dismiss_notification_permission(self.vmos, self.pad_code, current,
                    android_user_id=self.android_user_id, app_name="Instagram"):
                current = await read_screen(self.vmos, self.pad_code)
        text = re.sub(r"\s+", " ", current.text.casefold())
        phone_verification = (any(title in text for title in (
            "введите свой номер мобильного телефона", "enter your mobile phone number",
        )) and any(channel in text for channel in ("sms", "whatsapp")))
        if "подтвердите, что" in text and "человек" in text or phone_verification:
            focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
            challenge = re.search(rf"\bu(\d+)\s+{re.escape(self.package_name)}/"
                                  r"com\.instagram\.challenge\.activity\.ChallengeActivity\b", focus)
            if challenge:
                if int(challenge[1]) != self.android_user_id:
                    raise InstagramAccountMissing("Проверка открыта в другой копии Instagram")
                raise InstagramSecurityChallenge(
                    "Instagram требует номер телефона и подтверждение кодом из SMS или WhatsApp."
                    if phone_verification else None
                )
        # Login approval is a known authentication screen, not an account
        # profile. Expose its exact isolated copy for manual takeover while
        # preserving the unverified session state.
        approval = any(label in text for label in (
            "проверьте уведомления на другом устройстве",
            "попытка входа отклонена на другом устройстве",
        ))
        if approval:
            focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
            modal = re.search(rf"\bu(\d+)\s+{re.escape(self.package_name)}/"
                              r"com\.instagram\.modal\.ModalActivity\b", focus)
            if modal:
                if int(modal[1]) != self.android_user_id:
                    raise InstagramAccountMissing("Подтверждение входа открыто в другой копии Instagram")
                raise InstagramSecurityChallenge(
                    "Instagram ожидает подтверждение входа или сообщил об отказе. "
                    "Открыта назначенная копия для ручной проверки; вход в аккаунт не подтверждён."
                )
        return current

    async def _allow_reel_permissions(self, current: PhoneScreen) -> PhoneScreen:
        """Handle only observed camera/microphone prompts for this publishing copy."""
        for _ in range(3):
            text = re.sub(r"\s+", " ", current.text).casefold()
            if "instagram" not in text or not any(label in text for label in (
                    "снимать фото и видео", "записывать аудио",
                    "take pictures and record video", "record audio")):
                return current
            focus = await self.vmos.phone_command(
                self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
            match = re.search(r"\bu(\d+)\s+(com\.(?:google\.)?android\.permissioncontroller)/", focus)
            if not match or int(match[1]) != self.android_user_id:
                raise VMOSCloudError("Запрос разрешения открыт в другой копии телефона")
            allow = next((line for label in ("ПРИ ИСПОЛЬЗОВАНИИ ПРИЛОЖЕНИЯ", "While using the app")
                          if (line := current.find(label, min_y=900, max_y=2250))), None)
            if allow is None:
                raise VMOSCloudError("Android не показал разрешение камеры или микрофона Instagram")
            await self._tap(*allow.center)
            current = await read_screen(self.vmos, self.pad_code)
        raise VMOSCloudError("Android не завершил запросы разрешений Instagram")

    async def _publish_checkpoint(self, phase: str, **evidence) -> None:
        self.phone_review_proof.update(evidence, publish_phase=phase)
        if self.on_publish_progress is not None:
            await self.on_publish_progress(phase, dict(self.phone_review_proof))

    async def _native_caption_matches(self, caption: str) -> bool | None:
        if not callable(getattr(self.vmos, "phone_command", None)):
            return None
        from app.services.vmos_native_identity import read_native_profile_nodes
        try:
            nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
        except VMOSCloudError:
            return None
        canonical = lambda text: re.sub(r"\s+", " ", text or "").strip()
        # Some Instagram builds expose the caption as an accessible View,
        # while the actual EditText is absent from the hierarchy.
        if any(canonical(n.get("text")) == canonical(caption) for n in nodes):
            return True
        fields = [n for n in nodes if n.get("class") == "android.widget.EditText"]
        if not fields:
            return None
        return any(canonical(n.get("text")) == canonical(caption) for n in fields)

    async def _wait_screen(self, ready: Callable[[PhoneScreen], bool], attempts: int = 4) -> PhoneScreen:
        """Allow Instagram transitions to finish before declaring an unknown screen."""
        current = await self._screen()
        for _ in range(attempts - 1):
            if ready(current):
                return current
            await asyncio.sleep(1)
            current = await self._screen()
        return current

    async def _tap(self, x: int, y: int) -> None:
        await self.vmos.phone_tap(self.pad_code, x, y)
        await asyncio.sleep(1)

    async def _back(self) -> None:
        await self.vmos.phone_command(self.pad_code, "input keyevent 4")
        await asyncio.sleep(1)

    @staticmethod
    def _blue_check_visible(current: PhoneScreen) -> bool:
        if not current.image:
            return False
        with Image.open(BytesIO(current.image)) as source:
            if source.size != (1080, 2400):
                return False
            pixels = source.convert("RGB").crop((920, 90, 1020, 170))
            blue = sum(1 for red, green, value in pixels.getdata()
                       if value > 140 and value > red * 1.25
                       and value > green * 1.05)
        return blue >= 100

    @staticmethod
    def _blue_button_visible(current: PhoneScreen, box: tuple[int, int, int, int]) -> bool:
        if not current.image:
            return False
        with Image.open(BytesIO(current.image)) as source:
            if source.size != (1080, 2400):
                return False
            pixels = source.convert("RGB").crop(box)
            blue = sum(1 for red, green, value in pixels.getdata()
                       if value > 130 and value > red * 1.2
                       and value > green * 1.05)
        return blue >= 1500

    async def _nodes(self, needle: str) -> list[dict[str, str]]:
        if not needle or "'" in needle or "\n" in needle:
            raise ValueError("Недопустимый текст элемента")
        xml = await self.vmos.phone_command(
            self.pad_code,
            "uiautomator dump /sdcard/window.xml >/dev/null; "
            "sed 's/></>\\n</g' /sdcard/window.xml | "
            f"grep -m 3 -F '{needle}'",
        )
        return [attrs for line in xml.split("<node ")[1:]
                if (attrs := dict(_XML_ATTR.findall(line.split("/>", 1)[0])))
                and attrs.get("package") == self.package_name]

    @staticmethod
    def _text_input(nodes: list[dict[str, str]]) -> dict[str, str] | None:
        """Pick the inner input when Instagram exposes a nested field container."""
        edits = [node for node in nodes if node.get("class") == "android.widget.EditText"]
        if not edits:
            return None
        if len(edits) == 1:
            return edits[0]
        bounds = []
        for node in edits:
            match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
            if match is None:
                raise VMOSCloudError("Не удалось определить поле ввода Instagram")
            bounds.append(tuple(map(int, match.groups())))
        inner = [index for index, box in enumerate(bounds)
                 if all(index == other or
                        (container[0] <= box[0] and container[1] <= box[1]
                         and container[2] >= box[2] and container[3] >= box[3]
                         and container != box)
                        for other, container in enumerate(bounds))]
        if len(inner) != 1:
            raise VMOSCloudError("Instagram показал несколько текстовых полей")
        return edits[inner[0]]

    async def _app_focused(self, focus: str, foreground_packages: set[str]) -> bool:
        focused = re.search(r"\bu(\d+)\s+([A-Za-z0-9_.]+)/", focus)
        if focused:
            return int(focused[1]) == self.android_user_id and focused[2] in foreground_packages
        # Instagram popups can own an anonymous Window{... u10 .}. Only that
        # exact bound user may fall back to its resumed Instagram activity.
        if not re.search(rf"^\s*mCurrentFocus=Window\{{[^\n{{}}]*\bu{self.android_user_id}\s+\.\s*\}}\s*$",
                         focus, re.M):
            return False
        resumed = await self.vmos.phone_command(
            self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
        return bool(re.search(rf"\btopResumedActivity=ActivityRecord\{{[^\n{{}}]*\bu{self.android_user_id}\s+"
                              + re.escape(self.package_name) + r"/[A-Za-z0-9_.$]+(?:\s|\})", resumed))

    async def _open_app(self) -> None:
        foreground_packages = {self.package_name}
        if getattr(self, "allow_permission_overlay", False) or self.expected_video_sha256:
            foreground_packages.update({"com.android.permissioncontroller", "com.google.android.permissioncontroller"})
        installed = await self.vmos.phone_command(
            self.pad_code,
            f"pm list packages --user {self.android_user_id} {self.package_name}",
        )
        if f"package:{self.package_name}" not in installed.splitlines():
            raise VMOSCloudError("Instagram не установлен в привязанной копии телефона")
        focus = await self.vmos.phone_command(
            self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus",
        )
        if await self._app_focused(focus, foreground_packages):
            return
        # A stopped secondary Android user cannot resolve launcher activities.
        # Activate the bound user before resolving, as the shared opener does.
        await activate_profile_user(self.vmos, self.pad_code, self.android_user_id)
        resolved = await self.vmos.phone_command(
            self.pad_code,
            f"cmd package resolve-activity --user {self.android_user_id} --brief "
            "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
            f"-p {self.package_name}",
        )
        component = next((line.strip() for line in resolved.splitlines()
                          if self.component_pattern.fullmatch(line.strip())), None)
        if component is None:
            raise VMOSCloudError("Не удалось открыть Instagram на телефоне")
        await self.vmos.phone_command(
            self.pad_code,
            f"am start -W --user {self.android_user_id} -n {component}",
        )
        for opening_attempt in range(5):
            focus = await self.vmos.phone_command(
                self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus",
            )
            if await self._app_focused(focus, foreground_packages):
                return
            if opening_attempt == 0 and await dismiss_notification_permission(
                    self.vmos, self.pad_code, android_user_id=self.android_user_id, app_name="Instagram"):
                focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
                if await self._app_focused(focus, foreground_packages):
                    return
            await asyncio.sleep(1)
        raise VMOSCloudError("Instagram не открылся на телефоне")

    @staticmethod
    def _profile_handle(current: PhoneScreen) -> str | None:
        # The owner profile header is at the top. A handle in a feed caption,
        # comment, search result or account switcher is not identity proof.
        candidates = []
        for line in current.lines:
            if not (80 <= line.center[1] <= 230 and 150 <= line.left <= 760
                    and line.text.strip()):
                continue
            token = line.text.strip().lstrip("@").split()[0]
            # OCR sometimes joins the account-switch chevron to the handle as
            # a trailing hyphen. Hyphens are not valid Instagram username
            # characters, so trimming only this suffix preserves exact checks.
            candidate = token.rstrip("-–—")
            if _HANDLE.fullmatch(candidate):
                candidates.append(candidate)
        return candidates[0] if candidates else None

    @staticmethod
    def _owner_profile(current: PhoneScreen) -> bool:
        return bool(
            current.find("Редактировать про", min_y=650, max_y=1400)
            or current.find("ктировать про", min_y=650, max_y=1400)
            or current.find("Edit profile", min_y=650, max_y=1400)
            or current.find("Modifier le profil", min_y=650, max_y=1400)
            or current.find("Profil bearbeiten", min_y=650, max_y=1400)
        )

    async def _native_profile_handle(self) -> str:
        nodes = await self._nodes("action_bar_title")
        handles = set()
        for node in nodes:
            if node.get("resource-id") != self.package_name + ":id/action_bar_title":
                continue
            if node.get("class") == "android.widget.EditText" or node.get("enabled") == "false":
                continue
            bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
            value = node.get("text", "").strip()
            if bounds is None:
                continue
            left, top, right, bottom = map(int, bounds.groups())
            if 60 <= top < bottom <= 250 and right <= 850 and _HANDLE.fullmatch(value):
                handles.add(value.casefold())
        if len(handles) != 1:
            raise VMOSCloudError("Не удалось прочитать полный логин Instagram")
        return handles.pop()

    async def _require_owner_profile(self, current: PhoneScreen) -> None:
        """A failed OCR read is not evidence that the logged-in account changed."""
        if self._owner_profile(current) and (self._profile_handle(current) or '').casefold()==self.handle.casefold():
            return
        if callable(getattr(self.vmos,'phone_command',None)):
            from app.services.vmos_native_identity import read_native_profile_nodes
            nodes=await read_native_profile_nodes(self.vmos,self.pad_code,self.package_name)
            usable=[n for n in nodes if n.get('package')==self.package_name
                and n.get('enabled','true')!='false' and n.get('class')!='android.widget.EditText']
            own_labels={'редактировать профиль','edit profile','modifier le profil','profil bearbeiten'}
            owner_ids={'button_container','profile_header_edit_profile_button','profile_header_edit_profile_button_text',
                'row_profile_header_button_edit','edit_profile_button','profile_edit_button'}
            owner=any(n.get('resource-id','').rsplit('/',1)[-1] in owner_ids
                and any(n.get(key,'').strip().casefold() in own_labels for key in ('text','content-desc')) for n in usable)
            handles={n.get('text','').strip().casefold() for n in usable
                if n.get('resource-id')==self.package_name+':id/action_bar_title'
                and _HANDLE.fullmatch(n.get('text','').strip())}
            if owner and len(handles)==1:
                if self.handle.casefold() in handles:return
                raise InstagramAccountMissing('В привязанной копии Instagram открыт другой аккаунт')
        raise VMOSCloudError('Не удалось надёжно прочитать Instagram-профиль. Проверка входа не завершена')

    async def _dismiss_meta_ready_notice(self, current: PhoneScreen) -> PhoneScreen:
        # A completed Meta-account introduction can cover the whole tab bar.
        # This exact informational notice is not a verification challenge.
        titles = ("Ваш Аккаунт Meta", "Ваш Аккаунт Мета")
        known = (any(current.find(title, min_y=500, max_y=1250) for title in titles)
                 and current.find("готов", min_y=650, max_y=1250)
                 and current.find("В этом аккаунте только ваш профиль Instagram", min_y=1400))
        if not known:
            return current
        await self._back()
        dismissed = await self._screen()
        if any(dismissed.find(title, min_y=500, max_y=1250) for title in titles):
            raise VMOSCloudError("Instagram не закрыл информационное окно Meta")
        return dismissed

    async def _dismiss_create_menu(self, current: PhoneScreen) -> PhoneScreen:
        """Close the observed empty creation chooser, never a draft/composer."""
        choices = (("Создать", {"Видео Reels", "Публикация", "История"}),
                   ("Create", {"Reel", "Post", "Story"}))
        if not any(current.find(title, min_y=600, max_y=1300)
                   and all(current.find(label, min_y=900) for label in labels)
                   for title, labels in choices):
            return current
        if not callable(getattr(self.vmos, "phone_command", None)):
            return current
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
        visible = [n for n in nodes if n.get("enabled", "true") == "true"
                   and n.get("package") == self.package_name]
        ids = {n.get("resource-id") for n in visible}
        titles = {n.get("text", "").strip() for n in visible
                  if n.get("resource-id") == self.package_name+":id/title_text_view"}
        labels = {n.get("text", "").strip() for n in visible
                  if n.get("resource-id") == self.package_name+":id/label"}
        if (self.package_name+":id/bottom_sheet_container" not in ids
                or not any(title in titles and expected <= labels for title, expected in choices)):
            return current
        focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
        if not await self._app_focused(focus, {self.package_name}):
            raise InstagramAccountMissing("Меню Instagram открыто не в назначенной копии")
        await self._back()
        result = await self._screen()
        if any(result.find(title, min_y=600, max_y=1300)
               and all(result.find(label, min_y=900) for label in expected)
               for title, expected in choices):
            raise VMOSCloudError("Instagram не закрыл меню создания перед проверкой профиля")
        return result

    async def _recover_busy_native_profile(self) -> None:
        """Leave an animated hierarchy through a bound profile link; do not verify by URL."""
        import shlex

        if not _HANDLE.fullmatch(self.handle) or type(self.android_user_id) is not int or self.android_user_id < 0:
            raise VMOSCloudError("Не удалось определить нужную копию Instagram")
        if any(self.phone_review_proof.get(key) for key in
               ("submit_intent", "publish_tap_acknowledged", "submit_completed")):
            raise InstagramPublishUncertain("Отправка уже началась. Требуется сверка результата")
        # _screen preserves observed security challenges. The exact Android
        # user/package must still own the foreground before this navigation.
        current = await self._screen()
        # A non-English Reels header may be unreadable over a playing video.
        # Only navigation may use the selected footer alone; submission
        # confirmation still requires the normal header by default.
        if not _for_you_reels_feed(current, require_header=False):
            raise VMOSCloudError("Не удалось подтвердить обычную ленту Instagram. Текущий экран сохранён")
        focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
        if not await self._app_focused(focus, {self.package_name}):
            raise InstagramAccountMissing("Instagram открыт не в назначенной копии")
        if not re.search(rf"\bu{self.android_user_id}\s+{re.escape(self.package_name)}/"
                         r"(?:\.activity\.MainTabActivity|com\.instagram\.android\.activity\.MainTabActivity)(?:\s|\})", focus):
            raise VMOSCloudError("Instagram не показал обычную ленту. Текущий экран сохранён")
        uri = "instagram://user?username=" + self.handle
        result = await self.vmos.phone_command(self.pad_code,
            f"am start -W --user {self.android_user_id} -a android.intent.action.VIEW "
            f"-d {shlex.quote(uri)} -p {self.package_name}")
        if re.search(r"(?:^|\n)Error(?: type\b|:)", result):
            raise VMOSCloudError("Instagram не открыл профиль для повторной проверки")
        await asyncio.sleep(1)
        # This is navigation only. The caller must rerun verify_account and
        # require the expected username together with owner-only controls.

    async def verify_account(self) -> None:
        await self._open_app()
        current = await self._dismiss_meta_ready_notice(await self._dismiss_create_menu(await self._screen()))
        editor_titles = ("Редактировать профиль", "Edit profile", "Modifier le profil")
        if any(current.find(title, max_y=300) for title in editor_titles):
            focus = await self.vmos.phone_command(
                self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus",
            )
            if not await self._app_focused(focus, {self.package_name}):
                raise InstagramAccountMissing("Редактор Instagram открыт не в назначенной копии")
            # The editor has settings where the owner-avatar footer would be.
            # Leave it before any footer navigation; a failed Back must stop.
            await self._back()
            current = await self._dismiss_meta_ready_notice(await self._screen())
            if any(current.find(title, max_y=300) for title in editor_titles):
                raise VMOSCloudError("Instagram не закрыл редактор профиля")
        if (any(current.find(label, max_y=250) for label in ("Публикации", "Posts", "Publications"))
                and callable(getattr(self.vmos, "phone_command", None))):
            # A media deep link has no bottom profile tab. Tapping the usual
            # avatar coordinates there just hits the video. Return through
            # the observed native Back control before selecting the profile.
            from app.services.vmos_native_identity import read_native_profile_nodes
            nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
            authors = {n.get("text", "").strip().casefold() for n in nodes
                       if n.get("resource-id") == self.package_name + ":id/row_feed_photo_profile_name"}
            back = any(n.get("resource-id") == self.package_name + ":id/action_bar_button_back"
                       and n.get("enabled") == "true" for n in nodes)
            # A viewed creator is not the logged-in account. Back is only
            # navigation; identity is still proved on the owner profile below.
            if back and authors:
                await self._back()
                current = await self._dismiss_meta_ready_notice(await self._screen())
        async def restore_profile_header(current):
            if self._owner_profile(current) or not callable(getattr(self.vmos, "phone_command", None)):
                return current
            actual = self._profile_handle(current)
            if (actual or "").casefold() != self.handle.casefold():
                try:
                    # The visible username can be ellipsized above a remembered
                    # grid scroll. Native text supplies the complete header,
                    # solely to restore it; owner controls must still follow.
                    actual = await self._native_profile_handle()
                except VMOSCloudError as exc:
                    if str(exc) != "Не удалось прочитать полный логин Instagram":
                        raise
                    actual = None
            if (actual or "").casefold() == self.handle.casefold():
                # Remembered grid scroll hides Edit profile. The expected
                # header permits navigation only; ownership checks still follow.
                for _ in range(2):
                    await self.vmos.phone_command(self.pad_code, "input swipe 540 550 540 1900 400")
                    current = await self._dismiss_meta_ready_notice(await self._screen())
                    if self._owner_profile(current):
                        break
            return current
        current = await restore_profile_header(current)
        for _ in range(4):
            if self._owner_profile(current):
                break
            await asyncio.sleep(1)
            current = await self._dismiss_meta_ready_notice(await self._screen())
        if not self._owner_profile(current):
            # Bottom-right owner-avatar tab, never a feed avatar. The profile
            # header and Edit profile control are required after this tap.
            await self._tap(970, 2200)
            current = await self._dismiss_meta_ready_notice(await self._screen())
            current = await restore_profile_header(current)
            for _ in range(4):
                if self._owner_profile(current):
                    break
                await asyncio.sleep(1)
                current = await self._dismiss_meta_ready_notice(await self._screen())
        if not self._owner_profile(current):
            raise VMOSCloudError("Instagram не показал собственный профиль")
        actual = self._profile_handle(current)
        if actual and actual.casefold() == self.handle.casefold():
            return
        if callable(getattr(self.vmos, "phone_command", None)):
            actual = await self._native_profile_handle()
            if actual == self.handle.casefold():
                return
            if self.android_user_id > 0:
                raise InstagramAccountMissing("В привязанной копии Instagram открыт другой аккаунт")
        if not actual:
            raise VMOSCloudError("Не удалось прочитать имя Instagram-профиля")
        # Instagram's account switcher is opened from the verified profile
        # header. Select only an exact row, then verify the resulting header.
        title = next((line for line in current.lines
                      if line.text.strip().lstrip("@").casefold().startswith(actual.casefold())
                      and line.center[1] <= 230), None)
        if title is None:
            raise InstagramAccountMissing("Нужный Instagram-аккаунт не открыт на телефоне")
        await self._tap(*title.center)
        switcher = await self._screen()
        target = next((line for line in switcher.lines
                       if line.text.strip().lstrip("@").casefold() == self.handle.casefold()
                       and 250 <= line.center[1] <= 2000), None)
        if target is None:
            raise InstagramAccountMissing("Нужный Instagram-аккаунт не найден в переключателе")
        await self._tap(*target.center)
        selected = await self._screen()
        if not self._owner_profile(selected) or (self._profile_handle(selected) or "").casefold() != self.handle.casefold():
            raise InstagramAccountMissing("Instagram не подтвердил переключение аккаунта")

    async def open_editor(self) -> PhoneScreen:
        current = await self._screen()
        for _ in range(2):
            if not any(current.find(label, max_y=300) for label in
                       ("Биография", "Bio", "Biographie", "Имя", "Name", "Nom",
                        "Имя пользователя", "Username", "Nom d'utilisateur")):
                break
            await self._back()
            current = await self._screen()
        if any(current.find(label, max_y=300) for label in
               ("Редактировать профиль", "Edit profile", "Modifier le profil")):
            if any(SequenceMatcher(None, line.text.strip().casefold(),
                                   self.handle.casefold()).ratio() >= 0.88
                   for line in current.lines if 800 <= line.center[1] <= 1050):
                return current
        await self.verify_account()
        current = await self._screen()
        edit = next((line for label in ("Редактировать про", "ктировать про", "Edit profile", "Modifier le profil")
                     if (line := current.find(label, min_y=650, max_y=1400))), None)
        if edit is None:
            raise VMOSCloudError("Instagram не показал редактирование профиля")
        await self._tap(*edit.center)
        editor = await self._screen()
        if not any(editor.find(label, max_y=300) for label in
                   ("Редактировать профиль", "Edit profile", "Modifier le profil")):
            raise VMOSCloudError("Instagram не открыл редактор профиля")
        # The editor must show the account being edited, not only its title.
        if not any(SequenceMatcher(None, line.text.strip().casefold(),
                                  self.handle.casefold()).ratio() >= 0.88
                   for line in editor.lines if 800 <= line.center[1] <= 1050):
            raise InstagramAccountMissing("Редактор Instagram открыл другой аккаунт")
        return editor

    async def _confirm_nickname_change(self, current: PhoneScreen, value: str) -> PhoneScreen:
        if not current.find("Вы уверены, что хотите", min_y=500, max_y=1500):
            return current
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
        canonical = lambda text: re.sub(r"\s+", " ", text or "").strip()
        headline = next((n for n in nodes if n.get("resource-id") ==
                         self.package_name+":id/igds_alert_dialog_headline"), None)
        expected = f"Вы уверены, что хотите изменить свое имя на {value}?"
        if not headline or canonical(headline.get("text")) != canonical(expected):
            raise VMOSCloudError("Instagram показал подтверждение другого имени")
        button = next((n for n in nodes if n.get("resource-id") ==
                       self.package_name+":id/igds_alert_dialog_primary_button"
                       and n.get("text") == "Изменить имя"
                       and n.get("enabled") == "true" and n.get("clickable") == "true"), None)
        if button is None:
            raise VMOSCloudError("Instagram не показал подтверждение смены имени")
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", button.get("bounds", ""))
        if bounds is None:
            raise VMOSCloudError("Instagram не подтвердил расположение кнопки смены имени")
        left, top, right, bottom = map(int, bounds.groups())
        if not (0 <= left < right <= 1080 and 500 <= top < bottom <= 2200):
            raise VMOSCloudError("Instagram показал неверное расположение кнопки смены имени")
        # Accessibility bounds use native coordinates; avoid rescaling them
        # through the vendor's normalized screenshot coordinate system.
        await self.vmos.phone_command(self.pad_code, f"input tap {(left+right)//2} {(top+bottom)//2}")
        await asyncio.sleep(1)
        return await self._screen()

    async def _confirm_username_notice(self, current: PhoneScreen) -> PhoneScreen:
        """Dismiss only the known Threads notice in the bound username flow."""
        if not callable(getattr(self.vmos, "phone_command", None)):
            return current
        visible = re.sub(r"\s+", " ", current.text.casefold())
        if "threads" not in visible and "изменение имени пользователя" not in visible:
            return current
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
        canonical = lambda text: re.sub(r"\s+", " ", text or "").strip()
        expected = "Изменение имени пользователя может повлиять на работу некоторых функций"
        headlines = [n for n in nodes if n.get("resource-id") ==
                     self.package_name + ":id/igds_alert_dialog_headline"]
        if not any(canonical(n.get("text")) == expected for n in headlines):
            return current
        descriptions = [n for n in nodes if n.get("resource-id") ==
                        self.package_name + ":id/igds_alert_dialog_subtext"]
        buttons = [n for n in nodes if n.get("resource-id") ==
                   self.package_name + ":id/igds_alert_dialog_primary_button"
                   and n.get("class") == "android.widget.Button"
                   and canonical(n.get("text")) in {"ОК", "OK"}
                   and n.get("enabled") == "true" and n.get("clickable") == "true"]
        if (len(headlines) != 1 or len(descriptions) != 1 or len(buttons) != 1
                or not all(word in descriptions[0].get("text", "") for word in ("Threads", "Instagram"))):
            raise VMOSCloudError("Instagram показал неоднозначное уведомление о смене логина")
        focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
        if not re.search(rf"\bu{self.android_user_id}\s+{re.escape(self.package_name)}/", focus):
            raise InstagramAccountMissing("Уведомление Instagram открыто в другой копии")
        box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", buttons[0].get("bounds", ""))
        if box is None:
            raise VMOSCloudError("Instagram не подтвердил кнопку уведомления о смене логина")
        left, top, right, bottom = map(int, box.groups())
        if not (0 <= left < right <= 1080 and 500 <= top < bottom <= 2200):
            raise VMOSCloudError("Instagram показал неверную кнопку уведомления о смене логина")
        await self.vmos.phone_command(self.pad_code, f"input tap {(left+right)//2} {(top+bottom)//2}")
        await asyncio.sleep(1)
        return await self._screen()

    async def _verify_saved_text(self, editor: PhoneScreen, labels: tuple[str, ...], value: str) -> bool:
        # A long saved bio can be truncated or split into several OCR lines.
        # Reopen that exact field and read its full native value without typing
        # or saving again; an untouched Back returns to the editor.
        if not callable(getattr(self.vmos, "phone_command", None)):
            return False
        row = next((line for line in editor.lines
                    if line.text.strip().casefold() in {label.casefold() for label in labels}
                    and 550 <= line.center[1] <= 1450), None)
        if row is None:
            return False
        await self._tap(350, row.center[1]+50)
        opened = await self._screen()
        if not any(opened.find(label, max_y=350) for label in labels):
            raise VMOSCloudError("Instagram не открыл сохранённое поле для проверки")
        edit = self._text_input(await self._nodes("android.widget.EditText"))
        exact = bool(edit and unescape(edit.get("text", "")) == value)
        await self._back()
        returned = await self._screen()
        # The first Back can dismiss the keyboard while keeping the field
        # open. Leave that same known form once more without saving again.
        if any(returned.find(label, max_y=350) for label in labels):
            await self._back()
            returned = await self._screen()
        if not any(returned.find(title, max_y=300) for title in
                   ("Редактировать профиль", "Edit profile", "Modifier le profil")):
            raise VMOSCloudError("Instagram не вернулся в редактор после проверки поля")
        return exact

    async def _edit_text(self, field: str, value: str) -> None:
        labels = {
            "nickname": ("Имя", "Name", "Nom"),
            "username": ("Имя пользователя", "Username", "Nom d'utilisateur"),
            "bio": ("Биография", "Bio", "Biographie"),
        }[field]
        editor = await self.open_editor()
        row = None
        for attempt in range(5):
            row = next((line for line in editor.lines
                        if line.text.strip().casefold() in {label.casefold() for label in labels}
                        and 550 <= line.center[1] <= 1450), None)
            if row is not None:
                break
            if attempt < 4:
                await asyncio.sleep(1)
                editor = await self._screen()
        if row is None:
            raise VMOSCloudError(f"Instagram не показал поле {field}")
        if any(line.text.strip() == value and row.top <= line.center[1] <= row.bottom+120
               for line in editor.lines):
            return
        await self._tap(350, row.center[1] + 50)
        form = await self._screen()
        if field == "username":
            form = await self._confirm_username_notice(form)
        if not any(form.find(label, max_y=350) for label in labels):
            raise VMOSCloudError(f"Instagram не открыл поле {field}")
        edit = self._text_input(await self._nodes("android.widget.EditText"))
        if edit:
            bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", edit.get("bounds", ""))
            if bounds is None:
                raise VMOSCloudError("Не удалось определить поле Instagram")
            x1, y1, x2, y2 = map(int, bounds.groups())
            await self._tap((x1 + x2) // 2, (y1 + y2) // 2)
        else:
            # On the tested Instagram build the accessibility tree can be
            # empty. The field's OCR title and current value above locate it.
            if not any(form.find(label, min_y=280, max_y=370) for label in labels):
                raise VMOSCloudError("Instagram не подтвердил поле ввода")
            await self._tap(300, 390)
        await self.vmos.phone_command(self.pad_code, "input keycombination 113 29")
        await self.vmos.phone_input_text(self.pad_code, value)
        await asyncio.sleep(1)
        edit = self._text_input(await self._nodes("android.widget.EditText"))
        filled = await self._screen()
        entered = bool(edit and unescape(edit.get("text", "")) == value)
        if not edit:
            entered = bool(filled.find(value, min_y=340, max_y=900))
        if not entered:
            raise VMOSCloudError("Instagram не подтвердил введённый текст")
        if field == "username":
            # The pale checkmark also looks blue, but Instagram can disable it
            # while validating the handle. Never treat colour as readiness.
            for attempt in range(3):
                actions = await self._nodes("action_bar_button_action")
                native_save = next((node for node in actions if node.get("resource-id") ==
                                    self.package_name+":id/action_bar_button_action"
                                    and node.get("class") == "android.widget.Button"), None)
                if native_save is None or native_save.get("enabled") == "true":
                    break
                if attempt == 2:
                    raise VMOSCloudError("Instagram не активировал кнопку сохранения логина")
                await asyncio.sleep(1)
        save = next((line for label in ("Готово", "Сохранить", "Done", "Save", "Terminé", "Enregistrer")
                     if (line := filled.find(label, max_y=350))), None)
        if save is None:
            # Current Instagram uses an unlabeled blue checkmark. Only use
            # its fixed location after the exact field title and EditText
            # value above have both been confirmed.
            if not self._blue_check_visible(filled):
                raise VMOSCloudError("Instagram не показал кнопку сохранения")
            await self._tap(970, 130)
        else:
            await self._tap(*save.center)
        after = await self._screen()
        if field == "nickname":
            after = await self._confirm_nickname_change(after, value)
        if field == "username" and any(after.find(text) for text in
                                       ("уже используется", "not available", "already taken")):
            raise VMOSCloudError("Этот логин Instagram недоступен")
        # A successful save returns to the profile editor, with the exact new
        # value rendered in the corresponding row. Never trust the tap alone.
        username_notice_handled = False
        for _ in range(5):
            if field == "username" and not username_notice_handled:
                checked = await self._confirm_username_notice(after)
                username_notice_handled = checked is not after
                after = checked
            if any(after.find(title, max_y=300) for title in
                   ("Редактировать профиль", "Edit profile", "Modifier le profil")):
                if any(line.text.strip() == value for line in after.lines):
                    return
                if await self._verify_saved_text(after, labels, value):
                    return
                raise VMOSCloudError("Сохранённое поле Instagram не совпало с заданным текстом")
            await asyncio.sleep(1)
            after = await self._screen()
        raise VMOSCloudError("Instagram не подтвердил сохранение поля профиля")

    async def update_text(self, *, nickname: str | None = None,
                          bio: str | None = None, username: str | None = None) -> list[str]:
        applied: list[str] = []
        # Username last: the exact handle guard can verify each prior field.
        for field, value in (("nickname", nickname), ("bio", bio), ("username", username)):
            if value is None:
                continue
            await self._edit_text(field, value)
            applied.append(field)
            if field == "username":
                self.handle = value
        return applied

    async def _latest_video_is_expected(self, filename: str) -> None:
        if not (self.expected_video_size and self.expected_video_sha256):
            raise ValueError("Нет контрольной суммы видео")
        if not await self.vmos.phone_video_matches(
            self.pad_code, filename, self.expected_video_size,
            self.expected_video_sha256,
        ):
            raise VMOSCloudError("Видео на телефоне не совпало с исходным файлом")
        if self.android_user_id > 0:
            from app.services.vmos_video import prepare_clone_video
            await prepare_clone_video(
                self.vmos, self.pad_code, filename,
                android_user_id=self.android_user_id,
                package_name=self.package_name,
                expected_sha256=self.expected_video_sha256,
            )
        # Instagram's Videos album sorts the newest MediaStore item first.
        # Requiring that very row prevents a stale gallery thumbnail from
        # silently selecting an older upload with the same appearance.
        rows = await self.vmos.phone_command(
            self.pad_code,
            "content query "
            + (f"--user {self.android_user_id} " if self.android_user_id > 0 else "")
            + "--uri content://media/external/video/media "
            "--projection _id:_display_name:_size --sort '_id DESC' | head -n 1",
        )
        if media_provider_unavailable(rows):
            # Some VMOS phones return DeadObjectException for an unbounded
            # MediaStore query. The file was already checked by size and SHA;
            # require it to be the newest physical video before selecting the
            # first Instagram gallery tile.
            media_root = f"/data/media/{self.android_user_id}" if self.android_user_id > 0 else "/sdcard"
            newest = await self.vmos.phone_command(
                self.pad_code,
                f"ls -t {media_root}/DCIM/*.mp4 {media_root}/Movies/*.mp4 "
                "2>/dev/null | head -n 1",
            )
            if newest.strip() == f"{media_root}/DCIM/{filename}":
                return
        expected = f"_display_name={filename}, _size={self.expected_video_size}"
        if expected not in rows:
            raise VMOSCloudError("Новый ролик не первый в галерее Instagram")

    async def _select_video_album(self, gallery: PhoneScreen) -> PhoneScreen:
        if gallery.find("Видео", min_y=300, max_y=480):
            return gallery
        recent = gallery.find("Недавние", min_y=300, max_y=480)
        if recent is None or not gallery.find("Новое видео Reels", max_y=220):
            raise VMOSCloudError("Instagram не показал фильтр галереи")
        await self._tap(*recent.center)
        if callable(getattr(self.vmos, "phone_command", None)):
            from app.services.vmos_native_identity import read_native_profile_nodes

            async def nodes():
                return [n for n in await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
                        if n.get("package") == self.package_name and n.get("enabled", "true") == "true"]

            async def tap_one(targets):
                if len(targets) != 1:
                    raise VMOSCloudError("Instagram не показал однозначный выбор альбома видео")
                box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", targets[0].get("bounds", ""))
                if not box:
                    raise VMOSCloudError("Instagram не подтвердил расположение альбома видео")
                left, top, right, bottom = map(int, box.groups())
                if not (0 <= left < right <= 1080 and 300 <= top < bottom <= 1800):
                    raise VMOSCloudError("Instagram показал неверное расположение альбома видео")
                await self.vmos.phone_command(self.pad_code, f"input tap {(left+right)//2} {(top+bottom)//2}")
                await asyncio.sleep(1)

            menu = await nodes()
            items = [n for n in menu if n.get("resource-id") == self.package_name + ":id/context_menu_item"]
            videos = [n for n in items if n.get("content-desc", "").casefold() in {"видео", "videos"}]
            if videos:
                await tap_one(videos)
            else:
                # New Instagram builds expose Videos inside All albums,
                # rather than as a row of the first dropdown.
                await tap_one([n for n in items if n.get("content-desc", "").casefold() in {"все альбомы", "all albums"}])
                albums = await nodes()
                if not any(n.get("resource-id") == self.package_name + ":id/title_text_view"
                           and n.get("text", "").casefold() in {"выбор альбома", "select album", "choose album"} for n in albums):
                    raise VMOSCloudError("Instagram не показал выбор альбома")
                categories = []
                for node in albums:
                    box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
                    if (node.get("resource-id") == "ig_text" and node.get("text", "").casefold() in {"видео", "videos"}
                            and box and 450 <= int(box[2]) < int(box[4]) <= 620):
                        categories.append(node)
                await tap_one(categories)
        else:
            menu = await self._wait_screen(lambda current: bool(current.find("Фото", min_y=500, max_y=1200)
                and current.find("Видео", min_y=500, max_y=1500)))
            videos = menu.find("Видео", min_y=500, max_y=1500)
            if videos is None or not menu.find("Фото", min_y=500, max_y=1200):
                raise VMOSCloudError("Instagram не показал альбомы")
            await self._tap(*videos.center)
        gallery = await self._wait_screen(lambda current: bool(current.find("Новое видео Reels", max_y=220)
            and current.find("Видео", min_y=300, max_y=480)))
        if not (gallery.find("Новое видео Reels", max_y=220) and gallery.find("Видео", min_y=300, max_y=480)):
            raise VMOSCloudError("Instagram не переключил галерею на видео")
        return gallery

    async def _dismiss_reel_download_notice(self, current: PhoneScreen) -> PhoneScreen:
        if not current.find("Теперь другие пользователи", min_y=1300):
            return current
        if callable(getattr(self.vmos, "phone_command", None)):
            from app.services.vmos_native_identity import read_native_profile_nodes
            nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
            title_id = self.package_name + ":id/clips_download_privacy_nux_title"
            button_id = self.package_name + ":id/clips_download_privacy_nux_button"
            titles = [n for n in nodes if n.get("resource-id") == title_id
                      and "могут скачивать ваши видео" in re.sub(r"\s+", " ", n.get("text", "")).casefold()]
            buttons = [n for n in nodes if n.get("resource-id") == button_id and n.get("enabled") == "true"
                       and any(n.get(k, "").casefold() == "продолжить" for k in ("text", "content-desc"))]
            if len(titles) != 1 or len(buttons) != 1:
                raise VMOSCloudError("Instagram не подтвердил уведомление о скачивании Reels")
            box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", buttons[0].get("bounds", ""))
            if not box:
                raise VMOSCloudError("Instagram не подтвердил кнопку уведомления Reels")
            left, top, right, bottom = map(int, box.groups())
            if not (0 <= left < right <= 1080 and 1700 <= top < bottom <= 2300):
                raise VMOSCloudError("Instagram показал неверную кнопку уведомления Reels")
            await self.vmos.phone_command(self.pad_code, f"input tap {(left+right)//2} {(top+bottom)//2}")
            await asyncio.sleep(1)
        else:
            button = current.find("Продолжить", min_y=1900, max_y=2150)
            if button is None:
                raise VMOSCloudError("Instagram не показал продолжение Reels")
            await self._tap(*button.center)
        return await self._screen()

    @staticmethod
    def _inline_reel_preview(current: PhoneScreen) -> bool:
        """Observed fullscreen preview: Edits badge plus undimmed blue next arrow."""
        if not current.image or current.find("Новое видео Reels", max_y=250):
            return False
        try:
            with Image.open(BytesIO(current.image)) as image:
                if image.size != (1080, 2400):
                    return False
                blue = sum(b > 170 and 65 < g < 210 and r < 90
                           for r, g, b in image.convert("RGB").crop((920, 30, 1030, 145)).getdata())
            return blue > 6500 and "edits" in current.region_text(
                (300, 15, 820, 170), languages="rus+eng").casefold()
        except (OSError, ValueError, VMOSCloudError):
            return False

    async def _dismiss_preview_size_notice(self, current: PhoneScreen) -> PhoneScreen:
        if not callable(getattr(self.vmos, "phone_command", None)):
            return current
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
        if not any("установить размер для режима предпросмотра" in re.sub(
                r"\s+", " ", n.get("text", "")).casefold() for n in nodes):
            return current
        buttons = [n for n in nodes if n.get("text", "").casefold() == "понятно"
                   and n.get("enabled", "true") == "true"]
        box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", buttons[0].get("bounds", "")) if len(buttons) == 1 else None
        focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
        if not box or not await self._app_focused(focus, {self.package_name}):
            raise VMOSCloudError("Instagram не подтвердил подсказку размера предпросмотра")
        left, top, right, bottom = map(int, box.groups())
        if not (300 < left < right < 800 and 1000 < top < bottom < 1800):
            raise VMOSCloudError("Instagram показал неизвестную кнопку подсказки")
        await self.vmos.phone_command(self.pad_code, f"input tap {(left+right)//2} {(top+bottom)//2}")
        return await self._screen()

    @staticmethod
    def _edits_promotion(current: PhoneScreen) -> bool:
        return bool(current.find('Сделайте свои', min_y=1450, max_y=1850)
                    and current.find('помощью Edits', min_y=1600, max_y=1950)
                    and current.find('приложении', min_y=2000, max_y=2250))

    async def _dismiss_edits_promotion(self, current: PhoneScreen) -> PhoneScreen:
        if not self._edits_promotion(current):
            return current
        focus = await self.vmos.phone_command(self.pad_code, 'dumpsys window | grep -m 1 mCurrentFocus')
        if not await self._app_focused(focus, {self.package_name}):
            raise InstagramAccountMissing('Предложение Edits открыто в другой копии Instagram')
        from app.services.vmos_native_identity import read_native_profile_nodes
        nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
        title = any(re.sub(r'\s+', ' ', n.get('text', '')).strip()
                    == 'Сделайте свои видео лучше с помощью Edits' for n in nodes)
        close = [n for n in nodes if n.get('content-desc') == 'Закрыть панель'
                 and n.get('clickable') == 'true']
        if not title or len(close) != 1:
            raise VMOSCloudError('Instagram не подтвердил рекламную панель Edits')
        await self._back()
        current = await self._screen()
        if self._edits_promotion(current):
            raise VMOSCloudError('Instagram не закрыл предложение Edits')
        return current

    async def _finish_reel_preparation(self) -> PhoneScreen:
        def editor_visible(current):
            return bool(current.find("Редактировать видео", min_y=2050) and current.find("Субтитры", min_y=1750))
        def caption_visible(current):
            return bool(current.find("Новое видео Reels", max_y=250) and current.find("Добавьте подпись", min_y=1000, max_y=1250))
        editor = await self._wait_screen(lambda current: bool(editor_visible(current)
            or caption_visible(current) or self._inline_reel_preview(current)
            or self._edits_promotion(current)
            or current.find("Теперь другие пользователи", min_y=1300)))
        editor = await self._dismiss_edits_promotion(editor)
        editor = await self._dismiss_reel_download_notice(editor)
        if caption_visible(editor):
            return editor
        if not editor_visible(editor) and not self._inline_reel_preview(editor):
            editor = await self._dismiss_preview_size_notice(editor)
        if self._inline_reel_preview(editor):
            focus = await self.vmos.phone_command(self.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
            if not await self._app_focused(focus, {self.package_name}):
                raise VMOSCloudError("Предпросмотр открыт в другой копии Instagram")
            await self._tap(974, 90)
            # A delayed screen must not turn a second tap into another action.
            return await self._wait_screen(caption_visible, attempts=6)
        if not editor_visible(editor):
            editor = await self._wait_screen(editor_visible)
        if not editor_visible(editor):
            raise VMOSCloudError("Instagram не показал редактор Reels")
        await self._tap(920, 2180)
        return await self._wait_screen(lambda current: bool(
            current.find("Новое видео Reels", max_y=250) and
            current.find("Добавьте подпись", min_y=1000, max_y=1250)))

    @staticmethod
    def _create_reel_menu_target(current: PhoneScreen):
        # Edits and Ads add rows and move this sheet upwards. Select the
        # observed Reels label, keeping the chooser title as a prerequisite.
        if not current.find("Создать", min_y=600, max_y=1500):
            return None
        return current.find("Видео Reels", min_y=900, max_y=1700)

    async def prepare_reel(self, filename: str) -> PhoneScreen:
        if not re.fullmatch(r"autopost-[1-9][0-9]*(?:-[1-9][0-9]*)?\.mp4", filename):
            raise ValueError("Недопустимое имя видео")
        await self._latest_video_is_expected(filename)
        await self.verify_account()
        current = await self._screen()
        await self._require_owner_profile(current)
        def create_visible(screen: PhoneScreen) -> bool:
            return self._create_reel_menu_target(screen) is not None

        await self._tap(60, 150)
        create = await self._wait_screen(create_visible, attempts=6)
        if not create_visible(create) and create.image:
            # Android can deliver the tap while Instagram is still restoring
            # the profile. Retry only if the sheet did not open and the same
            # owner profile remains visible. The sheet dims this white area.
            red, green, blue = create.pixel(500, 500)
            if (min(red, green, blue) >= 220 and self._owner_profile(create)
                    and (self._profile_handle(create) or "").casefold() == self.handle.casefold()):
                await self._tap(60, 150)
                create = await self._wait_screen(create_visible, attempts=6)
        reel = self._create_reel_menu_target(create)
        if reel is None:
            raise VMOSCloudError("Instagram не показал создание Reels")
        await self._tap(*reel.center)
        gallery = None
        draft_declined = False
        for _ in range(6):
            current = await self._screen()
            start_new = current.find("Начать новое видео", min_y=1800, max_y=2100)
            if start_new:
                # This is the draft-resume prompt. Starting a new Reel keeps
                # the unrelated draft. Tap once; a delayed screen must never
                # turn a second tap into a gallery-tile selection.
                if not draft_declined:
                    await self._tap(*start_new.center)
                    draft_declined = True
                else:
                    await asyncio.sleep(1)
                continue
            if (current.find("Новое видео Reels", max_y=220) and
                    (current.find("Видео", min_y=300, max_y=480) or
                     current.find("Недавние", min_y=300, max_y=480))):
                gallery = current
                break
            await asyncio.sleep(1)
        if gallery is None:
            raise VMOSCloudError("Instagram не открыл галерею Reels")
        gallery = await self._select_video_album(gallery)
        await self._latest_video_is_expected(filename)
        await self._publish_checkpoint("selecting_source", source_selected=True,
            source_filename=filename, source_sha256=self.expected_video_sha256,
            source_match_verified=bool(self.expected_video_size and self.expected_video_sha256))
        await self._tap(450, 620)
        return await self._finish_reel_preparation()

    async def publish(self, *, filename: str, caption: str) -> str | None:
        current = await self.prepare_reel(filename)
        current = await self._dismiss_reel_download_notice(current)
        if not (current.find("Новое видео Reels", max_y=250)
                and current.find("Добавьте подпись", min_y=1000, max_y=1250)):
            raise VMOSCloudError("Instagram не показал экран подписи Reels")
        if caption:
            await self._publish_checkpoint("editing_caption")
            placeholder = current.find("Добавьте подпись", min_y=1000, max_y=1250)
            await self._tap(*placeholder.center)
            focused = await self._screen()
            if not focused.find("OK", max_y=250):
                raise VMOSCloudError("Instagram не открыл ввод подписи")
            input_error = None
            try:
                await self.vmos.phone_input_text(self.pad_code, caption)
            except VMOSCloudError as exc:
                # VMOS can lose the acknowledgement after Instagram inserted
                # the text. Never send it twice; require exact native readback.
                input_error = exc
            native_caption = await self._native_caption_matches(caption)
            saw_mismatch = native_caption is False
            if native_caption is False or input_error:
                for _ in range(2):
                    if native_caption is True:
                        break
                    await asyncio.sleep(1)
                    native_caption = await self._native_caption_matches(caption)
                    saw_mismatch = saw_mismatch or native_caption is False
            if input_error and native_caption is not True:
                raise VMOSCloudError("Instagram не подтвердил подпись после сбоя ввода") from None
            if native_caption is not True and saw_mismatch:
                native_caption = False
            if native_caption is False:
                raise VMOSCloudError("Instagram показал другую подпись; публикация остановлена")
            # OCR is the only readback on this Instagram build. Check a
            # meaningful tail before proceeding; the shell UI tree is empty.
            # OCR can lag after input_text even when the full caption is visible.
            words = caption.split()
            tail = " ".join(words[-min(3, len(words)):]).casefold()
            def caption_visible(current: PhoneScreen) -> bool:
                area = " ".join(line.text for line in current.lines
                                if 150 <= line.center[1] <= 1600)
                return bool(tail and tail in re.sub(r"\s+", " ", area).casefold())
            if native_caption is not True:
                entered = await self._wait_screen(caption_visible, attempts=5)
                if not caption_visible(entered):
                    raise VMOSCloudError("Instagram не подтвердил полную подпись")
            await self._tap(995, 135)  # OK closes the keyboard, not the post.
            current = await self._screen()
        from app.services.vmos_submission_evidence import caption_digest
        await self._publish_checkpoint("caption_verified", caption_verified=True, caption_sha256=caption_digest(caption))
        return await self._submit_reel(current)

    async def _reel_share_button(self, current: PhoneScreen) -> tuple[int, int]:
        label = current.find("Поделиться", min_y=1800, max_y=2350)
        if label and label.center[0] > 500 and self._blue_button_visible(current,
                (max(0,label.left-20),label.top-20,min(1080,label.right+20),label.bottom+20)):
            return label.center
        if callable(getattr(self.vmos, "phone_command", None)):
            from app.services.vmos_native_identity import read_native_profile_nodes
            nodes = await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)
            containers = [node for node in nodes
                          if node.get('resource-id') == self.package_name + ':id/share_button'
                          and node.get('clickable') == 'true']
            if containers:
                # The accessible text child is the same button, with a slightly
                # different center. Keep the actual clickable container only.
                nodes = containers
            targets = set()
            for node in nodes:
                labels = {(node.get(key) or '').strip().casefold() for key in ('text','content-desc')}
                share = bool(labels & {'поделиться', 'share'})
                next_step = bool(labels & {'далее', 'next'}) and (
                    node.get('resource-id') == self.package_name + ':id/share_button'
                    and self.phone_review_proof.get('caption_verified') is True
                    and current.find('Новое видео Reels', max_y=250))
                if not (share or next_step):
                    continue
                box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get('bounds',''))
                if not box or node.get('enabled','true') != 'true':
                    continue
                left,top,right,bottom = map(int,box.groups())
                if (500 <= left < right <= 1080 and 1750 <= top < bottom <= 2400
                        and right-left >= 100 and bottom-top >= 35
                        and self._blue_button_visible(current,(left,top,right,bottom))):
                    targets.add(((left+right)//2,(top+bottom)//2))
            if len(targets) == 1:
                return targets.pop()
        raise VMOSCloudError("Instagram не показал однозначную кнопку «Поделиться»")

    async def _submit_reel(self, current: PhoneScreen) -> str | None:
        if not current.find("Новое видео Reels", max_y=250):
            raise VMOSCloudError("Instagram не показал переход к публикации")
        for attempt in range(3):
            try:
                share_target = await self._reel_share_button(current)
                break
            except VMOSCloudError:
                if attempt == 2:
                    raise
                await asyncio.sleep(1)
                current = await self._screen()
                if not current.find("Новое видео Reels", max_y=250):
                    raise VMOSCloudError("Instagram не подтвердил экран перед отправкой") from None
        # On some Instagram builds this is the actual Share button; on others
        # it opens a one-time Reels notice. Once tapped, a retry could publish
        # the same video twice. Treat every later failure as uncertain.
        try:
            await self._publish_checkpoint("submit_intent", submit_intent=True)
            await self._tap(*share_target)
            await self._publish_checkpoint("submit_acknowledged", publish_tap_acknowledged=True)
            def reel_notice(current: PhoneScreen) -> bool:
                return bool((current.find("О Reels", min_y=350, max_y=650)
                             or current.find("O Reels", min_y=350, max_y=650))
                            and current.find("Ваше видео Reels будет общедоступным", min_y=550, max_y=850)
                            and current.find("Поделиться", min_y=1850, max_y=2250))

            def share_finished(current: PhoneScreen) -> bool:
                return any(re.match(r"^reels\b", line.text.strip(), re.I) and line.center[1] <= 250
                           for line in current.lines) or bool(current.find("Публикации", max_y=250)) or _for_you_reels_feed(current)

            # Upload acceptance can precede the feed by more than five frames.
            # Keep observing the same submission; never repeat Share on timeout.
            async with asyncio.timeout(60):
                final = await self._wait_screen(lambda current: bool(
                    reel_notice(current) or share_finished(current)), attempts=30)
            if reel_notice(final):
                # The one-time notice is the only screen where a second Share
                # tap is safe. An unchanged caption form may already be sending.
                share = final.find("Поделиться", min_y=1850, max_y=2250)
                await self._tap(*share.center)
                async with asyncio.timeout(60):
                    final = await self._wait_screen(share_finished, attempts=30)
                if not share_finished(final):
                    raise InstagramPublishUncertain("Instagram не подтвердил завершение отправки Reels")
            elif not share_finished(final):
                raise InstagramPublishUncertain("Экран после отправки Reels не распознан")
            if _for_you_reels_feed(final):
                focus = await self.vmos.phone_command(
                    self.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
                if not _bound_main_activity(focus,self.package_name,self.android_user_id):
                    raise InstagramPublishUncertain("Instagram не подтвердил ленту в назначенной копии")
                await self._publish_checkpoint("submission_feed_visible", submission_feed_layout="for_you_friends")
            await asyncio.sleep(8)
            await self._publish_checkpoint("submission_accepted", submit_completed=True)
            return None
        except InstagramPublishUncertain:
            raise
        except Exception as exc:  # noqa: BLE001 — share may have succeeded
            raise InstagramPublishUncertain("Результат публикации Instagram не подтверждён") from exc


PHOTO = ("Изменить фото", "Изменить картинку", "Edit picture", "Edit photo", "Change photo")
LIBRARY = ("Новое фото профиля", "New profile picture", "New profile photo",
           "Выбрать из галереи", "Выбрать из библиотеки", "Choose from library")
GALLERY = ("Недавнее", "Недавние", "Галерея", "Recent", "Recents", "Gallery", *LIBRARY)
EDITOR = ("Редактировать профиль", "Edit profile", "Modifier le profil")
NEXT = ("Далее", "Next", "Готово", "Done", "Сохранить", "Save", "ОК", "OK")


def find(frame, labels, **bounds):
    return next((line for label in labels if (line := frame.find(label, **bounds))), None)


def saved_avatar_matches(frame, image: bytes, *, avatar_box=None) -> bool:
    """Read the avatar above its visible edit-photo label, excluding UI text."""
    label = find(frame, PHOTO, max_y=800)
    if not label or not frame.image:
        return False
    actual = load_image(frame.image)
    reference = ImageOps.fit(load_image(image), (64, 64))
    if avatar_box is not None:
        return distance(actual.crop(avatar_box), reference, circle=True) < 18
    for width in range(120, 361, 20):
        for gap in (10, 25, 40, 60):
            cx = label.center[0]
            bottom = label.top-gap
            box = (cx-width//2, bottom-width, cx+width//2, bottom)
            if min(box) >= 0 and box[2] <= actual.width:
                if distance(actual.crop(box), reference, circle=True) < 18:
                    return True
    return False


async def saved_avatar_matches_on_phone(phone, frame, image: bytes) -> bool:
    if saved_avatar_matches(frame, image):
        return True
    if not callable(getattr(getattr(phone, 'vmos', None), 'phone_command', None)):
        return False
    from app.services.vmos_native_identity import read_native_profile_nodes
    nodes = await read_native_profile_nodes(phone.vmos, phone.pad_code, phone.package_name)
    photos = [node for node in nodes if node.get('resource-id') == phone.package_name+':id/profile_pic_imageview'
              and node.get('class') == 'android.widget.ImageView' and node.get('enabled') == 'true']
    if len(photos) != 1:
        return False
    box = re.fullmatch(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', photos[0].get('bounds', ''))
    if box is None:
        return False
    left, top, right, bottom = map(int, box.groups())
    if not (0 <= left < right <= 1080 and 200 <= top < bottom <= 850):
        return False
    sizes = re.findall(r'(\d+)x(\d+)', await phone.vmos.phone_command(phone.pad_code, 'wm size'))
    if not sizes or tuple(map(int, sizes[-1])) not in {(1080,2340),(1080,2400)}:
        return False
    height = int(sizes[-1][1])
    normalized = (left, round(top*2400/height), right, round(bottom*2400/height))
    return saved_avatar_matches(frame, image, avatar_box=normalized)


def preview_matches(frame, image: bytes) -> bool:
    """A gallery selection must still show the chosen pixels before saving."""
    if not frame.image:
        return False
    actual = load_image(frame.image)
    reference = ImageOps.fit(load_image(image), (64, 64))
    for width in (1080, 960, 720):
        left = (actual.width-width)//2
        if left < 0:
            continue
        for top in range(160, 1001, 20):
            if top+width > min(actual.height, 2100):
                break
            if distance(actual.crop((left, top, left+width, top+width)), reference, circle=True) < 18:
                return True
    return False


def avatar_gallery_permission(current: PhoneScreen) -> bool:
    text = re.sub(r"\s+", " ", current.text.casefold()).strip()
    return ("разрешить приложению instagram доступ к фото и видео на устройстве?" in text
            or "allow instagram to access photos and videos" in text)


def avatar_gallery_ready(current: PhoneScreen) -> bool:
    return bool(find(current, GALLERY, max_y=450) or
                (find(current, ("Недавние", "Recent", "Recents"), min_y=1000, max_y=1800)
                 and find(current, ("Готово", "Done"), max_y=350)))


async def allow_avatar_gallery(phone, current: PhoneScreen) -> PhoneScreen:
    if not avatar_gallery_permission(current):
        return current
    focus = await phone.vmos.phone_command(phone.pad_code, "dumpsys window | grep -m 1 mCurrentFocus")
    if not re.search(rf"\bu{phone.android_user_id}\s+com\.android\.permissioncontroller/", focus):
        raise AvatarError("AVATAR_PERMISSION_UNRECOGNIZED", "Не подтверждён запрос доступа Instagram к фото в нужной копии.")
    allow = find(current, ("РАЗРЕШИТЬ КО ВСЕМ", "Allow all", "Allow access to all photos"), min_y=900)
    if allow is None:
        raise AvatarError("AVATAR_PERMISSION_REQUIRED", "Instagram не получил доступ к фото на телефоне.")
    await phone._tap(*allow.center)
    return await phone._wait_screen(avatar_gallery_ready)


async def change_avatar(phone, image: bytes, before_save) -> None:
    editor = await phone.open_editor()  # verifies the exact bound account
    if await saved_avatar_matches_on_phone(phone, editor, image):
        return
    change = find(editor, PHOTO, max_y=800)
    if change is None:
        raise AvatarError("AVATAR_UI_UNRECOGNIZED", "Instagram не показал кнопку смены фото профиля.")
    await phone._tap(*change.center)
    sheet = await phone._screen()
    library = find(sheet, LIBRARY)
    if library is None:
        raise AvatarError("AVATAR_UI_UNRECOGNIZED", "Instagram не показал выбор фото из галереи.")
    await phone._tap(*library.center)
    gallery = await phone._wait_screen(lambda frame: avatar_gallery_ready(frame)
                                       or avatar_gallery_permission(frame))
    gallery = await allow_avatar_gallery(phone, gallery)
    if not avatar_gallery_ready(gallery):
        raise AvatarError("AVATAR_GALLERY_UNRECOGNIZED", "Instagram не открыл галерею. Проверьте доступ к фото на телефоне.")
    # This picker can already select the newest image. Match its large
    # preview first, avoiding ambiguous duplicate thumbnails of the same file.
    if not preview_matches(gallery, image):
        match = await asyncio.to_thread(gallery_match, gallery.image, image)
        await phone._tap(*match.center)
    submitted = False
    seen = set()
    for _ in range(4):
        current = await phone._screen()
        if find(current, EDITOR, max_y=300) or phone._owner_profile(current):
            # Re-read through the account guard before trusting saved pixels.
            confirmed = await phone.open_editor()
            if await saved_avatar_matches_on_phone(phone, confirmed, image):
                return
            break
        if any(word in current.text.casefold() for word in
               ("в историю", "в истории", "your story", "to your story")):
            raise AvatarError("AVATAR_STORY_UNCONFIRMED", "Instagram предложил публикацию в историю. Она не запускалась.")
        known = find(current, (*GALLERY, "Обрезать", "Crop", "Редактировать фото", "Edit photo",
                               "Фильтр", "Filter", "Фильтры", "Filters"), max_y=550)
        if not known and avatar_gallery_ready(current):
            known = find(current, ("Недавние", "Recent", "Recents"), min_y=1000, max_y=1800)
        target = find(current, NEXT, max_y=350)
        if target is not None and target.center[0] < 700:
            target = None
        if not known or not target or not preview_matches(current, image):
            if submitted:
                # Saving can briefly remove the picker before the editor is
                # readable. Observe a bounded transition without another tap.
                await asyncio.sleep(1)
                continue
            raise AvatarError("AVATAR_SELECTION_UNCONFIRMED", "Instagram не подтвердил выбранное фото. Сохранение остановлено.")
        state = (known.text, target.text)
        if state in seen:
            raise AvatarError("AVATAR_SAVE_UNCONFIRMED", "Instagram не завершил сохранение фото. Повторное нажатие остановлено.")
        seen.add(state)
        if not submitted:
            await before_save()  # durable intent before any potentially final Next
            submitted = True
        await phone._tap(*target.center)
        await asyncio.sleep(2)
    raise AvatarError("AVATAR_SAVE_UNCONFIRMED", "Instagram не подтвердил сохранение аватара. Проверьте профиль на телефоне.")
