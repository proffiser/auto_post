"""Microsoft webmail adapter. Standard sign-in only; challenges stop the job."""

import asyncio
from contextlib import asynccontextmanager
import json
import re
from urllib.parse import urlsplit
from playwright.async_api import async_playwright, Error as BrowserError
from app.core.config import settings
from app.services.mail_codes import from_headers
from app.services.onboarding_geo import OnboardingError

MS_HOSTS = {
    "go.microsoft.com",
    "www.microsoft.com",
    "outlook.live.com",
    "outlook.office.com",
    "outlook.office365.com",
    "outlook.cloud.microsoft",
    "login.live.com",
    "login.microsoftonline.com",
    "account.live.com",
    "account.microsoft.com",
    "login.microsoft.com",
}
MAIL_HOSTS = {
    "outlook.live.com",
    "outlook.office.com",
    "outlook.office365.com",
    "outlook.cloud.microsoft",
}
INBOX = re.compile(r"^(Inbox\b|Входящие\b|Boîte de réception\b)", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'+/=?^_`{|}~\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def owned_cookie_domain(value):
    domain = value.lstrip(".").casefold()
    return domain in {
        "live.com",
        "microsoft.com",
        "microsoftonline.com",
        "office.com",
        "office365.com",
        "cloud.microsoft",
    } or any(domain == host or domain.endswith("." + host) for host in MS_HOSTS)


def capture_state(state):
    # Marketing/CDN tracking cookies are unrelated to mailbox authentication.
    return validate_state(
        {
            "cookies": [
                c
                for c in state.get("cookies", [])
                if owned_cookie_domain(c.get("domain", ""))
            ],
            "origins": [
                o
                for o in state.get("origins", [])
                if urlsplit(o.get("origin", "")).scheme == "https"
                and urlsplit(o.get("origin", "")).hostname in MS_HOSTS
            ],
        }
    )


def validate_state(state):
    if (
        not isinstance(state, dict)
        or not isinstance(state.get("cookies", []), list)
        or not isinstance(state.get("origins", []), list)
    ):
        raise OnboardingError("MAIL_SESSION_INVALID")
    for cookie in state.get("cookies", []):
        if not owned_cookie_domain(cookie.get("domain", "")):
            raise OnboardingError("MAIL_SESSION_INVALID")
    for origin in state.get("origins", []):
        url = urlsplit(origin.get("origin", ""))
        if url.scheme != "https" or url.hostname not in MS_HOSTS:
            raise OnboardingError("MAIL_SESSION_INVALID")
    return state


def login_error(text):
    value = text.casefold()
    for code, tokens in [
        (
            "MAIL_CAPTCHA",
            (
                "help us beat the robots",
                "verify you're human",
                "prove you're not a robot",
                "captcha",
                "помогите нам победить роботов",
                "подтвердите, что вы человек",
            ),
        ),
        (
            "MAIL_RATE_LIMITED",
            (
                "too many requests",
                "too many attempts",
                "try again later",
                "слишком много попыток",
                "повторите попытку позже",
            ),
        ),
        (
            "EMAIL_AUTH_FAILED",
            (
                "your account or password is incorrect",
                "password is incorrect",
                "incorrect password",
                "that microsoft account doesn't exist",
                "неверный пароль",
                "неправильный пароль",
                "такой учетной записи microsoft не существует",
            ),
        ),
        (
            "MAIL_NEEDS_ATTENTION",
            (
                "verify your identity",
                "approve sign in request",
                "confirm your identity",
                "enter the code",
                "help us secure your account",
                "your account has been locked",
                "подтвердите свою личность",
                "подтвердите вход",
                "введите код",
                "ваша учетная запись заблокирована",
            ),
        ),
    ]:
        if any(token in value for token in tokens):
            return code
    return None


async def visible_one(locators):
    for locator in locators:
        matches = []
        for i in range(min(await locator.count(), 25)):
            item = locator.nth(i)
            if await item.is_visible():
                matches.append(item)
        if len(matches) == 1:
            return matches[0]
    return None


class MicrosoftWebmail:
    INBOX_URL = "https://outlook.live.com/mail/0/inbox"

    def __init__(self, page, context, email, password, before_password):
        self.page, self.context = page, context
        self.email, self.password = email, password
        self.before_password = before_password
        self.password_entered = False
        self.email_entered = False

    def trusted(self):
        url = urlsplit(self.page.url)
        if url.scheme != "https" or url.hostname not in MS_HOSTS:
            raise OnboardingError("MAIL_UNTRUSTED_PAGE")
        return url

    async def dismiss_recovery_reminder(self):
        """Dismiss only the optional reminder inside an already opened inbox."""
        url = self.trusted()
        if url.hostname not in MAIL_HOSTS or not url.path.startswith('/mail'):
            return False
        title = re.compile(r'^(Keep access to your account with a recovery method|Сохраните доступ к учетной записи с помощью способа восстановления)$', re.I)
        for role in ('dialog', 'alertdialog'):
            dialogs = self.page.get_by_role(role)
            for index in range(min(await dialogs.count(), 10)):
                dialog = dialogs.nth(index)
                if not await dialog.is_visible():
                    continue
                heading = await visible_one([dialog.get_by_text(title, exact=True)])
                if heading is None:
                    continue
                text = await dialog.inner_text()
                if self.email.casefold() not in {x.casefold() for x in EMAIL_RE.findall(text)}:
                    raise OnboardingError('EMAIL_ACCOUNT_MISMATCH')
                if login_error(text):
                    raise OnboardingError('MAIL_NEEDS_ATTENTION')
                button = await visible_one([dialog.get_by_role('button', name=re.compile(r'^(Not now|Не сейчас)$', re.I))])
                if button is None:
                    raise OnboardingError('MAIL_UNKNOWN_SCREEN')
                await button.click()
                return True
        return False

    async def identity(self):
        url = self.trusted()
        if url.hostname not in MAIL_HOSTS or not url.path.startswith("/mail"):
            return False
        # Favorites can show a second Inbox. This is only an existence check;
        # ownership is proved independently below, without clicking a folder.
        inbox_visible = False
        for locator in (self.page.get_by_role("treeitem", name=INBOX),
                        self.page.get_by_role("button", name=INBOX)):
            for index in range(min(await locator.count(), 25)):
                if await locator.nth(index).is_visible():
                    inbox_visible = True
                    break
            if inbox_visible:
                break
        if not inbox_visible:
            return False
        # Current Outlook exposes the owner's address in the primary mailbox
        # folder-tree header and no longer renders O365_MainLink_Me. Read only
        # direct title spans; message recipients and folder descendants cannot
        # establish the signed-in mailbox identity.
        titles = self.page.locator('[role="treeitem"][id^="primaryMailboxRoot_"] > span')
        owners = []
        for index in range(min(await titles.count(), 25)):
            title = titles.nth(index)
            if await title.is_visible():
                value = (await title.inner_text()).strip()
                if EMAIL_RE.fullmatch(value):
                    owners.append(value.casefold())
        if len(owners) > 1:
            raise OnboardingError("MAIL_IDENTITY_UNVERIFIED")
        if owners:
            if owners != [self.email.casefold()]:
                raise OnboardingError("EMAIL_ACCOUNT_MISMATCH")
            return True
        manager = await visible_one(
            [
                self.page.locator("#O365_MainLink_Me"),
                self.page.get_by_role(
                    "button",
                    name=re.compile(
                        r"^(Account manager|Диспетчер учетных записей|Диспетчер учётных записей|Gestionnaire de compte)",
                        re.I,
                    ),
                ),
            ]
        )
        if manager is None:
            return False
        label = (
            (await manager.get_attribute("aria-label") or "")
            + " "
            + (await manager.get_attribute("title") or "")
        )
        emails = {m.casefold() for m in EMAIL_RE.findall(label)}
        if not emails:
            await manager.click()
            try:
                owner = await visible_one(
                    [
                        self.page.locator("#mectrl_currentAccount_secondary"),
                        self.page.locator("#meControlFlyout").get_by_text(
                            self.email, exact=True
                        ),
                        self.page.locator("#mectrl_main_body").get_by_text(
                            self.email, exact=True
                        ),
                    ]
                )
                if owner:
                    emails = {
                        m.casefold() for m in EMAIL_RE.findall(await owner.inner_text())
                    }
            finally:
                await self.page.keyboard.press("Escape")
        if not emails:
            raise OnboardingError("MAIL_IDENTITY_UNVERIFIED")
        if emails != {self.email.casefold()}:
            raise OnboardingError("EMAIL_ACCOUNT_MISMATCH")
        return True

    async def ensure(self):
        await self.page.goto(self.INBOX_URL, wait_until="domcontentloaded")
        for _ in range(100):
            try:
                state = await self._advance_login()
                if state is not None:
                    return state
            except BrowserError as exc:
                if not any(
                    value in str(exc).casefold()
                    for value in (
                        "execution context was destroyed",
                        "cannot find context",
                        "navigation",
                    )
                ):
                    raise OnboardingError("MAIL_TIMEOUT") from None
                await self.page.wait_for_load_state("domcontentloaded", timeout=15000)
            await asyncio.sleep(0.5)
        raise OnboardingError("MAIL_UNKNOWN_SCREEN")

    async def inbox_readable(self):
        if (
            await self.page.get_by_role("option").count()
            or await self.page.get_by_role("row").count()
        ):
            return True
        empty = await visible_one(
            [
                self.page.get_by_text(
                    re.compile(
                        r"^(You're all caught up|Your inbox is empty|Nothing in Inbox|В папке нет сообщений|Папка .Входящие. пуста)",
                        re.I,
                    )
                )
            ]
        )
        return empty is not None

    async def restored_session(self):
        """Prove saved state survives a fresh browser context, without login."""
        await self.page.goto(self.INBOX_URL, wait_until="domcontentloaded")
        for _ in range(20):
            self.trusted()
            if await self.dismiss_recovery_reminder():
                continue
            if await self.identity() and await self.inbox_readable():
                return capture_state(await self.context.storage_state())
            text = await self.page.locator("body").inner_text(timeout=10000)
            if error := login_error(text):
                raise OnboardingError(error)
            await asyncio.sleep(0.5)
        raise OnboardingError("MAIL_SESSION_NOT_PERSISTED")

    async def message_headers(self, body=None):
        # Outlook uses message-header "More items" / "More message actions", distinct from
        # the toolbar's "More options". Never select the toolbar by position.
        more = None
        for _ in range(40):
            if await self.dismiss_recovery_reminder():
                continue
            more = await visible_one([
                self.page.get_by_role("main").get_by_role("button", name=re.compile(
                    r"^[\s\W]*(More actions|More items|More message actions|Дополнительные действия|Другие действия|Autres actions|Plus d.actions)[\s\W]*$", re.I)),
            ])
            if more is not None:
                break
            await asyncio.sleep(0.5)
        if more is None:
            raise OnboardingError("MAIL_UNKNOWN_SCREEN")
        await more.click()
        details_pattern = re.compile(
            r"^[\s\W]*(?:View message details|View message source|Просмотреть сведения о сообщении|Показать сведения о сообщении|Просмотреть источник сообщения|Afficher les détails du message|Afficher la source du message)[\s\W]*$", re.I)
        details = None
        view_opened = False
        for _ in range(12):
            if await self.dismiss_recovery_reminder():
                continue
            details = await visible_one([self.page.get_by_role("menuitem", name=details_pattern)])
            if details:
                break
            if not view_opened:
                view_pattern = re.compile(r"^[\s\W]*(?:View|Просмотр|Affichage)[\s\W]*$", re.I)
                view = await visible_one([self.page.get_by_role("menuitem", name=view_pattern)])
                if view:
                    await view.hover()
                    view_opened = True
                else:
                    view = await visible_one([self.page.get_by_role("button", name=view_pattern)])
                    if view:
                        await view.click()
                        view_opened = True
            await asyncio.sleep(0.25)
        if details is None:
            raise OnboardingError("MAIL_UNKNOWN_SCREEN")
        await details.click()
        # The dialog shell often appears before the RFC822 source loads.
        for _ in range(40):
            dialog = await visible_one([self.page.get_by_role("dialog")])
            if dialog:
                fields = dialog.locator("textarea")
                headers = await fields.input_value() if await fields.count() == 1 else await dialog.inner_text()
                match = re.search(r"(?m)^(?:Received|Return-Path|Delivered-To|MIME-Version|From):", headers)
                if match:
                    return headers[match.start():]
            await asyncio.sleep(0.25)
        raise OnboardingError("MAIL_MESSAGE_TIME_UNVERIFIED")

    async def _advance_login(self):
        url = self.trusted()
        if await self.dismiss_recovery_reminder():
            return None
        if await self.identity():
            if not await self.inbox_readable():
                return None
            return capture_state(await self.context.storage_state())
        text = await self.page.locator("body").inner_text(timeout=10000)
        if error := login_error(text):
            raise OnboardingError(error)
        if await self.page.locator(
            'iframe[src*="arkoselabs"], iframe[src*="hcaptcha"], iframe[src*="recaptcha"]'
        ).count():
            raise OnboardingError("MAIL_CAPTCHA")
        if self.trusted().hostname != url.hostname:
            return None
        # Credentials are entered only into Microsoft's top-level login form.
        if url.hostname in {
            "login.live.com",
            "login.microsoftonline.com",
            "login.microsoft.com",
        }:
            username = await visible_one(
                [
                    self.page.locator('input[name="loginfmt"]'),
                    self.page.locator("#i0116"),
                    self.page.locator("#usernameEntry"),
                ]
            )
            if username and not self.email_entered:
                await username.fill(self.email)
                submit = await visible_one(
                    [
                        self.page.locator("#idSIButton9"),
                        self.page.get_by_role(
                            "button", name=re.compile(r"^(Next|Далее)$", re.I)
                        ),
                    ]
                )
                if not submit:
                    raise OnboardingError("MAIL_UNKNOWN_SCREEN")
                self.email_entered = True
                await submit.click()
                return None
            password = await visible_one(
                [
                    self.page.locator('input[name="passwd"]'),
                    self.page.locator("#i0118"),
                    self.page.locator('input[type="password"]'),
                ]
            )
            if password and not self.password_entered:
                await self.before_password()
                self.password_entered = True
                await password.fill(self.password)
                submit = await visible_one(
                    [
                        self.page.locator("#idSIButton9"),
                        self.page.get_by_role(
                            "button", name=re.compile(r"^(Sign in|Войти|Next|Далее)$", re.I)
                        ),
                    ]
                )
                if not submit:
                    raise OnboardingError("MAIL_UNKNOWN_SCREEN")
                await submit.click()
                return None
            if any(
                value in text.casefold()
                for value in ("stay signed in", "оставаться в системе")
            ):
                yes = await visible_one(
                    [
                        self.page.locator("#idSIButton9"),
                        self.page.get_by_role(
                            "button", name=re.compile(r"^(Yes|Да)$", re.I)
                        ),
                    ]
                )
                if yes:
                    await yes.click()
                    return None
            alternate = await visible_one(
                [
                    self.page.locator("#idA_PWD_SwitchToPassword"),
                    self.page.get_by_role(
                        "button",
                        name=re.compile(
                            r"^(Use your password|Использовать пароль|Войти с помощью пароля)$",
                            re.I,
                        ),
                    ),
                ]
            )
            if alternate and not self.password_entered:
                await alternate.click()
                return None
        elif url.hostname == "www.microsoft.com" and "outlook" in url.path.casefold():
            # Unauthenticated /mail URLs can redirect to Microsoft's public
            # Outlook landing page. Follow its Outlook sign-in destination;
            # credentials are never filled into a marketing/account page.
            choices = []
            links = self.page.get_by_role(
                "link", name=re.compile(r"^(Sign in|Войти|Se connecter)$", re.I)
            )
            for i in range(min(await links.count(), 30)):
                link = links.nth(i)
                href = await link.get_attribute("href") or ""
                destination = urlsplit(href)
                if (
                    destination.scheme == "https"
                    and (
                        (
                            destination.hostname == "outlook.live.com"
                            and destination.path.startswith(("/owa", "/mail"))
                        )
                        or (
                            destination.hostname == "go.microsoft.com"
                            and destination.path.startswith("/fwlink")
                        )
                    )
                    and await link.is_visible()
                ):
                    choices.append(href)
            if choices:
                choices.sort(key=lambda href: "nlp=1" not in urlsplit(href).query)
                await self.page.goto(choices[0], wait_until="domcontentloaded")
                return None
        elif url.hostname in MAIL_HOSTS:
            sign_in = await visible_one(
                [
                    self.page.get_by_role(
                        "link", name=re.compile(r"^(Sign in|Войти)$", re.I)
                    ),
                    self.page.get_by_role(
                        "button", name=re.compile(r"^(Sign in|Войти)$", re.I)
                    ),
                ]
            )
            if sign_in and not self.email_entered:
                await sign_in.click()
                return None

    async def messages(self, since, platform):
        await self.page.goto(self.INBOX_URL, wait_until="domcontentloaded")
        for _ in range(20):
            if await self.dismiss_recovery_reminder():
                continue
            if await self.identity() and await self.inbox_readable():
                break
            if self.trusted().hostname not in MAIL_HOSTS:
                raise OnboardingError("MAIL_SESSION_EXPIRED")
            await asyncio.sleep(0.5)
        else:
            raise OnboardingError("MAIL_INBOX_UNAVAILABLE")
        rows = self.page.get_by_role("option").filter(
            has_text=re.compile(platform, re.I)
        )
        if not await rows.count():
            rows = self.page.get_by_role("row").filter(
                has_text=re.compile(platform, re.I)
            )
        messages = []
        for i in range(min(await rows.count(), 20)):
            await rows.nth(i).click()
            body = None
            # Outlook can show the selected message's skeleton for longer
            # than five seconds while loading through the mailbox proxy.
            for _ in range(60):
                if await self.dismiss_recovery_reminder():
                    continue
                body = await visible_one([
                    self.page.locator('[role="document"]'),
                    self.page.locator('[aria-label="Message body"]'),
                    self.page.locator('[aria-label="Текст сообщения"]'),
                ])
                if body:
                    break
                await asyncio.sleep(0.5)
            if body is None:
                raise OnboardingError("MAIL_UNKNOWN_SCREEN")
            headers = await self.message_headers(body)
            content = await body.inner_text()
            messages.append(from_headers(headers, content))
            await self.page.keyboard.press("Escape")
        return messages


@asynccontextmanager
async def microsoft_browser(email, password, saved_state, proxy, before_password):
    async with async_playwright() as playwright:
        options = {"headless": True}
        if settings.playwright_channel.strip():
            options["channel"] = settings.playwright_channel.strip()
        if proxy:
            options["proxy"] = proxy
        browser = await playwright.chromium.launch(**options)
        contexts = []
        try:
            async def create(state):
                context = await browser.new_context(
                    storage_state=validate_state(state) if state else None,
                    locale="en-US", viewport={"width": 1440, "height": 1000},
                    accept_downloads=False, service_workers="block")
                contexts.append(context)
                context.set_default_timeout(15000)
                page = await context.new_page()
                return MicrosoftWebmail(page, context, email, password, before_password)

            provider = PersistentWebmail(await create(saved_state), create)
            yield provider
        finally:
            for context in reversed(contexts):
                await context.close()
            await browser.close()


class PersistentWebmail:
    def __init__(self, current, create):
        self.current, self.create = current, create

    async def ensure(self):
        state = await self.current.ensure()
        await self.current.context.close()
        self.current = await self.create(state)
        return await self.current.restored_session()

    async def messages(self, since, platform):
        return await self.current.messages(since, platform)
