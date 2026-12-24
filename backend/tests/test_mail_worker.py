"""Mail queue acceptance uses synthetic credentials and isolated provider fixtures."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace as NS
import uuid
import pytest
from sqlalchemy import select, func
from app.core.crypto import decrypt, encrypt
from app.db.base import SessionMaker
from app.db.mail_models import MailJob, MailWorkerHeartbeat
from app.db.onboarding_models import CredentialSecret
from app.db.tiktok_onboarding_models import OnboardingMailbox, TikTokOnboardingAccount
from app.services import mail_worker as worker
from app.services.mail_codes import select_code, from_headers
from app.services.mail_browser import login_error, validate_state
from app.services.mail_browser import capture_state
from app.services.onboarding_geo import OnboardingError

PASSWORD = "Synthetic-Mail-Password!"
COOKIE = "Synthetic-Cookie-Value"


async def create(client, email="mail_fixture@outlook.com"):
    response = await client.post(
        "/mail-worker/mailboxes", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 201, response.text
    assert PASSWORD not in response.text and "ciphertext" not in response.text
    return response.json()


async def latest_job(mailbox):
    async with SessionMaker() as session:
        return await session.scalar(
            select(MailJob)
            .where(MailJob.mailbox_id == uuid.UUID(mailbox["id"]))
            .order_by(MailJob.created_at.desc())
            .limit(1)
        )


def install_provider(monkeypatch, *, messages=None, error=None, calls=None):
    calls = [] if calls is None else calls

    @asynccontextmanager
    async def provider(mailbox, password, saved, proxy, jid, runner):
        assert password == PASSWORD
        calls.append(("open", saved))

        class Provider:
            async def ensure(self):
                if error:
                    raise OnboardingError(error)
                if not saved:
                    await worker.step(jid, runner, "SUBMIT_PASSWORD", password=True)
                return {
                    "cookies": [
                        {"name": "fixture", "value": COOKIE, "domain": "login.live.com"}
                    ],
                    "origins": [],
                }

            async def messages(self, since, platform):
                return messages or []

        yield Provider()

    monkeypatch.setattr(worker, "provider_for", provider)
    return calls


async def test_session_is_encrypted_and_reused_without_password_resubmission(
    auth_client, monkeypatch
):
    mailbox = await create(auth_client)
    job = await latest_job(mailbox)
    calls = install_provider(monkeypatch)
    await worker.run_job(job.id, "runner")
    async with SessionMaker() as session:
        row = await session.get(OnboardingMailbox, job.mailbox_id)
        assert (
            row.status == "MAIL_READY"
            and row.session_ciphertext
            and COOKIE not in row.session_ciphertext
        )
        state = json.loads(decrypt(row.session_ciphertext))
        assert (
            state["email"] == mailbox["email"]
            and state["state"]["cookies"][0]["value"] == COOKIE
        )
        first = await session.get(MailJob, job.id)
        assert first.status == "SUCCEEDED" and first.password_submitted
    response = await auth_client.post(
        "/mail-worker/mailboxes/" + mailbox["id"] + "/check"
    )
    assert response.status_code == 200
    await worker.run_job(uuid.UUID(response.json()["id"]), "runner")
    async with SessionMaker() as session:
        second = await session.get(MailJob, uuid.UUID(response.json()["id"]))
        assert second.status == "SUCCEEDED" and not second.password_submitted
    assert calls[0][1] is None and calls[1][1]["cookies"][0]["value"] == COOKIE
    detail = await auth_client.get("/mail-worker/mailboxes/" + mailbox["id"])
    assert (
        COOKIE not in detail.text
        and PASSWORD not in detail.text
        and detail.json()["sessionConfigured"]
    )


def message(
    code,
    stamp,
    email="mail_fixture@outlook.com",
    sender="noreply@account.tiktok.com",
    platform="TikTok",
):
    return {
        "receivedDateTime": stamp.isoformat(),
        "from": {"emailAddress": {"address": sender}},
        "toRecipients": [{"emailAddress": {"address": email}}],
        "subject": platform + " verification code",
        "body": {"content": code},
    }


async def test_fresh_otp_is_single_use_and_not_exposed_in_job_status(
    auth_client, monkeypatch
):
    mailbox = await create(auth_client)
    now = datetime.now(UTC)
    values = [
        message("111111", now - timedelta(minutes=1)),
        message(
            "222222",
            now + timedelta(seconds=1),
            sender="security@instagram.com",
            platform="Instagram",
        ),
        message("333333", now + timedelta(seconds=1), email="another@outlook.com"),
        message("444444", now + timedelta(seconds=1)),
    ]
    install_provider(monkeypatch, messages=values)
    payload = {
        "mailboxId": mailbox["id"],
        "platform": "TIKTOK",
        "requestedAt": now.isoformat(),
        "requestKey": "fixture-otp-1",
    }
    response = await auth_client.post("/mail-worker/otp-requests", json=payload)
    assert response.status_code == 201
    jid = uuid.UUID(response.json()["id"])
    again = await auth_client.post("/mail-worker/otp-requests", json=payload)
    assert again.json()["id"] == str(jid)
    await worker.run_job(jid, "runner")
    result = await auth_client.get("/mail-worker/requests/" + str(jid))
    assert result.json()["status"] == "SUCCEEDED" and "444444" not in result.text
    async with SessionMaker() as session:
        job = await session.get(MailJob, jid)
        assert decrypt(job.result_ciphertext) == "444444"
    consumed = await auth_client.post("/mail-worker/requests/" + str(jid) + "/consume")
    assert (
        consumed.status_code == 200
        and consumed.json()["code"] == "444444"
        and consumed.headers["cache-control"] == "no-store"
    )
    assert (
        await auth_client.post("/mail-worker/requests/" + str(jid) + "/consume")
    ).status_code == 422
    async with SessionMaker() as session:
        assert (await session.get(MailJob, jid)).result_ciphertext is None


@pytest.mark.parametrize(
    "error",
    [
        "MAIL_CAPTCHA",
        "MAIL_NEEDS_ATTENTION",
        "EMAIL_AUTH_FAILED",
        "MAIL_RATE_LIMITED",
        "MAIL_UNKNOWN_SCREEN",
    ],
)
async def test_hard_stops_never_loop_login(auth_client, monkeypatch, error):
    mailbox = await create(auth_client)
    job = await latest_job(mailbox)
    calls = install_provider(monkeypatch, error=error)
    await worker.run_job(job.id, "runner")
    await worker.run_job(job.id, "runner")
    async with SessionMaker() as session:
        row = await session.get(MailJob, job.id)
        assert row.status == "NEEDS_ATTENTION" and row.last_error == error
        assert (
            await session.get(OnboardingMailbox, job.mailbox_id)
        ).last_error == error
    assert len(calls) == 1


async def test_password_change_cancels_old_lease_and_creates_new_check(auth_client):
    mailbox = await create(auth_client)
    job = await latest_job(mailbox)
    assert await worker.claim(job.id, "runner")
    response = await auth_client.patch(
        "/mail-worker/mailboxes/" + mailbox["id"],
        json={"password": "Synthetic-New-Mail-Password"},
    )
    assert response.status_code == 200
    async with SessionMaker() as session:
        old = await session.get(MailJob, job.id)
        row = await session.get(OnboardingMailbox, job.mailbox_id)
        assert (
            old.status == "CANCELLED"
            and row.generation == 2
            and not row.session_ciphertext
        )
        pending = list(
            await session.scalars(
                select(MailJob).where(
                    MailJob.mailbox_id == row.id, MailJob.status == "QUEUED"
                )
            )
        )
        assert len(pending) == 1 and pending[0].generation == 2
    with pytest.raises(OnboardingError, match="MAIL_JOB_CANCELLED"):
        await worker.persist_session(job.id, "runner", {"cookies": [], "origins": []})


async def test_expired_worker_lease_requires_attention_instead_of_replaying(
    auth_client,
):
    mailbox = await create(auth_client)
    job = await latest_job(mailbox)
    await worker.claim(job.id, "runner")
    await worker.step(job.id, "runner", "SUBMIT_PASSWORD", password=True)
    async with SessionMaker() as session:
        row = await session.get(MailJob, job.id)
        row.lease_until = datetime.now(UTC) - timedelta(seconds=1)
        await session.commit()
    await worker.recover_expired()
    async with SessionMaker() as session:
        row = await session.get(MailJob, job.id)
        assert (
            row.status == "NEEDS_ATTENTION"
            and row.password_submitted
            and row.last_error == "MAIL_WORKER_INTERRUPTED"
        )
    assert await worker.claim(job.id, "runner") is None


async def test_worker_concurrency_and_secret_free_health(auth_client, monkeypatch):
    one = await create(auth_client, "one@outlook.com")
    two = await create(auth_client, "two@outlook.com")
    j1 = await latest_job(one)
    j2 = await latest_job(two)
    monkeypatch.setattr(worker.settings, "mail_worker_concurrency", 1)
    assert (
        await worker.claim(j1.id, "runner")
        and await worker.claim(j2.id, "runner") is None
    )
    async with SessionMaker() as session:
        session.add(
            MailWorkerHeartbeat(
                runner_id="runner", heartbeat_at=datetime.now(UTC), enabled=True
            )
        )
        await session.commit()
    status = (await auth_client.get("/mail-worker/status")).json()
    assert status["onlineWorkers"] == 1 and sum(status["statusCounts"].values()) == 2


async def test_bulk_import_keeps_bad_rows_and_deduplicates_mailboxes(auth_client):
    raw = "\n".join(
        [
            *(f"mail_{i}@outlook.com:{PASSWORD}" for i in range(96)),
            "broken",
            "invalid:password",
            "@bad:password",
            "missing@example.org:",
        ]
    )
    response = await auth_client.post(
        "/mail-worker/imports",
        files={"file": ("mailboxes.txt", raw.encode(), "text/plain")},
    )
    assert response.status_code == 201, response.text
    assert {
        k: response.json()[k] for k in ("total", "valid", "invalid", "created")
    } == {"total": 100, "valid": 96, "invalid": 4, "created": 96}
    assert PASSWORD not in response.text
    again = await auth_client.post(
        "/mail-worker/imports",
        files={"file": ("mailboxes.txt", raw.encode(), "text/plain")},
    )
    assert again.json()["created"] == 0 and again.json()["existing"] == 96
    async with SessionMaker() as session:
        assert (
            await session.scalar(select(func.count()).select_from(OnboardingMailbox))
            == 96
        )
        assert await session.scalar(select(func.count()).select_from(MailJob)) == 96


async def test_tiktok_import_reuses_prepared_mailbox(auth_client, monkeypatch):
    mailbox = await create(auth_client)
    monkeypatch.setattr(worker.settings, "mail_worker_enabled", True)
    raw = f"fixture_tiktok:TikTokFixturePassword:mail_fixture@outlook.com:{PASSWORD}:US"
    response = await auth_client.post(
        "/tiktok-onboarding/imports",
        files={"file": ("accounts.txt", raw.encode(), "text/plain")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["validAccounts"] == 1
    async with SessionMaker() as session:
        account = await session.scalar(select(TikTokOnboardingAccount))
        assert str(account.mailbox_id) == mailbox["id"]
        assert (
            await session.scalar(select(func.count()).select_from(OnboardingMailbox))
            == 1
        )
        assert (
            await session.scalar(select(func.count()).select_from(CredentialSecret))
            == 2
        )
        assert await session.scalar(select(func.count()).select_from(MailJob)) == 1


def test_delivery_headers_ignore_sender_date_and_other_platform_or_recipient():
    now = datetime.now(UTC)
    headers = (
        "From: TikTok <noreply@tiktok.com>\nTo: mail_fixture@outlook.com\nSubject: TikTok verification code\nReceived: from server by outlook; "
        + (now + timedelta(seconds=2)).strftime("%a, %d %b %Y %H:%M:%S +0000")
        + "\nDate: Mon, 1 Jan 2001 00:00:00 +0000\n"
    )
    parsed = from_headers(headers, "TikTok verification code 123456")
    assert (
        select_code([parsed], "TIKTOK", "mail_fixture@outlook.com", now)[0] == "123456"
    )
    assert select_code([parsed], "INSTAGRAM", "mail_fixture@outlook.com", now) is None
    assert select_code([parsed], "TIKTOK", "other@outlook.com", now) is None
    with pytest.raises(OnboardingError, match="MAIL_MESSAGE_TIME_UNVERIFIED"):
        from_headers(
            "From: noreply@tiktok.com\nDate: Mon, 1 Jan 2001 00:00:00 +0000", "123456"
        )


@pytest.mark.parametrize(
    "text,code",
    [
        ("Verify your identity", "MAIL_NEEDS_ATTENTION"),
        ("Help us beat the robots", "MAIL_CAPTCHA"),
        ("Your account or password is incorrect", "EMAIL_AUTH_FAILED"),
        ("Too many requests", "MAIL_RATE_LIMITED"),
    ],
)
def test_browser_security_screen_detection(text, code):
    assert login_error(text) == code


def test_browser_rejects_session_for_untrusted_origin():
    with pytest.raises(OnboardingError, match="MAIL_SESSION_INVALID"):
        validate_state(
            {
                "cookies": [],
                "origins": [{"origin": "https://evil.example", "localStorage": []}],
            }
        )


def test_capture_retains_auth_cookies_and_discards_third_party_tracking():
    state = {
        "cookies": [
            {"domain": ".login.live.com", "value": COOKIE},
            {"domain": ".third-party.example", "value": "tracking"},
        ],
        "origins": [
            {"origin": "https://outlook.live.com", "localStorage": []},
            {"origin": "https://tracking.example", "localStorage": []},
        ],
    }
    saved = capture_state(state)
    assert len(saved["cookies"]) == len(saved["origins"]) == 1
    with pytest.raises(OnboardingError, match="MAIL_SESSION_INVALID"):
        validate_state(
            {"cookies": [{"domain": ".microsoft", "value": "unsafe"}], "origins": []}
        )


async def test_tiktok_waits_for_mail_before_locking_phone(auth_client, monkeypatch):
    from test_tiktok_onboarding import assigned_job
    from app.services import tiktok_onboarding

    _, ids = await assigned_job(auth_client)
    monkeypatch.setattr(worker.settings, "mail_worker_enabled", True)
    assert await tiktok_onboarding.claim_job(ids[0]) is None
    from app.db.tiktok_onboarding_models import TikTokAuthJob

    async with SessionMaker() as session:
        auth = await session.get(TikTokAuthJob, ids[0])
        assert auth.phone_lock_id is None and auth.step == "MAIL_CHECK"
        check = await session.scalar(select(MailJob).where(MailJob.kind == "CHECK"))

    @asynccontextmanager
    async def provider(*args):
        class Ready:
            async def ensure(self):
                return None

        yield Ready()

    monkeypatch.setattr(worker, "provider_for", provider)
    await worker.run_job(check.id, "runner")
    assert await tiktok_onboarding.claim_job(ids[0])


async def test_tiktok_receives_otp_from_mail_process_once(auth_client, monkeypatch):
    import asyncio
    from test_tiktok_onboarding import assigned_job
    from app.services import tiktok_onboarding

    _, ids = await assigned_job(auth_client)
    assert await tiktok_onboarding.claim_job(ids[0])
    request_id = await tiktok_onboarding.new_otp_request(ids[0])
    monkeypatch.setattr(worker.settings, "mail_worker_enabled", True)

    @asynccontextmanager
    async def provider(mailbox, *args):
        class Mail:
            async def ensure(self):
                return None

            async def messages(self, since, platform):
                return [
                    message("123456", since + timedelta(seconds=1), email=mailbox.email)
                ]

        yield Mail()

    monkeypatch.setattr(worker, "provider_for", provider)
    receiver = asyncio.create_task(tiktok_onboarding.wait_otp(request_id))
    try:
        job = None
        for _ in range(30):
            async with SessionMaker() as session:
                job = await session.scalar(select(MailJob).where(MailJob.kind == "OTP"))
            if job:
                break
            await asyncio.sleep(0.02)
        assert job
        await worker.run_job(job.id, "runner")
        assert await asyncio.wait_for(receiver, 5) == "123456"
        async with SessionMaker() as session:
            stored = await session.get(MailJob, job.id)
            assert stored.status == "CONSUMED" and stored.result_ciphertext is None
    finally:
        if not receiver.done():
            receiver.cancel()
