"""Read-only mail adapters with bounded I/O and secret-free failure codes."""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
import imaplib
import re
import socket
import ssl
from app.core.config import settings
from app.core.crypto import decrypt
from app.core.errors import ApiError
from app.db.models import AccountMailbox
from app.db.onboarding_models import CredentialSecret
from app.db.tiktok_onboarding_models import OnboardingMailbox
from app.services import account_mail
from app.services.onboarding_geo import OnboardingError, utc


def _password_imap(email, password, since=None, *, host):
    connection = None
    try:
        connection = imaplib.IMAP4_SSL(
            host,
            993,
            ssl_context=ssl.create_default_context(),
            timeout=settings.tiktok_mail_timeout_sec,
        )
        connection.login(email, password)
        status, _ = connection.select("INBOX", readonly=True)
        if status != "OK":
            raise OnboardingError("EMAIL_PROVIDER_UNAVAILABLE")
        if since is None:
            return []
        status, rows = connection.uid(
            "SEARCH", None, "SINCE", since.strftime("%d-%b-%Y")
        )
        if status != "OK":
            raise OnboardingError("EMAIL_PROVIDER_UNAVAILABLE")
        messages = []
        for uid in (rows[0].split() if rows and rows[0] else [])[-50:][::-1]:
            status, metadata = connection.uid(
                "FETCH", uid, "(RFC822.SIZE INTERNALDATE)"
            )
            if status != "OK" or not metadata:
                continue
            header = metadata[0][0] if isinstance(metadata[0], tuple) else metadata[0]
            if not isinstance(header, bytes):
                continue
            size = re.search(rb"RFC822.SIZE (\d+)", header)
            stamp = re.search(rb'INTERNALDATE "([^\"]+)"', header)
            if not size or not stamp or int(size[1]) > 1_000_000:
                continue
            try:
                received = datetime.strptime(
                    stamp[1].decode("ascii"), "%d-%b-%Y %H:%M:%S %z"
                )
            except (ValueError, UnicodeDecodeError):
                continue
            if received <= since:
                continue
            status, fetched = connection.uid("FETCH", uid, "(BODY.PEEK[])")
            if status != "OK" or not fetched or not isinstance(fetched[0], tuple):
                continue
            raw = fetched[0][1]
            if not isinstance(raw, bytes) or len(raw) > 1_000_000:
                continue
            parsed = BytesParser(policy=policy.default).parsebytes(raw)
            part = parsed.get_body(preferencelist=("plain", "html"))
            senders = getaddresses(parsed.get_all("from", []))
            messages.append(
                {
                    "id": str(parsed.get("Message-ID") or uid.decode("ascii")),
                    "receivedDateTime": received.isoformat(),
                    "from": {
                        "emailAddress": {
                            "address": senders[0][1] if len(senders) == 1 else ""
                        }
                    },
                    "toRecipients": [
                        {"emailAddress": {"address": address}}
                        for _, address in getaddresses(parsed.get_all("to", []))
                    ],
                    "subject": str(parsed.get("subject", "")),
                    "body": {"content": str(part.get_content()) if part else ""},
                }
            )
        return messages
    except (socket.timeout, TimeoutError):
        raise OnboardingError("EMAIL_TIMEOUT") from None
    except imaplib.IMAP4.abort:
        raise OnboardingError("EMAIL_PROVIDER_UNAVAILABLE") from None
    except imaplib.IMAP4.error:
        raise OnboardingError("EMAIL_AUTH_FAILED") from None
    except (OSError, UnicodeError, ValueError):
        raise OnboardingError("EMAIL_PROVIDER_UNAVAILABLE") from None
    finally:
        if connection:
            with suppress(Exception):
                connection.logout()


def _rambler(email, password, since=None):
    return _password_imap(email, password, since, host="imap.rambler.ru")


def _microsoft_imap(email, password, since=None):
    return _password_imap(email, password, since, host="outlook.office365.com")


async def microsoft_mailbox(session, account):
    mailbox = await session.get(AccountMailbox, account.id)
    # A different recipient or forwarded mailbox must not supply this account's OTP.
    if not mailbox or mailbox.user_id != account.user_id:
        raise OnboardingError("EMAIL_OAUTH_REQUIRED")
    if (
        mailbox.provider not in {"microsoft", "microsoft_imap"}
        or mailbox.recipient_email.lower() != account.email.lower()
        or mailbox.mailbox_email.lower() != account.email.lower()
    ):
        raise OnboardingError("EMAIL_ACCOUNT_MISMATCH")
    return mailbox


async def legacy_messages(session, account, since=None):
    try:
        async with asyncio.timeout(settings.tiktok_mail_timeout_sec):
            mailbox = await session.get(OnboardingMailbox, account.mailbox_id)
            if (
                not mailbox
                or mailbox.user_id != account.user_id
                or mailbox.email != account.email
            ):
                raise OnboardingError("EMAIL_ACCOUNT_MISMATCH")
            if mailbox.provider == "RAMBLER":
                secret = await session.get(CredentialSecret, mailbox.password_secret_id)
                if not secret or secret.user_id != account.user_id:
                    raise OnboardingError("SECRET_UNAVAILABLE")
                return await asyncio.to_thread(
                    _rambler, account.email, decrypt(secret.ciphertext), since
                )
            if mailbox.provider == "MICROSOFT":
                linked = await microsoft_mailbox(session, account)
                token = await account_mail._access_token(session, linked)
                if linked.provider == "microsoft_imap":
                    if since is None:
                        await asyncio.to_thread(
                            account_mail._imap_probe, linked.mailbox_email, token
                        )
                        return []
                    return await asyncio.to_thread(
                        account_mail._imap_messages, linked.mailbox_email, token, since
                    )
                params = {
                    "$select": "subject,receivedDateTime,from,toRecipients,body",
                    "$top": "50",
                    "$orderby": "receivedDateTime desc",
                }
                if since:
                    params["$filter"] = "receivedDateTime ge " + since.astimezone(
                        UTC
                    ).isoformat().replace("+00:00", "Z")
                data = await account_mail._graph_get(
                    token, "/me/mailFolders/inbox/messages", params
                )
                return data.get("value") or []
            raise OnboardingError("EMAIL_PROVIDER_UNSUPPORTED")
    except TimeoutError:
        raise OnboardingError("EMAIL_TIMEOUT") from None
    except OnboardingError:
        raise
    except ApiError as exc:
        code = (
            "EMAIL_AUTH_FAILED"
            if any(s in exc.code for s in ("AUTH", "TOKEN", "REFRESH"))
            else "EMAIL_PROVIDER_UNAVAILABLE"
        )
        raise OnboardingError(code) from None
    except Exception:
        raise OnboardingError("EMAIL_PROVIDER_UNAVAILABLE") from None


async def validate(session, account):
    try:
        if settings.mail_worker_enabled:
            from app.services import mail_worker

            mailbox = await session.get(OnboardingMailbox, account.mailbox_id)
            job = await mail_worker.enqueue_check(session, mailbox)
            await session.commit()
            if job:
                await mail_worker.wait_result(
                    job.id, account.user_id, settings.mail_check_timeout_sec
                )
            mailbox = await session.get(
                OnboardingMailbox, account.mailbox_id, populate_existing=True
            )
            if mailbox.status != "MAIL_READY":
                raise OnboardingError(mailbox.last_error or "MAIL_NOT_READY")
        else:
            await messages(session, account)
        account.mail_status = "MAIL_VALID"
        account.last_mail_error = None
    except OnboardingError as exc:
        account.mail_status = exc.code
        account.last_mail_error = exc.code
        raise
    finally:
        account.mail_checked_at = datetime.now(UTC)
        await session.commit()


def select_code(messages, email, requested_at):
    matches = []
    for message in messages:
        found = account_mail._message_code(message, email, utc(requested_at))
        if found and found[1] > utc(requested_at):
            matches.append(found)
    if not matches:
        return None
    newest = max(stamp for _, stamp in matches)
    latest = [(code, stamp) for code, stamp in matches if stamp == newest]
    if len({code for code, _ in latest}) > 1:
        raise OnboardingError("OTP_AMBIGUOUS")
    return latest[0]


# Explicit legacy adapter for existing OAuth/IMAP clients. New onboarding uses
# the independent queue; the mail process must never recursively queue itself.
messages = legacy_messages
