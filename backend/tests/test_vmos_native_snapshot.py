import base64
import gzip
import hashlib
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services import vmos_native_snapshot as snapshot
from app.services.vmos_cloud import VMOSCloudError

PKG = "com.instagram.android"
XML = ('<hierarchy><node package="' + PKG + '" enabled="false">'
       '<node package="' + PKG + '" text="fixture_owner" enabled="true"/>'
       '<node package="other.app" text="foreign"/></node></hierarchy>').encode()


def reader_with(data=XML, *, header=None):
    encoded = base64.b64encode(gzip.compress(data)).decode()
    calls = []

    async def command(pad, text):
        calls.append(text)
        if "app_process" in text:
            assert "timeout 15" in text and "sha256sum" in text
            assert text.count("grep topResumedActivity") == 2
            assert text.count("grep -Fc ' u17 com.instagram.android/'") == 2
            assert "am get-current-user" not in text
            assert "tr -d '\\r\\n'" in text
            return (header if header is not None else str(len(encoded)) + " file") + "\n" + encoded[:1800]
        if text.startswith("dd "):
            skip = int(re.search(r"skip=(\d+)", text)[1])
            return encoded[skip:skip+1800]
        assert text.startswith("rm -f /data/local/tmp/nerra-native-")
        return ""

    vmos = SimpleNamespace(phone_command=AsyncMock(side_effect=command))
    return SimpleNamespace(vmos=vmos, pad_code="PAD", package_name=PKG, android_user_id=17), calls


async def test_live_tree_preserves_disabled_ancestor_and_filters_other_apps():
    reader, calls = reader_with()
    nodes = await snapshot.fresh_native_nodes(reader)
    assert len(nodes) == 2
    assert nodes[1]["text"] == "fixture_owner"
    assert all(n["enabled"] == "false" for n in nodes)
    assert len(calls) == 1
    assert not any("input tap" in command or "am start" in command for command in calls)


@pytest.mark.parametrize("data,header", [
    (XML, "NERRA_NATIVE_UNAVAILABLE"),
    (XML, "64001 file"),
    (b"<hierarchy>", None),
    (b'<hierarchy><node package="other.app"/></hierarchy>', None),
    (b"x" * (2 * 1024 * 1024 + 1), None),
], ids=['unavailable', 'oversized', 'invalid-xml', 'wrong-app', 'expansion-limit'])
async def test_invalid_or_unbound_tree_never_becomes_identity(data, header):
    reader, _ = reader_with(data, header=header)
    with pytest.raises(VMOSCloudError):
        await snapshot.fresh_native_nodes(reader)


async def test_capture_is_rejected_if_foreground_user_changes(monkeypatch):
    reader, _ = reader_with()
    monkeypatch.setattr(snapshot, "foreground_profile", AsyncMock(side_effect=[17, 12]))
    monkeypatch.setattr(snapshot, "_ensure_reader", AsyncMock())
    with pytest.raises(VMOSCloudError, match="foreground changed"):
        await snapshot.read_busy_nodes(reader.vmos, "PAD", PKG)


async def test_wrong_package_never_runs_reader():
    client = SimpleNamespace(phone_command=AsyncMock())
    assert await snapshot.read_busy_nodes(client, "PAD", "untrusted.app") is None
    client.phone_command.assert_not_awaited()


async def test_existing_reader_hash_mismatch_cannot_be_overwritten():
    client = SimpleNamespace(phone_command=AsyncMock(return_value="bad-hash file"))
    with pytest.raises(VMOSCloudError, match="checksum"):
        await snapshot._ensure_reader(client, "PAD")
    assert client.phone_command.await_count == 1


def test_shipped_reader_matches_pinned_hash():
    assert hashlib.sha256(snapshot._ASSET.read_bytes()).hexdigest() == snapshot.NERRA_NATIVE_HASH


async def test_explicit_idle_failure_uses_live_tree_once(monkeypatch):
    from app.services.vmos_native_identity import read_native_profile_nodes
    fallback = AsyncMock(return_value=[{"package": PKG, "text": "fixture_owner"}])
    monkeypatch.setattr(snapshot, "read_busy_nodes", fallback)
    client = SimpleNamespace(phone_command=AsyncMock(side_effect=["NERRA_UI_BUSY", ""]))
    assert (await read_native_profile_nodes(client, "PAD", PKG))[0]["text"] == "fixture_owner"
    fallback.assert_awaited_once_with(client, "PAD", PKG)
