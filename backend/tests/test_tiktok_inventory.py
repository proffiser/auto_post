"""Inventory preserves known bindings; unknown clones need adoption and a session check."""
import base64
import gzip
import importlib.util
import re
import uuid
from datetime import UTC, datetime
import hashlib
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, select, text, func
from app.db.base import SessionMaker
from app.db.models import Account, Platform, VmosTask, User
from app.db.onboarding_models import AppInstance, OnboardingDevice, OnboardingProxy, GeoProfile
from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
from app.services import tiktok_inventory as inventory, vmos_tiktok, vmos_tasks
from app.services.onboarding_geo import place_accounts
from app.api.routes import tiktok_onboarding as api

STOCK = "com.zhiliaoapp.musically"
CUSTOM = "com.example.prepared.tiktok"


class Phone:
    def __init__(self, malformed=False):
        self.commands = []
        self.snapshots = {}
        self.malformed = malformed
        self.script_parts = {}
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def phone_command(self, pad, command, **kwargs):
        self.commands.append(command)
        assert not any(s in command for s in ("am start", "am switch-user", "pm clear", "force-stop", "uninstall"))
        if command == "pm list users":
            return "UserInfo{0:Owner:13}\nUserInfo{14:First:13}\nUserInfo{15:Second:13}"
        if command.startswith("printf '%s'"):
            path = re.search(r"/sdcard/nerra-inventory-[a-z0-9]+", command)[0]
            part = command.split("'")[3]
            self.script_parts[path] = self.script_parts.get(path, "") + part
            return ""
        if command.startswith("if base64 -d "):
            path = re.search(r"/sdcard/nerra-inventory-[a-z0-9]+", command)[0]
            script = gzip.decompress(base64.b64decode(self.script_parts[path])).decode()
            assert not any(s in script for s in ("am start", "am switch-user", "pm clear", "force-stop", "uninstall"))
            user = int(re.search(r"pm list packages --user (\d+)", script)[1])
            rows = {
                0: [(STOCK, "42.0", "TikTok"), ("com.hidden.copy", "42.0", "TikTok clone")],
                14: [(CUSTOM, "43.0", "Owned clone")],
                15: [(STOCK, "42.0", "")],
            }[user]
            output = "\n".join(p+"\t"+v+"\t"+base64.b64encode(label.encode()).decode() for p,v,label in rows)
            if self.malformed: output = "incomplete row"
            encoded = base64.b64encode(gzip.compress(output.encode())).decode()
            self.snapshots[path] = encoded
            return str(len(encoded)) + "\n" + encoded[:1800]
        if command.startswith("dd if="):
            path = re.search(r"/sdcard/nerra-inventory-[a-z0-9]+", command)[0]
            start = int(re.search(r"skip=(\d+)", command)[1])
            return self.snapshots[path][start:start+1800]
        if command.startswith("rm -f"): return ""
        raise AssertionError(command)


@pytest.fixture
async def pool(auth_client):
    response = await auth_client.post("/tiktok-onboarding/imports", files={
        "file": ("qa.txt", b"waiting_user:SyntheticPass:waiting@example.test:SyntheticMail:US", "text/plain")
    })
    assert response.status_code == 201, response.text
    async with SessionMaker() as s:
        waiting = await s.scalar(select(TikTokOnboardingAccount))
        owner = waiting.user_id
        geo = GeoProfile(user_id=owner, name="QA", country="US", timezone="America/New_York",
                         locale="en-US", gps_lat=40.7, gps_lon=-74)
        proxy = OnboardingProxy(user_id=owner, name="QA", host="127.0.0.1", port=8080,
            real_ip="203.0.113.10", real_country="US", status="HEALTHY",
            sharing_policy="EXCLUSIVE_DEVICE", last_checked_at=datetime.now(UTC))
        s.add_all([geo, proxy]); await s.flush()
        device = OnboardingDevice(user_id=owner, provider_ref="inventory-pad", device_name="QA phone",
            geo_profile_id=geo.id, proxy_id=proxy.id, status="ONLINE", health_status="HEALTHY",
            account_capacity=5, last_seen_at=datetime.now(UTC))
        s.add(device); await s.flush()
        active = Account(user_id=owner, platform=Platform.tiktok, login="owned_clone",
            password_encrypted="synthetic-encrypted", vmos_pad_code=device.provider_ref,
            vmos_android_user_id=14, vmos_app_package=CUSTOM,
            vmos_manual_login_verified_at=datetime.now(UTC))
        s.add(active); await s.flush()
        slots = [
            AppInstance(user_id=owner, device_id=device.id, platform="tiktok", package_name=STOCK,
                android_user_id=0, clone_index=0, instance_type="ORIGINAL", role="CONTROL", status="DISABLED"),
            AppInstance(user_id=owner, device_id=device.id, platform="tiktok", package_name=CUSTOM,
                android_user_id=14, clone_index=1, role="PRODUCTION", status="ACTIVE",
                assigned_account_id=active.id, session_status="SESSION_VALID"),
            AppInstance(user_id=owner, device_id=device.id, platform="tiktok", package_name="com.qa.spare",
                android_user_id=20, clone_index=2, role="SPARE", status="FREE_CLEAN"),
            AppInstance(user_id=owner, device_id=device.id, platform="instagram", package_name="com.instagram.android",
                android_user_id=10, clone_index=1, status="ACTIVE"),
        ]
        s.add_all(slots); await s.commit()
        return NS(device=device.id, owner=owner, waiting=waiting.id, active=active.id,
                  original=slots[0].id, assigned=slots[1].id, spare=slots[2].id, instagram=slots[3].id)


async def test_inventory_is_idempotent_unmanaged_and_preserves_bindings(auth_client, monkeypatch, pool):
    phone = Phone()
    monkeypatch.setattr(vmos_tiktok, "client", lambda: phone)
    before_proof = None
    async with SessionMaker() as s:
        before_proof = (await s.get(Account, pool.active)).vmos_manual_login_verified_at
    for expected_new in (2, 0):
        response = await auth_client.post("/tiktok-onboarding/devices/"+str(pool.device)+"/inventory")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["found"] == 4 and result["newUnmanaged"] == expected_new
        assert result["missing"] == 1
        assert result["resources"]["devices"][0]["freeClones"] == 0
    async with SessionMaker() as s:
        owned = await s.get(AppInstance, pool.assigned)
        assert owned.assigned_account_id == pool.active and owned.status == "ACTIVE"
        assert owned.role == "PRODUCTION" and owned.app_version == "43.0"
        assert owned.session_status == "SESSION_VALID"
        assert (await s.get(Account, pool.active)).vmos_manual_login_verified_at == before_proof
        assert (await s.get(AppInstance, pool.original)).role == "CONTROL"
        assert (await s.get(AppInstance, pool.instagram)).status == "ACTIVE"
        assert (await s.get(AppInstance, pool.spare)).status == "ERROR"
        rows = list(await s.scalars(select(AppInstance).where(AppInstance.status == "DISCOVERED_UNMANAGED")))
        assert len(rows) == 2 and all(r.role == "SPARE" and r.assigned_account_id is None for r in rows)
        assert all(r.session_status == "UNKNOWN" for r in rows)


async def test_roles_and_original_are_enforced_by_placement_and_api(auth_client, pool):
    async with SessionMaker() as s:
        slots = [
            AppInstance(user_id=pool.owner, device_id=pool.device, platform="tiktok", package_name=STOCK,
                android_user_id=15, clone_index=3, role="PRODUCTION", status="FREE_CLEAN"),
            AppInstance(user_id=pool.owner, device_id=pool.device, platform="tiktok", package_name="com.qa.unmanaged",
                android_user_id=16, clone_index=4, role="PRODUCTION", status="DISCOVERED_UNMANAGED"),
        ]
        s.add_all(slots); await s.flush()
        original = await s.get(AppInstance, pool.original)
        original.role = "PRODUCTION"  # Even a bad legacy row must not bypass protection.
        original.status = "FREE_CLEAN"
        account = await s.get(TikTokOnboardingAccount, pool.waiting)
        result = await place_accounts(s, pool.owner, [account])
        assert result[0]["assigned"] and account.app_instance_id == slots[0].id
        assert original.assigned_account_id is None and slots[1].assigned_account_id is None
        await s.commit()
    rejected = await auth_client.patch("/tiktok-onboarding/app-instances/"+str(pool.original), json={"role":"PRODUCTION"})
    assert rejected.status_code == 409 and rejected.json()["code"] == "ORIGINAL_INSTANCE_RESERVED"
    assigned = await auth_client.patch("/tiktok-onboarding/app-instances/"+str(pool.assigned), json={"role":"SPARE"})
    assert assigned.status_code == 409 and assigned.json()["code"] == "APP_INSTANCE_ASSIGNED"


async def test_discovery_requires_explicit_adoption_then_empty_session_check(auth_client, monkeypatch, pool):
    monkeypatch.setattr(vmos_tiktok, "client", lambda: Phone())
    await auth_client.post("/tiktok-onboarding/devices/"+str(pool.device)+"/inventory")
    async with SessionMaker() as s:
        slot = await s.scalar(select(AppInstance).where(AppInstance.android_user_id==15))
        slot_id = slot.id
    root = "/tiktok-onboarding/app-instances/"+str(slot_id)
    rejected = await auth_client.post(root+"/verify-free")
    assert rejected.status_code == 409
    rejected = await auth_client.patch(root, json={"role":"PRODUCTION"})
    assert rejected.status_code == 409
    adopted = await auth_client.patch(root, json={"role":"PRODUCTION","adopt":True})
    assert adopted.status_code == 200, adopted.text
    async def empty_session():
        # The slot must be unavailable to placement throughout the phone check.
        async with SessionMaker() as s:
            slot = await s.get(AppInstance, slot_id)
            assert slot.status == "RESERVED" and slot.assigned_account_id is None
        return False
    monkeypatch.setattr(api, "TikTokLoginPhone", lambda *a, **kw: NS(existing_session=empty_session))
    checked = await auth_client.post(root+"/verify-free")
    assert checked.status_code == 200, checked.text
    async with SessionMaker() as s:
        slot = await s.get(AppInstance, slot_id)
        assert slot.status == "FREE_CLEAN" and slot.session_status == "NOT_LOGGED_IN"
        waiting = await s.get(TikTokOnboardingAccount, pool.waiting)
        assert (await place_accounts(s, pool.owner, [waiting]))[0]["assigned"]
        assert waiting.app_instance_id == slot.id


async def test_busy_phone_blocks_inventory_and_role_changes(auth_client, monkeypatch, pool):
    async with SessionMaker() as s:
        s.add(VmosTask(id=-999, account_id=pool.active, pad_code="inventory-pad",
                       operation="warmup_direct", status="processing"))
        await s.commit()
    phone = Phone()
    monkeypatch.setattr(vmos_tiktok, "client", lambda: phone)
    for path, method, body in [
        ("/devices/"+str(pool.device)+"/inventory", "post", {}),
        ("/app-instances/"+str(pool.spare), "patch", {"json":{"role":"PRODUCTION"}}),
    ]:
        response = await getattr(auth_client, method)("/tiktok-onboarding"+path, **body)
        assert response.status_code == 422 and response.json()["code"] == "DEVICE_BUSY"
    assert not phone.commands


async def test_incomplete_inventory_does_not_mark_apps_missing(auth_client, monkeypatch, pool):
    monkeypatch.setattr(vmos_tiktok, "client", lambda: Phone(malformed=True))
    response = await auth_client.post("/tiktok-onboarding/devices/"+str(pool.device)+"/inventory")
    assert response.status_code == 422
    async with SessionMaker() as s:
        assert (await s.get(AppInstance, pool.assigned)).status == "ACTIVE"
        assert (await s.get(AppInstance, pool.spare)).status == "FREE_CLEAN"


async def test_open_instance_targets_copy_without_manufacturing_login_proof(auth_client, monkeypatch, pool):
    async with SessionMaker() as s:
        account = await s.get(Account, pool.active)
        account.vmos_manual_login_verified_at = None
        await s.commit()
    opened = AsyncMock()
    seen = []
    def phone(*args, **options):
        seen.append(options)
        return NS(_open_app=opened)
    monkeypatch.setattr(vmos_tiktok, "client", lambda: Phone())
    monkeypatch.setattr(api, "TikTokLoginPhone", phone)
    response = await auth_client.post("/tiktok-onboarding/app-instances/"+str(pool.assigned)+"/open")
    assert response.status_code == 200, response.text
    assert seen == [{"android_user_id":14,"package_name":CUSTOM}]
    opened.assert_awaited_once()
    async with SessionMaker() as s:
        account = await s.get(Account, pool.active)
        assert not await vmos_tasks.has_current_login(s, account)
        assert account.vmos_manual_login_verified_at is None


def test_inventory_migration_preserves_bindings_and_protects_downgrade(tmp_path):
    engine = create_engine("sqlite:///"+str(tmp_path/"inventory.sqlite3"))
    spec = importlib.util.spec_from_file_location("m0039", "app/alembic/versions/0039_app_instance_inventory.py")
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE app_instances (id INTEGER PRIMARY KEY,platform VARCHAR(20),package_name VARCHAR(160),android_user_id INTEGER,status VARCHAR(20),assigned_account_id VARCHAR(36))"))
        c.execute(text("INSERT INTO app_instances VALUES (1,'tiktok','com.zhiliaoapp.musically',0,'FREE',NULL),(2,'tiktok','com.example.clone',14,'ACTIVE','existing-account'),(3,'tiktok','com.example.spare',15,'FREE',NULL),(4,'instagram','com.instagram.android',0,'FREE',NULL)"))
        with Operations.context(MigrationContext.configure(c)): migration.upgrade()
        rows = list(c.execute(text("SELECT id,role,instance_type,status,assigned_account_id FROM app_instances ORDER BY id")).mappings())
        assert rows[0]["role"] == "CONTROL" and rows[0]["instance_type"] == "ORIGINAL"
        assert rows[1]["status"] == "ACTIVE" and rows[1]["assigned_account_id"] == "existing-account"
        assert rows[2]["status"] == "FREE_CLEAN" and rows[3]["status"] == "FREE"
        c.execute(text("UPDATE app_instances SET role='SPARE' WHERE id=3"))
        with Operations.context(MigrationContext.configure(c)): migration.downgrade()
        rows = list(c.execute(text("SELECT status,assigned_account_id FROM app_instances ORDER BY id")).mappings())
        assert rows[0]["status"] == rows[2]["status"] == "DISABLED"
        assert rows[1]["assigned_account_id"] == "existing-account"
        with Operations.context(MigrationContext.configure(c)): migration.upgrade()
    engine.dispose()


async def test_large_inventory_snapshot_is_not_truncated_and_is_cleaned():
    output = "\n".join("com.qa.clone"+str(i)+"\t42\t"+hashlib.sha256(str(i).encode()).hexdigest() for i in range(200))
    encoded = base64.b64encode(gzip.compress(output.encode())).decode()
    assert len(encoded) > 1800
    commands = []
    class Client:
        async def phone_command(self, pad, command, **kwargs):
            commands.append(command)
            if command.startswith("printf '%s'"):
                return ""
            if command.startswith("if base64 -d "):
                return str(len(encoded))+"\n"+encoded[:1800]+"\nVMOS diagnostic footer"
            if command.startswith("dd if="):
                start = int(re.search(r"skip=(\d+)", command)[1])
                return encoded[start:start+1800]+"\nVMOS diagnostic footer"
            if command.startswith("rm -f"): return ""
            raise AssertionError(command)
    assert await inventory._shell_output(Client(), "pad", "pm list packages") == output
    assert commands[-1].startswith("rm -f /sdcard/nerra-inventory-")
    assert sum(c.startswith("dd if=") for c in commands) > 0


async def test_foreign_inventory_and_instance_actions_are_private(auth_client, monkeypatch, pool):
    async with SessionMaker() as s:
        foreign = User(email="foreign-inventory@example.test", password_hash="synthetic")
        s.add(foreign); await s.flush()
        device = OnboardingDevice(user_id=foreign.id, provider_ref="foreign-pad", device_name="Private")
        s.add(device); await s.flush()
        slot = AppInstance(user_id=foreign.id, device_id=device.id, platform="tiktok",
                           package_name=STOCK, android_user_id=14, role="SPARE", status="DISABLED")
        s.add(slot); await s.commit()
        did, sid = str(device.id), str(slot.id)
    phone = Phone()
    monkeypatch.setattr(vmos_tiktok, "client", lambda: phone)
    for path, method, kwargs in [
        ("/devices/"+did+"/inventory", "post", {}),
        ("/app-instances/"+sid, "patch", {"json":{"role":"PRODUCTION","adopt":True}}),
        ("/app-instances/"+sid+"/open", "post", {}),
    ]:
        response = await getattr(auth_client, method)("/tiktok-onboarding"+path, **kwargs)
        assert response.status_code == 404
    assert not phone.commands
