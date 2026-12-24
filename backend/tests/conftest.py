"""Общая обвязка тестов.

Тесты гоняются на SQLite: типы в моделях специально выбраны переносимыми,
поэтому для проверки логики API поднимать Postgres не нужно. Схему создаём
из метаданных — соответствие метаданных и миграции проверяет `alembic check`.
"""

import os
import shutil
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="autopost-tests-"))

# Настройки должны быть в окружении до импорта приложения: Settings читается
# один раз и создаёт движок БД прямо на импорте.
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'test.sqlite3').as_posix()}"
os.environ["STORAGE_PATH"] = str(_TMP / "storage")
os.environ["LOG_DIR"] = str(_TMP / "logs")
os.environ["SECRET_KEY"] = "test-secret"
os.environ["FERNET_KEY"] = Fernet.generate_key().decode("ascii")
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["CREATIVE_MINING_ENABLED"] = "false"
os.environ["MAIL_WORKER_ENABLED"] = "false"
os.environ["YOUTUBE_API_KEY"] = ""
os.environ["CREATIVE_TEXT_API_KEY"] = ""
# Тестам нужен быстрый ffmpeg: боевой пресет slow гоняет по минуте на ролик.
os.environ.setdefault("FFMPEG_PRESET", "ultrafast")

import httpx  # noqa: E402
from httpx import ASGITransport  # noqa: E402
from sqlalchemy import event  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.db.base import Base, SessionMaker, engine  # noqa: E402
from app.db.seed import seed_system_templates  # noqa: E402
from app.main import app  # noqa: E402
from app.services import tasks, video_processing  # noqa: E402
from app.services.composer import ComposeError  # noqa: E402


@event.listens_for(engine.sync_engine, "connect")
def _unicode_lower(dbapi_connection, _record):
    """SQLite умеет lower() только для латиницы, поэтому поиск по русским
    названиям на нём не работал бы, хотя в Postgres работает. Подменяем
    функцию питоновской — иначе тесты проверяли бы не то поведение, что в проде.
    """
    dbapi_connection.create_function(
        "lower", 1, lambda value: value.lower() if value is not None else None
    )


@pytest.fixture(autouse=True)
def no_warmup_gate(monkeypatch):
    """Запрет публиковать до прогрева по умолчанию снят.

    Иначе каждый тест про публикации пришлось бы начинать с заведения
    фиктивных сеансов прогрева — а проверяют они не его. Сам запрет
    проверяется там, где ему место: tests/test_warmup_activity.py, и там
    порог выставляется явно.
    """
    monkeypatch.setattr(settings, "warmup_sessions_before_post", 0)


@pytest.fixture(autouse=True)
async def database():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with SessionMaker() as session:
        await seed_system_templates(session)
    yield
    # Фоновая задача не должна дожить до сноса схемы следующим тестом.
    await tasks.cancel_all()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture(autouse=True)
def fake_compose(request, monkeypatch):
    """Тесты API проверяют конвейер статусов, а не ffmpeg.

    Настоящая сборка гоняется в tests/test_composer.py и tests/test_process_base.py
    — там ей и место: один проход кодирования занимает секунды, и держать его
    в каждом тесте про списки и фильтры незачем. Заглушка копирует исходник в
    результат, поэтому дальше по конвейеру файл существует и статусы идут как
    на настоящей сборке.

    Подменяются **оба** маршрута. Раньше хватало одного `compose_video`:
    базовый маршрут включался явно, и в тестах API не встречался. С 10.09.2026
    базовый маршрут — дефолтный, и на заглушечном файле (2 КБ без видеодорожки)
    настоящий `process_base` честно падает на ffprobe.

    Модуль, которому нужен настоящий конвейер, ставит маркер `real_ffmpeg` —
    тогда фикстура не трогает ничего.
    """
    if request.node.get_closest_marker("real_ffmpeg"):
        return

    async def compose(*, source_path, structure, target_path, workdir, progress=None, variables=None):
        if not source_path.exists():
            raise ComposeError(f"Исходный файл не найден: {source_path.name}")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path, target_path)
        if progress:
            await progress(100)
        return target_path

    async def base(*, source_path, target_path, workdir, progress=None, structure=None, assets=None):
        if not source_path.exists():
            raise ComposeError(f"Исходный файл не найден: {source_path.name}")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path, target_path)
        if progress:
            await progress(100)
        return target_path

    monkeypatch.setattr(video_processing, "compose_video", compose)
    monkeypatch.setattr(video_processing, "process_base", base)
    monkeypatch.setattr(video_processing.ff, "ffmpeg_available", lambda: True)


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api") as ac:
        yield ac


@pytest.fixture
async def auth_client(client):
    """Клиент с зарегистрированным пользователем: cookie сессии уже стоит."""
    response = await client.post(
        "/auth/register",
        json={"name": "Тестовый SMM", "email": "smm@example.com", "password": "secret123"},
    )
    assert response.status_code == 201, response.text
    return client
