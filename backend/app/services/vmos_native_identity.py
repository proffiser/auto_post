"""Read an exact native TikTok owner identity without onboarding database models."""
import base64
from contextlib import suppress
import re
import uuid
import xml.etree.ElementTree as ET
import zlib

from app.services.vmos_cloud import VMOSCloudError


class NativeScreenReadUnavailable(VMOSCloudError):
    """The native hierarchy was unreadable; this is not proof of logout."""

    def __init__(self, reason: str = "unavailable"):
        self.reason = reason
        super().__init__(
            "Не удалось прочитать экран приложения: интерфейс ещё обновляется. Проверка аккаунта не завершена."
            if reason == "busy" else
            "Не удалось прочитать экран приложения. Проверка аккаунта не завершена."
        )


def native_profile_owner(nodes: list[dict[str, str]]) -> str | None:
    labels = {
        value.strip().casefold()
        for node in nodes
        if node.get("enabled", "true") == "true"
        and node.get("class") != "android.widget.EditText"
        for value in (node.get("text", ""), node.get("content-desc", ""))
        if value.strip()
    }
    edit = labels & {"edit profile", "редактировать профиль", "изменить профиль", "modifier le profil"}
    own_tools = bool(labels & {"создать историю", "create story"}) and bool(
        labels & {"приватные видео", "private videos"}
    )
    setup = bool(labels & {"добавить описание", "add bio"} or own_tools) and bool(
        labels & {"меню профиля", "profile menu"}
    )
    if not edit and not setup:
        return None
    headers = set()
    for node in nodes:
        if node.get("enabled", "true") != "true" or node.get("class") == "android.widget.EditText":
            continue
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
        if not bounds or int(bounds[2]) > 750:
            continue
        value = node.get("text", "").strip()
        if re.fullmatch(r"@[A-Za-z0-9._]{2,24}", value):
            headers.add(value[1:].casefold())
        elif node.get("resource-id", "").split("/")[-1] in {
            "profile_username", "unique_id", "user_unique_id"
        } and re.fullmatch(r"[A-Za-z0-9._]{2,24}", value):
            headers.add(value.casefold())
    if len(headers) != 1:
        raise VMOSCloudError("Native TikTok account identity is ambiguous")
    return headers.pop()


def native_editor_handle(nodes: list[dict[str, str]]) -> str | None:
    """Read the value alongside Username, not its unreliable accessibility hint."""
    visible = [n for n in nodes if n.get("enabled", "true") == "true"
               and n.get("class") != "android.widget.EditText"]
    titles = {"изменить профиль", "edit profile", "modifier le profil"}
    if not any(n.get("text", "").strip().casefold() in titles for n in visible):
        return None
    labels = {"имя пользователя", "username", "nom d'utilisateur"}
    candidates = set()
    for label in visible:
        if label.get("text", "").strip().casefold() not in labels:
            continue
        box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", label.get("bounds", ""))
        if not box:
            continue
        left, top, right, bottom = map(int, box.groups())
        if not (0 <= left < right <= 450 and 500 <= top < bottom <= 1400):
            continue
        for value in visible:
            bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value.get("bounds", ""))
            handle = value.get("text", "").strip()
            if not bounds or not re.fullmatch(r"[A-Za-z0-9._]{2,24}", handle):
                continue
            x1, y1, x2, y2 = map(int, bounds.groups())
            if x1 >= right and x2 > x1 and top <= y1 < y2 <= bottom:
                candidates.add(handle.casefold())
    if len(candidates) > 1:
        raise VMOSCloudError("Native TikTok editor identity is ambiguous")
    if not candidates:
        return None
    handle = candidates.pop()
    links = {m.group(1).casefold() for n in visible
             if (m := re.fullmatch(r"(?:https?://)?(?:www\.)?tiktok\.com/@([A-Za-z0-9._]{2,24})",
                                  n.get("text", "").strip(), re.I))}
    if links and links != {handle}:
        raise VMOSCloudError("Native TikTok editor identity is ambiguous")
    return handle


async def read_native_profile_nodes(
    vmos, pad_code: str, package: str = "com.zhiliaoapp.musically",
) -> list[dict[str, str]]:
    if not re.fullmatch(r"[A-Za-z0-9_.]+", package):
        raise ValueError("Invalid Android package")
    path = "/sdcard/nerra-identity-" + uuid.uuid4().hex
    try:
        raw = await vmos.phone_command(
            pad_code,
            f"if uiautomator dump --compressed {path}.xml >{path}.log 2>&1 "
            f"&& [ -s {path}.xml ]; then "
            f"gzip -c {path}.xml | base64 | tr -d '\\r\\n' > {path}.b64; "
            f"wc -c {path}.b64; head -c 1800 {path}.b64; "
            f"elif grep -Fq 'could not get idle state' {path}.log; "
            "then printf 'NERRA_UI_BUSY'; else printf 'NERRA_UI_UNAVAILABLE'; fi",
        )
        if raw.strip() == "NERRA_UI_BUSY":
            from app.services.vmos_native_snapshot import read_busy_nodes
            try:
                current = await read_busy_nodes(vmos, pad_code, package)
            except (VMOSCloudError, OSError, ValueError):
                current = None
            if current:
                return current
            raise NativeScreenReadUnavailable("busy")
        header, _, chunk = raw.partition("\n")
        size = int(header.split()[0])
        if not 0 < size <= 64000:
            raise ValueError()
        encoded = "".join(chunk.split())
        while len(encoded) < size:
            chunk = await vmos.phone_command(
                pad_code, f"dd if={path}.b64 bs=1 skip={len(encoded)} count=1800 2>/dev/null",
            )
            if not chunk.strip():
                raise ValueError()
            encoded += "".join(chunk.split())
        if len(encoded) != size:
            raise ValueError()
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        decoded = decoder.decompress(base64.b64decode(encoded, validate=True), 2 * 1024 * 1024)
        if not decoder.eof:
            raise ValueError()
        root = ET.fromstring(decoded)
        nodes = []
        pending = [(root, False)]
        while pending:
            node, disabled = pending.pop()
            disabled = disabled or node.get("enabled") == "false"
            if node.tag == "node" and node.get("package") == package:
                attrs = dict(node.attrib)
                if disabled:
                    attrs["enabled"] = "false"
                nodes.append(attrs)
            pending.extend((child, disabled) for child in reversed(list(node)))
        if not nodes:
            raise ValueError()
        return nodes
    except (ValueError, IndexError, zlib.error, ET.ParseError):
        raise NativeScreenReadUnavailable() from None
    finally:
        with suppress(Exception):
            await vmos.phone_command(pad_code, f"rm -f {path}.xml {path}.b64 {path}.log")


def native_editor_nickname(nodes: list[dict[str, str]]) -> str | None:
    """Read the actual Name value; accessibility hints can remain unchanged."""
    return _native_editor_text(nodes, {"имя", "name", "nom"})


def native_editor_bio(nodes: list[dict[str, str]]) -> str | None:
    return _native_editor_text(nodes, {"описание", "bio"}, multiline=True)


def _native_editor_text(nodes: list[dict[str, str]], labels: set[str],
                        *, multiline: bool = False) -> str | None:
    if native_editor_handle(nodes) is None:
        return None
    visible = [n for n in nodes if n.get("enabled", "true") == "true"
               and n.get("class") != "android.widget.EditText"]
    values = set()
    for label in visible:
        if label.get("text", "").strip().casefold() not in labels:
            continue
        box = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", label.get("bounds", ""))
        if not box:
            continue
        left, top, right, bottom = map(int, box.groups())
        if not (0 <= left < right <= 450 and 500 <= top < bottom <= 1800):
            continue
        for value in visible:
            bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value.get("bounds", ""))
            text = value.get("text", "").strip()
            if not bounds or not text:
                continue
            x1, y1, x2, y2 = map(int, bounds.groups())
            limit = 1900 if multiline else bottom
            if x1 >= right and x2 > x1 and top <= y1 < bottom and y1 < y2 <= limit:
                values.add(text)
    if len(values) > 1:
        raise VMOSCloudError("Native TikTok profile field is ambiguous")
    return next(iter(values), None)


async def read_native_profile_owner(
    vmos, pad_code: str, package: str = "com.zhiliaoapp.musically",
) -> str | None:
    return native_profile_owner(await read_native_profile_nodes(vmos, pad_code, package))


async def read_native_editor_handle(
    vmos, pad_code: str, package: str = "com.zhiliaoapp.musically",
) -> str | None:
    return native_editor_handle(await read_native_profile_nodes(vmos, pad_code, package))
