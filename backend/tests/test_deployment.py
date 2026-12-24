"""Разделение процессов на роли и очередь монтажа через базу (ТЗ 7.2).

В compose работают два процесса на одном образе: `app` отдаёт HTTP, `poster`
делает монтаж, публикации и проверки. Общаются они через базу, поэтому важно,
что HTTP-процесс фоновую работу только записывает, а воркер её подбирает.
"""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Video, VideoStatus
from app.services import tasks, video_processing
from app.services.video_processing import scan_pending_videos
from tests.test_projects import create_project

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


@pytest.fixture
def api_role(monkeypatch):
    """Процесс в роли `app`: HTTP есть, фоновой работы нет."""
    monkeypatch.setattr(settings, "role", "api")


async def test_api_role_does_not_run_tasks(auth_client, api_role, monkeypatch):
    calls: list[int] = []

    async def compose(*, source_path, structure, target_path, workdir, progress=None, variables=None):
        calls.append(1)
        return target_path

    monkeypatch.setattr(video_processing, "compose_video", compose)

    project_id = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=5)

    async with SessionMaker() as session:
        video = await session.get(Video, int(project_id))

    # Проект записан как «на монтаже», но сам монтаж не начинался.
    assert calls == []
    assert video.status is VideoStatus.processing
    assert video.progress == 0


async def test_worker_picks_up_what_api_left(auth_client, api_role, monkeypatch):
    calls: list[str] = []

    # Считаем вызовы базового маршрута: он дефолтный, и именно им пойдёт
    # проект, созданный без явного выбора. Проверяется передача работы от
    # `app` к `poster`, а не то, каким маршрутом её делают.
    async def обработать(*, source_path, target_path, workdir, progress=None, structure=None, assets=None):
        calls.append(target_path.name)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(source_path.read_bytes())
        return target_path

    monkeypatch.setattr(video_processing, "process_base", обработать)
    project_id = (await create_project(auth_client)).json()["id"]

    # Дальше действует воркер: у него роль позволяет выполнять задачи.
    monkeypatch.setattr(settings, "role", "worker")
    claimed = await scan_pending_videos()
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        video = await session.get(Video, int(project_id))

    assert claimed == 1
    assert len(calls) == 1
    assert video.status is VideoStatus.ready


async def test_project_is_claimed_only_once(auth_client, api_role, monkeypatch):
    """Два прохода сканера не должны запустить два рендера одного проекта."""

    async def compose(*, source_path, structure, target_path, workdir, progress=None, variables=None):
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(source_path.read_bytes())
        return target_path

    monkeypatch.setattr(video_processing, "compose_video", compose)
    await create_project(auth_client)

    monkeypatch.setattr(settings, "role", "worker")
    first = await scan_pending_videos()
    second = await scan_pending_videos()
    await tasks.wait_idle(timeout=10)

    assert (first, second) == (1, 0)


async def test_scanner_ignores_projects_in_progress(auth_client, monkeypatch):
    """Проект, который уже монтируется, заявка не трогает."""

    async def compose(*, source_path, structure, target_path, workdir, progress=None, variables=None):
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(source_path.read_bytes())
        return target_path

    monkeypatch.setattr(video_processing, "compose_video", compose)
    project_id = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        video = await session.get(Video, int(project_id))
        video.status = VideoStatus.processing
        video.progress = 42
        await session.commit()

    assert await scan_pending_videos() == 0


def test_roles_decide_background_work(monkeypatch):
    for role, expected in (("all", True), ("worker", True), ("api", False)):
        monkeypatch.setattr(settings, "role", role)
        assert settings.runs_background_work is expected


# ── Развёртывание ───────────────────────────────────────────────────────────


def test_compose_describes_five_services():
    """ТЗ 7.2 перечисляет ровно эти пять сервисов."""
    text = COMPOSE.read_text(encoding="utf-8")

    for service in ("postgres:", "app:", "poster:", "frontend:", "backup:"):
        assert f"\n  {service}" in text, f"нет сервиса {service}"


def test_compose_keeps_data_in_named_volumes():
    text = COMPOSE.read_text(encoding="utf-8")

    # ТЗ 7.2: данные базы и файловое хранилище — именованные тома.
    assert "pgdata:/var/lib/postgresql/data" in text
    assert "storage:/data/storage" in text
    assert "backups:/backups" in text


def test_backup_script_keeps_fourteen_dumps():
    script = (COMPOSE.parent / "backup" / "backup.sh").read_text(encoding="utf-8")

    assert "BACKUP_KEEP:=14" in script
    assert "pg_dump" in script
    # Обрезанный дамп не должен выглядеть как готовый.
    assert ".part" in script
