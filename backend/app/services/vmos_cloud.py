"""Минимальный клиент VMOS Cloud OpenAPI для пилота на одном устройстве.

Не включает автоматическую публикацию: её можно привязать к планировщику лишь
после проверки реального входа, доставки файла и подтверждения поста.
Документация: https://cloud.vmoscloud.com/vmoscloud/doc/en/server/OpenAPI.html
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import re
import secrets
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import httpx

from app.services import proxies
from app.core.config import settings


class VMOSCloudError(RuntimeError):
    """Нормализованная ошибка без тела запроса, ключей и пароля прокси."""


class VMOSScreenUnavailable(VMOSCloudError):
    """Both fresh screen transports are unavailable; never an upload result."""

    def __init__(self):
        super().__init__("Не удалось получить свежий экран телефона. Ожидаем восстановления связи VMOS.")


class MediaProviderUnavailable(VMOSCloudError):
    """Android's media database is unavailable on this phone."""

    def __init__(self) -> None:
        super().__init__("VMOS не смог проверить видео в медиатеке телефона")


def media_provider_unavailable(output: str) -> bool:
    return ("Error while accessing provider:media" in output
            or "android.os.DeadObjectException" in output)


def video_transfer_timeout(expected_size: int) -> float:
    """Allow large VMOS transfers time to finish at a slow phone download rate."""
    # Leave time for download finalisation, MediaStore and checksum probes.
    return min(1800.0, max(300.0, 120.0 + expected_size / (64 * 1024)))


def proxy_payload(raw: str, pad_code: str) -> dict:
    """Перевести уже привязанный к аккаунту прокси в формат VMOS."""
    canonical = proxies.normalize(raw)
    if not canonical:
        raise ValueError("У аккаунта нет прокси")
    parsed = urlsplit(canonical)
    if parsed.scheme not in {"http", "https", "socks5", "socks5h"}:
        raise ValueError("VMOS поддерживает только HTTP(S) и SOCKS5 прокси")
    if not parsed.hostname or not parsed.port:
        raise ValueError("Не удалось разобрать адрес прокси")
    return {
        "padCodes": [pad_code],
        "enable": True,
        "proxyType": "proxy",
        "proxyName": "socks5" if parsed.scheme.startswith("socks5") else "http-relay",
        "ip": parsed.hostname,
        "port": parsed.port,
        "account": unquote(parsed.username or ""),
        "password": unquote(parsed.password or ""),
        "model": "bypass",
        "bypassPackageList": [],
        "bypassIpList": [],
        "bypassDomainList": [],
    }


def task_ids(data: object) -> list[int]:
    records = data if isinstance(data, list) else [data]
    return [int(row["taskId"]) for row in records if isinstance(row, dict) and row.get("taskId")]


class VMOSCloudClient:
    def __init__(
        self,
        access_key: str,
        secret_key: str,
        *,
        base_url: str = "https://api.vmoscloud.com",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not access_key or not secret_key:
            raise ValueError("Укажите VMOS_ACCESS_KEY и VMOS_SECRET_KEY в backend/.env")
        if not base_url.startswith("https://"):
            raise ValueError("VMOS_BASE_URL должен использовать HTTPS")
        self._access_key = access_key
        self._secret_key = secret_key
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=transport,
        )

    async def __aenter__(self) -> VMOSCloudClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._http.aclose()

    def _headers(self, path: str, signed_body: str, *, json_body: bool = True) -> dict[str, str]:
        stamp = str(int(time.time()))
        signature = hashlib.sha256(
            f"{self._secret_key}{stamp}{path}{signed_body}".encode("utf-8")
        ).hexdigest()
        headers = {
            "X-Access-Key": self._access_key,
            "X-Timestamp": stamp,
            "X-Sign": signature,
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    @staticmethod
    def _data(response: httpx.Response) -> object:
        try:
            envelope = response.json()
        except ValueError as exc:
            raise VMOSCloudError(f"VMOS вернул некорректный ответ (HTTP {response.status_code})") from exc
        if not isinstance(envelope, dict):
            raise VMOSCloudError("VMOS вернул некорректный формат ответа")
        code = envelope.get("code")
        if response.status_code >= 400 or str(code) != "200":
            # Тело ответа может содержать присланные нами параметры, поэтому
            # его не включаем в исключение и журналы.
            raise VMOSCloudError(f"VMOS отклонил запрос (HTTP {response.status_code}, code {code})")
        return envelope.get("data")

    async def post(self, path: str, payload: dict) -> object:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            response = await self._http.post(
                path,
                content=body.encode("utf-8"),
                headers=self._headers(path, body),
            )
        except httpx.HTTPError as exc:
            raise VMOSCloudError("Не удалось связаться с VMOS") from exc
        return self._data(response)

    async def get(self, path: str, query: str = "") -> object:
        try:
            response = await self._http.get(
                path + (f"?{query}" if query else ""),
                headers=self._headers(path, query, json_body=False),
            )
        except httpx.HTTPError as exc:
            raise VMOSCloudError("Не удалось связаться с VMOS") from exc
        return self._data(response)

    async def list_devices(self) -> list[dict]:
        result = await self.post("/vcpcloud/api/padApi/userPadList", {"padCode": None})
        if not isinstance(result, list):
            raise VMOSCloudError("VMOS не вернул список устройств")
        return result

    async def require_device(self, pad_code: str) -> dict:
        for device in await self.list_devices():
            if device.get("padCode") == pad_code:
                return device
        raise VMOSCloudError("Устройство не найдено в вашем аккаунте VMOS")

    async def sdk_token(self, pad_code: str) -> str:
        """Issue a VMOS H5 SDK token scoped to one cloud phone."""
        result = await self.post(
            "/vcpcloud/api/padApi/stsTokenByPadCode", {"padCode": pad_code}
        )
        token = result.get("token") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token:
            raise VMOSCloudError("VMOS не выдал токен для просмотра телефона")
        return token

    async def list_skus(self, android_version: int = 13) -> object:
        return await self.get(
            "/vcpcloud/api/padApi/getCloudGoodList", f"androidVersion={android_version}"
        )

    async def set_proxy(self, pad_code: str, proxy: str) -> list[int]:
        return task_ids(await self.post(
            "/vcpcloud/api/padApi/setProxy", proxy_payload(proxy, pad_code)
        ))

    async def restart_device(self, pad_code: str) -> None:
        ids = task_ids(await self.post(
            "/vcpcloud/api/padApi/restart", {"padCodes": [pad_code]}
        ))
        await self.wait_operation(ids, restart=True, timeout=240)

    async def upload_file(self, path: Path, *, filename: str | None = None) -> str:
        if not path.is_file():
            raise FileNotFoundError("Готовый видеофайл не найден")
        if filename is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", filename):
            raise ValueError("Недопустимое имя загружаемого файла")
        upload_name = filename or path.name
        endpoint = "/vcpcloud/api/padApi/uploadFile"
        try:
            with path.open("rb") as handle:
                response = await self._http.post(
                    endpoint,
                    files={"file": (upload_name, handle,
                                    mimetypes.guess_type(upload_name)[0] or "application/octet-stream")},
                    headers=self._headers(endpoint, "", json_body=False),
                    timeout=httpx.Timeout(900.0, connect=10.0),
                )
        except httpx.HTTPError as exc:
            raise VMOSCloudError("Не удалось загрузить видео в VMOS") from exc
        data = self._data(response)
        url = data.get("downloadUrl") if isinstance(data, dict) else None
        if not isinstance(url, str) or not url.startswith("https://"):
            raise VMOSCloudError("VMOS не вернул ссылку загруженного файла")
        return url

    async def push_video(self, pad_code: str, path: Path) -> list[int]:
        download_url = await self.upload_file(path)
        result = await self.post("/vcpcloud/api/padApi/uploadFileV3", {
            "padCodes": [pad_code],
            "url": download_url,
            "fileName": path.name,
            "customizeFilePath": "/DCIM/",
            "autoInstall": 0,
        })
        return task_ids(result)

    async def push_image_url(self, pad_code: str, url: str, filename: str) -> None:
        """Deliver an image through VMOS's URL transfer to the phone gallery."""
        if not url.startswith("https://") or not filename.startswith("avatar-"):
            raise ValueError("Недопустимый источник аватара")
        result = await self.post("/vcpcloud/api/padApi/uploadFileV3", {
            "padCodes": [pad_code], "url": url, "fileName": filename,
            "customizeFilePath": "/DCIM/", "autoInstall": 0,
        })
        await self.wait_operation(task_ids(result))

    async def push_video_url(self, pad_code: str, url: str, filename: str,
                             *, expected_size: int,
                             expected_sha256: str | None = None) -> None:
        """Deliver a signed video URL and verify the complete file on the phone.

        VMOS sometimes leaves its transfer task in a running state after the
        file has reached Android. The MediaStore row and exact byte count are
        the relevant evidence for the following TikTok gallery step.
        """
        if (not url.startswith("https://") or expected_size < 1 or
                not re.fullmatch(r"autopost-[1-9][0-9]*(?:-[1-9][0-9]*)?\.mp4", filename)):
            raise ValueError("Недопустимый источник видео для телефона")
        if expected_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise ValueError("Недопустимая контрольная сумма видео")
        result = await self.post("/vcpcloud/api/padApi/uploadFileV3", {
            "padCodes": [pad_code], "url": url, "fileName": filename,
            "customizeFilePath": "/DCIM/", "autoInstall": 0,
        })
        ids = task_ids(result)
        if not ids:
            raise VMOSCloudError("VMOS не вернул номер передачи видео")
        deadline = time.monotonic() + video_transfer_timeout(expected_size)
        query = (
            "content query --uri content://media/external/video/media "
            "--projection _display_name:_size "
            f"--where \"_display_name='{filename}'\""
        )
        media_errors = 0
        while time.monotonic() < deadline:
            try:
                media = await self.phone_command(pad_code, query)
            except VMOSCloudError:
                media = ""
            if media_provider_unavailable(media):
                media_errors += 1
                if media_errors >= 3 and expected_sha256 is None:
                    raise MediaProviderUnavailable()
            else:
                media_errors = 0
            if expected_sha256 is None and f"_display_name={filename}, _size={expected_size}" in media:
                return
            if expected_sha256 is not None:
                try:
                    if await self.phone_video_matches(pad_code, filename, expected_size,
                                                      expected_sha256):
                        return
                except VMOSCloudError:
                    pass
            rows = await self.post("/vcpcloud/api/padApi/padTaskDetail", {"taskIds": ids})
            if isinstance(rows, list) and any(
                isinstance(row, dict) and row.get("taskId") in ids
                and int(row.get("taskStatus") or 0) < 0 for row in rows
            ):
                raise VMOSCloudError("VMOS не смог передать видео на телефон")
            await asyncio.sleep(3)
        if media_errors:
            raise MediaProviderUnavailable()
        raise VMOSCloudError("Видео не появилось в галерее телефона за отведённое время")

    async def phone_video_matches(self, pad_code: str, filename: str,
                                  expected_size: int, expected_sha256: str) -> bool:
        """Verify the actual DCIM file when shell MediaStore queries are broken."""
        if (not re.fullmatch(r"autopost-[1-9][0-9]*(?:-[1-9][0-9]*)?\.mp4", filename)
                or expected_size < 1 or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)):
            raise ValueError("Недопустимые данные для проверки видео")
        path = f"/sdcard/DCIM/{filename}"
        size = await self.phone_command(pad_code, f"stat -c %s {path}")
        if size.strip() != str(expected_size):
            return await self._normalize_downloaded_video_name(
                pad_code, filename, expected_size, expected_sha256,
            )
        digest = await self.phone_command(pad_code, f"sha256sum {path}")
        return digest.split(maxsplit=1)[0].lower() == expected_sha256 if digest.strip() else False

    async def _normalize_downloaded_video_name(self, pad_code: str, filename: str,
                                               expected_size: int, expected_sha256: str) -> bool:
        """VMOS may label an MP4 as MOV, ignoring the requested filename/MIME."""
        target = f"/sdcard/DCIM/{filename}"
        # Never replace an existing or partially transferred canonical file.
        present = await self.phone_command(
            pad_code, f"if test -e {target}; then echo EXISTS; fi",
        )
        if present.strip():
            return False
        source = f"/sdcard/DCIM/{filename[:-4]}.mov"
        observed = await self.phone_command(
            pad_code, f"if test -f {source}; then stat -c %s {source}; sha256sum {source}; fi",
        )
        rows = observed.strip().splitlines()
        if (len(rows) != 2 or rows[0].strip() != str(expected_size)
                or not rows[1].split() or rows[1].split()[0].lower() != expected_sha256):
            return False
        copied = await self.phone_command(
            pad_code, f"if ! test -e {target}; then cp -p {source} {target} && restorecon {target}; fi; "
                      f"sha256sum {target}",
        )
        if not copied.strip() or copied.split()[0].lower() != expected_sha256:
            return False
        # Gallery registration is best effort here; the assigned clone gets
        # its own checked scan in prepare_clone_video before UI selection.
        await self.phone_command(
            pad_code, "content call --user 0 --uri content://media --method scan_file "
                      f"--arg /storage/emulated/0/DCIM/{filename}",
        )
        return True

    async def wait_operation(self, ids: list[int], *, file: bool = False,
                             restart: bool = False, timeout: float = 180) -> None:
        if not ids:
            raise VMOSCloudError("VMOS не вернул номер задачи")
        endpoint = ("/vcpcloud/api/padApi/padExecuteTaskInfo" if restart else
                    "/vcpcloud/api/padApi/fileTaskDetail" if file else
                    "/vcpcloud/api/padApi/padTaskDetail")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = await self._operation_status(endpoint, ids, deadline)
            rows = {int(row["taskId"]): row for row in data if isinstance(row, dict)} if isinstance(data, list) else {}
            if all(identifier in rows for identifier in ids):
                states = [int(rows[identifier].get("taskStatus", 0)) for identifier in ids]
                if any(state < 0 for state in states):
                    raise VMOSCloudError("Задача VMOS завершилась ошибкой")
                if all(state == 3 for state in states):
                    return
            await asyncio.sleep(3)
        raise VMOSCloudError("VMOS не завершил задачу за отведённое время")

    async def _operation_status(self, endpoint: str, ids: list[int], deadline: float):
        """Retry a read for the same task IDs; never dispatch the action twice."""
        for attempt in range(3):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                async with asyncio.timeout(min(12, remaining)):
                    return await self.post(endpoint, {"taskIds": ids})
            except (VMOSCloudError, TimeoutError) as exc:
                transient = isinstance(exc, TimeoutError) or isinstance(exc.__cause__, httpx.TransportError) or bool(
                    re.search(r"HTTP (?:429|502|503|504|524)\b", str(exc)))
                if not transient or attempt == 2:
                    raise VMOSCloudError("VMOS не вернул состояние уже запущенной задачи") from None
                await asyncio.sleep(min(attempt + 1, max(0, deadline - time.monotonic())))
        raise VMOSCloudError("VMOS не вернул состояние уже запущенной задачи")

    async def phone_command(self, pad_code: str, script: str, *, timeout: float = 45) -> str:
        """Run a phone shell command and return its bounded VMOS task result."""
        ids = task_ids(await self.post("/vcpcloud/api/padApi/asyncCmd", {
            "padCodes": [pad_code], "scriptContent": script,
        }))
        if len(ids) != 1:
            raise VMOSCloudError("VMOS не запустил команду на телефоне")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows = await self._operation_status("/vcpcloud/api/padApi/padTaskDetail", ids, deadline)
            row = next((item for item in rows if isinstance(item, dict)
                        and item.get("taskId") == ids[0]), None) if isinstance(rows, list) else None
            if row:
                state = int(row.get("taskStatus") or 0)
                if state < 0:
                    raise VMOSCloudError("Команда VMOS на телефоне завершилась с ошибкой")
                if state == 3:
                    return str(row.get("taskResult") or "")
            await asyncio.sleep(2)
        raise VMOSCloudError("Телефон VMOS не ответил вовремя")

    async def phone_tap(self, pad_code: str, x: int, y: int,
                        *, width: int = 1080, height: int = 2400) -> None:
        ids = task_ids(await self.post("/vcpcloud/api/padApi/simulateTouch", {
            "padCodes": [pad_code], "width": width, "height": height,
            "pointCount": 1,
            "positions": [
                {"actionType": 0, "x": x, "y": y, "nextPositionWaitTime": 110},
                {"actionType": 1, "x": x, "y": y, "nextPositionWaitTime": 110},
            ],
        }))
        await self.wait_operation(ids)

    async def phone_input_text(self, pad_code: str, value: str) -> None:
        ids = task_ids(await self.post("/vcpcloud/api/padApi/inputText", {
            "padCodes": [pad_code], "text": value,
        }))
        await self.wait_operation(ids)

    async def screenshot(self, pad_code: str) -> bytes:
        """Fresh reads only. ADB callback avoids the vendor's image edge."""
        from app.services import vmos_frames
        fallback = settings.vmos_screenshot_fallback_enabled and vmos_frames.callback_origin() is not None
        cooldowns = getattr(self, "_screen_cooldowns", {})
        self._screen_cooldowns = cooldowns
        self.last_screenshot_info = {"channel": None, "primary_failed": False}
        for attempt in range(1 if fallback else 3):
            try:
                if cooldowns.get(pad_code, 0) > time.monotonic() and fallback:
                    break
                async with asyncio.timeout(20):
                    frame = await self._screenshot_once(pad_code)
                self.last_screenshot_info["channel"] = "vendor_https"
                return frame
            except (VMOSCloudError, TimeoutError) as exc:
                transient = isinstance(exc, TimeoutError) or isinstance(exc.__cause__, httpx.TransportError) or bool(
                    re.search(r"HTTP (?:429|502|503|504|524)\b", str(exc)))
                if not transient:
                    raise
                self.last_screenshot_info["primary_failed"] = True
                if fallback:
                    cooldowns[pad_code] = time.monotonic() + settings.vmos_screenshot_primary_cooldown
                    break
                if attempt == 2:
                    raise VMOSScreenUnavailable() from None
                await asyncio.sleep(attempt + 1)
        try:
            frame = await vmos_frames.capture(self, pad_code)
        except Exception:
            self.last_screenshot_info.update(channel=None, fallback_failed=True)
            raise VMOSScreenUnavailable() from None
        self.last_screenshot_info.update(channel="adb_https_callback", primary_failed=True)
        return frame

    async def _screenshot_once(self, pad_code: str) -> bytes:
        """Fetch a fresh phone frame for screen-verified actions.

        The VMOS preview URL is short-lived and can otherwise return a cached
        frame. Never log or persist that signed URL or the screenshot.
        """
        data = await self.post("/vcpcloud/api/padApi/getLongGenerateUrl", {
            "padCodes": [pad_code], "format": "jpg", "width": "1080",
            "height": "2400", "quality": 90,
        })
        row = next((item for item in data if isinstance(item, dict)
                    and item.get("padCode") == pad_code and item.get("success")), None) \
            if isinstance(data, list) else None
        url = row.get("url") if row else None
        parsed = urlsplit(url) if isinstance(url, str) else None
        host = (parsed.hostname or "").lower() if parsed else ""
        if (not parsed or parsed.scheme != "https" or
                not (host.endswith(".armcloud.net") or host.endswith(".vmoscloud.com")) or
                parsed.path != "/api/agent/pad/screenshot"):
            raise VMOSCloudError("VMOS не вернул безопасную ссылку на экран телефона")
        fresh = str(httpx.URL(url).copy_add_param("cb", secrets.token_hex(6)))
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=settings.vmos_screenshot_connect_timeout),
                                         follow_redirects=False) as client:
                async with client.stream("GET", fresh, headers={"Cache-Control": "no-cache"}) as response:
                    if response.status_code != 200:
                        raise VMOSCloudError(f"VMOS не вернул экран телефона (HTTP {response.status_code})")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > 5 * 1024 * 1024:
                            raise VMOSCloudError("Снимок телефона слишком большой")
                        chunks.append(chunk)
        except httpx.HTTPError as exc:
            raise VMOSCloudError("Не удалось получить экран телефона") from exc
        image = b"".join(chunks)
        if not image.startswith(b"\xff\xd8\xff"):
            raise VMOSCloudError("VMOS вернул некорректный снимок телефона")
        return image

    async def ui_snapshot(self, pad_code: str) -> dict:
        data = await self.post("/vcpcloud/api/padApi/automation/runtime/ui-snapshot", {
            "padCode": pad_code,
            "includeImage": False,
        })
        if not isinstance(data, dict):
            raise VMOSCloudError("VMOS не вернул состояние экрана")
        return data

    async def list_flows(self, platform: str) -> list[dict]:
        data = await self.post("/vcpcloud/api/padApi/automation/scripts/list", {
            "page": 1, "size": 100, "category": "official", "platform": platform,
        })
        return data.get("list", []) if isinstance(data, dict) else []

    async def flow_details(self, script_id: int) -> dict:
        data = await self.post("/vcpcloud/api/padApi/automation/scripts/get", {
            "scriptId": script_id,
        })
        if not isinstance(data, dict):
            raise VMOSCloudError("VMOS не вернул параметры сценария")
        return data

    async def require_flow(self, platform: str, name: str) -> dict:
        """Найти доступный шаблон по имени, не полагаясь на постоянство ID."""
        matches = [row for row in await self.list_flows(platform)
                   if row.get("name") == name and row.get("id")]
        if len(matches) != 1:
            raise VMOSCloudError(f"Сценарий VMOS «{name}» недоступен")
        return await self.flow_details(int(matches[0]["id"]))

    @staticmethod
    def flow_parameters(details: dict) -> dict[str, dict]:
        try:
            content = details.get("content") or "{}"
            parsed = json.loads(content) if isinstance(content, str) else content
            rows = parsed.get("startParamMap", [])
            return {row["key"]: row for row in rows if isinstance(row, dict) and row.get("key")}
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            raise VMOSCloudError("VMOS вернул некорректные параметры сценария") from exc

    async def wait_flow(self, task_id: int, *, timeout: float = 900) -> dict:
        """Ждать завершения без вывода params: они могут содержать пароль."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = await self.flow_status(task_id)
            state = task.get("status")
            if state == "success":
                return {key: value for key, value in task.items() if key != "params"}
            if state in {"failed", "cancelled"}:
                raise VMOSCloudError(f"Сценарий VMOS завершился: {state}")
            await asyncio.sleep(5)
        raise VMOSCloudError("Сценарий VMOS не завершился за отведённое время")

    async def dispatch_flow(self, pad_code: str, script_id: int, params: dict | None = None) -> int:
        data = await self.post("/vcpcloud/api/padApi/automation/tasks/batch-dispatch", {
            "scriptId": script_id,
            "padCodes": [pad_code],
            "params": json.dumps(params or {}, ensure_ascii=False, separators=(",", ":")),
        })
        if not isinstance(data, list) or len(data) != 1 or not data[0].get("id"):
            raise VMOSCloudError("VMOS не вернул номер запущенного сценария")
        return int(data[0]["id"])

    async def flow_status(self, task_id: int) -> dict:
        data = await self.post("/vcpcloud/api/padApi/automation/tasks/get", {"taskId": task_id})
        if not isinstance(data, dict):
            raise VMOSCloudError("VMOS не вернул статус сценария")
        return data

    async def cancel_flow(self, task_id: int) -> None:
        # Отмена запущенной задачи у VMOS best-effort: после ответа нужно
        # повторно проверить flow_status до terminal state.
        await self.post("/vcpcloud/api/padApi/automation/tasks/cancel", {"taskId": task_id})
