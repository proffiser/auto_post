"""Label-driven TikTok auth. No coordinate guesses, account switches or challenges."""

import asyncio
import re
from app.services.instagram_auth_phone import InstagramLoginPhone
from app.services.onboarding_geo import OnboardingError

RATE = (
    "too many attempts",
    "maximum number of attempts",
    "too many requests",
    "try again later",
    "слишком много попыток",
    "слишком много запросов",
    "повторите попытку позже",
)
LOGIN = ("log in", "войти", "se connecter")
LOGIN_LINK = ("already have an account? log in", "уже есть аккаунт? войти",
              "already have an account? login")
SIGNUP_TITLE = ("sign up for tiktok", "зарегистрироваться в tiktok")
METHOD = (
    "use phone / email / username",
    "use phone or email",
    "телефон / почта / имя пользователя",
    "телефон / почта / логин",
    "использовать телефон или адрес эл. почты",
    "введите телефон/эл. почту/имя пользователя",
    "введите телефон / почту / имя пользователя",
)
EMAIL_TAB = (
    "email / username",
    "email/username",
    "почта / имя пользователя",
    "почта / логин",
    "адрес эл. почты / имя пользователя",
)
EMAIL_OPTIONS = ("email code", "send code to email", "email", "код по почте",
                 "электронная почта", "код на почту", "эл. адрес", "эл. почта",
                 "адрес электронной почты")
EMAIL_ADDRESS = re.compile(r"[A-Za-z0-9._*•+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
NEXT = ("continue", "продолжить", "next", "далее", "confirm", "подтвердить")
PROFILE = ("profile", "профиль", "profil")
EDIT = (
    "edit profile",
    "редактировать профиль",
    "изменить профиль",
    "modifier le profil",
)


def is_login_chooser(screen):
    """Recognize the observed Russian chooser when TikTok exposes no UI labels.

    This proves a logged-out screen only; it never authorizes an OCR tap or READY.
    """
    labels = [(re.sub(r"\s+", " ", line.text).strip().casefold(), line.top) for line in screen.lines]
    titles = [y for text, y in labels if text == "войти в tiktok"]
    methods = [y for text, y in labels if "введите телефон/эл. почту/имя" in text]
    facebook = [y for text, y in labels if text == "продолжить с facebook"]
    google = [y for text, y in labels if text == "продолжить с google"]
    return all(len(items) == 1 for items in (titles, methods, facebook, google)) and titles[0] < methods[0] < facebook[0] < google[0]


def screen_error(text, phase="PASSWORD_LOGIN"):
    value = text.casefold()
    groups = [
        ("ACCOUNT_BANNED", ("account has been banned", "account is banned", "аккаунт заблокирован навсегда")),
        ("ACCOUNT_DEACTIVATED", ("account is deactivated", "reactivate your account", "аккаунт деактивирован")),
        ("BIRTHDAY_REQUIRED", ("enter your birthday", "when's your birthday", "укажите дату рождения", "дата вашего рождения")),
        ("PASSKEY_REQUIRED", ("use passkey", "sign in with a passkey", "войти с ключом доступа")),
        ("AUTHENTICATOR_REQUIRED", ("authenticator code", "authentication app", "код из приложения-аутентификатора")),
        ("FRIEND_VERIFICATION_REQUIRED", ("friend verification", "ask your friends to verify", "проверка через друзей")),
        ("SECURITY_REASON_BLOCK", ("for security reasons", "из соображений безопасности")),
        (
            "CAPTCHA",
            (
                "captcha",
                "verify you're human",
                "drag the slider",
                "rotate the puzzle",
                "перетащите ползунок",
                "подтвердите, что вы человек",
            ),
        ),
        (
            "DEVICE_APPROVAL_REQUIRED",
            (
                "confirm on another device",
                "approve on another device",
                "подтвердите на другом устройстве",
            ),
        ),
        (
            "PHONE_VERIFICATION_REQUIRED",
            (
                "verify your phone",
                "enter sms code",
                "phone verification",
                "подтвердите номер телефона",
                "код из sms",
            ),
        ),
        (
            "IDENTITY_VERIFICATION_REQUIRED",
            (
                "verify your identity",
                "подтвердите, что это действительно вы",
                "video selfie",
                "подтвердите личность",
                "видеоселфи",
            ),
        ),
        (
            "SECURITY_CHALLENGE",
            (
                "security challenge",
                "security check",
                "проверка безопасности",
                "additional verification",
                "дополнительная проверка",
            ),
        ),
    ]
    for code, needles in groups:
        if any(needle in value for needle in needles):
            return code
    if any(needle in value for needle in RATE):
        return {
            "PASSWORD_LOGIN": "PASSWORD_RATE_LIMITED",
            "RECOVERY": "AUTH_RATE_LIMITED",
            "OTP": "OTP_RATE_LIMITED",
        }[phase]
    if any(
        s in value
        for s in (
            "incorrect password",
            "incorrect account or password",
            "wrong password",
            "неверный пароль",
            "неправильный пароль",
            "неверная учетная запись или пароль",
            "неверная учётная запись или пароль",
        )
    ):
        return "WRONG_PASSWORD"
    if any(
        s in value
        for s in (
            "verification failed",
            "не удалось пройти проверку",
            "ошибка проверки",
        )
    ):
        return "VERIFICATION_FAILED"
    if any(
        s in value
        for s in (
            "invalid code",
            "incorrect code",
            "неверный код",
            "недействительный код",
            "code expired",
            "срок действия кода истек",
        )
    ):
        return "INVALID_OTP"
    return None


def masked_email_matches(value, email):
    value, email = value.casefold().strip(), email.casefold().strip()
    if value == email:
        return True
    if "@" not in value or "@" not in email:
        return False
    local, domain = value.rsplit("@", 1)
    actual, actual_domain = email.rsplit("@", 1)
    if domain != actual_domain or not local or not re.search(r"[^*•]", local):
        return False
    pattern = "".join(".*" if char in "*•" else re.escape(char) for char in local)
    return bool(re.fullmatch(pattern, actual))


class TikTokLoginPhone(InstagramLoginPhone):
    def __init__(
        self,
        vmos,
        pad_code,
        handle,
        *,
        android_user_id=0,
        package_name="com.zhiliaoapp.musically",
    ):
        super().__init__(
            vmos,
            pad_code,
            handle,
            android_user_id=android_user_id,
            package_name=package_name,
        )
        self.last_nodes = []

    async def _open_app(self):
        # Start/switch the assigned Android user before resolving its launcher.
        # A stopped secondary user reports no launcher until it is activated.
        from app.services.vmos_android_profiles import open_profile
        await open_profile(self.vmos, self.pad_code, self.android_user_id, self.package_name)

    async def read(self, phase="PASSWORD_LOGIN", *, allow_result=False):
        # Native/WebView navigation can briefly expose only a FrameLayout.
        # Wait for labels or inputs, without tapping the empty container.
        for attempt in range(4):
            nodes = await self.nodes()
            self.last_nodes = nodes
            if self.edits(nodes) or any(
                n.get(key, "").strip()
                for n in nodes for key in ("text", "content-desc", "hint")
            ):
                break
            if attempt < 3:
                await asyncio.sleep(0.5)
        text = " ".join(
            self.label(n) for n in nodes if n.get("class") != "android.widget.EditText"
        )
        error = screen_error(text, phase)
        # TikTok's email-code WebView is also titled "Verify your identity".
        # An email destination plus an actual code input distinguishes it
        # from a hard identity challenge; the destination is verified before use.
        if (error == "IDENTITY_VERIFICATION_REQUIRED"
                and not any(value in text for value in ("video selfie", "видеоселфи"))
                and (self.code_visible(nodes) or self.email_option(nodes))
                and EMAIL_ADDRESS.search(text)):
            error = None
        if error and not (
            allow_result
            and error
            in {
                "PASSWORD_RATE_LIMITED",
                "WRONG_PASSWORD",
                "VERIFICATION_FAILED",
                "INVALID_OTP",
            }
        ):
            raise OnboardingError(error)
        return nodes, error

    @staticmethod
    def control(nodes, *labels):
        # Navigation labels must be exact; "Log in" must not select sign-up text.
        for label in labels:
            candidates = [
                n
                for n in nodes
                if n.get("class") != "android.widget.EditText"
                and any(
                    n.get(k, "").strip().casefold() == label.casefold()
                    for k in ("text", "content-desc")
                )
            ]
            found = InstagramLoginPhone.find(candidates, label)
            if found:
                return found
        return None

    @staticmethod
    def email_option(nodes):
        # Some native builds combine the method and masked destination in
        # one button: "Эл. адрес r***5@hotmail.com". Match the method exactly
        # after removing the single email, never by arbitrary substring.
        candidates = []
        for n in nodes:
            if n.get("class") == "android.widget.EditText":
                continue
            for key in ("text", "content-desc"):
                value = re.sub(r"\s+", " ", n.get(key, "")).strip()
                addresses = EMAIL_ADDRESS.findall(value)
                label = EMAIL_ADDRESS.sub("", value).strip(" :").casefold()
                if len(addresses) <= 1 and label in EMAIL_OPTIONS:
                    if n.get("enabled", "true") == "true" and (
                        n.get("class") == "android.widget.Button" or n.get("clickable") == "true"
                    ):
                        candidates.append(n)
        return candidates[0] if candidates else None

    @staticmethod
    def control_present(nodes, *labels):
        """Recognize a form's disabled CTA without authorizing a tap."""
        expected = {label.casefold() for label in labels}
        return any(
            n.get("class") != "android.widget.EditText"
            and any(n.get(key, "").strip().casefold() in expected
                    for key in ("text", "content-desc"))
            for n in nodes
        )

    @staticmethod
    def edits(nodes):
        return [
            n
            for n in nodes
            if n.get("class") == "android.widget.EditText"
            and n.get("enabled", "true") == "true"
        ]

    def owner(self, nodes):
        setup_owner = self.control(nodes, "Добавить описание", "Add bio") and self.control(
            nodes, "Меню профиля", "Profile menu"
        )
        # New native layout uses an unlabelled pencil instead of Edit profile.
        # Private videos and Favorites alongside Profile menu are owner-only
        # controls; a username in a visitor profile/feed is still insufficient.
        native_owner = (
            self.control(nodes, "Меню профиля", "Profile menu")
            and self.control(nodes, "Приватные видео", "Private videos")
            and self.control(nodes, "Избранное", "Favorites")
            and any(
                n.get("resource-id", "").startswith(self.package_name + ":id/")
                and re.fullmatch(r"@[A-Za-z0-9._]{2,24}", n.get("text", "").strip())
                for n in nodes
            )
        )
        if not self.control(nodes, *EDIT) and not setup_owner and not native_owner:
            return None
        # Only the owner profile, never a feed caption or suggested account.
        headers = []
        for n in nodes:
            text = n.get("text", "").strip()
            bounds = re.findall(r"\d+", n.get("bounds", ""))
            if len(bounds) != 4 or int(bounds[1]) > 750:
                continue
            if re.fullmatch(r"@[A-Za-z0-9._]{2,24}", text):
                headers.append(text[1:].casefold())
            elif n.get("resource-id", "").split("/")[-1] in {
                "profile_username",
                "unique_id",
                "user_unique_id",
            } and re.fullmatch(r"[A-Za-z0-9._]{2,24}", text):
                headers.append(text.casefold())
        if len(set(headers)) != 1:
            raise OnboardingError("SESSION_IDENTITY_UNVERIFIED")
        return headers[0]

    async def popups(self, nodes):
        text = " ".join(self.label(n) for n in nodes)
        guide = any(
            n.get('resource-id') in {
                self.package_name + ':id/tv_strengthen_swipe_up_guide',
                self.package_name + ':id/put',
            }
            and n.get('text', '').strip().casefold() in {
                'чтобы увидеть больше, проведите вверх', 'swipe up to see more',
            } for n in nodes
        )
        if (guide and not getattr(self, '_feed_guide_dismissed', False)
                and self.control(nodes, *PROFILE) and self.control(nodes, 'home', 'главная', 'accueil')):
            from app.services.vmos_android_profiles import foreground_profile
            if await foreground_profile(self.vmos, self.pad_code, self.package_name) != self.android_user_id:
                raise OnboardingError('APP_INSTANCE_ERROR')
            if not getattr(self, '_input_size', None):
                raw = await self.vmos.phone_command(self.pad_code, 'wm size')
                sizes = re.findall(r'(?:Physical|Override) size:\s*(\d+)x(\d+)', raw)
                if not sizes:
                    raise OnboardingError('UI_DISPLAY_SIZE_UNVERIFIED')
                self._input_size = tuple(map(int, sizes[-1]))
            width, height = self._input_size
            if not (0 < width <= 8192 and 0 < height <= 8192):
                raise OnboardingError('UI_DISPLAY_SIZE_UNVERIFIED')
            self._feed_guide_dismissed = True
            await self.vmos.phone_command(self.pad_code,
                f'input swipe {width//2} {height*3//4} {width//2} {height*2//5} 350')
            await asyncio.sleep(1)
            return True
        live_preview = any(
            n.get('resource-id') == self.package_name + ':id/long_press_layout'
            and n.get('content-desc', '').strip().casefold() in {'стрим', 'live'}
            for n in nodes
        ) and any(
            n.get('resource-id') == self.package_name + ':id/eg8'
            and n.get('text', '').strip().casefold() in {'сейчас в эфире', 'live now'}
            for n in nodes
        )
        if (live_preview and not getattr(self, '_live_preview_skipped', False)
                and self.control(nodes, *PROFILE)
                and self.control(nodes, 'home', 'главная')
                and self.control(nodes, 'for you', 'рекомендации', 'для вас')):
            from app.services.vmos_android_profiles import foreground_profile
            if await foreground_profile(self.vmos, self.pad_code, self.package_name) != self.android_user_id:
                raise OnboardingError('APP_INSTANCE_ERROR')
            raw = await self.vmos.phone_command(self.pad_code, 'wm size')
            sizes = re.findall(r'(?:Physical|Override) size:\s*(\d+)x(\d+)', raw)
            if not sizes:
                raise OnboardingError('UI_DISPLAY_SIZE_UNVERIFIED')
            width, height = map(int, sizes[-1])
            if not (0 < width <= 8192 and 0 < height <= 8192):
                raise OnboardingError('UI_DISPLAY_SIZE_UNVERIFIED')
            self._live_preview_skipped = True
            await self.vmos.phone_command(self.pad_code,
                f'input swipe {width//2} {height*3//4} {width//2} {height*2//5} 350')
            await asyncio.sleep(1)
            return True
        history_notice = any(
            n.get('resource-id', '').startswith(self.package_name + ':id/')
            and n.get('text', '').strip().casefold() in {
                'история просмотров включена', 'profile view history is on',
            } for n in nodes
        )
        if history_notice:
            # A first-run notice about the existing setting. Keep its toggle
            # unchanged; never confuse an arbitrary Save button with this UI.
            save = self.control(nodes, 'save', 'сохранить')
            if save:
                await self.tap_node(save)
                return True
        if any(s in text for s in ("save login", "сохранить данные")):
            target = self.control(nodes, "save", "сохранить", "yes", "да")
            if target:
                await self.tap_node(target)
                return True
        if any(
            s in text
            for s in (
                "notifications",
                "уведомлен",
                "sync contacts",
                "синхронизац",
                "save login",
                "сохранить данные",
            )
        ):
            target = self.control(
                nodes,
                "not now",
                "не сейчас",
                "skip",
                "пропустить",
                "don't allow",
                "не разрешать",
                "запретить",
            )
            if target:
                await self.tap_node(target)
                return True
        return False

    def login_visible(self, nodes):
        return bool(
            self.control(nodes, *LOGIN, *LOGIN_LINK, *METHOD)
            or any(n.get("password") == "true" for n in self.edits(nodes))
            or (self.code_visible(nodes) and any(
                n.get("resource-id") == self.package_name + ":id/g9z"
                and n.get("text", "").strip().casefold() in {"войти с паролем", "log in with password"}
                for n in nodes
            ))
        )

    async def inspect_session(self):
        for _ in range(5):
            nodes, result = await self.read(allow_result=True)
            if result in {"VERIFICATION_FAILED", "INVALID_OTP"}:
                dismiss = self.control(nodes, "ok", "got it", "понятно", "ок")
                if dismiss:
                    await self.tap_node(dismiss)
                    continue
            if await self.popups(nodes):
                continue
            owner = self.owner(nodes)
            if owner:
                if owner != self.handle.casefold():
                    raise OnboardingError("SESSION_ACCOUNT_MISMATCH")
                return True
            if self.login_visible(nodes):
                return False
            if result in {"PASSWORD_RATE_LIMITED", "WRONG_PASSWORD"} and self.control(
                nodes,
                "need help?",
                "нужна помощь?",
                "forgot password?",
                "забыли пароль?",
            ):
                return False
            profile = self.control(nodes, *PROFILE)
            if profile:
                await self.tap_node(profile)
                continue
            raise OnboardingError("UNKNOWN_SCREEN")
        raise OnboardingError("UNKNOWN_SCREEN")

    async def existing_session(self):
        await self._open_app()
        try:
            return await self.inspect_session()
        except OnboardingError as exc:
            if exc.code != "UNKNOWN_SCREEN" or self.edits(self.last_nodes):
                raise
            from app.services.vmos_screen import screen
            try:
                observed = await screen(self.vmos, self.pad_code)
            except Exception:
                raise exc from None
            if error := screen_error(observed.text):
                raise OnboardingError(error)
            if is_login_chooser(observed):
                return False
            raise

    async def visual_login_method(self):
        """Select only the observed logged-out chooser, never an unknown UI."""
        if getattr(self, "_visual_login_selected", False) or not callable(getattr(self.vmos, "screenshot", None)):
            return False
        from app.services.vmos_android_profiles import foreground_profile
        from app.services.vmos_screen import screen
        if await foreground_profile(self.vmos, self.pad_code, self.package_name) != self.android_user_id:
            raise OnboardingError("APP_INSTANCE_ERROR")
        observed = await screen(self.vmos, self.pad_code)
        if error := screen_error(observed.text):
            raise OnboardingError(error)
        if not is_login_chooser(observed):
            return False
        line = next(line for line in observed.lines if "введите телефон/эл. почту/имя" in line.text.casefold())
        if not (0 <= line.left < line.right <= 1080 and 0 <= line.top < line.bottom <= 2400):
            return False
        self._visual_login_selected = True
        await self.vmos.phone_tap(self.pad_code, *line.center, width=1080, height=2400)
        # Read a fresh frame after this single labelled action. No second tap
        # on an unchanged chooser and no clicks on arbitrary following screens.
        for _ in range(4):
            await asyncio.sleep(0.7)
            after = await screen(self.vmos, self.pad_code)
            if error := screen_error(after.text):
                raise OnboardingError(error)
            if not is_login_chooser(after) and any(label in after.text.casefold()
                    for label in ("номер телефона", "почта /", "почта/", "phone number", "email /", "email/")):
                return True
        raise OnboardingError("UNKNOWN_SCREEN")

    async def password_login(self, password, before_submit):
        submitted = False
        identifier_submitted = False
        for _ in range(16):
            nodes, result = await self.read(allow_result=True)
            if result:
                return result
            if self.owner(nodes):
                return "SUCCESS"
            if submitted:
                if self.code_visible(nodes) or (
                    self.email_option(nodes)
                    and EMAIL_ADDRESS.search(" ".join(self.label(n) for n in nodes))
                ):
                    return "EMAIL_CODE_REQUIRED"
                # No second password tap, even if an unchanged form remains.
                if self.control(nodes, *PROFILE):
                    return "SUCCESS"
                await asyncio.sleep(1)
                continue
            # Native TikTok marks its OTP EditText as password=true as well.
            # Recognize the code screen before selecting any password field.
            if self.code_visible(nodes):
                destinations = EMAIL_ADDRESS.findall(" ".join(self.label(n) for n in nodes))
                password_option = self.control(nodes, "войти с паролем", "log in with password")
                if (EMAIL_ADDRESS.fullmatch(self.handle)
                        and {address.casefold() for address in destinations} == {self.handle.casefold()}
                        and password_option
                        and password_option.get("resource-id") == self.package_name + ":id/g9z"):
                    identifier_submitted = True
                    await self.tap_node(password_option)
                    continue
                raise OnboardingError("OTP_REQUEST_UNVERIFIED")
            fields = self.edits(nodes)
            password_field = next(
                (
                    n
                    for n in fields
                    if n.get("password") == "true"
                    or any(s in self.label(n) for s in ("password", "пароль"))
                ),
                None,
            )
            if password_field:
                username = next((n for n in fields if n is not password_field), None)
                if username:
                    await self.fill(username, self.handle)
                    nodes, _ = await self.read()
                    fields = self.edits(nodes)
                    if not any(
                        n.get("text", "").strip().casefold() == self.handle.casefold()
                        for n in fields
                    ):
                        raise OnboardingError("UI_TIMEOUT")
                    password_field = next(
                        (
                            n
                            for n in fields
                            if n.get("password") == "true"
                            or any(s in self.label(n) for s in ("password", "пароль"))
                        ),
                        None,
                    )
                else:
                    # One-field password screens need an explicit account identity.
                    if not identifier_submitted and not self.control(nodes, self.handle, "@" + self.handle):
                        raise OnboardingError("SESSION_IDENTITY_UNVERIFIED")
                if password_field is None:
                    raise OnboardingError("UNKNOWN_SCREEN")
                await self.fill(password_field, password)
                nodes, _ = await self.read()
                button = self.control(nodes, *LOGIN, *NEXT)
                if not button:
                    raise OnboardingError("UNKNOWN_SCREEN")
                await before_submit()
                submitted = True
                await self.tap_node(button)
                continue
            if len(fields) == 1 and (
                any(label in self.label(fields[0])
                    for label in ("username", "email", "пользовател", "почт", "логин"))
                or (fields[0].get('resource-id') == self.package_name + ':id/g_n'
                    and self.control(nodes, *EMAIL_TAB) and self.control(nodes, *LOGIN))
            ) and self.control_present(nodes, *NEXT):
                if identifier_submitted:
                    await asyncio.sleep(1)
                    continue
                await self.fill(fields[0], self.handle)
                nodes, _ = await self.read()
                if not any(n.get("text", "").strip().casefold() == self.handle.casefold()
                           for n in self.edits(nodes)):
                    raise OnboardingError("SESSION_IDENTITY_UNVERIFIED")
                target = self.control(nodes, *NEXT)
                if not target:
                    raise OnboardingError("UI_TIMEOUT")
                identifier_submitted = True
                await self.tap_node(target)
                continue
            # Fresh installations start on Sign up. The combined footer is
            # a login link; the visually similar phone/email button signs up.
            if any(n.get("text", "").strip().casefold() in {"с возвращением!", "welcome back!"}
                   for n in nodes):
                # A remembered account's Login button can reopen its session.
                # New credentials must use the separate Add another account path.
                target = self.control(nodes, "добавьте еще один аккаунт", "добавьте ещё один аккаунт",
                                      "добавить еще один аккаунт", "add another account")
                if not target:
                    raise OnboardingError("UNKNOWN_SCREEN")
                await self.tap_node(target)
                continue
            target = self.control(nodes, *LOGIN_LINK)
            if not target and self.control(nodes, *SIGNUP_TITLE):
                raise OnboardingError("UNKNOWN_SCREEN")
            if not target:
                target = self.control(nodes, *METHOD, *EMAIL_TAB, *LOGIN)
            if target:
                await self.tap_node(target)
                continue
            if not fields and not any(n.get(k, "").strip()
                    for n in nodes for k in ("text", "content-desc", "hint")):
                if await self.visual_login_method():
                    continue
            raise OnboardingError("UNKNOWN_SCREEN")
        raise OnboardingError("UNKNOWN_SCREEN")

    async def recovery_options(self, email):
        searched = None
        selected = False
        used_email = False
        last_navigation = None
        search_wait = 0
        for attempt in range(48):
            # The initial password error can remain as a dismissible popup.
            # Only subsequent recovery limits are AUTH_RATE_LIMITED.
            nodes, result = await self.read(
                "PASSWORD_LOGIN" if attempt == 0 else "RECOVERY",
                allow_result=attempt == 0,
            )
            if result in {"PASSWORD_RATE_LIMITED", "WRONG_PASSWORD"}:
                dismiss = self.control(nodes, "ok", "got it", "понятно", "ок")
                if dismiss:
                    await self.tap_node(dismiss)
                    continue
            exact = next((
                n for n in nodes
                if n.get("class") != "android.widget.EditText"
                and n.get("enabled", "true") == "true"
                and any(value.strip().lstrip("@").casefold() == self.handle.casefold()
                        for value in (n.get("text", ""), n.get("content-desc", "")))
            ), None)
            visible_handles = {
                match.group(1).casefold()
                for n in nodes if n.get("class") != "android.widget.EditText"
                for value in (n.get("text", ""), n.get("content-desc", ""))
                if (match := re.fullmatch(r"@([a-zA-Z0-9._]{2,24})", value.strip()))
            }
            if searched and not exact and visible_handles and self.handle.casefold() not in visible_handles:
                raise OnboardingError("RECOVERY_ACCOUNT_MISMATCH")
            email_option = self.control(
                nodes,
                "email code",
                "send code to email",
                "email",
                "код по почте",
                "электронная почта",
                "код на почту",
            )
            if email_option:
                if not selected and not exact:
                    raise OnboardingError("RECOVERY_ACCOUNT_UNVERIFIED")
                return nodes, email_option
            if searched and exact:
                await self.tap_node(exact)
                selected = True
                continue
            text = " ".join(self.label(n) for n in nodes)
            if selected and any(
                s in text for s in ("phone code", "sms", "код на телефон")
            ):
                raise OnboardingError("PHONE_VERIFICATION_REQUIRED")
            if selected and any(
                s in text for s in ("device approval", "подтвердите на другом")
            ):
                raise OnboardingError("DEVICE_APPROVAL_REQUIRED")
            fields = self.edits(nodes)
            if len(fields) == 1 and any(
                s in text
                for s in (
                    "find account",
                    "find your account",
                    "find an account",
                    "найти аккаунт",
                    "найдите аккаунт",
                    "поиск аккаунта",
                    "search",
                    "поиск",
                )
            ):
                if search_wait:
                    search_wait -= 1
                    await asyncio.sleep(0.5)
                    continue
                if searched == self.handle:
                    if used_email:
                        raise OnboardingError("RECOVERY_ACCOUNT_NOT_FOUND")
                    query = email
                    used_email = True
                elif searched:
                    raise OnboardingError("RECOVERY_ACCOUNT_NOT_FOUND")
                else:
                    query = self.handle
                await self.fill(fields[0], query)
                nodes, _ = await self.read("RECOVERY")
                await self.submit_recovery_search(nodes, query)
                searched = query
                search_wait = 4
                continue
            target = self.control(
                nodes,
                "recover account",
                "восстановить аккаунт",
                "восстановите аккаунт",
                "восстановление аккаунта",
                "find account",
                "найти аккаунт",
                "need help?",
                "нужна помощь?",
                "help",
                "помощь",
                "?",
                "forgot password?",
                "having trouble logging in?",
                "проблемы со входом?",
                "забыли пароль?",
            )
            if not target and any(s in text for s in RATE):
                raise OnboardingError("AUTH_RATE_LIMITED")
            if target:
                fingerprint = (self.label(target), target.get("resource-id"), target.get("bounds"))
                if fingerprint != last_navigation:
                    await self.tap_node(target)
                    last_navigation = fingerprint
                else:
                    await asyncio.sleep(0.5)
                continue
            # Accessibility in the recovery WebView may arrive after its
            # container. Wait without speculative taps or resubmissions.
            await asyncio.sleep(0.5)
        raise OnboardingError("UNKNOWN_SCREEN")

    async def submit_recovery_search(self, nodes, query):
        target = self.control(nodes, "search", "поиск", "найти", *NEXT)
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", (target or {}).get("bounds", ""))
        visible = bool(bounds and int(bounds[1]) < int(bounds[3]) and int(bounds[2]) < int(bounds[4]))
        if not visible:
            # Recovery's WebView exposes zero-height Search while the IME
            # covers it. Back is permitted only for the verified filled form
            # and an actually shown keyboard, never as unknown-screen probing.
            fields = self.edits(nodes)
            if len(fields) != 1 or fields[0].get("text", "").casefold() != query.casefold():
                raise OnboardingError("UNKNOWN_SCREEN")
            ime = await self.vmos.phone_command(self.pad_code,
                "dumpsys input_method | grep -E 'mInputShown|mIsInputViewShown'")
            if not re.search(r"\b(?:mInputShown|mIsInputViewShown)=true\b", ime):
                raise OnboardingError("UNKNOWN_SCREEN")
            await self.vmos.phone_command(self.pad_code, "input keyevent 4")
            nodes, _ = await self.read("RECOVERY")
            fields = self.edits(nodes)
            if len(fields) != 1 or fields[0].get("text", "").casefold() != query.casefold():
                raise OnboardingError("UNKNOWN_SCREEN")
            target = self.control(nodes, "search", "поиск", "найти", *NEXT)
        if not target:
            raise OnboardingError("UNKNOWN_SCREEN")
        await self.tap_node(target)

    async def request_email_code(self, email, before_request):
        nodes, target = await self.recovery_options(email)
        destinations = re.findall(
            r"[A-Za-z0-9._*•+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
            " ".join(self.label(n) for n in nodes),
        )
        if not destinations or not all(
            masked_email_matches(value, email) for value in destinations
        ):
            raise OnboardingError("EMAIL_DESTINATION_UNVERIFIED")
        await before_request()
        await self.tap_node(target)
        for _ in range(5):
            nodes, _ = await self.read("OTP")
            target = self.control(
                nodes, "send code", "send code to email", "отправить код"
            )
            if target:
                await self.tap_node(target)
                # The send control can stay visible; never tap it repeatedly.
                nodes, _ = await self.read("OTP")
                if self.code_visible(nodes):
                    return
                break
            if self.code_visible(nodes):
                return
            await asyncio.sleep(1)
        raise OnboardingError("UNKNOWN_SCREEN")

    async def request_password_email_code(self, email, before_request):
        """Handle password-accepted email verification without opening Recovery."""
        for _ in range(8):
            nodes, _ = await self.read("OTP")
            text = " ".join(self.label(n) for n in nodes)
            destinations = EMAIL_ADDRESS.findall(text)
            if destinations and not all(masked_email_matches(value, email) for value in destinations):
                raise OnboardingError("EMAIL_DESTINATION_MISMATCH")
            if destinations:
                send = self.control(nodes, "send code", "send code to email", "отправить код")
                if send:
                    await before_request()
                    await self.tap_node(send)
                    for _ in range(5):
                        after, _ = await self.read("OTP")
                        if self.code_visible(after):
                            return
                        await asyncio.sleep(1)
                    raise OnboardingError("UNKNOWN_SCREEN")
                if self.code_visible(nodes):
                    # The password submission itself sent the code. The
                    # durable request must include mail received since that tap.
                    await before_request(already_sent=True)
                    return
                option = self.email_option(nodes)
                if option:
                    # Some versions send immediately when selecting Email.
                    await before_request()
                    await self.tap_node(option)
                    sent = False
                    for _ in range(5):
                        after, _ = await self.read("OTP")
                        send = self.control(after, "send code", "отправить код")
                        if send and not sent:
                            sent = True
                            await self.tap_node(send)
                            after, _ = await self.read("OTP")
                        if self.code_visible(after):
                            return
                        await asyncio.sleep(1)
                    raise OnboardingError("UNKNOWN_SCREEN")
            await asyncio.sleep(1)
        raise OnboardingError("EMAIL_DESTINATION_UNVERIFIED")

    def code_visible(self, nodes):
        text = " ".join(self.label(n) for n in nodes)
        spark = (
            len(self.edits(nodes)) == 1
            and self.edits(nodes)[0].get("resource-id", "").split("/")[-1] in {"code-input", "code_input"}
            and EMAIL_ADDRESS.search(text)
            and any(s in text for s in ("код", "code"))
        )
        return bool(
            spark or
            self.edits(nodes)
            and any(
                s in text
                for s in (
                    "verification code",
                    "enter code",
                    "6-digit",
                    "код подтверждения",
                    "введите код",
                    "проверьте почту",
                    "check your email",
                )
            )
        )

    async def resend(self, before_request):
        nodes, _ = await self.read("OTP", allow_result=True)
        if not self.code_visible(nodes):
            raise OnboardingError("UNKNOWN_SCREEN")
        target = self.control(
            nodes,
            "resend code",
            "resend",
            "отправить код повторно",
            "отправить повторно",
            "повторить отправку",
            "send code",
            "отправить код",
        )
        if not target:
            raise OnboardingError("UNKNOWN_SCREEN")
        await before_request()
        await self.tap_node(target)
        nodes, _ = await self.read("OTP", allow_result=True)
        if not self.code_visible(nodes):
            raise OnboardingError("UNKNOWN_SCREEN")

    async def submit_otp(self, code):
        nodes, _ = await self.read("OTP", allow_result=True)
        fields = self.edits(nodes)
        if not self.code_visible(nodes) or len(fields) != 1:
            raise OnboardingError("UNKNOWN_SCREEN")
        await self.fill(fields[0], code, numeric=True)
        nodes, _ = await self.read("OTP", allow_result=True)
        if not self.code_visible(nodes):
            # Some versions submit the last digit automatically.
            return "CHECK_SESSION"
        target = self.control(nodes, *NEXT, *LOGIN)
        if target:
            await self.tap_node(target)
        for _ in range(5):
            nodes, error = await self.read("OTP", allow_result=True)
            if error:
                return error
            if not self.code_visible(nodes):
                return "CHECK_SESSION"
            await asyncio.sleep(1)
        return "CHECK_SESSION"

    async def validate_session(self, step):
        await step("RESTART_APP")
        await self.vmos.phone_command(
            self.pad_code,
            f"am force-stop --user {self.android_user_id} {self.package_name}",
        )
        await self._open_app()
        await step("SESSION_VALIDATION")
        if not await self.inspect_session():
            raise OnboardingError("SESSION_NOT_CREATED")
        await step("PROFILE_LOAD_OK")
        nodes, _ = await self.read()
        home = self.control(nodes, "home", "главная", "accueil")
        if not home:
            raise OnboardingError("FEED_LOAD_FAILED")
        await self.tap_node(home)
        for _ in range(5):
            nodes, _ = await self.read()
            if await self.popups(nodes):
                continue
            text = " ".join(self.label(n) for n in nodes)
            header = self.control(
                nodes, "for you", "для вас", "рекомендации", "pour toi"
            )
            loaded = any(
                s in text
                for s in (
                    "like",
                    "comment",
                    "share",
                    "нравится",
                    "комментар",
                    "поделиться",
                    "video_container",
                    "player_view",
                )
            )
            if header and loaded and self.control(nodes, *PROFILE):
                await step("FEED_LOAD_OK")
                return {
                    "username": self.handle,
                    "sessionValid": True,
                    "restarted": True,
                    "profileLoadOk": True,
                    "feedLoadOk": True,
                }
            await asyncio.sleep(1)
        raise OnboardingError("FEED_LOAD_FAILED")
