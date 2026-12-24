"""Read-only confirmation of Instagram sends through the bound owner profile."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
import re

from PIL import Image
from sqlalchemy import func, select

from app.db.base import SessionMaker
from app.db.models import Account, Platform, Post, PostStatus, VmosTask
from app.services import vmos_tasks, vmos_tiktok
from app.services.creative_mining_audit import record_published_event
from app.services.vmos_android_profiles import account_app_options
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_instagram_stats import _ensure_owner_profile, _native_tap
from app.services.vmos_native_identity import read_native_profile_nodes
from app.services.vmos_phone_instagram import InstagramPhone, InstagramSecurityChallenge, _bound_main_activity, _native_home_feed


def canonical_media_url(value: str) -> str | None:
    match = re.fullmatch(r"https://(?:www\.)?instagram\.com/(?:p|reel)/([A-Za-z0-9_-]{5,20})/?(?:\?[^\s]*)?", value)
    return "https://www.instagram.com/reel/" + match[1] + "/" if match else None


def decode_media_qr(frame: bytes) -> str | None:
    import zxingcpp
    with Image.open(BytesIO(frame)) as image:
        urls = {url for code in zxingcpp.read_barcodes(image)
                if (url := canonical_media_url(code.text))}
    return urls.pop() if len(urls) == 1 else None


def matches_send(url: str, started: datetime, finished: datetime) -> bool:
    from app.services.posting import _instagram_identity, _as_utc
    identity = _instagram_identity(url)
    return bool(identity and _as_utc(started) - timedelta(minutes=2)
                <= identity[1] <= _as_utc(finished) + timedelta(minutes=2))


def source_proof_matches(post: Post, account: Account, job: VmosTask) -> bool:
    from app.services.vmos_submission_evidence import source_checks_match
    return source_checks_match(post, account, job)


def _owner_qr_action(nodes: list[dict]) -> dict | None:
    """Instagram exposes the same owner menu action as text or accessibility label."""
    def label(node):
        return (node.get('text') or node.get('content-desc') or '').strip()
    if not all(any(label(node) == value for node in nodes) for value in ('Архив', 'Редактировать')):
        return None
    actions = [node for node in nodes if label(node) == 'QR-код'
               and node.get('clickable') == 'true' and node.get('enabled') != 'false']
    return actions[0] if len(actions) == 1 else None


class SubmissionStillStaged(VMOSCloudError):
    """The current composer must remain untouched until explicitly resolved."""


async def read_media_link(account: Account, started: datetime, finished: datetime, *,
                          position_hint: int = 0, after_uncertain: bool = False) -> str | None:
    """Inspect at most six owner tiles. Never opens a composer or taps Share."""
    async with vmos_tiktok.client() as client:
        phone = InstagramPhone(client, account.vmos_pad_code, account.login, **account_app_options(account))
        prefix = phone.package_name + ":id/"
        async def nodes():
            return await read_native_profile_nodes(client, phone.pad_code, phone.package_name)
        async def grid():
            for _ in range(4):
                current = await nodes()
                tiles = [n for n in current if n.get("resource-id") == prefix + "image_button"
                         and "Reels" in n.get("content-desc", "")]
                if tiles:
                    return tiles
                authors = {n.get("text", "").casefold() for n in current
                           if n.get("resource-id") == prefix + "row_feed_photo_profile_name"}
                qr = any(n.get("resource-id") == prefix + "qr_code" for n in current)
                menu = any(n.get("text") == "Архив" for n in current) and any(
                    n.get("text") == "QR-код" for n in current)
                if authors != {account.login.casefold()} and not qr and not menu:
                    raise VMOSCloudError("Instagram не показал известный экран для сверки публикации")
                await phone._back()
            raise VMOSCloudError("Instagram не показал сетку собственных публикаций")

        # A previous interrupted read can leave an owner options/QR sheet.
        # Close only recognised read-only screens before the normal identity
        # check; never back out of an unknown composer or security challenge.
        await phone._open_app()
        if after_uncertain:
            from app.services.vmos_phone_instagram import _for_you_reels_feed
            screen = await phone._screen()
            focus = await client.phone_command(phone.pad_code,
                "dumpsys activity activities | grep topResumedActivity | tail -1")
            bound_main = _bound_main_activity(focus,phone.package_name,phone.android_user_id)
            normal_feed = phone._owner_profile(screen) or _for_you_reels_feed(screen)
            if bound_main and not normal_feed:
                try:
                    normal_feed = _native_home_feed(await nodes(), phone.package_name)
                except VMOSCloudError:
                    normal_feed = False
            # A timeout says nothing about whether Share completed. Navigate
            # only from an observed normal feed/profile in the exact copy.
            if (not bound_main or not normal_feed
                    or screen.find("Новое видео Reels", max_y=250)):
                raise SubmissionStillStaged("Instagram ещё не показал обычную ленту или профиль. Форма публикации сохранена; повторного нажатия нет.")
        for _ in range(2):
            try:
                current = await nodes()
            except VMOSCloudError:
                # A playing Reels feed may never become idle for uiautomator.
                # The normal profile verifier handles its observed navigation
                # and still requires the exact owner before reading any tile.
                break
            authors = {n.get('text', '').casefold() for n in current
                       if n.get('resource-id') == prefix + 'row_feed_photo_profile_name'}
            own_qr = (any(n.get('resource-id') == prefix + 'qr_code' for n in current)
                      and any(n.get('text', '').casefold() == 'от @' + account.login.casefold() for n in current))
            if (_owner_qr_action(current) is not None or own_qr
                    or authors == {account.login.casefold()} and any(n.get('resource-id') == prefix + 'media_option_button' for n in current)):
                await phone._back()
            else:
                break
        await _ensure_owner_profile(phone)
        await client.phone_command(phone.pad_code, "input swipe 500 650 500 1800 650")
        await asyncio.sleep(2)
        # Scroll the owner header out of the way, preserving the tile order.
        await client.phone_command(phone.pad_code, "input swipe 500 1800 500 700 450")
        first = await grid()
        labels = [n.get("content-desc") for n in first[:9]]
        # This only orders reads; every returned URL must still pass the exact
        # owner/time checks. Pinned or manually added posts cannot fake a match.
        if 0 < position_hint < len(labels):
            labels = [labels[position_hint], *labels[:position_hint], *labels[position_hint+1:]]
        labels = labels[:6]
        for label in labels:
            tiles = await grid()
            selected = [n for n in tiles if n.get("content-desc") == label]
            if len(selected) != 1:
                raise VMOSCloudError("Instagram изменил сетку во время сверки")
            await _native_tap(phone, selected[0])
            await asyncio.sleep(1)
            current = await nodes()
            authors = {n.get("text", "").casefold() for n in current
                       if n.get("resource-id") == prefix + "row_feed_photo_profile_name"}
            options = [n for n in current if n.get("resource-id") == prefix + "media_option_button"]
            if authors != {account.login.casefold()} or len(options) != 1:
                raise VMOSCloudError("Владелец Instagram-публикации не подтверждён")
            await _native_tap(phone, options[0])
            current = await nodes()
            target = _owner_qr_action(current)
            if target is None:
                raise VMOSCloudError("Instagram не показал ссылку собственной публикации")
            await _native_tap(phone, target)
            current = await nodes()
            if not (any(n.get("resource-id") == prefix + "qr_code" for n in current)
                    and any(n.get("text", "").casefold() == "от @" + account.login.casefold()
                            for n in current)):
                raise VMOSCloudError("Instagram показал QR другого владельца")
            url = await asyncio.to_thread(decode_media_qr, await client.screenshot(phone.pad_code))
            if url and matches_send(url, started, finished):
                await phone._back()  # QR -> inspected owner media
                await phone._back()  # inspected media -> owner grid
                return url
        await phone._back()
        await phone._back()
        return None


async def review_instagram_post(post_id: int, *, allow_phone: bool, respect_due: bool) -> bool:
    from app.services.vmos_publication_review import (
        _due, _review, _state, _imminent_publication, PHONE_TIMEOUT, REMOTE_COMMAND_DRAIN,
    )
    lease_id = None
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        post = await session.get(Post, post_id, with_for_update=True)
        if (post is None or post.status is not PostStatus.pending_review
                or not (post.external_ref or "").startswith("vmos:")
                or (respect_due and not _due(_review(post), now))):
            return False
        account = await session.get(Account, post.account_id)
        if account is None or account.platform is not Platform.instagram:
            return False
        manual = (post.stats_json or {}).get("manual_publication_reconciliation") or {}
        if isinstance(manual, dict) and manual.get("result") == "NOT_FOUND_IN_PROFILE":
            return False
        job = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id))
        if job is None or job.status not in vmos_tasks.TERMINAL or job.finished_at is None:
            _state(post, "waiting_phone", "Задача отправки ещё не завершилась. Ожидаем её результат.", now)
            await session.commit()
            return False
        from app.services.vmos_submission_evidence import source_checks_match, source_file_matches
        uncertain = job.error_code == "SUBMISSION_INCOMPLETE"
        if job.status != "uncertain" or not (source_proof_matches(post, account, job) or
                uncertain and source_checks_match(post, account, job, completed=False)
                and await source_file_matches(session, post, job)):
            _state(post, "manual_review", "Завершение отправки не подтверждено. Нужна сверка на телефоне; повторная загрузка отключена.", now)
            await session.commit()
            return False
        attempts = int(_review(post).get("phone_attempts") or 0)
        if attempts >= 3:
            _state(post, "manual_review", "Не удалось сопоставить ролик за три проверки Instagram. Нужна ручная сверка; повторной отправки нет.", now)
            await session.commit()
            return False
        if not allow_phone:
            _state(post, "waiting_phone", "Отправка завершена. Запланирована сверка ссылки в Instagram без повторной загрузки.", now)
            await session.commit()
            return False
        busy = await session.scalar(select(VmosTask.id).where(VmosTask.pad_code == account.vmos_pad_code,
                    VmosTask.status.not_in(vmos_tasks.TERMINAL)).limit(1))
        if busy is not None or await _imminent_publication(session, account.vmos_pad_code, now):
            _state(post, "waiting_phone", "Сверка Instagram ждёт освобождения телефона. Повторной загрузки нет.", now)
            await session.commit()
            return False
        lease_id = vmos_tasks.direct_task_id()
        _state(post, "checking_phone", "Сверяем ролик и ссылку в Instagram без повторной отправки.", now, phone_attempts=attempts+1)
        try:
            await vmos_tasks.reserve_phone(session, VmosTask(id=lease_id, account_id=account.id,
                pad_code=account.vmos_pad_code, operation="live_control", status="processing", phase="publication_link_check",
                result_json={"purpose": "automatic_publication_confirmation", "platform": "instagram", "post_id": post.id,
                             "expires_at": (now+timedelta(seconds=PHONE_TIMEOUT+REMOTE_COMMAND_DRAIN+90)).isoformat()}))
        except VMOSCloudError:
            await session.rollback()
            return False
        job_id, started, finished = job.id, job.created_at, job.finished_at
        newer = await session.scalar(select(func.count(Post.id)).where(
            Post.account_id == account.id, Post.id != post.id, Post.actual_time > post.actual_time,
            Post.status.in_((PostStatus.published, PostStatus.pending_review)))) if post.actual_time else 0
        position_hint = min(int(newer or 0), 8)
        binding = (account.login, account.vmos_pad_code, account.vmos_android_user_id, account.vmos_app_package)
    url = None
    message = None
    hard_stop = False
    try:
        async with asyncio.timeout(PHONE_TIMEOUT):
            url = await read_media_link(account, started, finished, position_hint=position_hint,
                                        **({"after_uncertain": True} if uncertain else {}))
    except TimeoutError:
        # Accepted VMOS commands can outlive local cancellation.
        await asyncio.sleep(REMOTE_COMMAND_DRAIN)
        message = "Телефон не завершил сверку за отведённое время."
    except InstagramSecurityChallenge:
        message = "Instagram требует ручной проверки безопасности."
        hard_stop = True
    except SubmissionStillStaged as exc:
        message = str(exc)
        hard_stop = True
    except Exception:
        message = "Не удалось прочитать ссылку Instagram."
    finally:
        async with SessionMaker() as session:
            lease = await session.get(VmosTask, lease_id)
            if lease is not None:
                lease.status = "success" if url else "failed"
                lease.phase = "link_check_completed"
                lease.finished_at = datetime.now(UTC)
                await session.commit()
    async with SessionMaker() as session:
        post = await session.get(Post, post_id, with_for_update=True)
        account = await session.get(Account, post.account_id) if post else None
        job = await session.get(VmosTask, job_id)
        if post is None or post.status is not PostStatus.pending_review or account is None or job is None:
            return True
        current_binding = (account.login, account.vmos_pad_code, account.vmos_android_user_id, account.vmos_app_package)
        occupied = await session.scalar(select(Post.id).where(Post.post_url == url, Post.id != post.id).limit(1)) if url else None
        checked = datetime.now(UTC)
        if (not url or canonical_media_url(url) != url or not matches_send(url, started, finished)
                or occupied is not None or binding != current_binding or job.status != "uncertain"
                or not (source_proof_matches(post, account, job) or uncertain
                    and source_checks_match(post, account, job, completed=False)
                    and await source_file_matches(session, post, job))):
            _state(post, "manual_review" if hard_stop or attempts+1 >= 3 else "waiting_phone",
                   (message or "Ссылка нужного ролика не подтверждена.") + " Видео повторно не отправляется.", checked)
        else:
            post.status = PostStatus.published
            post.post_url = url
            _state(post, "verified_phone", "Публикация подтверждена в собственном профиле Instagram по ссылке и времени отправки.", checked,
                   confirmation_source="instagram_owner_qr", public_page_verified=False)
            job.status = "success"
            job.phase = "phone_review_confirmed"
            job.error_code = job.error_message = None
            old_proof = (job.result_json or {}).get("phone_review_proof") or {}
            job.result_json = {**(job.result_json or {}), "post_url": url,
                "phone_review_proof": {**old_proof, "submit_completed": True,
                    "completion_confirmed_by_owner_media": uncertain},
                "confirmation_source": "instagram_owner_qr", "public_page_verified": False,
                "instagram_phone_review": {"checked_at": checked.isoformat(), "owner_handle_verified": True,
                    "qr_owner_verified": True, "media_time_verified": True,
                    "source_id": str(post.video_id), "caption_evidence": "original_form_readback_before_submit"}}
            await record_published_event(session, post)
        await session.commit()
    return True
