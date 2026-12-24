"""Bounded, read-only reconciliation of mobile sends; never uploads a video."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import re

from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, NotificationKind, Platform, Post, PostStatus, VmosTask
from app.services import vmos_tasks, vmos_tiktok
from app.services.vmos_android_profiles import account_app_options
from app.services.onboarding_network import publication_network_unavailable
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_cloud import VMOSCloudError
from app.services.tiktok_publisher import public_video_detail
from app.services.creative_mining_audit import record_published_event
from app.services.notifications import notify

CHECK_INTERVAL = timedelta(minutes=5)
MAX_PHONE_ATTEMPTS = 3
MAX_PUBLIC_WAIT = timedelta(hours=24)
PHONE_TIMEOUT = 420
REMOTE_COMMAND_DRAIN = 180
MAX_RECORDED_PROCESSING_DELAY = timedelta(minutes=30)


async def _recorded_media_time_matches(session, post, job, proof: dict, number: str) -> bool:
    """A delayed platform ID requires an explicit, stronger source inspection."""
    created = datetime.fromtimestamp(int(number) >> 32, UTC)
    if _utc(job.created_at)-timedelta(minutes=2) <= created <= _utc(job.finished_at)+timedelta(minutes=2):
        return True
    old = (job.result_json or {}).get("phone_review_proof") or {}
    visual = proof.get("source_visual_evidence") or {}
    try:
        submitted = _utc(datetime.fromisoformat(old.get("posted_after", "")))
    except (TypeError, ValueError):
        return False
    if (proof.get("delayed_processing_review") is not True
            or proof.get("caption_readback_verified") is not True
            or re.sub(r"\s+", " ", str(proof.get("caption_readback", ""))).strip()
               != re.sub(r"\s+", " ", post.caption or "").strip()
            or proof.get("source_visual_verified") is not True
            or not isinstance(visual, dict) or visual.get("source_id") != str(post.video_id)
            or not visual.get("source_sha256") or visual.get("source_sha256") != old.get("source_sha256")
            or not all(old.get(k) is True for k in ("submit_intent", "publish_tap_acknowledged"))
            or not _utc(job.created_at) <= submitted <= _utc(job.finished_at)
            or not submitted <= created <= min(submitted + MAX_RECORDED_PROCESSING_DELAY,
                                                datetime.now(UTC) + timedelta(minutes=2))):
        return False
    later = await session.scalars(select(VmosTask).where(
        VmosTask.account_id == post.account_id, VmosTask.id != job.id,
        VmosTask.operation == "publish_direct", VmosTask.created_at > job.created_at,
    ))
    for task in later:
        # A send started well after this media already existed cannot be its
        # origin. Keep a clock-skew margin and reject intervening submissions.
        if _utc(task.created_at) > created + timedelta(minutes=2):
            continue
        data = task.result_json or {}
        checkpoints = data.get("phone_review_proof") or {}
        if any(data.get(k) or checkpoints.get(k) for k in
               ("submit_intent", "publish_tap_acknowledged", "submit_completed", "post_url", "candidate_url")):
            return False
    return True


async def _imminent_publication(session, pad_code: str, now: datetime) -> bool:
    """Only runnable sends take priority over read-only result reconciliation."""
    return await vmos_tasks.publication_has_phone_priority(
        session, pad_code, now + timedelta(minutes=10))


async def confirm_recorded_phone_review(session, post: Post, account: Account, url: str) -> None:
    """Explicit operator confirmation backed by a stored inspection, not HTTP proof."""
    from app.core.errors import Invalid
    from app.core.logging import db_log
    proof = (post.stats_json or {}).get("manual_publication_reconciliation") or {}
    number = _candidate(url, account.login)
    job = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id).with_for_update())
    try:
        checked = _utc(datetime.fromisoformat(proof.get("checked_at", "")))
    except (AttributeError, TypeError, ValueError):
        checked = datetime.min.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    if (post.status is not PostStatus.pending_review or account.platform is not Platform.tiktok
            or not (post.external_ref or "").startswith("vmos:") or number is None
            or not isinstance(proof, dict) or proof.get("result") != "OWNER_PROFILE_MATCH"
            or proof.get("candidate_url") != url or proof.get("matched_account") != account.login
            or proof.get("android_user_id") != account.vmos_android_user_id
            or proof.get("source_id") != str(post.video_id)
            or not all(proof.get(key) is True for key in
                       ("owner_handle_verified", "public_grid_verified", "source_match_verified",
                        "caption_verified", "audience_everyone_verified"))
            or not now - timedelta(hours=24) <= checked <= now
            or job is None or job.status not in vmos_tasks.TERMINAL
            or job.error_code == "MUSIC_RIGHTS_CONFIRMATION_REQUIRED" or job.finished_at is None
            or checked < _utc(job.finished_at)
            or not await _recorded_media_time_matches(session, post, job, proof, number)):
        raise Invalid("Нет полной сохранённой сверки этого ролика на назначенном телефоне", "PHONE_REVIEW_REQUIRED")
    occupied = await session.scalar(select(Post.id).where(Post.post_url == url, Post.id != post.id).limit(1))
    if occupied is not None:
        raise Invalid("Эта ссылка уже привязана к другой публикации", "POST_URL_IN_USE")
    post.status = PostStatus.published
    post.post_url = url
    _state(post, "verified_phone", "Публикация подтверждена сверкой в приложении TikTok.", now,
           confirmation_source="recorded_phone_review", public_page_verified=False)
    # Preserve the original send timestamps and the distinction from web verification.
    job.status = "success";job.phase = "phone_review_confirmed"
    job.error_code = job.error_message = None
    job.result_json = {**(job.result_json or {}), "post_url": url,
                       "confirmation_source": "recorded_phone_review", "public_page_verified": False}
    await record_published_event(session, post)
    await db_log(session, "INFO", "posting", f"Post {post.id} confirmed by recorded phone inspection; web-page verification remains unavailable.", account_id=account.id)
    await notify(session, account.user_id, NotificationKind.success,
                 "Публикация подтверждена на телефоне", f"{account.login}: {url}", account_id=account.id)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _review(post: Post) -> dict:
    value = (post.stats_json or {}).get("publication_confirmation")
    return dict(value) if isinstance(value, dict) else {}


def _due(review: dict, now: datetime) -> bool:
    if review.get("state") in {"manual_review", "submission_incomplete", "verified", "verified_phone"}:
        return False
    try:
        return _utc(datetime.fromisoformat(review["next_check_at"])) <= now
    except (KeyError, TypeError, ValueError):
        return True


def _state(post: Post, state: str, message: str, now: datetime, **extra) -> None:
    review = {**_review(post), **extra, "state": state, "message": message,
              "last_checked_at": now.isoformat(),
              "next_check_at": None if state in {"manual_review", "submission_incomplete", "verified", "verified_phone"}
              else (now + CHECK_INTERVAL).isoformat()}
    post.stats_json = {**(post.stats_json or {}), "publication_confirmation": review}
    post.error_message = None if state in {"verified", "verified_phone"} else message


def _candidate(url: str | None, login: str) -> str | None:
    match = re.fullmatch(r"https://www\.tiktok\.com/@([A-Za-z0-9._]+)/video/(\d{15,20})", url or "")
    return match[2] if match and match[1].casefold() == login.casefold() else None


async def _confirm_authorized_phone_result(session, post, account, mobile, url, now) -> bool:
    """Join a recovered link with the same send's existing complete inspection."""
    number = _candidate(url, account.login)
    policy = (post.stats_json or {}).get("authorized_phone_review_retry") or {}
    proof = (mobile.result_json or {}).get("phone_review_proof") or {}
    if (not number or mobile.status not in {"success", "uncertain"}
            or mobile.finished_at is None
            or not _utc(mobile.created_at)-timedelta(minutes=2)
                   <= datetime.fromtimestamp(int(number) >> 32, UTC)
                   <= _utc(mobile.finished_at)+timedelta(minutes=2)
            or not isinstance(policy, dict) or not isinstance(proof, dict)
            or policy.get("source_id") != str(post.video_id)
            or policy.get("account_id") != str(account.id)
            or policy.get("operator_requested") is not True
            or proof.get("source_id") != str(post.video_id)
            or proof.get("account_id") != str(account.id)
            or proof.get("android_user_id") != account.vmos_android_user_id
            or proof.get("candidate_url") != url or not proof.get("source_sha256")
            or not all(proof.get(key) is True for key in
                       ("submit_completed", "owner_handle_verified", "public_grid_verified",
                        "source_match_verified", "caption_verified", "audience_everyone_verified"))):
        return False
    if await session.scalar(select(Post.id).where(Post.post_url == url, Post.id != post.id).limit(1)):
        return False
    post.stats_json = {**post.stats_json, "manual_publication_reconciliation": {
        **proof, "result": "OWNER_PROFILE_MATCH", "checked_at": now.isoformat(),
        "matched_account": account.login, "review_mode": "authorized_retry_phone_checks",
        "raw_phone_checked_at": proof.get("checked_at"), "public_page_verified": False,
    }}
    await confirm_recorded_phone_review(session, post, account, url)
    return True


async def _read_link(account: Account, caption: str, started: datetime, *,
                     uncertain_submission: bool = False) -> str | None:
    phone = None
    try:
        async with asyncio.timeout(PHONE_TIMEOUT):
            async with vmos_tiktok.client() as client:
                phone = TikTokPhone(client, account.vmos_pad_code, account.login,
                                    **account_app_options(account))
                if uncertain_submission:
                    from app.services.vmos_android_profiles import open_profile
                    from app.services.vmos_phone_tiktok import read_screen
                    from app.services.vmos_submission_evidence import PhoneSubmissionStillStaged
                    await open_profile(client, account.vmos_pad_code,
                        account.vmos_android_user_id or 0, phone.package_name)
                    screen = await read_screen(client, account.vmos_pad_code)
                    focus = await client.phone_command(account.vmos_pad_code,
                        "dumpsys activity activities | grep topResumedActivity | tail -1")
                    bound = re.search(rf"\bu{account.vmos_android_user_id or 0} "
                        + re.escape(phone.package_name) + r"/", focus or "")
                    navigation = any(screen.find(label, min_y=2200) for label in ("Профиль", "Profile", "Profil")) and any(
                        screen.find(label, min_y=2200) for label in ("Главная", "Home", "Accueil"))
                    detail = (".detail.ui.DetailActivity" in (focus or "") and any(
                        screen.find(label, min_y=2100) for label in ("Просмотры", "Views", "Vues", "Узнайте, кто смотрел")))
                    if not bound or not (navigation or detail):
                        raise PhoneSubmissionStillStaged("TikTok ещё показывает форму или неизвестный экран. Повторное нажатие публикации отключено.")
                await phone._allow_publish_permissions()
                if await phone.verify_account(allow_switch=False):
                    await phone.profile.back()
                # This step reads the exact owner's URL. Public availability is
                # checked separately by review_post after persisting that URL.
                # A blocked public reader must not discard a successful copy
                # or keep the phone reserved while repeating the same probe.
                url = await phone._share_url(_utc(started), expected_caption=caption,
                                             refresh_grid=True, verify_public=False)
                from app.services.vmos_submission_evidence import PhoneLink
                result = url or phone.candidate_video_url
                return PhoneLink(result, getattr(phone, "phone_review_proof", {})) if result else None
    except TimeoutError:
        # A cancelled local read cannot cancel a command accepted by VMOS.
        # Retain the caller's device lease until its remote timeout elapses.
        await asyncio.sleep(REMOTE_COMMAND_DRAIN)
        # _share_url validates owner and media time before assigning this URL.
        # Its return can still be cancelled while it restores the profile in
        # finally. Keep that result after the remote command has drained.
        url = getattr(phone, "candidate_video_url", None)
        number = _candidate(url, account.login)
        if (number and _utc(started) - timedelta(minutes=2)
                <= datetime.fromtimestamp(int(number) >> 32, UTC)
                <= datetime.now(UTC) + timedelta(minutes=2)):
            from app.services.vmos_submission_evidence import PhoneLink
            return PhoneLink(url, getattr(phone, "phone_review_proof", {}))
        raise


async def review_post(post_id: int, *, allow_phone: bool = False, public_probe=None,
                      respect_due: bool = True) -> bool:
    """Return whether a phone read was attempted. No scheduling is changed."""
    async with SessionMaker() as session:
        platform = await session.scalar(select(Account.platform).join(Post, Post.account_id == Account.id).where(Post.id == post_id))
    if platform is Platform.instagram:
        from app.services.vmos_instagram_review import review_instagram_post
        return await review_instagram_post(post_id, allow_phone=allow_phone, respect_due=respect_due)
    now = datetime.now(UTC)
    lease_id = None
    async with SessionMaker() as session:
        post = await session.get(Post, post_id, with_for_update=True)
        if post is None or post.status is not PostStatus.pending_review:
            return False
        if not (post.external_ref or "").startswith("vmos:") or (respect_due and not _due(_review(post), now)):
            return False
        account = await session.get(Account, post.account_id)
        if account is None or account.platform is not Platform.tiktok:
            return False
        if publication_network_unavailable(account):
            _state(post, "manual_review",
                   "Прокси телефона недоступен. Сверка публикации приостановлена до восстановления связи; "
                   "повторная загрузка отключена.", now, error_code="DEVICE_PROXY_UNAVAILABLE",
                   retry_after_network_restore=True)
            await session.commit()
            return False
        manual = (post.stats_json or {}).get("manual_publication_reconciliation") or {}
        if (isinstance(manual, dict) and manual.get("result") == "NOT_FOUND_IN_PROFILE"
                and _review(post).get("state") == "manual_review"):
            # An automatic scan cannot replace a completed operator inspection.
            return False
        mobile = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id))
        if mobile is None:
            _state(post, "manual_review", "Нет подтверждения результата отправки. Нужна сверка на телефоне; повторная загрузка отключена.", now)
            await session.commit()
            return False
        if mobile.status in {"failed", "cancelled"}:
            post.status = PostStatus.failed
            post.error_message = "Задача на телефоне завершилась без подтверждения. Сверьте TikTok перед повторной отправкой."
            await session.commit()
            return False
        if mobile.status not in vmos_tasks.TERMINAL:
            _state(post, "waiting_phone", "Телефон ещё выполняет отправку. Подтверждение будет проверено после её завершения.", now)
            await session.commit()
            return False
        from app.services.vmos_submission_evidence import source_checks_match, source_file_matches
        uncertain = mobile.error_code == "SUBMISSION_INCOMPLETE"
        inspect_uncertain = (uncertain and source_checks_match(post, account, mobile, completed=False)
                             and await source_file_matches(session, post, mobile))
        if mobile.error_code == "DRAFT_SAVED_ONLY" or uncertain and not inspect_uncertain:
            # Do not navigate away from a staged form to read a link: that
            # navigation can itself save the unfinished video as a draft.
            _state(post, "submission_incomplete",
                   "Завершение отправки не подтверждено: ролик может оставаться в форме публикации или черновиках. "
                   "Нужна проверка на телефоне; повторная загрузка и нажатие «Опубликовать» не запускаются.", now)
            await notify(session, account.user_id, NotificationKind.warning,
                         "Отправка ролика не завершена", f"{account.login}: {post.error_message}",
                         account_id=account.id, telegram=False)
            await session.commit()
            return False
        if mobile.error_code == "MUSIC_RIGHTS_CONFIRMATION_REQUIRED":
            _state(post, "manual_review", "Отправка не завершена: TikTok запросил подтверждение прав на музыку. Нужна проверка оператора; публикация автоматически не продолжается.", now)
            await session.commit()
            return False
        url = (mobile.result_json or {}).get("candidate_url") or (mobile.result_json or {}).get("post_url")
        number = _candidate(url, account.login)
        if number:
            created = datetime.fromtimestamp(int(number) >> 32, UTC)
            occupied = await session.scalar(select(Post.id).where(
                Post.post_url == url, Post.id != post.id).limit(1))
            if (mobile.finished_at is not None and not
                    _utc(mobile.created_at)-timedelta(minutes=2) <= created <= _utc(mobile.finished_at)+timedelta(minutes=2)
                    or occupied is not None):
                # Do not let stale clipboard/grid URLs throw out of the scan
                # forever, or attach a previous upload to this send.
                evidence = dict(mobile.result_json or {})
                evidence["rejected_candidates"] = [*(evidence.get("rejected_candidates") or []), {
                    "url": url, "reason": "STALE_OR_ALREADY_ASSIGNED", "checked_at": now.isoformat(),
                }][-10:]
                evidence.pop("candidate_url", None)
                evidence.pop("post_url", None)
                proof = dict(evidence.get("phone_review_proof") or {})
                proof.pop("candidate_url", None)
                evidence["phone_review_proof"] = proof
                mobile.result_json = evidence
                url = number = None
        from app.services.vmos_submission_evidence import confirm_persisted_tiktok_evidence
        if await confirm_persisted_tiktok_evidence(session, post, account, mobile, url, now):
            await session.commit()
            return False
        if await _confirm_authorized_phone_result(session, post, account, mobile, url, now):
            await session.commit()
            return False
        if not number:
            active_reader = await session.scalar(select(VmosTask.id).where(
                VmosTask.pad_code == account.vmos_pad_code,
                VmosTask.status.not_in(vmos_tasks.TERMINAL),
                VmosTask.operation == "live_control",
                VmosTask.phase == "publication_link_check",
                VmosTask.result_json["purpose"].as_string() == "automatic_publication_confirmation",
                VmosTask.result_json["post_id"].as_integer() == post.id,
            ).limit(1))
            if active_reader is not None:
                # The passive scanner must not replace an in-progress phone
                # read with "waiting", advance its timer or consume attempts.
                return False
            newer = await session.scalar(select(Post.id).where(
                Post.account_id == post.account_id, Post.id != post.id,
                Post.actual_time > post.actual_time,
                Post.status.in_((PostStatus.pending_review, PostStatus.published, PostStatus.publishing)),
            ).limit(1)) if post.actual_time else None
            if newer is not None:
                _state(post, "manual_review", "Ссылка этой отправки не получена, а на аккаунте уже есть более свежие отправки. Нужна сверка конкретного ролика на телефоне; повторная загрузка отключена.", now)
                await session.commit()
                return False
            attempts = int(_review(post).get("phone_attempts") or 0)
            if attempts >= MAX_PHONE_ATTEMPTS:
                _state(post, "manual_review", "Не удалось получить ссылку за три проверки телефона. Нужна ручная сверка; видео повторно не отправляется.", now)
                await session.commit()
                return False
            if not allow_phone:
                _state(post, "waiting_phone", "Ссылка не получена. Автоматическая сверка телефона запланирована; повторной загрузки не будет.", now)
                await session.commit()
                return False
            busy = await session.scalar(select(VmosTask.id).where(
                VmosTask.pad_code == account.vmos_pad_code,
                VmosTask.status.not_in(vmos_tasks.TERMINAL),
            ).limit(1))
            imminent = await _imminent_publication(session, account.vmos_pad_code, now)
            if busy is not None or imminent:
                _state(post, "waiting_phone", "Проверка ссылки отложена: телефон занят или скоро запланирована публикация. Повторная загрузка не запускается.", now)
                await session.commit()
                return False
            if not await vmos_tasks.has_current_login(session, account):
                _state(post, "manual_review", "Сессия на телефоне не подтверждена. Нужна сверка аккаунта; новый вход и повторная отправка не запускаются.", now)
                await session.commit()
                return False
            if mobile.finished_at is None:
                _state(post, "manual_review", "Не сохранено время завершения отправки. Требуется сверка на телефоне.", now)
                await session.commit()
                return False
            lease_id = vmos_tasks.direct_task_id()
            _state(post, "checking_phone", "Получаем ссылку из TikTok без повторной отправки видео.", now,
                   phone_attempts=attempts + 1)
            try:
                await vmos_tasks.reserve_phone(session, VmosTask(
                    id=lease_id, account_id=account.id, pad_code=account.vmos_pad_code,
                    operation="live_control", status="processing", phase="publication_link_check",
                    result_json={"purpose": "automatic_publication_confirmation", "post_id": post.id,
                                 "expires_at": (now + timedelta(seconds=PHONE_TIMEOUT + REMOTE_COMMAND_DRAIN + 90)).isoformat()},
                ))
            except VMOSCloudError:
                await session.rollback()
                return False
        else:
            _state(post, "checking_public", "Проверяем доступность полученной ссылки в TikTok.", now)
            await session.commit()
        account_id, mobile_id = account.id, mobile.id
        caption, started, finished = post.caption, mobile.created_at, mobile.finished_at
        account_binding = (account.login, account.vmos_pad_code, account.vmos_android_user_id, account.vmos_app_package)
        sent = post.actual_time or mobile.created_at

    if lease_id is not None:
        error = None
        still_staged = False
        url = None
        try:
            url = await _read_link(account, caption, started,
                                   **({"uncertain_submission": True} if inspect_uncertain else {}))
        except (VMOSCloudError, TimeoutError) as exc:
            from app.services.vmos_submission_evidence import PhoneSubmissionStillStaged
            still_staged = isinstance(exc, PhoneSubmissionStillStaged)
            code = re.search(r"HTTP\s+(\d{3})", str(exc))
            error = f"VMOS HTTP {code[1]}" if code else "Телефон не ответил или не удалось прочитать ссылку"
            url = None
        finally:
            async with SessionMaker() as session:
                lease = await session.get(VmosTask, lease_id)
                if lease is not None:
                    lease.status = "success" if _candidate(url, account.login) else "failed"
                    lease.phase = "link_check_completed"
                    lease.finished_at = datetime.now(UTC)
                    await session.commit()
        number = _candidate(url, account.login)
        async with SessionMaker() as session:
            post = await session.get(Post, post_id, with_for_update=True)
            mobile = await session.get(VmosTask, mobile_id)
            if post is None or post.status is not PostStatus.pending_review or mobile is None:
                return True
            account = await session.get(Account, post.account_id)
            if account is None or account_binding != (account.login, account.vmos_pad_code, account.vmos_android_user_id, account.vmos_app_package):
                _state(post, "manual_review", "Привязка аккаунта изменилась во время сверки. Результат не подтверждён.", datetime.now(UTC))
                await session.commit()
                return True
            if number is None:
                manual = int(_review(post).get("phone_attempts") or 0) >= MAX_PHONE_ATTEMPTS
                _state(post, "submission_incomplete" if still_staged else "manual_review" if manual else "waiting_phone",
                       "На телефоне не подтверждён выход из формы публикации. Нужна проверка; форма сохранена, повторного нажатия нет." if still_staged else
                       f"Ссылка не получена: {error or 'TikTok не показал ссылку на ролик'}. "
                       + ("Нужна сверка на телефоне; повторная загрузка отключена." if manual
                          else "Повторная проверка запланирована. Видео повторно не отправляется."), datetime.now(UTC))
                await session.commit()
                return True
            data = dict(mobile.result_json or {})
            proof = dict(data.get("phone_review_proof") or {})
            if proof.get("owner_handle_verified") is True and proof.get("public_grid_verified") is True:
                # _read_link returns an owner-validated URL from the public grid.
                # Keep its association with this send's immutable source checks.
                proof.update(candidate_url=url, checked_at=datetime.now(UTC).isoformat())
                data["phone_review_proof"] = proof
            mobile.result_json = {**data, "candidate_url": url}
            observed = getattr(url, "evidence", {})
            if (isinstance(observed, dict) and observed.get("candidate_url") == url
                    and all(observed.get(key) is True for key in ("owner_handle_verified", "public_grid_verified"))):
                from app.services.vmos_submission_evidence import unique_tiktok_send
                if await unique_tiktok_send(session, post, account, mobile, str(url),
                        completed=not inspect_uncertain, require_caption_digest=True):
                    # Preserve the immutable pre-submit checks; the fresh reader
                    # contributes only owner/grid/link observations, never a tap.
                    proof.update(candidate_url=str(url), checked_at=datetime.now(UTC).isoformat(),
                        submit_completed=True,
                        owner_handle_verified=True, public_grid_verified=True,
                        completion_confirmed_by_owner_media=inspect_uncertain)
                    mobile.result_json = {**mobile.result_json, "phone_review_proof": proof}
                    from app.services.vmos_submission_evidence import confirm_persisted_tiktok_evidence
                    if await confirm_persisted_tiktok_evidence(session, post, account, mobile, str(url), datetime.now(UTC)):
                        await session.commit()
                        return True
            if await _confirm_authorized_phone_result(session, post, account, mobile, url, datetime.now(UTC)):
                await session.commit()
                return True
            await session.commit()

    detail = await asyncio.to_thread(public_probe or public_video_detail, number, account.login)
    async with SessionMaker() as session:
        post = await session.get(Post, post_id, with_for_update=True)
        mobile = await session.get(VmosTask, mobile_id)
        if post is None or post.status is not PostStatus.pending_review or mobile is None:
            return lease_id is not None
        current_account = await session.get(Account, post.account_id)
        if current_account is None or account_binding != (current_account.login, current_account.vmos_pad_code, current_account.vmos_android_user_id, current_account.vmos_app_package):
            _state(post, "manual_review", "Привязка аккаунта изменилась во время сверки. Результат не подтверждён.", datetime.now(UTC))
            await session.commit()
            return lease_id is not None
        checked = datetime.now(UTC)
        if detail is None:
            expired = checked - _utc(sent) >= MAX_PUBLIC_WAIT
            manual = (post.stats_json or {}).get("manual_publication_reconciliation") or {}
            inspected = isinstance(manual, dict) and manual.get("result") == "OWNER_PROFILE_MATCH"
            _state(post, "manual_review" if expired else "waiting_public",
                   ("При ручной сверке на телефоне ролик найден и сопоставлен с этой отправкой. " if inspected else "")
                   + "Ссылка получена, но TikTok не подтвердил публичную доступность ролика. "
                   + ("Нужна сверка на телефоне; повторная отправка отключена." if expired
                      else "Повторная проверка запланирована; видео не перезагружается."), checked)
        else:
            canonical, public_caption, created = detail
            same_caption = re.sub(r"\s+", " ", public_caption).strip() == re.sub(r"\s+", " ", caption).strip()
            in_window = bool(finished and _utc(started)-timedelta(minutes=10) <= _utc(created) <= _utc(finished)+timedelta(minutes=10))
            occupied = await session.scalar(select(Post.id).where(Post.post_url == canonical, Post.id != post.id).limit(1))
            if not public_caption and caption and in_window and occupied is None:
                # TikTok can return the correct item/author with its description
                # omitted. Missing metadata is not evidence of a wrong upload.
                _state(post, "waiting_public", "TikTok пока не отдал описание ролика. Сохраняем ссылку и повторяем сверку без новой загрузки.", checked)
            elif not same_caption or not in_window or occupied is not None:
                _state(post, "manual_review", "Полученная ссылка не соответствует времени или подписи этой отправки либо уже привязана к другому ролику. Нужна сверка на телефоне.", checked)
            else:
                post.status = PostStatus.published
                post.post_url = canonical
                _state(post, "verified", "Публичная публикация подтверждена.", checked)
                mobile.status = "success"
                mobile.phase = "public_url_verified"
                mobile.error_code = mobile.error_message = None
                mobile.result_json = {**(mobile.result_json or {}), "post_url": canonical}
                await record_published_event(session, post)
                await notify(session, account.user_id, NotificationKind.success,
                             "Публикация вышла", f"{account.login}: {canonical} (подтверждено публичной страницей)",
                             account_id=account_id)
        await session.commit()
    return lease_id is not None


async def scan_mobile_publication_reviews() -> None:
    async with SessionMaker() as session:
        rows = (await session.execute(select(Post.id, Account.vmos_pad_code).join(Account, Post.account_id == Account.id).where(
            Post.status == PostStatus.pending_review,
            Post.external_ref.like("vmos:%"), Account.platform.in_((Platform.tiktok, Platform.instagram)),
            Post.actual_time >= datetime.now(UTC) - timedelta(days=7),
        ).order_by(Post.actual_time.desc()).limit(50))).all()
    used_phones = set()
    for post_id, pad in rows:
        try:
            used = await review_post(post_id, allow_phone=pad not in used_phones)
        except Exception:
            # A failed read must not stop checking the rest of the queue.
            from loguru import logger
            logger.bind(module="posting").warning("Проверка мобильной публикации {} не завершилась", post_id)
            continue
        if used:
            used_phones.add(pad)
