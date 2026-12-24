"""Схемы публикаций (ТЗ 1.3 /posts/*)."""

from datetime import UTC, datetime
import re

from pydantic import Field, field_validator

from app.db.models import Platform, Post, PostStatus
from app.schemas.common import CamelModel

EMPTY_STATS = {"views": 0, "likes": 0, "comments": 0, "shares": 0}


class PostStats(CamelModel):
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0


class ScheduleIn(CamelModel):
    """POST /posts/schedule — одна публикация."""

    project_id: str
    account_id: str
    scheduled_time: datetime
    caption: str | None = None


class BulkScheduleIn(CamelModel):
    """POST /posts/schedule/bulk — проект уходит на несколько аккаунтов
    с шагом по времени (массовое планирование на экране расписания)."""

    project_id: str
    account_ids: list[str] = Field(min_length=1)
    start_at: datetime
    interval_minutes: int = 0
    caption: str | None = None


class PlanIn(CamelModel):
    """POST /posts/schedule/plan — раскладка пачки роликов по времени.

    `perDay` и `spanDays` связаны: задаётся любой один, второй считается и
    возвращается в ответе. `dryRun` по умолчанию включён — превью не создаёт
    публикаций, пока пользователь не подтвердил.
    """

    # Один аккаунт или несколько. `accountId` оставлен: планировщик начинался
    # с него, и ломать существующие вызовы ради множественного случая незачем —
    # один аккаунт это частный случай списка из одного.
    account_id: str | None = None
    account_ids: list[str] = Field(default_factory=list)
    # Что делать с роликами, когда аккаунтов несколько:
    # `spread` — каждый выходит один раз, аккаунты делят пачку;
    # `copy`   — каждый выходит на каждом аккаунте.
    # По умолчанию `spread`: размножение это уже другой приём (один ролик на
    # много аккаунтов), и включать его молча нельзя — площадки видят повтор.
    distribution: str = "spread"
    video_ids: list[int] = Field(min_length=1)
    start_at: datetime
    mode: str = "interval"                 # interval | slots
    every_hours: float | None = None
    per_day: int | None = None
    span_days: int | None = None
    slots: list[str] = Field(default_factory=list)   # «10:00»
    weekdays: list[int] | None = None      # 0 — понедельник
    randomize_minutes: int | None = None
    # Разводить ли пачку с публикациями, которые у аккаунта уже стоят, и каким
    # промежутком. Пусто — тем же, что действует внутри пачки.
    avoid_existing: bool = True
    existing_gap_minutes: int | None = None
    # Пропускать аккаунты не в работе (пауза, теневой бан). Заблокированные
    # пропускаются всегда: публикация туда не пройдёт при любой настройке.
    skip_inactive_accounts: bool = True
    caption: str | None = None
    hashtags: list[str] = Field(default_factory=list, max_length=30)
    dry_run: bool = True

    @field_validator("hashtags")
    @classmethod
    def validate_hashtags(cls, values: list[str]) -> list[str]:
        tags: list[str] = []
        seen: set[str] = set()
        for raw in values:
            tag = raw.strip().lstrip("#")
            if len(tag) > 100 or not re.fullmatch(r"\w+", tag):
                raise ValueError("Хештег должен содержать только буквы, цифры и подчёркивание")
            if tag.casefold() not in seen:
                tags.append(tag)
                seen.add(tag.casefold())
        return tags


class PostPatch(CamelModel):
    scheduled_time: datetime | None = None
    caption: str | None = None


class PostOut(CamelModel):
    id: str
    project_id: str
    account_id: str
    platform: Platform
    caption: str
    post_url: str | None
    scheduled_time: datetime
    actual_time: datetime | None
    status: PostStatus
    error_message: str | None = None
    is_mobile: bool = False
    confirmation_state: str | None = None
    confirmation_next_check_at: datetime | None = None
    stats_collected_at: datetime | None = None
    stats_metric_collected_at:dict[str,datetime] = Field(default_factory=dict)
    stats_available_metrics:list[str]|None = None
    metrics_status:str = 'WAITING'
    metrics_message:str|None = None
    stats: PostStats

    @classmethod
    def of(cls, post: Post) -> "PostOut":
        from app.services.metric_refresh import display_state,moment
        data=post.stats_json or {};state=display_state(post)
        stamps={k:at for k,v in (data.get('metric_collected_at') or {}).items() if (at:=moment(v))}
        messages={'BUSY':'Телефон занят. Сбор продолжится после освобождения',
            'SESSION':'Для сбора с телефона нужно подтвердить вход в аккаунт',
            'PUBLICATION':'Сбор статистики ожидает завершения публикации'}
        review = (post.stats_json or {}).get("publication_confirmation")
        review = review if isinstance(review, dict) else {}
        raw_collected = (post.stats_json or {}).get("collected_at")
        try:
            collected_at = datetime.fromisoformat(raw_collected) if isinstance(raw_collected, str) else None
            if collected_at is not None and collected_at.tzinfo is None:
                collected_at = collected_at.replace(tzinfo=UTC)
        except ValueError:
            collected_at = None
        return cls(
            id=str(post.id),
            project_id=str(post.video_id),
            account_id=str(post.account_id),
            platform=post.platform,
            caption=post.caption,
            post_url=post.post_url,
            scheduled_time=post.scheduled_time,
            actual_time=post.actual_time,
            status=post.status,
            error_message=post.error_message,
            is_mobile=(post.external_ref or "").startswith("vmos:"),
            confirmation_state=('queue_blocked' if post.status == PostStatus.scheduled
                                and (data.get('queue_hold') or {}).get('blocker_id') else review.get("state")),
            confirmation_next_check_at=review.get("next_check_at"),
            stats_collected_at=collected_at,
            stats_metric_collected_at=stamps,
            stats_available_metrics=list(set(stamps)|{k for k in ('views','likes','comments','shares') if type(data.get(k)) in (int,float) and data[k]>0}) if 'metric_collected_at' in data else None,
            metrics_status=state['status'],metrics_message=messages.get(state['reason'],state['reason']),
            stats=PostStats.model_validate(post.stats_json or EMPTY_STATS),
        )
