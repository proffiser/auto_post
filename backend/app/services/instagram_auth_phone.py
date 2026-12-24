"""Screen-checked login for one assigned Instagram package and Android user.

No challenge-solving and no account switching. Unknown UI stops the job.
"""

import asyncio, base64, binascii, re, socket, struct, time, zlib
import xml.etree.ElementTree as ET
from io import BytesIO
from PIL import Image
import pyotp
from app.core.config import settings
from app.services.onboarding_geo import OnboardingError
from app.services.vmos_phone_instagram import InstagramPhone

_clock_cache = None


def _ntp_offset(host):
    packet = bytearray(48)
    packet[0] = 0x23
    t1 = time.time()
    wire = int((t1 + 2208988800) * 2**32)
    struct.pack_into("!Q", packet, 40, wire)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(3)
        sock.connect((host, 123))
        sock.send(packet)
        received = sock.recv(512)
        t4 = time.time()
    if (
        len(received) < 48
        or received[0] & 7 != 4
        or received[0] >> 6 == 3
        or not 1 <= received[1] <= 15
        or received[24:32] != packet[40:48]
    ):
        raise OnboardingError("SERVER_TIME_UNVERIFIED")
    t2 = struct.unpack_from("!Q", received, 32)[0] / 2**32 - 2208988800
    t3 = struct.unpack_from("!Q", received, 40)[0] / 2**32 - 2208988800
    offset = ((t2 - t1) + (t3 - t4)) / 2
    if not 0 <= t4 - t1 - (t3 - t2) < 3:
        raise OnboardingError("SERVER_TIME_UNVERIFIED")
    return offset


async def verified_clock():
    global _clock_cache
    if _clock_cache and time.monotonic() - _clock_cache[0] < 300:
        return _clock_cache[1]
    for host in settings.instagram_ntp_servers.split(","):
        try:
            offset = await asyncio.to_thread(_ntp_offset, host.strip())
            if abs(offset) >= 5:
                raise OnboardingError("SERVER_TIME_DRIFT")
            _clock_cache = (time.monotonic(), offset)
            return offset
        except OnboardingError as exc:
            if exc.code == "SERVER_TIME_DRIFT":
                raise
        except (OSError, ValueError, struct.error):
            continue
    raise OnboardingError("SERVER_TIME_UNVERIFIED")


async def fresh_totp(secret, min_remaining=5):
    offset = await verified_clock()
    now = time.time() + offset
    remaining = 30 - now % 30
    if remaining <= min_remaining:
        await asyncio.sleep(remaining + 0.3)
        now = time.time() + offset
    return pyotp.TOTP(secret).at(now)


def screen_error(text):
    value = text.casefold()
    groups = [
        (
            "WRONG_PASSWORD",
            (
                "incorrect password",
                "wrong password",
                "неверный пароль",
                "falsches passwort",
                "mot de passe incorrect",
            ),
        ),
        (
            "INVALID_TOTP",
            (
                "code is incorrect",
                "incorrect code",
                "неверный код",
                "ungültiger code",
                "code incorrect",
            ),
        ),
        (
            "RATE_LIMITED",
            (
                "try again later",
                "too many attempts",
                "попробуйте позже",
                "слишком много попыток",
                "versuche es später",
            ),
        ),
        (
            "SECURITY_CHALLENGE",
            (
                "captcha",
                "recaptcha",
                "video selfie",
                "видеоселфи",
                "confirm your identity",
                "подтвердите личность",
                "suspicious login",
                "security check",
            ),
        ),
        (
            "EMAIL_VERIFICATION_REQUIRED",
            (
                "check your email",
                "sent to your email",
                "email confirmation",
                "проверьте электронную почту",
                "код на вашу почту",
            ),
        ),
        (
            "SMS_VERIFICATION_REQUIRED",
            (
                "text message",
                "sms code",
                "sent to your phone",
                "код из sms",
                "код из смс",
            ),
        ),
        (
            "DEVICE_APPROVAL_REQUIRED",
            (
                "another device",
                "другом устройстве",
                "approve login",
                "confirm it was you",
                "подтвердите вход",
            ),
        ),
        (
            "NETWORK_TIMEOUT",
            (
                "couldn't refresh feed",
                "could not connect",
                "нет подключения",
                "не удалось обновить ленту",
                "no internet connection",
            ),
        ),
    ]
    for code, needles in groups:
        if any(n in value for n in needles):
            return code
    return None


class InstagramLoginPhone(InstagramPhone):
    allow_permission_overlay = True

    async def nodes(self):
        try:
            raw = await self.vmos.phone_command(
                self.pad_code,
                "rm -f /sdcard/nerra-auth.xml /sdcard/nerra-auth.b64; "
                "if uiautomator dump --compressed /sdcard/nerra-auth.xml >/dev/null; then "
                "gzip -c /sdcard/nerra-auth.xml | base64 | tr -d '\\r\\n' > /sdcard/nerra-auth.b64; "
                "wc -c /sdcard/nerra-auth.b64; head -c 1800 /sdcard/nerra-auth.b64; fi",
            )
            # VMOS truncates taskResult at 2000 characters. A complete hierarchy
            # must be transported in bounded compressed chunks, never parsed
            # from a silently truncated XML prefix.
            if "<hierarchy" not in raw:
                header, _, chunk = raw.partition("\n")
                size = int(header.split()[0])
                if not 0 < size <= 64000:
                    raise ValueError()
                encoded = "".join(chunk.split())
                while len(encoded) < size:
                    chunk = await self.vmos.phone_command(
                        self.pad_code,
                        f"dd if=/sdcard/nerra-auth.b64 bs=1 skip={len(encoded)} count=1800 2>/dev/null",
                    )
                    if not chunk.strip():
                        raise ValueError()
                    encoded += "".join(chunk.split())
                if len(encoded) != size:
                    raise ValueError()
                decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                decoded = decoder.decompress(
                    base64.b64decode(encoded, validate=True), 2 * 1024 * 1024
                )
                if not decoder.eof:
                    raise ValueError()
                raw = decoded.decode("utf-8")
            start = raw.index("<?xml") if "<?xml" in raw else raw.index("<hierarchy")
            root = ET.fromstring(
                raw[start : raw.rfind("</hierarchy>") + len("</hierarchy>")]
            )
        except (
            ValueError,
            IndexError,
            UnicodeDecodeError,
            binascii.Error,
            zlib.error,
            ET.ParseError,
        ):
            raise OnboardingError("UI_TIMEOUT") from None
        finally:
            await self.vmos.phone_command(
                self.pad_code, "rm -f /sdcard/nerra-auth.xml /sdcard/nerra-auth.b64"
            )
        nodes = []
        pending = [(root, False)]
        while pending:
            node, disabled = pending.pop()
            disabled = disabled or node.get("enabled") == "false"
            if node.tag == "node" and node.get("package") in {
                self.package_name,
                "android",
                "com.android.permissioncontroller",
            }:
                attrs = dict(node.attrib)
                if disabled:
                    attrs["enabled"] = "false"
                nodes.append(attrs)
            pending.extend((child, disabled) for child in reversed(list(node)))
        if not nodes:
            raise OnboardingError("UI_TIMEOUT")
        return nodes

    @staticmethod
    def label(node):
        return " ".join(
            node.get(k, "") for k in ("text", "content-desc", "hint", "resource-id")
        ).casefold()

    async def tap_node(self, node):
        if node.get("enabled", "true") != "true":
            raise OnboardingError("UI_TIMEOUT")
        match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if not match:
            raise OnboardingError("UI_TIMEOUT")
        a, b, c, d = map(int, match.groups())
        if not getattr(self, "_input_size", None):
            raw = await self.vmos.phone_command(self.pad_code, "wm size")
            sizes = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", raw)
            if not sizes:
                raise OnboardingError("UI_DISPLAY_SIZE_UNVERIFIED")
            self._input_size = tuple(map(int, sizes[-1]))
        width, height = self._input_size
        if not 0 <= a < c <= width or not 0 <= b < d <= height:
            raise OnboardingError("UI_TIMEOUT")
        await self.vmos.phone_tap(
            self.pad_code, (a + c) // 2, (b + d) // 2, width=width, height=height
        )
        await asyncio.sleep(0.7)

    @staticmethod
    def find(nodes, *labels):
        # Compose can expose a disabled button and its enabled text as siblings.
        # Text inside that button's bounds must inherit the disabled state too.
        def rectangle(node):
            match = re.fullmatch(
                r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", "")
            )
            return tuple(map(int, match.groups())) if match else None

        inactive = [
            (n.get("package"), rectangle(n))
            for n in nodes
            if n.get("enabled") == "false" and n.get("clickable") == "true"
        ]

        def blocked(node):
            box = rectangle(node)
            return box is not None and any(
                package == node.get("package")
                and area is not None
                and area[0] <= box[0] < box[2] <= area[2]
                and area[1] <= box[1] < box[3] <= area[3]
                for package, area in inactive
            )

        for label in labels:
            matches = [
                n
                for n in nodes
                if label.casefold() in InstagramLoginPhone.label(n)
                and n.get("enabled", "true") == "true"
                and not blocked(n)
            ]
            if matches:
                matches.sort(
                    key=lambda n: (
                        n.get("clickable") != "true",
                        n.get("text", "").casefold() != label.casefold()
                        and n.get("content-desc", "").casefold() != label.casefold()
                        and n.get("resource-id", "").split("/")[-1] != label,
                    )
                )
                return matches[0]
        return None

    async def fill(self, node, value, *, numeric=False):
        if numeric and not re.fullmatch(r"[0-9]{6}", value):
            raise OnboardingError("UI_TIMEOUT")
        await self.tap_node(node)
        if node.get("text"):
            # Select-all is not reliable in Android numeric/password inputs.
            # Move to the end and clear the observed value with bounded deletes.
            deletes = " ".join(["67"] * min(514, len(node["text"]) + 2))
            await self.vmos.phone_command(
                self.pad_code, "input keyevent 123; input keyevent " + deletes
            )
        if numeric:
            # VMOS inputText can report success while leaving numeric inputs
            # empty. Android digit key injection works for the TOTP field.
            await self.vmos.phone_command(self.pad_code, "input text " + value)
        else:
            await self.vmos.phone_input_text(self.pad_code, value)

    async def popups(self, nodes):
        text = " ".join(n.get("text", "") for n in nodes).casefold()
        target = None
        if self.find(nodes, "language_pack_loading_failed_message"):
            target = self.find(nodes, "use_english_button")
        elif any(
            s in text
            for s in (
                "save your login",
                "save login info",
                "сохранить данные",
                "anmeldeinformationen speichern",
                "enregistrer vos informations",
            )
        ):
            target = self.find(
                nodes,
                "save button",
                "save_login",
                "сохранить",
                "speichern",
                "enregistrer",
                "save",
            )
        elif any(
            s in text
            for s in (
                "notifications",
                "уведомления",
                "contacts",
                "контакты",
                "контакт",
                "suggested accounts",
                "finish setting up",
                "complete your profile",
                "завершите настройку",
                "новые функции",
                "benachrichtigungen",
                "kontakte",
            )
        ):
            target = self.find(
                nodes,
                "not now",
                "не сейчас",
                "jetzt nicht",
                "plus tard",
                "skip",
                "пропустить",
                "не синхронизировать",
                "permission_deny_and_dont_ask_again_button",
                "permission_deny_button",
                "не разрешать",
                "запретить",
                "don't allow",
                "deny_button",
            )
        elif any(
            s in text
            for s in ("terms", "условия", "new feature", "suggested", "empfohlen")
        ):
            target = self.find(
                nodes, "continue", "продолжить", "weiter", "continuer", "done", "готово"
            )
        elif any(
            s in text
            for s in (
                "упростили навигацию",
                "swipe for easier access",
                "simplified navigation",
            )
        ):
            target = self.find(
                nodes,
                "continue",
                "продолжить",
                "next",
                "далее",
                "got it",
                "понятно",
                "done",
                "готово",
                "start",
                "начать",
            )
            if target is None:
                # This optional Reels navigation tour is already authenticated.
                # Back dismisses the tour; it must never be used on TOTP inputs.
                await self.vmos.phone_command(self.pad_code, "input keyevent 4")
                await asyncio.sleep(0.7)
                return True
        if target:
            await self.tap_node(target)
            return True
        return False

    async def login(
        self, password, totp_secret, step, retry_totp=False, resume_totp=False
    ):
        await self._open_app()
        entered = False
        submitted_totp = False
        language_step = None
        for attempt in range(35):
            nodes = await self.nodes()
            for resource, event in (
                ("language_pack_loading_failed_message", "APP_LANGUAGE_FALLBACK"),
                ("language_pack_loading_message", "APP_LANGUAGE_LOADING"),
            ):
                if self.find(nodes, resource) and language_step != event:
                    await step(event)
                    language_step = event
            text = " ".join(n.get("text", "") for n in nodes)
            if error := screen_error(text):
                if not (error == "INVALID_TOTP" and retry_totp and not submitted_totp):
                    raise OnboardingError(error)
            if await self.popups(nodes):
                continue
            # Any logged-in navigation leads to exact identity validation,
            # never to account switching or entering another password over it.
            if self.find(
                nodes,
                "tab_avatar",
                "profile_tab",
                "edit profile",
                "редактировать профиль",
                "profil bearbeiten",
                "modifier le profil",
            ):
                return entered or submitted_totp
            edits = [n for n in nodes if n.get("class") == "android.widget.EditText"]
            totp_screen = any(
                k in text.casefold()
                for k in (
                    "authentication app",
                    "authenticator",
                    "приложения для аутентификации",
                    "приложении для аутентификации",
                    "authentifizierungs",
                    "application d’authentification",
                    "application d'authentification",
                )
            )
            if totp_screen and edits:
                if (
                    not entered
                    and not resume_totp
                    and not re.search(
                        r"(?<![a-z0-9._])"
                        + re.escape(self.handle.casefold())
                        + r"(?![a-z0-9._])",
                        text.casefold(),
                    )
                ):
                    raise OnboardingError("TOTP_IDENTITY_UNVERIFIED")
                if submitted_totp:
                    await asyncio.sleep(1)
                    continue
                await step("WAITING_TOTP")
                # VMOS UI/input round trips consume much of a 30-second window.
                code = await fresh_totp(totp_secret, min_remaining=20)
                await step("SUBMITTING_TOTP")
                await self.fill(edits[0], code, numeric=True)
                nodes = await self.nodes()
                current_text = " ".join(n.get("text", "") for n in nodes).casefold()
                if not any(
                    token in current_text for token in ("authenti", "аутентификац")
                ):
                    raise OnboardingError("UI_TIMEOUT")
                button = self.find(
                    nodes,
                    "confirm",
                    "подтвердить",
                    "continue",
                    "продолжить",
                    "log in",
                    "войти",
                    "verify",
                    "submit",
                    "отправить",
                    "далее",
                    "next",
                    "bestätigen",
                    "weiter",
                    "confirmer",
                )
                if not button:
                    raise OnboardingError("UI_TIMEOUT")
                await self.tap_node(button)
                submitted_totp = True
                continue
            if edits and any(
                k in text.casefold()
                for k in (
                    "security code",
                    "verification code",
                    "login code",
                    "код безопасности",
                    "код подтверждения",
                )
            ):
                raise OnboardingError("SECURITY_CHALLENGE")
            if not entered:
                password_field = next(
                    (
                        n
                        for n in edits
                        if n.get("password") == "true"
                        or any(
                            k in self.label(n)
                            for k in ("password", "пароль", "passwort", "mot de passe")
                        )
                    ),
                    None,
                )
                username_field = next(
                    (
                        n
                        for n in edits
                        if n is not password_field and n.get("password") != "true"
                    ),
                    None,
                )
                if username_field and password_field:
                    await step("ENTER_USERNAME")
                    await self.fill(username_field, self.handle)
                    # Opening the keyboard can move the form. Refresh bounds
                    # and confirm the focused input before entering a password.
                    nodes = await self.nodes()
                    edits = [
                        n for n in nodes if n.get("class") == "android.widget.EditText"
                    ]
                    if not any(
                        n.get("text", "").strip().casefold() == self.handle.casefold()
                        for n in edits
                    ):
                        raise OnboardingError("UI_TIMEOUT")
                    password_field = next(
                        (
                            n
                            for n in edits
                            if n.get("password") == "true"
                            or any(
                                k in self.label(n)
                                for k in (
                                    "password",
                                    "пароль",
                                    "passwort",
                                    "mot de passe",
                                )
                            )
                        ),
                        None,
                    )
                    if password_field is None:
                        raise OnboardingError("UI_TIMEOUT")
                    await step("ENTER_PASSWORD")
                    await self.fill(password_field, password)
                    # Close the keyboard before locating a submit control.
                    await self.vmos.phone_command(self.pad_code, "input keyevent 4")
                    nodes = await self.nodes()
                    button = self.find(
                        nodes,
                        "login_button",
                        "log in",
                        "войти",
                        "anmelden",
                        "se connecter",
                    )
                    if not button:
                        raise OnboardingError("UI_TIMEOUT")
                    await step("LOGGING_IN")
                    await self.tap_node(button)
                    entered = True
                    continue
                button = self.find(
                    nodes,
                    "log into another account",
                    "i already have an account",
                    "already have an account",
                    "already have a profile",
                    "у меня уже есть профиль",
                    "у меня уже есть аккаунт",
                    "log in",
                    "войти",
                    "anmelden",
                    "se connecter",
                )
                if button:
                    await self.tap_node(button)
                    continue
            await asyncio.sleep(1)
        raise OnboardingError("UI_TIMEOUT")

    async def _validate_accessible_session(self, step):
        # Finish optional first-login prompts (including Save Login Info)
        # before force-stop, so validation measures a committed session.
        await self._open_app()
        for _ in range(12):
            nodes = await self.nodes()
            if error := screen_error(" ".join(n.get("text", "") for n in nodes)):
                raise OnboardingError(error)
            if not await self.popups(nodes):
                break
        await step("RESTART_APP")
        await self.vmos.phone_command(
            self.pad_code,
            f"am force-stop --user {self.android_user_id} {self.package_name}",
        )
        await self._open_app()
        await step("SESSION_VALIDATION")
        for _ in range(8):
            nodes = await self.nodes()
            if error := screen_error(" ".join(n.get("text", "") for n in nodes)):
                raise OnboardingError(error)
            if await self.popups(nodes):
                continue
            if self.find(
                nodes,
                "edit profile",
                "редактировать профиль",
                "profil bearbeiten",
                "modifier le profil",
            ):
                break
            profile = self.find(
                nodes,
                "tab_avatar",
                "profile_tab",
                "profile button",
                "профиль",
                "profil",
            )
            if profile:
                await self.tap_node(profile)
            else:
                await asyncio.sleep(1)
        nodes = await self.nodes()
        owner = self.find(
            nodes,
            "edit profile",
            "редактировать профиль",
            "profil bearbeiten",
            "modifier le profil",
        )
        if not owner:
            raise OnboardingError("PROFILE_LOAD_FAILED")
        # Require an exact header identity on the owner profile. A feed caption
        # or a username in suggested accounts cannot serve as session proof.
        headers = [
            n
            for n in nodes
            if n.get("resource-id", "").split("/")[-1]
            in {
                "action_bar_title",
                "username",
                "profile_header_username",
                "profile_username",
            }
        ]
        if not any(
            n.get("text", "").strip().lstrip("@").casefold() == self.handle.casefold()
            for n in headers
        ):
            raise OnboardingError("SESSION_USERNAME_MISMATCH")
        await step("PROFILE_LOAD_OK")
        home = self.find(nodes, "feed_tab", "home_tab", "home button", "главная")
        if not home:
            raise OnboardingError("FEED_LOAD_FAILED")
        await self.tap_node(home)
        for _ in range(5):
            nodes = await self.nodes()
            if error := screen_error(" ".join(n.get("text", "") for n in nodes)):
                raise OnboardingError(error)
            if self.find(nodes, "feed_item", "media_container", "row_feed"):
                await step("FEED_LOAD_OK")
                return {
                    "username": self.handle,
                    "restarted": True,
                    "sessionValid": True,
                    "profileLoadOk": True,
                    "feedLoadOk": True,
                }
            await asyncio.sleep(1)
        raise OnboardingError("FEED_LOAD_FAILED")

    async def validate_session(self, step):
        try:
            return await self._validate_accessible_session(step)
        except OnboardingError as exc:
            if exc.code not in {
                "UI_TIMEOUT",
                "PROFILE_LOAD_FAILED",
                "FEED_LOAD_FAILED",
            }:
                raise
        # Some supported Instagram builds omit profile text from accessibility.
        # Reuse the project's existing, guarded OCR on the known phone layout;
        # credential entry never falls back to guessed coordinates.
        await step("RESTART_APP")
        await self.vmos.phone_command(
            self.pad_code,
            f"am force-stop --user {self.android_user_id} {self.package_name}",
        )
        await self._open_app()
        current = await self._screen()
        if not current.image:
            raise OnboardingError("UI_TIMEOUT")
        with Image.open(BytesIO(current.image)) as image:
            if image.size != (1080, 2400):
                raise OnboardingError("UI_UNSUPPORTED")
        if error := screen_error(current.text):
            raise OnboardingError(error)
        if not self._owner_profile(current):
            await self._tap(970, 2200)
            current = await self._screen()
        if not self._owner_profile(current):
            raise OnboardingError("PROFILE_LOAD_FAILED")
        if (self._profile_handle(current) or "").casefold() != self.handle.casefold():
            raise OnboardingError("SESSION_USERNAME_MISMATCH")
        await step("SESSION_VALIDATION")
        await step("PROFILE_LOAD_OK")
        await self._tap(70, 2200)
        for _ in range(5):
            current = await self._screen()
            if error := screen_error(current.text):
                raise OnboardingError(error)
            loaded = current.find("Instagram", max_y=300) and any(
                current.find(label, min_y=400)
                for label in (
                    "Liked by",
                    "View all",
                    "Нравится",
                    "комментар",
                    "Gefällt",
                    "J’aime",
                    "Комментарии",
                )
            )
            if loaded:
                await step("FEED_LOAD_OK")
                return {
                    "username": self.handle,
                    "restarted": True,
                    "sessionValid": True,
                    "profileLoadOk": True,
                    "feedLoadOk": True,
                }
            await asyncio.sleep(1)
        raise OnboardingError("FEED_LOAD_FAILED")
