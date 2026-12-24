"""Dispatch one TikTok post to the bound VMOS phone.

The flow completion is not interpreted as a public post. Posting remains in
pending_review until the output can be independently confirmed.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import hashlib
from pathlib import Path
import re
from uuid import UUID

from loguru import logger
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account as StoredAccount, Platform, VmosTask, Post, Video
from app.services import templating, vmos_tiktok, vmos_tasks
from app.services.vmos_avatar_transfer import mint_video_token
from app.services.vmos_phone_tiktok import (PhonePublishUncertain, PhoneSubmissionIncomplete,
                                           MusicRightsRequired, TikTokLoginRequired, TikTokPhone)
from app.services.vmos_phone_instagram import (InstagramAccountMissing,
                                               InstagramPhone,
                                               InstagramPublishUncertain)
from app.services.vmos_profile_phone import TikTokAccountMissing
from app.services.publisher import Account, ErrorKind, PublishError, PublishResult
from app.services.vmos_cloud import (MediaProviderUnavailable, VMOSCloudError, VMOSScreenUnavailable,
                                     media_provider_unavailable)
from app.services.vmos_video import is_mp4_video, prepare_clone_video, prepare_publication_mp4
from app.services.vmos_android_profiles import account_app_options


LARGE_VIDEO_TRANSFER_BYTES = 10 * 1024 * 1024


class PhoneConnectionDeferred(PublishError):
    """An infrastructure wait before staging, outside the publication budget."""

    def __init__(self):
        super().__init__(ErrorKind.timeout,
                         "Ожидается связь с телефоном. Очередь перенесена с сохранением интервалов.")


class PhoneBusyDeferred(PhoneConnectionDeferred):
    """Another owner won the device between precheck and reservation."""

    waiting_for_resource = True

    def __init__(self):
        PublishError.__init__(self, ErrorKind.timeout,
            "Телефон занят другой задачей. Очередь перенесена с сохранением интервалов.")


async def _transfer_source(vmos, pad_code: str, video_path: Path, signed_url: str,
                           filename: str, expected_size: int, expected_sha256: str) -> None:
    """A failed upload to vendor storage must not discard a valid local file.

    The fallback only follows the storage upload, before any transfer to the
    device or gallery action. The existing receiver verifies the full file.
    A phone transfer with an unknown outcome is never repeated here.
    """
    transfer_url = signed_url
    if expected_size >= LARGE_VIDEO_TRANSFER_BYTES:
        try:
            transfer_url = await vmos.upload_file(video_path, filename=filename)
        except VMOSCloudError:
            logger.bind(module="vmos").warning(
                "Хранилище VMOS недоступно; используем подписанную ссылку Nerra")
    await vmos.push_video_url(pad_code, transfer_url, filename,
                              expected_size=expected_size, expected_sha256=expected_sha256)


def validate_phone_caption(caption: str) -> None:
    if templating.hashtag_count(caption) > templating.TIKTOK_APP_HASHTAG_LIMIT:
        raise PublishError(
            ErrorKind.rejected,
            "TikTok на этом телефоне принимает не более 5 хэштегов. "
            "Уберите лишние теги из подписи перед публикацией.",
        )


def _completed_video_filename(media_rows: str, post_id: int, expected_size: int) -> str | None:
    """Reuse a transfer that completed after the previous dispatch timed out."""
    pattern = rf"_display_name=(autopost-{post_id}-[1-9][0-9]*\.mp4), _size={expected_size}(?:\s|$)"
    newest_row = media_rows.splitlines()[0] if media_rows else ""
    match = re.search(pattern, newest_row)
    return match.group(1) if match else None


def _phone_evidence(phone, account, video) -> dict:
    result = {}
    if phone is not None:
        transport = getattr(getattr(phone, "vmos", None), "last_screenshot_info", None)
        if isinstance(transport, dict):
            result["screen_transport"] = transport
        if phone.candidate_video_url:
            result["candidate_url"] = phone.candidate_video_url
        proof = getattr(phone, "phone_review_proof", None)
        if proof:
            result["phone_review_proof"] = {**proof,
                "source_id": str(video.id) if video else None,
                "account_id": str(account.id), "android_user_id": account.vmos_android_user_id}
    return result


async def _record_publish_progress(task_id: int, phase: str, evidence: dict) -> None:
    """Commit intent before any irreversible command; retain evidence without a URL."""
    try:
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id, with_for_update=True)
            if task is None or task.status != "processing":
                raise VMOSCloudError("Задача публикации больше не владеет телефоном")
            now = datetime.now(UTC).isoformat()
            data = task.result_json or {}
            history = [*(data.get("progress_history") or []), {"phase": phase, "at": now}][-30:]
            task.phase = phase
            task.result_json = {**data, **evidence, "progress_at": now, "progress_history": history}
            await session.commit()
    except Exception:
        raise VMOSCloudError("Не удалось сохранить этап публикации; действие на телефоне остановлено") from None


async def _verify_phone_before_transfer(phone: TikTokPhone | InstagramPhone) -> None:
    """Recover a stale TikTok screen, while still requiring exact identity proof."""
    if isinstance(phone, TikTokPhone):
        await phone._allow_publish_permissions()
    for attempt in range(3):
        try:
            await phone.verify_account()
            return
        except VMOSCloudError as exc:
            from app.services.vmos_native_identity import NativeScreenReadUnavailable
            if (isinstance(phone, InstagramPhone) and attempt == 0
                    and isinstance(exc, NativeScreenReadUnavailable) and exc.reason == "busy"):
                # UIAutomator returns success without an XML file while Reels
                # keeps animating. Navigate once, then redo the full identity
                # check before any source transfer or publication action.
                await phone._recover_busy_native_profile()
                continue
            if (isinstance(phone, TikTokPhone) and phone.android_user_id is not None
                    and str(exc) == "На телефоне не открыт TikTok" and attempt < 2
                    and callable(getattr(phone.vmos, "phone_command", None))):
                focus = await phone.vmos.phone_command(
                    phone.pad_code, "dumpsys activity activities | grep topResumedActivity | tail -1")
                launcher = (rf"\bu{phone.android_user_id} "
                            + r"com\.android\.(?:mxLauncher3|launcher3)/com\.android\.launcher3\.Launcher\b")
                if isinstance(focus, str) and re.search(launcher, focus):
                    # Closing SAA's restored picker can finish TikTok's last
                    # activity. verify_account reopens only the assigned copy.
                    await asyncio.sleep(1)
                    continue
            if (not isinstance(phone, TikTokPhone) or
                    str(exc) != "Не удалось распознать нужный профиль TikTok" or
                    attempt == 2):
                raise
            await phone.profile.back()
            await asyncio.sleep(2)


def _music_rights_confirmed(post: Post | None, video: Video | None,
                            account_id: UUID, *, account: StoredAccount | None = None) -> bool:
    if post is None or post.account_id != account_id:
        return False
    # A publication can override an account default, including withdrawing it.
    data = post.stats_json or {}
    if "music_rights_confirmed" in data:
        return data["music_rights_confirmed"] is True
    if video and (video.structure_json or {}).get("music_rights_confirmed") is True:
        return True
    if account is None or account.id != account_id:
        return False
    policy = (account.classification_json or {}).get("publication_music_rights")
    # This is an explicit owner's statement, never an inferred licence or a
    # global switch that could grant approval to unrelated accounts.
    return bool(isinstance(policy, dict)
                and policy.get("confirmed") is True
                and policy.get("auto_confirm") is True
                and policy.get("source") == "operator_explicit_instruction"
                and policy.get("confirmed_by_user_id") == str(account.user_id))


async def publish(account: Account, video_path: Path,
                  caption: str) -> tuple[PublishResult, dict]:
    if not settings.vmos_publishing_enabled:
        raise PublishError(ErrorKind.rejected, "Публикация через VMOS пока выключена")
    if not account.vmos_pad_code or account.post_id is None:
        raise PublishError(ErrorKind.rejected, "У аккаунта не привязан телефон VMOS")
    if not await is_mp4_video(video_path):
        try:
            video_path = await prepare_publication_mp4(
                video_path, post_id=account.post_id, account_id=account.id,
            )
        except VMOSCloudError as exc:
            raise PublishError(ErrorKind.rejected, str(exc)) from None
    async with SessionMaker() as session:
        stored_account = await session.get(StoredAccount, UUID(account.id))
        stored_post = await session.get(Post, account.post_id)
        stored_video = await session.get(Video, stored_post.video_id) if stored_post else None
        music_rights_confirmed = _music_rights_confirmed(
            stored_post, stored_video, UUID(account.id), account=stored_account,
        )
        from app.db.onboarding_models import InstagramAccount
        onboarding=await session.get(InstagramAccount,UUID(account.id))
        if onboarding and onboarding.status!="READY":
            raise PublishError(ErrorKind.rejected,"Сначала завершите Instagram onboarding и проверку сессии")
        previous = await session.scalar(select(VmosTask).where(
            VmosTask.post_id == account.post_id,
        ))
        logged_in = bool(stored_account and await vmos_tasks.has_current_login(session, stored_account))
        busy = await session.scalar(select(VmosTask.id).where(
            VmosTask.pad_code == account.vmos_pad_code,
            VmosTask.status.not_in(vmos_tasks.TERMINAL),
        ).limit(1))
    if previous is not None:
        return (PublishResult(ждёт_проверки=True,
                              внешний_id=f"vmos:{previous.id}"), {})
    if (stored_account is None or stored_account.vmos_pad_code != account.vmos_pad_code or
            not logged_in):
        raise PublishError(ErrorKind.rejected, "Вход на телефоне VMOS ещё не подтверждён")
    if stored_account.platform is Platform.tiktok:
        validate_phone_caption(caption)
    if busy is not None:
        raise PhoneBusyDeferred()
    base = settings.vmos_transfer_base_url.rstrip("/")
    if not base.startswith("https://"):
        raise PublishError(ErrorKind.rejected, "Передача видео на телефон не настроена")
    video_url = f"{base}/api/vmos/transfer/video/{mint_video_token(account.post_id, stored_account.user_id)}"

    task_id = vmos_tasks.direct_task_id()
    async with SessionMaker() as session:
        try:
            await vmos_tasks.reserve_phone(session, VmosTask(
            id=task_id, account_id=UUID(account.id),
            post_id=account.post_id, pad_code=account.vmos_pad_code,
            operation="publish_direct", status="processing",
            ))
        except VMOSCloudError:
            raise PhoneBusyDeferred() from None
    # A timed-out transfer can finish after VMOS stops polling it. Reusing the
    # filename on retry makes Android rename the copy to "(1)", so the gallery
    # guard rejects it (or could select the stale first upload). Give every
    # dispatch its own gallery filename.
    filename = f"autopost-{account.post_id}-{abs(task_id)}.mp4"
    phone: TikTokPhone | InstagramPhone | None = None
    try:
        async with vmos_tiktok.client() as vmos:
            profile = account_app_options(stored_account)
            phone_type = (InstagramPhone if stored_account.platform is Platform.instagram
                          else TikTokPhone)
            phone = phone_type(
                vmos, account.vmos_pad_code, account.login, **profile,
            )
            await _record_publish_progress(task_id, "checking_phone", {})
            await _verify_phone_before_transfer(phone)
            expected_size = video_path.stat().st_size
            with video_path.open("rb") as source:
                expected_sha256 = hashlib.file_digest(source, "sha256").hexdigest()
            try:
                media_rows = await vmos.phone_command(
                    account.vmos_pad_code,
                    "content query --uri content://media/external/video/media "
                    "--projection _id:_display_name:_size --sort '_id DESC' | head -n 1",
                )
                existing = (None if media_provider_unavailable(media_rows) else
                            _completed_video_filename(media_rows, account.post_id, expected_size))
            except VMOSCloudError:
                existing = None
            if existing is None:
                try:
                    candidates = await vmos.phone_command(
                        account.vmos_pad_code,
                        "ls -t /sdcard/DCIM/autopost-*.mp4 2>/dev/null | head -n 1",
                    )
                    candidate = Path(candidates.strip().splitlines()[0]).name if candidates.strip() else ""
                    if (re.fullmatch(rf"autopost-{account.post_id}-[1-9][0-9]*\.mp4", candidate)
                            and await vmos.phone_video_matches(account.vmos_pad_code, candidate,
                                                               expected_size, expected_sha256)):
                        existing = candidate
                except VMOSCloudError:
                    pass
            elif not await vmos.phone_video_matches(account.vmos_pad_code, existing,
                                                    expected_size, expected_sha256):
                existing = None
            if existing:
                filename = existing
            else:
                await _record_publish_progress(task_id, "transferring_source", {})
                await _transfer_source(vmos, account.vmos_pad_code, video_path, video_url,
                                       filename, expected_size, expected_sha256)
            if stored_account.platform is Platform.tiktok and profile.get("android_user_id") is not None:
                await prepare_clone_video(
                    vmos, account.vmos_pad_code, filename,
                    android_user_id=profile["android_user_id"],
                    package_name=profile.get("package_name") or "com.zhiliaoapp.musically",
                    expected_sha256=expected_sha256,
                )
            phone = phone_type(vmos, account.vmos_pad_code, account.login,
                              expected_video_size=expected_size,
                              expected_video_sha256=expected_sha256,
                              **({"music_rights_confirmed": music_rights_confirmed}
                                 if stored_account.platform is Platform.tiktok else {}),
                              **profile)
            if isinstance(phone, (TikTokPhone, InstagramPhone)):
                async def progress(phase, proof):
                    await _record_publish_progress(task_id, phase,
                        _phone_evidence(phone, stored_account, stored_video))
                phone.on_publish_progress = progress
            url = await phone.publish(
                filename=filename, caption=caption,
            )
    except (PhonePublishUncertain, InstagramPublishUncertain) as exc:
        cause = exc.__cause__ or exc
        reason = f"{type(cause).__name__}: {cause}"[:300]
        restricted = bool(getattr(phone, "phone_review_proof", {}).get("platform_posting_restricted"))
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            task.status = "failed" if restricted else "uncertain"
            task.phase = ("music_rights_confirmation" if isinstance(exc, MusicRightsRequired)
                          else (getattr(phone, "phone_review_proof", {}) or {}).get("publish_phase")
                          or "confirming_publication")
            task.error_code = ("ACCOUNT_POSTING_RESTRICTED" if restricted else
                               "MUSIC_RIGHTS_CONFIRMATION_REQUIRED" if isinstance(exc, MusicRightsRequired)
                               else "SUBMISSION_INCOMPLETE" if (isinstance(exc, PhoneSubmissionIncomplete) or
                                   bool(getattr(phone, "phone_review_proof", {}).get("source_selected")
                                        and not getattr(phone, "phone_review_proof", {}).get("submit_completed")))
                               else "PUBLICATION_UNCONFIRMED")
            task.error_message = reason
            task.result_json = {**(task.result_json or {}), **_phone_evidence(phone, stored_account, stored_video)}
            task.finished_at = datetime.now(UTC)
            await session.commit()
        logger.bind(module="vmos").warning(
            "Публикация {} на телефоне не подтверждена: {}", account.post_id, reason,
        )
        if restricted:
            raise PublishError(ErrorKind.challenge,
                               "TikTok временно запретил публикации из-за нарушений Правил сообщества. "
                               "Аккаунт и его очередь приостановлены; автоматических повторов нет.") from None
        return (PublishResult(ждёт_проверки=True, внешний_id=f"vmos:{task_id}"), {})
    except (VMOSCloudError, ValueError, OSError) as exc:
        # The phone code raises PhonePublishUncertain for every error after
        # tapping Publish. Earlier errors are safe to retry.
        async with SessionMaker() as session:
            task = await session.get(VmosTask, task_id)
            proof = getattr(phone, "phone_review_proof", {}) or {}
            persisted = (task.result_json or {}).get("phone_review_proof", {}) or {}
            staged = any(proof.get(key) or persisted.get(key) for key in
                         ("source_selected", "submit_intent", "publish_tap_acknowledged", "submit_completed"))
            deferred = isinstance(exc, VMOSScreenUnavailable) and not staged
            task.result_json = {**(task.result_json or {}), **_phone_evidence(phone, stored_account, stored_video),
                                "original_post_id": account.post_id,
                                # Keep the failing step without copying provider
                                # exception text, signed URLs or credentials.
                                "failure_details": {"phase": task.phase,
                                                    "error_type": type(exc).__name__}}
            task.status = "uncertain" if staged else "failed"
            task.error_code = ("SUBMISSION_INCOMPLETE" if staged else
                               "SCREEN_UNAVAILABLE" if deferred else "PRE_SUBMIT_FAILED")
            task.error_message = "Подготовка ролика остановлена; сохранён последний этап, повторная отправка не запускалась."
            task.finished_at = datetime.now(UTC)
            if not staged:
                # Preserve the failed attempt, while allowing the existing
                # pre-submit retry policy to reserve a new unique post slot.
                task.post_id = None
            await session.commit()
        if staged:
            return (PublishResult(ждёт_проверки=True, внешний_id=f"vmos:{task_id}"), {})
        if deferred:
            raise PhoneConnectionDeferred() from None
        if isinstance(exc, (TikTokLoginRequired, TikTokAccountMissing,
                            InstagramAccountMissing)):
            await vmos_tasks.invalidate_login(
                UUID(account.id), account.vmos_pad_code,
                code=("ACCOUNT_NOT_ON_DEVICE" if isinstance(exc, (TikTokAccountMissing,
                                                                   InstagramAccountMissing))
                      else "LOGIN_REQUIRED"),
            )
        raise PublishError(
            ErrorKind.rejected if isinstance(exc, (TikTokLoginRequired, TikTokAccountMissing,
                                                    InstagramAccountMissing,
                                                    MediaProviderUnavailable))
            else ErrorKind.timeout,
            f"Публикация на телефоне не началась: {exc}",
        ) from None
    async with SessionMaker() as session:
        task = await session.get(VmosTask, task_id)
        task.status = "success" if url else "uncertain"
        task.phase = "public_url_verified" if url else "confirming_publication"
        task.result_json = {**(task.result_json or {}), **_phone_evidence(phone, stored_account, stored_video)}
        if url:
            task.result_json = {**task.result_json, "post_url": url}
        else:
            task.error_code = "PUBLIC_URL_UNAVAILABLE"
            task.error_message = "Ссылка на публичный ролик пока не подтверждена. Проверьте публикацию в приложении и подтвердите её ссылкой."
        task.finished_at = datetime.now(UTC)
        await session.commit()
    if not url:
        logger.bind(module="vmos").warning(
            "Публикация {} на телефоне завершилась без публичной ссылки", account.post_id,
        )
    return (PublishResult(post_url=url, ждёт_проверки=not bool(url),
                          внешний_id=f"vmos:{task_id}"), {})
