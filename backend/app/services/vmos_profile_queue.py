"""Durable profile requests on the API/worker shared storage volume.

Waiting requests do not own a phone lock. The existing VmosTask, created with
the same ID when dispatched, is the durable claim and prevents replay after a
worker restart. Profile edits themselves still use the existing phone engine.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import BackgroundTasks
from sqlalchemy import select

from app.core.errors import ApiError, Conflict
from app.db.base import SessionMaker
from app.db.models import Account, Post, PostStatus, User, VmosTask
from app.services import tasks, vmos_tasks
from app.services.storage import storage


def _root() -> Path:
    root = storage.path("vmos-profile-queue")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def _read(request_id: int) -> dict | None:
    if request_id >= 0 or abs(request_id) > 2**53 - 1:
        return None
    try:
        return json.loads((_root() / f"{request_id}.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _write(data: dict) -> None:
    root = _root()
    temporary = root / f".{uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            os.chmod(temporary, 0o600)
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, root / f"{data['id']}.json")
    finally:
        temporary.unlink(missing_ok=True)


def _requests() -> list[dict]:
    records = []
    for path in _root().glob("-*.json"):
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except (FileNotFoundError, json.JSONDecodeError):
            continue
    return sorted(records, key=lambda data: (data["created_at"], data["id"]))


def _binding(account: Account) -> dict:
    return {"pad": account.vmos_pad_code, "android_user": account.vmos_android_user_id,
            "package": account.vmos_app_package, "handle": account.login,
            "platform": account.platform.value}


def view(data: dict) -> dict:
    payload = data["payload"]
    requested = {key: True for key, value in (
        ("username", payload.get("username")), ("nickname", payload.get("nickname")),
        ("bio", payload.get("bio")), ("avatar", payload.get("avatar_asset_id")),
    ) if value}
    return {"task_id": data["id"], "status": data["status"], "operation": "profile_direct",
            "phase": "waiting_device" if data["status"] == "waiting_device" else None,
            "error_code": data.get("error_code"), "error_message": data.get("error_message"),
            "result": {"requested": requested, "applied": {}, "queued_at": data["created_at"],
                       **{f"requested_{key}": value for key, value in payload.items()}}}


def get_request(account_id: UUID, request_id: int) -> dict | None:
    data = _read(request_id)
    return data if data and data["account_id"] == str(account_id) else None


def pending(account_id: UUID) -> dict | None:
    return next((d for d in _requests() if d["account_id"] == str(account_id)
                 and d["status"] == "waiting_device"), None)


def latest(account_id: UUID) -> dict | None:
    return next((d for d in reversed(_requests()) if d["account_id"] == str(account_id)
                 and datetime.fromisoformat(d["created_at"]) >= datetime.now(UTC) - timedelta(days=1)), None)


def waiting_on_phone(pad: str) -> bool:
    return any(d["status"] == "waiting_device" and d["binding"]["pad"] == pad for d in _requests())


async def enqueue(session, account: Account, payload: dict) -> dict:
    # Serialize duplicate requests from multiple tabs/API processes.
    await session.scalar(select(Account.id).where(Account.id == account.id).with_for_update())
    running = await session.scalar(select(VmosTask).where(
        VmosTask.account_id == account.id, VmosTask.operation == "profile_direct",
        VmosTask.status.not_in(vmos_tasks.TERMINAL)).limit(1))
    if running is not None:
        requested = {key: (running.result_json or {}).get(f"requested_{key}") for key in payload}
        if requested != payload:
            raise Conflict("Предыдущее изменение профиля уже выполняется. Дождитесь его завершения.",
                           "PROFILE_CHANGE_RUNNING")
        return {"task_id": running.id, "status": running.status, "phase": running.phase}
    previous = pending(account.id)
    if previous:
        if previous["payload"] != payload:
            raise Conflict("Изменение профиля уже ожидает телефон. Сначала отмените ожидание.",
                           "PROFILE_CHANGE_QUEUED")
        return view(previous)
    request_id = vmos_tasks.direct_task_id()
    while _read(request_id) or await session.get(VmosTask, request_id):
        request_id = vmos_tasks.direct_task_id()
    data = {"id": request_id, "account_id": str(account.id), "user_id": str(account.user_id),
            "binding": _binding(account), "payload": payload, "status": "waiting_device",
            "created_at": datetime.now(UTC).isoformat()}
    _write(data)
    await session.commit()
    return view(data)


async def cancel(session, account: Account, request_id: int) -> dict:
    await session.scalar(select(Account.id).where(Account.id == account.id).with_for_update())
    data = get_request(account.id, request_id)
    if not data or data["status"] != "waiting_device" or await session.get(VmosTask, request_id):
        raise Conflict("Изменение уже началось или больше не ожидает телефон", "PROFILE_ALREADY_STARTED")
    data["status"] = "cancelled"
    _write(data)
    await session.commit()
    return view(data)


@tasks.task("vmos_profile_queue", retry_delays=())
async def dispatch(request_id: int) -> None:
    from app.api.routes.vmos import ProfileInput, _start_profile
    background = BackgroundTasks()
    async with SessionMaker() as session:
        data = _read(request_id)
        if not data or data["status"] != "waiting_device":
            return
        account = await session.scalar(select(Account).where(
            Account.id == UUID(data["account_id"])).with_for_update())
        # A VmosTask with this ID is a committed claim, including failed or
        # uncertain edits. Never replay a partially applied profile change.
        if await session.get(VmosTask, request_id):
            (_root() / f"{request_id}.json").unlink(missing_ok=True)
            return
        data = _read(request_id)
        if not data or data["status"] != "waiting_device":
            return
        invalid = (not account or str(account.user_id) != data["user_id"]
                   or _binding(account) != data["binding"])
        if invalid:
            data.update(status="failed", error_code="PROFILE_BINDING_CHANGED",
                        error_message="Привязка аккаунта изменилась. Проверьте телефон и отправьте изменения заново.")
            _write(data)
            return
        now = datetime.now(UTC)
        if datetime.fromisoformat(data["created_at"]) < now - timedelta(days=1):
            data.update(status="failed", error_code="PROFILE_QUEUE_EXPIRED",
                        error_message="Телефон не освободился за сутки. Отправьте изменения заново.")
            _write(data)
            return
        busy = await session.scalar(select(VmosTask.id).where(
            VmosTask.pad_code == account.vmos_pad_code,
            VmosTask.status.not_in(vmos_tasks.TERMINAL)).limit(1))
        upcoming = await session.scalar(select(Post.id).join(Account, Account.id == Post.account_id).where(
            Account.vmos_pad_code == account.vmos_pad_code,
            Post.status.in_((PostStatus.scheduled, PostStatus.publishing)),
            Post.scheduled_time <= now + timedelta(minutes=15)).limit(1))
        if busy is not None or upcoming is not None:
            return
        # FIFO on each phone. A later request cannot overtake an older one.
        first = next((d for d in _requests() if d["status"] == "waiting_device"
                      and d["binding"]["pad"] == account.vmos_pad_code), None)
        if not first or first["id"] != request_id:
            return
        user = await session.get(User, account.user_id)
        try:
            await _start_profile(account.id, ProfileInput(**data["payload"]), background,
                                 user, session, request_id=request_id)
        except ApiError as exc:
            if exc.code == "VMOS_DEVICE_BUSY":
                return
            data.update(status="failed", error_code=exc.code, error_message=exc.detail)
            _write(data)
            return
        (_root() / f"{request_id}.json").unlink(missing_ok=True)
    # Once claimed, use the existing per-field verification and timeout flow.
    await background()


async def scan() -> None:
    now = datetime.now(UTC)
    for data in _requests():
        if data["status"] == "waiting_device":
            await tasks.enqueue("vmos_profile_queue", request_id=data["id"])
        elif datetime.fromisoformat(data["created_at"]) < now - timedelta(days=7):
            (_root() / f"{data['id']}.json").unlink(missing_ok=True)
