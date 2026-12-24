"""Synthetic acceptance tests. No real accounts, passwords, OTPs or phone traffic."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from io import BytesIO
import base64
from PIL import Image
import pytest
from sqlalchemy import select, func
from app.db.base import SessionMaker
from app.db.models import Account, VmosTask, AccountMailbox
from app.db.onboarding_models import (
    AccountImportBatch,
    GeoProfile,
    OnboardingProxy,
    OnboardingDevice,
    AppInstance,
    CredentialSecret,
)
from app.db.tiktok_onboarding_models import (
    TikTokOnboardingAccount as TTAccount,
    TikTokAuthJob,
    TikTokOtpRequest,
    TikTokAuthEvidence,
    OnboardingMailbox,
)
from app.core.crypto import decrypt, encrypt
from app.services.tiktok_import import parse_accounts
from app.services import tiktok_onboarding as service, tiktok_mail
from app.services.onboarding_geo import place_accounts, OnboardingError
from app.services.tiktok_auth_phone import (
    TikTokLoginPhone,
    screen_error,
    masked_email_matches,
)

PASSWORD = "Synthetic-TikTok-password!"
MAIL_PASSWORD = "Synthetic-mail-password!"


@pytest.mark.parametrize("outcome", ["SUCCESS", "TIMEOUT", "RATE_LIMIT"])
async def test_otp_timeout_resends_once_without_replaying_password(auth_client, monkeypatch, outcome):
    _, ids = await assigned_job(auth_client)
    jid = ids[0]
    await service.claim_job(jid)
    calls = []
    async def password(value, mark):
        calls.append("password")
        await mark()
        return "PASSWORD_RATE_LIMITED"
    async def request(email, mark):
        calls.append("request")
        await mark()
    async def resend(mark):
        calls.append("resend")
        if outcome == "RATE_LIMIT":
            raise OnboardingError("OTP_RATE_LIMITED")
        await mark()
    phone = NS(existing_session=AsyncMock(return_value=False), password_login=password,
               request_email_code=request, resend=resend,
               submit_otp=AsyncMock(return_value="CHECK_SESSION"))
    monkeypatch.setattr(service, "wait_otp", AsyncMock(side_effect=[
        OnboardingError("OTP_TIMEOUT"),
        "123456" if outcome == "SUCCESS" else OnboardingError("OTP_TIMEOUT"),
    ]))
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, jid)
        account = await session.get(TTAccount, job.account_id)
    if outcome == "SUCCESS":
        assert await service.authenticate(phone, account, jid, PASSWORD) == "RECOVERY_EMAIL"
        phone.submit_otp.assert_awaited_once_with("123456")
    else:
        with pytest.raises(OnboardingError, match="OTP_RATE_LIMITED" if outcome == "RATE_LIMIT" else "OTP_TIMEOUT"):
            await service.authenticate(phone, account, jid, PASSWORD)
        phone.submit_otp.assert_not_awaited()
    assert calls == ["password", "request", "resend"]
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, jid)
        assert job.password_submitted and job.recovery_started
        assert job.otp_cycles == (1 if outcome == "RATE_LIMIT" else 2)


async def test_wrong_password_stops_without_automatic_recovery(auth_client):
    _, ids = await assigned_job(auth_client)
    jid = ids[0]
    await service.claim_job(jid)
    async def password(value, mark):
        await mark()
        return "WRONG_PASSWORD"
    phone = NS(existing_session=AsyncMock(return_value=False), password_login=password,
               request_email_code=AsyncMock(), resend=AsyncMock())
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, jid)
        account = await session.get(TTAccount, job.account_id)
    with pytest.raises(OnboardingError, match="WRONG_PASSWORD"):
        await service.authenticate(phone, account, jid, PASSWORD)
    phone.request_email_code.assert_not_awaited()
    async with SessionMaker() as session:
        job = await session.get(TikTokAuthJob, jid)
        assert job.password_submitted and not job.recovery_started and job.otp_cycles == 0


async def test_pending_password_email_continuation_never_replays_password(auth_client, monkeypatch):
    _, ids = await assigned_job(auth_client)
    jid = ids[0]
    await service.claim_job(jid)
    await service.mark_password(jid)
    from app.services.tiktok_auth_phone import TikTokLoginPhone
    nodes = [{"class":"android.widget.Button","enabled":"true","clickable":"true",
              "text":"Эл. адрес m***0@rambler.ru"}]
    async def request(email, mark):
        await mark()
    phone = NS(
        existing_session=AsyncMock(), password_login=AsyncMock(), _open_app=AsyncMock(),
        read=AsyncMock(return_value=(nodes,None)),
        label=TikTokLoginPhone.label, email_option=TikTokLoginPhone.email_option,
        code_visible=lambda ns:False, request_password_email_code=request,
        submit_otp=AsyncMock(return_value="CHECK_SESSION"),
    )
    monkeypatch.setattr(service, "wait_otp", AsyncMock(return_value="123456"))
    async with SessionMaker() as s:
        job=await s.get(TikTokAuthJob,jid)
        account=await s.get(TTAccount,job.account_id)
    assert await service.authenticate(phone,account,jid,PASSWORD)=="PASSWORD_EMAIL"
    phone.password_login.assert_not_awaited()
    phone.existing_session.assert_not_awaited()
    phone.submit_otp.assert_awaited_once_with("123456")
    async with SessionMaker() as s:
        job=await s.get(TikTokAuthJob,jid)
        assert job.password_submitted and not job.recovery_started and job.otp_cycles==1


async def test_explicit_recovery_navigation_resume_keeps_password_and_otp_guards(auth_client,monkeypatch):
    _,ids=await assigned_job(auth_client);jid=ids[0]
    await service.claim_job(jid);await service.mark_password(jid)
    await service.begin_recovery(jid,'PASSWORD_RATE_LIMITED')
    async with SessionMaker() as s:
        job=await s.get(TikTokAuthJob,jid)
        job.retry_counts={'resume_recovery_navigation':1};await s.commit()
        account=await s.get(TTAccount,job.account_id)
    async def request(email,mark):await mark()
    phone=NS(existing_session=AsyncMock(),password_login=AsyncMock(),request_email_code=request,
             submit_otp=AsyncMock(return_value='CHECK_SESSION'),_open_app=AsyncMock())
    monkeypatch.setattr(service,'wait_otp',AsyncMock(return_value='123456'))
    assert await service.authenticate(phone,account,jid,'')=='RECOVERY_EMAIL'
    phone.password_login.assert_not_awaited();phone.existing_session.assert_not_awaited()
    phone._open_app.assert_awaited_once()
    phone.submit_otp.assert_awaited_once_with('123456')
    async with SessionMaker() as s:
        job=await s.get(TikTokAuthJob,jid)
        assert job.password_submitted and job.recovery_started and job.otp_cycles==1
    # The persisted consumed cycle forbids requesting or replaying the code.
    phone.submit_otp.reset_mock()
    assert await service.authenticate(phone,account,jid,'')=='RECOVERY_EMAIL'
    phone.submit_otp.assert_not_awaited()


async def test_preview_checks_tiktok_format_without_creating_mail_jobs(auth_client):
    from app.db.mail_models import MailJob
    source = f"tt_demo:{PASSWORD}:tt_demo@example.org:{MAIL_PASSWORD}\nmail@example.org:MailboxPassword"
    response = await auth_client.post('/tiktok-onboarding/imports/preview', files={'file': ('pool.txt', source.encode(), 'text/plain')})
    assert response.status_code == 200
    assert response.json() == {'total': 2, 'valid': 1, 'invalid': 1, 'errors': [{'row': 2, 'code': 'MAILBOX_FORMAT', 'status': 'INVALID_FORMAT'}]}
    assert PASSWORD not in response.text and MAIL_PASSWORD not in response.text
    async with SessionMaker() as session:
        for model in (AccountImportBatch, TTAccount, OnboardingMailbox, CredentialSecret, TikTokAuthJob, MailJob):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


def test_tiktok_import_reports_username_error_instead_of_generic_format():
    records, errors, total = parse_accounts(f'bad-login:{PASSWORD}:mail@example.org:{MAIL_PASSWORD}'.encode(), 'accounts.txt')
    assert total == 1 and not records
    assert errors == [{'row': 1, 'code': 'INVALID_USERNAME', 'status': 'INVALID_FORMAT'}]


def row(i, country="US", domain="rambler.ru"):
    return f"tt_user{i}:{PASSWORD}:mail{i}@{domain}:{MAIL_PASSWORD}:{country}"


def test_parse_100_rows_96_valid_and_4_broken():
    data = "\n".join(
        [
            *(
                row(i, domain="hotmail.com" if i % 2 else "rambler.ru")
                for i in range(96)
            ),
            "broken",
            "missing:password:fields",
            "bad:pass:notemail:mailpass",
            row(99, "BAD"),
        ]
    )
    records, errors, total = parse_accounts(data.encode(), "accounts.txt")
    assert total == 100 and len(records) == 96 and len(errors) == 4
    assert {r.provider for r in records} == {"RAMBLER", "MICROSOFT"}
    assert all(e["status"] == "INVALID_FORMAT" for e in errors)
    assert PASSWORD not in repr(records) + repr(errors) and MAIL_PASSWORD not in repr(
        records
    ) + repr(errors)


@pytest.mark.parametrize("delimiter", [":", ";", "|"])
def test_delimiters_and_explicit_geo(delimiter):
    records, errors, total = parse_accounts(
        delimiter.join(
            ["example_user", PASSWORD, "owner@live.com", MAIL_PASSWORD, "UK"]
        ).encode(),
        "pool.txt",
        "DE",
    )
    assert (
        not errors
        and total == 1
        and records[0].geo_country == "GB"
        and records[0].provider == "MICROSOFT"
    )


def test_csv_quotes_and_malformed_row_do_not_abort_batch():
    source = 'username,password,email,email_password,geo_country\ngood_one,"a:b;c|d",one@rambler.ru,"mail,pw",US\nbroken,"unterminated\ngood_two,pw,two@example.org,mailpw,DE'
    records, errors, total = parse_accounts(source.encode(), "accounts.csv")
    assert (
        total == 3
        and len(records) == 2
        and errors == [{"row": 3, "code": "INVALID_FORMAT", "status": "INVALID_FORMAT"}]
    )
    assert records[0].password == "a:b;c|d" and records[0].email_password == "mail,pw"
    assert records[1].provider == "UNSUPPORTED"


async def imported(client, count=1, data=None):
    response = await client.post(
        "/tiktok-onboarding/imports",
        files={
            "file": (
                "pool.txt",
                (data or "\n".join(row(i) for i in range(count))).encode(),
                "text/plain",
            )
        },
    )
    assert response.status_code == 201, response.text
    assert PASSWORD not in response.text and MAIL_PASSWORD not in response.text
    return response.json()


async def pool(batch, capacity=3, slots=3, country="US", name="test-phone"):
    async with SessionMaker() as s:
        owner = (await s.get(AccountImportBatch, uuid.UUID(batch["id"]))).user_id
        profile = GeoProfile(
            user_id=owner,
            name=country,
            country=country,
            region="Region",
            timezone="America/New_York",
            locale="en-US",
            gps_lat=40.7,
            gps_lon=-74,
        )
        proxy = OnboardingProxy(
            user_id=owner,
            name=name,
            host="proxy.example",
            port=9000,
            real_ip="203.0.113.1" if country == "US" else "203.0.113.2",
            real_country=country,
            real_region="Region",
            status="HEALTHY",
            last_checked_at=datetime.now(UTC),
        )
        s.add_all([profile, proxy])
        await s.flush()
        device = OnboardingDevice(
            user_id=owner,
            provider_ref=name,
            device_name=name,
            geo_profile_id=profile.id,
            status="ONLINE",
            health_status="HEALTHY",
            account_capacity=capacity,
            last_seen_at=datetime.now(UTC),
        )
        s.add(device)
        await s.flush()
        for i in range(slots):
            s.add(
                AppInstance(
                    user_id=owner,
                    device_id=device.id,
                    platform="tiktok",
                    package_name="com.zhiliaoapp.musically",
                    android_user_id=i + 10,
                    clone_index=i + 1,
                )
            )
        await s.commit()
        return owner, device.id, proxy.id


async def assigned_job(client, count=1):
    batch = await imported(client, count)
    owner, device_id, proxy_id = await pool(batch)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(TTAccount).order_by(TTAccount.username)))
        await place_accounts(s, owner, accounts)
        jobs = await service.create_auth_jobs(s, accounts)
        await s.commit()
        return batch, [j.id for j in jobs]


async def test_import_vault_idempotence_counters_and_platform_isolation(auth_client):
    batch = await imported(
        auth_client, data=row(1) + "\nbroken\n" + row(2, domain="live.com")
    )
    assert (
        batch["totalAccounts"],
        batch["validAccounts"],
        batch["invalidAccounts"],
    ) == (3, 2, 1)
    assert sum(batch["statusCounts"].values()) == 3
    assert batch["providerCounts"] == {"RAMBLER": 1, "MICROSOFT": 1}
    assert (await auth_client.get("/instagram-onboarding/batches")).json() == []
    assert (
        await auth_client.get("/instagram-onboarding/batches/" + batch["id"])
    ).status_code == 404
    async with SessionMaker() as s:
        secrets = list(await s.scalars(select(CredentialSecret)))
        assert len(secrets) == 4 and {decrypt(v.ciphertext) for v in secrets} == {
            PASSWORD,
            MAIL_PASSWORD,
        }
        assert all(v.ciphertext not in json.dumps(batch) for v in secrets)
        assert await s.scalar(select(func.count()).select_from(TikTokAuthJob)) == 0
    # A repeat consisting entirely of managed accounts opens the original batch.
    again = await imported(auth_client, data=row(1) + "\n" + row(2, domain="live.com"))
    assert again["id"] == batch["id"] and again["importNotice"]["count"] == 2


async def test_repeat_malformed_file_reuses_original_batch_and_preserves_finished_at(
    auth_client,
):
    data = row(0) + "\nbroken"
    first = await imported(auth_client, data=data)
    again = await imported(auth_client, data=data)
    assert first["id"] == again["id"] and again["validAccounts"] == 1
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(AccountImportBatch)) == 1
        account = await s.scalar(select(TTAccount))
        account.status = "NEEDS_ATTENTION"
        batch = await s.get(AccountImportBatch, account.batch_id)
        await service.refresh_batch(s, batch)
        timestamp = batch.finished_at
        await service.refresh_batch(s, batch)
        assert batch.finished_at == timestamp


async def test_invalid_otp_allows_one_fresh_cycle_and_stops_after_two(
    auth_client, monkeypatch
):
    _, ids = await assigned_job(auth_client)
    calls = []

    async def precheck(*args):
        pass

    async def mail(*args):
        pass

    async def code(request_id):
        async with SessionMaker() as s:
            request = await s.get(TikTokOtpRequest, request_id)
            return "123456" if request.cycle == 1 else "654321"

    class Phone:
        last_nodes = []

        def __init__(self, *args, **kwargs):
            self.vmos = NS()
            self.pad_code = "test"

        async def existing_session(self):
            return False

        async def password_login(self, password, before_submit):
            await before_submit()
            calls.append("password")
            return "PASSWORD_RATE_LIMITED"

        async def request_email_code(self, email, before_request):
            await before_request()

        async def resend(self, before_request):
            calls.append("resend")
            await before_request()

        async def submit_otp(self, value):
            calls.append(value)
            return "INVALID_OTP"

        async def validate_session(self, step):
            calls.append("session")
            raise OnboardingError("SESSION_NOT_CREATED")

    monkeypatch.setattr(service, "infrastructure_precheck", precheck)
    monkeypatch.setattr(tiktok_mail, "validate", mail)
    monkeypatch.setattr(service, "wait_otp", code)
    monkeypatch.setattr(service.vmos_tiktok, "client", lambda: Client())
    monkeypatch.setattr(service, "TikTokLoginPhone", Phone)
    await service.run_auth(str(ids[0]))
    assert calls == ["password", "123456", "resend", "654321", "session"]
    async with SessionMaker() as s:
        job = await s.get(TikTokAuthJob, ids[0])
        assert (
            job.otp_cycles == 2
            and job.status == "NEEDS_ATTENTION"
            and job.last_error_code == "EMAIL_VERIFICATION_FAILED"
        )


async def test_tiktok_placement_does_not_use_instagram_slots_or_wrong_geo(auth_client):
    batch = await imported(
        auth_client,
        15,
        data="\n".join(row(i, "US" if i < 10 else "DE") for i in range(15)),
    )
    owner, us, _ = await pool(batch, capacity=6, slots=7, name="phone-us")
    _, de, _ = await pool(batch, capacity=10, slots=10, country="DE", name="phone-de")
    async with SessionMaker() as s:
        first = await s.scalar(
            select(AppInstance).where(AppInstance.device_id == us).limit(1)
        )
        first.platform = "instagram"
        await s.commit()
        accounts = list(await s.scalars(select(TTAccount).order_by(TTAccount.username)))
        result = await place_accounts(s, owner, accounts)
        await s.commit()
        assert sum(r["assigned"] for r in result) == 11
        assert sum(a.status == "WAITING_FOR_GEO_RESOURCE" for a in accounts) == 4
        assert sum(a.device_id == us for a in accounts) == 6
        assert sum(a.device_id == de for a in accounts) == 5
        assigned = [a.app_instance_id for a in accounts if a.app_instance_id]
        assert len(assigned) == len(set(assigned)) and first.id not in assigned


def message(
    code,
    stamp,
    *,
    sender="noreply@account.tiktok.com",
    email="mail0@rambler.ru",
    platform="TikTok",
):
    return {
        "receivedDateTime": stamp.isoformat(),
        "from": {"emailAddress": {"address": sender}},
        "toRecipients": [{"emailAddress": {"address": email}}],
        "subject": platform + " verification code",
        "body": {"content": code},
    }


def test_only_new_tiktok_mail_for_correct_recipient_is_eligible():
    since = datetime.now(UTC)
    messages = [
        message("111111", since - timedelta(seconds=1)),
        message(
            "222222",
            since + timedelta(seconds=1),
            sender="security@instagram.com",
            platform="Instagram",
        ),
        message("333333", since + timedelta(seconds=1), email="other@rambler.ru"),
        message("444444", since + timedelta(seconds=2)),
        message(
            "555555",
            since + timedelta(seconds=1),
            sender="noreply@tiktok.com.evil.example",
        ),
    ]
    assert tiktok_mail.select_code(messages, "mail0@rambler.ru", since)[0] == "444444"
    assert (
        tiktok_mail.select_code([message("111111", since)], "mail0@rambler.ru", since)
        is None
    )


async def test_bad_mail_blocks_all_phone_login_activity(auth_client, monkeypatch):
    batch, ids = await assigned_job(auth_client)

    async def bad_mail(session, account):
        account.mail_status = account.last_mail_error = "EMAIL_AUTH_FAILED"
        await session.commit()
        raise OnboardingError("EMAIL_AUTH_FAILED")

    monkeypatch.setattr(tiktok_mail, "validate", bad_mail)
    monkeypatch.setattr(
        service.vmos_tiktok, "client", lambda: pytest.fail("TikTok must not be opened")
    )
    await service.run_auth(str(ids[0]))
    async with SessionMaker() as s:
        a = await s.scalar(select(TTAccount))
        assert (
            a.status == "NEEDS_ATTENTION"
            and a.mail_status == "EMAIL_AUTH_FAILED"
            and a.last_auth_error == "PRECHECK_FAILED"
        )
        job = await s.get(TikTokAuthJob, ids[0])
        assert not job.password_submitted and job.status == "NEEDS_ATTENTION"
        assert (await s.get(VmosTask, job.phone_lock_id)).status == "failed"
        b = await s.get(AccountImportBatch, uuid.UUID(batch["id"]))
        assert b.status == "COMPLETED" and b.needs_attention == 1


class Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@pytest.mark.parametrize(
    "flow",
    [
        "PASSWORD",
        "PASSWORD_EMAIL",
        "RECOVERY_EMAIL",
        "EXISTING_SESSION",
        "FALSE_NEGATIVE",
        "CAPTCHA",
        "MISMATCH",
        "BAD_PROOF",
        "CONTINUE",
    ],
)
async def test_auth_branches_and_ready_requires_restarted_exact_session(
    auth_client, monkeypatch, flow
):
    batch, ids = await assigned_job(auth_client)
    jid = ids[0]
    calls = []

    async def precheck(*args):
        calls.append("precheck")

    async def valid_mail(*args):
        calls.append("mail")

    async def found_code(request_id):
        calls.append("mail_code")
        return "123456"

    class Phone:
        last_nodes = []

        def __init__(self, *args, **kw):
            self.vmos = NS()
            self.pad_code = "test"

        async def existing_session(self):
            return flow == "EXISTING_SESSION"

        async def password_login(self, password, before_submit):
            assert password == PASSWORD
            await before_submit()
            calls.append("password_once")
            if flow == "CAPTCHA":
                raise OnboardingError("CAPTCHA")
            return (
                "PASSWORD_RATE_LIMITED"
                if flow == "RECOVERY_EMAIL"
                else "EMAIL_CODE_REQUIRED" if flow == "PASSWORD_EMAIL"
                else "VERIFICATION_FAILED" if flow == "FALSE_NEGATIVE" else "SUCCESS"
            )

        async def request_email_code(self, email, before_request):
            calls.append("recovery_once")
            await before_request()

        async def request_password_email_code(self, email, before_request):
            calls.append("password_email_once")
            await before_request(already_sent=True)

        async def submit_otp(self, code):
            assert code == "123456"
            calls.append("otp_once")
            return "CHECK_SESSION"

        async def validate_session(self, step):
            calls.append("restart_validate")
            if flow == "MISMATCH":
                raise OnboardingError("SESSION_ACCOUNT_MISMATCH")
            return {
                "username": "other" if flow == "BAD_PROOF" else "tt_user0",
                "restarted": True,
                "sessionValid": True,
                "profileLoadOk": True,
                "feedLoadOk": True,
            }

    monkeypatch.setattr(service, "infrastructure_precheck", precheck)
    monkeypatch.setattr(tiktok_mail, "validate", valid_mail)
    monkeypatch.setattr(service, "wait_otp", found_code)
    monkeypatch.setattr(service.vmos_tiktok, "client", lambda: Client())
    monkeypatch.setattr(service, "TikTokLoginPhone", Phone)
    if flow == "CONTINUE":
        async with SessionMaker() as s:
            (await s.get(TikTokAuthJob, jid)).continue_session_only = True
            await s.commit()
    await service.run_auth(str(jid))
    async with SessionMaker() as s:
        job = await s.get(TikTokAuthJob, jid)
        account = await s.get(TTAccount, job.account_id)
        if flow in {"CAPTCHA", "MISMATCH", "BAD_PROOF"}:
            assert job.status == account.status == "NEEDS_ATTENTION"
        else:
            assert (
                job.status == account.status == "READY"
                and account.last_session_check_at
            )
            assert "restart_validate" in calls
            assert (await s.get(Account, account.id)).status.value == "active"
        if flow == "RECOVERY_EMAIL":
            assert (
                calls.count("password_once")
                == calls.count("recovery_once")
                == calls.count("otp_once")
                == 1
            )
            assert job.recovery_started and job.otp_cycles == 1
            assert any(
                e.get("password_login_result") == "RATE_LIMITED"
                and e.get("fallback") == "RECOVERY"
                for e in job.events
            )
        if flow == "PASSWORD_EMAIL":
            assert job.auth_method == "PASSWORD_EMAIL" and not job.recovery_started
            assert job.otp_cycles == 1 and calls.count("password_email_once") == 1
            assert "recovery_once" not in calls and calls.count("password_once") == 1
            request = await s.scalar(select(TikTokOtpRequest).where(TikTokOtpRequest.job_id == jid))
            submitted_at = max(datetime.fromisoformat(e["at"]) for e in job.events if e["step"] == "PASSWORD_LOGIN")
            assert request.requested_at.replace(tzinfo=UTC) == submitted_at
        if flow in {"CONTINUE", "EXISTING_SESSION"}:
            assert (
                not job.password_submitted
                and not job.otp_cycles
                and "password_once" not in calls
            )
        assert (await s.get(VmosTask, job.phone_lock_id)).status in {
            "success",
            "failed",
        }


async def test_concurrency_and_persistent_side_effect_limits(auth_client, monkeypatch):
    _, ids = await assigned_job(auth_client, 2)
    first = await service.claim_job(ids[0])
    assert first
    assert await service.claim_job(ids[1]) is None
    await service.mark_password(ids[0])
    with pytest.raises(OnboardingError, match="PASSWORD_ALREADY_SUBMITTED"):
        await service.mark_password(ids[0])
    await service.begin_recovery(ids[0], "PASSWORD_RATE_LIMITED")
    with pytest.raises(OnboardingError, match="RECOVERY_ALREADY_STARTED"):
        await service.begin_recovery(ids[0], "PASSWORD_RATE_LIMITED")
    one = await service.new_otp_request(ids[0])
    two = await service.new_otp_request(ids[0])
    assert one != two
    with pytest.raises(OnboardingError, match="EMAIL_VERIFICATION_FAILED"):
        await service.new_otp_request(ids[0])
    await service.otp_status(one, "SUBMITTED")
    with pytest.raises(OnboardingError, match="OTP_ALREADY_SUBMITTED"):
        await service.otp_status(one, "SUBMITTED")


@pytest.mark.parametrize(
    "text,phase,error",
    [
        ("Too many attempts", "PASSWORD_LOGIN", "PASSWORD_RATE_LIMITED"),
        ("Too many requests", "RECOVERY", "AUTH_RATE_LIMITED"),
        ("Try again later", "OTP", "OTP_RATE_LIMITED"),
        ("Verify you're human", "PASSWORD_LOGIN", "CAPTCHA"),
        ("Confirm on another device", "RECOVERY", "DEVICE_APPROVAL_REQUIRED"),
        ("Verification failed", "OTP", "VERIFICATION_FAILED"),
    ],
)
def test_auth_result_classification(text, phase, error):
    assert screen_error(text, phase) == error


def test_evidence_redacts_visible_inputs_and_is_not_plain_password_screenshot():
    buffer = BytesIO()
    Image.new("RGB", (20, 30), "red").save(buffer, format="PNG")
    payload = service.redact_evidence(
        [
            {
                "class": "android.widget.EditText",
                "text": PASSWORD,
                "password": "true",
                "bounds": "[0,0][20,30]",
            }
        ],
        buffer.getvalue(),
        (PASSWORD,),
    )
    assert PASSWORD not in payload["xml"]
    with Image.open(BytesIO(base64.b64decode(payload["screenshot"]))) as image:
        assert image.getpixel((10, 10)) == (0, 0, 0)


@pytest.mark.parametrize(
    "masked,expected",
    [
        ("m***0@rambler.ru", True),
        ("mail0@rambler.ru", True),
        ("other@rambler.ru", False),
        ("***@rambler.ru", False),
        ("m***0@evil.example", False),
    ],
)
def test_email_destination_cannot_silently_use_another_mailbox(masked, expected):
    assert masked_email_matches(masked, "mail0@rambler.ru") is expected


async def test_twenty_mailboxes_provider_outcomes_and_no_network_for_unsupported(
    auth_client, monkeypatch
):
    await imported(
        auth_client,
        data="\n".join(
            row(i, domain="example.org" if i >= 18 else "rambler.ru") for i in range(20)
        ),
    )
    calls = []

    def probe(email, password, since=None):
        assert password == MAIL_PASSWORD
        calls.append(email)
        if int(email.split("@")[0][4:]) >= 15:
            raise OnboardingError("EMAIL_AUTH_FAILED")
        return []

    monkeypatch.setattr(tiktok_mail, "_rambler", probe)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(TTAccount)))
        for a in accounts:
            try:
                await tiktok_mail.validate(s, a)
            except OnboardingError:
                pass
        assert sum(a.mail_status == "MAIL_VALID" for a in accounts) == 15
        assert sum(a.mail_status == "EMAIL_AUTH_FAILED" for a in accounts) == 3
        assert sum(a.mail_status == "EMAIL_PROVIDER_UNSUPPORTED" for a in accounts) == 2
        assert len(calls) == 18


async def test_microsoft_requires_oauth_for_the_exact_imported_address(
    auth_client, monkeypatch
):
    await imported(auth_client, data=row(0, domain="outlook.com"))
    async with SessionMaker() as s:
        a = await s.scalar(select(TTAccount))
        with pytest.raises(OnboardingError, match="EMAIL_OAUTH_REQUIRED"):
            await tiktok_mail.validate(s, a)
        linked = AccountMailbox(
            account_id=a.id,
            user_id=a.user_id,
            provider="microsoft",
            mailbox_email=a.email,
            recipient_email=a.email,
            refresh_token_encrypted=encrypt("Synthetic-OAuth-token"),
        )
        s.add(linked)
        await s.commit()

        async def token(session, mailbox):
            return "Synthetic-access-token"

        async def get(token, path, params):
            assert path == "/me/mailFolders/inbox/messages"
            return {"value": []}

        monkeypatch.setattr(tiktok_mail.account_mail, "_access_token", token)
        monkeypatch.setattr(tiktok_mail.account_mail, "_graph_get", get)
        await tiktok_mail.validate(s, a)
        assert a.mail_status == "MAIL_VALID" and a.last_mail_error is None
        linked.recipient_email = "other@outlook.com"
        await s.commit()
        with pytest.raises(OnboardingError, match="EMAIL_ACCOUNT_MISMATCH"):
            await tiktok_mail.validate(s, a)


async def test_otp_timeout_has_no_resend_or_credential_replay(auth_client, monkeypatch):
    _, ids = await assigned_job(auth_client)
    await service.claim_job(ids[0])
    request_id = await service.new_otp_request(ids[0])

    async def empty(*args):
        return []

    monkeypatch.setattr(tiktok_mail, "messages", empty)
    monkeypatch.setattr(service.settings, "tiktok_otp_timeout_sec", 0.02)
    monkeypatch.setattr(service.settings, "tiktok_otp_poll_interval_sec", 0.01)
    with pytest.raises(OnboardingError, match="OTP_TIMEOUT"):
        await service.wait_otp(request_id)
    async with SessionMaker() as s:
        assert (await s.get(TikTokOtpRequest, request_id)).status == "OTP_TIMEOUT"
        job = await s.get(TikTokAuthJob, ids[0])
        assert job.otp_cycles == 1 and not job.password_submitted


async def test_global_concurrency_limit_and_restart_never_replays_password(
    auth_client, monkeypatch
):
    batch = await imported(auth_client, 2)
    owner, _, _ = await pool(batch, capacity=1, slots=1, name="one")
    await pool(batch, capacity=1, slots=1, country="US", name="two")
    # EXCLUSIVE_DEVICE proxies with the same IP must not permit a second phone.
    async with SessionMaker() as s:
        proxies = list(await s.scalars(select(OnboardingProxy)))
        proxies[1].real_ip = "203.0.113.9"
        await s.commit()
        accounts = list(await s.scalars(select(TTAccount)))
        await place_accounts(s, owner, accounts)
        jobs = await service.create_auth_jobs(s, accounts)
        await s.commit()
        ids = [j.id for j in jobs]
    assert len(ids) == 2
    monkeypatch.setattr(service.settings, "tiktok_auth_concurrency", 1)
    first = await service.claim_job(ids[0])
    assert first
    assert await service.claim_job(ids[1]) is None
    await service.mark_password(ids[0])
    await service.recover_onboarding()
    async with SessionMaker() as s:
        job = await s.get(TikTokAuthJob, ids[0])
        assert job.status == "NEEDS_ATTENTION" and job.password_submitted
        assert (await s.get(VmosTask, job.phone_lock_id)).status == "failed"
    assert await service.claim_job(ids[1])


async def test_general_account_update_cannot_skip_geo_or_mark_ready(auth_client):
    batch = await imported(auth_client)
    aid = batch["accounts"][0]["id"]
    response = await auth_client.patch("/accounts/" + aid, json={"status": "active"})
    assert (
        response.status_code == 409
        and response.json()["code"] == "ONBOARDING_NOT_READY"
    )
    response = await auth_client.patch(
        "/accounts/" + aid, json={"password": "Synthetic-new-password"}
    )
    assert (
        response.status_code == 409
        and response.json()["code"] == "ONBOARDING_MANAGED_ACCOUNT"
    )


def test_tiktok_migration_matches_metadata_and_can_be_reverted(tmp_path):
    import importlib.util
    from sqlalchemy import create_engine, MetaData, inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.autogenerate import compare_metadata
    from app.db.models import Base

    names = {
        "mail_jobs",
        "mail_worker_heartbeats",
        "onboarding_mailboxes",
        "tiktok_onboarding_accounts",
        "tiktok_auth_jobs",
        "tiktok_otp_requests",
        "tiktok_auth_evidence",
    }
    old = MetaData()
    for table in Base.metadata.sorted_tables:
        if table.name not in names:
            table.to_metadata(old)
    engine = create_engine("sqlite:///" + str(tmp_path / "tiktok-migration.sqlite3"))
    old.create_all(engine)
    spec = importlib.util.spec_from_file_location(
        "migration0036", "app/alembic/versions/0036_tiktok_onboarding.py"
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    mail_spec = importlib.util.spec_from_file_location(
        "migration0037", "app/alembic/versions/0037_mail_worker.py"
    )
    mail_migration = importlib.util.module_from_spec(mail_spec)
    mail_spec.loader.exec_module(mail_migration)
    with engine.begin() as conn:
        context = MigrationContext.configure(
            conn,
            opts={
                "include_object": lambda obj, name, kind, reflected, compare_to: (
                    name in names if kind == "table" else True
                )
            },
        )
        with Operations.context(context):
            migration.upgrade()
            mail_migration.upgrade()
        assert compare_metadata(context, Base.metadata) == []
        with Operations.context(context):
            mail_migration.downgrade()
            migration.downgrade()
        assert not names.intersection(inspect(conn).get_table_names())
    engine.dispose()
