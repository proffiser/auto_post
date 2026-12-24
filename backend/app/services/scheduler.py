"""APScheduler в процессе приложения (ТЗ 7.2: отдельного сервиса scheduler на
MVP нет, планировщик живёт внутри `app`).

Периодические джобы:
* `posting_scan` — раз в минуту ищет наступившие публикации (ТЗ 1.2);
* `health_check` — раз в шесть часов проверяет аккаунты (ТЗ 4.1);
* `stats_collection` — раз в несколько часов обновляет метрики публикаций;
* `montage_scan` — подбирает проекты, поставленные на монтаж сервисом `app`.
"""

import asyncio
from datetime import UTC, datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger

from app.core.config import settings
from app.services.monitoring import check_all_accounts
from app.services.manual_login import scan_requests
from app.services.posting import confirm_pending_posts, recover_stuck_posts, scan_due_posts
from app.services.vmos_publication_review import scan_mobile_publication_reviews
from app.services.stats import collect_all_stats, collect_mobile_stats
from app.services.video_processing import scan_pending_videos
from app.services.video_retention import cleanup_video_storage
from app.services.phone_media_retention import scan_phone_media_cleanup
from app.services.studio_render import cleanup_studio_temp, scan_pending_studio
from app.services.studio_media import scan_pending_media
from app.services.instagram_onboarding import scan_pending_onboarding
from app.services.tiktok_onboarding import scan_pending_onboarding as scan_pending_tiktok_onboarding
from app.services.studio_import import cleanup_import_temp, scan_pending_imports
from app.services.creative_mining import scan_due_profiles, refresh_tracking_candidates
from app.services import warmup_activity
from app.services.vmos_profile_queue import scan as scan_queued_profiles
from app.services.auto_creatives import scan_flows
from app.services.ai_batch import scan_batches
from app.services.ai_recovery import scan_recovery
from app.services.vmos_tasks import (scan_pending as scan_vmos_tasks,
                                     scan_phone_sessions, schedule_warmup as schedule_vmos_warmup)

scheduler = AsyncIOScheduler(timezone="UTC")


async def cleanup_studio_temp_job():
    await asyncio.to_thread(cleanup_studio_temp)


def start_scheduler() -> None:
    if not settings.scheduler_enabled:
        logger.bind(module="scheduler").info("Планировщик выключен настройкой")
        return

    scheduler.add_job(
        scan_due_posts,
        "interval",
        seconds=60,
        id="posting_scan",
        replace_existing=True,
        # Пропущенные за время простоя запуски схлопываем в один.
        coalesce=True,
        max_instances=1,
    )

    # Подстраховка от брошенных публикаций: раз в 10 минут возвращаем в
    # очередь те, что застряли в `publishing` без выполняющейся задачи.
    # Живую попытку не трогаем — её задача в этот момент крутится.
    # Функцию передаём саму, а параметр — через `kwargs`. Обёртка `lambda`
    # здесь не работает: APScheduler смотрит, корутинная ли функция, а лямбда
    # корутинной не является — она лишь возвращает корутину, и планировщик
    # выбрасывает её невыполненной. В журнале это видно как
    # `RuntimeWarning: coroutine 'recover_stuck_posts' was never awaited`,
    # а на деле периодическое восстановление не работало вовсе: зависшие
    # публикации подбирал только перезапуск процесса — ровно то, от чего
    # эта задача и должна была избавить.
    scheduler.add_job(
        recover_stuck_posts,
        "interval",
        minutes=10,
        kwargs={"при_старте": False},
        id="recover_stuck_posts",
        replace_existing=True,
    )

    # Публикации, принятые площадкой без публичной страницы. Спрашиваем раз в
    # полчаса: чаще незачем — проверка у площадки идёт часами, — а реже значит
    # держать человека в неведении дольше необходимого.
    scheduler.add_job(
        confirm_pending_posts,
        "interval",
        minutes=30,
        id="confirm_pending_posts",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        next_run_time=datetime.now(UTC) + timedelta(minutes=3),
    )

    scheduler.add_job(
        scan_mobile_publication_reviews, "interval", minutes=5,
        id="mobile_publication_reviews", replace_existing=True,
        coalesce=True, max_instances=1,
        next_run_time=datetime.now(UTC) + timedelta(minutes=1),
    )

    # Заявки на ручной вход подбираем часто: человек нажал кнопку и ждёт
    # окно браузера, а не «через минуту».
    scheduler.add_job(
        scan_requests,
        "interval",
        seconds=5,
        id="manual_login_scan",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        scan_pending_videos,
        "interval",
        seconds=5,
        id="montage_scan",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        cleanup_video_storage, "interval", hours=1, id="video_storage_cleanup",
        replace_existing=True, coalesce=True, max_instances=1,
        next_run_time=datetime.now(UTC) + timedelta(minutes=10),
    )
    scheduler.add_job(scan_phone_media_cleanup, 'interval', minutes=2, id='phone_media_cleanup',
                      replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(
        scan_pending_studio, "interval", seconds=5, id="studio_scan",
        replace_existing=True, coalesce=True, max_instances=1,
    )
    scheduler.add_job(scan_flows, "interval", seconds=15, id="auto_creative_scan",
                      replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(scan_batches,'interval',seconds=30,id='ai_batch_scan',replace_existing=True,coalesce=True,max_instances=1)
    scheduler.add_job(scan_recovery,'interval',seconds=60,id='ai_recovery_scan',replace_existing=True,coalesce=True,max_instances=1)
    scheduler.add_job(cleanup_studio_temp_job, "interval", hours=6, id="studio_temp_cleanup",
                      replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(scan_pending_media, "interval", seconds=5, id="studio_media_scan",
                      replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(scan_pending_onboarding,"interval",seconds=5,id="instagram_onboarding_scan",
                      replace_existing=True,coalesce=True,max_instances=1)
    scheduler.add_job(scan_pending_tiktok_onboarding, "interval", seconds=5, id="tiktok_onboarding_scan",
                      replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(scan_pending_imports, "interval", seconds=5, id="studio_import_scan",
                      replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(cleanup_import_temp, "interval", hours=6, id="studio_import_cleanup",
                      replace_existing=True, coalesce=True, max_instances=1)
    if settings.creative_mining_enabled:
        scheduler.add_job(scan_due_profiles, "interval", seconds=60,
                          id="creative_mining_scan", replace_existing=True, coalesce=True, max_instances=1)
        scheduler.add_job(refresh_tracking_candidates, "interval", hours=2,
                          id="creative_mining_refresh", replace_existing=True, coalesce=True, max_instances=1)
    scheduler.add_job(
        check_all_accounts,
        "interval",
        hours=settings.health_check_hours,
        id="health_check",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    # Метрики. Первый заход — вскоре после старта, а не через полный интервал:
    # у джобы с периодом в три часа первое срабатывание наступает через три
    # часа, и каждый перезапуск воркера сбрасывал счётчик. 14.09.2026 из-за
    # серии выкаток сбор не запустился ни разу за день, и у всех публикаций
    # метрики остались нулевыми.
    scheduler.add_job(
        collect_all_stats,
        "interval",
        seconds=settings.stats_dispatch_seconds,
        id="stats_collection",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        next_run_time=datetime.now(UTC) + timedelta(seconds=5),
    )

    scheduler.add_job(
        collect_mobile_stats, "interval", seconds=settings.stats_dispatch_seconds,
        id="mobile_stats_collection", replace_existing=True, coalesce=True, max_instances=1,
        next_run_time=datetime.now(UTC)+timedelta(seconds=10),
    )

    # Живой прогрев: заходы, просмотры, изредка лайк. Просыпаемся часто, а
    # заход делаем по жребию и не чаще, чем позволяют настройки, — иначе
    # активность шла бы ровно по будильнику и выдавала автоматику лучше
    # любого отпечатка.
    scheduler.add_job(
        warmup_activity.scan_accounts,
        "interval",
        minutes=17,
        id="warmup_activity",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )
    scheduler.add_job(
        scan_vmos_tasks, "interval", minutes=1, id="vmos_task_scan",
        replace_existing=True, coalesce=True, max_instances=1,
    )
    scheduler.add_job(
        scan_queued_profiles, "interval", seconds=10, id="vmos_profile_queue",
        replace_existing=True, coalesce=True, max_instances=1,
    )
    scheduler.add_job(
        scan_phone_sessions, "interval", minutes=30, id="vmos_session_scan",
        replace_existing=True, coalesce=True, max_instances=1,
        next_run_time=datetime.now(UTC) + timedelta(minutes=2),
    )
    if settings.vmos_warmup_enabled:
        scheduler.add_job(
            schedule_vmos_warmup, "interval", minutes=17, id="vmos_warmup",
            replace_existing=True, coalesce=True, max_instances=1,
        )

    scheduler.start()
    logger.bind(module="scheduler").info(
        f"Планировщик запущен: публикации раз в минуту, проверка аккаунтов раз в "
        f"{settings.health_check_hours} ч, очередь метрик каждые {settings.stats_dispatch_seconds} с (частота чтений адаптивная), "
        f"браузерный прогрев {'включён' if settings.warmup_activity_enabled else 'выключен'}, "
        f"VMOS-прогрев {'включён' if settings.vmos_warmup_enabled else 'выключен'}"
    )


def stop_scheduler() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
