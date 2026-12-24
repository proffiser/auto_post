"""Exercise the real labelled navigation against synthetic Android hierarchies."""

from types import SimpleNamespace as NS
import pytest
from app.services import tiktok_auth_phone as module
from app.services.onboarding_geo import OnboardingError


def node(text, rid, *, y=100, edit=False, password=False):
    return {
        "package": "com.zhiliaoapp.musically",
        "class": "android.widget.EditText" if edit else "android.widget.Button",
        "text": text,
        "resource-id": "com.zhiliaoapp.musically:id/" + rid,
        "enabled": "true",
        "clickable": "true",
        "password": str(password).lower(),
        "bounds": f"[0,{y}][400,{y+60}]",
    }


@pytest.mark.asyncio
async def test_native_russian_phone_email_login_method_is_recognized_and_selected():
    from unittest.mock import AsyncMock
    phone = module.TikTokLoginPhone(NS(), "pad", "expected")
    method = node("", "chw")
    method["content-desc"] = "Введите телефон / почту / имя пользователя"
    chooser = [node("Войти в TikTok", "title"), method]
    phone.read = AsyncMock(side_effect=[(chooser, None), (chooser, "WRONG_PASSWORD")])
    phone.tap_node = AsyncMock()
    submit = AsyncMock()
    assert phone.login_visible(chooser)
    assert await phone.password_login("unused", submit) == "WRONG_PASSWORD"
    phone.tap_node.assert_awaited_once_with(method)
    submit.assert_not_awaited()


@pytest.mark.parametrize('handle', ['expected', 'another'])
def test_icon_only_owner_profile_requires_native_header_and_all_private_controls(handle):
    phone = module.TikTokLoginPhone(NS(), 'pad', 'expected')
    nodes = [node('@' + handle, 't1b', y=362), node('Меню профиля', 'menu'),
             node('Приватные видео', 'private'), node('Избранное', 'favorites')]
    assert phone.owner(nodes) == handle
    for missing in range(len(nodes)):
        assert phone.owner(nodes[:missing] + nodes[missing+1:]) is None
    nodes[0]['resource-id'] = 'other.app:id/header'
    assert phone.owner(nodes) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('signup', [False, True])
async def test_prefilled_identifier_uses_explicit_login_form_not_signup(signup):
    from unittest.mock import AsyncMock
    phone = module.TikTokLoginPhone(NS(), 'pad', 'expected')
    field = node('previous', 'g_n', edit=True)
    tab = node('Адрес эл. почты / имя пользователя', 'tab')
    button = node('Продолжить', 'continue')
    header = node('Зарегистрироваться в TikTok' if signup else 'Войти', 'title')
    initial = [header, tab, field, button]
    updated = [header, tab, node('expected', 'g_n', edit=True), button]
    phone.read = AsyncMock(side_effect=[(initial, None), (updated, None), ([], 'WRONG_PASSWORD')])
    phone.fill = AsyncMock()
    phone.tap_node = AsyncMock()
    submit = AsyncMock()
    if signup:
        with pytest.raises(OnboardingError, match='UNKNOWN_SCREEN'):
            await phone.password_login('unused', submit)
        phone.fill.assert_not_awaited()
        phone.tap_node.assert_not_awaited()
    else:
        assert await phone.password_login('unused', submit) == 'WRONG_PASSWORD'
        phone.fill.assert_awaited_once_with(field, 'expected')
        phone.tap_node.assert_awaited_once_with(button)
    submit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('destination', ['expected@example.com', 'another@example.com'])
async def test_email_first_code_screen_password_option_requires_exact_destination(destination):
    from unittest.mock import AsyncMock
    phone = module.TikTokLoginPhone(NS(), 'pad', 'expected')
    phone.handle = 'expected@example.com'
    option = node('Войти с паролем', 'g9z')
    initial = [node('Проверьте почту', 'asa'), node('Код отправлен на ' + destination, 'as_'),
               node('', 'g_1', edit=True, password=True), option]
    assert phone.login_visible(initial)
    password = node('', 'password', edit=True, password=True)
    login = node('Войти', 'login')
    phone.read = AsyncMock(side_effect=[(initial, None), ([password, login], None),
                                      ([password, login], None), ([], 'WRONG_PASSWORD')])
    phone.tap_node = AsyncMock()
    phone.fill = AsyncMock()
    submit = AsyncMock()
    if destination != phone.handle:
        with pytest.raises(OnboardingError, match='OTP_REQUEST_UNVERIFIED'):
            await phone.password_login('unused', submit)
        phone.tap_node.assert_not_awaited()
        phone.fill.assert_not_awaited()
        submit.assert_not_awaited()
    else:
        assert await phone.password_login('unused', submit) == 'WRONG_PASSWORD'
        assert [call.args[0] for call in phone.tap_node.await_args_list] == [option, login]
        phone.fill.assert_awaited_once_with(password, 'unused')
        submit.assert_awaited_once()


@pytest.mark.asyncio
async def test_icon_only_owner_layout_rejects_wrong_account():
    phone = module.TikTokLoginPhone(NS(), 'pad', 'expected')
    async def read(*args, **kwargs):
        return [node('@another', 't1b', y=362), node('Меню профиля', 'menu'),
                node('Приватные видео', 'private'), node('Избранное', 'favorites')], None
    phone.read = read
    with pytest.raises(OnboardingError, match='SESSION_ACCOUNT_MISMATCH'):
        await phone.inspect_session()


@pytest.mark.asyncio
@pytest.mark.parametrize('keyboard_shown', [True, False])
async def test_recovery_search_hidden_by_keyboard_requires_verified_form_and_ime(keyboard_shown):
    from unittest.mock import AsyncMock
    cmd = AsyncMock(return_value='mInputShown=' + str(keyboard_shown).lower())
    phone = module.TikTokLoginPhone(NS(phone_command=cmd), 'pad', 'expected')
    field = node('expected', 'query', edit=True)
    hidden = node('Поиск', 'search'); hidden['bounds'] = '[53,1499][1026,1499]'
    visible = node('Поиск', 'search', y=1800)
    phone.read = AsyncMock(return_value=([field, visible], None))
    phone.tap_node = AsyncMock()
    if keyboard_shown:
        await phone.submit_recovery_search([field, hidden], 'expected')
        assert cmd.await_args_list[-1].args == ('pad', 'input keyevent 4')
        phone.tap_node.assert_awaited_once_with(visible)
    else:
        with pytest.raises(OnboardingError, match='UNKNOWN_SCREEN'):
            await phone.submit_recovery_search([field, hidden], 'expected')
        assert cmd.await_count == 1
        phone.tap_node.assert_not_awaited()
    cmd.reset_mock()
    with pytest.raises(OnboardingError, match='UNKNOWN_SCREEN'):
        await phone.submit_recovery_search([node('another', 'query', edit=True), hidden], 'expected')
    cmd.assert_not_awaited()


def test_setup_owner_requires_native_header_and_both_owner_controls():
    phone = module.TikTokLoginPhone(NS(), "pad", "expected")
    header = node("@expected", "profile_username", y=340)
    bio = node("Добавить описание", "bio", y=600)
    menu = node("Меню профиля", "menu", y=100)
    assert phone.owner([header, bio, menu]) == "expected"
    assert phone.owner([header, bio]) is None
    assert phone.owner([header, menu]) is None
    with pytest.raises(OnboardingError, match="SESSION_IDENTITY_UNVERIFIED"):
        phone.owner([bio, menu])


@pytest.mark.asyncio
@pytest.mark.parametrize('resource_id', ['tv_strengthen_swipe_up_guide', 'put'])
async def test_first_feed_swipe_guide_is_dismissed_once_in_exact_assigned_copy(monkeypatch, resource_id):
    from unittest.mock import AsyncMock
    from app.services import vmos_android_profiles
    command=AsyncMock(return_value='Physical size: 1080x2400')
    phone=module.TikTokLoginPhone(NS(phone_command=command),'pad','expected',android_user_id=12)
    monkeypatch.setattr(vmos_android_profiles,'foreground_profile',AsyncMock(return_value=12))
    monkeypatch.setattr(module.asyncio,'sleep',AsyncMock())
    guide=node('Чтобы увидеть больше, проведите вверх',resource_id)
    nodes=[guide,node('Профиль','profile',y=2200),node('Главная','home',y=2200)]
    assert await phone.popups(nodes)
    assert command.await_args_list[-1].args==('pad','input swipe 540 1800 540 960 350')
    calls=command.await_count
    assert not await phone.popups(nodes)
    assert command.await_count==calls


@pytest.mark.asyncio
@pytest.mark.parametrize('resource_id', ['tv_strengthen_swipe_up_guide', 'put'])
async def test_swipe_guide_text_in_video_or_other_copy_does_not_authorize_swipe(monkeypatch, resource_id):
    from unittest.mock import AsyncMock
    from app.services import vmos_android_profiles
    command=AsyncMock()
    phone=module.TikTokLoginPhone(NS(phone_command=command),'pad','expected',android_user_id=12)
    monkeypatch.setattr(vmos_android_profiles,'foreground_profile',AsyncMock(return_value=15))
    nav=[node('Профиль','profile',y=2200),node('Главная','home',y=2200)]
    assert not await phone.popups([node('Чтобы увидеть больше, проведите вверх','video_caption'),*nav])
    with pytest.raises(OnboardingError,match='APP_INSTANCE_ERROR'):
        await phone.popups([node('Чтобы увидеть больше, проведите вверх',resource_id),*nav])
    command.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['VALID', 'FOREIGN_USER', 'NO_NAV', 'CAPTION_ONLY'])
async def test_live_preview_is_skipped_once_only_in_the_bound_feed(monkeypatch, mode):
    from unittest.mock import AsyncMock
    from app.services import vmos_android_profiles
    command = AsyncMock(return_value='Physical size: 1080x2400')
    phone = module.TikTokLoginPhone(NS(phone_command=command), 'pad', 'expected', android_user_id=12)
    monkeypatch.setattr(module.asyncio, 'sleep', AsyncMock())
    monkeypatch.setattr(vmos_android_profiles, 'foreground_profile', AsyncMock(return_value=15 if mode=='FOREIGN_USER' else 12))
    live = node('', 'long_press_layout' if mode!='CAPTION_ONLY' else 'video_caption')
    live['content-desc'] = 'СТРИМ'
    nodes = [live, node('Сейчас в эфире', 'eg8')]
    if mode!='NO_NAV':nodes += [node('Рекомендации', 'recommendations'), node('Главная', 'home'), node('Профиль', 'profile')]
    if mode=='FOREIGN_USER':
        with pytest.raises(OnboardingError, match='APP_INSTANCE_ERROR'):await phone.popups(nodes)
    elif mode=='VALID':
        assert await phone.popups(nodes)
        assert command.await_args_list[-1].args==('pad','input swipe 540 1800 540 960 350')
        calls=command.await_count
        assert not await phone.popups(nodes)
        assert command.await_count==calls
        return
    else:assert not await phone.popups(nodes)
    command.assert_not_awaited()


@pytest.mark.asyncio
async def test_profile_history_first_run_notice_preserves_toggle_and_only_confirms_notice():
    from unittest.mock import AsyncMock
    phone=module.TikTokLoginPhone(NS(),'pad','expected')
    phone.tap_node=AsyncMock()
    save=node('Сохранить','save')
    notice=node('История просмотров включена','ll4')
    toggle=node('История просмотров','toggle')
    assert await phone.popups([notice,toggle,save])
    phone.tap_node.assert_awaited_once_with(save)
    phone.tap_node.reset_mock()
    assert not await phone.popups([node('Настройки профиля','title'),save])
    phone.tap_node.assert_not_awaited()


@pytest.mark.asyncio
async def test_setup_layout_cannot_accept_another_logged_in_account():
    phone = module.TikTokLoginPhone(NS(), "pad", "expected")
    ns = [node("@another", "profile_username", y=340),
          node("Добавить описание", "bio", y=600), node("Меню профиля", "menu")]
    async def read(*args, **kwargs):
        return ns, None
    phone.read = read
    with pytest.raises(OnboardingError, match="SESSION_ACCOUNT_MISMATCH"):
        await phone.inspect_session()


class Phone(module.TikTokLoginPhone):
    def __init__(self, result="PASSWORD_RATE_LIMITED", actual="expected"):
        self.state = "login"
        self.result = result
        self.actual = actual
        self.inputs = {}
        self.taps = []
        self.password_taps = 0
        self.requests = 0
        self.stops = 0
        super().__init__(
            NS(phone_command=self.command), "pad", "expected", android_user_id=10
        )

    async def command(self, pad, command):
        if command.startswith("am force-stop"):
            assert "--user 10 " in command
            self.stops += 1
            self.state = (
                "profile" if self.state in {"logged", "false_negative"} else "login"
            )
        return ""

    async def _open_app(self):
        pass

    async def nodes(self):
        if self.state == "login":
            return [
                node(self.inputs.get("user", ""), "user", edit=True),
                node("", "password", y=200, edit=True, password=True),
                node("Log in", "submit", y=300),
                node("Need help?", "help", y=400),
            ]
        if self.state == "rate":
            return [node("Too many attempts", "rate"), node("OK", "dismiss", y=300)]
        if self.state == "help":
            return [node("Recover account", "recover")]
        if self.state == "search":
            return [
                node("Find account", "title"),
                node("", "query", y=200, edit=True),
                node("Search", "search", y=300),
            ]
        if self.state == "found":
            return [node("expected", "account")]
        if self.state == "options":
            return [
                node("expected", "title"),
                node("Email code", "email", y=200),
                node("m***0@rambler.ru", "destination", y=300),
                node("Password", "password_option", y=400),
            ]
        if self.state == "otp":
            return [
                node("Check your email", "title"),
                node("", "code", y=200, edit=True),
                node("Continue", "continue", y=300),
                node("Resend code", "resend", y=400),
            ]
        if self.state == "false_negative":
            return [node("Verification failed", "error")]
        if self.state in {"profile", "logged"}:
            return [
                node("@" + self.actual, "profile_username"),
                node("Edit profile", "edit", y=500),
                node("Home", "home", y=2200),
            ]
        if self.state == "feed":
            return [
                node("For You", "header"),
                node("Profile", "profile", y=2200),
                node("Share", "share", y=1500),
            ]
        raise AssertionError(self.state)

    async def fill(self, n, value, *, numeric=False):
        rid = n["resource-id"].split("/")[-1]
        self.inputs[rid] = value
        if rid == "code":
            assert numeric and len(value) == 6

    async def tap_node(self, n):
        rid = n["resource-id"].split("/")[-1]
        self.taps.append(rid)
        if rid == "submit":
            self.password_taps += 1
            self.state = "rate" if self.result == "PASSWORD_RATE_LIMITED" else "logged"
        elif rid == "dismiss":
            self.state = "login"
        elif rid == "help":
            self.state = "help"
        elif rid == "recover":
            self.state = "search"
        elif rid == "search":
            self.state = "found"
        elif rid == "account":
            self.state = "options"
        elif rid == "email":
            self.requests += 1
            self.state = "otp"
        elif rid == "continue":
            self.state = "false_negative"
        elif rid == "profile":
            self.state = "profile"
        elif rid == "home":
            self.state = "feed"
        elif rid == "resend":
            self.requests += 1
        else:
            raise AssertionError(rid)


async def fast_sleep(_):
    pass


@pytest.mark.parametrize("label", ["Resend code", "Send code", "Отправить код"])
async def test_email_code_screen_resend_marks_before_single_tap(label):
    from unittest.mock import AsyncMock
    phone = Phone()
    phone.state = "otp"
    async def nodes():
        return [
            node("Check your email", "title"),
            node("", "code", y=200, edit=True),
            node(label, "resend", y=400),
        ]
    phone.nodes = nodes
    async def mark():
        assert phone.requests == 0
    callback = AsyncMock(side_effect=mark)
    await phone.resend(callback)
    callback.assert_awaited_once()
    assert phone.requests == 1 and phone.taps == ["resend"]


async def test_fresh_install_uses_combined_login_footer_before_signup_method(monkeypatch):
    from unittest.mock import AsyncMock
    class Fresh(Phone):
        async def nodes(self):
            if self.state == "signup":
                return [node("Зарегистрироваться в TikTok", "title"),
                        node("Использовать телефон или адрес эл. почты", "signup_email", y=300),
                        node("Уже есть аккаунт? Войти", "login_footer", y=1500)]
            return await super().nodes()
        async def tap_node(self, n):
            if n["resource-id"].endswith("/login_footer"):
                self.taps.append("login_footer")
                self.state = "login"
            else:
                await super().tap_node(n)
    phone = Fresh(result="SUCCESS")
    phone.state = "signup"
    monkeypatch.setattr(module.asyncio, "sleep", fast_sleep)
    assert await phone.existing_session() is False
    assert phone.taps == []
    mark = AsyncMock()
    assert await phone.password_login("synthetic-password", mark) == "SUCCESS"
    assert phone.taps[0] == "login_footer" and "signup_email" not in phone.taps
    mark.assert_awaited_once()


async def test_signup_without_login_link_does_not_start_registration():
    phone = Phone()
    async def nodes():
        return [node("Sign up for TikTok", "title"),
                node("Use phone or email", "signup_email", y=300)]
    phone.nodes = nodes
    with pytest.raises(OnboardingError, match="UNKNOWN_SCREEN"):
        await phone.password_login("synthetic-password", lambda: None)
    assert phone.taps == []


async def test_empty_transition_waits_for_native_labels_without_taps(monkeypatch):
    phone = Phone()
    values = iter([
        [{"class": "android.widget.FrameLayout", "text": ""}],
        [{"class": "android.widget.FrameLayout", "text": ""}],
        [node("Log in", "login")],
    ])
    async def nodes():
        return next(values)
    phone.nodes = nodes
    monkeypatch.setattr(module.asyncio, "sleep", fast_sleep)
    nodes, result = await phone.read()
    assert nodes[0]["text"] == "Log in" and result is None
    assert phone.taps == []


@pytest.mark.parametrize("mode", ["EMAIL", "WRONG_RECIPIENT", "SELFIE"])
async def test_combined_native_email_verification_button(monkeypatch, mode):
    from unittest.mock import AsyncMock
    class Choice(Phone):
        async def nodes(self):
            if self.state == "email_choice":
                rows = [node("Подтвердите, что это действительно вы", "title"),
                        node("Эл. адрес m***0@rambler.ru", "email", y=900)]
                if mode == "SELFIE":
                    rows.append(node("Видеоселфи", "selfie"))
                return rows
            return await super().nodes()
    phone = Choice()
    phone.state = "email_choice"
    mark = AsyncMock()
    monkeypatch.setattr(module.asyncio, "sleep", fast_sleep)
    if mode == "EMAIL":
        await phone.request_password_email_code("mail0@rambler.ru", mark)
        mark.assert_awaited_once_with()
        assert phone.requests == 1
    else:
        with pytest.raises(OnboardingError, match="IDENTITY_VERIFICATION_REQUIRED" if mode=="SELFIE" else "EMAIL_DESTINATION_MISMATCH"):
            await phone.request_password_email_code("someone@elsewhere.test", mark)
        mark.assert_not_awaited()
        assert phone.requests == 0


async def test_recovery_waits_for_webview_without_replaying_navigation(monkeypatch):
    class Delayed(Phone):
        reads = 0
        async def nodes(self):
            self.reads += 1
            if self.reads <= 2:
                return []
            return await super().nodes()
    phone = Delayed()
    phone.state = "help"
    monkeypatch.setattr(module.asyncio, "sleep", fast_sleep)
    _, target = await phone.recovery_options("mail0@rambler.ru")
    assert target["text"] == "Email code"
    assert phone.taps.count("recover") == phone.taps.count("search") == phone.taps.count("account") == 1
    assert phone.password_taps == phone.requests == 0


@pytest.mark.parametrize("foreign", ["@someone_else", "@expected_other"])
async def test_recovery_foreign_result_stops_before_selecting_card(foreign):
    phone = Phone()
    seen = iter([
        [node("Find account", "title"), node("", "query", edit=True), node("Search", "search")],
        [node("Find account", "title"), node("Search", "search")],
        [node(foreign, "account")],
    ])
    async def nodes():
        return next(seen)
    phone.nodes = nodes
    with pytest.raises(OnboardingError, match="RECOVERY_ACCOUNT_MISMATCH"):
        await phone.recovery_options("mail0@rambler.ru")
    assert phone.taps == ["search"]


@pytest.mark.parametrize("label,expected", [
    ("Enter your birthday", "BIRTHDAY_REQUIRED"),
    ("Your account has been banned", "ACCOUNT_BANNED"),
    ("Reactivate your account", "ACCOUNT_DEACTIVATED"),
    ("Use passkey", "PASSKEY_REQUIRED"),
    ("Enter your authenticator code", "AUTHENTICATOR_REQUIRED"),
    ("Friend verification", "FRIEND_VERIFICATION_REQUIRED"),
    ("For security reasons", "SECURITY_REASON_BLOCK"),
])
def test_additional_verification_states_are_explicit_hard_stops(label, expected):
    assert module.screen_error(label) == expected


@pytest.mark.parametrize("result", ["SUCCESS", "EMAIL_CODE_REQUIRED"])
@pytest.mark.parametrize("initially_disabled", [False, True])
async def test_real_two_step_login_preserves_identity_and_submits_password_once(monkeypatch, result, initially_disabled):
    class TwoStep(Phone):
        def __init__(self):
            super().__init__(result=result)
            self.state = "identifier"

        async def nodes(self):
            if self.state == "identifier":
                next_button = node("Next", "next")
                next_button["enabled"] = str(not initially_disabled or bool(self.inputs.get("username_input"))).lower()
                return [node("", "username_input", edit=True), next_button]
            if self.state == "password":
                # This build has no repeated username, so continuity must
                # come from the verified identifier submitted by this job.
                return [node("", "password_input", edit=True, password=True),
                        node("Log in", "submit")]
            if self.state == "verification":
                return [node("Check your email", "title"), node("m***0@rambler.ru", "destination"),
                        node("", "code_input", edit=True), node("Continue", "continue")]
            return await super().nodes()

        async def fill(self, n, value, **kwargs):
            await super().fill(n, value, **kwargs)
            n["text"] = value
            self._field = n

        async def read(self, *args, **kwargs):
            ns = await self.nodes()
            if self.state == "identifier" and self.inputs.get("username_input"):
                ns[0]["text"] = self.inputs["username_input"]
            self.last_nodes = ns
            return ns, None

        async def tap_node(self, n):
            rid = n["resource-id"].split("/")[-1]
            if rid == "next":
                assert n["enabled"] == "true"
                assert self.inputs["username_input"] == self.handle
                self.state = "password"
                self.taps.append(rid)
            elif rid == "submit":
                self.password_taps += 1
                self.state = "verification" if result == "EMAIL_CODE_REQUIRED" else "logged"
            else:
                await super().tap_node(n)

    monkeypatch.setattr(module, "asyncio", NS(sleep=fast_sleep))
    p = TwoStep()
    submitted = []
    async def mark(): submitted.append(True)
    assert await p.password_login("synthetic-password", mark) == result
    assert len(submitted) == p.password_taps == 1
    assert p.taps == ["next"]


@pytest.mark.parametrize("mode", ["AUTO_SENT", "SEND", "OPTION", "WRONG_EMAIL", "MISSING_EMAIL"])
async def test_password_email_branch_verifies_recipient_and_never_repeats_send(monkeypatch, mode):
    p = Phone()
    requested, taps = [], []
    async def read(*args, **kwargs):
        rows = [node("Check your email", "title")]
        if mode != "MISSING_EMAIL":
            rows.append(node("x***@elsewhere.test" if mode == "WRONG_EMAIL" else "m***0@rambler.ru", "destination"))
        if mode == "OPTION" and not taps:
            rows.append(node("Email code", "email"))
        else:
            rows.append(node("", "code-input", edit=True))
            if mode in {"SEND", "OPTION"}:
                rows.append(node("Send code", "send"))
        return rows, None
    async def requested_code(**kw): requested.append(kw)
    async def tap(n): taps.append(n["resource-id"].split("/")[-1])
    p.read, p.tap_node = read, tap
    monkeypatch.setattr(module, "asyncio", NS(sleep=fast_sleep))
    if mode in {"WRONG_EMAIL", "MISSING_EMAIL"}:
        with pytest.raises(OnboardingError, match="EMAIL_DESTINATION"):
            await p.request_password_email_code("mail0@rambler.ru", requested_code)
        assert not taps and not requested
    else:
        await p.request_password_email_code("mail0@rambler.ru", requested_code)
        assert len(requested) == 1
        assert requested == ([{"already_sent": True}] if mode == "AUTO_SENT" else [{}])
        assert taps == ([] if mode == "AUTO_SENT" else ["send"] if mode == "SEND" else ["email", "send"])


def chooser_lines():
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    return PhoneScreen(tuple(ScreenLine(text, 50, y, 900, y+70) for y, text in [
        (300, 'Войти в TikTok'),
        (600, '2 Введите телефон/эл. почту/имя п...'),
        (800, 'Продолжить с Facebook'),
        (1000, 'Продолжить с Google'),
    ]))


@pytest.mark.parametrize("mode", ["SUCCESS", "FOREIGN_COPY", "PARTIAL", "CAPTCHA", "STUCK", "POST_CHALLENGE"])
async def test_visual_method_requires_full_chooser_and_own_copy(monkeypatch, mode):
    from unittest.mock import AsyncMock
    from app.services import vmos_screen, vmos_android_profiles
    from app.services.vmos_screen import PhoneScreen, ScreenLine
    p = Phone()
    p.vmos.screenshot = AsyncMock()
    p.vmos.phone_tap = AsyncMock()
    chooser = chooser_lines()
    after = PhoneScreen((ScreenLine("Номер телефона", 40, 300, 800, 400),))
    if mode == "PARTIAL":chooser = PhoneScreen(chooser.lines[:2])
    if mode == "CAPTCHA":chooser = PhoneScreen(chooser.lines + (ScreenLine("CAPTCHA", 40, 1200, 400, 1300),))
    if mode == "POST_CHALLENGE":after = PhoneScreen((ScreenLine("CAPTCHA", 40, 500, 800, 600),))
    observed = AsyncMock(side_effect=[chooser]*5 if mode == "STUCK" else [chooser, after])
    monkeypatch.setattr(vmos_screen, "screen", observed)
    monkeypatch.setattr(vmos_android_profiles, "foreground_profile", AsyncMock(return_value=15 if mode=="FOREIGN_COPY" else 10))
    monkeypatch.setattr(module.asyncio, "sleep", fast_sleep)
    if mode in {"FOREIGN_COPY", "CAPTCHA", "STUCK", "POST_CHALLENGE"}:
        with pytest.raises(OnboardingError):
            await p.visual_login_method()
    else:
        assert await p.visual_login_method() is (mode == "SUCCESS")
    if mode == "SUCCESS":
        p.vmos.phone_tap.assert_awaited_once_with("pad", 475, 635, width=1080, height=2400)
        assert not await p.visual_login_method()
    elif mode in {"STUCK", "POST_CHALLENGE"}:
        p.vmos.phone_tap.assert_awaited_once()
    else:
        p.vmos.phone_tap.assert_not_awaited()


async def test_sparse_tiktok_tree_recognizes_logged_out_chooser_without_taps(monkeypatch):
    from app.services import vmos_screen
    p = Phone()
    async def unknown(): raise OnboardingError('UNKNOWN_SCREEN')
    async def observed(*args): return chooser_lines()
    monkeypatch.setattr(p, 'inspect_session', unknown)
    monkeypatch.setattr(vmos_screen, 'screen', observed)
    assert await p.existing_session() is False
    assert not p.taps and not p.password_taps


async def test_chooser_fallback_does_not_bypass_security_or_guess_partial_screen(monkeypatch):
    from app.services import vmos_screen
    from app.services.vmos_screen import PhoneScreen
    p = Phone()
    async def challenge(): raise OnboardingError('CAPTCHA')
    async def unexpected(*args): raise AssertionError('OCR must not run after security challenge')
    monkeypatch.setattr(p, 'inspect_session', challenge)
    monkeypatch.setattr(vmos_screen, 'screen', unexpected)
    with pytest.raises(OnboardingError) as caught: await p.existing_session()
    assert caught.value.code == 'CAPTCHA'
    async def unknown(): raise OnboardingError('UNKNOWN_SCREEN')
    async def partial(*args): return PhoneScreen(chooser_lines().lines[:2])
    monkeypatch.setattr(p, 'inspect_session', unknown)
    monkeypatch.setattr(vmos_screen, 'screen', partial)
    with pytest.raises(OnboardingError) as caught: await p.existing_session()
    assert caught.value.code == 'UNKNOWN_SCREEN'
    assert not p.taps and not p.password_taps


async def test_rate_limit_recovery_new_otp_false_negative_then_real_session(
    monkeypatch,
):
    monkeypatch.setattr(module, "asyncio", NS(sleep=fast_sleep))
    p = Phone()
    submissions = []
    requests = []
    events = []

    async def submitted():
        submissions.append(True)

    async def requested():
        requests.append(True)

    async def step(name):
        events.append(name)

    assert not await p.existing_session()
    assert (
        await p.password_login("synthetic-password", submitted)
        == "PASSWORD_RATE_LIMITED"
    )
    await p.request_email_code("mail0@rambler.ru", requested)
    assert await p.submit_otp("123456") == "VERIFICATION_FAILED"
    proof = await p.validate_session(step)
    assert proof["username"] == "expected" and proof["sessionValid"] and p.stops == 1
    assert p.password_taps == len(submissions) == len(requests) == p.requests == 1
    assert p.inputs["query"] == "expected" and "password_option" not in p.taps
    assert events == [
        "RESTART_APP",
        "SESSION_VALIDATION",
        "PROFILE_LOAD_OK",
        "FEED_LOAD_OK",
    ]


async def test_existing_wrong_account_never_opens_login_or_switcher():
    p = Phone(actual="other_account")
    p.state = "profile"
    with pytest.raises(OnboardingError, match="SESSION_ACCOUNT_MISMATCH"):
        await p.existing_session()
    assert not p.taps and not p.inputs


async def test_unknown_screen_and_security_stop_without_any_tap():
    p = Phone()

    async def unknown():
        return [node("Unrecognized dialog", "unknown")]

    p.nodes = unknown
    with pytest.raises(OnboardingError, match="UNKNOWN_SCREEN"):
        await p.existing_session()
    assert not p.taps

    async def challenge():
        return [node("Verify you're human", "captcha"), node("Continue", "continue")]

    p.nodes = challenge
    with pytest.raises(OnboardingError, match="CAPTCHA"):
        await p.existing_session()
    assert not p.taps


async def test_recovery_rate_limit_never_selects_password(monkeypatch):
    monkeypatch.setattr(module, "asyncio", NS(sleep=fast_sleep))
    p = Phone()
    p.state = "help"
    original = p.nodes

    async def nodes():
        if p.state == "options":
            return [
                node("Too many requests", "error"),
                node("Password", "password_option"),
            ]
        return await original()

    p.nodes = nodes

    async def request():
        pytest.fail("Recovery was limited before OTP")

    with pytest.raises(OnboardingError, match="AUTH_RATE_LIMITED"):
        await p.request_email_code("mail0@rambler.ru", request)
    assert "password_option" not in p.taps and p.password_taps == 0


async def test_recovery_cannot_send_to_unverified_email():
    p = Phone()
    p.state = "options"
    original = p.nodes

    async def nodes():
        return [
            (
                dict(n, text="o***r@rambler.ru")
                if n["resource-id"].endswith("/destination")
                else n
            )
            for n in await original()
        ]

    p.nodes = nodes

    async def request():
        pytest.fail("Cannot create an OTP request for another mailbox")

    with pytest.raises(OnboardingError, match="EMAIL_DESTINATION_UNVERIFIED"):
        await p.request_email_code("mail0@rambler.ru", request)
    assert not p.taps
