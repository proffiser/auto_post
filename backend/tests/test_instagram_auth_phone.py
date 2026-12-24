from types import SimpleNamespace as NS
from xml.sax.saxutils import quoteattr
import time
import pytest
from app.services import instagram_auth_phone as module
from app.services.onboarding_geo import OnboardingError


async def test_totp_waits_for_fresh_window(monkeypatch):
    values = iter([29.0, 30.3])
    waits = []

    async def clock():
        return 0

    async def sleep(value):
        waits.append(value)

    monkeypatch.setattr(module, "verified_clock", clock)
    monkeypatch.setattr(module, "time", NS(time=lambda: next(values)))
    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    code = await module.fresh_totp("JBSWY3DPEHPK3PXP")
    assert waits == [1.3] and code == module.pyotp.TOTP("JBSWY3DPEHPK3PXP").at(30.3)


def node(text="", rid="", cls="android.widget.Button", y=100, password=False):
    attrs = {
        "text": text,
        "resource-id": "com.instagram.clone/" + rid,
        "package": "com.instagram.clone",
        "class": cls,
        "enabled": "true",
        "clickable": "true",
        "password": str(password).lower(),
        "bounds": f"[0,{y}][200,{y+50}]",
    }
    return "<node " + " ".join(k + "=" + quoteattr(v) for k, v in attrs.items()) + "/>"


class FakePhone:
    def __init__(self, actual="expected"):
        self.state = "login"
        self.actual = actual
        self.inputs = []
        self.stops = 0

    async def phone_command(self, pad, command, **kwargs):
        if command == "am get-current-user":
            return "0"
        if command == "cmd user list -v":
            return ("0: id=0, name=Owner, type=full.SYSTEM\n"
                    "1: id=10, name=Clone, type=profile.CLONE (parentId=0)\n")
        if command == "wm size":
            return "Physical size: 1080x2340"
        if command.startswith("input text "):
            self.inputs.append(command.removeprefix("input text "))
            return ""
        if command.startswith("pm list"):
            return "package:com.instagram.clone"
        if command.startswith("cmd package"):
            return "com.instagram.clone/MainActivity"
        if command.startswith("am start"):
            return "Status: ok"
        if command.startswith("dumpsys window"):
            return "mCurrentFocus=Window{fixture u0 com.instagram.clone/MainActivity}"
        if command.startswith("am force-stop"):
            self.stops += 1
            return ""
        if "uiautomator dump" in command:
            if self.state == "login":
                rows = (
                    node(
                        self.inputs[0] if self.inputs else "",
                        "username",
                        "android.widget.EditText",
                        100,
                    )
                    + node("", "password", "android.widget.EditText", 200, True)
                    + node("Log in", "login_button", y=300)
                )
            elif self.state == "totp":
                rows = (
                    node("Use an authentication app", "info")
                    + node("", "code", "android.widget.EditText", 200)
                    + node("Confirm", "confirm", y=300)
                )
            elif self.state == "home":
                rows = node("Profile", "tab_avatar", y=2200) + node(
                    "Loaded post", "row_feed_photo", y=600
                )
            else:
                rows = (
                    node(self.actual, "action_bar_title")
                    + node("Edit profile", "edit_profile", y=700)
                    + node("Home", "feed_tab", y=2200)
                )
            return '<?xml version="1.0"?><hierarchy>' + rows + "</hierarchy>"
        return ""

    async def phone_input_text(self, pad, value):
        self.inputs.append(value)

    async def phone_tap(self, pad, x, y, **kwargs):
        assert kwargs == {"width": 1080, "height": 2340}
        if self.state == "login" and y == 325:
            self.state = "totp"
        elif self.state == "totp" and y == 325:
            self.state = "home"
        elif self.state == "home" and y == 2225:
            self.state = "profile"
        elif self.state == "profile" and y == 2225:
            self.state = "home"


@pytest.mark.parametrize("actual,valid", [("expected", True), ("other_account", False)])
async def test_real_adapter_logs_in_then_restarts_and_checks_exact_identity(
    monkeypatch, actual, valid
):
    async def sleep(_):
        pass

    async def code(_, **kwargs):
        return "123456"

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    # _open_app uses its own module sleep only on failed focus, so no delay.
    monkeypatch.setattr(module, "fresh_totp", code)
    vmos = FakePhone(actual)
    phone = module.InstagramLoginPhone(
        vmos, "pad", "expected", package_name="com.instagram.clone"
    )
    events = []

    async def step(value):
        events.append(value)

    assert await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step) is True
    assert vmos.inputs == ["expected", "password-for-test", "123456"]
    if valid:
        proof = await phone.validate_session(step)
        assert (
            proof["sessionValid"]
            and proof["feedLoadOk"]
            and proof["username"] == "expected"
        )
        assert events[-1] == "FEED_LOAD_OK"
    else:
        with pytest.raises(OnboardingError, match="SESSION_USERNAME_MISMATCH"):
            await phone.validate_session(step)
        assert "FEED_LOAD_OK" not in events
    assert vmos.stops == 1


@pytest.mark.parametrize(
    "screen,code",
    [
        ("Verify with a video selfie", "SECURITY_CHALLENGE"),
        ("We sent to your email", "EMAIL_VERIFICATION_REQUIRED"),
        ("Enter SMS code", "SMS_VERIFICATION_REQUIRED"),
        ("Approve login on another device", "DEVICE_APPROVAL_REQUIRED"),
        ("Incorrect password", "WRONG_PASSWORD"),
        ("Try again later", "RATE_LIMITED"),
    ],
)
def test_hard_stop_classification(screen, code):
    assert module.screen_error(screen) == code


async def test_ui_hierarchy_survives_vmos_2000_character_result_limit():
    import base64, gzip, hashlib, re

    xml = (
        '<?xml version="1.0"?><hierarchy>'
        + "".join(
            node(hashlib.sha256(str(i).encode()).hexdigest(), f"item_{i}")
            for i in range(140)
        )
        + "</hierarchy>"
    )
    encoded = base64.b64encode(gzip.compress(xml.encode())).decode()
    assert len(encoded) > 1800
    calls = []

    class Transport:
        async def phone_command(self, pad, command):
            calls.append(command)
            if "uiautomator dump" in command:
                return f"{len(encoded)} /sdcard/nerra-auth.b64\n" + encoded[:1800]
            if command.startswith("dd "):
                offset = int(re.search(r"skip=(\d+)", command)[1])
                return encoded[offset : offset + 1800]
            return ""

    phone = module.InstagramLoginPhone(
        Transport(), "pad", "expected", package_name="com.instagram.clone"
    )
    nodes = await phone.nodes()
    assert len(nodes) == 140
    assert nodes[-1]["resource-id"] == "com.instagram.clone/item_139"
    assert calls[-1].startswith("rm -f")


@pytest.mark.parametrize(
    "raw",
    [
        "64001 /sdcard/nerra-auth.b64\n",
        "4 /sdcard/nerra-auth.b64\n!!!!",
        "2000 /sdcard/nerra-auth.b64\n",
    ],
)
async def test_incomplete_ui_transport_stops_and_cleans_files(raw):
    calls = []

    class Transport:
        async def phone_command(self, pad, command):
            calls.append(command)
            return raw if "uiautomator dump" in command else ""

    phone = module.InstagramLoginPhone(
        Transport(), "pad", "expected", package_name="com.instagram.clone"
    )
    with pytest.raises(OnboardingError, match="UI_TIMEOUT"):
        await phone.nodes()
    assert calls[-1].startswith("rm -f")


async def test_welcome_screen_opens_existing_account_login(monkeypatch):
    class WelcomePhone(FakePhone):
        def __init__(self):
            super().__init__()
            self.state = "welcome"

        async def phone_command(self, pad, command, **kwargs):
            if "uiautomator dump" in command and self.state == "welcome":
                return (
                    '<?xml version="1.0"?><hierarchy>'
                    + node("У меня уже есть профиль", "existing_account", y=400)
                    + "</hierarchy>"
                )
            return await super().phone_command(pad, command, **kwargs)

        async def phone_tap(self, pad, x, y, **kwargs):
            if self.state == "welcome" and y == 425:
                self.state = "login"
            else:
                await super().phone_tap(pad, x, y, **kwargs)

    async def sleep(_):
        pass

    async def code(_, **kwargs):
        return "123456"

    async def step(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    monkeypatch.setattr(module, "fresh_totp", code)
    transport = WelcomePhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    assert await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert transport.inputs == ["expected", "password-for-test", "123456"]


async def test_taps_use_actual_display_override_and_cache_size(monkeypatch):
    calls = []

    class Transport:
        async def phone_command(self, pad, command):
            calls.append(command)
            return "Physical size: 1440x3200\nOverride size: 1080x2340"

        async def phone_tap(self, pad, x, y, **kwargs):
            calls.append((x, y, kwargs))

    async def sleep(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    phone = module.InstagramLoginPhone(
        Transport(), "pad", "expected", package_name="com.instagram.clone"
    )
    for _ in range(2):
        await phone.tap_node({"bounds": "[100,2100][980,2230]"})
    assert calls == [
        "wm size",
        (540, 2165, {"width": 1080, "height": 2340}),
        (540, 2165, {"width": 1080, "height": 2340}),
    ]


async def test_language_pack_error_uses_builtin_english_before_login(monkeypatch):
    class LanguagePhone(FakePhone):
        def __init__(self):
            super().__init__()
            self.state = "language_error"

        async def phone_command(self, pad, command, **kwargs):
            if "uiautomator dump" in command and self.state == "language_error":
                return (
                    '<?xml version="1.0"?><hierarchy>'
                    + node(
                        "Cannot install Russian", "language_pack_loading_failed_message"
                    )
                    + node("Use English (US)", "use_english_button", y=400)
                    + "</hierarchy>"
                )
            return await super().phone_command(pad, command, **kwargs)

        async def phone_tap(self, pad, x, y, **kwargs):
            if self.state == "language_error" and y == 425:
                self.state = "login"
            else:
                await super().phone_tap(pad, x, y, **kwargs)

    async def sleep(_):
        pass

    async def code(_, **kwargs):
        return "123456"

    events = []

    async def step(value):
        events.append(value)

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    monkeypatch.setattr(module, "fresh_totp", code)
    transport = LanguagePhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    assert await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert events[0] == "APP_LANGUAGE_FALLBACK"
    assert transport.inputs == ["expected", "password-for-test", "123456"]


async def test_totp_login_button_is_refreshed_and_code_has_submission_time(monkeypatch):
    class CodePhone(FakePhone):
        async def phone_command(self, pad, command, **kwargs):
            result = await super().phone_command(pad, command, **kwargs)
            if "uiautomator dump" in command and self.state == "totp":
                result = result.replace("Confirm", "Log in").replace(
                    "/confirm", "/totp_submit"
                )
            return result

    async def sleep(_):
        pass

    budgets = []

    async def code(_, **kwargs):
        budgets.append(kwargs["min_remaining"])
        return "123456"

    async def step(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    monkeypatch.setattr(module, "fresh_totp", code)
    transport = CodePhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    assert await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert budgets == [20] and transport.inputs[-1] == "123456"


async def test_unidentified_existing_totp_screen_never_receives_a_code():
    transport = FakePhone()
    transport.state = "totp"
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )

    async def step(_):
        pass

    with pytest.raises(OnboardingError, match="TOTP_IDENTITY_UNVERIFIED"):
        await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert not transport.inputs


async def test_open_app_waits_for_the_assigned_android_user(monkeypatch):
    from app.services import vmos_phone_instagram as base

    class WrongUserPhone(FakePhone):
        checks = 0

        async def phone_command(self, pad, command, **kwargs):
            if command.startswith("dumpsys window"):
                self.checks += 1
                return f"mCurrentFocus=Window{{fixture u{11 if self.checks==1 else 10} com.instagram.clone/MainActivity}}"
            return await super().phone_command(pad, command, **kwargs)

    async def sleep(_):
        pass

    monkeypatch.setattr(base, "asyncio", NS(sleep=sleep))
    transport = WrongUserPhone()
    phone = module.InstagramLoginPhone(
        transport,
        "pad",
        "expected",
        android_user_id=10,
        package_name="com.instagram.clone",
    )
    await phone._open_app()
    assert transport.checks == 2


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("layout", ["nested", "siblings"])
async def test_button_children_inherit_disabled_state_and_clicks_use_button(
    enabled, layout
):
    from xml.sax.saxutils import quoteattr

    attrs = {
        "package": "com.instagram.clone",
        "class": "android.widget.Button",
        "content-desc": "Continue",
        "bounds": "[0,100][500,300]",
        "enabled": str(enabled).lower(),
        "clickable": "true",
    }
    text = node("Continue", cls="android.view.View", y=150)
    opening = (
        "<node " + " ".join(k + "=" + quoteattr(v) for k, v in attrs.items()) + ">"
    )
    xml = (
        "<hierarchy>"
        + opening
        + (text if layout == "nested" else "")
        + "</node>"
        + (text if layout == "siblings" else "")
        + "</hierarchy>"
    )

    class Transport:
        async def phone_command(self, pad, command):
            return xml if "uiautomator dump" in command else ""

    phone = module.InstagramLoginPhone(
        Transport(), "pad", "expected", package_name="com.instagram.clone"
    )
    nodes = await phone.nodes()
    target = phone.find(nodes, "continue")
    if enabled:
        assert target["class"] == "android.widget.Button"
    else:
        assert target is None


async def test_numeric_totp_input_never_uses_general_text_api(monkeypatch):
    commands = []

    class Transport:
        async def phone_command(self, pad, command):
            commands.append(command)
            return "Physical size: 1080x2340" if command == "wm size" else ""

        async def phone_tap(self, *args, **kwargs):
            pass

        async def phone_input_text(self, *args):
            raise AssertionError("Numeric TOTP must use verified digit input")

    async def sleep(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    phone = module.InstagramLoginPhone(
        Transport(), "pad", "expected", package_name="com.instagram.clone"
    )
    await phone.fill(
        {"bounds": "[90,1000][880,1100]", "text": ""}, "123456", numeric=True
    )
    assert commands[-1] == "input text 123456"
    with pytest.raises(OnboardingError):
        await phone.fill({"bounds": "[0,0][10,10]"}, "not-digits", numeric=True)


async def test_totp_does_not_press_back_and_leave_authentication_page(monkeypatch):
    class BackSensitivePhone(FakePhone):
        async def phone_command(self, pad, command, **kwargs):
            if command == "input keyevent 4" and self.state == "totp":
                self.state = "login"
            return await super().phone_command(pad, command, **kwargs)

    async def sleep(_):
        pass

    async def code(_, **kwargs):
        return "123456"

    async def step(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    monkeypatch.setattr(module, "fresh_totp", code)
    transport = BackSensitivePhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    assert await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert transport.state == "home"


async def test_post_login_finish_setup_popup_is_skipped(monkeypatch):
    class SetupPhone(FakePhone):
        async def phone_command(self, pad, command, **kwargs):
            if "uiautomator dump" in command and self.state == "setup":
                return (
                    "<hierarchy>"
                    + node("Завершите настройку аккаунта", "setup_message")
                    + node("Не сейчас", "not_now", y=400)
                    + "</hierarchy>"
                )
            return await super().phone_command(pad, command, **kwargs)

        async def phone_tap(self, pad, x, y, **kwargs):
            if self.state == "totp" and y == 325:
                self.state = "setup"
            elif self.state == "setup" and y == 425:
                self.state = "home"
            else:
                await super().phone_tap(pad, x, y, **kwargs)

    async def sleep(_):
        pass

    async def code(_, **kwargs):
        return "123456"

    async def step(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    monkeypatch.setattr(module, "fresh_totp", code)
    transport = SetupPhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    assert await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert transport.state == "home"


async def test_optional_navigation_tour_can_be_dismissed_without_auth_input(
    monkeypatch,
):
    class TourPhone(FakePhone):
        async def phone_command(self, pad, command, **kwargs):
            if "uiautomator dump" in command and self.state == "tour":
                return (
                    "<hierarchy>"
                    + node(
                        "Мы упростили навигацию, чтобы было легче находить Reels",
                        "tour_message",
                    )
                    + "</hierarchy>"
                )
            if command == "input keyevent 4" and self.state == "tour":
                self.state = "home"
                return ""
            return await super().phone_command(pad, command, **kwargs)

        async def phone_tap(self, pad, x, y, **kwargs):
            if self.state == "totp" and y == 325:
                self.state = "tour"
            else:
                await super().phone_tap(pad, x, y, **kwargs)

    async def sleep(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))

    async def code(_, **kwargs):
        return "123456"

    async def step(_):
        pass

    monkeypatch.setattr(module, "fresh_totp", code)
    transport = TourPhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    assert await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert transport.state == "home"
    assert transport.inputs == ["expected", "password-for-test", "123456"]


async def test_android_notifications_permission_is_declined_on_the_assigned_profile(
    monkeypatch,
):
    class PermissionPhone(FakePhone):
        def __init__(self):
            super().__init__()
            self.state = "permission"

        async def phone_command(self, pad, command, **kwargs):
            if command.startswith("dumpsys window") and self.state == "permission":
                return "mCurrentFocus=Window{fixture u0 com.android.permissioncontroller/GrantPermissionsActivity}"
            if "uiautomator dump" in command and self.state == "permission":
                return (
                    "<hierarchy>"
                    + node(
                        "Разрешить приложению Instagram отправлять уведомления?",
                        "permission_message",
                    )
                    + node(
                        "ЗАПРЕТИТЬ", "permission_deny_and_dont_ask_again_button", y=400
                    )
                    + "</hierarchy>"
                )
            return await super().phone_command(pad, command, **kwargs)

        async def phone_tap(self, pad, x, y, **kwargs):
            if self.state == "permission" and y == 425:
                self.state = "home"
            else:
                await super().phone_tap(pad, x, y, **kwargs)

    async def sleep(_):
        pass

    async def step(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    transport = PermissionPhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    assert not await phone.login("password-for-test", "JBSWY3DPEHPK3PXP", step)
    assert transport.state == "home" and not transport.inputs


async def test_login_info_is_saved_before_restarting_for_session_validation(
    monkeypatch,
):
    class SavedSessionPhone(FakePhone):
        def __init__(self):
            super().__init__()
            self.state = "save"

        async def phone_command(self, pad, command, **kwargs):
            if command.startswith("am force-stop") and self.state == "save":
                self.stops += 1
                self.state = "login"
                return ""
            if "uiautomator dump" in command and self.state == "save":
                return (
                    "<hierarchy>"
                    + node("Save your login info", "save_prompt")
                    + node("Save", "save_login", y=400)
                    + "</hierarchy>"
                )
            return await super().phone_command(pad, command, **kwargs)

        async def phone_tap(self, pad, x, y, **kwargs):
            if self.state == "save" and y == 425:
                self.state = "home"
            else:
                await super().phone_tap(pad, x, y, **kwargs)

    async def sleep(_):
        pass

    async def step(_):
        pass

    monkeypatch.setattr(module, "asyncio", NS(sleep=sleep))
    transport = SavedSessionPhone()
    phone = module.InstagramLoginPhone(
        transport, "pad", "expected", package_name="com.instagram.clone"
    )
    proof = await phone._validate_accessible_session(step)
    assert proof["sessionValid"] and proof["username"] == "expected"
    assert transport.stops == 1 and not transport.inputs
