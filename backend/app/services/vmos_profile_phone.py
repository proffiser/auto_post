"""Verified TikTok profile text editing on a VMOS phone.

The provider's official Edit TikTok Profile flow can fail during preparation.
This path uses the documented phone controls and Android's accessibility tree.
It refuses to act if TikTok's screen or the account cannot be identified.
"""

from __future__ import annotations

import asyncio
from html import unescape
import re
from dataclasses import dataclass

from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError
from app.services.vmos_android_profiles import dismiss_notification_permission, validate_package
from app.services.vmos_screen import PhoneScreen, ScreenLine, screen as read_screen


_BOUNDS = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
_ATTR = re.compile(r'([\w-]+)="([^"]*)"')
_PHONE_PACKAGE = "com.ss.android.ugc.trill"
_PROFILE_TABS = ("Profil", "Profile", "Профиль")
_SHARE_ACTIONS = ("Partager le profil", "Share profile", "Поделиться профилем")
_EDIT_TITLES = ("Modifier le profil", "Edit profile", "Изменить профиль")
_USERNAME_TITLES = ("Nom d'utilisateur", "Username", "Имя пользователя")
_NAME_TITLES = ("Nom", "Name", "Имя")
_BIO_TITLES = ("Bio", "Описание")
_SAVE_LABELS = ("Enregistrer", "Save", "Сохранить")
_CONFIRM_LABELS = ("Подтвердить", "Confirm", "Confirmer", "Продолжить", "Continue", "Continuer")


def _avatar_story_selected(crop: PhoneScreen) -> bool:
    """Read the checkbox rim, since its white check mark hides the selected colour."""
    red, green, blue = crop.pixel(60, 2060)
    return red > 140 and red > green * 1.4 and red > blue * 1.2


@dataclass(frozen=True)
class Node:
    text: str
    description: str
    kind: str
    clickable: bool
    enabled: bool
    bounds: tuple[int, int, int, int]
    checked: bool = False

    @property
    def center(self) -> tuple[int, int]:
        left, top, right, bottom = self.bounds
        return (left + right) // 2, (top + bottom) // 2


class TikTokAccountMismatch(VMOSCloudError):
    """TikTok is open, but a different saved account is selected."""

    def __init__(self, actual_handle: str) -> None:
        self.actual_handle = actual_handle
        super().__init__("На телефоне открыт другой TikTok-аккаунт")


class TikTokAccountMissing(VMOSCloudError):
    """The exact account is absent from TikTok's visible account switcher."""


class TikTokUsernameUnavailable(VMOSCloudError):
    """TikTok rejected the requested handle; the reason may be more than a collision."""

    def __init__(self, message: str, *, save_submitted: bool | None = None,
                 selection_exhausted: bool = False) -> None:
        super().__init__(message)
        self.save_submitted = save_submitted
        self.selection_exhausted = selection_exhausted


class TikTokUsernameCooldown(VMOSCloudError):
    """TikTok currently limits another username change for this account."""


def _parse_nodes(output: str, package_name: str = _PHONE_PACKAGE) -> list[Node]:
    nodes: list[Node] = []
    for line in output.splitlines():
        attrs = dict(_ATTR.findall(line))
        if attrs.get("package") != package_name:
            continue
        match = _BOUNDS.fullmatch(attrs.get("bounds", ""))
        if not match:
            continue
        nodes.append(Node(
            text=unescape(attrs.get("text", "")),
            description=unescape(attrs.get("content-desc", "")),
            kind=attrs.get("class", ""), clickable=attrs.get("clickable") == "true",
            enabled=attrs.get("enabled") == "true",
            bounds=tuple(map(int, match.groups())),
            checked=attrs.get("checked") == "true",
        ))
    return nodes


def _screen_handle(current: PhoneScreen) -> str:
    match = re.search(r"@([A-Za-z0-9._]{2,24})", current.text)
    return match.group(1) if match else ""


def _editor_has_handle(current: PhoneScreen, expected_handle: str) -> bool:
    handle = expected_handle.strip().lstrip("@")
    return current.has_handle(handle) or any(
        re.fullmatch(re.escape(handle) + r"\s*[>›]?", line.text.strip(), re.I)
        and 900 <= line.center[1] <= 1250
        for line in current.lines
    )


def _editor_visible(current: PhoneScreen) -> bool:
    if _screen_label(current, _EDIT_TITLES, max_y=300):
        return True
    # Newer TikTok builds omit the editor title. Require several independent
    # controls before treating this as an editor; account identity is checked
    # separately by _editor_has_handle.
    return bool(
        _screen_label(current, ("Changer de photo", "Change photo", "Изменить фото"),
                      min_y=500, max_y=800)
        and _screen_label(current, _BIO_TITLES, min_y=1300, max_y=1750, max_x=300)
        and _screen_label(current, _NAME_TITLES, min_y=700, max_y=1050, max_x=300)
    )


def _setup_profile_visible(current: PhoneScreen, expected_handle: str) -> bool:
    return bool(
        current.has_handle(expected_handle)
        and current.find("Добавить описание", min_y=450, max_y=750)
        and _screen_label(current, _PROFILE_TABS, min_y=2200)
    )


def _pencil_profile_visible(current: PhoneScreen, expected_handle: str) -> bool:
    """Recognize the owner profile whose edit action is an unlabeled pencil.

    The handle must be in the profile header, not in a post or dialog. The
    editor itself is checked after the tap before the account is accepted.
    """
    handle = "@" + expected_handle.strip().lstrip("@")
    header = any(
        re.match(re.escape(handle) + r"(?=$|\s*[·•-]\s*\S|&\s*Verified business)",
                 line.text.strip(), re.I) is not None
        and line.left <= 400 and 300 <= line.center[1] <= 450
        for line in current.lines
    )
    stats = sum(bool(_screen_label(current, labels, min_y=400, max_y=650))
                for labels in (("Подписки", "Following", "Abonnements"),
                               ("Подписчиков", "Followers", "Abonnés"),
                               ("Лайки", "Likes", "J'aime")))
    if not header or stats < 2:
        return False
    tab = _screen_label(current, _PROFILE_TABS, min_y=2200)
    if tab and tab.center[0] >= 700:
        return True
    if current.image:
        # Whole-screen TSV OCR occasionally merges the bottom navigation into
        # one malformed line. Read only the Profile label as a fallback after
        # checking the exact handle and the profile stats above.
        try:
            label = current.region_text((885, 2335, 1060, 2390), languages="rus+eng")
        except VMOSCloudError:
            return False
        return label.strip().casefold() in {"профиль", "profile", "profil"}
    return False


def _username_row(current: PhoneScreen) -> ScreenLine | None:
    row = _screen_label(current, _USERNAME_TITLES, min_y=850, max_y=1250, max_x=350)
    if row is not None:
        return row
    # Russian OCR sometimes separates "Имя" and "пользователя" into lines.
    suffix = current.find("пользователя", min_y=850, max_y=1250, max_x=350)
    if suffix and any(line.text.strip().casefold() == "имя"
                      and 0 <= suffix.center[1] - line.center[1] <= 140
                      and line.left <= 350 for line in current.lines):
        return suffix
    return None


def _screen_label(current: PhoneScreen, labels: tuple[str, ...], **bounds) -> ScreenLine | None:
    return next((line for label in labels if (line := current.find(label, **bounds))), None)


def _username_unavailable(current: PhoneScreen) -> bool:
    return _username_unavailable_text(current.text)


def _username_unavailable_text(text: str) -> bool:
    lower = re.sub(r"\s+", " ", text).casefold()
    return any(term in lower for term in (
        "mise à jour du nom d'utilisateur impossible",
        "essaies-en un autre", "nom d'utilisateur indisponible",
        "username is not available", "username is already taken",
        "имя пользователя недоступно", "имя пользователя уже занято",
    )) or ("не удалось изменить имя пользователя" in lower
           and "попробуйте другое" in lower)


def _username_candidates(original: str, suggestions: list[str]) -> list[str]:
    """Keep TikTok's order, followed by bounded numeric alternatives."""
    match = re.fullmatch(r"(.+?)(\d+)", original)
    prefix, start = (match[1], int(match[2]) + 1) if match else (original, 0)
    generated = [prefix[:24-len(str(i))] + str(i) for i in range(start, start + 10)]
    seen = set(); result = []
    for value in [*suggestions, *generated]:
        value = value.strip().lstrip("@").casefold()
        if (value not in seen and re.fullmatch(r"[a-z0-9._]{2,24}", value)
                and not value.endswith(".")):
            seen.add(value); result.append(value)
    return result


def _suggested_usernames(nodes: list[dict[str, str]]) -> list[str]:
    anchors = []
    for node in nodes:
        if node.get("text", "").strip().casefold() in {
            "рекомендуемые", "recommended", "suggested", "suggestions", "recommandés",
        } and (box := _BOUNDS.fullmatch(node.get("bounds", ""))):
            anchors.append(tuple(map(int, box.groups())))
    suggestions = []
    for node in nodes:
        value = node.get("text", "").strip()
        if (node.get("enabled", "true") != "true" or node.get("clickable") != "true"
                or not re.fullmatch(r"[A-Za-z0-9._]{2,24}", value)):
            continue
        box = _BOUNDS.fullmatch(node.get("bounds", ""))
        if box:
            x1, y1, x2, y2 = map(int, box.groups())
            if x1 < x2 and y1 < y2 and any(
                x1 >= right and top <= (y1+y2)//2 <= bottom
                for _, top, right, bottom in anchors
            ):
                suggestions.append((y1, x1, value.casefold()))
    return list(dict.fromkeys(value for _, _, value in sorted(suggestions)))


def _optional_facebook_prompt(current: PhoneScreen) -> bool:
    text = re.sub(r"\s+", " ", current.text).casefold()
    return bool(
        "tiktok" in text and "facebook" in text
        and any(term in text for term in ("списку ваших друзей", "friends list", "liste d’amis", "liste d'amis"))
        and any(term in text for term in ("почтовому адресу", "email address", "e-mail address", "adresse e-mail"))
        and any(term in text for term in ("разрешить", "allow", "autoriser"))
    )


def _name_confirmation_button(current: PhoneScreen) -> ScreenLine | None:
    """Locate the confirmation action in TikTok's nickname warning sheet."""
    def action_word(label: str) -> ScreenLine | None:
        matches = [word for word in current.words
                   if word.text.casefold() == label.casefold()
                   and 1100 <= word.center[1] <= 1900 and 100 <= word.center[0] <= 980]
        return max(matches, key=lambda word: word.center[1], default=None)

    def action_line(labels: tuple[str, ...]) -> ScreenLine | None:
        matches = [line for line in current.lines
                   if any(label.casefold() in line.text.casefold() for label in labels)
                   and 1100 <= line.center[1] <= 1900 and 100 <= line.center[0] <= 980
                   and line.right - line.left <= 400]
        return max(matches, key=lambda line: line.center[1], default=None)

    for label in _CONFIRM_LABELS:
        word = action_word(label)
        if word is not None:
            return word
    button = action_line(_CONFIRM_LABELS)
    if button is not None:
        return button
    # The edit screen's Save is at the top. A second Save in the middle of
    # the screen is the confirmation action shown after the first save.
    for label in _SAVE_LABELS:
        word = action_word(label)
        if word is not None:
            return word
    # Some locales use Change on the seven-day warning. Accept that generic
    # label only when the warning itself is visible in the screenshot.
    warning = re.search(r"(?:7\s*(?:дн|days?|jours?)|семь\s+дн)", current.text, re.I)
    if warning:
        for label in ("Изменить", "Change", "Modifier"):
            word = action_word(label)
            if word is not None:
                return word
        return action_line(("Изменить", "Change", "Modifier"))
    return None


def _username_confirmation_button(current: PhoneScreen) -> ScreenLine | None:
    """Recognize TikTok's second confirmation for a 30-day username change."""
    text = re.sub(r"\s+", " ", current.text.casefold())
    if not (any(title in text for title in (
        "обновить имя пользователя", "изменить имя пользователя",
        "update username", "change username", "nom d'utilisateur",
    )) and re.search(r"30\s*(?:дн|days?|jours?)", text)):
        return None
    return _name_confirmation_button(current)


def _bio_field_matches(current: PhoneScreen, value: str) -> bool:
    """Read the multiline bio input, allowing OCR's glyph for a bullet."""
    lines = [line.text for line in current.lines if 500 <= line.center[1] <= 1000]
    visible = " ".join(lines).replace("»", "•").replace("·", "•")
    actual = re.sub(r"\s+", " ", visible).strip()
    expected = re.sub(r"\s+", " ", value).strip()
    if len(actual) != len(expected):
        return False
    # OCR occasionally turns an ASCII o in a link into 0 (and I/l into 1).
    # Accept at most two such substitutions; the character counter below
    # must still agree with the exact requested length.
    lookalikes = ({"0", "o"}, {"1", "i", "l"})
    differences = [(read.casefold(), wanted.casefold())
                   for read, wanted in zip(actual, expected)
                   if read.casefold() != wanted.casefold()]
    if len(differences) > 2 or any(
        not any({read, wanted} <= group for group in lookalikes)
        for read, wanted in differences
    ):
        return False
    counters = [line.text for line in current.lines if 1000 <= line.center[1] <= 1150]
    counts = [int(match.group(1)) for text in counters
              if (match := re.match(r"\s*(\d{1,3})(?:\s*/\s*160)?\b", text))]
    return not counts or len(value) in counts


class ProfilePhone:
    def __init__(self, vmos: VMOSCloudClient, pad_code: str,
                 *, package_name: str = _PHONE_PACKAGE) -> None:
        self.vmos = vmos
        self.pad_code = pad_code
        self.package_name = validate_package(package_name)
        self._visual = False

    async def _screen(self) -> PhoneScreen:
        return await read_screen(self.vmos, self.pad_code)

    async def _screen_tap(self, x: int, y: int) -> None:
        await self.vmos.phone_tap(self.pad_code, x, y)
        await asyncio.sleep(1)

    async def _editor_matches(self, current: PhoneScreen, expected_handle: str) -> bool:
        if _editor_has_handle(current, expected_handle):
            return True
        if not callable(getattr(self.vmos, "phone_command", None)):
            return False
        from app.services.vmos_native_identity import read_native_editor_handle
        actual = await read_native_editor_handle(self.vmos, self.pad_code, self.package_name)
        if actual is None:
            return False
        if actual != expected_handle.strip().lstrip("@").casefold():
            raise TikTokAccountMismatch(actual)
        return True

    async def _pencil_matches(self, current: PhoneScreen, expected_handle: str) -> bool:
        if (_setup_profile_visible(current, expected_handle)
                or _pencil_profile_visible(current, expected_handle)):
            return True
        # OCR can turn 5/6/1 into letters. Require the known owner layout and
        # exact native identity; never accept an approximate handle.
        tab = _screen_label(current, _PROFILE_TABS, min_y=2200)
        if not tab or tab.center[0] < 700:
            return False
        if not (current.find("Добавить описание", min_y=450, max_y=750)
                or any("@" in line.text and 300 <= line.center[1] <= 450
                       for line in current.lines)):
            # A scrolled profile must be restored before reading its owner.
            return False
        if not callable(getattr(self.vmos, "phone_command", None)):
            return False
        from app.services.vmos_native_identity import read_native_profile_owner
        try:
            actual = await read_native_profile_owner(self.vmos, self.pad_code, self.package_name)
        except VMOSCloudError:
            return False
        if actual is None:
            return False
        if actual != expected_handle.strip().lstrip("@").casefold():
            raise TikTokAccountMismatch(actual)
        return True

    async def dismiss_optional_data_prompt(self, current: PhoneScreen) -> bool:
        """Decline only the recognized, optional Facebook data-sharing request."""
        if not _optional_facebook_prompt(current):
            return False
        labels = {"не разрешать", "don't allow", "do not allow", "ne pas autoriser"}
        decline = [line for line in current.lines
                   if line.text.strip().casefold() in labels
                   and 1100 <= line.center[1] <= 2050]
        if len(decline) != 1:
            raise VMOSCloudError("TikTok не показал однозначную кнопку отказа от доступа к данным Facebook")
        await self._screen_tap(*decline[0].center)
        after = await self._screen()
        if _optional_facebook_prompt(after):
            raise VMOSCloudError("TikTok не закрыл запрос доступа к данным Facebook")
        return True

    async def dismiss_known_prompt(self) -> bool:
        """Dismiss verified TikTok prompts that cover profile controls."""
        current = await self._screen()
        if await self.dismiss_optional_data_prompt(current):
            return True
        if await dismiss_notification_permission(self.vmos, self.pad_code, current):
            return True
        # TikTok can keep an unfinished compose form after a failed attempt.
        # Save it as a draft before checking the account; the red button on the
        # right would reopen the old form instead of starting the requested post.
        resume = current.find("Продолжить редактирование", min_y=90, max_y=230)
        if (resume is not None and current.find("публикации?", min_y=150, max_y=260)
                and current.image and current.red_pixels((545, 230, 880, 320)) > 5000):
            await self._screen_tap(355, 270)
            after = await self._screen()
            if after.find("Продолжить редактирование", min_y=90, max_y=230):
                raise VMOSCloudError("TikTok не закрыл незавершённую публикацию")
            return True
        prompt = current.find("Подпишитесь", min_y=500, max_y=900)
        if prompt is None or "друзей" not in prompt.text.casefold():
            return False
        # The close icon is just above the title in this bounded modal.
        if not 600 <= prompt.top <= 800:
            raise VMOSCloudError("Не удалось определить кнопку закрытия TikTok")
        await self._screen_tap(960, prompt.top - 20)
        after = await self._screen()
        if after.find("Подпишитесь", min_y=500, max_y=900):
            raise VMOSCloudError("TikTok не закрыл окно рекомендаций")
        return True

    async def _open_editor_visual(self, expected_handle: str) -> None:
        current = await self._screen()
        # A video, share sheet or loading overlay can temporarily hide the
        # bottom navigation. Re-read once and close at most two screens before
        # giving up; taps are made only on an OCR-identified Profile tab.
        for attempt in range(4):
            if _editor_visible(current):
                if await self._editor_matches(current, expected_handle):
                    return
                raise TikTokAccountMismatch(_screen_handle(current))
            if await self._pencil_matches(current, expected_handle):
                # Both owner-profile layouts show an unlabeled pencil at this
                # location on the verified 1080x2400 screen.
                await self._screen_tap(90, 145)
                for _ in range(5):
                    opened = await self._screen()
                    if _editor_visible(opened) and await self._editor_matches(opened, expected_handle):
                        return
                    await asyncio.sleep(1)
                raise VMOSCloudError("TikTok не открыл профиль нужного аккаунта")
            if _screen_label(current, _SHARE_ACTIONS, min_y=400, max_y=1100):
                break
            tab = _screen_label(current, _PROFILE_TABS, min_y=2200)
            if tab is not None and tab.center[0] >= 700:
                await self._screen_tap(*tab.center)
                current = await self._screen()
                # A scrolled profile still shows its selected Profile tab.
                # Restore its header below instead of tapping that tab again.
                break
            elif attempt == 0:
                await asyncio.sleep(2)
            elif attempt < 3:
                await self.back()
            else:
                raise VMOSCloudError("TikTok не показал вкладку профиля")
            current = await self._screen()
        if (not _screen_label(current, _SHARE_ACTIONS, min_y=400, max_y=1100)
                and not _screen_label(current, _PROFILE_TABS, min_y=2200)):
            raise VMOSCloudError("TikTok не показал вкладку профиля")
        # TikTok remembers the profile's scroll position when returning from
        # the feed. The header stays visible while the @handle and edit button
        # scroll off-screen; restore the top before verifying this account.
        for _ in range(3):
            if await self._pencil_matches(current, expected_handle):
                await self._screen_tap(90, 145)
                for _ in range(5):
                    opened = await self._screen()
                    if _editor_visible(opened) and await self._editor_matches(opened, expected_handle):
                        return
                    await asyncio.sleep(1)
                raise VMOSCloudError("TikTok не открыл профиль нужного аккаунта")
            if _screen_label(current, _SHARE_ACTIONS, min_y=400, max_y=1100):
                break
            await self.vmos.phone_command(self.pad_code,
                                          "input swipe 540 650 540 1750 340")
            await asyncio.sleep(1)
            current = await self._screen()
        share = _screen_label(current, _SHARE_ACTIONS, min_y=400, max_y=1100)
        if share is None or not current.has_handle(expected_handle):
            actual = _screen_handle(current)
            if share is not None and actual:
                raise TikTokAccountMismatch(actual)
            raise VMOSCloudError("Не удалось распознать нужный профиль TikTok")
        # This TikTok build renders its left edit button with no label. Its
        # position is tied to the OCR-located Share profile button; refuse a
        # different layout instead of guessing a screen-wide coordinate.
        x, y = share.left - 140, share.center[1]
        if not (150 <= x <= 405 and 500 <= y <= 1150):
            raise VMOSCloudError("Не удалось определить кнопку редактирования профиля")
        await self._screen_tap(x, y)
        opened = await self._screen()
        if not _editor_visible(opened) or not await self._editor_matches(opened, expected_handle):
            raise VMOSCloudError("TikTok не открыл профиль нужного аккаунта")

    async def select_switcher_account_visual(self, target_handle: str) -> None:
        """Wait for an exact account row in TikTok's asynchronously drawn sheet."""
        wanted = target_handle.strip().lstrip("@").casefold()
        target = None
        for attempt in range(3):
            choices = await self._screen()
            target = next((line for line in choices.lines
                           if line.center[1] >= 1000 and
                           line.text.strip().lstrip("@").casefold() == wanted), None)
            if target is not None:
                break
            if attempt < 2:
                await asyncio.sleep(1)
        if target is None:
            raise TikTokAccountMissing("Нужный TikTok-аккаунт не найден на телефоне")
        await self._screen_tap(*target.center)
        selected = await self._screen()
        if not selected.has_handle(target_handle) or not _screen_label(
            selected, _SHARE_ACTIONS, min_y=400, max_y=1100
        ):
            raise VMOSCloudError("TikTok не подтвердил переключение аккаунта")

    async def switch_account_visual(self, current_handle: str, target_handle: str) -> None:
        """Switch only through a verified own profile and an exact switcher row."""
        current = await self._screen()
        if _editor_visible(current):
            await self.back()
            current = await self._screen()
        share = _screen_label(current, _SHARE_ACTIONS, min_y=400, max_y=1100)
        if share is None or not current.has_handle(current_handle):
            raise VMOSCloudError("Не удалось подтвердить текущий профиль перед переключением")
        title = next((line for line in current.lines
                      if 90 <= line.center[1] <= 210 and
                      250 <= line.left <= 750 and line.right <= 800), None)
        if title is None:
            raise VMOSCloudError("TikTok не показал переключатель аккаунта")
        await self._screen_tap(*title.center)
        await self.select_switcher_account_visual(target_handle)

    async def _change_visual(self, label: str, value: str) -> None:
        current = await self._screen()
        if not _editor_visible(current):
            raise VMOSCloudError("TikTok не открыл редактирование профиля")
        if label == "Имя пользователя":
            row = _username_row(current)
            titles = _USERNAME_TITLES
        elif label == "Имя":
            row = next((line for line in current.lines
                        if line.text.strip().casefold() in {title.casefold() for title in _NAME_TITLES} and
                        700 <= line.center[1] <= 1050), None)
            titles = _NAME_TITLES
        else:
            row = _screen_label(current, _BIO_TITLES, min_y=1300, max_y=1750, max_x=300)
            titles = _BIO_TITLES
        if row is None:
            raise VMOSCloudError("TikTok не показал поле профиля")
        await self._screen_tap(920, row.center[1])
        field = await self._screen()
        if not _screen_label(field, titles, max_y=380):
            raise VMOSCloudError("TikTok не открыл поле профиля")
        if label == "Имя пользователя" and any(
            marker in field.text.casefold() for marker in (
                "можно будет изменить снова", "once every 30 days",
                "change it again", "modifier à nouveau",
            )
        ):
            raise TikTokUsernameCooldown("TikTok временно ограничил смену логина")
        await self.vmos.phone_command(self.pad_code, "input keycombination 113 29")
        await self.vmos.phone_input_text(self.pad_code, value)
        await asyncio.sleep(2)
        filled = await self._screen()
        if label == "Имя пользователя" and _username_unavailable(filled):
            raise TikTokUsernameUnavailable("Имя пользователя недоступно в TikTok", save_submitted=False)
        # OCR can read the blinking caret as a trailing letter (for example,
        # "Game Rushl"). The focused EditText exposes its exact value even on
        # builds where the main profile editor has no accessibility labels.
        edit_fields = await self.nodes("android.widget.EditText")
        if edit_fields:
            entered = any(node.kind == "android.widget.EditText" and node.text == value
                          for node in edit_fields)
        elif label == "Описание":
            entered = _bio_field_matches(filled, value)
        else:
            # TikTok's username field moved below the explanatory text in
            # newer builds (around y=800 on a 1080x2400 screen). The old
            # 650px cutoff rejected the correctly entered handle before the
            # active Save button could be tapped.
            max_y = 1050 if label == "Имя пользователя" else 650
            entered = any(line.text.strip(" |") == value and 250 <= line.center[1] <= max_y
                          for line in filled.lines)
        if not entered:
            raise VMOSCloudError("Введённое значение не появилось в TikTok")
        # The Save label and its enabled state may appear after the value has
        # been entered. Prefer the exact accessibility button when available;
        # OCR sometimes misses the label or its colour on a transient frame.
        for _ in range(6):
            if label == "Имя пользователя" and _username_unavailable(filled):
                raise TikTokUsernameUnavailable("Имя пользователя недоступно в TikTok", save_submitted=False)
            save = next((word for title in _SAVE_LABELS
                         if (word := filled.find_word(title, max_y=250, min_y=80))), None)
            if save is None:
                save = _screen_label(filled, _SAVE_LABELS, max_y=250)
            button = None
            if save is not None:
                save_label = next((title for title in _SAVE_LABELS
                                   if title.casefold() == save.text.strip().casefold()), None)
                if save_label:
                    button = next((node for node in await self.nodes(save_label)
                                   if node.text.casefold() == save_label.casefold()
                                   and node.clickable and node.enabled and node.bounds[1] < 250), None)
            else:
                button = next((node for node in await self.nodes("android.widget.Button")
                               if node.text in _SAVE_LABELS and node.clickable and node.enabled
                               and node.bounds[1] < 250), None)
            if button is not None:
                await self._screen_tap(*button.center)
                break
            if save is not None:
                label_box = (max(0, save.left - 8), max(0, save.top - 8),
                             min(1080, save.right + 8), min(2400, save.bottom + 8))
                if filled.red_pixels(label_box) >= 12:
                    await self._screen_tap(*save.center)
                    break
            await asyncio.sleep(2)
            filled = await self._screen()
        else:
            if label == "Имя пользователя":
                raise VMOSCloudError("TikTok не активировал кнопку сохранения логина")
            raise VMOSCloudError("TikTok не разрешил сохранить изменение профиля")
        saved = await self._screen()
        if label == "Имя пользователя" and _username_unavailable(saved):
            raise TikTokUsernameUnavailable("Имя пользователя недоступно в TikTok", save_submitted=True)
        for _ in range(6):
            if label == "Имя пользователя":
                confirm = _username_confirmation_button(saved)
                if confirm is not None:
                    await self._screen_tap(*confirm.center)
                    saved = await self._screen()
            if label == "Имя":
                confirm = _name_confirmation_button(saved)
                if confirm is not None:
                    await self._screen_tap(*confirm.center)
                    saved = await self._screen()
            if _editor_visible(saved):
                if label == "Описание":
                    if callable(getattr(self.vmos, "phone_command", None)):
                        from app.services.vmos_native_identity import native_editor_bio
                        try:
                            native_nodes = await self._native_nodes()
                        except VMOSCloudError:
                            native_nodes = None
                        if native_nodes is not None:
                            native_bio = native_editor_bio(native_nodes)
                            if native_bio is not None:
                                if native_bio == value:
                                    return
                                continue
                    bio_row = _screen_label(saved, _BIO_TITLES,
                                            min_y=1300, max_y=1750, max_x=300)
                    if bio_row is not None:
                        await self._screen_tap(920, bio_row.center[1])
                        readback = await self._screen()
                        verified = bool(_screen_label(readback, _BIO_TITLES, max_y=380)
                                        and _bio_field_matches(readback, value))
                        # The first Back may only dismiss the keyboard.
                        for _ in range(2):
                            await self.back()
                            saved = await self._screen()
                            if _editor_visible(saved):
                                break
                        else:
                            raise VMOSCloudError("TikTok не вернулся в редактор профиля")
                        if verified:
                            return
                elif label == "Имя":
                    if callable(getattr(self.vmos, "phone_command", None)):
                        from app.services.vmos_native_identity import native_editor_nickname
                        try:
                            native = native_editor_nickname(await self._native_nodes())
                        except VMOSCloudError:
                            native = None
                        if native is not None:
                            if native == value:
                                return
                            continue
                    if any(line.text.strip().rstrip(" >›").strip() == value
                           and 700 <= line.center[1] <= 1050 and line.left >= 500
                           for line in saved.lines):
                        return
                elif saved.has_handle(value):
                    return
            elif label == "Имя пользователя" and _screen_label(saved, _SHARE_ACTIONS) and saved.has_handle(value):
                return
            await asyncio.sleep(2)
            saved = await self._screen()
        if label == "Имя" and _name_confirmation_button(saved):
            raise VMOSCloudError("TikTok оставил окно подтверждения имени открытым")
        raise VMOSCloudError("TikTok не подтвердил сохранение поля профиля")

    async def _change_avatar_visual(self, expected_handle: str, filename: str) -> None:
        before = await self._screen()
        photo = _screen_label(before, ("Changer de photo", "Change photo", "Изменить фото"),
                              min_y=500, max_y=800)
        if not _editor_visible(before) or photo is None:
            raise VMOSCloudError("TikTok не показал смену фото профиля")
        await self._screen_tap(*photo.center)
        sheet = await self._screen()
        gallery_button = _screen_label(sheet, ("Sélectionner dans la galerie",
                                               "Select from gallery", "Выбрать из галереи",
                                               "Загрузить фото"),
                                       min_y=1800)
        if gallery_button is None:
            raise VMOSCloudError("TikTok не показал выбор фото из галереи")
        await self._screen_tap(*gallery_button.center)
        gallery = await self._screen()
        if not (_screen_label(gallery, ("Tous les fichiers multimédia", "All media",
                                        "Все файлы мультимедиа", "Все файлы"), max_y=250)
                or gallery.find("Предпросмотр", min_y=2200)):
            raise VMOSCloudError("TikTok не открыл галерею телефона")
        query = ("content query --uri content://media/external/images/media "
                 "--projection _id:_display_name --sort '_id ASC'")
        result = await self.vmos.phone_command(self.pad_code, query)
        rows = re.findall(r"^Row: (\d+) _id=\d+, _display_name=([^\r\n]+)$",
                          result, flags=re.MULTILINE)
        if not rows or len(rows) > 15 or [int(row[0]) for row in rows] != list(range(len(rows))):
            raise VMOSCloudError("Не удалось безопасно определить положение аватара в галерее")
        matches = [int(index) for index, name in rows if name == filename]
        if len(matches) != 1:
            raise VMOSCloudError("Загруженный аватар не найден в галерее телефона")
        index = matches[0]
        await self._screen_tap(176 + (index % 3) * 364, 428 + (index // 3) * 364)
        preview = await self._screen()
        if _screen_label(preview, ("Retour", "Back", "Назад"), min_y=2200) is None:
            raise VMOSCloudError("TikTok не открыл выбранное изображение")
        await self._screen_tap(985, 168)
        selected = await self._screen()
        red, green, blue = selected.pixel(955, 168)
        if max(red, green, blue) > 130:
            raise VMOSCloudError("TikTok не подтвердил выбор изображения")
        await self._screen_tap(940, 2310)
        crop = await self._screen()
        if not _screen_label(crop, ("Recadrer", "Crop", "Обрезать"), max_y=300) or not _screen_label(
            crop, ("Publier cette photo", "Post this photo", "Опубликовать фото",
                   "Опубликуйте эту фото"), min_y=1900
        ):
            raise VMOSCloudError("TikTok не открыл обрезку аватара")
        if _avatar_story_selected(crop):
            await self._screen_tap(84, 2070)
            crop = await self._screen()
        red, green, blue = crop.pixel(60, 2060)
        if min(red, green, blue) < 150 or max(red, green, blue) - min(red, green, blue) > 50:
            raise VMOSCloudError("Не удалось отключить публикацию фото в историю")
        if crop.red_pixels((550, 2200, 1050, 2360)) < 5000:
            raise VMOSCloudError("TikTok не разрешил сохранить аватар")
        await self._screen_tap(790, 2270)
        for _ in range(8):
            await asyncio.sleep(2)
            after = await self._screen()
            if _screen_label(after, _SHARE_ACTIONS) and after.has_handle(expected_handle):
                await self._open_editor_visual(expected_handle)
                after = await self._screen()
            if _editor_visible(after) and after.has_handle(expected_handle):
                if before.avatar_difference(after) > 8:
                    return
        raise VMOSCloudError("TikTok не подтвердил сохранение нового аватара")

    async def visible_nodes(self) -> list[Node]:
        """Read the current TikTok screen to select only an exact account row."""
        script = (
            "uiautomator dump /sdcard/window.xml >/dev/null; "
            "sed 's/></>\\n</g' /sdcard/window.xml | "
            f"grep -m 160 -F 'package=\"{self.package_name}\"'"
        )
        return _parse_nodes(await self.vmos.phone_command(self.pad_code, script), self.package_name)

    async def nodes(self, needle: str) -> list[Node]:
        # Only static UI labels supplied by this module may reach the shell.
        if not needle or "'" in needle or "\n" in needle:
            raise ValueError("Недопустимый поисковый текст интерфейса")
        # On the profile screen, broad "Profile" matches views and photo
        # before the navigation tab, which is beyond the two-result limit.
        search = (f'content-desc="{needle}"'
                  if needle in {"Профиль", "Profile", "Главная", "Home"}
                  else needle)
        script = (
            "uiautomator dump /sdcard/window.xml >/dev/null; "
            "sed 's/></>\\n</g' /sdcard/window.xml | "
            f"grep -m 2 -F '{search}'"
        )
        return _parse_nodes(await self.vmos.phone_command(self.pad_code, script), self.package_name)

    async def tap(self, node: Node) -> None:
        x, y = node.center
        await self.vmos.phone_tap(self.pad_code, x, y)
        await asyncio.sleep(0.8)

    async def back(self) -> None:
        await self.vmos.phone_command(self.pad_code, "input keyevent 4")
        await asyncio.sleep(0.8)

    async def editor_row(self, prefix: str) -> Node | None:
        return next((node for node in await self.nodes(prefix)
                     if node.clickable and node.description.startswith(prefix)), None)

    async def _use_native_editor(self, expected_handle: str) -> bool:
        """Prefer exact form values over OCR whenever the full tree is readable."""
        if not callable(getattr(self.vmos, "phone_command", None)):
            return False
        from app.services.vmos_native_identity import native_editor_handle
        try:
            nodes = await self._native_nodes()
        except VMOSCloudError:
            return False
        actual = native_editor_handle(nodes)
        if actual is None:
            return False
        if actual != expected_handle.strip().lstrip("@").casefold():
            raise TikTokAccountMismatch(actual)
        self._visual = False
        return True

    async def open_editor(self, expected_handle: str) -> None:
        if await self._use_native_editor(expected_handle):
            return
        if hasattr(self.vmos, "screenshot"):
            visible = await self.visible_nodes()
            own_menu = any(node.description.casefold() in {"меню профиля", "profile menu"}
                           for node in visible)
            if not any(node.text or node.description for node in visible) or own_menu:
                self._visual = True
                await self._open_editor_visual(expected_handle)
                await self._use_native_editor(expected_handle)
                return
        self._visual = False
        for _ in range(5):
            title = await self.nodes("Изменить профиль")
            if any(node.text == "Изменить профиль" for node in title):
                break
            button = next((node for node in title
                           if node.description == "Изменить профиль" and node.clickable), None)
            if button:
                await self.tap(button)
                continue
            profile = next((node for node in await self.nodes("Профиль")
                            if node.description == "Профиль" and node.clickable
                            and node.bounds[1] > 1800), None)
            if profile:
                await self.tap(profile)
                continue
            await self.back()
        else:
            raise VMOSCloudError("Откройте профиль TikTok на телефоне и повторите")

        # An edit screen can belong to a different TikTok account. Check the
        # actual handle before changing any value.
        username = await self.editor_row("Имя пользователя,")
        actual = username.description.split(",", 1)[1].strip().lstrip("@") if username else ""
        if actual.casefold() != expected_handle.strip().lstrip("@").casefold():
            from app.services.vmos_native_identity import read_native_editor_handle
            try:
                native = await read_native_editor_handle(self.vmos, self.pad_code, self.package_name)
            except VMOSCloudError:
                if re.fullmatch(r"[A-Za-z0-9._]{2,24}", actual):
                    raise TikTokAccountMismatch(actual) from None
                raise
            if native:
                actual = native
        if not actual or actual.casefold() != expected_handle.strip().lstrip("@").casefold():
            raise TikTokAccountMismatch(actual)

    async def _editable(self) -> Node:
        field = next((node for node in await self.nodes("android.widget.EditText")
                      if node.kind == "android.widget.EditText"), None)
        if field is None:
            raise VMOSCloudError("TikTok не открыл поле редактирования профиля")
        return field

    async def _replace_text(self, value: str) -> None:
        field = await self._editable()
        await self.tap(field)
        # Android shell's keycombination selects the existing field contents.
        await self.vmos.phone_command(self.pad_code, "input keycombination 113 29")
        await self.vmos.phone_input_text(self.pad_code, value)
        updated = await self._editable()
        if updated.text != value:
            raise VMOSCloudError("Текст не появился в поле TikTok; сохранение отменено")

    async def _username_rejection(self) -> None:
        visible = " ".join(f"{node.text} {node.description}"
                           for node in await self.visible_nodes()).casefold()
        if _username_unavailable_text(visible):
            raise TikTokUsernameUnavailable("Имя пользователя недоступно в TikTok", save_submitted=False)
        if any(term in visible for term in (
            "уже занят", "already taken", "not available", "isn't available",
            "indisponible", "déjà utilisé",
        )):
            raise VMOSCloudError("Имя пользователя уже занято")

    async def _save(self, *, username: bool = False) -> None:
        button = next((node for node in await self.nodes("Сохранить")
                       if node.text == "Сохранить" and node.enabled), None)
        if button is None:
            if username:
                await self._username_rejection()
            raise VMOSCloudError("TikTok не разрешил сохранить изменение профиля")
        await self.tap(button)

    async def _change(self, label: str, value: str, *, confirm_name: bool = False) -> None:
        if confirm_name or label in {"Описание", "Имя пользователя"}:
            await self._change_native_text(label, value)
            return
        prefix = f"{label},"
        row = await self.editor_row(prefix)
        if row is None:
            raise VMOSCloudError("В TikTok не найдено нужное поле профиля")
        current = row.description.split(",", 1)[1].strip()
        if current == value:
            return
        for _ in range(2):
            await self.tap(row)
            if any(node.kind == "android.widget.EditText"
                   for node in await self.nodes("android.widget.EditText")):
                break
        else:
            raise VMOSCloudError("TikTok не открыл поле профиля")
        await self._replace_text(value)
        await self._save(username=label == "Имя пользователя")
        result = await self.editor_row(prefix)
        if result is None or result.description.split(",", 1)[1].strip() != value:
            if label == "Имя пользователя":
                await self._username_rejection()
            raise VMOSCloudError("TikTok не подтвердил сохранение поля профиля")

    async def _native_nodes(self) -> list[dict[str, str]]:
        from app.services.vmos_native_identity import read_native_profile_nodes
        return await read_native_profile_nodes(self.vmos, self.pad_code, self.package_name)

    async def recover_unavailable_username(self, expected_handle: str,
                                           rejected_username: str) -> list[str]:
        """Discard only a proven rejected input, then verify the old owner."""
        from app.services.vmos_native_identity import native_editor_handle
        expected_handle = expected_handle.strip().lstrip("@").casefold()
        try:
            nodes = await self._native_nodes()
        except VMOSCloudError:
            nodes = []
        actual = native_editor_handle(nodes)
        if actual:
            if actual != expected_handle.casefold():
                raise TikTokAccountMismatch(actual)
            return []
        fields = [n for n in nodes if n.get("class") == "android.widget.EditText"
                  and n.get("enabled", "true") == "true"]
        visible = " ".join(n.get("text", "") for n in nodes)
        if (len(fields) == 1 and fields[0].get("text", "").casefold() == rejected_username.casefold()
                and _username_unavailable_text(visible)
                and any(n.get("text", "").strip() in _USERNAME_TITLES for n in nodes)):
            if any(n.get("text") in _SAVE_LABELS and n.get("enabled") == "true" for n in nodes):
                raise VMOSCloudError("Состояние отклонённого логина изменилось; подбор остановлен")
            cancel = [n for n in nodes if n.get("text") in {"Отмена", "Cancel", "Annuler"}
                      and n.get("enabled") == "true" and n.get("clickable") == "true"]
            if len(cancel) != 1:
                raise VMOSCloudError("TikTok не показал отмену отклонённого логина")
            suggestions = _suggested_usernames(nodes)
            await self._native_tap(cancel[0])
            actual = native_editor_handle(await self._native_nodes())
            if actual != expected_handle.casefold():
                raise TikTokAccountMismatch(actual or "")
            return suggestions
        # Some builds expose no form hierarchy. Only an exact refused form
        # with the entered handle and an observed Cancel action may be closed.
        current = await self._screen()
        cancel = _screen_label(current, ("Отмена", "Cancel", "Annuler"), max_y=250, max_x=400)
        if (not _username_unavailable(current) or not current.has_handle(rejected_username)
                or not _screen_label(current, _USERNAME_TITLES, max_y=380) or cancel is None):
            raise VMOSCloudError("Не удалось проверить отказ логина; подбор остановлен")
        await self._screen_tap(*cancel.center)
        await self.open_editor(expected_handle)
        return []

    async def _native_tap(self, node: dict[str, str]) -> None:
        """Accessibility bounds are already in native device coordinates."""
        box = _BOUNDS.fullmatch(node.get("bounds", ""))
        if not box:
            raise VMOSCloudError("TikTok не показал границы нужной кнопки")
        left, top, right, bottom = map(int, box.groups())
        if not (left < right and top < bottom):
            raise VMOSCloudError("TikTok не показал границы нужной кнопки")
        await self.vmos.phone_command(
            self.pad_code, f"input tap {(left + right) // 2} {(top + bottom) // 2}",
        )
        await asyncio.sleep(0.8)

    async def _change_native_text(self, label: str, value: str) -> None:
        from app.services.vmos_native_identity import (
            native_editor_handle, native_editor_nickname, native_editor_bio,
        )
        nickname = label == "Имя"
        username = label == "Имя пользователя"
        titles = _USERNAME_TITLES if username else _NAME_TITLES if nickname else _BIO_TITLES
        read_value = native_editor_handle if username else native_editor_nickname if nickname else native_editor_bio
        expected_value = value.casefold() if username else value
        nodes = await self._native_nodes()
        handle = native_editor_handle(nodes)
        if handle is None:
            raise VMOSCloudError("TikTok не открыл редактирование профиля")
        if read_value(nodes) == expected_value:
            return
        labels = [n for n in nodes if n.get("text", "").strip() in titles
                  and n.get("enabled", "true") == "true"]
        if len(labels) != 1:
            raise VMOSCloudError("В TikTok не найдено нужное поле профиля")
        await self._native_tap(labels[0])
        nodes = await self._native_nodes()
        if not any(n.get("text", "").strip() in titles for n in nodes):
            raise VMOSCloudError("TikTok не открыл поле профиля")
        if nickname and any("его можно будет изменить снова после" in n.get("text", "").casefold()
               for n in nodes):
            raise VMOSCloudError("TikTok временно ограничил смену имени")
        if username and any("можно будет изменить снова" in n.get("text", "").casefold()
                            or "change it again" in n.get("text", "").casefold() for n in nodes):
            raise TikTokUsernameCooldown("TikTok временно ограничил смену логина")
        fields = [n for n in nodes if n.get("class") == "android.widget.EditText"
                  and n.get("enabled") == "true"]
        if len(fields) != 1:
            raise VMOSCloudError("TikTok не открыл поле профиля")
        await self._native_tap(fields[0])
        await self.vmos.phone_command(self.pad_code, "input keycombination 113 29")
        await self.vmos.phone_input_text(self.pad_code, value)
        nodes = await self._native_nodes()
        if not any(n.get("class") == "android.widget.EditText" and n.get("text") == value
                   and n.get("enabled") == "true" for n in nodes):
            raise VMOSCloudError("Текст не появился в поле TikTok; сохранение отменено")
        for attempt in range(4):
            visible = " ".join(n.get("text", "").casefold() for n in nodes)
            if username and _username_unavailable_text(visible):
                raise TikTokUsernameUnavailable("Имя пользователя недоступно в TikTok", save_submitted=False)
            buttons = [n for n in nodes if n.get("text") in _SAVE_LABELS
                       and n.get("enabled") == "true" and n.get("clickable") == "true"]
            if len(buttons) == 1:
                break
            if attempt == 3:
                raise VMOSCloudError("TikTok не разрешил сохранить изменение профиля")
            await asyncio.sleep(1)
            nodes = await self._native_nodes()
        await self._native_tap(buttons[0])
        confirmed = False
        for _ in range(6):
            nodes = await self._native_nodes()
            actual = native_editor_handle(nodes)
            if actual:
                if actual not in {handle, expected_value if username else handle}:
                    raise TikTokAccountMismatch(actual)
                if read_value(nodes) == expected_value:
                    return
            warning_text = " ".join(n.get("text", "") for n in nodes
                                    if n.get("enabled", "true") == "true")
            if username and _username_unavailable_text(warning_text):
                raise TikTokUsernameUnavailable("Имя пользователя недоступно в TikTok", save_submitted=True)
            native_warning = re.search(
                r"(?:30\s*(?:дн|days?|jours?))" if username else
                r"(?:7\s*(?:дн|days?|jours?)|семь\s+дн|set nickname)", warning_text, re.I,
            )
            actions = [n for n in nodes if n.get("text") in _CONFIRM_LABELS
                       and n.get("enabled") == "true"]
            if (nickname or username) and native_warning and len(actions) == 1 and not confirmed:
                await self._native_tap(actions[0])
                confirmed = True
                continue
            # The seven-day warning is absent from some native hierarchies.
            # Locate its observed action, never a fixed screen coordinate.
            current = await self._screen()
            warning = re.search(r"(?:7\s*(?:дн|days?|jours?)|семь\s+дн|set nickname)",
                                current.text, re.I)
            action = (_username_confirmation_button(current) if username else
                      _name_confirmation_button(current) if nickname and warning else None)
            if action is not None and not confirmed:
                await self._screen_tap(*action.center)
                confirmed = True
            else:
                await asyncio.sleep(1)
        raise VMOSCloudError("TikTok не подтвердил сохранение поля профиля")

    async def update(self, *, expected_handle: str, nickname: str | None,
                     bio: str | None, username: str | None = None) -> None:
        await self.open_editor(expected_handle)
        if self._visual:
            if nickname:
                await self._change_visual("Имя", nickname)
            if bio:
                await self._change_visual("Описание", bio)
            if username and username.casefold() != expected_handle.strip().lstrip("@").casefold():
                await self._change_visual("Имя пользователя", username)
                await self.open_editor(username)
            return
        if nickname:
            await self._change("Имя", nickname, confirm_name=True)
        if bio:
            await self._change("Описание", bio)
        if username and username.casefold() != expected_handle.strip().lstrip("@").casefold():
            await self._change("Имя пользователя", username)
            # The handle is the identity used by subsequent phone actions.
            # Reopen the editor and read it back before the database is changed.
            await self.open_editor(username)

    async def bio_is_saved(self, expected_handle: str, value: str) -> bool:
        """Read the saved bio and exact owner without submitting it again."""
        from app.services.vmos_native_identity import native_editor_handle, native_editor_bio
        await self.open_editor(expected_handle)
        nodes = await self._native_nodes()
        actual = native_editor_handle(nodes)
        if actual is None:
            return False
        if actual != expected_handle.strip().lstrip("@").casefold():
            raise TikTokAccountMismatch(actual)
        return native_editor_bio(nodes) == value

    async def nickname_is_saved(self, expected_handle: str, value: str) -> bool:
        """Read the visible editor row without editing or accepting a popup."""
        await self.open_editor(expected_handle)
        if callable(getattr(self.vmos, "phone_command", None)):
            from app.services.vmos_native_identity import native_editor_handle, native_editor_nickname
            nodes = await self._native_nodes()
            actual = native_editor_handle(nodes)
            if actual:
                if actual != expected_handle.strip().lstrip("@").casefold():
                    raise TikTokAccountMismatch(actual)
                return native_editor_nickname(nodes) == value
        if self._visual:
            current = await self._screen()
            return any(
                line.text.strip().rstrip(" >›").strip() == value
                and 700 <= line.center[1] <= 1050 and line.left >= 500
                for line in current.lines
            )
        return False

    async def change_avatar(self, *, expected_handle: str, filename: str,
                            reference_image: bytes | None = None, before_save=None) -> None:
        """Choose a delivered image in TikTok, without publishing it as a story."""
        if not re.fullmatch(r"avatar-[0-9a-f]{32}\.(?:png|jpe?g|webp)", filename):
            raise ValueError("Недопустимое имя аватара")
        if reference_image is not None:
            from app.services.vmos_profile_avatar import apply_avatar
            await apply_avatar(self, expected_handle, reference_image, before_save=before_save)
            return
        await self.open_editor(expected_handle)
        if self._visual:
            await self._change_avatar_visual(expected_handle, filename)
            return
        photo = next((n for n in await self.nodes("Изменить фото")
                      if n.text == "Изменить фото"), None)
        if photo is None or photo.bounds[2] > 1080:
            raise VMOSCloudError("TikTok не открыл смену фото профиля")
        await self.tap(photo)
        # This native bottom sheet is missing from the accessibility tree on
        # the current VMOS build. Only the verified 1080x2400 layout is used.
        await self.vmos.phone_tap(self.pad_code, 540, 1980)
        await asyncio.sleep(1)
        gallery = await self.nodes("Все файлы")
        if not any(n.text == "Все файлы" for n in gallery):
            raise VMOSCloudError("TikTok не открыл галерею телефона")

        # TikTok's gallery uses the same oldest-first MediaStore order on this
        # build. Refuse large libraries rather than guessing an offscreen tile.
        query = ("content query --uri content://media/external/images/media "
                 "--projection _id:_display_name --sort '_id ASC'")
        result = await self.vmos.phone_command(self.pad_code, query)
        rows = re.findall(r"^Row: (\d+) _id=\d+, _display_name=([^\r\n]+)$",
                          result, flags=re.MULTILINE)
        if not rows or len(rows) > 15 or [int(row[0]) for row in rows] != list(range(len(rows))):
            raise VMOSCloudError("Не удалось безопасно определить положение аватара в галерее")
        matches = [int(index) for index, name in rows if name == filename]
        if len(matches) != 1:
            raise VMOSCloudError("Загруженный аватар не найден в галерее телефона")
        index = matches[0]
        await self.vmos.phone_tap(self.pad_code, 176 + (index % 3) * 364,
                                  428 + (index // 3) * 364)
        await asyncio.sleep(1)
        if any(n.text == "Все файлы" for n in await self.nodes("Все файлы")):
            raise VMOSCloudError("TikTok не открыл выбранное изображение")
        await self.vmos.phone_tap(self.pad_code, 985, 168)
        await asyncio.sleep(0.5)
        ok = next((n for n in await self.nodes("OK") if n.text == "OK" and n.enabled), None)
        if ok is None:
            raise VMOSCloudError("TikTok не подтвердил выбор изображения")
        await self.tap(ok)
        crop = await self.nodes("Обрезать")
        if not any(n.text == "Обрезать" for n in crop):
            raise VMOSCloudError("TikTok не открыл обрезку аватара")
        checkbox = next((n for n in await self.nodes("android.widget.CheckBox")
                         if n.kind == "android.widget.CheckBox"), None)
        if checkbox is None:
            raise VMOSCloudError("Не удалось проверить публикацию фото в историю")
        if checkbox.checked:
            await self.tap(checkbox)
            checkbox = next((n for n in await self.nodes("android.widget.CheckBox")
                             if n.kind == "android.widget.CheckBox"), None)
        if checkbox is None or checkbox.checked:
            raise VMOSCloudError("Не удалось отключить публикацию фото в историю")
        save = next((n for n in await self.nodes("Сохранить")
                     if n.text == "Сохранить" and n.enabled), None)
        if save is None:
            raise VMOSCloudError("TikTok не разрешил сохранить аватар без истории")
        await self.tap(save)
        for _ in range(10):
            await asyncio.sleep(2)
            if any(n.text == "Изменить фото" for n in await self.nodes("Изменить фото")):
                return
            handle = "@" + expected_handle.strip().lstrip("@")
            if any(n.text.casefold() == handle.casefold()
                   for n in await self.nodes(handle)):
                return
        raise VMOSCloudError("TikTok не подтвердил сохранение аватара")
