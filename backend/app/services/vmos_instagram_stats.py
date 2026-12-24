"""Read owner-only Instagram counters from the exact published media link."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import re
import shlex
from uuid import UUID

from sqlalchemy import select, or_

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Platform, Post, PostStatus, VmosTask
from app.services import vmos_tasks, vmos_tiktok
from app.services.publisher import parse_count
from app.services.vmos_android_profiles import account_app_options
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_native_identity import read_native_profile_nodes
from app.services.vmos_phone_instagram import InstagramPhone


def instagram_media_code(url: str) -> str | None:
    match = re.fullmatch(r"https://(?:www\.)?instagram\.com/(?:reel|reels|p)/([A-Za-z0-9_-]+)/?(?:\?[^\s]*)?", url)
    return match[1] if match else None


def owner_post_views(nodes: list[dict], package: str, handle: str) -> dict[str, int]:
    authors = {n.get("text", "").strip().casefold() for n in nodes
               if n.get("resource-id") == package+":id/row_feed_photo_profile_name"}
    if authors != {handle.casefold()}:
        return {}
    for node in nodes:
        if node.get("resource-id") != package+":id/inline_insights_text":
            continue
        match = re.fullmatch(r"(\d[\d.,\s\u00a0]*[KMBкм]?)\s*[·•-]\s*(?:Статистика|Insights|Statistiques|Statistiken)",
                             node.get("text", "").strip(), re.I)
        value = parse_count(match[1]) if match else None
        if value is not None:
            return {"views": value}
    return {}


def _metric_bounds(node: dict) -> tuple[int, int, int, int] | None:
    match=re.fullmatch(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]',node.get('bounds',''))
    if not match:
        return None
    left,top,right,bottom=map(int,match.groups())
    return (left,top,right,bottom) if 0<=left<right<=1080 and 0<=top<bottom<=2400 else None


def _reel_insights_title(nodes: list[dict], package: str) -> bool:
    return any(node.get('package',package)==package
        and node.get('resource-id') in {'ig_text',package+':id/action_bar_title'}
        and (node.get('text') or '').strip().casefold() in {'статистика видео reels','reel insights'}
        and (box:=_metric_bounds(node)) and box[1]<300 for node in nodes)


def reel_insights_views(nodes: list[dict], package: str) -> dict[str, int]:
    """Only a labelled card in the individual Reel panel is an observation."""
    if not _reel_insights_title(nodes,package):
        return {}
    known=[node for node in nodes if node.get('package',package)==package
        and node.get('resource-id')=='ig_text' and _metric_bounds(node)]
    labels=[node for node in known if (node.get('text') or '').strip().casefold() in {'просмотры','views'}]
    if len(labels)!=1:
        return {}
    left,top,right,bottom=_metric_bounds(labels[0])
    values=[]
    for node in known:
        box=_metric_bounds(node);text=(node.get('text') or '').strip()
        if (abs(box[0]-left)<=24 and bottom+8<=box[1]<=bottom+130
                and re.fullmatch(r'\d[\d.,\s\u00a0]*[KMBкм]?',text,re.I)
                and (value:=parse_count(text)) is not None):
            values.append(value)
    return {'views':values[0]} if len(values)==1 else {}


def _owner_insights_action(nodes: list[dict], package: str, handle: str) -> dict | None:
    authors={node.get('text','').strip().casefold() for node in nodes
        if node.get('resource-id')==package+':id/row_feed_photo_profile_name'}
    if authors!={handle.casefold()}:
        return None
    actions=[node for node in nodes if node.get('resource-id')==package+':id/inline_insights_text'
        and (node.get('text') or '').strip().casefold() in {'статистика','insights','view insights'}
        and node.get('clickable')=='true' and node.get('enabled')=='true']
    return actions[0] if len(actions)==1 else None


async def read_reel_insights(phone: InstagramPhone, action: dict) -> dict[str, int]:
    await _native_tap(phone,action)
    recognized=False
    try:
        for _ in range(2):
            await asyncio.sleep(1)
            recognized=False
            nodes=await read_native_profile_nodes(phone.vmos,phone.pad_code,phone.package_name)
            recognized=_reel_insights_title(nodes,phone.package_name)
            if recognized and (fresh:=reel_insights_views(nodes,phone.package_name)):
                return fresh
        if not recognized:
            raise VMOSCloudError('Instagram не показал статистику выбранного видео Reels')
        return {}
    finally:
        if recognized:
            await phone._back()


async def _native_tap(phone: InstagramPhone, node: dict) -> None:
    bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
    if not bounds or node.get("clickable") != "true" or node.get("enabled") == "false":
        raise VMOSCloudError("Instagram не показал доступный элемент навигации")
    left, top, right, bottom = map(int, bounds.groups())
    if not (0 <= left < right <= 1080 and 0 <= top < bottom <= 2400):
        raise VMOSCloudError("Instagram показал неверные границы элемента")
    await phone.vmos.phone_command(phone.pad_code, f"input tap {(left+right)//2} {(top+bottom)//2}")


async def _ensure_owner_profile(phone: InstagramPhone) -> None:
    await phone._open_app()
    for _ in range(5):
        try:
            nodes = await read_native_profile_nodes(phone.vmos, phone.pad_code, phone.package_name)
        except VMOSCloudError as exc:
            # A playing Reel can prevent uiautomator from obtaining an idle
            # hierarchy. The existing verified navigation can reach the static
            # owner profile; native identity is still required afterwards.
            from app.services.vmos_native_identity import NativeScreenReadUnavailable
            if isinstance(exc, NativeScreenReadUnavailable) and exc.reason == 'busy':
                await phone._recover_busy_native_profile()
            await phone.verify_account()
            nodes = await read_native_profile_nodes(phone.vmos, phone.pad_code, phone.package_name)
        headers = {n.get("text", "").strip().casefold() for n in nodes
                   if n.get("resource-id") == phone.package_name+":id/action_bar_title"}
        edit = any(n.get("clickable") == "true" and n.get("content-desc", "").casefold()
                   in {"редактировать профиль", "edit profile", "modifier le profil", "profil bearbeiten"}
                   for n in nodes)
        if edit and headers == {phone.handle.casefold()}:
            return
        if edit and headers:
            raise VMOSCloudError("В привязанном Instagram открыт другой аккаунт")
        tab = next((n for n in nodes if n.get("resource-id") == phone.package_name+":id/profile_tab"
                    and n.get("clickable") == "true"), None)
        if tab:
            await _native_tap(phone, tab)
        elif any(n.get("resource-id") == phone.package_name+":id/inline_insights_text"
                 or n.get("text", "") in {"Статистика видео Reels", "Reel insights"} for n in nodes):
            await phone._back()
        else:
            raise VMOSCloudError("Instagram не показал известный экран для чтения статистики")
        await asyncio.sleep(1)
    raise VMOSCloudError("Instagram не подтвердил собственный профиль")


async def collect_instagram_phone_metrics(account_id: str, post_urls: dict[int, str], *, on_observation=None) -> dict[int, dict[str, int]]:
    from app.services.vmos_tiktok_stats import PHONE_BUDGET_SECONDS, _imminent

    if not post_urls:
        return {}
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if (account is None or account.platform is not Platform.instagram or not account.vmos_pad_code
                or not await vmos_tasks.has_current_login(session, account)):
            return {}
        busy = await session.scalar(select(VmosTask.id).where(
            VmosTask.pad_code == account.vmos_pad_code, VmosTask.status.not_in(vmos_tasks.TERMINAL)).limit(1))
        due = await session.scalar(select(Post.scheduled_time).join(Account, Post.account_id == Account.id).where(
            Account.vmos_pad_code == account.vmos_pad_code,
            Post.status.in_((PostStatus.scheduled, PostStatus.publishing)),
            or_(Post.status == PostStatus.publishing, Account.status.in_((AccountStatus.active, AccountStatus.warming_up))),
        ).order_by(Post.scheduled_time).limit(1))
        if due is not None and due.tzinfo is None:
            due = due.replace(tzinfo=UTC)
        available = (due-datetime.now(UTC)).total_seconds() if due else 3600
        if busy is not None or available <= 180:
            return {}
        budget = min(PHONE_BUDGET_SECONDS, int(available)-75)
        posts = list(await session.scalars(select(Post).where(Post.id.in_(post_urls), Post.account_id == account.id,
                                                              Post.status == PostStatus.published)))
        def age(post):
            try:
                moment = datetime.fromisoformat((post.stats_json or {}).get("collected_at", ""))
                return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
            except (ValueError, TypeError):
                return datetime.min.replace(tzinfo=UTC)
        targets = sorted((p for p in posts if p.post_url == post_urls.get(p.id)),
                         key=lambda p: (age(p), p.id))[:3]
        if not targets:
            return {}
        lease_id = vmos_tasks.direct_task_id()
        try:
            await vmos_tasks.reserve_phone(session, VmosTask(
                id=lease_id, account_id=account.id, pad_code=account.vmos_pad_code,
                operation="live_control", status="processing", phase="collecting_metrics",
                result_json={"purpose": "stats_collection", "platform": "instagram", "expires_at": (
                    datetime.now(UTC)+timedelta(seconds=budget+60)).isoformat()},
            ))
        except VMOSCloudError:
            return {}
    results = {}
    try:
        async with asyncio.timeout(budget):
            async with vmos_tiktok.client() as client:
                phone = InstagramPhone(client, account.vmos_pad_code, account.login, **account_app_options(account))
                await _ensure_owner_profile(phone)
                for post in targets:
                    async with SessionMaker() as session:
                        if await _imminent(session, account.vmos_pad_code, 1):
                            break
                    code = instagram_media_code(post_urls[post.id])
                    if code is None:
                        continue
                    # /p/ opens the same media in its owner post view, where
                    # native inline insights are available. /reel/ hides them.
                    url = "https://www.instagram.com/p/"+code+"/"
                    response = await client.phone_command(account.vmos_pad_code,
                        f"am start -W --user {phone.android_user_id} -a android.intent.action.VIEW "
                        f"-d {shlex.quote(url)} -p {phone.package_name}")
                    if "Status: ok" not in response:
                        continue
                    await asyncio.sleep(2)
                    for attempt in range(3):
                        nodes = await read_native_profile_nodes(client, account.vmos_pad_code, phone.package_name)
                        fresh = owner_post_views(nodes, phone.package_name, account.login)
                        action = None if fresh else _owner_insights_action(nodes,phone.package_name,account.login)
                        if action is not None:
                            fresh = await read_reel_insights(phone,action)
                        if fresh:
                            results[post.id] = fresh
                            if on_observation:await on_observation(post.id,fresh)
                            break
                        if action is not None:
                            break
                        if attempt < 2:
                            await asyncio.sleep(1)
                    await phone._back()
    except (VMOSCloudError, TimeoutError):
        pass
    finally:
        async with SessionMaker() as session:
            lease = await session.get(VmosTask, lease_id)
            if lease is not None:
                lease.status = "success" if results else "failed"
                lease.phase = "metrics_completed"
                lease.finished_at = datetime.now(UTC)
                lease.result_json = {**(lease.result_json or {}), "observed_post_ids": list(results)}
                await session.commit()
    return results
