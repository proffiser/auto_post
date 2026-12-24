"""Задачи планировщика должны действительно выполняться.

14.09.2026 в журнале воркера обнаружилось
`RuntimeWarning: coroutine 'recover_stuck_posts' was never awaited`.
Задача восстановления была заведена обёрткой `lambda`, чтобы передать
параметр. APScheduler смотрит, корутинная ли функция; лямбда корутинной не
является — она лишь возвращает корутину. Планировщик вызывал её как обычную,
получал корутину и выбрасывал невыполненной.

Внешне всё выглядело исправным: задача в расписании есть, срабатывает раз в
десять минут, исключений нет. А зависшие публикации по-прежнему подбирал
только перезапуск процесса — ровно то, от чего эта задача избавляла.

Отсюда проверка: у каждой периодической задачи функция обязана быть
корутинной, а параметры передаются через `kwargs`, а не замыканием.
"""

import inspect

import pytest

from app.core.config import settings
from app.services import scheduler as sched


@pytest.fixture
def расписание(monkeypatch):
    """Состав задач без запуска самого планировщика."""
    monkeypatch.setattr(settings, "scheduler_enabled", True)
    monkeypatch.setattr(sched.scheduler, "start", lambda: None)
    try:
        sched.start_scheduler()
        yield {job.id: job for job in sched.scheduler.get_jobs()}
    finally:
        sched.scheduler.remove_all_jobs()


def test_every_job_is_a_coroutine_function(расписание):
    """Ни одной синхронной обёртки: иначе корутина уйдёт в мусор невыполненной."""
    несовместимые = [
        job_id
        for job_id, job in расписание.items()
        if not inspect.iscoroutinefunction(job.func)
    ]
    assert несовместимые == [], (
        f"задачи заведены не корутинными функциями: {несовместимые}. "
        f"Параметр передавайте через kwargs, а не обёрткой lambda"
    )


def test_recovery_job_is_registered_with_its_parameter(расписание):
    """Восстановление заведено с `при_старте=False` — и именно параметром."""
    from app.services.posting import recover_stuck_posts

    job = расписание["recover_stuck_posts"]

    assert job.func is recover_stuck_posts
    assert job.kwargs == {"при_старте": False}


def test_posting_scan_is_in_the_schedule(расписание):
    """Заодно страхуемся, что фикстура видит реальный состав задач."""
    assert "posting_scan" in расписание
    assert "montage_scan" in расписание


def test_mobile_metrics_and_publication_reviews_have_background_consumers(расписание):
    from app.services import stats, vmos_publication_review, vmos_profile_queue

    for ident, consumer in {
        "stats_collection": stats.collect_all_stats,
        "mobile_stats_collection": stats.collect_mobile_stats,
        "mobile_publication_reviews": vmos_publication_review.scan_mobile_publication_reviews,
        "vmos_profile_queue": vmos_profile_queue.scan,
    }.items():
        assert расписание[ident].func is consumer
        assert расписание[ident].max_instances == 1
        assert расписание[ident].coalesce is True
    assert расписание["stats_collection"].trigger.interval.total_seconds() == settings.stats_dispatch_seconds
    assert расписание["mobile_stats_collection"].trigger.interval.total_seconds() == settings.stats_dispatch_seconds
