"""VMOS avatar links are scoped, signed and short-lived."""

from uuid import uuid4

import pytest
from datetime import UTC, datetime
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus, Video
from app.services import vmos_avatar_transfer as transfer
from app.services import vmos_video
from app.services.ffmpeg import MediaInfo
from app.services.storage import storage


def test_avatar_token_rejects_tampering_and_expiry(monkeypatch) -> None:
    asset_id, user_id = uuid4(), uuid4()
    monkeypatch.setattr(transfer.time, "time", lambda: 1_700_000_000)
    token = transfer.mint_avatar_token(asset_id, user_id)
    assert transfer.verify_avatar_token(token) == (asset_id, user_id)
    assert transfer.verify_avatar_token(token[:-1] + ("0" if token[-1] != "0" else "1")) is None
    monkeypatch.setattr(transfer.time, "time", lambda: 1_700_000_000 + transfer.TRANSFER_TTL_SECONDS + 1)
    assert transfer.verify_avatar_token(token) is None


def test_video_token_is_separate_from_avatar_and_expires(monkeypatch) -> None:
    user_id = uuid4()
    monkeypatch.setattr(transfer.time, "time", lambda: 1_700_000_000)
    token = transfer.mint_video_token(42, user_id)
    assert transfer.verify_video_token(token) == (42, user_id)
    assert transfer.verify_avatar_token(token) is None
    assert transfer.verify_video_token(token[:-1] + ("0" if token[-1] != "0" else "1")) is None
    monkeypatch.setattr(transfer.time, "time", lambda: 1_700_000_000 + transfer.VIDEO_TRANSFER_TTL_SECONDS + 1)
    assert transfer.verify_video_token(token) is None


@pytest.mark.asyncio
async def test_video_link_serves_extensionless_mp4_only_for_live_owned_post(auth_client, monkeypatch) -> None:
    async def probe(_path):
        return MediaInfo(video_codec="h264", container="mov,mp4,m4a,3gp,3g2,mj2")

    monkeypatch.setattr(vmos_video.ff, "probe", probe)
    content = b"\x00\x00\x00\x18ftypmp42" + b"test-video"
    created = await auth_client.post("/accounts", json={
        "platform": "tiktok", "username": "video_link_account", "password": "test-password",
    })
    assert created.status_code == 201, created.text
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == "video_link_account"))
        key = f"processed-videos/{account.user_id}/test-video_mp4"
        path = storage.path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        video = Video(user_id=account.user_id, processed_path=key)
        session.add(video)
        await session.flush()
        post = Post(account_id=account.id, video_id=video.id,
                    platform=account.platform, scheduled_time=datetime.now(UTC),
                    status=PostStatus.publishing)
        session.add(post)
        await session.commit()
        post_id, user_id = post.id, account.user_id

    token = transfer.mint_video_token(post_id, user_id)
    served = await auth_client.get(f"/vmos/transfer/video/{token}")
    assert served.status_code == 200
    assert served.content == content
    inspected = await auth_client.head(f"/vmos/transfer/video/{token}")
    assert inspected.status_code == 200
    assert inspected.content == b""
    assert inspected.headers["content-length"] == str(len(content))
    assert inspected.headers["content-type"] == "video/mp4"
    wrong_user = await auth_client.get(
        f"/vmos/transfer/video/{transfer.mint_video_token(post_id, uuid4())}"
    )
    assert wrong_user.status_code == 404
    assert (await auth_client.head(
        f"/vmos/transfer/video/{transfer.mint_video_token(post_id, uuid4())}"
    )).status_code == 404
    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        post.status = PostStatus.failed
        await session.commit()
    expired_state = await auth_client.get(f"/vmos/transfer/video/{token}")
    assert expired_state.status_code == 404
    assert (await auth_client.head(f"/vmos/transfer/video/{token}")).status_code == 404
