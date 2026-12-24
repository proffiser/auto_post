"""TikTok actions on a bound VMOS phone.

VMOS templates execute in the TikTok app. A successful VMOS task is only
evidence that the template finished; it is not proof of a public post.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.config import settings
from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError

LOGIN_FLOW = "TikTok Auto Login"
PROFILE_FLOW = "Edit TikTok Profile"
WARMUP_FLOW = "TikTok Automatic Account Warm-up - Enhanced"
PUBLISH_FLOW = "TikTok Publish Video"


@dataclass(frozen=True)
class MobileFlow:
    task_id: int
    script_id: int
    script_version: int | None


def client() -> VMOSCloudClient:
    return VMOSCloudClient(
        settings.vmos_access_key, settings.vmos_secret_key,
        base_url=settings.vmos_base_url,
    )


async def dispatch(vmos: VMOSCloudClient, pad_code: str, flow_name: str,
                   params: dict) -> MobileFlow:
    await vmos.require_device(pad_code)
    details = await vmos.require_flow("tiktok", flow_name)
    available = vmos.flow_parameters(details)
    unknown = set(params) - set(available)
    if unknown:
        raise VMOSCloudError("Параметры сценария VMOS изменились")
    required = {key for key, row in available.items()
                if not row.get("isNotRequired", False)}
    if required - set(params):
        raise VMOSCloudError("У сценария VMOS появились новые обязательные параметры")
    task_id = await vmos.dispatch_flow(pad_code, int(details["id"]), params)
    return MobileFlow(task_id, int(details["id"]), details.get("version"))


async def edit_profile(vmos: VMOSCloudClient, pad_code: str, *,
                       bio: str | None = None, nickname: str | None = None,
                       avatar: Path | None = None) -> MobileFlow:
    if not (bio or nickname or avatar):
        raise ValueError("Укажите описание, имя или изображение")
    params: dict = {}
    if bio is not None:
        params["简介"] = bio
    if nickname is not None:
        params["昵称"] = nickname
    if avatar is not None:
        if avatar.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise ValueError("Аватар должен быть JPG, PNG или WebP")
        if avatar.stat().st_size > 10 * 1024 * 1024:
            raise ValueError("Аватар должен быть меньше 10 МБ")
        url = await vmos.upload_file(avatar)
        params["头像"] = [{"name": avatar.name, "url": url}]
    return await dispatch(vmos, pad_code, PROFILE_FLOW, params)


async def login(vmos: VMOSCloudClient, pad_code: str, *,
                username: str, password: str,
                totp_secret: str | None = None) -> MobileFlow:
    if not username or not password:
        raise ValueError("Для входа нужны логин и пароль аккаунта")
    params = {"account": username, "password": password}
    if totp_secret:
        params["2FA密钥"] = totp_secret
    return await dispatch(vmos, pad_code, LOGIN_FLOW, params)


async def warmup(vmos: VMOSCloudClient, pad_code: str, *,
                 video_count: int = 30, new_account: bool = True) -> MobileFlow:
    if not 1 <= video_count <= 60:
        raise ValueError("За один заход можно просмотреть от 1 до 60 видео")
    # Шаблон оставлен для совместимости, но лайки и подписки выключены
    # на всех сеансах, независимо от возраста аккаунта.
    params = {
        "账号类型": "new" if new_account else "old",
        "浏览视频数量": video_count,
        "关注概率": 0,
        "推荐页点赞概率": 0,
        "推荐页收藏概率": 0,
        "搜索页点赞概率": 0,
        "搜索页收藏概率": 0,
        "看评论概率": 10,
        "看评论页数": 1,
        "评论点赞概率": 0,
    }
    return await dispatch(vmos, pad_code, WARMUP_FLOW, params)


async def publish(vmos: VMOSCloudClient, pad_code: str, video: Path,
                  caption: str, *, video_url: str | None = None) -> MobileFlow:
    if not video.is_file() or video.suffix.lower() != ".mp4":
        raise ValueError("Для публикации нужен готовый MP4")
    if video_url is not None and not video_url.startswith("https://"):
        raise ValueError("Ссылка на видео должна использовать HTTPS")
    url = video_url or await vmos.upload_file(video)
    return await dispatch(vmos, pad_code, PUBLISH_FLOW, {
        # VMOS's "video" flow parameter is a URL string. A file-object list
        # is rejected by batch-dispatch with business code 400.
        "视频": url,
        "文案": caption,
    })
