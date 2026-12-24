"""Per-variant image placement over the shared renderer; no project-wide edits."""
import uuid
from pydantic import ValidationError
from app.core.errors import Invalid
from app.db.models import MediaAsset
from app.schemas.auto_creatives import BannerPlacement
from app.services.storage import storage


async def validate_plan_banner(session, owner, plan):
    raw = plan.get("bannerOverlay")
    if raw is None:
        return None
    try:
        banner = BannerPlacement.model_validate(raw)
    except ValidationError:
        raise Invalid("Проверьте настройки баннера", "INVALID_BANNER") from None
    asset = await session.get(MediaAsset, banner.asset_id)
    if (not asset or asset.user_id != owner or asset.type.value not in {"image", "banner", "logo"}
            or asset.status.value != "ready" or not banner.rights_confirmed
            or not asset.source_path or not storage.exists(asset.source_path)):
        raise Invalid("Выберите доступный баннер и подтвердите права", "INVALID_BANNER")
    if banner.mode != 'END_CARD' and banner.start_sec >= float(plan.get("duration", 0)):
        raise Invalid("Баннер появляется после окончания одного из роликов", "INVALID_BANNER_TIME")
    return asset


def banner_overlays(plan, configured, duration):
    """None explicitly removes a banner; an absent key preserves legacy design."""
    if "bannerOverlay" in plan:
        raw = plan["bannerOverlay"]
        if raw is None:
            return []
        banner = BannerPlacement.model_validate(raw)
        start = max(0, duration-3) if banner.mode == "END_CARD" else banner.start_sec
        return [{"type":"image", "assetId":str(banner.asset_id), "zone":"custom",
            "xPct":banner.x_pct, "yPct":banner.y_pct, "widthPct":banner.width_pct,
            "heightPct":banner.height_pct, "startSec":start, "endSec":min(duration,banner.end_sec) if banner.end_sec is not None else duration,
            "safeZone":True, "fadeIn":banner.mode=="DYNAMIC", "fadeOut":banner.mode=="DYNAMIC"}]
    mode = plan.get("bannerMode", "NO_BANNER")
    banners = [dict(b) for b in configured if b.get("type")=="image"] if mode!="NO_BANNER" else []
    for banner in banners:
        if mode=="LATE_BANNER":banner.update(startSec=min(float(plan.get("bannerStart",3)),duration-1),endSec=duration)
        elif mode=="END_CARD":banner.update(startSec=max(0,duration-3),endSec=duration)
        else:banner.update(startSec=0,endSec=duration)
        if mode=="STATIC_TOP":banner["zone"]="top-center"
        elif mode=="STATIC_BOTTOM":banner["zone"]="bottom-center"
        elif mode=="DYNAMIC":banner.update(startSec=min(float(plan.get("bannerStart",4)),duration-2),endSec=duration,fadeIn=True,fadeOut=True)
    return banners
