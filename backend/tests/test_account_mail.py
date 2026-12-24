"""Mail connector: account isolation, OAuth state and fresh-code selection."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from app.core.config import settings
from app.core.crypto import decrypt
from app.db.base import SessionMaker
from app.db.models import AccountMailbox
from app.services import account_mail
from app.core.errors import ApiError


def message(*, sender="noreply@account.tiktok.com", recipient="owner@outlook.com",
            text="Your TikTok verification code is 123456", minutes_ago=0):
    return {
        "receivedDateTime": (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat(),
        "from": {"emailAddress": {"address": sender}},
        "toRecipients": [{"emailAddress": {"address": recipient}}],
        "subject": "TikTok verification code",
        "body": {"content": text},
    }


def test_code_parser_rejects_wrong_sender_recipient_and_stale_mail():
    since = datetime.now(UTC) - timedelta(minutes=2)
    assert account_mail._message_code(message(), "owner@outlook.com", since)[0] == "123456"
    assert account_mail._message_code(message(sender="mail@fake-tiktok.com"), "owner@outlook.com", since) is None
    assert account_mail._message_code(message(recipient="other@outlook.com"), "owner@outlook.com", since) is None
    assert account_mail._message_code(message(minutes_ago=4), "owner@outlook.com", since) is None
    assert account_mail._message_code(message(text="TikTok codes 123456 and 654321"), "owner@outlook.com", since) is None


@pytest.mark.asyncio
async def test_multiple_fresh_codes_are_ambiguous(monkeypatch):
    class Mailbox:
        recipient_email = "owner@outlook.com"

    async def fake_token(*_args):
        return "token"

    async def fake_graph(*_args, **_kwargs):
        first = message()
        second = message(text="Your TikTok verification code is 654321")
        return {"value": [first, second]}

    monkeypatch.setattr(account_mail, "_access_token", fake_token)
    monkeypatch.setattr(account_mail, "_graph_get", fake_graph)
    with pytest.raises(ApiError) as error:
        await account_mail.find_tiktok_code(None, Mailbox())
    assert error.value.code == "MAIL_CODE_AMBIGUOUS"


@pytest.mark.asyncio
async def test_oauth_and_code_lookup_are_scoped_to_own_tiktok_account(auth_client, monkeypatch):
    account = (await auth_client.post("/accounts", json={
        "username": "mail_tt", "platform": "tiktok", "password": "password", "proxy": None,
        "mailboxEmail": "Owner@Outlook.com",
    })).json()
    account_id = account["id"]
    assert account["mailboxEmail"] == "owner@outlook.com"
    monkeypatch.setattr(settings, "microsoft_client_id", "test-client")
    monkeypatch.setattr(settings, "microsoft_client_secret", "test-secret")
    monkeypatch.setattr(settings, "microsoft_redirect_uri", "http://test/api/accounts/mail/oauth/callback")

    status = await auth_client.get(f"/accounts/{account_id}/mailbox")
    assert status.json()["connected"] is False
    assert status.json()["configured"] is True

    connect = await auth_client.post(f"/accounts/{account_id}/mailbox/connect")
    assert connect.status_code == 200
    from urllib.parse import parse_qs, urlparse
    query = parse_qs(urlparse(connect.json()["authorizationUrl"]).query)
    state = query["state"][0]
    assert query["login_hint"] == ["owner@outlook.com"]

    async def fake_tokens(data):
        return {"access_token": "ephemeral", "refresh_token": "refresh-secret"}

    async def fake_graph(token, path, params=None):
        if path == "/me":
            return {"mail": "owner@outlook.com"}
        return {"value": [
            message(sender="evil@fake-tiktok.com"),
            message(recipient="other@outlook.com"),
            message(minutes_ago=7),
            message(),
        ]}

    monkeypatch.setattr(account_mail, "_token_request", fake_tokens)
    monkeypatch.setattr(account_mail, "_graph_get", fake_graph)
    callback = await auth_client.get("/accounts/mail/oauth/callback", params={"code": "one-time", "state": state}, follow_redirects=False)
    assert callback.status_code == 303
    assert callback.headers["location"] == "/accounts?mail=connected&login=waiting"

    async with SessionMaker() as session:
        mailbox = await session.get(AccountMailbox, UUID(account_id))
        assert mailbox is not None
        assert mailbox.refresh_token_encrypted != "refresh-secret"
        assert decrypt(mailbox.refresh_token_encrypted) == "refresh-secret"

    found = await auth_client.post(f"/accounts/{account_id}/mailbox/tiktok-code", json={})
    assert found.status_code == 200
    assert found.headers["cache-control"] == "no-store"
    assert found.json()["code"] == "123456"

    wrong = await auth_client.post(f"/accounts/{account_id}/mailbox/tiktok-code", json={
        "since": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
    })
    assert wrong.status_code == 422

    deleted = await auth_client.delete(f"/accounts/{account_id}/mailbox")
    assert deleted.status_code == 204
    after = await auth_client.get(f"/accounts/{account_id}/mailbox")
    assert after.json()["connected"] is False


@pytest.mark.asyncio
async def test_imported_imap_token_is_validated_and_encrypted(auth_client, monkeypatch):
    account = (await auth_client.post("/accounts", json={
        "username": "imap_tt", "platform": "tiktok", "password": "password",
    })).json()

    async def fake_refresh(client_id, token):
        assert client_id == "9e5f94bc-e8a4-4e73-b8be-63364c29d753"
        assert token == "r" * 60
        return {"access_token": "ephemeral", "refresh_token": "rotated-secret"}

    checked = []
    monkeypatch.setattr(account_mail, "_imap_token_request", fake_refresh)
    monkeypatch.setattr(account_mail, "_imap_probe", lambda email, token: checked.append((email, token)))
    response = await auth_client.post(f"/accounts/{account['id']}/mailbox/import-imap", json={
        "mailbox_email": "owner@outlook.com",
        "client_id": "9e5f94bc-e8a4-4e73-b8be-63364c29d753",
        "refresh_token": "r" * 60,
    })
    assert response.status_code == 200
    assert response.json()["provider"] == "microsoft_imap"
    assert "rotated-secret" not in response.text
    assert checked == [("owner@outlook.com", "ephemeral")]
    async with SessionMaker() as session:
        mailbox = await session.get(AccountMailbox, UUID(account["id"]))
        assert mailbox.oauth_client_id == "9e5f94bc-e8a4-4e73-b8be-63364c29d753"
        assert decrypt(mailbox.refresh_token_encrypted) == "rotated-secret"


def test_imap_reader_uses_internal_date_and_existing_code_filter(monkeypatch):
    from email.message import EmailMessage

    now = datetime.now(UTC)
    message_bytes = EmailMessage()
    message_bytes["From"] = "TikTok <noreply@account.tiktok.com>"
    message_bytes["To"] = "owner@outlook.com"
    message_bytes["Subject"] = "TikTok verification"
    message_bytes.set_content("Your TikTok code is 123456")
    raw = message_bytes.as_bytes()
    header = (f'1 (UID 7 RFC822.SIZE {len(raw)} INTERNALDATE '
              f'"{now.strftime("%d-%b-%Y %H:%M:%S +0000")}")').encode()

    class FakeImap:
        def select(self, *_args, **_kwargs):
            return "OK", [b"1"]

        def uid(self, command, *args):
            if command == "SEARCH":
                return "OK", [b"7"]
            if "RFC822.SIZE" in args[-1]:
                return "OK", [header]
            return "OK", [(b"1 (UID 7 BODY[])", raw)]

        def logout(self):
            pass

    monkeypatch.setattr(account_mail, "_imap_connection", lambda *_: FakeImap())
    since = now - timedelta(minutes=2)
    messages = account_mail._imap_messages("owner@outlook.com", "access", since)
    assert len(messages) == 1
    assert account_mail._message_code(messages[0], "owner@outlook.com", since)[0] == "123456"
