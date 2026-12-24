from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, Platform, Post, PostStatus, VmosTask
from app.services import vmos_instagram_stats as mobile
from app.services.vmos_cloud import VMOSCloudError
from tests.test_vmos_publication_review import pending

PACKAGE = "com.instagram.android"


@pytest.mark.parametrize('owner',['expected','other'])
async def test_busy_reels_navigation_still_requires_exact_native_owner(monkeypatch,owner):
    from app.services.vmos_native_identity import NativeScreenReadUnavailable
    phone=SimpleNamespace(vmos=object(),pad_code='PAD',package_name=PACKAGE,handle='expected',
        _open_app=AsyncMock(),verify_account=AsyncMock(),_recover_busy_native_profile=AsyncMock())
    nodes=[{'resource-id':PACKAGE+':id/action_bar_title','text':owner},
           {'clickable':'true','content-desc':'Редактировать профиль'}]
    monkeypatch.setattr(mobile,'read_native_profile_nodes',AsyncMock(side_effect=[NativeScreenReadUnavailable('busy'),nodes]))
    if owner=='expected':
        await mobile._ensure_owner_profile(phone)
    else:
        with pytest.raises(VMOSCloudError):await mobile._ensure_owner_profile(phone)
    phone._recover_busy_native_profile.assert_awaited_once()
    phone.verify_account.assert_awaited_once()


@pytest.mark.parametrize('after_navigation',['expected','other','unavailable'])
async def test_dynamic_reel_requires_verified_navigation_and_fresh_native_owner(monkeypatch,after_navigation):
    phone=SimpleNamespace(vmos=object(),pad_code='PAD',package_name=PACKAGE,handle='expected',
        _open_app=AsyncMock(),verify_account=AsyncMock())
    nodes=[{'resource-id':PACKAGE+':id/action_bar_title','text':after_navigation},
        {'clickable':'true','content-desc':'Редактировать профиль'}]
    read=AsyncMock(side_effect=[VMOSCloudError('Native identity is unavailable'),
        VMOSCloudError('still unavailable') if after_navigation=='unavailable' else nodes])
    monkeypatch.setattr(mobile,'read_native_profile_nodes',read)
    if after_navigation=='expected':await mobile._ensure_owner_profile(phone)
    else:
        with pytest.raises(VMOSCloudError):await mobile._ensure_owner_profile(phone)
    phone.verify_account.assert_awaited_once()
    assert read.await_count==2


def observed(author="expected", value="189 · Статистика"):
    return [{"resource-id": PACKAGE+":id/row_feed_photo_profile_name", "text": author},
            {"resource-id": PACKAGE+":id/inline_insights_text", "text": value}]


@pytest.mark.parametrize("text,value", [("189 · Статистика", 189), ("0 · Insights", 0),
                                        ("1,2K · Статистика", 1200), ("-- · Статистика", None),
                                        ("189 likes", None)])
def test_owner_inline_insights_only(text, value):
    assert mobile.owner_post_views(observed(value=text), PACKAGE, "expected") == (
        {"views": value} if value is not None else {})
    assert mobile.owner_post_views(observed("other", text), PACKAGE, "expected") == {}


async def fixture_phone(auth_client, monkeypatch):
    pid, aid, login, caption, vid = await pending(auth_client, monkeypatch)
    url = "https://www.instagram.com/reel/EXACT_media123/"
    async with SessionMaker() as session:
        a = await session.get(Account, aid); a.platform = Platform.instagram
        p = await session.get(Post, pid); p.status = PostStatus.published; p.post_url = url
        await session.commit()
    return pid, aid, login, url, vid


@pytest.mark.parametrize("author_matches", [True, False])
async def test_phone_uses_exact_media_intent_and_checks_owner(auth_client, monkeypatch, author_matches):
    pid, aid, login, url, vid = await fixture_phone(auth_client, monkeypatch)
    client = SimpleNamespace(phone_command=AsyncMock(return_value="Status: ok"))
    @asynccontextmanager
    async def connection(): yield client
    phone = SimpleNamespace(android_user_id=0, package_name=PACKAGE, _back=AsyncMock())
    monkeypatch.setattr(mobile.vmos_tiktok, "client", connection)
    monkeypatch.setattr(mobile, "InstagramPhone", lambda *a, **k: phone)
    monkeypatch.setattr(mobile, "_ensure_owner_profile", AsyncMock())
    monkeypatch.setattr(mobile, "read_native_profile_nodes", AsyncMock(return_value=observed(login if author_matches else "other")))
    result = await mobile.collect_instagram_phone_metrics(str(aid), {pid: url})
    assert result == ({pid: {"views": 189}} if author_matches else {})
    command = client.phone_command.await_args.args[1]
    assert "https://www.instagram.com/p/EXACT_media123/" in command
    assert "--user 0" in command and "-p com.instagram.android" in command
    async with SessionMaker() as s:
        lease = await s.scalar(select(VmosTask).where(VmosTask.phase == "metrics_completed"))
        assert lease.status == ("success" if author_matches else "failed")


async def test_phone_does_not_take_device_before_publication(auth_client, monkeypatch):
    pid, aid, login, url, vid = await fixture_phone(auth_client, monkeypatch)
    async with SessionMaker() as s:
        s.add(Post(account_id=aid, video_id=vid, status=PostStatus.scheduled,
                   scheduled_time=datetime.now(UTC)+timedelta(minutes=1)))
        await s.commit()
    client = AsyncMock(); monkeypatch.setattr(mobile.vmos_tiktok, "client", client)
    assert await mobile.collect_instagram_phone_metrics(str(aid), {pid: url}) == {}
    client.assert_not_called()


@pytest.mark.parametrize("url", ["https://example.org/reel/media/", "http://www.instagram.com/reel/media/",
                                 "https://www.instagram.com/reel/a/; echo secret"])
def test_untrusted_media_urls_are_rejected(url):
    assert mobile.instagram_media_code(url) is None
