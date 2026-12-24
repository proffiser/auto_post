"""Persist and reconcile VMOS flows without depending on an open browser tab."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from datetime import timedelta
import random
import secrets

from loguru import logger
from sqlalchemy import func, select, or_, text
from sqlalchemy.exc import IntegrityError

from app.db.base import SessionMaker
from app.core.config import settings
from app.db.models import Account, AccountStatus, Platform, Post, PostStatus, PublishVia, VmosTask, WarmupAction, WarmupKind
from app.services import vmos_tiktok
from app.services import warmup_activity
from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError
from app.services.vmos_android_profiles import foreground_profile, installed_profiles, account_app_options
from app.services.vmos_phone_tiktok import TikTokLoginRequired, TikTokPhone, WarmupInterrupted
from app.services.vmos_phone_instagram import InstagramAccountMissing, InstagramPhone, InstagramSecurityChallenge
from app.services.vmos_profile_phone import TikTokAccountMismatch, TikTokAccountMissing

TERMINAL = {"success", "failed", "cancelled", "uncertain"}
DIRECT = {"profile_direct", "warmup_direct", "publish_direct", "login_prepare", "login_email", "session_check", "open_profile", "instance_open", "live_control", "device_restart", "device_file", "ig_onboarding", "tiktok_onboarding"}
LOGIN_PROOF = ("login", "login_email", "session_check", "open_profile")


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def profile_progress_at(task: VmosTask) -> datetime:
    created = _utc(task.created_at)
    raw = (task.result_json or {}).get("progress_at")
    try:
        progress = _utc(datetime.fromisoformat(raw)) if isinstance(raw, str) else created
    except ValueError:
        return created
    return progress if created <= progress <= datetime.now(UTC) else created


def fail_profile_timeout(task: VmosTask) -> None:
    task.status = "failed"
    task.error_code = "PROFILE_TIMEOUT"
    task.error_message = "Обновление профиля долго не продвигается. Уже подтверждённые поля сохранены; остальные проверьте на телефоне."
    task.finished_at = datetime.now(UTC)
    result = dict(task.result_json or {})
    result["failed_field"] = {
        "saving_username": "username", "saving_nickname": "nickname",
        "saving_bio": "bio", "transferring_avatar": "avatar", "saving_avatar": "avatar",
    }.get(task.phase)
    task.result_json = result


def direct_task_id() -> int:
    # Browser Number values are only exact through 2**53 - 1. Keep new
    # locally-generated IDs below that limit; older IDs are serialized as
    # strings by the API so their status can still be read exactly.
    return -secrets.randbelow(2**52) - 1


async def reserve_phone(session, task: VmosTask) -> None:
    """Claim the phone atomically across API and worker processes."""
    if session.get_bind().dialect.name == "postgresql":
        if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext(:pad))"),
                                    {"pad": task.pad_code}):
            raise VMOSCloudError("На телефоне уже выполняется другая задача")
    await expire_live_controls(session, task.pad_code)
    session.add(task)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise VMOSCloudError("На телефоне уже выполняется другая задача") from exc


async def expire_live_controls(session, pad_code: str | None = None) -> bool:
    """Release abandoned browser control leases before they block phone jobs."""
    query = select(VmosTask).where(
        VmosTask.operation == "live_control",
        VmosTask.status == "processing",
    )
    if pad_code is not None:
        query = query.where(VmosTask.pad_code == pad_code)
    now = datetime.now(UTC)
    changed = False
    for task in await session.scalars(query):
        raw = (task.result_json or {}).get("expires_at")
        try:
            expiry = datetime.fromisoformat(raw) if isinstance(raw, str) else now
        except ValueError:
            expiry = now
        if _utc(expiry) <= now:
            task.status = "cancelled"
            task.finished_at = now
            changed = True
    if changed:
        await session.flush()
    return changed


async def has_current_login(session, account: Account) -> bool:
    """A phone check newer than the last login proof takes precedence."""
    if not account.vmos_pad_code:
        return False
    proof = account.vmos_manual_login_verified_at
    last_proof = await session.scalar(select(func.max(func.coalesce(
        VmosTask.finished_at, VmosTask.created_at))).where(
        VmosTask.account_id == account.id,
        VmosTask.pad_code == account.vmos_pad_code,
        VmosTask.operation.in_(LOGIN_PROOF), VmosTask.status == "success",
    ))
    if last_proof is not None and (proof is None or _utc(last_proof) > _utc(proof)):
        proof = last_proof
    if proof is None:
        return False
    latest_check = await session.scalar(select(VmosTask).where(
        VmosTask.account_id == account.id,
        VmosTask.pad_code == account.vmos_pad_code,
        VmosTask.operation == "session_check",
        or_(VmosTask.error_code.is_(None), VmosTask.error_code != "PHONE_CHECK_UNAVAILABLE"),
    ).order_by(VmosTask.created_at.desc()).limit(1))
    # An OCR/VMOS outage says nothing about the TikTok session. Only an
    # explicit sign-in or missing-account result supersedes prior proof.
    return not (latest_check is not None and latest_check.status != "success"
                and latest_check.error_code != "PHONE_CHECK_UNAVAILABLE"
                and _utc(latest_check.created_at) > _utc(proof))


async def invalidate_login(account_id, pad_code: str, *,
                           code: str = "LOGIN_REQUIRED", record: bool = True) -> None:
    """Remove stale login evidence after TikTok explicitly shows sign-in."""
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        if account is None or account.vmos_pad_code != pad_code:
            return
        account.vmos_manual_login_verified_at = None
        # Historical successful flows remain successful audit events. The new
        # check supersedes them; changing their status would erase the timeline.
        if record:
            platform_name = "Instagram" if account.platform is Platform.instagram else "TikTok"
            session.add(VmosTask(
                id=direct_task_id(), account_id=account_id, pad_code=pad_code,
                operation="session_check", status="failed", error_code=code,
                error_message=(f"Нужный {platform_name}-аккаунт не найден на телефоне."
                               if code == "ACCOUNT_NOT_ON_DEVICE" else
                               f"{platform_name} требует ручного подтверждения безопасности на телефоне."
                               if code == "SECURITY_CHALLENGE" else
                               f"{platform_name} запросил повторный вход на телефоне."),
                finished_at=datetime.now(UTC),
            ))
        await session.commit()


async def check_phone_account(account_id) -> VmosTask:
    """Reconcile the exact TikTok profile with the site without an open tab."""
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        if account is None or not account.vmos_pad_code or account.publish_via != PublishVia.vmos:
            raise VMOSCloudError("У аккаунта нет телефона VMOS")
        pad_code, handle = account.vmos_pad_code, account.login
        task = VmosTask(id=direct_task_id(), account_id=account_id,
                        pad_code=pad_code, operation="session_check", status="processing")
        await reserve_phone(session, task)
        task_id = task.id
    code = message = None
    try:
        async with vmos_tiktok.client() as vmos:
            profile = account_app_options(account)
            if account.platform is Platform.instagram:
                await InstagramPhone(vmos, pad_code, handle, **profile).verify_account()
            else:
                await TikTokPhone(vmos, pad_code, handle, **profile).verify_account()
    except InstagramSecurityChallenge as exc:
        code, message = "SECURITY_CHALLENGE", str(exc)
        await invalidate_login(account_id, pad_code, code=code, record=False)
    except (TikTokLoginRequired, TikTokAccountMissing, InstagramAccountMissing) as exc:
        code = "ACCOUNT_NOT_ON_DEVICE" if isinstance(exc, (TikTokAccountMissing, InstagramAccountMissing)) else "LOGIN_REQUIRED"
        message = str(exc)
        await invalidate_login(account_id, pad_code, code=code, record=False)
    except Exception as exc:  # noqa: BLE001 — VMOS/OCR failure is not evidence of logout
        logger.bind(module="vmos").warning("Phone check {}: {}", account_id, exc)
        code = "PHONE_CHECK_UNAVAILABLE"
        message = "Не удалось проверить аккаунт на телефоне. Повторите проверку позже."
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        account = await session.get(Account, account_id)
        if task is None:
            raise VMOSCloudError("Проверка телефона не сохранилась")
        task.status = "failed" if code else "success"
        task.phase = "verified" if not code else None
        task.error_code = code
        task.error_message = message
        task.finished_at = datetime.now(UTC)
        if account is not None:
            account.last_check = task.finished_at
        await session.commit()
        return task


async def hold_verified_profile(session, task: VmosTask, account: Account, *, verified: bool = True) -> None:
    """Hand off the existing phone lock to its viewer in one transaction."""
    result = dict(task.result_json or {})
    result.update(account_opened=verified, username=account.login, session_verified=verified)
    if not verified:
        result.update(app_instance_opened=True, manual_verification_required=True,
                      android_user_id=account.vmos_android_user_id)
    task.result_json = result
    if not result.get("hold_for_view"):
        return
    # Flush the terminal opening before inserting the replacement active
    # lease. Other transactions cannot reserve the phone between these writes.
    await session.flush()
    lease = VmosTask(id=direct_task_id(), account_id=account.id, pad_code=task.pad_code,
                     operation="live_control", status="processing", phase="browser",
                     result_json={"purpose": "account_view", "expires_at": (
                         datetime.now(UTC) + timedelta(seconds=45)).isoformat()})
    session.add(lease)
    task.result_json = {**result, "lease_id": str(lease.id)}


async def run_open_profile(task_id: int) -> None:
    """Find the account in an Android profile and leave it open on the phone."""
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        account = await session.get(Account, task.account_id) if task else None
        if task is None or task.status != "processing" or account is None:
            return
        pad_code, handle = task.pad_code, account.login
        bound_user = account.vmos_android_user_id
        account_id = account.id
        platform = account.platform
        bound_package = account.vmos_app_package
        strict_binding = bool((task.result_json or {}).get("strict_binding"))

    if platform is Platform.instagram:
        # An assigned isolated copy must remain viewable while onboarding
        # waits for device approval. Opening it does not prove a login.
        copy_for_takeover = False
        takeover_slot_id = None
        if strict_binding and bound_user is not None and bound_user > 0:
            from app.db.onboarding_models import InstagramAccount, AppInstance, OnboardingDevice
            async with SessionMaker() as state:
                managed = await state.get(InstagramAccount, account_id)
                slot = await state.get(AppInstance, managed.app_instance_id) if managed and managed.app_instance_id else None
                device = await state.get(OnboardingDevice, managed.device_id) if managed and managed.device_id else None
                copy_for_takeover = bool(
                    managed and managed.status == "NEEDS_ATTENTION"
                    and managed.auth_status == "DEVICE_APPROVAL_REQUIRED"
                    and slot and device and slot.user_id == device.user_id == account.user_id
                    and slot.assigned_account_id == account_id and slot.platform == "instagram"
                    and slot.device_id == device.id and device.provider_ref == pad_code
                    and slot.android_user_id == bound_user and slot.package_name == bound_package
                )
                if copy_for_takeover:
                    takeover_slot_id = slot.id
        error_code = error_message = None
        try:
            async with asyncio.timeout(240), vmos_tiktok.client() as vmos:
                if copy_for_takeover:
                    from app.services.vmos_android_profiles import open_profile
                    await open_profile(vmos, pad_code, bound_user, bound_package)
                    error_code = "INSTAGRAM_SECURITY_CHALLENGE"
                    error_message = "Открыта назначенная копия Instagram для ручной проверки. Вход в аккаунт ещё не подтверждён."
                else:
                    await InstagramPhone(vmos, pad_code, handle,
                                         android_user_id=bound_user,**({"package_name":account.vmos_app_package} if account.vmos_app_package else {})).verify_account()
        except TimeoutError:
            error_code, error_message = "OPEN_PROFILE_TIMEOUT", "Телефон долго открывает аккаунт. Повторите открытие."
        except InstagramAccountMissing as exc:
            error_code, error_message = "ACCOUNT_NOT_ON_DEVICE", str(exc)
        except InstagramSecurityChallenge as exc:
            error_code, error_message = "INSTAGRAM_SECURITY_CHALLENGE", str(exc)
        except Exception as exc:  # noqa: BLE001 — a VMOS outage is not a logout
            logger.bind(module="vmos").warning("Open Instagram account {}: {}", account_id, exc)
            error_code = "PHONE_PROFILE_UNAVAILABLE"
            error_message = "Не удалось проверить Instagram на телефоне. Попробуйте ещё раз."
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            account = await session.get(Account, account_id)
            if task is None or task.status != "processing":
                return
            if account is None or (account.vmos_pad_code, account.login, account.vmos_android_user_id,
                                   account.vmos_app_package) != (pad_code, handle, bound_user, bound_package):
                error_code, error_message = "BINDING_CHANGED", "Привязка аккаунта изменилась во время открытия"
            elif copy_for_takeover:
                managed = await session.get(InstagramAccount, account_id)
                slot = await session.get(AppInstance, takeover_slot_id)
                if (not managed or managed.app_instance_id != takeover_slot_id or not slot
                        or slot.assigned_account_id != account_id or slot.android_user_id != bound_user
                        or slot.package_name != bound_package):
                    error_code, error_message = "BINDING_CHANGED", "Привязка копии изменилась во время открытия"
            manual_view = (error_code == "INSTAGRAM_SECURITY_CHALLENGE"
                           and bound_user is not None and bound_user > 0)
            task.status = "uncertain" if manual_view else "failed" if error_code else "success"
            task.phase = "verification_required" if manual_view else "verified" if not error_code else None
            task.error_code = error_code
            task.error_message = error_message
            if account is not None and not error_code and account.vmos_android_user_id is None:
                account.vmos_android_user_id = 0
            task.finished_at = datetime.now(UTC)
            if not error_code:
                await hold_verified_profile(session, task, account)
            elif manual_view:
                await hold_verified_profile(session, task, account, verified=False)
            await session.commit()
        if error_code == "ACCOUNT_NOT_ON_DEVICE":
            await invalidate_login(account_id, pad_code, code=error_code)
        elif error_code == "INSTAGRAM_SECURITY_CHALLENGE":
            await invalidate_login(account_id, pad_code, code="SECURITY_CHALLENGE")
        return

    matched_user: int | None = None
    error_code = "PHONE_PROFILE_UNAVAILABLE"
    error_message = "Не удалось открыть TikTok на телефоне. Попробуйте ещё раз."
    mismatch = False
    try:
        async with asyncio.timeout(240), vmos_tiktok.client() as vmos:
            package_option = {"package_name": bound_package} if bound_package else {}
            candidates = ([bound_user] if bound_user is not None
                          else await installed_profiles(vmos, pad_code, **package_option))
            if bound_user is None:
                current = await foreground_profile(vmos, pad_code, **package_option)
                if current in candidates:
                    candidates.remove(current)
                    candidates.insert(0, current)
            for user_id in candidates:
                try:
                    phone = TikTokPhone(vmos, pad_code, handle, android_user_id=user_id, **package_option)
                    if await phone.verify_account(allow_switch=False):
                        await phone.profile.back()
                    matched_user = user_id
                    break
                except (TikTokAccountMismatch, TikTokAccountMissing,
                        TikTokLoginRequired):
                    mismatch = True
            if matched_user is None and not strict_binding and bound_user in (None, 0) and 0 in candidates:
                # Existing phones can contain multiple accounts in the main
                # TikTok app. Inspect isolated copies first, then use TikTok's
                # own switcher for the legacy installation as a fallback.
                try:
                    phone = TikTokPhone(vmos, pad_code, handle, android_user_id=0, **package_option)
                    if await phone.verify_account(allow_switch=True):
                        await phone.profile.back()
                    matched_user = 0
                except (TikTokAccountMismatch, TikTokAccountMissing,
                        TikTokLoginRequired):
                    mismatch = True
            if matched_user is None:
                error_code = "ACCOUNT_NOT_ON_DEVICE"
                error_message = "Нужный аккаунт TikTok не найден на этом телефоне."
    except TimeoutError:
        error_code, error_message = "OPEN_PROFILE_TIMEOUT", "Телефон долго открывает аккаунт. Повторите открытие."
    except VMOSCloudError as exc:
        logger.bind(module="vmos").warning("Open phone account {}: {}", account_id, exc)
        if bound_user is not None and "копия TikTok" in str(exc):
            error_code = "PHONE_PROFILE_MISSING"
            error_message = "Копия TikTok для этого аккаунта больше не найдена на телефоне."
    except Exception as exc:  # noqa: BLE001 — release the reserved phone on failure
        logger.bind(module="vmos").warning("Open phone account {}: {}", account_id, exc)

    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        account = await session.get(Account, account_id)
        if task is None or task.status != "processing":
            return
        if matched_user is not None and account is not None:
            package = bound_package or "com.zhiliaoapp.musically"
            conflict = await session.scalar(select(Account.id).where(
                Account.id != account.id,
                Account.vmos_pad_code == pad_code,
                Account.vmos_android_user_id == matched_user,
                Account.vmos_android_user_id > 0,
                or_(Account.vmos_app_package == package,
                    (Account.vmos_app_package.is_(None)) & (Account.platform == platform)),
            ))
            if (conflict is None and (account.vmos_pad_code, account.login,
                                     account.vmos_android_user_id, account.vmos_app_package)
                    == (pad_code, handle, bound_user, bound_package)):
                account.vmos_android_user_id = matched_user
                task.status = "success"
                task.phase = "verified"
            else:
                error_code = "PHONE_PROFILE_OCCUPIED" if conflict is not None else "BINDING_CHANGED"
                error_message = ("Эта копия TikTok уже привязана к другому аккаунту." if conflict is not None
                                 else "Привязка аккаунта изменилась во время открытия")
                task.status = "failed"
        else:
            task.status = "failed"
        if task.status == "failed":
            task.error_code = error_code
            task.error_message = error_message
        task.finished_at = datetime.now(UTC)
        if task.status == "success":
            await hold_verified_profile(session, task, account)
        await session.commit()
    if (task.status == "failed" and bound_user is not None and
            (mismatch or error_code == "PHONE_PROFILE_MISSING")):
        await invalidate_login(account_id, pad_code, code="ACCOUNT_NOT_ON_DEVICE")


async def publication_has_phone_priority(session, pad_code: str, deadline: datetime) -> bool:
    """Active sends come first; due result checks precede new uploads."""
    rows = (await session.execute(select(Post, Account).join(
        Account, Post.account_id == Account.id).where(
        Account.vmos_pad_code == pad_code,
        Account.publish_via == PublishVia.vmos,
        Post.status.in_((PostStatus.scheduled, PostStatus.publishing)),
        Post.scheduled_time <= deadline,
    ))).all()
    if any(post.status is PostStatus.publishing for post, _ in rows):
        return True
    from app.services.vmos_submission_evidence import review_has_phone_priority
    if await review_has_phone_priority(session, pad_code, datetime.now(UTC)):
        return False
    for post, account in rows:
        if post.status is PostStatus.publishing:
            return True
        blocked = await session.scalar(select(Post.id).join(
            VmosTask, VmosTask.post_id == Post.id).where(
            Post.account_id == account.id,
            Post.status == PostStatus.pending_review,
            Post.scheduled_time < post.scheduled_time,
            VmosTask.error_code.in_(("SUBMISSION_INCOMPLETE", "DRAFT_SAVED_ONLY", "MUSIC_RIGHTS_CONFIRMATION_REQUIRED", "PUBLIC_URL_UNAVAILABLE")),
        ).limit(1))
        if (account.status in (AccountStatus.active, AccountStatus.warming_up)
                and blocked is None
                and await has_current_login(session, account)
                and await warmup_activity.готов_публиковать(session, account)):
            return True
    return False


async def run_direct_warmup(task_id: int, video_count: int = 30,
                            *, duration_seconds: int | None = None) -> None:
    """Run and record a session only after the full time and account check."""
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is None or task.status != "processing":
            return
        account = await session.get(Account, task.account_id)
        if account is None:
            task.status = "failed"
            task.finished_at = datetime.now(UTC)
            await session.commit()
            return
        handle, pad_code, account_id = account.login, task.pad_code, account.id
        profile = account_app_options(account)
    try:
        async def post_is_due() -> bool:
            async with SessionMaker() as session:
                return await publication_has_phone_priority(
                    session, pad_code, datetime.now(UTC) + timedelta(minutes=5))

        async def warmup_started(started: datetime, duration: int) -> None:
            async with SessionMaker() as session:
                current = await session.get(VmosTask, task_id)
                if current is not None and current.status == "processing":
                    current.result_json = {**(current.result_json or {}),
                        "planned_duration_seconds": duration, "warmup_started_at": started.isoformat(),
                        # Leave an allowance for the final native profile check;
                        # the estimate never releases the real phone lock.
                        "estimated_finish_at": (started+timedelta(seconds=duration+90)).isoformat()}
                    await session.commit()

        async with vmos_tiktok.client() as vmos:
            elapsed, watched, copied = await TikTokPhone(
                vmos, pad_code, handle, **profile).warmup(
                video_count=video_count, duration_seconds=duration_seconds,
                stop_if=post_is_due, on_started=warmup_started,
            )
    except Exception as exc:  # noqa: BLE001 — background tasks must release the phone
        login_missing = isinstance(exc, (TikTokLoginRequired, TikTokAccountMissing))
        if login_missing:
            await invalidate_login(account_id, pad_code,
                                   code=("ACCOUNT_NOT_ON_DEVICE" if isinstance(exc, TikTokAccountMissing)
                                         else "LOGIN_REQUIRED"))
        logger.bind(module="vmos").warning(f"Direct warmup {task_id}: {exc}")
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            if task is not None and task.status == "processing":
                task.status = "cancelled" if isinstance(exc, WarmupInterrupted) else "failed"
                if isinstance(exc, WarmupInterrupted):
                    task.error_code = "POST_PRIORITY"
                    task.error_message = "Заход остановлен перед запланированной публикацией."
                elif login_missing:
                    task.error_code = "LOGIN_REQUIRED"
                    task.error_message = ("Нужный TikTok-аккаунт не найден на телефоне."
                                          if isinstance(exc, TikTokAccountMissing) else
                                          "TikTok запросил повторный вход на телефоне.")
                else:
                    task.error_code = "WARMUP_FAILED"
                    task.error_message = "Не удалось завершить сеанс прогрева на телефоне. Проверьте TikTok и повторите."
                task.finished_at = datetime.now(UTC)
                await session.commit()
        return
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is None or task.status != "processing":
            return
        session.add(WarmupAction(
            account_id=account_id, kind=WarmupKind.session,
            target=f"vmos:{task_id}", seconds=elapsed,
            details=f"TikTok phone: {watched} videos, {copied} video links copied",
        ))
        task.status = "success"
        task.finished_at = datetime.now(UTC)
        await session.commit()


async def refresh_one(vmos: VMOSCloudClient, task_id: int) -> VmosTask | None:
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        if task is None or task.status in TERMINAL:
            return task
        row = await vmos.flow_status(task_id)
        if row.get("deviceId") != task.pad_code:
            logger.bind(module="vmos").warning(f"VMOS task {task_id} belongs to another device")
            task.status = "failed"
        else:
            task.status = str(row.get("status") or "pending")
        if task.status == "success" and task.operation == "login":
            account = await session.get(Account, task.account_id)
            try:
                if account is None:
                    raise VMOSCloudError("Аккаунт удалён")
                profile = account_app_options(account)
                await TikTokPhone(vmos, task.pad_code, account.login,
                                  **profile).verify_account()
            except Exception:
                task.status = "failed"
                task.error_code = "LOGIN_NOT_VERIFIED"
                task.error_message = "Сценарий завершился, но нужный профиль TikTok не подтвердился на телефоне."
        if task.status in TERMINAL:
            task.finished_at = datetime.now(UTC)
            if task.status == "success" and task.operation == "warmup":
                marker = f"vmos:{task.id}"
                exists = await session.scalar(select(WarmupAction.id).where(
                    WarmupAction.account_id == task.account_id,
                    WarmupAction.kind == WarmupKind.session,
                    WarmupAction.target == marker,
                ).limit(1))
                if exists is None:
                    session.add(WarmupAction(account_id=task.account_id,
                                             kind=WarmupKind.session,
                                             target=marker, seconds=0,
                                             details="VMOS"))
        await session.commit()
        return task


async def scan_pending() -> None:
    async with SessionMaker() as session:
        if await expire_live_controls(session):
            await session.commit()
        # Direct phone requests normally finish within their HTTP request. If
        # the app restarts mid-request, release the phone after a bounded gap.
        stale = list(await session.scalars(select(VmosTask).where(
            VmosTask.operation.in_(DIRECT),
            VmosTask.status.not_in(TERMINAL),
            VmosTask.created_at < datetime.now(UTC) - timedelta(minutes=25),
        )))
        for task in stale:
            if task.operation == "profile_direct":
                if (datetime.now(UTC) - profile_progress_at(task) < timedelta(minutes=12)
                        and datetime.now(UTC) - _utc(task.created_at) < timedelta(minutes=45)):
                    continue
                fail_profile_timeout(task)
                continue
            task.status = "uncertain" if task.operation == "publish_direct" else "failed"
            if task.operation == "publish_direct":
                proof = (task.result_json or {}).get("phone_review_proof") or {}
                if proof.get("source_selected") and not proof.get("submit_completed"):
                    task.error_code = "SUBMISSION_INCOMPLETE"
                    task.error_message = "Отправка прервана до подтверждения TikTok. Сохранён последний этап; повторная загрузка остановлена."
            task.finished_at = datetime.now(UTC)
        if stale:
            await session.commit()
        ids = list(await session.scalars(select(VmosTask.id).where(
            VmosTask.status.not_in(TERMINAL),
            VmosTask.operation.not_in(DIRECT),
        ).limit(100)))
    if not ids:
        return
    try:
        async with vmos_tiktok.client() as vmos:
            for task_id in ids:
                try:
                    await refresh_one(vmos, task_id)
                except VMOSCloudError as exc:
                    logger.bind(module="vmos").warning(f"VMOS task {task_id}: {exc}")
    except ValueError as exc:
        logger.bind(module="vmos").warning(str(exc))


async def scan_phone_sessions() -> None:
    """Refresh old phone evidence while devices are idle; no browser is needed."""
    async with SessionMaker() as session:
        accounts = list(await session.scalars(select(Account).where(
            Account.platform == Platform.tiktok,
            Account.publish_via == PublishVia.vmos,
            Account.status.in_((AccountStatus.active, AccountStatus.warming_up)),
            Account.vmos_pad_code.is_not(None),
        )))
    now = datetime.now(UTC)
    for account in accounts:
        try:
            async with SessionMaker() as session:
                fresh = await session.get(Account, account.id)
                if fresh is None:
                    continue
                latest = await session.scalar(select(VmosTask).where(
                    VmosTask.account_id == account.id,
                    VmosTask.pad_code == account.vmos_pad_code,
                    VmosTask.operation == "session_check",
                ).order_by(VmosTask.created_at.desc()).limit(1))
                if not await has_current_login(session, fresh) and not (
                    latest is not None and latest.error_code == "PHONE_CHECK_UNAVAILABLE"
                    and (fresh.vmos_manual_login_verified_at is not None or
                         await session.scalar(select(VmosTask.id).where(
                             VmosTask.account_id == account.id,
                             VmosTask.operation.in_(("login", "login_email")),
                             VmosTask.status == "success",
                         ).limit(1)) is not None)
                ):
                    continue
                if latest is not None:
                    age = now - _utc(latest.created_at)
                    if age < (timedelta(hours=6) if latest.status == "success"
                              else timedelta(hours=1)):
                        continue
                due = await session.scalar(select(Post.id).where(
                    Post.account_id == Account.id,
                    Account.vmos_pad_code == account.vmos_pad_code,
                    Account.publish_via == PublishVia.vmos,
                    Post.status.in_((PostStatus.scheduled, PostStatus.publishing)),
                    Post.scheduled_time >= now - timedelta(minutes=5),
                    Post.scheduled_time <= now + timedelta(minutes=30),
                ).limit(1))
                if due is not None:
                    continue
            await check_phone_account(account.id)
        except VMOSCloudError as exc:
            # A busy or temporarily unavailable phone must not become a ban.
            logger.bind(module="vmos").warning("Phone session scan {}: {}", account.id, exc)


async def schedule_warmup() -> None:
    """Start mobile sessions independently of posts, after a verified login flow."""
    if not settings.vmos_warmup_enabled:
        return
    async with SessionMaker() as session:
        accounts = list(await session.scalars(select(Account).where(
            Account.platform == Platform.tiktok,
            Account.publish_via == PublishVia.vmos,
            Account.status.in_((AccountStatus.warming_up, AccountStatus.active)),
            Account.vmos_pad_code.is_not(None),
        )))
    now = datetime.now(UTC)
    from app.services.vmos_profile_queue import waiting_on_phone
    for account in accounts:
        try:
            if waiting_on_phone(account.vmos_pad_code):
                continue
            if warmup_activity.тихий_час(account, now):
                continue
            async with SessionMaker() as session:
                if not await has_current_login(session, account):
                    continue
                busy = await session.scalar(select(VmosTask.id).where(
                    VmosTask.pad_code == account.vmos_pad_code,
                    VmosTask.status.not_in(TERMINAL),
                ).limit(1))
                if busy is not None:
                    continue
                publishing = await session.scalar(select(Post.id).where(
                    Post.account_id == Account.id,
                    Account.vmos_pad_code == account.vmos_pad_code,
                    Account.publish_via == PublishVia.vmos,
                    Post.status == PostStatus.publishing,
                ).limit(1))
                if publishing is not None:
                    continue
                if await publication_has_phone_priority(
                        session, account.vmos_pad_code, now + timedelta(minutes=30)):
                    continue
                from app.services.vmos_submission_evidence import review_has_phone_priority
                if await review_has_phone_priority(session, account.vmos_pad_code, now):
                    continue
                since = now - timedelta(hours=24)
                done = await session.scalar(select(func.count()).select_from(WarmupAction).where(
                    WarmupAction.account_id == account.id,
                    WarmupAction.kind == WarmupKind.session,
                    WarmupAction.target.like("vmos:%"),
                    WarmupAction.created_at >= since,
                )) or 0
                if done >= warmup_activity.цель_сеансов(account, now):
                    continue
                last = await session.scalar(select(func.max(VmosTask.finished_at)).where(
                    VmosTask.account_id == account.id,
                    VmosTask.operation.in_(("warmup", "warmup_direct")),
                    VmosTask.status == "success",
                ))
                if last is not None:
                    last = last if last.tzinfo else last.replace(tzinfo=UTC)
                    if now - last < timedelta(hours=2):
                        continue
            if random.random() >= warmup_activity.ШАНС_ЗАХОДА:
                continue
            async with SessionMaker() as session:
                task_id = direct_task_id()
                await reserve_phone(session, VmosTask(
                    id=task_id, account_id=account.id,
                    pad_code=account.vmos_pad_code,
                    operation="warmup_direct", status="processing",
                ))
            await run_direct_warmup(task_id, random.randint(20, 40))
        except (VMOSCloudError, ValueError) as exc:
            logger.bind(module="vmos").warning(f"Mobile warmup {account.id}: {exc}")
