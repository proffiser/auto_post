"""Точка входа FastAPI (ТЗ 1.3).

Запуск: uvicorn app.main:app --reload --port 8000
Все маршруты живут под /api — так их проксирует dev-сервер фронтенда.
"""

import asyncio
import sys
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from app.core.config import settings
from app.core.errors import register_error_handlers
from app.core.logging import setup_logging
from app.db.base import SessionMaker
from app.db.seed import seed_system_templates
from app.services.posting import recover_stuck_posts
from app.services.scheduler import start_scheduler, stop_scheduler
from app.services.storage import MUSIC_BUCKET, PROCESSED_BUCKET, RAW_BUCKET, VOICE_BUCKET, storage
from app.services.tasks import cancel_all
from app.services.video_processing import cleanup_workdirs

# Импорт ради регистрации обработчиков задач в реестре tasks.
from app.services import monitoring, posting, stats, studio_import, video_processing  # noqa: F401
from app.api.routes import (
    account_mail,
    account_workspace,
    auto_creatives,
    autopilot,
    ai_operations,
    resource_control,
    ab_tests,
    accounts,
    analytics,
    assets,
    auth,
    creative_mining,
    integrations,
    instagram_onboarding,
    tiktok_onboarding,
    mail_worker,
    notifications,
    posts,
    projects,
    studio,
    studio_imports,
    studio_workflow,
    templates,
    videos,
    vmos,
    vmos_transfer,
)

if sys.platform == "win32":
    # psycopg в асинхронном режиме не работает на ProactorEventLoop, который
    # Windows ставит по умолчанию. В Docker (Linux) строчка ни на что не влияет.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

api = APIRouter(prefix="/api")
for module in (
    auth, accounts, account_mail, account_workspace, auto_creatives, autopilot, ai_operations, resource_control, templates, videos, projects, posts, ab_tests, notifications,
    analytics, assets, studio, studio_imports, studio_workflow, creative_mining, integrations, instagram_onboarding, tiktok_onboarding, mail_worker, vmos, vmos_transfer,
):
    api.include_router(module.router)

api.include_router(posts.batch_router)


@api.get("/health", tags=["service"])
async def health() -> dict:
    return {"status": "ok", "postingEnabled": settings.posting_enabled}


@asynccontextmanager
async def lifespan(_: FastAPI):
    setup_logging()
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    # Бакеты из ТЗ 2.3. music-library заводим сразу с папками под теги
    # шаблонов — иначе неочевидно, куда класть треки.
    for bucket in (RAW_BUCKET, PROCESSED_BUCKET, VOICE_BUCKET):
        storage.path(bucket).mkdir(parents=True, exist_ok=True)
    for tag in ("energetic", "calm", "gaming"):
        storage.path(f"{MUSIC_BUCKET}/{tag}").mkdir(parents=True, exist_ok=True)

    async with SessionMaker() as session:
        created = await seed_system_templates(session)
    if created:
        logger.bind(module="startup").info(f"Добавлено системных шаблонов: {created}")

    # Фоновую работу ведёт либо этот же процесс (role=all), либо отдельный
    # сервис `poster` (role=worker) — тогда HTTP-процесс её не касается.
    if settings.runs_background_work:
        stale = cleanup_workdirs(settings.storage_path)
        if stale:
            logger.bind(module="startup").info(f"Убрано рабочих папок монтажа: {stale}")
        # До запуска планировщика: ничего не выполняется, поэтому оборванные
        # прошлым запуском публикации можно безопасно вернуть в очередь.
        await recover_stuck_posts()
        from app.services.studio_render import recover_studio
        await recover_studio()
        from app.services.studio_media import recover_media_jobs
        await recover_media_jobs()
        await studio_import.recover_imports()
        from app.services.instagram_onboarding import recover_onboarding
        await recover_onboarding()
        from app.services.tiktok_onboarding import recover_onboarding as recover_tiktok_onboarding
        await recover_tiktok_onboarding()
        start_scheduler()
    else:
        logger.bind(module="startup").info(
            f"Роль {settings.role}: фоновые задачи оставлены сервису poster"
        )

    logger.bind(module="startup").info(f"API готов (роль {settings.role})")
    yield
    stop_scheduler()
    await cancel_all()


app = FastAPI(
    title="AutoPost API",
    description="Платформа автопостинга видео — бэкенд Фазы 1 (tz_v2.md).",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    # Токен ходит httpOnly-кукой, поэтому без credentials фронтенд не авторизуется.
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_error_handlers(app)
app.include_router(api)
app.include_router(studio_imports.project_assets_router, prefix="/api")
