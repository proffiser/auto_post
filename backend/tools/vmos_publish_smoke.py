"""Check publication module compatibility without network, credentials or posting.

Run from backend, or pipe this file to Python in the candidate app container.
"""
import inspect
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import templating
from app.services.publisher import PublishError
from app.services.vmos_cloud import VMOSCloudClient
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_publisher import validate_phone_caption
from app.services.vmos_screen import PhoneScreen
from app.services.vmos_video import prepare_clone_video


def main():
    required = (
        "find", "find_word", "has_handle", "red_pixels", "region_text",
        "gallery_video_tab_selected", "selected_profile_tab",
        "public_grid_tile_y", "video_menu_y", "copy_link_icon",
    )
    missing = [name for name in required if not callable(getattr(PhoneScreen, name, None))]
    assert not missing, f"Publication screen dependencies missing: {missing}"
    assert "filename" in inspect.signature(VMOSCloudClient.upload_file).parameters
    assert callable(TikTokPhone._allow_publish_permissions)
    assert callable(TikTokPhone._close_camera)
    assert callable(prepare_clone_video)
    caption = "#GTA #shorts #гта6 #нарезки #игры"
    assert templating.hashtag_count(caption) == templating.TIKTOK_APP_HASHTAG_LIMIT == 5
    validate_phone_caption(caption)
    try:
        validate_phone_caption(caption + " #six")
    except PublishError:
        pass
    else:
        raise AssertionError("Six hashtags must be rejected before phone actions")
    print(json.dumps({"publishDependenciesCompatible": True, "phoneActions": 0}))


if __name__ == "__main__":
    main()
