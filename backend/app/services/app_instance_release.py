"""Release a registered TikTok copy only after observing a persistent logout."""
from datetime import UTC, datetime

from sqlalchemy import select

from app.db.models import Account, AccountStatus, Platform, VmosTask
from app.db.onboarding_models import AccountDeviceHistory, AccountProxyHistory
from app.db.tiktok_onboarding_models import TikTokOnboardingAccount, TikTokAuthJob
from app.services import tiktok_inventory, vmos_tasks, vmos_tiktok
from app.services.app_instance_policy import original_instance
from app.services.onboarding_geo import OnboardingError
from app.services.tiktok_auth_phone import TikTokLoginPhone


async def release_after_logout(session, slot, device):
    if slot.platform != "tiktok" or original_instance(slot) or not slot.assigned_account_id:
        raise OnboardingError("APP_INSTANCE_ASSIGNED")
    await tiktok_inventory.lock_device(session, device)
    await session.refresh(slot, with_for_update=True)
    account = await session.get(Account, slot.assigned_account_id)
    if (account is None or account.user_id != device.user_id or account.platform is not Platform.tiktok
            or (account.vmos_pad_code, account.vmos_android_user_id or 0,
                account.vmos_app_package or "com.zhiliaoapp.musically")
            != (device.provider_ref, slot.android_user_id, slot.package_name)):
        raise OnboardingError("APP_INSTANCE_BINDING_AMBIGUOUS")
    if await session.scalar(select(TikTokAuthJob.id).where(TikTokAuthJob.account_id == account.id,
            TikTokAuthJob.status.in_(("QUEUED", "RUNNING", "PENDING"))).limit(1)):
        raise OnboardingError("DEVICE_BUSY")
    binding = (account.vmos_pad_code, account.vmos_android_user_id, account.vmos_app_package)
    previous = slot.status
    slot.status = "RESERVED"
    task = VmosTask(id=vmos_tasks.direct_task_id(), account_id=account.id,
        pad_code=device.provider_ref, operation="live_control", status="processing",
        phase="checking_logged_out", result_json={"purpose": "verify_instance_logout"})
    # Expiry includes both checks and the remote-command drain on timeout.
    from datetime import timedelta
    task.result_json = {**task.result_json, "expires_at": (datetime.now(UTC)+timedelta(minutes=9)).isoformat()}
    await vmos_tasks.reserve_phone(session, task)
    success = False
    try:
        import asyncio
        try:
            async with asyncio.timeout(240), vmos_tiktok.client() as vmos:
                phone = TikTokLoginPhone(vmos, device.provider_ref, account.login,
                    android_user_id=slot.android_user_id, package_name=slot.package_name)
                if await phone.existing_session():
                    raise OnboardingError("APP_INSTANCE_NOT_EMPTY")
                await vmos.phone_command(device.provider_ref,
                    f"am force-stop --user {slot.android_user_id} {slot.package_name}")
                if await phone.existing_session():
                    raise OnboardingError("APP_INSTANCE_NOT_EMPTY")
        except TimeoutError:
            await asyncio.sleep(180)
            raise OnboardingError("APP_INVENTORY_UNAVAILABLE") from None
        await session.refresh(slot, with_for_update=True)
        await session.refresh(account, with_for_update=True)
        if (slot.assigned_account_id != account.id or binding != (
                account.vmos_pad_code, account.vmos_android_user_id, account.vmos_app_package)):
            raise OnboardingError("APP_INSTANCE_BINDING_AMBIGUOUS")
        now = datetime.now(UTC)
        account.status = AccountStatus.paused
        account.vmos_manual_login_verified_at = None
        account.vmos_pad_code = account.vmos_android_user_id = account.vmos_app_package = None
        account.last_check = now
        slot.assigned_account_id = None
        slot.status = "FREE_CLEAN"
        slot.role = "PRODUCTION"
        slot.session_status = "NOT_LOGGED_IN"
        slot.launch_status = "INSTALLED"
        slot.last_seen_at = now
        for row in await session.scalars(select(AccountDeviceHistory).where(
                AccountDeviceHistory.account_id == account.id,
                AccountDeviceHistory.app_instance_id == slot.id, AccountDeviceHistory.unassigned_at.is_(None))):
            row.unassigned_at = now
            row.reason = "MANUAL_LOGOUT"
        for row in await session.scalars(select(AccountProxyHistory).where(
                AccountProxyHistory.account_id == account.id, AccountProxyHistory.ended_at.is_(None))):
            row.ended_at = now
        onboarding = await session.get(TikTokOnboardingAccount, account.id)
        if onboarding:
            onboarding.status, onboarding.auth_status = "DISABLED", "LOGGED_OUT"
            onboarding.device_id = onboarding.app_instance_id = onboarding.proxy_id = onboarding.geo_profile_id = None
            onboarding.last_session_check_at = now
        session.add(VmosTask(id=vmos_tasks.direct_task_id(), account_id=account.id,
            pad_code=device.provider_ref, operation="session_check", status="failed",
            error_code="LOGGED_OUT", error_message="Выход подтверждён на телефоне. Копия свободна.", finished_at=now))
        task.result_json = {**task.result_json, "app_instance_id": str(slot.id),
                            "logout_verified": True, "session_verified": False}
        success = True
    except BaseException:
        # Keep the reservation audit, but never commit half-cleared bindings.
        await session.rollback()
        await session.refresh(slot)
        await session.refresh(task)
        raise
    finally:
        if not success and slot.status == "RESERVED":
            slot.status = previous
        task.status = "success" if success else "failed"
        task.phase = "copy_freed" if success else "logout_unverified"
        task.finished_at = datetime.now(UTC)
        await session.commit()
