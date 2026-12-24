"""Microsoft Graph mailbox access for TikTok email verification codes.

Only a delegated, user-consented refresh token is persisted. Message bodies and
codes are read transiently and never written to the database or application log.
"""

import asyncio
import html
import imaplib
import re
import secrets
import time
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.crypto import decrypt, encrypt
from app.core.errors import ApiError
from app.db.models import AccountMailbox

AUTH_BASE = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
GRAPH_BASE = "https://graph.microsoft.com/v1.0"
SCOPES = "offline_access Mail.Read User.Read"
IMAP_SCOPE = "https://outlook.office.com/IMAP.AccessAsUser.All offline_access"
CODE_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")
CONTEXT_RE = re.compile(
    r"(?:verification|security|one.time|login|confirmation|code|passcode|otp|"
    r"подтвержд|проверк|код)", re.IGNORECASE
)


def configured() -> bool:
    return bool(
        settings.microsoft_client_id.strip()
        and settings.microsoft_client_secret.strip()
        and settings.microsoft_redirect_uri.strip()
    )


def require_config() -> None:
    if not configured():
        raise ApiError(
            "Подключение Microsoft пока не настроено на тестовом сайте",
            "MAIL_OAUTH_NOT_CONFIGURED", 503,
        )


def authorization_url(user_id: UUID, account_id: UUID, login_hint: str | None = None) -> str:
    require_config()
    state = jwt.encode(
        {
            "purpose": "account-mail-oauth",
            "user_id": str(user_id),
            "account_id": str(account_id),
            "nonce": secrets.token_urlsafe(16),
            "exp": int(time.time()) + 600,
        },
        settings.secret_key,
        algorithm="HS256",
    )
    query = urlencode({
        "client_id": settings.microsoft_client_id,
        "response_type": "code",
        "redirect_uri": settings.microsoft_redirect_uri,
        "response_mode": "query",
        "scope": SCOPES,
        "prompt": "select_account",
        "state": state,
        **({"login_hint": login_hint} if login_hint else {}),
    })
    return f"{AUTH_BASE}/authorize?{query}"


def read_state(state: str, user_id: UUID) -> UUID:
    try:
        data = jwt.decode(state, settings.secret_key, algorithms=["HS256"])
        if data.get("purpose") != "account-mail-oauth" or data.get("user_id") != str(user_id):
            raise ValueError("state mismatch")
        return UUID(data["account_id"])
    except (jwt.PyJWTError, ValueError, KeyError, TypeError) as exc:
        raise ApiError("Срок подключения почты истёк. Начните ещё раз.", "MAIL_OAUTH_STATE_INVALID", 400) from exc


async def _token_request(data: dict[str, str]) -> dict:
    require_config()
    payload = {
        "client_id": settings.microsoft_client_id,
        "client_secret": settings.microsoft_client_secret,
        "redirect_uri": settings.microsoft_redirect_uri,
        "scope": SCOPES,
        **data,
    }
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(f"{AUTH_BASE}/token", data=payload)
        response.raise_for_status()
        result = response.json()
        if not result.get("access_token"):
            raise ValueError("missing access token")
        return result
    except (httpx.HTTPError, ValueError) as exc:
        # Microsoft may echo credentials or authorization codes in error details.
        raise ApiError("Microsoft не подтвердил доступ к почте. Подключите её ещё раз.", "MAIL_OAUTH_FAILED", 502) from exc


async def _imap_token_request(client_id: str, refresh_token: str) -> dict:
    """Refresh an imported personal Outlook token using its original app ID."""
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(f"{AUTH_BASE}/token", data={
                "client_id": client_id,
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "scope": IMAP_SCOPE,
            })
        response.raise_for_status()
        result = response.json()
        if not result.get("access_token"):
            raise ValueError("missing access token")
        return result
    except (httpx.HTTPError, ValueError) as exc:
        # Microsoft errors may echo the submitted token; never relay them.
        raise ApiError("Токен IMAP недействителен. Подключите почту заново.",
                       "MAIL_IMAP_TOKEN_INVALID", 422) from exc


def _imap_connection(email: str, access_token: str) -> imaplib.IMAP4_SSL:
    connection = imaplib.IMAP4_SSL("outlook.office365.com", 993, timeout=20)
    try:
        connection.authenticate(
            "XOAUTH2",
            lambda _: f"user={email}\x01auth=Bearer {access_token}\x01\x01".encode(),
        )
        return connection
    except Exception:
        try:
            connection.logout()
        except Exception:
            pass
        raise


def _imap_probe(email: str, access_token: str) -> None:
    try:
        connection = _imap_connection(email, access_token)
        try:
            status, _ = connection.select("INBOX", readonly=True)
            if status != "OK":
                raise imaplib.IMAP4.error("INBOX unavailable")
        finally:
            connection.logout()
    except (imaplib.IMAP4.error, OSError) as exc:
        raise ApiError("Не удалось открыть этот ящик через IMAP OAuth.",
                       "MAIL_IMAP_AUTH_FAILED", 422) from exc


def _imap_messages(email: str, access_token: str, since: datetime) -> list[dict]:
    """Read only recent, small messages; never persist mail content."""
    messages: list[dict] = []
    try:
        connection = _imap_connection(email, access_token)
        try:
            status, _ = connection.select("INBOX", readonly=True)
            if status != "OK":
                raise imaplib.IMAP4.error("INBOX unavailable")
            status, rows = connection.uid("SEARCH", None, "SINCE", since.strftime("%d-%b-%Y"))
            if status != "OK" or not rows:
                return messages
            for uid in rows[0].split()[-50:][::-1]:
                status, metadata = connection.uid("FETCH", uid, "(RFC822.SIZE INTERNALDATE)")
                if status != "OK" or not metadata:
                    continue
                header = metadata[0][0] if isinstance(metadata[0], tuple) else metadata[0]
                if not isinstance(header, bytes):
                    continue
                size = re.search(rb"RFC822.SIZE (\d+)", header)
                stamp = re.search(rb'INTERNALDATE "([^\"]+)"', header)
                if not size or not stamp or int(size.group(1)) > 1_000_000:
                    continue
                try:
                    received = datetime.strptime(stamp.group(1).decode("ascii"),
                                                 "%d-%b-%Y %H:%M:%S %z")
                except (UnicodeDecodeError, ValueError):
                    continue
                if received < since:
                    continue
                status, fetched = connection.uid("FETCH", uid, "(BODY.PEEK[])")
                if status != "OK" or not fetched or not isinstance(fetched[0], tuple):
                    continue
                raw = fetched[0][1]
                if not isinstance(raw, bytes) or len(raw) > 1_000_000:
                    continue
                parsed = BytesParser(policy=policy.default).parsebytes(raw)
                body_part = parsed.get_body(preferencelist=("plain", "html"))
                body = body_part.get_content() if body_part else ""
                senders = getaddresses(parsed.get_all("from", []))
                messages.append({
                    "receivedDateTime": received.isoformat(),
                    "from": {"emailAddress": {"address": senders[0][1] if senders else ""}},
                    "toRecipients": [{"emailAddress": {"address": address}}
                                     for _, address in getaddresses(parsed.get_all("to", []))],
                    "subject": str(parsed.get("subject", "")),
                    "body": {"content": str(body)},
                })
        finally:
            connection.logout()
    except (imaplib.IMAP4.error, OSError, UnicodeError) as exc:
        raise ApiError("Не удалось прочитать почту через IMAP.",
                       "MAIL_IMAP_READ_FAILED", 502) from exc
    return messages


async def import_imap(session: AsyncSession, user_id: UUID, account_id: UUID,
                      email: str, client_id: str, refresh_token: str) -> AccountMailbox:
    token = await _imap_token_request(client_id, refresh_token)
    await asyncio.to_thread(_imap_probe, email, token["access_token"])
    mailbox = await session.get(AccountMailbox, account_id)
    if mailbox is None:
        mailbox = AccountMailbox(account_id=account_id, user_id=user_id)
        session.add(mailbox)
    mailbox.provider = "microsoft_imap"
    mailbox.mailbox_email = email.lower()
    mailbox.recipient_email = email.lower()
    mailbox.oauth_client_id = client_id
    mailbox.refresh_token_encrypted = encrypt(token.get("refresh_token") or refresh_token)
    mailbox.connected_at = datetime.now(UTC)
    await session.commit()
    return mailbox


async def _graph_get(access_token: str, path: str, params: dict | None = None) -> dict:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                f"{GRAPH_BASE}{path}",
                params=params,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    'Prefer': 'outlook.body-content-type="text"',
                },
            )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ApiError("Не удалось прочитать почту Microsoft. Повторите попытку.", "MAIL_READ_FAILED", 502) from exc


async def connect(session: AsyncSession, user_id: UUID, account_id: UUID, code: str) -> AccountMailbox:
    tokens = await _token_request({"grant_type": "authorization_code", "code": code})
    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        raise ApiError("Microsoft не предоставил длительный доступ к почте", "MAIL_REFRESH_TOKEN_MISSING", 502)
    profile = await _graph_get(tokens["access_token"], "/me", {"$select": "mail,userPrincipalName"})
    email = (profile.get("mail") or profile.get("userPrincipalName") or "").strip().lower()
    if "@" not in email:
        raise ApiError("Microsoft не сообщил адрес почтового ящика", "MAIL_ADDRESS_MISSING", 502)
    mailbox = await session.get(AccountMailbox, account_id)
    if mailbox is None:
        mailbox = AccountMailbox(account_id=account_id, user_id=user_id)
        session.add(mailbox)
    mailbox.provider = "microsoft"
    mailbox.oauth_client_id = None
    mailbox.mailbox_email = email
    mailbox.recipient_email = email
    mailbox.refresh_token_encrypted = encrypt(refresh_token)
    mailbox.connected_at = datetime.now(UTC)
    await session.commit()
    return mailbox


async def _access_token(session: AsyncSession, mailbox: AccountMailbox) -> str:
    if mailbox.provider == "microsoft_imap":
        if not mailbox.oauth_client_id:
            raise ApiError("Не указан ID приложения для IMAP.", "MAIL_IMAP_CLIENT_MISSING", 422)
        result = await _imap_token_request(
            mailbox.oauth_client_id, decrypt(mailbox.refresh_token_encrypted))
    else:
        result = await _token_request({
            "grant_type": "refresh_token",
            "refresh_token": decrypt(mailbox.refresh_token_encrypted),
        })
    rotated = result.get("refresh_token")
    if rotated:
        mailbox.refresh_token_encrypted = encrypt(rotated)
        await session.commit()
    return result["access_token"]


def _tiktok_sender(address: str) -> bool:
    domain = address.strip().lower().rsplit("@", 1)[-1]
    return domain == "tiktok.com" or domain.endswith(".tiktok.com")


def _message_code(message: dict, recipient: str, since: datetime) -> tuple[str, datetime] | None:
    try:
        received = datetime.fromisoformat(message["receivedDateTime"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return None
    if received.tzinfo is None or received < since:
        return None
    sender = (((message.get("from") or {}).get("emailAddress") or {}).get("address") or "")
    if not _tiktok_sender(sender):
        return None
    recipients = {
        ((row.get("emailAddress") or {}).get("address") or "").strip().lower()
        for row in message.get("toRecipients") or []
    }
    if recipient.lower() not in recipients:
        return None
    subject = message.get("subject") or ""
    body = (message.get("body") or {}).get("content") or ""
    text = html.unescape(re.sub(r"<[^>]*>", " ", f"{subject} {body}"))
    if "tiktok" not in text.lower():
        return None
    candidates = list(CODE_RE.finditer(text))
    if len(candidates) == 1:
        return candidates[0].group(), received
    contextual = {
        match.group()
        for match in candidates
        if CONTEXT_RE.search(text[max(0, match.start() - 55):min(len(text), match.end() + 55)])
    }
    if len(contextual) == 1:
        return contextual.pop(), received
    return None


async def find_tiktok_code(
    session: AsyncSession, mailbox: AccountMailbox, since: datetime | None = None,
) -> tuple[str, datetime] | None:
    now = datetime.now(UTC)
    since = since or now - timedelta(minutes=5)
    if since.tzinfo is None or since < now - timedelta(minutes=10) or since > now + timedelta(seconds=30):
        raise ApiError("Искать код можно только за последние 10 минут", "MAIL_SEARCH_WINDOW_INVALID", 422)
    token = await _access_token(session, mailbox)
    if getattr(mailbox, "provider", "microsoft") == "microsoft_imap":
        data = {"value": await asyncio.to_thread(
            _imap_messages, mailbox.mailbox_email, token, since)}
    else:
        data = await _graph_get(token, "/me/messages", {
            "$select": "receivedDateTime,from,toRecipients,subject,body",
            "$filter": f"receivedDateTime ge {since.isoformat().replace('+00:00', 'Z')}",
            "$orderby": "receivedDateTime desc",
            "$top": "50",
        })
    matches = []
    for message in data.get("value") or []:
        result = _message_code(message, mailbox.recipient_email, since)
        if result:
            matches.append(result)
    if len({code for code, _ in matches}) > 1:
        raise ApiError(
            "Пришло несколько разных кодов TikTok. Запросите новый и повторите поиск.",
            "MAIL_CODE_AMBIGUOUS", 409,
        )
    return matches[0] if matches else None
