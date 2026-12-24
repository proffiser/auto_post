"""VMOS TikTok flows must fail closed when the vendor changes their contract."""

import pytest

from app.services import vmos_tiktok
from app.services.vmos_cloud import VMOSCloudError


class FakeVMOS:
    def __init__(self, keys: dict[str, dict]) -> None:
        self.keys = keys
        self.dispatched = None

    async def require_device(self, pad_code: str) -> dict:
        assert pad_code == "PAD-1"
        return {"padCode": pad_code}

    async def require_flow(self, platform: str, name: str) -> dict:
        assert platform == "tiktok"
        return {"id": 977, "version": 12, "name": name}

    def flow_parameters(self, _details: dict) -> dict:
        return self.keys

    async def dispatch_flow(self, pad_code: str, script_id: int, params: dict) -> int:
        self.dispatched = (pad_code, script_id, params)
        return 42


@pytest.mark.asyncio
async def test_login_passes_account_credentials_only_to_vendor() -> None:
    vmos = FakeVMOS({
        "account": {"isNotRequired": False},
        "password": {"isNotRequired": False},
        "2FA密钥": {"isNotRequired": True},
    })
    task = await vmos_tiktok.login(
        vmos, "PAD-1", username="new_account", password="secret-password",
        totp_secret="2fa-secret",
    )
    assert task.task_id == 42
    assert vmos.dispatched[2] == {
        "account": "new_account", "password": "secret-password",
        "2FA密钥": "2fa-secret",
    }


@pytest.mark.asyncio
async def test_warmup_does_not_follow_or_like_on_first_sessions() -> None:
    keys = {key: {"isNotRequired": False} for key in (
        "账号类型", "浏览视频数量", "关注概率", "推荐页点赞概率", "推荐页收藏概率",
        "搜索页点赞概率", "搜索页收藏概率", "看评论概率", "看评论页数", "评论点赞概率",
    )}
    vmos = FakeVMOS(keys)
    task = await vmos_tiktok.warmup(vmos, "PAD-1", video_count=30)
    assert task.task_id == 42
    params = vmos.dispatched[2]
    assert params["浏览视频数量"] == 30
    assert params["关注概率"] == params["推荐页点赞概率"] == 0


@pytest.mark.asyncio
async def test_changed_vendor_parameters_stop_dispatch() -> None:
    vmos = FakeVMOS({"unexpected_required": {"isNotRequired": False}})
    with pytest.raises(VMOSCloudError):
        await vmos_tiktok.warmup(vmos, "PAD-1")
    assert vmos.dispatched is None


@pytest.mark.asyncio
async def test_publish_uses_signed_video_url_without_multipart_upload(tmp_path) -> None:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    vmos = FakeVMOS({
        "视频": {"isNotRequired": False},
        "文案": {"isNotRequired": True},
    })
    flow = await vmos_tiktok.publish(
        vmos, "PAD-1", video, "caption",
        video_url="https://example.com/api/vmos/transfer/video/token",
    )
    assert flow.task_id == 42
    assert vmos.dispatched[2]["视频"] == "https://example.com/api/vmos/transfer/video/token"
