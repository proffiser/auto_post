import json, uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
import pytest
from sqlalchemy import select, func
from app.db.base import SessionMaker
from app.db.models import Account, User, VmosTask
from app.db.onboarding_models import (
    GeoProfile,
    OnboardingProxy,
    OnboardingDevice,
    AppInstance,
    InstagramAccount,
    CredentialSecret,
    InstagramAuthJob,
    AccountImportBatch,
)
from app.services.instagram_import import parse_accounts
from app.services.onboarding_geo import geo_match, place_accounts, OnboardingError
from app.services import instagram_onboarding as service

SECRET = "JBSWY3DPEHPK3PXP"
PASSWORD = "TestPassword-DO-NOT-EXPOSE"


@pytest.mark.parametrize("source,code", [
    ("mail@example.org:MailboxPassword", "MAILBOX_FORMAT"),
    ("demo:AccountPassword:mail@example.org:MailboxPassword", "INSTAGRAM_TOTP_REQUIRED"),
    ("demo:AccountPassword:123456", "INVALID_TOTP_SECRET"),
    (f"demo:AccountPassword:{SECRET}:ZZ", "INVALID_COUNTRY"),
])
def test_invalid_import_explains_specific_problem_without_secrets(source, code):
    records, errors, total = parse_accounts(source.encode(), "accounts.txt")
    assert total == 1 and not records
    assert errors == [{"row": 1, "code": code}]
    assert "Password" not in json.dumps(errors) and "mail@example.org" not in json.dumps(errors)


async def test_import_preview_validates_without_creating_accounts_or_secrets(auth_client):
    source = f"demo:{PASSWORD}:{SECRET}\nmail@example.org:MailboxPassword"
    response = await auth_client.post("/instagram-onboarding/imports/preview", files={"file": ("accounts.txt", source.encode(), "text/plain")})
    assert response.status_code == 200
    assert response.json() == {"total": 2, "valid": 1, "invalid": 1, "errors": [{"row": 2, "code": "MAILBOX_FORMAT"}]}
    assert PASSWORD not in response.text and SECRET not in response.text and "mail@example.org" not in response.text
    async with SessionMaker() as session:
        for model in (Account, InstagramAccount, AccountImportBatch, CredentialSecret, InstagramAuthJob):
            assert await session.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("delimiter", [":", "|", ";"])
def test_txt_parser_geo_and_secret_validation(delimiter):
    data = f"user01{delimiter}{PASSWORD}{delimiter}{SECRET}{delimiter}US\nuser02{delimiter}{PASSWORD}{delimiter}{SECRET}\nbroken\n"
    records, errors, total = parse_accounts(data.encode(), "accounts.txt", "DE")
    assert total == 3 and len(records) == 2 and len(errors) == 1
    assert [r.geo_country for r in records] == ["US", "DE"]
    assert PASSWORD not in repr(records) and SECRET not in repr(records)


def test_csv_quotes_and_unknown_geo_are_not_guessed():
    records, errors, total = parse_accounts(
        f'username,password,totp_secret,geo_country\nuser01,"a:b;c|d",{SECRET},\nuser02,pass,{SECRET},UK'.encode(),
        "accounts.csv",
    )
    assert not errors and total == 2
    assert records[0].password == "a:b;c|d" and records[0].geo_country is None
    assert records[1].geo_country == "GB"


@pytest.mark.parametrize("delimiter", [":", "|", ";"])
def test_txt_pool_three_accounts_with_email_and_mail_password(delimiter):
    mailbox_password = "FakeMailboxPassword-for-test"
    lines = [
        delimiter.join(
            (
                f"pool_user{i}",
                PASSWORD,
                f"user{i}@example.org",
                mailbox_password,
                SECRET,
            )
        )
        for i in range(3)
    ]
    records, errors, total = parse_accounts("\n".join(lines).encode(), "pool.txt", "US")
    assert total == len(records) == 3 and not errors
    assert [r.username for r in records] == [f"pool_user{i}" for i in range(3)]
    for i, record in enumerate(records):
        assert record.password == PASSWORD and record.totp_secret == SECRET
        assert record.email == f"user{i}@example.org" and record.geo_country == "US"
        assert mailbox_password not in repr(record.__dict__)
    records, errors, _ = parse_accounts(
        (lines[0] + delimiter + "DE").encode(), "pool.txt", "US"
    )
    assert not errors and records[0].geo_country == "DE"
    records, errors, _ = parse_accounts(lines[0].encode(), "pool.txt")
    assert not errors and records[0].geo_country is None


async def test_import_pool_uses_instagram_password_and_final_totp(auth_client):
    from app.core.crypto import decrypt

    mailbox_password = "FakeMailboxPassword-for-test"
    data = "\n".join(
        f"pool_user{i}:{PASSWORD}:user{i}@example.org:{mailbox_password}:{SECRET}"
        for i in range(3)
    )
    response = await auth_client.post(
        "/instagram-onboarding/imports",
        files={"file": ("pool.txt", data.encode(), "text/plain")},
        data={"default_country": "US"},
    )
    assert response.status_code == 201
    batch = response.json()
    assert batch["validAccounts"] == 3 and batch["invalidAccounts"] == 0
    assert all(
        value not in response.text for value in (PASSWORD, SECRET, mailbox_password)
    )
    async with SessionMaker() as s:
        accounts = list(
            await s.scalars(
                select(InstagramAccount).order_by(InstagramAccount.username)
            )
        )
        secrets = list(await s.scalars(select(CredentialSecret)))
        assert len(accounts) == 3 and len(secrets) == 6
        for i, account in enumerate(accounts):
            assert (
                account.email == f"user{i}@example.org"
                and account.account_geo_country == "US"
            )
            assert (
                decrypt(
                    (
                        await s.get(CredentialSecret, account.password_secret_id)
                    ).ciphertext
                )
                == PASSWORD
            )
            assert (
                decrypt(
                    (await s.get(CredentialSecret, account.totp_secret_id)).ciphertext
                )
                == SECRET
            )
        assert all(decrypt(secret.ciphertext) != mailbox_password for secret in secrets)


async def test_available_countries_use_owners_checked_proxies_without_devices(
    auth_client, monkeypatch
):
    from urllib.parse import urlsplit
    from app.services import proxy_check

    batch = await imported(auth_client, 4)
    raw = "socks5://pool-user:PoolPassword@one.example:9001"
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(Account).order_by(Account.login)))
        for account, address in zip(
            accounts, (raw, raw, "http://two.example:9002", "http://down.example:9003")
        ):
            account.proxy = address
        other = User(email="private-pool@example.org", password_hash="unused")
        s.add(other)
        await s.flush()
        s.add(
            Account(
                user_id=other.id,
                platform="instagram",
                login="private",
                password_encrypted="unused",
                proxy="http://private.example:9004",
            )
        )
        await s.commit()
    # A manually registered matching proxy must be reused, preserving its policy.
    created = await auth_client.post(
        "/instagram-onboarding/proxies",
        json={"name": "Existing shared", "url": raw, "sharingPolicy": "SHARED"},
    )
    assert created.status_code == 201
    calls = []
    gb_country = "GB"

    async def through(url, check):
        host = urlsplit(url).hostname
        calls.append(host)
        assert check == "geo" and host != "private.example"
        if host == "down.example":
            return False, "unavailable"
        return True, json.dumps(
            {
                "success": True,
                "ip": "203.0.113.1" if host == "one.example" else "203.0.113.2",
                "country_code": gb_country if host == "one.example" else "DE",
            }
        )

    monkeypatch.setattr(proxy_check, "_through", through)
    result = await auth_client.post("/instagram-onboarding/proxies/sync-existing")
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["proxyCountries"] == [
        {"country": "DE", "proxyCount": 1},
        {"country": "GB", "proxyCount": 1},
    ]
    assert not data["devices"] and not data["geoProfiles"]
    assert len(data["proxies"]) == len(calls) == 3
    assert "PoolPassword" not in result.text and "pool-user" not in result.text
    assert (
        next(p for p in data["proxies"] if p["id"] == created.json()["id"])[
            "sharingPolicy"
        ]
        == "SHARED"
    )
    again = await auth_client.post("/instagram-onboarding/proxies/sync-existing")
    assert again.json()["proxyCountries"] == data["proxyCountries"] and len(calls) == 3
    gb_country = "US"
    forced = await auth_client.post(
        "/instagram-onboarding/proxies/sync-existing?force=true"
    )
    assert forced.json()["proxyCountries"] == [
        {"country": "DE", "proxyCount": 1},
        {"country": "US", "proxyCount": 1},
    ]
    assert len(calls) == 6
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(OnboardingProxy)) == 3
        imported_rows = list(await s.scalars(select(InstagramAccount)))
        assert all(
            a.account_geo_country == "US" and not a.device_id for a in imported_rows
        )
        assert (
            await s.scalar(select(Account).where(Account.login == "demo0"))
        ).proxy == raw
        assert await s.scalar(select(func.count()).select_from(InstagramAuthJob)) == 0


async def test_proxy_country_list_excludes_stale_and_mismatched_pool(auth_client):
    batch = await imported(auth_client, 1)
    _, _, proxy_id = await pool(batch)
    async with SessionMaker() as s:
        proxy = await s.get(OnboardingProxy, proxy_id)
        proxy.last_checked_at = datetime.now(UTC) - timedelta(hours=1)
        await s.commit()
    assert (await auth_client.get("/instagram-onboarding/resources")).json()[
        "proxyCountries"
    ] == []
    async with SessionMaker() as s:
        proxy = await s.get(OnboardingProxy, proxy_id)
        proxy.last_checked_at = datetime.now(UTC)
        proxy.status = "GEO_MISMATCH"
        await s.commit()
    assert (await auth_client.get("/instagram-onboarding/resources")).json()[
        "proxyCountries"
    ] == []


def test_geo_policies_are_three_way_not_provider_declared_geo():
    a = NS(
        account_geo_country="US",
        account_geo_region="New York",
        account_geo_city=None,
        geo_policy="COUNTRY_ONLY",
        allowed_countries=[],
    )
    profile = NS(country="DE", region="Berlin", city="Berlin")
    proxy = NS(
        real_country="US",
        real_region="New York",
        real_city="New York",
        declared_country="US",
    )
    assert geo_match(a, profile, proxy) == "DEVICE_GEO_MISMATCH"
    profile.country = "US"
    profile.region = "California"
    assert geo_match(a, profile, proxy) is None
    a.geo_policy = "STRICT"
    assert geo_match(a, profile, proxy) == "DEVICE_GEO_MISMATCH"
    a.geo_policy = "FLEXIBLE"
    a.allowed_countries = []
    assert geo_match(a, profile, proxy) == "FLEXIBLE_COUNTRIES_REQUIRED"
    a.allowed_countries = ["DE"]
    profile.country = "DE"
    proxy.real_country = "DE"
    assert geo_match(a, profile, proxy) is None


def test_geo_profile_rejects_contradictory_timezone_and_gps():
    from app.schemas.instagram_onboarding import GeoProfileInput
    from pydantic import ValidationError

    profile = dict(
        name="US New York",
        country="US",
        timezone="America/New_York",
        locale="en-US",
        gpsLat=40.71,
        gpsLon=-74.0,
    )
    assert GeoProfileInput.model_validate(profile).country == "US"
    with pytest.raises(ValidationError, match="TIMEZONE_COUNTRY_MISMATCH"):
        GeoProfileInput.model_validate({**profile, "timezone": "Europe/Berlin"})
    with pytest.raises(ValidationError, match="GPS_COUNTRY_MISMATCH"):
        GeoProfileInput.model_validate({**profile, "gpsLat": 52.5, "gpsLon": 13.4})


async def imported(client, count=2, country="US"):
    data = "\n".join(f"demo{i}:{PASSWORD}:{SECRET}:{country}" for i in range(count))
    response = await client.post(
        "/instagram-onboarding/imports",
        files={"file": ("accounts.txt", data.encode(), "text/plain")},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def pool(
    batch,
    *,
    country="US",
    capacity=3,
    slots=3,
    sharing="EXCLUSIVE_DEVICE",
    device_count=1,
):
    async with SessionMaker() as s:
        owner = await s.get(AccountImportBatch, uuid.UUID(batch["id"]))
        user_id = owner.user_id
        profile = GeoProfile(
            user_id=user_id,
            name="Test GEO",
            country=country,
            region="New York",
            timezone="America/New_York",
            locale="en-US",
            gps_lat=40.7,
            gps_lon=-74,
        )
        proxy = OnboardingProxy(
            user_id=user_id,
            name="Test proxy",
            host="127.0.0.1",
            port=9000,
            real_ip="203.0.113.5",
            real_country=country,
            real_region="New York",
            status="HEALTHY",
            last_checked_at=datetime.now(UTC),
            sharing_policy=sharing,
        )
        s.add_all([profile, proxy])
        await s.flush()
        devices = []
        for i in range(device_count):
            d = OnboardingDevice(
                user_id=user_id,
                provider_ref="test-device-" + str(i),
                device_name="Test device " + str(i),
                status="ONLINE",
                health_status="HEALTHY",
                geo_profile_id=profile.id,
                account_capacity=capacity,
                last_seen_at=datetime.now(UTC),
            )
            s.add(d)
            await s.flush()
            devices.append(d.id)
            for j in range(slots):
                s.add(
                    AppInstance(
                        user_id=user_id,
                        device_id=d.id,
                        package_name="com.instagram.clone" + str(j),
                        android_user_id=0,
                        clone_index=j,
                    )
                )
        await s.commit()
        return user_id, devices, proxy.id


async def test_import_encrypts_and_never_returns_credentials(auth_client):
    batch = await imported(auth_client)
    assert batch["validAccounts"] == 2 and batch["invalidAccounts"] == 0
    assert PASSWORD not in json.dumps(batch) and SECRET not in json.dumps(batch)
    async with SessionMaker() as s:
        secrets = list(await s.scalars(select(CredentialSecret)))
        assert len(secrets) == 4 and all(
            PASSWORD not in r.ciphertext and SECRET not in r.ciphertext for r in secrets
        )
    for row in batch["accounts"]:
        detail = (
            await auth_client.get("/instagram-onboarding/accounts/" + row["id"])
        ).json()
        assert PASSWORD not in json.dumps(detail) and SECRET not in json.dumps(detail)
        assert detail["passwordConfigured"] and detail["totpConfigured"]


async def test_duplicate_file_reopens_original_batch_without_overwriting_geo(
    auth_client,
):
    original = await imported(auth_client, 3)
    data = "\n".join(f"demo{i}:{PASSWORD}:{SECRET}:DE" for i in range(3))
    response = await auth_client.post(
        "/instagram-onboarding/imports",
        files={"file": ("repeat.txt", data.encode(), "text/plain")},
    )
    assert response.status_code == 201
    result = response.json()
    assert result["id"] == original["id"]
    assert result["importNotice"] == {"code": "ACCOUNTS_ALREADY_IMPORTED", "count": 3}
    assert result["validAccounts"] == 3 and result["invalidAccounts"] == 0
    assert all(a["accountGeoCountry"] == "US" for a in result["accounts"])
    async with SessionMaker() as s:
        assert await s.scalar(select(func.count()).select_from(AccountImportBatch)) == 1
        assert await s.scalar(select(func.count()).select_from(CredentialSecret)) == 6
        assert await s.scalar(select(func.count()).select_from(InstagramAuthJob)) == 0


async def test_mixed_import_duplicate_errors_survive_database_reload(auth_client):
    await imported(auth_client, 1)
    data = f"demo0:{PASSWORD}:{SECRET}:US\nnew_account:{PASSWORD}:{SECRET}:US\nbroken"
    response = await auth_client.post(
        "/instagram-onboarding/imports",
        files={"file": ("mixed.txt", data.encode(), "text/plain")},
    )
    assert response.status_code == 201
    result = response.json()
    assert result["validAccounts"] == 1 and result["invalidAccounts"] == 2
    expected = [
        {"row": 3, "code": "INVALID_FORMAT"},
        {"row": 1, "code": "ACCOUNT_ALREADY_EXISTS"},
    ]
    assert result["errors"] == expected
    reloaded = (
        await auth_client.get("/instagram-onboarding/batches/" + result["id"])
    ).json()
    assert reloaded["errors"] == expected
    async with SessionMaker() as s:
        assert (
            await s.get(AccountImportBatch, uuid.UUID(result["id"]))
        ).errors_json == expected


async def test_old_duplicate_only_batch_recovers_missing_explanations(auth_client):
    original = await imported(auth_client, 3)
    async with SessionMaker() as s:
        owner = await s.get(AccountImportBatch, uuid.UUID(original["id"]))
        old = AccountImportBatch(
            user_id=owner.user_id,
            file_name="old-repeat.txt",
            total_accounts=3,
            valid_accounts=0,
            invalid_accounts=3,
            errors_json=[],
        )
        s.add(old)
        await s.commit()
        batch_id = str(old.id)
    result = (await auth_client.get("/instagram-onboarding/batches/" + batch_id)).json()
    assert result["errors"] == [{"code": "ACCOUNT_ALREADY_EXISTS"}] * 3
    assert not result["accounts"]


async def test_placement_no_cross_country_fallback_and_capacity(auth_client):
    batch = await imported(auth_client, 4)
    user_id, devices, proxy_id = await pool(batch, country="DE", capacity=3)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        results = await place_accounts(s, user_id, accounts)
        await s.commit()
        assert not any(r["assigned"] for r in results)
        assert all(
            a.status == "WAITING_FOR_GEO_RESOURCE" and not a.device_id for a in accounts
        )
        profile = await s.scalar(select(GeoProfile))
        profile.country = "US"
        proxy = await s.get(OnboardingProxy, proxy_id)
        proxy.real_country = "US"
        await s.commit()
        results = await place_accounts(s, user_id, accounts)
        await s.commit()
        assert sum(r["assigned"] for r in results) == 3
        assert len({a.app_instance_id for a in accounts if a.app_instance_id}) == 3
        assert sum(a.device_id is None for a in accounts) == 1


async def test_exclusive_proxy_never_shared_between_devices(auth_client):
    batch = await imported(auth_client, 3)
    user_id, _, _ = await pool(batch, capacity=1, slots=1, device_count=3)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        forecast = await place_accounts(s, user_id, accounts, dry_run=True)
        actual = await place_accounts(s, user_id, accounts)
        await s.commit()
        assert sum(r["assigned"] for r in actual) == 1
        assert sum(r["assigned"] for r in forecast) == 1


async def test_one_free_clone_is_limit_even_with_capacity(auth_client):
    batch = await imported(auth_client, 3)
    user_id, _, _ = await pool(batch, capacity=5, slots=1)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        actual = await place_accounts(s, user_id, accounts)
        await s.commit()
        assert sum(r["assigned"] for r in actual) == 1


async def test_placement_explains_full_compatible_device_and_missing_profile(auth_client):
    batch = await imported(auth_client, 2)
    user_id, devices, _ = await pool(batch, capacity=1, slots=1, device_count=2)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount).order_by(InstagramAccount.username)))
        first = await place_accounts(s, user_id, accounts[:1])
        assert first[0]['assigned']
        other = next(d for d in devices if d != accounts[0].device_id)
        (await s.get(OnboardingDevice, other)).geo_profile_id = None
        await s.commit()
        preview = (await place_accounts(s, user_id, accounts[1:], dry_run=True))[0]
        assert not preview['assigned'] and preview['code'] == 'DEVICE_CAPACITY_REACHED'
        blocked = {b['code']: b for b in preview['blockers']}
        assert set(blocked) == {'DEVICE_CAPACITY_REACHED', 'DEVICE_GEO_PROFILE_REQUIRED'}
        assert blocked['DEVICE_CAPACITY_REACHED']['usedAccounts'] == blocked['DEVICE_CAPACITY_REACHED']['capacity'] == 1
        assert not accounts[1].device_id
        actual = (await place_accounts(s, user_id, accounts[1:]))[0]
        await s.commit()
        assert actual['code'] == accounts[1].placement_error == 'DEVICE_CAPACITY_REACHED'


async def test_prepinned_proxy_does_not_bypass_exclusive_device_lock(auth_client):
    batch = await imported(auth_client, 2)
    user_id, devices, proxy_id = await pool(batch, capacity=1, slots=1, device_count=2)
    async with SessionMaker() as s:
        for did in devices:
            (await s.get(OnboardingDevice, did)).proxy_id = proxy_id
        await s.commit()
        accounts = list(await s.scalars(select(InstagramAccount)))
        actual = await place_accounts(s, user_id, accounts)
        await s.commit()
        assert sum(r["assigned"] for r in actual) == 1


async def test_manual_mode_cannot_silently_auto_assign(auth_client):
    batch = await imported(auth_client)
    user_id, _, _ = await pool(batch)
    async with SessionMaker() as s:
        with pytest.raises(OnboardingError, match="MANUAL_ASSIGNMENT_REQUIRED"):
            await place_accounts(
                s, user_id, list(await s.scalars(select(InstagramAccount))), "MANUAL"
            )


async def test_shared_proxy_alias_respects_existing_exclusive_ip(auth_client):
    batch = await imported(auth_client, 2)
    user_id, devices, proxy_id = await pool(batch, capacity=1, slots=1, device_count=2)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        assert (await place_accounts(s, user_id, accounts[:1]))[0]["assigned"]
        await s.commit()
        occupied = accounts[0].device_id
        exclusive = await s.get(OnboardingProxy, proxy_id)
        alias = OnboardingProxy(
            user_id=user_id,
            name="Shared alias",
            host="127.0.0.2",
            port=9000,
            real_ip=exclusive.real_ip,
            real_country="US",
            real_region="New York",
            status="HEALTHY",
            last_checked_at=datetime.now(UTC),
            sharing_policy="SHARED",
        )
        s.add(alias)
        await s.flush()
        for did in devices:
            if did != occupied:
                (await s.get(OnboardingDevice, did)).proxy_id = alias.id
        await s.commit()
        for preview in (True, False):
            result = (await place_accounts(s, user_id, accounts[1:], dry_run=preview))[
                0
            ]
            assert not result["assigned"] and result["code"] == "NO_COMPATIBLE_PROXY"


@pytest.mark.parametrize("login_performed", [True, False])
async def test_ready_only_after_session_validation_and_lock_release(
    auth_client, monkeypatch, login_performed
):
    batch = await imported(auth_client, 1)
    user_id, devices, _ = await pool(batch)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        await place_accounts(s, user_id, accounts)
        jobs = await service.create_auth_jobs(s, accounts)
        await s.commit()
        jid = jobs[0].id

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    calls = []

    class Phone:
        def __init__(self, *args, **kwargs):
            assert kwargs["package_name"] == "com.instagram.clone0"

        async def login(self, password, secret, step):
            assert password == PASSWORD and secret == SECRET
            calls.append("login")
            await step("WAITING_TOTP")
            return login_performed

        async def validate_session(self, step):
            calls.append("restart_and_validate")
            await step("PROFILE_LOAD_OK")
            await step("FEED_LOAD_OK")
            return {
                "username": "demo0",
                "restarted": True,
                "sessionValid": True,
                "profileLoadOk": True,
                "feedLoadOk": True,
            }

    async def precheck(*args):
        calls.append("precheck")

    monkeypatch.setattr(service.vmos_tiktok, "client", lambda: Client())
    monkeypatch.setattr(service, "InstagramLoginPhone", Phone)
    monkeypatch.setattr(service, "precheck", precheck)
    await service.run_auth(str(jid))
    async with SessionMaker() as s:
        job = await s.get(InstagramAuthJob, jid)
        a = await s.get(InstagramAccount, job.account_id)
        assert a.status == "READY" and a.last_session_check_at
        assert bool(a.last_login_at) == login_performed
        completed = await s.get(AccountImportBatch, a.batch_id)
        assert completed.status == "COMPLETED"
        assert completed.ready_accounts == 1 and completed.finished_at
        assert (
            job.status == "READY"
            and (await s.get(VmosTask, job.phone_lock_id)).status == "success"
        )
    assert calls == ["precheck", "login", "restart_and_validate"]


async def test_failed_precheck_never_enters_password_or_sets_ready(
    auth_client, monkeypatch
):
    batch = await imported(auth_client, 1)
    user_id, _, _ = await pool(batch)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        await place_accounts(s, user_id, accounts)
        jobs = await service.create_auth_jobs(s, accounts)
        await s.commit()
        jid = jobs[0].id

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def no_geo(*args):
        raise OnboardingError("PROXY_GEO_MISMATCH")

    monkeypatch.setattr(service.vmos_tiktok, "client", lambda: Client())
    monkeypatch.setattr(service, "precheck", no_geo)
    await service.run_auth(str(jid))
    async with SessionMaker() as s:
        job = await s.get(InstagramAuthJob, jid)
        a = await s.get(InstagramAccount, job.account_id)
        assert a.status == "WAITING_FOR_GEO_RESOURCE" and a.last_login_at is None
        assert job.last_error_code == "PROXY_GEO_MISMATCH" and job.status != "READY"
        assert all(
            e["step"] not in {"ENTER_PASSWORD", "LOGGING_IN"} for e in job.events
        )


async def test_import_duplicate_and_invalid_rows_have_only_redacted_errors(auth_client):
    batch = await imported(auth_client, 1)
    again = await imported(auth_client, 1)
    assert again["id"] == batch["id"]
    assert again["importNotice"] == {"code": "ACCOUNTS_ALREADY_IMPORTED", "count": 1}
    assert again["errors"] == []
    response = await auth_client.post(
        "/instagram-onboarding/imports",
        files={"file": ("bad.txt", b"user:password:bad-secret:XX", "text/plain")},
    )
    assert response.status_code == 201
    assert "password" not in json.dumps(
        response.json()
    ) and "bad-secret" not in json.dumps(response.json())


async def test_claim_lock_blocks_second_account_on_same_phone(auth_client):
    batch = await imported(auth_client, 2)
    user_id, _, _ = await pool(batch)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        await place_accounts(s, user_id, accounts)
        jobs = await service.create_auth_jobs(s, accounts)
        await s.commit()
        ids = [j.id for j in jobs]
    first = await service.claim_job(ids[0])
    assert first is not None
    assert await service.claim_job(ids[1]) is None
    async with SessionMaker() as s:
        assert (await s.get(InstagramAuthJob, ids[1])).status == "QUEUED"
        assert (
            await s.scalar(
                select(func.count())
                .select_from(VmosTask)
                .where(VmosTask.status == "processing")
            )
            == 1
        )


async def test_resource_ownership_is_enforced(auth_client):
    batch = await imported(auth_client, 1)
    async with SessionMaker() as s:
        other = User(
            email="other-onboarding@example.org", password_hash="not-a-login-hash"
        )
        s.add(other)
        await s.flush()
        p = GeoProfile(
            user_id=other.id,
            name="Private",
            country="US",
            timezone="America/New_York",
            locale="en-US",
            gps_lat=0,
            gps_lon=0,
        )
        s.add(p)
        await s.commit()
        pid = p.id
    user_id, devices, _ = await pool(batch)
    result = await auth_client.patch(
        "/instagram-onboarding/devices/" + str(devices[0]),
        json={"geoProfileId": str(pid)},
    )
    assert result.status_code == 404


def test_migration_matches_metadata_and_downgrades(tmp_path):
    import importlib.util
    from sqlalchemy import create_engine, MetaData, inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.autogenerate import compare_metadata
    from app.db.models import Base

    names = {
        "credential_secrets",
        "geo_profiles",
        "onboarding_proxies",
        "onboarding_devices",
        "app_instances",
        "account_import_batches",
        "instagram_accounts",
        "instagram_auth_jobs",
        "account_device_history",
        "account_proxy_history",
        "account_geo_events",
    }
    old = MetaData()
    future_tables = {"tiktok_platform_incidents", "mail_jobs", "mail_worker_heartbeats", "onboarding_mailboxes", "tiktok_onboarding_accounts", "tiktok_auth_jobs", "tiktok_otp_requests", "tiktok_auth_evidence"}
    for table in Base.metadata.sorted_tables:
        if table.name not in names | future_tables:
            table.to_metadata(old)
    old.tables["accounts"].indexes.difference_update(i for i in list(old.tables["accounts"].indexes) if i.name == 'uq_accounts_vmos_app_instance')
    old.tables["accounts"]._columns.remove(old.tables["accounts"].c.vmos_app_package)
    engine = create_engine("sqlite:///" + str(tmp_path / "migration.sqlite3"))
    old.create_all(engine)
    spec = importlib.util.spec_from_file_location(
        "migration0035", "app/alembic/versions/0035_instagram_onboarding.py"
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    inventory_spec = importlib.util.spec_from_file_location(
        "migration0039", "app/alembic/versions/0039_app_instance_inventory.py"
    )
    inventory_migration = importlib.util.module_from_spec(inventory_spec)
    inventory_spec.loader.exec_module(inventory_migration)
    guards_spec = importlib.util.spec_from_file_location("migration0040", "app/alembic/versions/0040_onboarding_guards.py")
    guards_migration = importlib.util.module_from_spec(guards_spec)
    guards_spec.loader.exec_module(guards_migration)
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
            inventory_migration.upgrade()
            guards_migration.upgrade()
        assert names.issubset(set(inspect(conn).get_table_names()))
        assert "vmos_app_package" in {
            c["name"] for c in inspect(conn).get_columns("accounts")
        }
        differences = compare_metadata(context, Base.metadata)
        assert differences == [], differences
        with Operations.context(context):
            guards_migration.downgrade()
            inventory_migration.downgrade()
            migration.downgrade()
        assert not names.intersection(inspect(conn).get_table_names())
    engine.dispose()


async def test_five_hundred_account_batch_has_bounded_preview_queries(auth_client):
    batch = await imported(auth_client, 500)
    assert batch["validAccounts"] == 500
    user_id, _, _ = await pool(batch, capacity=50, slots=50)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        result = await place_accounts(s, user_id, accounts)
        await s.commit()
        assert sum(r["assigned"] for r in result) == 50
    from sqlalchemy import event
    from app.db.base import engine

    statements = []

    def count(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    try:
        response = await auth_client.get("/instagram-onboarding/batches/" + batch["id"])
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", count)
    assert response.status_code == 200, response.text
    assert len(response.json()["accounts"]) == 500
    assert sum(v["assigned"] for v in response.json()["placementPreview"]) == 50
    assert len(statements) < 35, len(statements)
    assert PASSWORD not in response.text and SECRET not in response.text


async def test_proxy_geo_change_is_persisted_and_blocks_before_phone_commands(
    auth_client, monkeypatch
):
    batch = await imported(auth_client, 1)
    user_id, _, _ = await pool(batch)

    async def device_ok(*args):
        pass

    async def changed(session, proxy):
        proxy.real_country = "DE"

    monkeypatch.setattr(service, "refresh_device", device_ok)
    monkeypatch.setattr(service, "check_proxy", changed)
    async with SessionMaker() as s:
        account = await s.scalar(select(InstagramAccount))
        await place_accounts(s, user_id, [account])
        await s.commit()
        device = await s.get(OnboardingDevice, account.device_id)
        slot = await s.get(AppInstance, account.app_instance_id)
        proxy = await s.get(OnboardingProxy, account.proxy_id)
        with pytest.raises(OnboardingError, match="PROXY_GEO_MISMATCH"):
            await service.precheck(s, account, device, slot, proxy, object())
    async with SessionMaker() as s:
        assert (await s.scalar(select(OnboardingProxy))).real_country == "DE"


@pytest.mark.parametrize(
    "code,first,second",
    [
        ("WRONG_PASSWORD", "NEEDS_ATTENTION", None),
        ("SECURITY_CHALLENGE", "NEEDS_ATTENTION", None),
        ("INVALID_TOTP", "QUEUED", "FAILED"),
    ],
)
async def test_retry_limits_are_applied_to_real_job_state(
    auth_client, monkeypatch, code, first, second
):
    batch = await imported(auth_client, 1)
    user_id, _, _ = await pool(batch)
    async with SessionMaker() as s:
        accounts = list(await s.scalars(select(InstagramAccount)))
        await place_accounts(s, user_id, accounts)
        jobs = await service.create_auth_jobs(s, accounts)
        await s.commit()
        jid = jobs[0].id

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class Phone:
        def __init__(self, *args, **kwargs):
            pass

        async def login(self, *args, **kwargs):
            raise OnboardingError(code)

    async def precheck(*args):
        pass

    monkeypatch.setattr(service.vmos_tiktok, "client", lambda: Client())
    monkeypatch.setattr(service, "InstagramLoginPhone", Phone)
    monkeypatch.setattr(service, "precheck", precheck)
    await service.run_auth(str(jid))
    async with SessionMaker() as s:
        job = await s.get(InstagramAuthJob, jid)
        assert job.status == first and job.attempt == 1
        if second:
            job.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
            await s.commit()
    if second:
        await service.run_auth(str(jid))
        async with SessionMaker() as s:
            job = await s.get(InstagramAuthJob, jid)
            assert job.status == second and job.attempt == 2
