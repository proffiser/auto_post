"""Контракт подписанных запросов VMOS и безопасной передачи видео."""

import hashlib
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services.vmos_cloud import (MediaProviderUnavailable, VMOSCloudClient,
                                     VMOSCloudError, media_provider_unavailable,
                                     proxy_payload, video_transfer_timeout)


def test_video_transfer_timeout_scales_for_large_files() -> None:
    assert video_transfer_timeout(10 * 1024 * 1024) == 300
    assert video_transfer_timeout(86 * 1024 * 1024) > 300
    assert video_transfer_timeout(300 * 1024 * 1024) == 1800


def test_moderate_transfer_can_finish_gallery_registration_after_slow_download() -> None:
    # A 27 MB transfer previously expired at the expected last byte, before
    # the receiver renamed its temporary file and registered the gallery row.
    seconds_to_last_byte = 27 * 1024 * 1024 / (64 * 1024)
    assert video_transfer_timeout(27 * 1024 * 1024) >= seconds_to_last_byte + 120


def test_media_provider_error_is_not_mistaken_for_missing_video() -> None:
    assert media_provider_unavailable("Error while accessing provider:media\nandroid.os.DeadObjectException")
    assert not media_provider_unavailable("No result found.")


async def test_status_524_retries_same_task_without_dispatching_command_twice(monkeypatch):
    async with VMOSCloudClient('synthetic','synthetic') as client:
        calls=[]
        async def post(endpoint,payload):
            calls.append((endpoint,payload))
            if endpoint.endswith('asyncCmd'):return [{'taskId':551}]
            if len(calls)==2:raise VMOSCloudError('VMOS HTTP 524')
            return [{'taskId':551,'taskStatus':3,'taskResult':'done'}]
        monkeypatch.setattr(client,'post',post)
        monkeypatch.setattr('app.services.vmos_cloud.asyncio.sleep',AsyncMock())
        assert await client.phone_command('PAD','synthetic action')=='done'
        assert sum(endpoint.endswith('asyncCmd') for endpoint,_ in calls)==1
        assert [payload for endpoint,payload in calls if endpoint.endswith('padTaskDetail')]==[{'taskIds':[551]}]*2


async def test_dispatch_timeout_is_never_retried_as_a_status_read(monkeypatch):
    async with VMOSCloudClient('synthetic','synthetic') as client:
        post=AsyncMock(side_effect=VMOSCloudError('VMOS HTTP 524'))
        monkeypatch.setattr(client,'post',post)
        with pytest.raises(VMOSCloudError):await client.phone_command('PAD','synthetic action')
        post.assert_awaited_once()


@pytest.mark.asyncio
async def test_provider_mov_name_is_recovered_only_after_size_and_hash_match(monkeypatch):
    async with VMOSCloudClient("access", "secret") as client:
        digest = "a" * 64
        command = AsyncMock(side_effect=["missing", "", f"21\n{digest} source.mov", f"{digest} target.mp4", "Bundle"])
        monkeypatch.setattr(client, "phone_command", command)
        assert await client.phone_video_matches("PAD", "autopost-12-345.mp4", 21, digest)
        calls = [c.args[1] for c in command.await_args_list]
        assert "/autopost-12-345.mov" in calls[2]
        assert "cp -p" in calls[3] and "if ! test -e" in calls[3]
        assert "scan_file" in calls[4]


@pytest.mark.asyncio
@pytest.mark.parametrize("observed", ["20\n" + "a" * 64 + " source", "21\n" + "b" * 64 + " source", ""])
async def test_provider_mov_mismatch_is_never_copied(monkeypatch, observed):
    async with VMOSCloudClient("access", "secret") as client:
        command = AsyncMock(side_effect=["missing", "", observed])
        monkeypatch.setattr(client, "phone_command", command)
        assert not await client.phone_video_matches("PAD", "autopost-12-345.mp4", 21, "a" * 64)
        assert all("cp -p" not in c.args[1] for c in command.await_args_list)


@pytest.mark.asyncio
async def test_provider_mov_recovery_does_not_overwrite_partial_canonical_file(monkeypatch):
    async with VMOSCloudClient("access", "secret") as client:
        command = AsyncMock(side_effect=["10", "EXISTS"])
        monkeypatch.setattr(client, "phone_command", command)
        assert not await client.phone_video_matches("PAD", "autopost-12-345.mp4", 21, "a" * 64)
        assert command.await_count == 2


@pytest.mark.asyncio
async def test_video_transfer_stops_when_android_media_provider_is_unavailable(monkeypatch) -> None:
    async with VMOSCloudClient("access", "secret") as client:
        async def post(path, _payload):
            if path.endswith("uploadFileV3"):
                return [{"taskId": 5}]
            return [{"taskId": 5, "taskStatus": 1}]

        monkeypatch.setattr(client, "post", post)
        command = AsyncMock(return_value="Error while accessing provider:media\nandroid.os.DeadObjectException")
        monkeypatch.setattr(client, "phone_command", command)
        monkeypatch.setattr("app.services.vmos_cloud.asyncio.sleep", AsyncMock())
        with pytest.raises(MediaProviderUnavailable):
            await client.push_video_url("PAD-1", "https://stage.example/video/token",
                                        "autopost-12-345.mp4", expected_size=21)
        assert command.await_count == 3


@pytest.mark.asyncio
async def test_video_transfer_accepts_matching_phone_file_when_media_query_fails(monkeypatch) -> None:
    digest = "a" * 64
    async with VMOSCloudClient("access", "secret") as client:
        async def post(path, _payload):
            return [{"taskId": 5}] if path.endswith("uploadFileV3") else [
                {"taskId": 5, "taskStatus": 1}]

        async def phone_command(_pad, command):
            if command.startswith("content query"):
                return "Error while accessing provider:media\nandroid.os.DeadObjectException"
            if command.startswith("stat "):
                return "21\n"
            if command.startswith("sha256sum "):
                return f"{digest}  /sdcard/DCIM/autopost-12-345.mp4\n"
            raise AssertionError(command)

        monkeypatch.setattr(client, "post", post)
        monkeypatch.setattr(client, "phone_command", phone_command)
        await client.push_video_url("PAD-1", "https://stage.example/video/token",
                                    "autopost-12-345.mp4", expected_size=21,
                                    expected_sha256=digest)


def test_proxy_payload_uses_existing_proxy_without_leaking_it() -> None:
    payload = proxy_payload("socks5://operator:secret@gate.example:1080", "PAD-1")
    assert payload == {
        "padCodes": ["PAD-1"], "enable": True, "proxyType": "proxy",
        "proxyName": "socks5", "ip": "gate.example", "port": 1080,
        "account": "operator", "password": "secret", "model": "bypass",
        "bypassPackageList": [], "bypassIpList": [], "bypassDomainList": [],
    }


@pytest.mark.asyncio
async def test_signed_get_and_post_use_exact_wire_body(monkeypatch) -> None:
    monkeypatch.setattr("app.services.vmos_cloud.time.time", lambda: 1_700_000_000)
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        signed = (
            request.url.query.decode()
            if request.method == "GET"
            else request.content.decode("utf-8")
        )
        expected = hashlib.sha256(
            f"secret1700000000{request.url.path}{signed}".encode("utf-8")
        ).hexdigest()
        assert request.headers["x-access-key"] == "access"
        assert request.headers["x-timestamp"] == "1700000000"
        assert request.headers["x-sign"] == expected
        seen.append((request.method, request.url.path, signed))
        return httpx.Response(200, json={"code": 200, "data": []})

    async with VMOSCloudClient("access", "secret", transport=httpx.MockTransport(handle)) as client:
        await client.list_devices()
        await client.list_skus(14)
    assert seen == [
        ("POST", "/vcpcloud/api/padApi/userPadList", '{"padCode":null}'),
        ("GET", "/vcpcloud/api/padApi/getCloudGoodList", "androidVersion=14"),
    ]


@pytest.mark.asyncio
async def test_upload_video_uses_multipart_then_push_and_wait(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("app.services.vmos_cloud.time.time", lambda: 1_700_000_000)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video content")
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/uploadFile"):
            assert request.headers["x-sign"] == hashlib.sha256(
                b"secret1700000000/vcpcloud/api/padApi/uploadFile"
            ).hexdigest()
            assert b"video content" in request.content
            return httpx.Response(200, json={"code": 200, "data": {
                "downloadUrl": "https://file.vmoscloud.com/video/clip.mp4"
            }})
        if request.url.path.endswith("/uploadFileV3"):
            body = json.loads(request.content)
            assert body == {
                "padCodes": ["PAD-1"],
                "url": "https://file.vmoscloud.com/video/clip.mp4",
                "fileName": "clip.mp4", "customizeFilePath": "/DCIM/", "autoInstall": 0,
            }
            return httpx.Response(200, json={"code": 200, "data": [{"taskId": 42}]})
        return httpx.Response(200, json={"code": 200, "data": [
            {"taskId": 42, "taskStatus": 3}
        ]})

    async with VMOSCloudClient("access", "secret", transport=httpx.MockTransport(handle)) as client:
        ids = await client.push_video("PAD-1", video)
        await client.wait_operation(ids, file=True)
    assert ids == [42]
    assert [path.rsplit("/", 1)[-1] for path in calls] == [
        "uploadFile", "uploadFileV3", "fileTaskDetail",
    ]


@pytest.mark.asyncio
async def test_signed_video_transfer_uses_verified_gallery_file_even_if_vmos_task_lags() -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/uploadFileV3"):
            assert json.loads(request.content) == {
                "padCodes": ["PAD-1"], "url": "https://stage.example/video/token",
                "fileName": "autopost-12-345.mp4", "customizeFilePath": "/DCIM/",
                "autoInstall": 0,
            }
            return httpx.Response(200, json={"code": 200, "data": [{"taskId": 5}]})
        if request.url.path.endswith("/asyncCmd"):
            assert "autopost-12-345.mp4" in json.loads(request.content)["scriptContent"]
            return httpx.Response(200, json={"code": 200, "data": [{"taskId": 6}]})
        return httpx.Response(200, json={"code": 200, "data": [{
            "taskId": 6, "taskStatus": 3,
            "taskResult": "Row: 0 _display_name=autopost-12-345.mp4, _size=21",
        }]})

    async with VMOSCloudClient("access", "secret", transport=httpx.MockTransport(handle)) as client:
        await client.push_video_url("PAD-1", "https://stage.example/video/token",
                                    "autopost-12-345.mp4", expected_size=21)
        with pytest.raises(ValueError):
            await client.push_video_url("PAD-1", "http://internal/video",
                                        "autopost-12.mp4", expected_size=21)
    assert [path.rsplit("/", 1)[-1] for path in calls] == [
        "uploadFileV3", "asyncCmd", "padTaskDetail",
    ]


@pytest.mark.asyncio
async def test_error_does_not_echo_vendor_body_or_proxy_secret() -> None:
    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={
            "code": 1116, "msg": "operator:secret@gate.example rejected",
        })

    async with VMOSCloudClient("access", "secret", transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(VMOSCloudError) as caught:
            await client.set_proxy("PAD-1", "socks5://operator:secret@gate.example:1080")
    assert "secret" not in str(caught.value)
    assert "1116" in str(caught.value)


@pytest.mark.asyncio
async def test_screenshot_refuses_untrusted_vendor_url(monkeypatch) -> None:
    async with VMOSCloudClient("access", "secret") as client:
        async def untrusted(_path, _payload):
            return [{"padCode": "PAD-1", "success": True,
                     "url": "https://127.0.0.1/api/agent/pad/screenshot"}]

        monkeypatch.setattr(client, "post", untrusted)
        with pytest.raises(VMOSCloudError, match="безопасную ссылку"):
            await client.screenshot("PAD-1")


@pytest.mark.asyncio
async def test_flow_discovery_and_wait_do_not_expose_task_params() -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[-1]
        calls.append(path)
        if path == "list":
            data = {"list": [{"id": 977, "name": "TikTok Publish Video"}]}
        elif path == "get" and "scripts" in request.url.path:
            data = {"id": 977, "content": json.dumps({"startParamMap": [
                {"key": "视频", "type": "video", "isNotRequired": False},
                {"key": "文案", "type": "string", "isNotRequired": True},
            ]})}
        else:
            data = {"id": 10, "status": "success", "params": '{"password":"secret"}'}
        return httpx.Response(200, json={"code": 200, "data": data})

    async with VMOSCloudClient("access", "secret", transport=httpx.MockTransport(handle)) as client:
        details = await client.require_flow("tiktok", "TikTok Publish Video")
        assert set(client.flow_parameters(details)) == {"视频", "文案"}
        result = await client.wait_flow(10)
    assert result["status"] == "success"
    assert "params" not in result
    assert calls == ["list", "get", "get"]
