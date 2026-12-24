"""Read actual owner-video counters when TikTok's public web page is unavailable."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import io
import re
from uuid import UUID

from sqlalchemy import select, or_
from PIL import Image

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, Post, PostStatus, VmosTask
from app.services import vmos_tasks, vmos_tiktok
from app.services.vmos_android_profiles import account_app_options
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, screen
from app.services.publisher import parse_count

PHONE_BUDGET_SECONDS = 240


def grid_observations(current: PhoneScreen, below: int) -> dict[tuple[int, int], int]:
    """Only tap a thumbnail with a visible play-count badge on the owner grid."""
    found: dict[tuple[int, int], tuple[int, int, int]] = {}
    pixels = None
    nodes = (*current.words, *current.lines)
    for line in nodes:
        if not below + 140 < line.center[1] < 2180 or line.right-line.left > 190:
            continue
        col = line.left // 360
        if col not in (0, 1, 2) or line.left-col*360 > 100:
            continue
        text = line.text.strip()
        badge = re.fullmatch(r"[DОOРP▷>]\s*(\d[\d.,\s]*[KMBкм]?|[OoОо])", text, re.I)
        if badge is None and re.fullmatch(r"\d[\d.,]*[KMBкм]?", text, re.I):
            icon = any(re.fullmatch(r"[DОOРP▷>]", item.text.strip())
                       and item.right <= line.left and line.left-item.right < 35
                       and abs(item.center[1]-line.center[1]) < 16 for item in nodes)
            if icon:
                badge = re.fullmatch(r"(.*)", text)
        value = parse_count(badge[1].translate(str.maketrans("OoОо", "0000"))) if badge is not None else None
        if value is None:
            continue
        y = line.center[1]-220
        if y <= below + 40:
            continue
        key = (col, line.center[1]//80)
        found[key] = (col*360+150, y, value)
    if current.image:
        # Whole-frame OCR can omit a badge over a moving thumbnail. Existing
        # neighbours locate the row; a tight crop must still read a play icon.
        baselines = {row: y+220 for (_, row), (_, y, _) in found.items()}
        try:
            with Image.open(io.BytesIO(current.image)) as source:
                if source.size == (1080, 2400):
                    pixels = source.convert("RGB").load()
                    start = None
                    for y in range(below+300, 2180):
                        white = all(min(pixels[x, y]) > 235 for x in
                                    (30, 180, 330, 390, 540, 690, 750, 900, 1050))
                        if white and start is None:
                            start = y
                        elif not white and start is not None:
                            # A thin white separator locates a complete row
                            # even when whole-frame OCR missed every zero badge.
                            baseline = start-34
                            if y-start <= 8 and not any(abs(baseline-b) < 40 for b in baselines.values()):
                                baselines[baseline//80] = baseline
                            start = None
        except (OSError, ValueError):
            pass
        for row, baseline in sorted(baselines.items()):
            for col in range(3):
                if (col, row) in found:
                    continue
                try:
                    text = current.region_text((col*360+8, baseline-30, col*360+180,
                                                baseline+31), languages="eng").strip()
                except VMOSCloudError:
                    continue
                badge = re.fullmatch(r"[DОOРP▷>]\s*(\d[\d.,\s]*[KMBкм]?|[OoОо])", text, re.I)
                value = parse_count(badge[1].translate(str.maketrans("OoОо", "0000"))) if badge is not None else None
                if value is not None:
                    found[col, row] = (col*360+150, baseline-220, value)
    targets = {}
    for key in sorted(found, key=lambda key: (key[1], key[0])):
        x, y, value = found[key]
        if value == 0 and pixels is not None:
            col = x//360
            patch = [pixels[px, py] for px in range(col*360+8, col*360+180, 5)
                     for py in range(y+190, y+251, 5)]
            if (sum(min(pixel) > 220 for pixel in patch) < 3
                    or sum(max(pixel) < 200 for pixel in patch) < 3):
                continue
        if not any(px == x and abs(py-y) < 40 for px, py in targets):
            targets[x, y] = value
    return targets


def grid_tiles(current: PhoneScreen, below: int) -> list[tuple[int, int]]:
    return list(grid_observations(current, below))


def video_metrics(current: PhoneScreen) -> dict[str, int]:
    """Only labelled counters are observations; unavailable values stay absent."""
    text = "\n".join(line.text for line in current.lines if line.top >= 2100)
    match = re.search(r"(?:Просмотры|Views|Vues)\s*[:：]?\s*(\d[\d.,\u00a0 ]*[KMBкм]?)", text, re.I)
    value = parse_count(match[1]) if match else None
    return {"views": value} if value is not None else {}


async def _imminent(session, pad: str, minutes: int) -> bool:
    return await session.scalar(select(Post.id).join(Account, Post.account_id == Account.id).where(
        Account.vmos_pad_code == pad, Post.status.in_((PostStatus.scheduled, PostStatus.publishing)),
        or_(Post.status == PostStatus.publishing, Account.status.in_((AccountStatus.active, AccountStatus.warming_up))),
        Post.scheduled_time <= datetime.now(UTC)+timedelta(minutes=minutes),
    ).limit(1)) is not None


async def collect_phone_metrics(account_id: str, post_urls: dict[int, str], *, on_observation=None) -> dict[int, dict[str, int]]:
    if not post_urls:
        return {}
    lease_id = None
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        if account is None or not account.vmos_pad_code or not await vmos_tasks.has_current_login(session, account):
            return {}
        busy = await session.scalar(select(VmosTask.id).where(
            VmosTask.pad_code == account.vmos_pad_code, VmosTask.status.not_in(vmos_tasks.TERMINAL),
        ).limit(1))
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
        previous = await session.scalar(select(VmosTask).where(
            VmosTask.account_id == account.id, VmosTask.operation == "live_control",
            VmosTask.phase == "metrics_completed",
        ).order_by(VmosTask.created_at.desc()).limit(1))
        raw_cursor = (previous.result_json or {}).get("next_tile", 0) if previous else 0
        cursor = raw_cursor if type(raw_cursor) is int and raw_cursor >= 0 else 0
        tracked_ids = sorted(post_urls)
        if previous is None or (previous.result_json or {}).get("tracked_post_ids") != tracked_ids:
            # A new publication prepends a tile: resume from the newest video
            # rather than applying an old grid offset to the changed profile.
            cursor = 0
        lease_id = vmos_tasks.direct_task_id()
        now = datetime.now(UTC)
        try:
            await vmos_tasks.reserve_phone(session, VmosTask(
                id=lease_id, account_id=account.id, pad_code=account.vmos_pad_code,
                operation="live_control", status="processing", phase="collecting_metrics",
                result_json={"purpose": "stats_collection", "expires_at": (
                    now+timedelta(seconds=budget+60)).isoformat()},
            ))
        except VMOSCloudError:
            return {}
    results: dict[int, dict[str, int]] = {}
    grid_size = 0
    by_url = {url.rstrip("/"): pid for pid, url in post_urls.items()}
    try:
        async with asyncio.timeout(budget):
            async with vmos_tiktok.client() as client:
                phone = TikTokPhone(client, account.vmos_pad_code, account.login, **account_app_options(account))
                if await phone.verify_account(allow_switch=False):
                    await phone.profile.back()
                current = await screen(client, account.vmos_pad_code)
                if not current.has_handle(account.login):
                    return results
                share = next((line for label in ("Share profile", "Поделиться профилем", "Partager le profil")
                              if (line := current.find(label, min_y=700, max_y=1150))), None)
                tab = current.selected_profile_tab(share.bottom if share else 500)
                if tab is None:
                    return results
                if tab[0] != 0:
                    await phone._tap(170, tab[1]-60)
                    current = await screen(client, account.vmos_pad_code)
                    tab = current.selected_profile_tab(share.bottom if share else 500)
                if tab is None or tab[0] != 0 or not current.has_handle(account.login):
                    return results
                counts = await asyncio.to_thread(grid_observations, current, tab[1])
                targets = list(counts)[:6]
                grid_size = len(targets)
                if not targets:
                    return results
                if previous is None or (previous.result_json or {}).get("grid_size") != grid_size:
                    cursor = 0
                cursor %= len(targets)
                ordered = list(range(cursor, len(targets)))+list(range(cursor))
                for index in ordered:
                    cursor = index
                    x, y = targets[index]
                    async with SessionMaker() as session:
                        if await _imminent(session, account.vmos_pad_code, 1):
                            break
                    await phone._tap(x, y, pause=2)
                    video = await screen(client, account.vmos_pad_code)
                    metrics = video_metrics(video)
                    if not metrics and (x, y) in counts:
                        # A new owner UI replaces the footer with viewer history.
                        # Bind the observed grid badge to this opened video's URL.
                        metrics = {"views": counts[x, y]}
                    if not metrics:
                        await phone.profile.back()
                        cursor = (index+1) % len(targets)
                        continue
                    url = await phone._share_url(datetime.now(UTC)-timedelta(days=30),
                                                 selected_video=True, verify_public=False)
                    pid = by_url.get((url or "").rstrip("/"))
                    if pid is not None:
                        results[pid] = metrics
                        if on_observation:await on_observation(pid,metrics)
                    cursor = (index+1) % len(targets)
                    if len(results) == len(post_urls):
                        break
    except (VMOSCloudError, TimeoutError):
        # Keep completed observations even when a later phone read times out.
        pass
    finally:
        async with SessionMaker() as session:
            lease = await session.get(VmosTask, lease_id)
            if lease is not None:
                lease.status = "success" if results else "failed"
                lease.phase = "metrics_completed"
                lease.finished_at = datetime.now(UTC)
                lease.result_json = {**(lease.result_json or {}), "observed_post_ids": list(results),
                                     "next_tile": cursor, "tracked_post_ids": tracked_ids}
                lease.result_json = {**lease.result_json, "grid_size": grid_size}
                await session.commit()
    return results
