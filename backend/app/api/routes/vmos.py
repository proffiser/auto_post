"""VMOS actions routed to the selected account's platform and phone copy."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import re
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import CurrentUser, SessionDep
from app.core.crypto import decrypt
from app.core.errors import ApiError, Conflict, Invalid, NotFound
from app.db.models import (Account, AccountMailbox, AccountStatus, Platform, PublishVia, VmosTask, Post, PostStatus,
                           WarmupAction, WarmupKind, MediaAsset,
                           StudioAssetStatus, StudioAssetType)
from app.services import vmos_tiktok, vmos_tasks
from app.services.vmos_profile_phone import (ProfilePhone, TikTokAccountMismatch,
                                             TikTokUsernameUnavailable,
                                             TikTokUsernameCooldown, _username_candidates)
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_phone_instagram import InstagramPhone, InstagramAccountMissing, InstagramSecurityChallenge
from app.services.vmos_android_profiles import open_profile, account_app_options
from app.services.vmos_cloud import VMOSCloudError, VMOSScreenUnavailable
from app.services.vmos_email_login import LoginNeedsOwner, login_with_email
from app.services.vmos_avatar_transfer import mint_avatar_token
from app.services.vmos_avatar_media import AvatarError, prepare_avatar
from app.services.storage import storage
from app.schemas.common import CamelModel
from app.core.config import settings
from app.db.base import SessionMaker

router = APIRouter(prefix="/accounts/{account_id}/vmos", tags=["vmos"])

LIVE_CONTROL_TTL = timedelta(seconds=45)


def _public_task_id(task_id: int) -> int | str:
    """Preserve existing 64-bit task IDs when JSON is parsed in a browser."""
    return task_id if abs(task_id) <= 2**53 - 1 else str(task_id)


class ProfileInput(BaseModel):
    bio: str | None = Field(default=None, max_length=150)
    nickname: str | None = Field(default=None, max_length=64)
    username: str | None = Field(default=None, max_length=30)
    avatar_asset_id: UUID | None = None


class ProfileReconcileInput(BaseModel):
    task_id: int
    field: Literal["username", "nickname"] = "username"


class WarmupInput(BaseModel):
    video_count: int = Field(default=30, ge=1, le=60)


class DeviceFileInput(CamelModel):
    asset_id: UUID


async def _account(session: SessionDep, user: CurrentUser, account_id: UUID,
                   *, action: bool = True) -> Account:
    account = await session.scalar(select(Account).where(
        Account.id == account_id, Account.user_id == user.id,
    ))
    if account is None:
        raise NotFound("Аккаунт не найден")
    if account.platform not in {Platform.tiktok, Platform.instagram} or not account.vmos_pad_code:
        raise Invalid("Сначала привяжите телефон VMOS к аккаунту", "VMOS_DEVICE_REQUIRED")
    if action and account.status in {AccountStatus.paused, AccountStatus.banned, AccountStatus.shadow_banned}:
        raise Invalid("Аккаунт сейчас недоступен для действий", "ACCOUNT_UNAVAILABLE")
    return account


def _require_tiktok(account: Account) -> None:
    if account.platform is not Platform.tiktok:
        raise Invalid("Этот сценарий доступен только для TikTok", "TIKTOK_ONLY_ACTION")


async def _stream_account(session: SessionDep, user: CurrentUser,
                          account_id: UUID) -> Account:
    account = await session.scalar(select(Account).where(
        Account.id == account_id, Account.user_id == user.id,
    ))
    if account is None:
        raise NotFound("Аккаунт не найден")
    if not account.vmos_pad_code:
        raise Invalid("К аккаунту не привязан телефон VMOS", "VMOS_DEVICE_REQUIRED")
    return account


@router.post("/live/session")
async def live_session(account_id: UUID, user: CurrentUser, session: SessionDep,
                       response: Response) -> dict:
    """Issue a phone-scoped SDK token; never expose the VMOS API keys."""
    account = await _stream_account(session, user, account_id)
    if not settings.vmos_sdk_base_url.startswith("https://"):
        raise ApiError("Адрес VMOS SDK должен использовать HTTPS", "VMOS_SDK_CONFIG", 503)
    try:
        async with vmos_tiktok.client() as vmos:
            token = await vmos.sdk_token(account.vmos_pad_code)
    except (VMOSCloudError, ValueError) as exc:
        raise ApiError("Не удалось подключить экран VMOS", "VMOS_STREAM_UNAVAILABLE", 503) from exc
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return {
        "token": token,
        "baseUrl": settings.vmos_sdk_base_url,
        "padCode": account.vmos_pad_code,
        "viewerId": str(uuid4()),
        "username": account.login,
    }


@router.get("/preview")
async def device_preview(account_id: UUID, user: CurrentUser,
                         session: SessionDep) -> Response:
    """One authenticated screenshot; no signed VMOS URL reaches the browser."""
    account = await _stream_account(session, user, account_id)
    try:
        async with vmos_tiktok.client() as vmos:
            image = await vmos.screenshot(account.vmos_pad_code)
    except (VMOSCloudError, ValueError) as exc:
        raise ApiError("Не удалось получить снимок телефона", "VMOS_PREVIEW_UNAVAILABLE", 503) from exc
    return Response(content=image, media_type="image/jpeg", headers={
        "Cache-Control": "no-store, private",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })


async def _restart_device_task(task_id: int) -> None:
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is None or task.status != "processing":
            return
        pad_code = task.pad_code
    failure = None
    try:
        async with vmos_tiktok.client() as vmos:
            await vmos.restart_device(pad_code)
    except Exception:  # VMOS/network failures must release the reserved phone.
        failure = "VMOS не подтвердил перезагрузку телефона. Проверьте его состояние."
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is not None and task.status == "processing":
            task.status = "failed" if failure else "success"
            task.phase = "failed" if failure else "restarted"
            task.error_code = "VMOS_RESTART_FAILED" if failure else None
            task.error_message = failure
            task.finished_at = datetime.now(UTC)
            await session.commit()


@router.post("/device/restart", status_code=202)
async def restart_device(account_id: UUID, user: CurrentUser,
                         session: SessionDep, background: BackgroundTasks) -> dict:
    account = await _stream_account(session, user, account_id)
    task = VmosTask(
        id=vmos_tasks.direct_task_id(), account_id=account.id,
        pad_code=account.vmos_pad_code, operation="device_restart",
        status="processing", phase="restarting",
    )
    try:
        await vmos_tasks.reserve_phone(session, task)
    except VMOSCloudError:
        raise Conflict("Телефон занят другой задачей", "VMOS_DEVICE_BUSY") from None
    background.add_task(_restart_device_task, task.id)
    return {"task_id": _public_task_id(task.id), "status": task.status}


async def _transfer_device_file(task_id: int, asset_id: UUID) -> None:
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        asset = await session.get(MediaAsset, asset_id)
        if task is None or task.status != "processing":
            return
        pad_code = task.pad_code
    failure = None
    try:
        path = storage.path(asset.source_path) if asset is not None else None
        if path is None or not path.is_file():
            raise FileNotFoundError
        async with vmos_tiktok.client() as vmos:
            ids = await vmos.push_video(pad_code, path)
            await vmos.wait_operation(ids, file=True, timeout=900)
    except Exception:  # Never expose filesystem paths or provider traces in the UI.
        failure = "VMOS не подтвердил передачу файла. Проверьте галерею телефона."
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is not None and task.status == "processing":
            task.status = "failed" if failure else "success"
            task.phase = "failed" if failure else "transferred"
            task.error_code = "VMOS_FILE_TRANSFER_FAILED" if failure else None
            task.error_message = failure
            task.finished_at = datetime.now(UTC)
            await session.commit()


@router.post("/device/files", status_code=202)
async def transfer_device_file(account_id: UUID, payload: DeviceFileInput,
                               user: CurrentUser, session: SessionDep,
                               background: BackgroundTasks) -> dict:
    account = await _stream_account(session, user, account_id)
    asset = await session.scalar(select(MediaAsset).where(
        MediaAsset.id == payload.asset_id,
        MediaAsset.user_id == user.id,
        MediaAsset.type.in_((StudioAssetType.video, StudioAssetType.image)),
        MediaAsset.status == StudioAssetStatus.ready,
    ))
    if asset is None or not storage.exists(asset.source_path):
        raise NotFound("Файл не найден в медиатеке")
    if asset.size_bytes > 500 * 1024 * 1024:
        raise Invalid("Для передачи на телефон выберите файл до 500 МБ", "DEVICE_FILE_TOO_LARGE")
    task = VmosTask(
        id=vmos_tasks.direct_task_id(), account_id=account.id,
        pad_code=account.vmos_pad_code, operation="device_file",
        status="processing", phase="transferring",
    )
    try:
        await vmos_tasks.reserve_phone(session, task)
    except VMOSCloudError:
        raise Conflict("Телефон занят другой задачей", "VMOS_DEVICE_BUSY") from None
    background.add_task(_transfer_device_file, task.id, asset.id)
    return {"task_id": _public_task_id(task.id), "status": task.status}


@router.get("/live/status")
async def live_status(account_id: UUID, user: CurrentUser,
                      session: SessionDep) -> dict:
    from app.services.vmos_availability import estimate_availability, upcoming_phone_publication
    account = await _stream_account(session, user, account_id)
    if await vmos_tasks.expire_live_controls(session, account.vmos_pad_code):
        await session.commit()
    active = await session.scalar(select(VmosTask).where(
        VmosTask.pad_code == account.vmos_pad_code,
        VmosTask.status.not_in(vmos_tasks.TERMINAL),
    ).limit(1))
    upcoming = None
    if active is None:
        upcoming = await upcoming_phone_publication(session, account.vmos_pad_code)
    estimate = await estimate_availability(session, account.vmos_pad_code, active,
                                           scheduled_publication=upcoming)
    if upcoming is not None:
        return {"busy": True, "reason": "Телефон готовится к ближайшей публикации",
                "operation": "publish_direct", "phase": "scheduled", **estimate}
    return {"busy": active is not None,
            "reason": ("Ручное управление уже открыто" if active.operation == "live_control"
                       else "На телефоне выполняется задача") if active else None,
            "operation": active.operation if active else None,
            "phase": active.phase if active else None, **estimate}


@router.post("/live/control")
async def start_live_control(account_id: UUID, user: CurrentUser,
                             session: SessionDep) -> dict:
    account = await _stream_account(session, user, account_id)
    task = VmosTask(
        id=vmos_tasks.direct_task_id(), account_id=account.id,
        pad_code=account.vmos_pad_code, operation="live_control",
        status="processing", phase="browser",
        result_json={"expires_at": (datetime.now(UTC) + LIVE_CONTROL_TTL).isoformat()},
    )
    try:
        await vmos_tasks.reserve_phone(session, task)
    except VMOSCloudError:
        raise Conflict("Телефон занят другой задачей", "VMOS_DEVICE_BUSY") from None
    return {"leaseId": _public_task_id(task.id)}


@router.post("/live/control/{lease_id}/heartbeat")
async def heartbeat_live_control(account_id: UUID, lease_id: int,
                                 user: CurrentUser, session: SessionDep) -> dict:
    account = await _stream_account(session, user, account_id)
    task = await session.scalar(select(VmosTask).where(
        VmosTask.id == lease_id, VmosTask.account_id == account.id,
        VmosTask.pad_code == account.vmos_pad_code,
        VmosTask.operation == "live_control", VmosTask.status == "processing",
    ))
    if task is None:
        raise Conflict("Управление телефоном завершено", "VMOS_CONTROL_EXPIRED")
    expires_at = (task.result_json or {}).get("expires_at", "")
    try:
        expiry = datetime.fromisoformat(expires_at)
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        expired = expiry <= datetime.now(UTC)
    except (ValueError, TypeError):
        expired = True
    if expired:
        task.status = "cancelled"
        task.finished_at = datetime.now(UTC)
        await session.commit()
        raise Conflict("Управление телефоном завершено", "VMOS_CONTROL_EXPIRED")
    task.result_json = {**(task.result_json or {}), "expires_at": (datetime.now(UTC) + LIVE_CONTROL_TTL).isoformat()}
    await session.commit()
    return {"active": True}


@router.post("/live/control/{lease_id}/release")
async def release_live_control(account_id: UUID, lease_id: int,
                               user: CurrentUser, session: SessionDep) -> dict:
    account = await _stream_account(session, user, account_id)
    task = await session.scalar(select(VmosTask).where(
        VmosTask.id == lease_id, VmosTask.account_id == account.id,
        VmosTask.pad_code == account.vmos_pad_code,
        VmosTask.operation == "live_control",
    ))
    if task is None:
        raise NotFound("Сеанс управления не найден")
    if task.status == "processing":
        task.status = "success"
        task.finished_at = datetime.now(UTC)
        await session.commit()
    return {"released": True}


async def _ensure_phone_idle(session: SessionDep, pad_code: str) -> None:
    pending = await session.scalar(select(VmosTask.id).where(
        VmosTask.pad_code == pad_code,
        VmosTask.status.not_in(vmos_tasks.TERMINAL),
    ).limit(1))
    if pending is not None:
        raise Conflict("На телефоне уже выполняется задача VMOS", "VMOS_DEVICE_BUSY")


async def _require_login_flow(session: SessionDep, account: Account,
                              *, allow_manual: bool = False) -> None:
    if allow_manual and await vmos_tasks.has_current_login(session, account):
        return
    completed = await session.scalar(select(VmosTask.id).where(
        VmosTask.account_id == account.id,
        VmosTask.pad_code == account.vmos_pad_code,
        VmosTask.operation.in_(vmos_tasks.LOGIN_PROOF),
        VmosTask.status == "success",
    ).limit(1))
    if completed is None or not await vmos_tasks.has_current_login(session, account):
        raise Invalid("Сначала выполните вход на телефоне VMOS", "VMOS_LOGIN_REQUIRED")


@router.post("/manual-login-confirmed")
async def confirm_manual_login(account_id: UUID, user: CurrentUser,
                               session: SessionDep) -> dict:
    """Record the user's confirmation of a manual login on the bound phone.

    This is distinct from a successful VMOS automation flow and does not unlock
    automation actions that depend on the provider flow.
    """
    account = await _account(session, user, account_id)
    await _ensure_phone_idle(session, account.vmos_pad_code)
    from app.db.onboarding_models import InstagramAccount
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    if await session.get(InstagramAccount,account.id) or await session.get(TikTokOnboardingAccount,account.id):
        raise Conflict("Используйте Continue Automation для проверки сессии и GEO", "ONBOARDING_SESSION_VALIDATION_REQUIRED")
    account.vmos_manual_login_verified_at = datetime.now(UTC)
    await session.commit()
    return {"confirmed": True}


@router.post("/open")
async def open_account_on_phone(account_id: UUID, background: BackgroundTasks,
                                user: CurrentUser, session: SessionDep,
                                hold_for_view: bool = False, request_id: UUID | None = None) -> dict:
    """Open the matching TikTok installation and remember its Android profile."""
    account = await _account(session, user, account_id, action=False)
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    from app.db.onboarding_models import InstagramAccount, AppInstance, OnboardingDevice
    managed = await session.get(TikTokOnboardingAccount if account.platform is Platform.tiktok
                                else InstagramAccount, account.id)
    if managed is not None:
        slot = await session.get(AppInstance, managed.app_instance_id) if managed.app_instance_id else None
        device = await session.get(OnboardingDevice, managed.device_id) if managed.device_id else None
        if (slot is None or device is None or slot.user_id != user.id or device.user_id != user.id
                or slot.assigned_account_id != account.id or slot.device_id != device.id
                or slot.platform != account.platform.value or device.provider_ref != account.vmos_pad_code
                or account.vmos_android_user_id is None or slot.android_user_id != account.vmos_android_user_id
                or (account.vmos_app_package or ("com.zhiliaoapp.musically" if account.platform is Platform.tiktok
                                                else "com.instagram.android")) != slot.package_name):
            raise Conflict("У аккаунта нет подтверждённой привязки к копии на телефоне", "BINDING_CHANGED")
    if hold_for_view and request_id is None:
        raise Invalid("Не указан запрос открытия аккаунта", "OPEN_REQUEST_REQUIRED")
    if await vmos_tasks.expire_live_controls(session, account.vmos_pad_code):
        await session.commit()
    if hold_for_view:
        previous = await session.scalar(select(VmosTask).where(
            VmosTask.account_id == account.id, VmosTask.pad_code == account.vmos_pad_code,
            VmosTask.operation == "open_profile",
            VmosTask.result_json["view_request_id"].as_string() == str(request_id),
        ).order_by(VmosTask.created_at.desc()).limit(1))
        if previous is not None:
            return {"task_id": _public_task_id(previous.id), "status": previous.status}
        from app.services.vmos_availability import upcoming_phone_publication
        due = await upcoming_phone_publication(session, account.vmos_pad_code)
        if due is not None:
            raise Conflict("Телефон готовится к публикации. Откроем аккаунт после её завершения", "VMOS_DEVICE_BUSY")
    await _ensure_phone_idle(session, account.vmos_pad_code)
    task = VmosTask(id=vmos_tasks.direct_task_id(), account_id=account.id,
                    pad_code=account.vmos_pad_code, operation="open_profile",
                    status="processing", phase="opening",
                    result_json={"strict_binding": managed is not None,
                                 "hold_for_view": hold_for_view,
                                 "view_request_id": str(request_id) if request_id else None})
    try:
        await vmos_tasks.reserve_phone(session, task)
    except VMOSCloudError:
        raise Conflict("На телефоне уже выполняется задача VMOS", "VMOS_DEVICE_BUSY") from None
    background.add_task(vmos_tasks.run_open_profile, task.id)
    return {"task_id": _public_task_id(task.id), "status": "processing"}


@router.post("/login")
async def login(account_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    account = await _account(session, user, account_id)
    _require_tiktok(account)
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    if await session.get(TikTokOnboardingAccount, account.id):
        raise Conflict("Используйте TikTok Onboarding", "ONBOARDING_MANAGED_ACCOUNT")
    if account.vmos_android_user_id not in (None, 0) or account.vmos_app_package not in (
        None, "com.zhiliaoapp.musically", "com.ss.android.ugc.trill"
    ):
        raise Invalid("Для этого аккаунта откройте TikTok на телефоне и выполните вход там.",
                      "VMOS_CLONE_LOGIN_MANUAL")
    await _ensure_phone_idle(session, account.vmos_pad_code)
    if account.proxy:
        other_proxies = list(await session.scalars(select(Account.proxy).where(
            Account.vmos_pad_code == account.vmos_pad_code,
            Account.id != account.id,
            Account.publish_via == PublishVia.vmos,
            Account.proxy.is_not(None),
        )))
        if any(proxy != account.proxy for proxy in other_proxies):
            raise Conflict("На этом телефоне уже используется другой прокси", "VMOS_PROXY_MISMATCH")
    reservation = VmosTask(id=vmos_tasks.direct_task_id(), account_id=account.id,
                           pad_code=account.vmos_pad_code, operation="login_prepare",
                           status="processing")
    try:
        await vmos_tasks.reserve_phone(session, reservation)
    except VMOSCloudError:
        raise Conflict("На телефоне уже выполняется задача VMOS", "VMOS_DEVICE_BUSY") from None
    try:
        async with vmos_tiktok.client() as vmos:
            if account.proxy:
                proxy_tasks = await vmos.set_proxy(account.vmos_pad_code, account.proxy)
                await vmos.wait_operation(proxy_tasks)
            flow = await vmos_tiktok.login(
                vmos, account.vmos_pad_code,
                username=account.login,
                password=decrypt(account.password_encrypted),
                totp_secret=decrypt(account.totp_secret_encrypted)
                if account.totp_secret_encrypted else None,
            )
    except (VMOSCloudError, ValueError) as exc:
        reservation.status = "failed"
        reservation.finished_at = datetime.now(UTC)
        await session.commit()
        raise ApiError(str(exc), "VMOS_LOGIN_ERROR", 502) from None
    reservation.status = "success"
    reservation.finished_at = datetime.now(UTC)
    await session.flush()
    session.add(VmosTask(id=flow.task_id, account_id=account.id,
                         pad_code=account.vmos_pad_code, operation="login",
                         status="pending"))
    await session.commit()
    return {"task_id": _public_task_id(flow.task_id), "status": "pending"}


async def _run_email_login(task_id: int) -> None:
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        account = await session.get(Account, task.account_id) if task else None
        mailbox = await session.get(AccountMailbox, task.account_id) if task else None
        if not task or not account or not mailbox:
            if task:
                task.status = "failed"
                task.error_code = "MAILBOX_MISSING"
                task.error_message = "Аккаунт или подключённая почта недоступны."
                task.finished_at = datetime.now(UTC)
                await session.commit()
            return
        pad_code, handle, recipient, proxy = (
            task.pad_code, account.login, mailbox.recipient_email, account.proxy)

    async def phase(value: str) -> None:
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            if task is None or task.status != "processing":
                raise LoginNeedsOwner("Попытка входа больше не активна.")
            task.phase = value
            await session.commit()

    status, error_code, error_message = "success", None, None
    try:
        async with vmos_tiktok.client() as vmos:
            if proxy:
                await vmos.wait_operation(await vmos.set_proxy(pad_code, proxy))
            await login_with_email(vmos, pad_code, handle, recipient,
                                   SessionMaker, account.id, phase)
    except LoginNeedsOwner as exc:
        status, error_code, error_message = "failed", "OWNER_ACTION_REQUIRED", str(exc)
    except ApiError as exc:
        status, error_code, error_message = "failed", exc.code, exc.detail
    except Exception:
        status, error_code = "failed", "EMAIL_LOGIN_FAILED"
        error_message = "Вход не завершён. Проверьте экран телефона и повторите попытку."
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is not None and task.status == "processing":
            task.status = status
            task.phase = "verified" if status == "success" else None
            task.error_code = error_code
            task.error_message = error_message
            task.finished_at = datetime.now(UTC)
            await session.commit()


@router.post("/login-email")
async def start_email_login(account_id: UUID, background: BackgroundTasks,
                            user: CurrentUser, session: SessionDep) -> dict:
    account = await _account(session, user, account_id)
    _require_tiktok(account)
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    if await session.get(TikTokOnboardingAccount, account.id):
        raise Conflict("Используйте TikTok Onboarding", "ONBOARDING_MANAGED_ACCOUNT")
    if account.vmos_android_user_id not in (None, 0) or account.vmos_app_package not in (
        None, "com.zhiliaoapp.musically", "com.ss.android.ugc.trill"
    ):
        raise Invalid("Для этого аккаунта откройте TikTok на телефоне и выполните вход там.",
                      "VMOS_CLONE_LOGIN_MANUAL")
    if not re.fullmatch(r"[A-Za-z0-9._]{2,24}", account.login):
        raise Invalid("Укажите @username TikTok отдельно от почтового адреса.",
                      "VMOS_HANDLE_REQUIRED")
    mailbox = await session.get(AccountMailbox, account.id)
    if mailbox is None or mailbox.user_id != user.id:
        raise Invalid("Сначала подключите почту для кодов TikTok.", "MAILBOX_REQUIRED")
    if account.proxy:
        other_proxies = list(await session.scalars(select(Account.proxy).where(
            Account.vmos_pad_code == account.vmos_pad_code,
            Account.id != account.id,
            Account.publish_via == PublishVia.vmos,
            Account.proxy.is_not(None),
        )))
        if any(proxy != account.proxy for proxy in other_proxies):
            raise Conflict("На этом телефоне уже используется другой прокси",
                           "VMOS_PROXY_MISMATCH")
    await _ensure_phone_idle(session, account.vmos_pad_code)
    task = VmosTask(id=vmos_tasks.direct_task_id(), account_id=account.id,
                    pad_code=account.vmos_pad_code, operation="login_email",
                    status="processing", phase="starting")
    try:
        await vmos_tasks.reserve_phone(session, task)
    except VMOSCloudError:
        raise Conflict("На телефоне уже выполняется другая задача", "VMOS_DEVICE_BUSY") from None
    background.add_task(_run_email_login, task.id)
    return {"task_id": _public_task_id(task.id), "status": "processing"}


@router.get("/login-task")
async def latest_login_task(account_id: UUID, user: CurrentUser,
                            session: SessionDep) -> dict | None:
    account = await _account(session, user, account_id, action=False)
    task = await session.scalar(select(VmosTask).where(
        VmosTask.account_id == account.id,
        VmosTask.pad_code == account.vmos_pad_code,
        VmosTask.operation.in_(("login", "login_email", "login_prepare")),
    ).order_by(VmosTask.created_at.desc()).limit(1))
    if task is None:
        return None
    return {"task_id": _public_task_id(task.id), "status": task.status, "operation": task.operation,
            "phase": task.phase, "error_code": task.error_code,
            "error_message": task.error_message}


def _profile_failure(exc: Exception, username: str | None,
                     phase: str | None = None) -> tuple[str, str]:
    detail = str(exc).casefold()
    if isinstance(exc, AvatarError):
        return exc.code, str(exc)
    if isinstance(exc, VMOSScreenUnavailable) or isinstance(exc, VMOSCloudError) and (
        "gs.sock not connected" in detail or "телефон vmos не ответил вовремя" in detail
        or any(code in detail for code in ("http 429", "http 500", "http 502",
                                          "http 503", "http 504", "http 524"))
        or "не удалось связаться с vmos" in detail
        or "не удалось получить экран телефона" in detail
    ):
        return "VMOS_DEVICE_UNAVAILABLE", "Сервис VMOS не ответил на команду. Изменение профиля остановлено. Уже подтверждённые поля сохранены; остальные нужно проверить перед повтором."
    if isinstance(exc, TikTokAccountMismatch):
        return "ACCOUNT_MISMATCH", "На телефоне открыт другой аккаунт TikTok."
    if isinstance(exc, TikTokUsernameCooldown):
        return "USERNAME_COOLDOWN", "TikTok пока запрещает менять логин этого аккаунта. Дата следующей смены указана на телефоне."
    if isinstance(exc, TikTokUsernameUnavailable):
        if exc.selection_exhausted:
            return "USERNAME_UNAVAILABLE", "TikTok отклонил проверенные варианты логина. Укажите другой логин."
        return "USERNAME_UNAVAILABLE", "TikTok не принимает этот логин. Выберите другой."
    if username and any(term in detail for term in (
        "уже занят", "already taken", "not available", "indisponible", "déjà utilisé",
    )):
        return "USERNAME_TAKEN", "Этот логин занят в TikTok. Выберите другой."
    if "откройте профиль" in detail or "не показал вкладку" in detail:
        return "PROFILE_NOT_RECOGNIZED", "Не удалось распознать профиль TikTok на телефоне."
    if phase == "saving_username":
        if "не показал кнопку сохранения" in detail:
            return "PROFILE_SAVE_NOT_FOUND", "TikTok не показал кнопку «Сохранить» для логина. Логин не подтверждён."
        if "не активировал кнопку сохранения" in detail:
            return "PROFILE_SAVE_DISABLED", "TikTok не активировал кнопку «Сохранить» для логина. Проверьте ограничение на смену логина."
        return "PROFILE_USERNAME_UNCONFIRMED", "Не удалось подтвердить смену логина на телефоне. Проверьте результат в TikTok."
    if phase in {"saving_nickname", "saving_bio", "saving_avatar", "transferring_avatar"}:
        label = {"saving_nickname": "имени", "saving_bio": "описания",
                 "saving_avatar": "аватара", "transferring_avatar": "аватара"}[phase]
        return "PROFILE_FIELD_UNCONFIRMED", f"Не удалось подтвердить изменение {label} на телефоне."
    if phase == "opening_editor":
        return "PROFILE_EDITOR_NOT_RECOGNIZED", "Nerra не смогла распознать редактор выбранного профиля. Изменение полей ещё не началось."
    if phase == "verifying_profile":
        return "PROFILE_PRECHECK_FAILED", "Nerra не смогла подтвердить выбранный аккаунт на телефоне. Изменение полей ещё не началось."
    return "VMOS_PROFILE_ERROR", "TikTok не подтвердил изменение профиля. Проверьте телефон."


async def _profile_phase(task_id: int, phase: str) -> None:
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is None or task.status != "processing":
            raise ValueError("Profile task is no longer active")
        task.phase = phase
        task.result_json = {**(task.result_json or {}), "progress_at": datetime.now(UTC).isoformat()}
        await session.commit()


async def _profile_applied(task_id: int, field: str, value: str | UUID) -> None:
    """Persist only a field whose save was confirmed on the phone."""
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is None or task.status != "processing":
            raise ValueError("Profile task is no longer active")
        account = await session.get(Account, task.account_id)
        if account is None:
            raise ValueError("Account was removed during profile update")
        if field == "username":
            if account.platform is Platform.tiktok:
                from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
                onboarding = await session.get(TikTokOnboardingAccount, account.id)
            else:
                from app.db.onboarding_models import InstagramAccount
                onboarding = await session.get(InstagramAccount, account.id)
            if onboarding and onboarding.user_id == account.user_id:
                onboarding.username = str(value).lower()
            account.login = str(value)
        elif field == "nickname":
            account.display_name = str(value)
        elif field == "bio":
            account.profile_bio = str(value)
        elif field == "avatar":
            account.avatar_asset_id = value
        result = dict(task.result_json or {})
        result["applied"] = {**result.get("applied", {}), field: str(value)}
        if field == "username" and result.get("username_attempts"):
            result["username_attempts"] = [
                {**item, "status": "SAVED"} if item["username"].casefold() == str(value).casefold() else item
                for item in result["username_attempts"]
            ]
            if str(value).casefold() != str(result.get("original_requested_username", value)).casefold():
                result["auto_selected_username"] = str(value)
        task.result_json = result
        await session.commit()


async def _profile_username_attempt(task_id: int, username: str, outcome: str) -> None:
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id, with_for_update=True)
        if task is None or task.status != "processing":
            raise ValueError("Profile task is no longer active")
        result = dict(task.result_json or {})
        result.setdefault("original_requested_username", result.get("requested_username"))
        result["requested_username"] = username
        attempts = list(result.get("username_attempts", []))
        item = {"username": username, "status": outcome, "at": datetime.now(UTC).isoformat()}
        if attempts and attempts[-1]["username"].casefold() == username.casefold():
            attempts[-1] = item
        else:
            attempts.append(item)
        result["username_attempts"] = attempts
        result["progress_at"] = datetime.now(UTC).isoformat()
        task.result_json = result
        await session.commit()


async def _apply_profile_username(task_id: int, phone: ProfilePhone,
                                  handle: str, username: str) -> str:
    original = username
    tried: set[str] = set()
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        account = await session.get(Account, task.account_id)
        taken = set(await session.scalars(select(func.lower(Account.login)).where(
            Account.user_id == account.user_id, Account.platform == Platform.tiktok,
            Account.id != account.id,
        )))
    for attempt in range(5):
        tried.add(username.casefold())
        await _profile_username_attempt(task_id, username, "CHECKING")
        try:
            await phone.update(expected_handle=handle, nickname=None, bio=None, username=username)
        except TikTokUsernameCooldown:
            raise
        except VMOSCloudError as rejected:
            if isinstance(rejected, TikTokUsernameUnavailable) and rejected.save_submitted is False:
                await _profile_username_attempt(task_id, username, "UNAVAILABLE")
                if attempt == 4:
                    raise TikTokUsernameUnavailable("TikTok отклонил проверенные варианты",
                                                  save_submitted=False, selection_exhausted=True) from None
                suggestions = await phone.recover_unavailable_username(handle, username)
                candidate = next((value for value in _username_candidates(original, suggestions)
                                  if value.casefold() not in tried | taken | {handle.casefold()}), None)
                if candidate is None:
                    raise TikTokUsernameUnavailable("Нет подходящих вариантов логина",
                                                  save_submitted=False, selection_exhausted=True) from None
                username = candidate
                continue
            # An uncertain save is read back before any further edits. Never
            # select another name while the previous save may have succeeded.
            confirmed = False
            for retry in range(2):
                try:
                    await phone.open_editor(username)
                    confirmed = True
                    break
                except (VMOSCloudError, ValueError):
                    if retry == 0:
                        try:
                            await phone.back()
                        except (VMOSCloudError, ValueError):
                            break
            if not confirmed:
                raise rejected from None
        await _profile_applied(task_id, "username", username)
        return username
    raise AssertionError("Username selection exceeded its attempt limit")


async def _profile_avatar_submitted(task_id: int) -> None:
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id, with_for_update=True)
        if task is None or task.status != "processing":
            raise ValueError("Profile task is no longer active")
        result = dict(task.result_json or {})
        if result.get("avatar_save_submitted_at"):
            raise AvatarError("AVATAR_SAVE_ALREADY_SUBMITTED", "Сохранение аватара уже отправлено. Проверьте результат на телефоне.")
        result["avatar_save_submitted_at"] = datetime.now(UTC).isoformat()
        result["progress_at"] = result["avatar_save_submitted_at"]
        task.result_json = result
        await session.commit()


async def _apply_profile(task_id: int, pad_code: str, handle: str,
                         avatar_url: str | None, avatar_filename: str | None,
                         nickname: str | None, bio: str | None,
                         username: str | None,
                         avatar_asset_id: UUID | None = None) -> None:
    """Complete a slow phone interaction after the HTTP response is sent."""
    status = "success"
    account = None
    editor_diagnostic = None
    try:
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            account = await session.get(Account, task.account_id) if task else None
            if (task is None or task.status != "processing" or account is None
                    or account.platform not in {Platform.tiktok, Platform.instagram}
                    or account.vmos_pad_code != pad_code or account.login != handle):
                raise VMOSCloudError("Привязка выбранного аккаунта изменилась; операция остановлена")
            if (account.platform is Platform.instagram and account.vmos_app_package in
                    {"com.zhiliaoapp.musically", "com.ss.android.ugc.trill"}):
                raise VMOSCloudError("К Instagram привязано другое приложение; операция остановлена")
            android_user_id = account.vmos_android_user_id if account else None
        async with vmos_tiktok.client() as vmos:
            profile = account_app_options(account) if account else {}
            if account is not None and account.platform is Platform.instagram:
                if account.vmos_app_package:profile["package_name"]=account.vmos_app_package
                phone = InstagramPhone(vmos, pad_code, handle, **profile)
                await _profile_phase(task_id, "opening_editor")
                for opening_attempt in range(2):
                    try:
                        await phone.open_editor()
                        break
                    except VMOSScreenUnavailable:
                        if opening_attempt:
                            raise
                        # No field has been submitted. Retry navigation only
                        # when both fresh screen transports were unavailable.
                        await asyncio.sleep(2)
                        await _profile_phase(task_id, "opening_editor")
                for field, value in (("nickname", nickname), ("bio", bio),
                                     ("username", username)):
                    if value is None:
                        continue
                    await _profile_phase(task_id, f"saving_{field}")
                    await phone._edit_text(field, value)
                    await _profile_applied(task_id, field, value)
                    if field == "username":
                        phone.handle = value
                if avatar_url and avatar_filename:
                    await _profile_phase(task_id, "transferring_avatar")
                    async with SessionMaker() as media_session:
                        asset = await media_session.get(MediaAsset, avatar_asset_id) if avatar_asset_id else None
                        if asset is None or asset.user_id != account.user_id or not storage.exists(asset.source_path):
                            raise AvatarError("AVATAR_SOURCE_MISSING", "Выбранный аватар больше недоступен. Выберите изображение заново.")
                        reference_image = storage.path(asset.source_path).read_bytes()
                    await prepare_avatar(vmos, pad_code, avatar_url, avatar_filename, reference_image,
                                         phone.android_user_id, package_name=phone.package_name)
                    await _profile_phase(task_id, "saving_avatar")
                    from app.services.vmos_phone_instagram import change_avatar
                    async def before_ig_avatar_save():
                        await _profile_avatar_submitted(task_id)
                    await change_avatar(phone, reference_image, before_ig_avatar_save)
                    await _profile_applied(task_id, "avatar", avatar_asset_id)
                async with SessionMaker() as completed_session:
                    completed = await completed_session.get(VmosTask, task_id)
                    if completed is not None and completed.status == "processing":
                        completed.status = "success"
                        completed.phase = None
                        completed.finished_at = datetime.now(UTC)
                        await completed_session.commit()
                return
            for attempt in range(2):
                try:
                    await TikTokPhone(vmos, pad_code, handle, **profile).verify_account()
                    break
                except VMOSCloudError as exc:
                    if attempt or str(exc) not in {
                        "TikTok не показал вкладку профиля",
                        "Не удалось распознать нужный профиль TikTok",
                        "TikTok не открыл профиль нужного аккаунта",
                        "На телефоне не открыт TikTok",
                    }:
                        raise
                    await asyncio.sleep(2)
            phone = ProfilePhone(vmos, pad_code, **(
                {"package_name": profile.get("package_name") or "com.zhiliaoapp.musically"}
                if profile.get("package_name") or android_user_id is not None else {}
            ))
            await _profile_phase(task_id, "opening_editor")
            await phone.open_editor(handle)
            # Handle first: a rejected handle must not obscure a successfully
            # changed name. Each confirmed field is committed independently.
            if username:
                await _profile_phase(task_id, "saving_username")
                username = await _apply_profile_username(task_id, phone, handle, username)
                handle = username
            if nickname:
                await _profile_phase(task_id, "saving_nickname")
                try:
                    await phone.update(expected_handle=handle, nickname=nickname, bio=None)
                except VMOSCloudError as rejected:
                    try:
                        saved = await phone.nickname_is_saved(handle, nickname)
                    except (VMOSCloudError, ValueError):
                        saved = False
                    if not saved:
                        raise rejected from None
                await _profile_applied(task_id, "nickname", nickname)
            if bio:
                await _profile_phase(task_id, "saving_bio")
                try:
                    await phone.update(expected_handle=handle, nickname=None, bio=bio)
                except VMOSCloudError as rejected:
                    try:
                        saved = await phone.bio_is_saved(handle, bio)
                    except (VMOSCloudError, ValueError):
                        saved = False
                    if not saved:
                        raise rejected from None
                await _profile_applied(task_id, "bio", bio)
            if avatar_url and avatar_filename:
                await _profile_phase(task_id, "transferring_avatar")
                async with SessionMaker() as media_session:
                    asset = await media_session.get(MediaAsset, avatar_asset_id) if avatar_asset_id else None
                    if asset is None or asset.user_id != account.user_id or not storage.exists(asset.source_path):
                        raise AvatarError("AVATAR_SOURCE_MISSING", "Выбранный аватар больше недоступен. Выберите изображение заново.")
                    reference_image = storage.path(asset.source_path).read_bytes()
                await prepare_avatar(vmos, pad_code, avatar_url, avatar_filename, reference_image,
                                     android_user_id if android_user_id is not None else 0,
                                     package_name=phone.package_name)
                await _profile_phase(task_id, "saving_avatar")
                async def before_avatar_save():
                    await _profile_avatar_submitted(task_id)
                await phone.change_avatar(expected_handle=handle, filename=avatar_filename,
                                          reference_image=reference_image, before_save=before_avatar_save)
                if avatar_asset_id:
                    await _profile_applied(task_id, "avatar", avatar_asset_id)
    except Exception as exc:
        status = "failed"
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            failed_phase = task.phase if task else None
            applied = (task.result_json or {}).get("applied", {}) if task else {}
        error_code, error_message = _profile_failure(exc, username, failed_phase)
        if account is not None and account.platform is Platform.instagram:
            if isinstance(exc, InstagramSecurityChallenge):
                error_code = "INSTAGRAM_SECURITY_CHALLENGE"
                error_message = str(exc)
                await vmos_tasks.invalidate_login(account.id, pad_code, code="SECURITY_CHALLENGE")
            elif isinstance(exc, InstagramAccountMissing):
                error_code = "ACCOUNT_NOT_ON_DEVICE"
                error_message = "Нужный Instagram-аккаунт не открыт на телефоне."
            elif failed_phase == "saving_username" and str(exc) == "Instagram не активировал кнопку сохранения логина":
                error_code = "INSTAGRAM_USERNAME_SAVE_DISABLED"
                error_message = "Кнопка сохранения логина в Instagram неактивна. Смена логина не подтверждена."
            elif failed_phase == "saving_username" and str(exc) == "Этот логин Instagram недоступен":
                error_code = "INSTAGRAM_USERNAME_UNAVAILABLE"
                error_message = "Instagram не принял этот логин. Выберите другой или проверьте ограничение на смену логина."
            elif not isinstance(exc, AvatarError) and error_code != "VMOS_DEVICE_UNAVAILABLE":
                if failed_phase == "opening_editor" and not applied:
                    error_code = "INSTAGRAM_EDITOR_NOT_OPENED"
                    error_message = "Не удалось открыть редактор профиля Instagram. Данные профиля ещё не изменялись."
                    reasons = {
                        "Instagram не показал собственный профиль": ("OWNER_PROFILE_NOT_VISIBLE", "Instagram не показал профиль выбранного аккаунта после открытия приложения."),
                        "Instagram не показал редактирование профиля": ("EDITOR_BUTTON_NOT_VISIBLE", "На профиле Instagram не появилась кнопка редактирования."),
                        "Instagram не открыл редактор профиля": ("EDITOR_NOT_VISIBLE", "Instagram не открыл редактор после нажатия кнопки."),
                        "Instagram не открылся на телефоне": ("APP_NOT_FOREGROUND", "Нужная копия Instagram не вышла на экран телефона."),
                    }
                    editor_diagnostic, reason = reasons.get(str(exc), ("EDITOR_OPEN_FAILED", None))
                    if reason:
                        error_message = reason + " Данные профиля ещё не изменялись."
                else:
                    error_code = "INSTAGRAM_PROFILE_UNCONFIRMED"
                    error_message = "Instagram не подтвердил изменение профиля. Проверьте телефон."
        if applied:
            labels = {"username": "логин", "nickname": "имя", "bio": "описание", "avatar": "аватар"}
            changed = ", ".join(labels[key] for key in applied if key in labels)
            error_message += f" Уже изменено: {changed}."
    async with SessionMaker() as background_session:
        task = await background_session.get(VmosTask, task_id)
        if task is not None:
            task.status = status
            if status == "success":
                task.phase = None
            if status == "failed":
                task.error_code = error_code
                task.error_message = error_message
                result = dict(task.result_json or {})
                if editor_diagnostic:
                    result["editor_diagnostic"] = editor_diagnostic
                result["failed_field"] = {
                    "saving_username": "username", "saving_nickname": "nickname",
                    "saving_bio": "bio", "transferring_avatar": "avatar",
                    "saving_avatar": "avatar",
                }.get(task.phase)
                task.result_json = result
            task.finished_at = datetime.now(UTC)
            await background_session.commit()


async def _start_profile(account_id: UUID, payload: ProfileInput,
                       background_tasks: BackgroundTasks,
                       user: CurrentUser, session: SessionDep,
                       *, request_id: int | None = None) -> dict:
    account = await _account(session, user, account_id)
    await _require_login_flow(session, account, allow_manual=True)
    nickname = (payload.nickname or "").strip() or None
    bio = (payload.bio or "").strip() or None
    username = (payload.username or "").strip().lstrip("@") or None
    # Account columns currently hold 30/80 characters for both platforms.
    # Reject longer Instagram text before changing the phone, otherwise the
    # database write fails after Instagram has already saved the new value.
    if (nickname and len(nickname) > 30) or (bio and len(bio) > 80):
        raise Invalid("Имя до 30 символов, описание до 80 символов", "PROFILE_TEXT_TOO_LONG")
    if username and username.casefold() == account.login.casefold():
        username = None
    if username:
        limit = 24 if account.platform is Platform.tiktok else 30
        if not re.fullmatch(rf"[A-Za-z0-9._]{{2,{limit}}}", username) or username.endswith("."):
            raise Invalid(f"Логин: 2–{limit} символов, латиница, цифры, точка или подчёркивание; точка не в конце", "INVALID_USERNAME")
        taken = await session.scalar(select(Account.id).where(
            Account.user_id == user.id, Account.platform == account.platform,
            func.lower(Account.login) == username.lower(), Account.id != account.id,
        ))
        if taken:
            raise Conflict("Аккаунт с таким логином уже добавлен", "ACCOUNT_EXISTS")
    if not (nickname or bio or username or payload.avatar_asset_id):
        raise Invalid("Введите логин, имя или описание либо выберите аватар", "EMPTY_PROFILE_CHANGE")
    avatar_filename = None
    avatar_url = None
    if payload.avatar_asset_id:
        asset = await session.scalar(select(MediaAsset).where(
            MediaAsset.id == payload.avatar_asset_id,
            MediaAsset.user_id == user.id,
            MediaAsset.type == StudioAssetType.image,
            MediaAsset.status == StudioAssetStatus.ready,
        ))
        extensions = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
        if (asset is None or asset.mime_type not in extensions or
                not 0 < asset.size_bytes <= 10 * 1024 * 1024 or
                not asset.width or not asset.height or
                min(asset.width, asset.height) < 20 or
                not storage.exists(asset.source_path)):
            raise Invalid("Выберите изображение JPG, PNG или WebP от 20×20 до 10 МБ", "INVALID_AVATAR")
        base = settings.vmos_transfer_base_url.rstrip("/")
        if not base.startswith("https://"):
            raise ApiError("Передача аватара на телефон не настроена", "VMOS_TRANSFER_UNAVAILABLE", 503)
        avatar_filename = f"avatar-{asset.id.hex}.{extensions[asset.mime_type]}"
        avatar_url = f"{base}/api/vmos/transfer/{mint_avatar_token(asset.id, user.id)}"
    await _ensure_phone_idle(session, account.vmos_pad_code)
    task = VmosTask(id=request_id if request_id is not None else vmos_tasks.direct_task_id(), account_id=account.id,
                    pad_code=account.vmos_pad_code, operation="profile_direct",
                    status="processing", phase="verifying_profile",
                    result_json={"requested_username": username,
                                 "requested_nickname": nickname,
                                 "requested_bio": bio,
                                 "requested_avatar_asset_id": str(payload.avatar_asset_id) if payload.avatar_asset_id else None,
                                 "previous_username": account.login if username else None,
                                 "requested": {
                        key: True for key, requested in (
                            ("username", username), ("nickname", nickname),
                            ("bio", bio), ("avatar", payload.avatar_asset_id),
                        ) if requested
                    }, "applied": {}})
    try:
        await vmos_tasks.reserve_phone(session, task)
    except VMOSCloudError:
        raise Conflict("На телефоне уже выполняется задача VMOS", "VMOS_DEVICE_BUSY") from None
    background_tasks.add_task(_apply_profile, task.id,
                              account.vmos_pad_code, account.login,
                              avatar_url, avatar_filename, nickname, bio, username,
                              payload.avatar_asset_id)
    return {"task_id": _public_task_id(task.id), "status": "processing"}


@router.post("/profile")
async def edit_profile(account_id: UUID, payload: ProfileInput,
                       background_tasks: BackgroundTasks,
                       user: CurrentUser, session: SessionDep) -> dict:
    from app.services import vmos_profile_queue
    account = await _account(session, user, account_id)
    values = payload.model_dump(mode="json")
    for field in ("nickname", "bio", "username"):
        values[field] = (values[field] or "").strip() or None
    if values["username"]:
        values["username"] = values["username"].lstrip("@")
        if values["username"].casefold() == account.login.casefold():
            values["username"] = None
    if vmos_profile_queue.pending(account.id):
        await _require_login_flow(session, account, allow_manual=True)
        return await vmos_profile_queue.enqueue(session, account, values)
    try:
        return await _start_profile(account_id, ProfileInput(**values), background_tasks, user, session)
    except Conflict as exc:
        if exc.code != "VMOS_DEVICE_BUSY":
            raise
        account = await _account(session, user, account_id)
        return await vmos_profile_queue.enqueue(session, account, values)


@router.post("/profile-queue/{task_id}/cancel")
async def cancel_queued_profile(account_id: UUID, task_id: int,
                                user: CurrentUser, session: SessionDep) -> dict:
    from app.services import vmos_profile_queue
    account = await _account(session, user, account_id, action=False)
    return await vmos_profile_queue.cancel(session, account, task_id)


@router.post("/profile/reconcile")
async def reconcile_profile(account_id: UUID, payload: ProfileReconcileInput,
                            user: CurrentUser, session: SessionDep) -> dict:
    """Verify a username saved by the user after a failed phone task."""
    account = await _account(session, user, account_id, action=False)
    _require_tiktok(account)
    await _ensure_phone_idle(session, account.vmos_pad_code)
    task = await session.get(VmosTask, payload.task_id)
    if (task is None or task.account_id != account.id or
            task.pad_code != account.vmos_pad_code or
            task.operation != "profile_direct" or task.status != "failed"):
        raise NotFound("Не найдена неудачная задача изменения профиля")
    result = dict(task.result_json or {})
    field = payload.field
    target = result.get(f"requested_{field}")
    if not target or not result.get("requested", {}).get(field):
        raise Invalid("У задачи нет значения для проверки", "PROFILE_RECONCILE_UNAVAILABLE")
    if field == "username":
        if account.login.casefold() != str(result.get("previous_username", "")).casefold():
            raise Conflict("Логин аккаунта уже изменился; обновите страницу", "PROFILE_ALREADY_CHANGED")
        collision = await session.scalar(select(Account.id).where(
            Account.user_id == user.id, Account.platform == Platform.tiktok,
            func.lower(Account.login) == str(target).lower(), Account.id != account.id,
        ))
        if collision:
            raise Conflict("Логин уже используется другим аккаунтом в софте", "ACCOUNT_EXISTS")
    try:
        async with vmos_tiktok.client() as vmos:
            if account.vmos_android_user_id is not None:
                await open_profile(vmos, account.vmos_pad_code,
                                   account.vmos_android_user_id,
                                   **({"package_name": account.vmos_app_package} if account.vmos_app_package else {}))
            phone = ProfilePhone(vmos, account.vmos_pad_code, **(
                {"package_name": account.vmos_app_package or "com.zhiliaoapp.musically"}
                if account.vmos_app_package or account.vmos_android_user_id is not None else {}
            ))
            if field == "username":
                await phone.open_editor(str(target))
            elif not await phone.nickname_is_saved(account.login, str(target)):
                raise VMOSCloudError("Display name not confirmed")
    except VMOSCloudError:
        label = "логин" if field == "username" else "имя"
        raise Conflict(f"TikTok пока не показывает сохранённое {label} на этом телефоне", "PROFILE_NOT_CONFIRMED") from None
    if field == "username":
        account.login = str(target)
    else:
        account.display_name = str(target)
    applied = {**result.get("applied", {}), field: str(target)}
    result["applied"] = applied
    result["reconciled"] = {**result.get("reconciled", {}), field: True}
    result["failed_field"] = field
    task.result_json = result
    if all(field in applied for field in result.get("requested", {})):
        task.status = "success"
        task.phase = None
        task.error_code = None
        task.error_message = None
    else:
        task.phase = f"saving_{field}"
        task.error_code = "PROFILE_PARTIAL_MANUAL_SAVE"
        task.error_message = (
            f"{'Логин' if field == 'username' else 'Имя'} подтверждено после ручного сохранения. Остальные поля не применялись; "
            "запустите их отдельно."
        )
    await session.commit()
    return {"task_id": _public_task_id(task.id), "status": task.status,
            "phase": task.phase, "error_code": task.error_code,
            "error_message": task.error_message, "result": task.result_json}


@router.post("/warmup")
async def warmup(account_id: UUID, payload: WarmupInput, background_tasks: BackgroundTasks,
                 user: CurrentUser, session: SessionDep) -> dict:
    account = await _account(session, user, account_id)
    _require_tiktok(account)
    await _require_login_flow(session, account, allow_manual=True)
    await _ensure_phone_idle(session, account.vmos_pad_code)
    since = datetime.now(UTC) - timedelta(days=1)
    sessions = await session.scalar(select(func.count()).select_from(WarmupAction).where(
        WarmupAction.account_id == account.id,
        WarmupAction.kind == WarmupKind.session,
        WarmupAction.target.like("vmos:%"),
        WarmupAction.created_at >= since,
    )) or 0
    if sessions >= 5:
        raise Invalid("За сутки уже было пять заходов прогрева", "WARMUP_DAILY_LIMIT")
    last = await session.scalar(select(func.max(VmosTask.finished_at)).where(
        VmosTask.account_id == account.id,
        VmosTask.operation.in_(("warmup", "warmup_direct")),
        VmosTask.status == "success",
    ))
    if last is not None:
        last = last if last.tzinfo else last.replace(tzinfo=UTC)
        if datetime.now(UTC) - last < timedelta(hours=2):
            raise Invalid("Следующий заход прогрева доступен через два часа", "WARMUP_GAP")
    task_id = vmos_tasks.direct_task_id()
    try:
        await vmos_tasks.reserve_phone(session, VmosTask(
            id=task_id, account_id=account.id,
            pad_code=account.vmos_pad_code, operation="warmup_direct",
            status="processing",
        ))
    except VMOSCloudError:
        raise Conflict("На телефоне уже выполняется задача VMOS", "VMOS_DEVICE_BUSY") from None
    background_tasks.add_task(vmos_tasks.run_direct_warmup, task_id, payload.video_count)
    return {"task_id": _public_task_id(task_id), "status": "processing"}


@router.get("/profile-task")
async def latest_profile_task(account_id: UUID, user: CurrentUser,
                              session: SessionDep) -> dict | None:
    account = await _account(session, user, account_id, action=False)
    task = await session.scalar(select(VmosTask).where(
        VmosTask.account_id == account.id,
        VmosTask.operation == "profile_direct",
        VmosTask.created_at >= datetime.now(UTC) - timedelta(days=1),
    ).order_by(VmosTask.created_at.desc()).limit(1))
    from app.services import vmos_profile_queue
    queued = vmos_profile_queue.latest(account.id)
    if queued and (task is None or datetime.fromisoformat(queued["created_at"]) > vmos_tasks._utc(task.created_at)):
        return vmos_profile_queue.view(queued)
    if task is None:
        return None
    return {"task_id": _public_task_id(task.id), "status": task.status,
            "operation": task.operation, "phase": task.phase,
            "error_code": task.error_code, "error_message": task.error_message,
            "result": task.result_json}


@router.get("/tasks/{task_id}")
async def task_status(account_id: UUID, task_id: int,
                      user: CurrentUser, session: SessionDep) -> dict:
    account = await _stream_account(session, user, account_id)
    own = await session.scalar(select(VmosTask.id).where(
        VmosTask.id == task_id, VmosTask.account_id == account.id,
    ))
    if own is None:
        from app.services import vmos_profile_queue
        queued = vmos_profile_queue.get_request(account.id, task_id)
        if queued:
            return vmos_profile_queue.view(queued)
        raise NotFound("Задача не найдена")
    if task_id < 0:
        task = await session.get(VmosTask, task_id)
        created_at = task.created_at
        created_at = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
        if task.operation == "profile_direct":
            created_at = vmos_tasks.profile_progress_at(task)
        max_age = timedelta(minutes=25 if task.operation == "warmup_direct" else
                            20 if task.operation == "device_file" else 12)
        if task.status == "processing" and datetime.now(UTC) - created_at > max_age:
            if task.operation == "profile_direct":
                vmos_tasks.fail_profile_timeout(task)
                await session.commit()
            else:
                task.status = "failed"
                task.phase = None
                task.error_code = "TASK_TIMEOUT"
                task.error_message = (
                    "Вход не завершился вовремя. Проверьте TikTok и почту."
                    if task.operation == "login_email" else
                    "Передача файла не завершилась вовремя. Проверьте галерею телефона."
                    if task.operation == "device_file" else
                    "Перезагрузка телефона не подтвердилась вовремя."
                    if task.operation == "device_restart" else
                    "Задача изменения профиля не завершилась вовремя. Проверьте телефон."
                )
                task.finished_at = datetime.now(UTC)
                await session.commit()
        message = ("Сеанс прогрева не завершился; повторите после проверки телефона"
                   if task.operation == "warmup_direct" else
                   "Вход не завершился; проверьте почту и телефон"
                   if task.operation == "login_email" else
                   "Передача файла не завершилась; проверьте галерею телефона"
                   if task.operation == "device_file" else
                   "Перезагрузка телефона не подтвердилась"
                   if task.operation == "device_restart" else
                   "Не удалось подтвердить обновление профиля на телефоне")
        return {"task_id": _public_task_id(task_id), "status": task.status,
                "operation": task.operation,
                "phase": task.phase, "error_code": task.error_code,
                "result": task.result_json,
                "error_message": (task.error_message or message)
                if task.status == "failed" else None}
    try:
        async with vmos_tiktok.client() as vmos:
            task = await vmos_tasks.refresh_one(vmos, task_id)
            error_message = None
            if task.status == "failed":
                error_message = "Сценарий VMOS завершился с ошибкой. Проверьте задачу в VMOS."
                try:
                    logs = await vmos.post(
                        "/vcpcloud/api/padApi/automation/tasks/logs", {"taskId": task_id}
                    )
                    if isinstance(logs, list) and any(
                        isinstance(row, dict) and row.get("action") == "[dispatch] prepare_failed"
                        for row in logs
                    ):
                        error_message = (
                            "VMOS не смог подготовить сценарий: действия на телефоне "
                            "не начались. Проверьте устройство и повторите позже."
                        )
                except VMOSCloudError:
                    pass
    except (VMOSCloudError, ValueError) as exc:
        raise ApiError(str(exc), "VMOS_TASK_ERROR", 502) from None
    return {"task_id": _public_task_id(task_id), "status": task.status,
            "operation": task.operation, "error_message": error_message}
