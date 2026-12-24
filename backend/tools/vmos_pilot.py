"""Ручной пилот VMOS Cloud на одном аккаунте; запуск из каталога backend.

Ключи берутся из backend/.env. Команды не покупают устройства и не меняют
автоматический маршрут публикации. Перед bind-proxy/push/run-flow аккаунт
нужно поставить на паузу в AutoPost, чтобы браузерный прогрев не шёл параллельно.

    python tools/vmos_pilot.py devices
    python tools/vmos_pilot.py prices
    python tools/vmos_pilot.py inspect --pad-code AC...
    python tools/vmos_pilot.py bind-proxy --account-id UUID --pad-code AC...
    python tools/vmos_pilot.py push --account-id UUID --pad-code AC... --video-id 123
    python tools/vmos_pilot.py flows --platform tiktok
    python tools/vmos_pilot.py run-flow --account-id UUID --pad-code AC... --script-id 123
    python tools/vmos_pilot.py flow-status --task-id 123
    python tools/vmos_pilot.py cancel-flow --task-id 123
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

from sqlalchemy import select

# При прямом запуске инструмента backend не всегда оказывается в sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.db.base import SessionMaker  # noqa: E402
from app.db.models import Account, AccountStatus, Post, PostStatus, Video, VideoStatus  # noqa: E402
from app.services.storage import storage  # noqa: E402
from app.services.vmos_cloud import VMOSCloudClient, VMOSCloudError  # noqa: E402
from app.services import vmos_tiktok  # noqa: E402


async def pilot_account(raw_id: str) -> Account:
    try:
        account_id = uuid.UUID(raw_id)
    except ValueError as exc:
        raise ValueError("Некорректный ID аккаунта") from exc
    async with SessionMaker() as session:
        account = await session.get(Account, account_id)
        if account is None:
            raise ValueError("Аккаунт AutoPost не найден")
        if account.status is not AccountStatus.paused:
            raise ValueError("На время пилота поставьте аккаунт на паузу в AutoPost")
        pending = await session.scalar(select(Post.id).where(
            Post.account_id == account_id,
            Post.status.in_([
                PostStatus.scheduled, PostStatus.publishing, PostStatus.pending_review,
            ]),
        ).limit(1))
        if pending is not None:
            raise ValueError("У аккаунта есть незавершённая публикация в AutoPost")
        return account


async def pilot_video(video_id: int, account: Account) -> Path:
    async with SessionMaker() as session:
        video = await session.get(Video, video_id)
        if video is None or video.user_id != account.user_id:
            raise ValueError("Видео не найдено у владельца аккаунта")
        if video.status is not VideoStatus.ready or not video.processed_path:
            raise ValueError("Видео ещё не готово к передаче")
        if not storage.exists(video.processed_path):
            raise ValueError("Файл готового видео отсутствует")
        return storage.path(video.processed_path)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Пилот VMOS Cloud без автоматической публикации")
    commands = result.add_subparsers(dest="command", required=True)
    commands.add_parser("devices", help="Список собственных устройств")
    prices = commands.add_parser("prices", help="Доступные SKU без покупки")
    prices.add_argument("--android", type=int, default=13)
    inspect = commands.add_parser("inspect", help="Состояние собственного устройства и UI")
    inspect.add_argument("--pad-code", required=True)
    bind = commands.add_parser("bind-proxy", help="Поставить прокси аккаунта на устройство")
    bind.add_argument("--account-id", required=True)
    bind.add_argument("--pad-code", required=True)
    push = commands.add_parser("push", help="Передать готовое видео в /DCIM/ устройства")
    push.add_argument("--account-id", required=True)
    push.add_argument("--pad-code", required=True)
    push.add_argument("--video-id", type=int, required=True)
    profile = commands.add_parser("profile", help="Пробное редактирование TikTok-профиля на телефоне")
    profile.add_argument("--account-id", required=True)
    profile.add_argument("--pad-code", required=True)
    profile.add_argument("--bio")
    profile.add_argument("--nickname")
    profile.add_argument("--avatar-path", type=Path)
    warm = commands.add_parser("warmup", help="Один пробный заход прогрева TikTok")
    warm.add_argument("--account-id", required=True)
    warm.add_argument("--pad-code", required=True)
    warm.add_argument("--videos", type=int, default=30)
    mobile_publish = commands.add_parser("publish-video", help="Пробная выкладка через телефон")
    mobile_publish.add_argument("--account-id", required=True)
    mobile_publish.add_argument("--pad-code", required=True)
    mobile_publish.add_argument("--video-id", type=int, required=True)
    mobile_publish.add_argument("--caption", default="")
    flows = commands.add_parser("flows", help="Список доступных сценариев VMOS")
    flows.add_argument("--platform", choices=["instagram", "tiktok"], required=True)
    flow_params = commands.add_parser("flow-params", help="Параметры сценария")
    flow_params.add_argument("--script-id", type=int, required=True)
    run = commands.add_parser("run-flow", help="Запустить выбранный сценарий VMOS")
    run.add_argument("--account-id", required=True)
    run.add_argument("--pad-code", required=True)
    run.add_argument("--script-id", type=int, required=True)
    run.add_argument("--params-file", type=Path, help="JSON-параметры вне репозитория")
    status = commands.add_parser("flow-status", help="Статус сценария VMOS")
    status.add_argument("--task-id", type=int, required=True)
    wait = commands.add_parser("wait-flow", help="Дождаться результата сценария")
    wait.add_argument("--task-id", type=int, required=True)
    cancel = commands.add_parser("cancel-flow", help="Запросить отмену сценария VMOS")
    cancel.add_argument("--task-id", type=int, required=True)
    return result


async def run(args: argparse.Namespace) -> None:
    async with VMOSCloudClient(
        settings.vmos_access_key,
        settings.vmos_secret_key,
        base_url=settings.vmos_base_url,
    ) as vmos:
        if args.command == "devices":
            devices = await vmos.list_devices()
            print(json.dumps([
                {
                    "pad_code": row.get("padCode"),
                    "model": row.get("configName"),
                    "android": row.get("androidVersion"),
                    "status": row.get("cvmStatus"),
                    "expires": row.get("signExpirationTime"),
                }
                for row in devices
            ], ensure_ascii=False, indent=2))
            return
        if args.command == "prices":
            data = await vmos.list_skus(args.android)
            configs = data.get("configs", []) if isinstance(data, dict) else []
            print(json.dumps([
                {
                    "model": row.get("configName"),
                    "config_id": row.get("configId"),
                    "sold_out": row.get("sellOutFlag"),
                    "packages": [
                        {"id": pkg.get("id"), "duration": pkg.get("showContent"),
                         "raw_price": pkg.get("currentPrice"), "auto_renew": pkg.get("autoRenew")}
                        for pkg in row.get("goodTimes", [])
                    ],
                }
                for row in configs
            ], ensure_ascii=False, indent=2))
            print("raw_price — единица из API; точную сумму проверьте в корзине VMOS")
            return
        if args.command == "flows":
            flows = await vmos.list_flows(args.platform)
            print(json.dumps([
                {"id": row.get("id"), "name": row.get("name"),
                 "platform": row.get("platform"), "package": row.get("targetPackage")}
                for row in flows
            ], ensure_ascii=False, indent=2))
            return
        if args.command == "flow-params":
            details = await vmos.flow_details(args.script_id)
            print(json.dumps({
                "id": details.get("id"), "name": details.get("name"),
                "version": details.get("version"),
                "params": [
                    {"key": key, "type": row.get("type"),
                     "required": not row.get("isNotRequired", False),
                     "label": row.get("label")}
                    for key, row in vmos.flow_parameters(details).items()
                ],
            }, ensure_ascii=False, indent=2))
            return
        if args.command == "flow-status":
            task = await vmos.flow_status(args.task_id)
            print(json.dumps({"id": task.get("id"), "status": task.get("status"),
                              "device": task.get("deviceId")}, ensure_ascii=False))
            return
        if args.command == "wait-flow":
            await vmos.wait_flow(args.task_id)
            print("Сценарий VMOS завершился; результат на площадке проверьте отдельно")
            return
        if args.command == "cancel-flow":
            await vmos.cancel_flow(args.task_id)
            print("Отмена запрошена; проверьте итог через flow-status")
            return

        await vmos.require_device(args.pad_code)
        if args.command == "inspect":
            snapshot = await vmos.ui_snapshot(args.pad_code)
            print(json.dumps({
                "device": args.pad_code,
                "screen": [snapshot.get("screenWidth"), snapshot.get("screenHeight")],
                "nodes": len(snapshot.get("nodes") or []),
                "captured_at": snapshot.get("capturedAt"),
            }, ensure_ascii=False))
            return

        account = await pilot_account(args.account_id)
        if account.platform.value != "tiktok" and args.command in {"profile", "warmup", "publish-video"}:
            raise ValueError("Этот сценарий доступен только для TikTok")
        if account.vmos_pad_code and account.vmos_pad_code != args.pad_code:
            raise ValueError("У аккаунта привязан другой телефон VMOS")
        if args.command == "bind-proxy":
            ids = await vmos.set_proxy(args.pad_code, account.proxy or "")
            await vmos.wait_operation(ids)
            print("Прокси аккаунта назначен устройству VMOS")
            return
        if args.command == "push":
            path = await pilot_video(args.video_id, account)
            ids = await vmos.push_video(args.pad_code, path)
            await vmos.wait_operation(ids, file=True, timeout=600)
            print(f"Видео {args.video_id} передано в /DCIM/ устройства")
            return
        if args.command == "profile":
            flow = await vmos_tiktok.edit_profile(
                vmos, args.pad_code, bio=args.bio, nickname=args.nickname,
                avatar=args.avatar_path,
            )
            print(f"Редактирование профиля запущено, task_id={flow.task_id}")
            return
        if args.command == "warmup":
            flow = await vmos_tiktok.warmup(vmos, args.pad_code, video_count=args.videos)
            print(f"Прогрев запущен, task_id={flow.task_id}")
            return
        if args.command == "publish-video":
            path = await pilot_video(args.video_id, account)
            flow = await vmos_tiktok.publish(vmos, args.pad_code, path, args.caption)
            print(f"Сценарий выкладки запущен, task_id={flow.task_id}; проверьте пост в TikTok")
            return
        if args.command == "run-flow":
            visible = await vmos.list_flows(account.platform.value)
            if args.script_id not in {int(row["id"]) for row in visible if row.get("id")}:
                raise ValueError("Сценарий не найден в списке для площадки аккаунта")
            params = {}
            if args.params_file:
                params = json.loads(args.params_file.read_text(encoding="utf-8"))
                if not isinstance(params, dict):
                    raise ValueError("Файл параметров должен содержать JSON-объект")
            task_id = await vmos.dispatch_flow(args.pad_code, args.script_id, params)
            print(f"Сценарий VMOS запущен, task_id={task_id}; проверьте flow-status")


if __name__ == "__main__":
    try:
        asyncio.run(run(parser().parse_args()))
    except (ValueError, VMOSCloudError, OSError, json.JSONDecodeError) as exc:
        print(f"Ошибка пилота VMOS: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
