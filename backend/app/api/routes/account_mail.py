"""Connect a user's Microsoft mailbox and read recent TikTok login codes."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Response
from fastapi.responses import RedirectResponse
from loguru import logger
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import ApiError, Invalid, NotFound
from app.db.models import Account, AccountMailbox, Platform
from app.services import account_mail

router = APIRouter(prefix="/accounts", tags=["account mail"])


class RecipientInput(BaseModel):
    recipient_email: EmailStr


class CodeSearch(BaseModel):
    since: datetime | None = None


class ImportedImapInput(BaseModel):
    mailbox_email: EmailStr
    client_id: UUID
    refresh_token: str = Field(min_length=50, max_length=8192)


async def _account(session: SessionDep, user_id: UUID, account_id: UUID) -> Account:
    account = await session.scalar(select(Account).where(
        Account.id == account_id, Account.user_id == user_id,
    ))
    if account is None:
        raise NotFound("Аккаунт не найден")
    if account.platform != Platform.tiktok:
        raise Invalid("Коды из почты пока доступны только для TikTok", "MAIL_PLATFORM_UNSUPPORTED")
    return account


async def _mailbox(session: SessionDep, user_id: UUID, account_id: UUID) -> AccountMailbox:
    await _account(session, user_id, account_id)
    mailbox = await session.get(AccountMailbox, account_id)
    if mailbox is None or mailbox.user_id != user_id:
        raise NotFound("Почта не подключена")
    return mailbox


@router.get("/{account_id}/mailbox")
async def mailbox_status(account_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    await _account(session, user.id, account_id)
    mailbox = await session.get(AccountMailbox, account_id)
    return {
        "configured": account_mail.configured(),
        "connected": mailbox is not None and mailbox.user_id == user.id,
        "provider": mailbox.provider if mailbox else None,
        "mailboxEmail": mailbox.mailbox_email if mailbox else None,
        "recipientEmail": mailbox.recipient_email if mailbox else None,
        "connectedAt": mailbox.connected_at.isoformat() if mailbox else None,
    }


@router.post("/{account_id}/mailbox/connect")
async def mailbox_connect(account_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    account = await _account(session, user.id, account_id)
    return {"authorizationUrl": account_mail.authorization_url(
        user.id, account_id, account.mailbox_email)}


@router.post("/{account_id}/mailbox/import-imap")
async def import_imap_mailbox(account_id: UUID, payload: ImportedImapInput,
                              user: CurrentUser, session: SessionDep) -> dict:
    await _account(session, user.id, account_id)
    mailbox = await account_mail.import_imap(
        session, user.id, account_id, str(payload.mailbox_email),
        str(payload.client_id), payload.refresh_token.strip(),
    )
    return {"connected": True, "provider": mailbox.provider,
            "mailboxEmail": mailbox.mailbox_email}


@router.get("/mail/oauth/callback")
async def microsoft_callback(
    user: CurrentUser, session: SessionDep, background: BackgroundTasks,
    state: str = "", code: str = "", error: str = "",
) -> RedirectResponse:
    # Fixed relative destination: OAuth responses never control a redirect URL.
    if error or not code:
        return RedirectResponse("/accounts?mail=error", status_code=303)
    account_id = account_mail.read_state(state, user.id)
    await _account(session, user.id, account_id)
    try:
        await account_mail.connect(session, user.id, account_id, code)
    except Exception as exc:
        # The browser callback must not render upstream error payloads or codes.
        logger.bind(module="account_mail").warning(
            "Microsoft mailbox connection failed: {}", type(exc).__name__,
        )
        return RedirectResponse("/accounts?mail=error", status_code=303)
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    if await session.get(TikTokOnboardingAccount, account_id):
        return RedirectResponse("/accounts/tiktok-onboarding?mail=connected", status_code=303)
    from app.api.routes.vmos import start_email_login
    try:
        await start_email_login(account_id, background, user, session)
    except ApiError:
        return RedirectResponse("/accounts?mail=connected&login=waiting", status_code=303)
    return RedirectResponse("/accounts?mail=connected&login=started", status_code=303)


@router.patch("/{account_id}/mailbox")
async def update_mailbox(
    account_id: UUID, payload: RecipientInput, user: CurrentUser, session: SessionDep,
) -> dict:
    mailbox = await _mailbox(session, user.id, account_id)
    mailbox.recipient_email = str(payload.recipient_email).strip().lower()
    await session.commit()
    return {"recipientEmail": mailbox.recipient_email}


@router.delete("/{account_id}/mailbox", status_code=204)
async def disconnect_mailbox(account_id: UUID, user: CurrentUser, session: SessionDep) -> Response:
    mailbox = await _mailbox(session, user.id, account_id)
    await session.delete(mailbox)
    await session.commit()
    return Response(status_code=204)


@router.post("/{account_id}/mailbox/tiktok-code")
async def tiktok_code(
    account_id: UUID, payload: CodeSearch, user: CurrentUser, session: SessionDep,
) -> Response:
    mailbox = await _mailbox(session, user.id, account_id)
    result = await account_mail.find_tiktok_code(session, mailbox, payload.since)
    from fastapi.responses import JSONResponse
    data = {"found": bool(result), "code": result[0] if result else None,
            "receivedAt": result[1].isoformat() if result else None}
    return JSONResponse(data, headers={"Cache-Control": "no-store"})
