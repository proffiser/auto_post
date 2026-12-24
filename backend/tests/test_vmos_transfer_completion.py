"""A MediaStore size is insufficient when the transfer has a known checksum."""
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest

from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError


async def test_preallocated_video_waits_for_matching_checksum(monkeypatch):
    async with VMOSCloudClient('test-access', 'test-secret') as client:
        post = AsyncMock(side_effect=[[{'taskId': 5}], [{'taskId': 5, 'taskStatus': 1}]])
        command = AsyncMock(return_value='_display_name=autopost-12-345.mp4, _size=21')
        checksum = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr(client, 'post', post)
        monkeypatch.setattr(client, 'phone_command', command)
        monkeypatch.setattr(client, 'phone_video_matches', checksum)
        monkeypatch.setattr('app.services.vmos_cloud.asyncio.sleep', AsyncMock())
        await client.push_video_url('PAD', 'https://example.test/video', 'autopost-12-345.mp4',
                                    expected_size=21, expected_sha256='a'*64)
        assert checksum.await_count == 2
        assert post.await_count == 2


async def test_matching_size_with_bad_checksum_stops_at_transfer_deadline(monkeypatch):
    clock = iter((0, 0, 500))
    monkeypatch.setattr('app.services.vmos_cloud.time', SimpleNamespace(monotonic=lambda: next(clock)))
    async with VMOSCloudClient('test-access', 'test-secret') as client:
        post = AsyncMock(side_effect=[[{'taskId': 5}], [{'taskId': 5, 'taskStatus': 1}]])
        checksum = AsyncMock(return_value=False)
        monkeypatch.setattr(client, 'post', post)
        monkeypatch.setattr(client, 'phone_command', AsyncMock(return_value='_display_name=autopost-12-345.mp4, _size=21'))
        monkeypatch.setattr(client, 'phone_video_matches', checksum)
        monkeypatch.setattr('app.services.vmos_cloud.asyncio.sleep', AsyncMock())
        with pytest.raises(VMOSCloudError):
            await client.push_video_url('PAD', 'https://example.test/video', 'autopost-12-345.mp4',
                                        expected_size=21, expected_sha256='a'*64)
        checksum.assert_awaited_once()
        assert post.await_count == 2
