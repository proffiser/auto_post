"""A VMOS upload must reach the exact clone, with MP4 name and intact bytes."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError
from app.services.vmos_video import prepare_clone_video

NAME = "autopost-12-345.mp4"
DIGEST = "a" * 64
PACKAGE = "com.zhiliaoapp.musically"


@pytest.mark.asyncio
async def test_large_mp4_upload_uses_explicit_filename_and_mime(tmp_path):
    source = tmp_path / "legacy.mov"
    source.write_bytes(b"mp4-content")

    def handle(request):
        assert b'filename="autopost-12-345.mp4"' in request.content
        assert b"Content-Type: video/mp4" in request.content
        assert b"mp4-content" in request.content
        return httpx.Response(200, json={"code": 200, "data": {
            "downloadUrl": "https://file.vmoscloud.com/video/test.mp4",
        }})

    async with VMOSCloudClient("test-access", "test-secret",
                               transport=httpx.MockTransport(handle)) as client:
        await client.upload_file(source, filename=NAME)


@pytest.mark.asyncio
async def test_clone_video_copies_verified_root_file_and_scans_assigned_user():
    commands = []

    async def command(_pad, cmd):
        commands.append(cmd)
        if cmd.startswith("dumpsys"):
            return f"topResumedActivity: u16 {PACKAGE}/MainActivity"
        if cmd.startswith("if test -f /data/media/16/"):
            return ""
        if cmd.startswith("if test -f /data/media/0/") or cmd.startswith("mkdir"):
            return DIGEST + " file"
        if cmd.startswith("content call --user 16"):
            return "Result: Bundle[{android.intent.extra.STREAM=Supplier{}}]"
        raise AssertionError(cmd)

    await prepare_clone_video(SimpleNamespace(phone_command=command), "PAD", NAME,
                              android_user_id=16, package_name=PACKAGE,
                              expected_sha256=DIGEST)
    assert any("cp -p /data/media/0/DCIM/" in c for c in commands)
    assert commands[-1].endswith(f"/storage/emulated/16/DCIM/{NAME}")


@pytest.mark.asyncio
async def test_clone_video_does_not_write_into_a_different_foreground_user():
    command = AsyncMock(return_value=f"topResumedActivity: u15 {PACKAGE}/MainActivity")
    with pytest.raises(VMOSCloudError, match="другая копия"):
        await prepare_clone_video(SimpleNamespace(phone_command=command), "PAD", NAME,
                                  android_user_id=16, package_name=PACKAGE,
                                  expected_sha256=DIGEST)
    assert command.await_count == 1


@pytest.mark.asyncio
async def test_clone_video_never_overwrites_an_existing_mismatched_file():
    command = AsyncMock(side_effect=[
        f"topResumedActivity: u16 {PACKAGE}/MainActivity", "b" * 64 + " file",
    ])
    with pytest.raises(VMOSCloudError, match="не совпало"):
        await prepare_clone_video(SimpleNamespace(phone_command=command), "PAD", NAME,
                                  android_user_id=16, package_name=PACKAGE,
                                  expected_sha256=DIGEST)
    assert command.await_count == 2


@pytest.mark.asyncio
async def test_clone_video_reuses_matching_file_but_requires_media_scan():
    command = AsyncMock(side_effect=[
        f"topResumedActivity: u16 {PACKAGE}/MainActivity", DIGEST + " file",
        "Exception: scan failed",
    ])
    with pytest.raises(VMOSCloudError, match="не смогла прочитать"):
        await prepare_clone_video(SimpleNamespace(phone_command=command), "PAD", NAME,
                                  android_user_id=16, package_name=PACKAGE,
                                  expected_sha256=DIGEST)
    assert all("cp -p" not in call.args[1] for call in command.await_args_list)
