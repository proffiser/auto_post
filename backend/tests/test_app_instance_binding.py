"""Real database uniqueness and cross-platform placement on one Android user."""
import importlib.util
import uuid
from datetime import UTC, datetime
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.db.base import Base, SessionMaker
from app.db.models import Account, User, Platform
from app.db.onboarding_models import GeoProfile, OnboardingProxy, OnboardingDevice, AppInstance
from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
from app.services.onboarding_geo import place_accounts


def test_migration_allows_distinct_apps_but_rejects_same_copy_and_legacy_aliases(tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path/'app-binding.sqlite3'))
    Base.metadata.create_all(engine)
    spec = importlib.util.spec_from_file_location('migration0038', 'app/alembic/versions/0038_app_instance_binding.py')
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with engine.begin() as connection:
        connection.execute(text('DROP INDEX uq_accounts_vmos_app_instance'))
        connection.execute(text('CREATE UNIQUE INDEX uq_accounts_vmos_clone_profile ON accounts(vmos_pad_code,vmos_android_user_id) WHERE vmos_android_user_id>0'))
        with Operations.context(MigrationContext.configure(connection)): migration.upgrade()
    with Session(engine) as session:
        user = User(email='binding-qa@example.org', password_hash='synthetic-only')
        session.add(user); session.flush()
        def account(platform, package, name):
            return Account(user_id=user.id, platform=platform, login=name, password_encrypted='synthetic-encrypted', vmos_pad_code='qa-pad', vmos_android_user_id=10, vmos_app_package=package)
        session.add_all([account(Platform.instagram, 'com.instagram.android', 'ig_qa'), account(Platform.tiktok, 'com.zhiliaoapp.musically', 'tt_qa')])
        session.flush()
        for package in ('com.zhiliaoapp.musically', None, ''):
            with pytest.raises(IntegrityError):
                with session.begin_nested():
                    session.add(account(Platform.tiktok, package, 'duplicate')); session.flush()
        session.add(account(Platform.tiktok, 'com.example.prepared.tiktok', 'tt_other_copy'))
        session.commit()
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            with pytest.raises(RuntimeError, match='Separate app bindings'): migration.downgrade()
        assert connection.scalar(text("SELECT count(*) FROM sqlite_master WHERE type='index' AND name='uq_accounts_vmos_app_instance'")) == 1
        connection.execute(text('DELETE FROM accounts'))
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade(); migration.upgrade()
    engine.dispose()


async def test_tiktok_placement_uses_own_app_beside_instagram_in_same_profile(auth_client):
    response = await auth_client.post('/tiktok-onboarding/imports', files={'file':('qa.txt', b'tt_copy_01:SyntheticAccountPassword:copy_test@example.org:SyntheticMailPassword:UA','text/plain')})
    assert response.status_code == 201
    async with SessionMaker() as session:
        tt = await session.scalar(select(TikTokOnboardingAccount))
        ig = Account(user_id=tt.user_id, platform=Platform.instagram, login='ig_copy_qa', password_encrypted='synthetic-encrypted', vmos_pad_code='qa-pad', vmos_android_user_id=10, vmos_app_package='com.instagram.android')
        geo = GeoProfile(user_id=tt.user_id, name='UA QA', country='UA', timezone='Europe/Kyiv', locale='uk-UA', gps_lat=50.45, gps_lon=30.52)
        proxy = OnboardingProxy(user_id=tt.user_id, name='QA proxy', host='127.0.0.1', port=8080, real_ip='203.0.113.12', real_country='UA', status='HEALTHY', sharing_policy='EXCLUSIVE_DEVICE', last_checked_at=datetime.now(UTC))
        session.add_all([ig,geo,proxy]); await session.flush()
        device = OnboardingDevice(user_id=tt.user_id, provider='VMOS', provider_ref='qa-pad', device_name='QA shared profile', status='ONLINE', health_status='HEALTHY', last_seen_at=datetime.now(UTC), account_capacity=4, geo_profile_id=geo.id, proxy_id=proxy.id)
        session.add(device); await session.flush()
        ig_slot = AppInstance(user_id=tt.user_id, device_id=device.id, platform='instagram', package_name='com.instagram.android', android_user_id=10, clone_index=1, status='ACTIVE', assigned_account_id=ig.id)
        tt_slot = AppInstance(user_id=tt.user_id, device_id=device.id, platform='tiktok', package_name='com.zhiliaoapp.musically', android_user_id=10, clone_index=2, status='FREE')
        session.add_all([ig_slot,tt_slot]); await session.flush()
        result = await place_accounts(session, tt.user_id, [tt])
        assert result[0]['assigned'] and tt.app_instance_id == tt_slot.id
        canonical = await session.get(Account,tt.id)
        assert canonical.vmos_android_user_id == ig.vmos_android_user_id == 10
        assert canonical.vmos_app_package == 'com.zhiliaoapp.musically'
        assert ig.vmos_app_package == 'com.instagram.android' and ig_slot.assigned_account_id == ig.id and ig_slot.status == 'ACTIVE'
        await session.commit()
