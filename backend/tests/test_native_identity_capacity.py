import base64
import gzip
import hashlib
import re
import xml.etree.ElementTree as ET

import pytest

from app.services.device_capacity import phone_capacity
from app.services.vmos_native_identity import (native_profile_owner, read_native_profile_owner,
                                               native_editor_handle, native_editor_nickname,
                                               native_editor_bio)
from app.services.vmos_cloud import VMOSCloudError


def nodes(handle="expected"):
    return [
        {"text": "@" + handle, "bounds": "[0,300][400,400]", "enabled": "true"},
        {"text": "Добавить описание", "bounds": "[0,600][400,700]", "enabled": "true"},
        {"content-desc": "Меню профиля", "bounds": "[900,100][1000,200]", "enabled": "true"},
    ]


def test_override_changes_only_selected_phone(monkeypatch):
    monkeypatch.setenv("VMOS_ACCOUNT_CAPACITY_OVERRIDES", '{"phone-a":5}')
    assert phone_capacity("phone-a") == 5
    assert phone_capacity("phone-b") == 3


@pytest.mark.parametrize("raw", ["[]", '{"phone-a":0}', '{"phone-a":true}', "invalid"])
def test_invalid_capacity_does_not_silently_remove_limits(monkeypatch, raw):
    monkeypatch.setenv("VMOS_ACCOUNT_CAPACITY_OVERRIDES", raw)
    with pytest.raises(RuntimeError):
        phone_capacity("phone-a")


def test_native_owner_requires_controls_and_unique_header():
    assert native_profile_owner(nodes()) == "expected"
    assert native_profile_owner(nodes("another")) == "another"
    assert native_profile_owner(nodes()[:2]) is None
    with pytest.raises(VMOSCloudError):
        native_profile_owner(nodes() + [nodes("another")[0]])


def test_native_owner_remains_recognizable_after_bio_is_filled():
    current = nodes()
    current[1] = {"text": "A saved bio", "bounds": "[0,600][400,700]"}
    assert native_profile_owner(current) is None
    current += [{"content-desc": "Создать историю"},
                {"content-desc": "Приватные видео"}]
    assert native_profile_owner(current) == "expected"
    current[-1]["enabled"] = "false"
    assert native_profile_owner(current) is None


@pytest.mark.asyncio
async def test_native_identity_transport_reads_chunks_and_cleans_private_xml():
    root = ET.Element("hierarchy")
    for item in nodes():
        ET.SubElement(root, "node", {**item, "package": "com.zhiliaoapp.musically"})
    for index in range(150):
        ET.SubElement(root, "node", {"package": "another.package",
                                   "text": hashlib.sha256(str(index).encode()).hexdigest()})
    encoded = base64.b64encode(gzip.compress(ET.tostring(root))).decode()
    assert len(encoded) > 1800

    class Client:
        commands = []
        async def phone_command(self, pad, command):
            self.commands.append(command)
            if command.startswith("if uiautomator"):
                return str(len(encoded)) + "\n" + encoded[:1800]
            if command.startswith("dd if="):
                start = int(re.search(r"skip=(\d+)", command)[1])
                return encoded[start:start + 1800]
            if command.startswith("rm -f"):
                return ""
            raise AssertionError(command)

    client = Client()
    assert await read_native_profile_owner(client, "PAD") == "expected"
    assert client.commands[-1].startswith("rm -f /sdcard/nerra-identity-")


@pytest.mark.asyncio
async def test_invalid_identity_transport_still_cleans_temporary_data():
    class Client:
        commands = []
        async def phone_command(self, pad, command):
            self.commands.append(command)
            return "invalid"

    client = Client()
    with pytest.raises(VMOSCloudError):
        await read_native_profile_owner(client, "PAD")
    assert client.commands[-1].startswith("rm -f")


def editor_nodes(username="clip5t6pd"):
    return [
        {"text": "Изменить профиль", "bounds": "[300,110][780,172]"},
        {"text": "Имя", "bounds": "[79,706][388,841]"},
        {"text": "different_nickname", "bounds": "[388,706][956,841]"},
        {"content-desc": "Имя пользователя, 0", "bounds": "[34,841][1046,976]"},
        {"text": "Имя пользователя", "bounds": "[79,841][388,976]"},
        {"text": username, "bounds": "[388,841][956,976]"},
        {"text": "tiktok.com/@" + username, "bounds": "[388,994][956,1093]"},
    ]


def test_editor_identity_reads_username_value_not_zero_hint_or_nickname():
    assert native_editor_handle(editor_nodes()) == "clip5t6pd"
    assert native_editor_handle(editor_nodes("other_account")) == "other_account"
    assert native_editor_handle(editor_nodes()[1:]) is None
    assert native_editor_handle(editor_nodes()[:5]) is None


def test_editor_identity_rejects_conflicting_values_or_public_link():
    with pytest.raises(VMOSCloudError, match="ambiguous"):
        native_editor_handle(editor_nodes() + [
            {"text": "different", "bounds": "[400,850][900,970]"},
        ])
    changed = editor_nodes()
    changed[-1]["text"] = "tiktok.com/@another_account"
    with pytest.raises(VMOSCloudError, match="ambiguous"):
        native_editor_handle(changed)


def test_nickname_reads_actual_value_instead_of_stale_hint():
    current = editor_nodes()
    current.append({"content-desc": "Имя, Добавить имя", "bounds": "[34,706][1046,841]"})
    current[2]["text"] = "VOLT"
    assert native_editor_nickname(current) == "VOLT"
    current[2]["enabled"] = "false"
    assert native_editor_nickname(current) is None
    assert native_editor_nickname(current[1:]) is None


def test_nickname_rejects_ambiguous_readback_and_input_text():
    with pytest.raises(VMOSCloudError, match="ambiguous"):
        native_editor_nickname(editor_nodes() + [
            {"text": "another name", "bounds": "[400,710][900,830]"},
        ])
    current = editor_nodes()
    current[2]["class"] = "android.widget.EditText"
    assert native_editor_nickname(current) is None


def test_bio_reads_wrapped_value_without_including_neighboring_rows():
    current = editor_nodes() + [
        {"text": "Описание", "bounds": "[79,1271][388,1361]"},
        {"text": "First line\nSecond line", "bounds": "[388,1271][956,1529]"},
        {"text": "Местоимение", "bounds": "[79,1552][388,1687]"},
        {"text": "Добавить местоимения", "bounds": "[388,1552][956,1687]"},
    ]
    assert native_editor_bio(current) == "First line\nSecond line"
