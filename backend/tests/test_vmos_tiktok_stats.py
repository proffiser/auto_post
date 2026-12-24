from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from io import BytesIO

import pytest
from PIL import Image, ImageDraw
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus, VmosTask
from app.services import vmos_tiktok_stats as mobile
from app.services.vmos_screen import PhoneScreen, ScreenLine
from tests.test_vmos_publication_review import pending


def test_grid_reads_play_badges_without_using_profile_totals():
    current = PhoneScreen((
        ScreenLine("D 0", 18, 1490, 105, 1525),
        ScreenLine("D 40", 378, 1490, 490, 1525),
        ScreenLine("D 34", 738, 1490, 850, 1525),
        ScreenLine("2", 550, 480, 580, 520),
        ScreenLine("200 IQ", 200, 900, 420, 940),
    ))
    assert mobile.grid_tiles(current, 840) == [(150, 1287), (510, 1287), (870, 1287)]
    assert list(mobile.grid_observations(current, 840).values()) == [0, 40, 34]


@pytest.mark.parametrize("label, expected", [("Просмотры: 40", {"views": 40}),
                                            ("Views: 0", {"views": 0}),
                                            ("Vues : 1,2K", {"views": 1200}),
                                            ("Просмотры недоступны", {})])
def test_only_actual_labelled_footer_views_are_observed(label, expected):
    current = PhoneScreen((ScreenLine("Views: 99999", 20, 400, 500, 450),
                           ScreenLine(label, 20, 2290, 500, 2340)))
    assert mobile.video_metrics(current) == expected


def test_missing_thumbnail_badge_is_read_from_its_row_crop(monkeypatch):
    current = PhoneScreen((ScreenLine("D 45", 380, 1457, 462, 1491),), b"image")
    monkeypatch.setattr(PhoneScreen, "region_text", lambda _, box, **kwargs: "D 21" if box[0] == 8 else "unrelated")
    assert list(mobile.grid_observations(current, 820).values()) == [21, 45]


def test_crop_failure_preserves_visible_neighbour_counter(monkeypatch):
    current = PhoneScreen((ScreenLine("D 45", 380, 1457, 462, 1491),), b"image")
    def failed(*args, **kwargs):
        raise mobile.VMOSCloudError("OCR timeout")
    monkeypatch.setattr(PhoneScreen, "region_text", failed)
    assert list(mobile.grid_observations(current, 820).values()) == [45]


@pytest.mark.parametrize("badge,expected", [("D 0", [0, 0, 0, 3]), ("D O", [0, 0, 0, 3]), ("0", [3])])
def test_grid_separator_recovers_entire_zero_row_without_inventing_counts(monkeypatch, badge, expected):
    image = Image.new("RGB", (1080, 2400), "black")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 1328, 1079, 1329), fill="white")
    for col in range(3):
        draw.line([(col*360+20,1282),(col*360+42,1294),(col*360+20,1306),(col*360+20,1282)],fill="white",width=3)
        draw.rectangle((col*360+60,1283,col*360+80,1305),outline="white",width=3)
    raw = BytesIO(); image.save(raw, format="PNG")
    current = PhoneScreen((ScreenLine("D 3", 18, 1768, 105, 1802),), raw.getvalue())
    monkeypatch.setattr(PhoneScreen, "region_text", lambda _, box, **kwargs: badge if 1200 < box[1] < 1400 else "")
    assert list(mobile.grid_observations(current, 840).values()) == expected


def test_uniform_empty_cell_is_not_an_observed_zero(monkeypatch):
    image = Image.new("RGB", (1080, 2400), "white")
    raw = BytesIO(); image.save(raw,format="PNG")
    current = PhoneScreen((ScreenLine("O O", 738,1768,820,1802),),raw.getvalue())
    monkeypatch.setattr(PhoneScreen,"region_text",lambda *args,**kwargs: "")
    assert mobile.grid_observations(current,840) == {}


async def fixture_phone(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    url = f"https://www.tiktok.com/@{login}/video/7709000000000000001"
    async with SessionMaker() as s:
        p = await s.get(Post, pid);p.status = PostStatus.published;p.post_url = url
        await s.commit()
    return pid, aid, url, vid


@pytest.mark.parametrize("matching", [True, False])
@pytest.mark.parametrize("footer", [True, False])
async def test_phone_count_is_bound_only_to_exact_video_url(auth_client, monkeypatch, matching, footer):
    pid, aid, url, vid = await fixture_phone(auth_client, monkeypatch)
    @asynccontextmanager
    async def client():yield object()
    profile = SimpleNamespace(has_handle=lambda _: True, find=lambda *a, **k: None,
                              selected_profile_tab=lambda _: (0, 800), lines=(), words=())
    video = PhoneScreen((ScreenLine("Просмотры: 42", 20, 2290, 500, 2340),))
    phone = SimpleNamespace(verify_account=AsyncMock(return_value=False), _tap=AsyncMock(),
                            profile=SimpleNamespace(back=AsyncMock()),
                            _share_url=AsyncMock(return_value=url if matching else url+'123'))
    monkeypatch.setattr(mobile.vmos_tiktok, "client", client)
    monkeypatch.setattr(mobile, "TikTokPhone", lambda *a, **k: phone)
    monkeypatch.setattr(mobile, "screen", AsyncMock(side_effect=[profile, video if footer else PhoneScreen(())]))
    monkeypatch.setattr(mobile, "grid_tiles", lambda *_: [(150, 1100)])
    monkeypatch.setattr(mobile, "grid_observations", lambda *_: {(150, 1100): 42})
    result = await mobile.collect_phone_metrics(str(aid), {pid: url})
    assert result == ({pid: {"views": 42}} if matching else {})
    phone.verify_account.assert_awaited_once_with(allow_switch=False)
    assert phone._share_url.await_args.kwargs == {"selected_video": True, "verify_public": False}
    async with SessionMaker() as s:
        assert (await s.get(Post, pid)).status is PostStatus.published
        leases = list(await s.scalars(select(VmosTask).where(VmosTask.phase == "metrics_completed")))
        assert len(leases) == 1 and leases[0].status == ("success" if matching else "failed")


async def test_metrics_do_not_take_phone_before_scheduled_publication(auth_client, monkeypatch):
    pid, aid, url, vid = await fixture_phone(auth_client, monkeypatch)
    async with SessionMaker() as s:
        s.add(Post(account_id=aid, video_id=vid, status=PostStatus.scheduled,
                   scheduled_time=datetime.now(UTC)+timedelta(minutes=1)))
        await s.commit()
    client = AsyncMock()
    monkeypatch.setattr(mobile.vmos_tiktok, "client", client)
    assert await mobile.collect_phone_metrics(str(aid), {pid: url}) == {}
    client.assert_not_called()
    async with SessionMaker() as s:
        assert not list(await s.scalars(select(VmosTask).where(VmosTask.operation == "live_control")))


async def test_timeout_keeps_completed_counter_and_next_tile_cursor(auth_client, monkeypatch):
    pid, aid, url, vid = await fixture_phone(auth_client, monkeypatch)
    @asynccontextmanager
    async def client():yield object()
    profile = SimpleNamespace(has_handle=lambda _: True, find=lambda *a, **k: None,
                              selected_profile_tab=lambda _: (0, 800), lines=(), words=())
    video = PhoneScreen((ScreenLine("Просмотры: 42", 20, 2290, 500, 2340),))
    phone = SimpleNamespace(verify_account=AsyncMock(return_value=False), _tap=AsyncMock(),
                            profile=SimpleNamespace(back=AsyncMock()),
                            _share_url=AsyncMock(side_effect=[url, TimeoutError()]))
    monkeypatch.setattr(mobile.vmos_tiktok, "client", client)
    monkeypatch.setattr(mobile, "TikTokPhone", lambda *a, **k: phone)
    monkeypatch.setattr(mobile, "screen", AsyncMock(side_effect=[profile, video, video]))
    monkeypatch.setattr(mobile, "grid_observations", lambda *_: {(150, 1100): 42, (510, 1100): 21})
    result = await mobile.collect_phone_metrics(str(aid), {pid: url, pid+1: url+'123'})
    assert result == {pid: {"views": 42}}
    async with SessionMaker() as s:
        lease = await s.scalar(select(VmosTask).where(VmosTask.phase == "metrics_completed"))
        assert lease.status == "success" and lease.result_json["next_tile"] == 1


@pytest.mark.parametrize("reason,first_x", [("new_post", 150), ("grid_changed", 150), ("unchanged", 510)])
async def test_grid_cursor_resets_only_when_posts_or_grid_change(auth_client, monkeypatch, reason, first_x):
    pid, aid, url, vid = await fixture_phone(auth_client, monkeypatch)
    async with SessionMaker() as s:
        s.add(VmosTask(id=-444, account_id=aid, pad_code="PAD", operation="live_control",
                       status="success", phase="metrics_completed",
                       result_json={"next_tile": 1, "tracked_post_ids": [pid] if reason == "new_post" else [pid, pid+1],
                                    "grid_size": 1 if reason == "grid_changed" else 2}))
        await s.commit()
    @asynccontextmanager
    async def client():yield object()
    profile = SimpleNamespace(has_handle=lambda _: True, find=lambda *a, **k: None,
                              selected_profile_tab=lambda _: (0, 800), lines=(), words=())
    video = PhoneScreen((ScreenLine("Просмотры: 42", 20, 2290, 500, 2340),))
    phone = SimpleNamespace(verify_account=AsyncMock(return_value=False), _tap=AsyncMock(),
                            profile=SimpleNamespace(back=AsyncMock()),
                            _share_url=AsyncMock(side_effect=[url+'123', TimeoutError()]))
    monkeypatch.setattr(mobile.vmos_tiktok, "client", client)
    monkeypatch.setattr(mobile, "TikTokPhone", lambda *a, **k: phone)
    monkeypatch.setattr(mobile, "screen", AsyncMock(side_effect=[profile, video, video]))
    monkeypatch.setattr(mobile, "grid_observations", lambda *_: {(150, 1100): 42, (510, 1100): 21})
    assert await mobile.collect_phone_metrics(str(aid), {pid: url, pid+1: url+'123'}) == {pid+1: {"views": 42}}
    assert phone._tap.await_args_list[0].args == (first_x, 1100)
