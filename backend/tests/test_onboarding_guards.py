"""Synthetic cross-provider failures and circuit protection; no live logins."""
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import AccountMailbox, VmosTask
from app.db.onboarding_models import OnboardingDevice, AppInstance, OnboardingProxy
from app.db.tiktok_onboarding_models import TikTokAuthJob, TikTokOnboardingAccount as TT, OnboardingMailbox
from app.services import mail_worker as mail, tiktok_incidents as incidents, tiktok_onboarding as auth
from app.services.mail_browser import PersistentWebmail
from app.services.mail_codes import select_code
from app.services.onboarding_geo import OnboardingError, place_accounts
from app.services.onboarding_network import validate_binding
from test_tiktok_onboarding import assigned_job, imported, pool, row
from test_mail_codes import message, SINCE


@pytest.mark.parametrize("linked", [False, True])
async def test_auto_mail_falls_back_once_and_keeps_selected_adapter(auth_client, monkeypatch, linked):
    _, jobs = await assigned_job(auth_client)
    async with SessionMaker() as s:
        account = await s.scalar(select(TT))
        box = await s.get(OnboardingMailbox, account.mailbox_id)
        box.provider = "MICROSOFT"
        if linked:
            s.add(AccountMailbox(account_id=account.id, user_id=account.user_id,
                mailbox_email=box.email, recipient_email=box.email, refresh_token_encrypted="synthetic"))
        await s.commit()
    calls = []
    monkeypatch.setattr(mail, "step", AsyncMock())
    async def oauth(_self):
        calls.append("oauth")
        raise OnboardingError("EMAIL_AUTH_FAILED")
    async def imap(_self):
        calls.append("imap")
        raise OnboardingError("EMAIL_AUTH_FAILED")
    monkeypatch.setattr(mail.OAuthProvider, "ensure", oauth)
    monkeypatch.setattr(mail.ImapProvider, "ensure", imap)
    adapter = NS(ensure=AsyncMock(return_value={"cookies": []}),
                 messages=AsyncMock(side_effect=OnboardingError("MAIL_SESSION_EXPIRED")))
    @asynccontextmanager
    async def browser(*args):
        calls.append("browser")
        try:
            yield adapter
        finally:
            calls.append("closed")
    monkeypatch.setattr("app.services.mail_browser.microsoft_browser", browser)
    with pytest.raises(OnboardingError, match="MAIL_SESSION_EXPIRED"):
        async with mail.provider_for(box, "synthetic", None, None, jobs[0], uuid.uuid4()) as selected:
            assert await selected.ensure() == {"cookies": []}
            await selected.messages(datetime.now(UTC), "TIKTOK")
    assert calls == (["oauth"] if linked else []) + ["imap", "browser", "closed"]
    adapter.ensure.assert_awaited_once()


async def test_working_oauth_prevents_imap_and_browser_password_attempts(auth_client, monkeypatch):
    _, jobs = await assigned_job(auth_client)
    async with SessionMaker() as s:
        account = await s.scalar(select(TT))
        box = await s.get(OnboardingMailbox, account.mailbox_id)
        box.provider = "MICROSOFT"
        s.add(AccountMailbox(account_id=account.id, user_id=account.user_id,
            mailbox_email=box.email, recipient_email=box.email, refresh_token_encrypted="synthetic"))
        await s.commit()
    ensure = AsyncMock(return_value=None)
    imap = AsyncMock()
    monkeypatch.setattr(mail, "step", AsyncMock())
    monkeypatch.setattr(mail.OAuthProvider, "ensure", ensure)
    monkeypatch.setattr(mail.ImapProvider, "ensure", imap)
    async with mail.provider_for(box, "synthetic", None, None, jobs[0], uuid.uuid4()) as selected:
        await selected.ensure()
    ensure.assert_awaited_once()
    imap.assert_not_awaited()


@pytest.mark.parametrize("method,error", [("IMAP", "EMAIL_AUTH_FAILED"), ("AUTO", "EMAIL_ACCOUNT_MISMATCH")])
async def test_explicit_mail_method_and_identity_failures_do_not_fallback(auth_client, monkeypatch, method, error):
    _, jobs = await assigned_job(auth_client)
    async with SessionMaker() as s:
        account = await s.scalar(select(TT))
        box = await s.get(OnboardingMailbox, account.mailbox_id)
        box.provider, box.access_method = "MICROSOFT", method
    monkeypatch.setattr(mail, "step", AsyncMock())
    monkeypatch.setattr(mail.ImapProvider, "ensure", AsyncMock(side_effect=OnboardingError(error)))
    browser = AsyncMock()
    monkeypatch.setattr("app.services.mail_browser.microsoft_browser", browser)
    with pytest.raises(OnboardingError, match=error):
        async with mail.provider_for(box, "synthetic", None, None, jobs[0], uuid.uuid4()):
            pytest.fail("Failed provider must not be selected")
    browser.assert_not_called()


async def test_browser_session_must_survive_fresh_context():
    old = NS(ensure=AsyncMock(return_value={"cookies": []}), context=NS(close=AsyncMock()))
    new = NS(restored_session=AsyncMock(return_value={"cookies": ["restored"]}),
             messages=AsyncMock(return_value=[]))
    create = AsyncMock(return_value=new)
    provider = PersistentWebmail(old, create)
    assert await provider.ensure() == {"cookies": ["restored"]}
    old.context.close.assert_awaited_once()
    create.assert_awaited_once_with({"cookies": []})
    new.restored_session.assert_awaited_once()
    await provider.messages(SINCE, "TIKTOK")
    new.messages.assert_awaited_once_with(SINCE, "TIKTOK")
    new.restored_session.side_effect = OnboardingError("MAIL_SESSION_NOT_PERSISTED")
    provider = PersistentWebmail(old, create)
    with pytest.raises(OnboardingError, match="MAIL_SESSION_NOT_PERSISTED"):
        await provider.ensure()


def test_otp_prefers_latest_message_but_never_ambiguous_latest_or_wrong_recipient():
    first, second = message(), message(subject="654321 is your TikTok verification code")
    second["receivedDateTime"] = (SINCE + timedelta(seconds=20)).isoformat()
    assert select_code([first, second], "TIKTOK", "sample@example.test", SINCE)[0] == "654321"
    third = message(subject="111111 is your TikTok verification code")
    third["receivedDateTime"] = second["receivedDateTime"]
    with pytest.raises(OnboardingError, match="OTP_AMBIGUOUS"):
        select_code([first, second, third], "TIKTOK", "sample@example.test", SINCE)
    second["toRecipients"][0]["emailAddress"]["address"] = "someone@example.test"
    assert select_code([first, second], "TIKTOK", "sample@example.test", SINCE)[0] == "123456"


async def incident_pool(client, code="AUTH_RATE_LIMITED", same_ip=False):
    batch = await imported(client, data="\n".join(row(i, "US" if i < 2 else "DE") for i in range(4)))
    owner, _, us_proxy = await pool(batch, name="us-phone", slots=2, capacity=2)
    _, _, de_proxy = await pool(batch, name="de-phone", country="DE", slots=2, capacity=2)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(TT).order_by(TT.username)))
        await place_accounts(s, owner, accounts)
        jobs = await auth.create_auth_jobs(s, accounts)
        if same_ip:
            (await s.get(OnboardingProxy, de_proxy)).real_ip = (await s.get(OnboardingProxy, us_proxy)).real_ip
        for job in jobs[:3]:
            job.status = "NEEDS_ATTENTION"
            job.last_error_code = code
            job.finished_at = datetime.now(UTC)
        await s.commit()
        return owner, jobs[-1].id


async def test_platform_incident_pauses_queued_auth_without_phone_or_password(auth_client):
    owner, queued_id = await incident_pool(auth_client)
    assert await auth.claim_job(queued_id) is None
    async with SessionMaker() as s:
        incident = await incidents.current(s, owner)
        assert incident.evidence == {"accounts": 3, "devices": 2, "proxies": 2, "countries": 2}
        job = await s.get(TikTokAuthJob, queued_id)
        assert job.status == "QUEUED" and job.attempt == 0 and not job.password_submitted
        assert job.phone_lock_id is None
    resources = (await auth_client.get("/tiktok-onboarding/resources")).json()
    assert resources["authIncident"]["code"] == "PLATFORM_INCIDENT_SUSPECTED"
    response = await auth_client.post("/tiktok-onboarding/incidents/resume")
    assert response.status_code == 200 and response.json()["authIncident"] is None
    async with SessionMaker() as s:
        # These old samples must not trigger the circuit again.
        assert await incidents.detect(s, owner) is None
    assert await auth.claim_job(queued_id) is not None


@pytest.mark.parametrize("code,same_ip", [("WRONG_PASSWORD", False), ("AUTH_RATE_LIMITED", True)])
async def test_credential_or_single_route_failures_do_not_claim_platform_outage(auth_client, code, same_ip):
    owner, _ = await incident_pool(auth_client, code, same_ip)
    async with SessionMaker() as s:
        assert await incidents.detect(s, owner) is None
        assert await incidents.current(s, uuid.uuid4()) is None


async def test_expired_incident_does_not_reopen_from_old_samples(auth_client):
    owner, _ = await incident_pool(auth_client)
    async with SessionMaker() as s:
        incident = await incidents.detect(s, owner)
        incident.expires_at = datetime.now(UTC) - timedelta(microseconds=1)
        await s.commit()
        assert await incidents.detect(s, owner) is None


async def test_unsupported_app_proxy_scope_blocks_placement_and_precheck(auth_client):
    batch = await imported(auth_client)
    owner, device_id, _ = await pool(batch)
    async with SessionMaker() as s:
        device = await s.get(OnboardingDevice, device_id)
        device.proxy_scope = "APP_INSTANCE"
        account = await s.scalar(select(TT))
        result = await place_accounts(s, owner, [account])
        assert result[0]["code"] == "PROXY_SCOPE_UNSUPPORTED" and not account.device_id
        slot = await s.scalar(select(AppInstance))
        proxy = await s.scalar(select(OnboardingProxy))
        with pytest.raises(OnboardingError, match="PROXY_SCOPE_UNSUPPORTED"):
            validate_binding(device, slot, proxy)
        await s.rollback()
    response = await auth_client.patch("/tiktok-onboarding/devices/"+str(device_id), json={"proxyScope": "APP_INSTANCE"})
    assert response.status_code == 409 and response.json()["code"] == "PROXY_SCOPE_UNSUPPORTED"


def test_device_proxy_binding_cannot_silently_change_per_clone():
    proxy = NS(id=uuid.uuid4())
    device = NS(proxy_scope="DEVICE", proxy_id=proxy.id)
    validate_binding(device, NS(proxy_id=None), proxy)
    with pytest.raises(OnboardingError, match="DEVICE_PROXY_BINDING_CHANGED"):
        validate_binding(device, NS(proxy_id=uuid.uuid4()), proxy)


@pytest.mark.parametrize("submitted", [False, True])
def test_network_retry_is_bounded_and_never_replays_submitted_password(submitted):
    job = NS(password_submitted=submitted, recovery_started=False, otp_cycles=0,
             retry_counts={}, events=[])
    account, slot = NS(), NS(status="NEEDS_ATTENTION")
    now = datetime.now(UTC)
    assert auth.queue_safe_retry(job, account, slot, "NETWORK_TIMEOUT", now) is not submitted
    if not submitted:
        assert auth.queue_safe_retry(job, account, slot, "NETWORK_TIMEOUT", now)
        assert not auth.queue_safe_retry(job, account, slot, "NETWORK_TIMEOUT", now)
        assert job.retry_counts == {"NETWORK_TIMEOUT": 2} and slot.status == "ASSIGNED"
    assert not auth.queue_safe_retry(job, account, slot, "WRONG_PASSWORD", now)


async def test_thirty_account_batch_password_recovery_and_manual_continuation(auth_client, monkeypatch):
    from test_tiktok_onboarding import Client
    from app.db.onboarding_models import AccountImportBatch
    batch = await imported(auth_client, 30)
    for i in range(6):
        owner, _, proxy_id = await pool(batch, name="acceptance-phone-"+str(i), slots=5, capacity=5)
        async with SessionMaker() as s:
            (await s.get(OnboardingProxy, proxy_id)).real_ip = "203.0.113." + str(i + 1)
            await s.commit()
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(TT).order_by(TT.username)))
        results = await place_accounts(s, owner, accounts)
        assert sum(r["assigned"] for r in results) == 30
        jobs = await auth.create_auth_jobs(s, accounts)
        await s.commit()
    calls = {}
    class Phone:
        def __init__(self, vmos, pad, username, **kwargs):
            self.username = username
            self.kind = int(username.removeprefix("tt_user")) % 3
            self.calls = calls.setdefault(username, [])

        async def existing_session(self):
            return False

        async def password_login(self, password, mark):
            await mark()
            self.calls.append("password")
            if self.kind == 2:
                raise OnboardingError("CAPTCHA")
            return "SUCCESS" if self.kind == 0 else "PASSWORD_RATE_LIMITED"

        async def request_email_code(self, email, mark):
            await mark()
            self.calls.append("recovery")

        async def submit_otp(self, code):
            self.calls.append("otp")
            return "CHECK_SESSION"

        async def validate_session(self, step):
            self.calls.append("session")
            return {"username": self.username, "restarted": True, "sessionValid": True,
                    "profileLoadOk": True, "feedLoadOk": True}

    monkeypatch.setattr(auth, "infrastructure_precheck", AsyncMock())
    monkeypatch.setattr(auth.tiktok_mail, "validate", AsyncMock())
    monkeypatch.setattr(auth, "wait_otp", AsyncMock(return_value="123456"))
    monkeypatch.setattr(auth.vmos_tiktok, "client", lambda: Client())
    monkeypatch.setattr(auth, "TikTokLoginPhone", Phone)
    for job in jobs:
        await auth.run_auth(str(job.id))
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(TT)))
        assert sum(a.status == "READY" for a in accounts) == 20
        manual = [a for a in accounts if a.status == "NEEDS_ATTENTION"]
        assert len(manual) == 10
        jobs = await auth.create_auth_jobs(s, manual, continue_session_only=True)
        await s.commit()
    for job in jobs:
        await auth.run_auth(str(job.id))
    async with SessionMaker() as s:
        result = await s.get(AccountImportBatch, uuid.UUID(batch["id"]))
        assert result.ready_accounts == 30 and result.needs_attention == result.failed_accounts == 0
        assert result.status == "COMPLETED"
        assert all(c.count("password") == 1 and c.count("session") == 1 for c in calls.values())
        assert sum(c.count("recovery") for c in calls.values()) == 10
        assert sum(c.count("otp") for c in calls.values()) == 10
