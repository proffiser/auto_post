"""Сервис `poster` из ТЗ 7.2: монтаж, публикация и мониторинг без HTTP.

Запуск: `python worker.py` (в compose — сервис `poster` с ROLE=worker).

Зачем отдельный процесс. Браузер и ffmpeg — тяжёлые и капризные соседи для
веб-сервера: одна зависшая сессия Chromium не должна мешать отдавать API.
Брокера очередей на MVP нет (ТЗ откладывает Celery в v2), поэтому обмен идёт
через базу: `app` записывает намерение (`videos.status=processing`,
`posts.status=scheduled`), а этот процесс раз в несколько секунд его подбирает.

На Windows политику цикла событий приходится ставить до импорта приложения —
ровно как в `run.py`, причина там же.
"""

import asyncio
import signal
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from loguru import logger  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.db.base import SessionMaker, engine  # noqa: E402
from app.db.seed import seed_system_templates  # noqa: E402
from app.services import monitoring, posting, stats, studio_import, studio_media, studio_render, video_processing  # noqa: E402,F401
from app.services.scheduler import start_scheduler, stop_scheduler  # noqa: E402
from app.services.storage import (  # noqa: E402
    MUSIC_BUCKET,
    PROCESSED_BUCKET,
    RAW_BUCKET,
    VOICE_BUCKET,
    storage,
)
from app.services.tasks import cancel_all, wait_idle  # noqa: E402

MODULE = "worker"


async def main() -> None:
    setup_logging()
    log = logger.bind(module=MODULE)

    if settings.role == "api":
        log.error("ROLE=api — этот процесс не должен запускаться, выходим")
        return

    settings.storage_path.mkdir(parents=True, exist_ok=True)
    for bucket in (RAW_BUCKET, PROCESSED_BUCKET, VOICE_BUCKET):
        storage.path(bucket).mkdir(parents=True, exist_ok=True)
    for tag in ("energetic", "calm", "gaming"):
        storage.path(f"{MUSIC_BUCKET}/{tag}").mkdir(parents=True, exist_ok=True)

    stale = video_processing.cleanup_workdirs(settings.storage_path)
    if stale:
        log.info(f"Убрано рабочих папок монтажа: {stale}")

    async with SessionMaker() as session:
        await seed_system_templates(session)

    # До планировщика: сейчас ничего не выполняется, поэтому публикации,
    # оборванные прошлым запуском, можно безопасно вернуть в очередь.
    await posting.recover_stuck_posts()
    await studio_render.recover_studio()
    await studio_media.recover_media_jobs()
    await studio_import.recover_imports()
    from app.services.instagram_onboarding import recover_onboarding
    await recover_onboarding()
    from app.services.tiktok_onboarding import recover_onboarding as recover_tiktok_onboarding
    await recover_tiktok_onboarding()

    start_scheduler()
    from app.services.resource_worker_health import heartbeat
    resource_heartbeat=asyncio.create_task(heartbeat())
    log.info(
        f"Воркер запущен: постинг {'включён' if settings.posting_enabled else 'выключен'}, "
        f"мониторинг {'включён' if settings.monitoring_enabled else 'выключен'}"
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows не умеет add_signal_handler — там останавливаем по Ctrl+C.
            signal.signal(sig, lambda *_: stop.set())

    try:
        await stop.wait()
    finally:
        resource_heartbeat.cancel()
        await asyncio.gather(resource_heartbeat,return_exceptions=True)
        log.info("Останавливаемся: ждём текущие задачи")
        stop_scheduler()
        # Даём доработать тому, что уже в браузере или в ffmpeg, и только
        # потом снимаем остальное — обрывать публикацию на полпути хуже всего.
        await wait_idle(timeout=120)
        await cancel_all()
        await engine.dispose()
        log.info("Воркер остановлен")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
