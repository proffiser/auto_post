from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.mail_browser import MicrosoftWebmail
from app.services.onboarding_geo import OnboardingError


class Locator:
    def __init__(self, visible=False, body=""):
        self.visible = visible
        self.body = body
        self.fill = AsyncMock()
        self.click = AsyncMock()

    async def count(self):
        return int(self.visible)

    def nth(self, _index):
        return self

    async def is_visible(self):
        return self.visible

    async def inner_text(self, **_kwargs):
        return self.body


class PasswordPage:
    def __init__(self, label, host="login.live.com"):
        self.url = f"https://{host}/oauth20_authorize.srf"
        self.label = label
        self.password = Locator(True)
        self.submit = Locator(True)

    def locator(self, selector):
        if selector == "body":
            return Locator(True, "Enter your password")
        if selector in {'input[name="passwd"]', "#i0118", 'input[type="password"]'}:
            return self.password
        return Locator()

    def get_by_role(self, role, name):
        if role == "button" and name.fullmatch(self.label):
            return self.submit
        return Locator()


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["Next", "Далее", "Sign in", "Войти"])
async def test_password_form_submits_once_with_current_microsoft_button(label):
    page = PasswordPage(label)
    before = AsyncMock()
    provider = MicrosoftWebmail(page, SimpleNamespace(), "sample@example.test", "test-secret", before)
    provider.identity = AsyncMock(return_value=False)

    assert await provider._advance_login() is None
    before.assert_awaited_once()
    page.password.fill.assert_awaited_once_with("test-secret")
    page.submit.click.assert_awaited_once()

    await provider._advance_login()
    before.assert_awaited_once()
    page.password.fill.assert_awaited_once()
    page.submit.click.assert_awaited_once()


@pytest.mark.asyncio
async def test_next_button_does_not_allow_password_entry_on_untrusted_host():
    page = PasswordPage("Next", host="untrusted.example")
    before = AsyncMock()
    provider = MicrosoftWebmail(page, SimpleNamespace(), "sample@example.test", "test-secret", before)

    with pytest.raises(OnboardingError, match="MAIL_UNTRUSTED_PAGE"):
        await provider._advance_login()
    before.assert_not_awaited()
    page.password.fill.assert_not_awaited()
    page.submit.click.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('owner,expected', [('sample@example.test', True), ('foreign@example.test', False)])
async def test_only_owned_optional_inbox_reminder_can_be_dismissed(owner,expected):
    class Dialog(Locator):
        def __init__(self):
            super().__init__(True, 'Keep access to your account with a recovery method\nTo keep access to '+owner)
            self.dismiss=Locator(True)
        def get_by_text(self, name, exact=False):
            return Locator(bool(name.fullmatch('Keep access to your account with a recovery method')))
        def get_by_role(self, role, name):
            return self.dismiss if role=='button' and name.fullmatch('Not now') else Locator()
    dialog=Dialog()
    class Page:
        url='https://outlook.live.com/mail/'
        def get_by_role(self, role):return dialog if role=='dialog' else Locator()
    provider=MicrosoftWebmail(Page(),SimpleNamespace(),'sample@example.test','',AsyncMock())
    if expected:
        assert await provider.dismiss_recovery_reminder()
        dialog.dismiss.click.assert_awaited_once()
    else:
        with pytest.raises(OnboardingError,match='EMAIL_ACCOUNT_MISMATCH'):
            await provider.dismiss_recovery_reminder()
        dialog.dismiss.click.assert_not_awaited()


@pytest.mark.asyncio
async def test_verification_dialog_is_never_dismissed_as_reminder():
    class Dialog(Locator):
        def get_by_text(self,*args,**kwargs):return Locator(False)
        def get_by_role(self,*args,**kwargs):raise AssertionError('must not click a verification control')
    class Page:
        url='https://outlook.live.com/mail/'
        def get_by_role(self,role):return Dialog(True,'Verify your identity') if role=='dialog' else Locator()
    provider=MicrosoftWebmail(Page(),SimpleNamespace(),'sample@example.test','',AsyncMock())
    assert not await provider.dismiss_recovery_reminder()


@pytest.mark.asyncio
@pytest.mark.parametrize('owner,valid',[('sample@example.test',True),('foreign@example.test',False)])
async def test_duplicate_favorite_inbox_does_not_replace_exact_owner_check(owner,valid):
    class Many:
        def __init__(self,items):self.items=items
        async def count(self):return len(self.items)
        def nth(self,index):return self.items[index]
    class Page:
        url='https://outlook.live.com/mail/'
        def get_by_role(self,role,name=None):
            return Many([Locator(True,'Inbox'),Locator(True,'Inbox')]) if role=='treeitem' else Many([])
        def locator(self,selector):
            assert selector=='[role="treeitem"][id^="primaryMailboxRoot_"] > span'
            return Many([Locator(True,owner)])
    provider=MicrosoftWebmail(Page(),SimpleNamespace(),'sample@example.test','',AsyncMock())
    if valid:assert await provider.identity()
    else:
        with pytest.raises(OnboardingError,match='EMAIL_ACCOUNT_MISMATCH'):
            await provider.identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('late_reminder', [False, True])
@pytest.mark.parametrize('message_menu', ['More items …', 'More actions', 'More message actions'])
async def test_message_source_waits_for_headers_and_uses_message_menu(monkeypatch, late_reminder, message_menu):
    from app.services import mail_browser
    state = {"more": False, "view": False, "dialog": False, "reads": 0, "header_checks": 0,
             "reminder_blocked": late_reminder, "reminder_dismissed": False}
    seen = []

    class Item(Locator):
        def __init__(self, visible=False, body=""):
            self.visible, self.body = visible, body

        async def click(self):
            state[self.body] = True

        async def hover(self):
            raise AssertionError("The View button opens by click, not hover")

        async def inner_text(self):
            state["reads"] += 1
            return ("Loading" if state["reads"] < 3 else
                    "Message source\nReceived: by inbox; Tue, 10 Nov 2026 12:00:00 +0000\nFrom: no-reply@tiktok.com\n")

        def locator(self, selector):
            return Locator()

    class Page:
        def get_by_role(self, role, name=None):
            if role == "main":
                return self
            if role == "dialog":
                return Item(state["dialog"])
            state["header_checks"] += 1
            labels = [
                ("button", "More options", True, "wrong-toolbar"),
                ("button", message_menu, state["header_checks"] >= 3 and not state['reminder_blocked'], "more"),
                ("button", "View …", state["more"], "view"),
                ("menuitem", "↗ View message source", state["view"], "dialog"),
            ]
            for kind, label, visible, target in labels:
                if role == kind and visible and name.fullmatch(label):
                    seen.append(label)
                    item = Item(True, target)
                    return item
            return Locator()

    monkeypatch.setattr(mail_browser.asyncio, "sleep", AsyncMock())
    provider = MicrosoftWebmail(Page(), SimpleNamespace(), "sample@example.test", "", AsyncMock())
    async def reminder():
        if state['reminder_blocked'] and state['header_checks']:
            state['reminder_blocked'] = False
            state['reminder_dismissed'] = True
            return True
        return False
    provider.dismiss_recovery_reminder = AsyncMock(side_effect=reminder)
    result = await provider.message_headers()
    assert result.startswith("Received:")
    assert state["reads"] == 3 and "wrong-toolbar" not in state
    assert "View …" in seen and "↗ View message source" in seen
    assert state['reminder_dismissed'] is late_reminder
