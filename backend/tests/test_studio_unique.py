import subprocess

import pytest

from app.core.errors import Invalid
from app.services.ffmpeg import ffmpeg_bin, probe
from app.services.studio_uniquizer import UniqueSettings, apply, read_settings


def test_unique_settings_reject_invalid_transform_ranges():
    for values in ({"speed": 0}, {"speed": 9}, {"zoom": 0.5}, {"brightness": 3}):
        with pytest.raises(Invalid):
            read_settings({"uniquization": values})


async def test_unchanged_unique_settings_keep_original_path(tmp_path):
    source = tmp_path / "source.mp4"
    assert await apply(source, tmp_path / "output.mp4", UniqueSettings()) == source


async def test_unique_batch_cannot_use_approval_for_different_settings(auth_client):
    from uuid import UUID
    from app.db.base import SessionMaker
    from app.db.models import StudioOutput, StudioOutputStatus
    from app.services.studio_uniquizer import signature

    created = await auth_client.post("/studio/projects", json={
        "name": "Approval consistency", "settingsJson": {"uniquization": {"speed": 1.1}}})
    assert created.status_code == 201
    identifier = created.json()["id"]
    async with SessionMaker() as session:
        session.add(StudioOutput(project_id=UUID(identifier), variant_number=1, kind="preview",
                                 status=StudioOutputStatus.ready, approved=True,
                                 metadata_json={"uniquizationSignature": signature({"uniquization": {"speed": 1}})}))
        await session.commit()
    result = await auth_client.post(f"/studio/projects/{identifier}/generate", json={"count": 2})
    assert result.status_code == 409
    assert result.json()["code"] == "PREVIEW_NOT_APPROVED"


@pytest.mark.real_ffmpeg
async def test_unique_render_mirrors_video_changes_duration_and_keeps_audio(tmp_path):
    source, target = tmp_path / "source.mp4", tmp_path / "result.mp4"
    subprocess.run([ffmpeg_bin(), "-nostdin", "-f", "lavfi", "-i", "color=c=blue:s=160x284:r=30:d=4.8",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=4.8", "-vf",
                    "drawbox=x=0:y=0:w=iw/2:h=ih:color=red:t=fill", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", "-shortest", "-y", str(source)],
                   capture_output=True, check=True, timeout=30)
    result = await apply(source, target, UniqueSettings(speed=1.2, mirror=True, zoom=1.04,
                                                       brightness=0.02, saturation=0.9))
    media = await probe(result)
    assert media.has_audio and media.audio_codec == "aac"
    assert media.video_codec == "h264" and (media.width, media.height) == (1080, 1920)
    assert 3.9 <= media.duration <= 4.2
    frame = subprocess.run([ffmpeg_bin(), "-nostdin", "-loglevel", "error", "-i", str(result),
                            "-vf", "scale=32:32", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                           capture_output=True, check=True, timeout=30).stdout
    left, right = (16 * 32 + 4) * 3, (16 * 32 + 28) * 3
    assert frame[left + 2] > frame[left]  # Left half is now blue.
    assert frame[right] > frame[right + 2]  # Right half is now red.
