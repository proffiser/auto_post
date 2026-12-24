"""Conservative email-code login on a VMOS TikTok app.

Every screen transition is recognized before a tap. Unknown challenges are
left for the account owner; a code is never logged or stored in a task.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from app.services import account_mail
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_profile_phone import ProfilePhone
from app.services.vmos_screen import screen as read_screen


class LoginNeedsOwner(VMOSCloudError):
    pass


_LOGIN = ("Log in", "Войти", "Se connecter")
_METHOD = ("Use phone / email / username", "Use phone or email", "Телефон / почта / имя пользователя",
           "Телефон / почта / логин", "Utiliser téléphone / e-mail / nom d'utilisateur")
_EMAIL_TAB = ("Email / Username", "Email/Username", "Почта / имя пользователя",
              "Почта / логин", "E-mail / nom d'utilisateur")
_EMAIL_FIELD = ("Email or username", "Email", "Электронная почта", "Почта", "E-mail")
_CONTINUE = ("Continue", "Продолжить", "Continuer")
_CODE_PROMPT = ("Check your email", "Enter code", "Verification code", "Введите код",
                "Проверьте почту", "Код подтверждения", "Vérifie tes e-mails", "Code de vérification")
_CODE_FIELD = ("6-digit code", "Verification code", "Enter code", "Код подтверждения",
               "Введите код", "Code de vérification")
_CHALLENGE = ("Captcha", "Verify you're human", "Проверка безопасности", "Confirm on another device",
              "Подтвердите на другом устройстве", "Send SMS", "Отправить SMS")


async def _tap_label(vmos, pad_code: str, labels: tuple[str, ...]) -> bool:
    phone = ProfilePhone(vmos, pad_code)
    nodes = await phone.visible_nodes()
    for label in labels:
        match = next((node for node in nodes if node.enabled and
                      label.casefold() in (node.text or node.description).casefold()
                      and node.bounds[0] >= 0), None)
        if match is not None:
            await vmos.phone_tap(pad_code, *match.center)
            await asyncio.sleep(2)
            return True
    current = await read_screen(vmos, pad_code)
    for label in labels:
        match = current.find(label)
        if match is not None:
            await vmos.phone_tap(pad_code, *match.center)
            await asyncio.sleep(2)
            return True
    return False


async def _input_at_label(vmos, pad_code: str, labels: tuple[str, ...],
                          value: str) -> bool:
    current = await read_screen(vmos, pad_code)
    nodes = await ProfilePhone(vmos, pad_code).visible_nodes()
    if not any(current.find(label) for label in labels) and not any(
        label.casefold() in (node.text or node.description).casefold()
        for label in labels for node in nodes
    ):
        return False
    editable = [node for node in nodes
                if node.enabled and node.kind.endswith("EditText")]
    if len(editable) == 1:
        await vmos.phone_tap(pad_code, *editable[0].center)
        await asyncio.sleep(1)
    elif not await _tap_label(vmos, pad_code, labels):
        return False
    await vmos.phone_input_text(pad_code, value)
    await asyncio.sleep(2)
    return True


async def _wait_code(session_factory, mailbox_id, since: datetime) -> str:
    deadline = datetime.now(UTC) + timedelta(seconds=90)
    while datetime.now(UTC) < deadline:
        async with session_factory() as session:
            from app.db.models import AccountMailbox
            mailbox = await session.get(AccountMailbox, mailbox_id)
            if mailbox is None:
                raise LoginNeedsOwner("Почта отключена во время входа.")
            found = await account_mail.find_tiktok_code(session, mailbox, since)
        if found is not None:
            return found[0]
        await asyncio.sleep(5)
    raise LoginNeedsOwner("Код TikTok не пришёл за 90 секунд. Проверьте почту и телефон.")


async def login_with_email(vmos, pad_code: str, expected_handle: str,
                           email: str, session_factory, mailbox_id,
                           phase) -> None:
    phone = TikTokPhone(vmos, pad_code, expected_handle)
    try:
        await phone.verify_account()
        return
    except Exception:
        # The screen is checked again below; no action is taken on this exception.
        pass
    await vmos.phone_command(
        pad_code, "monkey -p com.ss.android.ugc.trill -c android.intent.category.LAUNCHER 1")
    await asyncio.sleep(3)
    await phase("opening_login")
    for _ in range(4):
        current = await read_screen(vmos, pad_code)
        if any(current.find(label) for label in _CHALLENGE):
            raise LoginNeedsOwner("TikTok запросил дополнительную проверку. Завершите её на телефоне.")
        if any(current.find(label) for label in _CODE_PROMPT):
            break
        if any(current.find(label) for label in _METHOD):
            await _tap_label(vmos, pad_code, _METHOD)
        elif any(current.find(label) for label in _EMAIL_TAB):
            await _tap_label(vmos, pad_code, _EMAIL_TAB)
        elif any(current.find(label) for label in _EMAIL_FIELD):
            await phase("entering_email")
            if not await _input_at_label(vmos, pad_code, _EMAIL_FIELD, email):
                raise LoginNeedsOwner("Не найдено поле почты TikTok.")
            since = datetime.now(UTC) - timedelta(seconds=2)
            if not await _tap_label(vmos, pad_code, _CONTINUE):
                raise LoginNeedsOwner("TikTok не показал кнопку продолжения после почты.")
            break
        elif any(current.find(label) for label in _LOGIN):
            await _tap_label(vmos, pad_code, _LOGIN)
        else:
            raise LoginNeedsOwner("Не удалось распознать экран входа TikTok. Продолжите вход вручную.")
    else:
        raise LoginNeedsOwner("TikTok не показал ввод почты.")
    if "since" not in locals():
        # A code prompt was already open: only accept a newly requested code.
        raise LoginNeedsOwner("На телефоне уже ожидается код. Запросите новый код вручную.")
    await phase("waiting_email")
    for _ in range(8):
        current = await read_screen(vmos, pad_code)
        if any(current.find(label) for label in _CODE_PROMPT):
            break
        if any(current.find(label) for label in _CHALLENGE):
            raise LoginNeedsOwner("TikTok запросил дополнительную проверку. Завершите её на телефоне.")
        await asyncio.sleep(2)
    else:
        raise LoginNeedsOwner("TikTok не показал поле кода. Проверьте вход на телефоне.")
    code = await _wait_code(session_factory, mailbox_id, since)
    await phase("entering_code")
    try:
        if not await _input_at_label(vmos, pad_code, _CODE_FIELD, code):
            raise LoginNeedsOwner("Код найден, но TikTok не показал поле для него.")
    finally:
        code = ""
    await _tap_label(vmos, pad_code, _CONTINUE)
    await phase("verifying_profile")
    for _ in range(6):
        await asyncio.sleep(3)
        try:
            await phone.verify_account()
            return
        except Exception:
            continue
    raise LoginNeedsOwner("Код введён, но нужный профиль не подтвердился. Проверьте телефон.")
