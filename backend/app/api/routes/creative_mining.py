"""Discovery, reference review and explicit video import into Studio."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from statistics import median
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query, Response
import httpx
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import func, or_, select

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.core.errors import ApiError, Invalid, NotFound
from app.db.models import (CreativeCandidate, CreativeDNA, CreativeMetricSnapshot, MiningAuditEvent,
                           ImportJob, ImportSourceType, ImportStatus, MediaAsset,
                           MiningAlertEvent, MiningProfile, MiningSearchRun, Post, PostStatus, StudioMediaJob, StudioOutput, StudioOutputStatus,
                           StudioProject, utcnow)
from app.services.creative_mining import candidate_data, pattern_performance, query_performance, queue_reference_analysis, search_youtube, upsert_candidate
from app.services.creative_mining_provider import (MiningProviderError, ReferenceMetadata,
                                                   YouTubeProvider, tiktok_video_from_url, youtube_id_from_url)
from app.services.creative_mining_audit import record_event
from app.services.creative_mining_winners import winner_funnel
from app.api.routes.studio_imports import ImportJobOut
from app.services.tasks import enqueue

router = APIRouter(prefix="/studio/mining", tags=["creative-mining"])


class SearchInput(BaseModel):
    query: str = Field(min_length=2, max_length=100)
    region: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    language: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    duration: str | None = Field(default=None, pattern=r"^(short|medium|long)$")
    channel_id: str | None = Field(default=None, min_length=1, max_length=80)
    order: str = Field(default="date", pattern=r"^(date|viewCount|relevance)$")
    max_age_hours: int = Field(default=48, ge=1, le=720)
    published_before: AwareDatetime | None = None


class ReferenceInput(BaseModel):
    url: str = Field(min_length=12, max_length=500)


class CandidatePatch(BaseModel):
    status: str | None = Field(default=None, pattern=r"^(DISCOVERED|TRACKING|SAVED|REJECTED|ARCHIVED)$")
    vertical: str | None = Field(default=None, max_length=60)
    theme: str | None = Field(default=None, max_length=60)
    tags: list[str] | None = Field(default=None, max_length=20)


class ProfileInput(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    keywords: list[str] = Field(min_length=1, max_length=20)
    region: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    language: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    duration: str | None = Field(default=None, pattern=r"^(short|medium|long)$")
    channel_id: str | None = Field(default=None, min_length=1, max_length=80)
    order: str = Field(default="date", pattern=r"^(date|viewCount|relevance)$")
    max_age_hours: int = Field(default=48, ge=1, le=720)
    published_before: AwareDatetime | None = None
    scan_interval_hours: int = Field(default=6, ge=2, le=168)
    min_trend_score: float | None = Field(default=None, ge=0, le=100)
    min_velocity: float | None = Field(default=None, ge=0)
    min_views: int | None = Field(default=None, ge=0)
    min_engagement_rate: float | None = Field(default=None, ge=0, le=1)
    vertical: str | None = Field(default=None, max_length=60)
    theme: str | None = Field(default=None, max_length=60)
    is_active: bool = False


class ProfilePatch(BaseModel):
    is_active: bool | None = None
    name: str | None = Field(default=None, min_length=2, max_length=120)
    keywords: list[str] | None = Field(default=None, min_length=1, max_length=20)
    scan_interval_hours: int | None = Field(default=None, ge=2, le=168)
    region: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    language: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    duration: str | None = Field(default=None, pattern=r"^(short|medium|long)$")
    channel_id: str | None = Field(default=None, min_length=1, max_length=80)
    order: str | None = Field(default=None, pattern=r"^(date|viewCount|relevance)$")
    max_age_hours: int | None = Field(default=None, ge=1, le=720)
    published_before: AwareDatetime | None = None
    min_trend_score: float | None = Field(default=None, ge=0, le=100)
    min_velocity: float | None = Field(default=None, ge=0)
    min_views: int | None = Field(default=None, ge=0)
    min_engagement_rate: float | None = Field(default=None, ge=0, le=1)
    vertical: str | None = Field(default=None, max_length=60)
    theme: str | None = Field(default=None, max_length=60)


class DNAInput(BaseModel):
    hook_type: str = Field(min_length=1, max_length=40)
    structure: str = Field(min_length=1, max_length=40)
    pacing: str = Field(min_length=1, max_length=40)
    emotion: str = Field(min_length=1, max_length=40)
    payoff_time: float | None = Field(default=None, ge=0)
    why_it_works: str = Field(default="", max_length=2000)
    confirmed: bool = False


def _provider_error(exc: MiningProviderError) -> ApiError:
    messages = {
        "YOUTUBE_NOT_CONFIGURED": "Для поиска YouTube нужен ключ API и включённый Creative Mining.",
        "UNSUPPORTED_URL": "Поддерживаются прямые ссылки на видео YouTube, Shorts и TikTok.",
        "SEARCH_DAILY_LIMIT_REACHED": "Достигнут внутренний дневной лимит поиска Nerra.",
        "QUOTA_EXCEEDED": "YouTube сообщил об исчерпании квоты API.",
        "RATE_LIMITED": "YouTube временно ограничил запросы. Попробуйте позже.",
        "SOURCE_ERROR": "YouTube сейчас не вернул данные. Попробуйте позже.",
        "METADATA_ERROR": "Не удалось получить данные этого видео.",
    }
    code = exc.code
    http_status = 429 if code in {"QUOTA_EXCEEDED", "SEARCH_DAILY_LIMIT_REACHED", "RATE_LIMITED"} else 503 if code in {"SOURCE_ERROR", "YOUTUBE_NOT_CONFIGURED"} else 422
    return ApiError(messages.get(code, "Не удалось обработать ссылку или запрос."), code, http_status)


async def _candidate(session: SessionDep, user: CurrentUser, raw: UUID) -> CreativeCandidate:
    row = await session.get(CreativeCandidate, raw)
    if row is None or row.user_id != user.id:
        raise NotFound("Референс не найден")
    return row


def _profile_data(row: MiningProfile) -> dict:
    return {"id": str(row.id), "name": row.name, "keywords": row.keywords_json,
            "sources": row.sources_json, "filters": row.filters_json,
            "scanIntervalHours": row.scan_interval_hours, "isActive": row.is_active,
            "scanRequestedAt": row.scan_requested_at,
            "lastScannedAt": row.last_scanned_at, "lastError": row.last_error}


@router.get("/config")
async def mining_config(user: CurrentUser, session: SessionDep) -> dict:
    pacific = datetime.now(UTC).astimezone(ZoneInfo("America/Los_Angeles"))
    day_start = pacific.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    used = await session.scalar(select(func.count()).select_from(MiningSearchRun).where(
        MiningSearchRun.provider == "youtube", MiningSearchRun.created_at >= day_start,
    ))
    ai_day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    ai_used = await session.scalar(select(func.count()).select_from(StudioMediaJob).where(
        StudioMediaJob.kind == "mining_analysis", StudioMediaJob.created_at >= ai_day_start))
    return {"enabled": settings.creative_mining_enabled,
            "youtubeConfigured": bool(settings.youtube_api_key),
            "aiConfigured": bool(settings.creative_text_api_key),
            "aiAnalysesPerDay": settings.effective_mining_ai_limit(),
            "aiAnalysesUsedToday": ai_used or 0,
            "searchesPerDay": settings.mining_max_searches_per_day,
            "searchesUsedToday": used or 0}


@router.post("/search")
async def search_references(payload: SearchInput, user: CurrentUser, session: SessionDep) -> list[dict]:
    try:
        rows = await search_youtube(session, user.id, payload.query, region=payload.region,
                                    language=payload.language, duration=payload.duration,
                                    channel_id=payload.channel_id, order=payload.order,
                                    max_age_hours=payload.max_age_hours,
                                    published_before=payload.published_before)
    except MiningProviderError as exc:
        raise _provider_error(exc) from None
    return [candidate_data(row) for row in rows]


@router.post("/references")
async def add_reference(payload: ReferenceInput, user: CurrentUser, session: SessionDep) -> dict:
    try:
        video_id = youtube_id_from_url(payload.url)
    except MiningProviderError as exc:
        try:
            video_id, canonical = tiktok_video_from_url(payload.url)
        except MiningProviderError:
            raise _provider_error(exc) from None
        item = ReferenceMetadata("tiktok", video_id, canonical, "", "", None, "",
                                 None, None, None, None, None, None, None, None)
    else:
        item = None
    if item is None and settings.creative_mining_enabled and settings.youtube_api_key:
        try:
            item = await YouTubeProvider(settings.youtube_api_key).get_details(video_id)
        except MiningProviderError as exc:
            raise _provider_error(exc) from None
        if item is None:
            raise NotFound("Видео YouTube не найдено")
    elif item is None:
        item = ReferenceMetadata("youtube", video_id, f"https://www.youtube.com/watch?v={video_id}",
                                 "", "", None, "", None, None, None, None, None, None, None, None)
    row = await upsert_candidate(session, user.id, item)
    if row.status != "SAVED":
        record_event(session, user.id, "candidate_saved", candidate_id=row.id)
    row.status = "SAVED"
    await session.commit()
    return candidate_data(row)


@router.get("/kpis")
async def mining_kpis(user: CurrentUser, session: SessionDep) -> dict:
    now = datetime.now(UTC)
    base = CreativeCandidate.user_id == user.id
    active = CreativeCandidate.status.not_in(["REJECTED", "ARCHIVED"])
    async def count(*conditions) -> int:
        return await session.scalar(select(func.count()).select_from(CreativeCandidate).where(base, *conditions)) or 0
    created = await session.scalar(select(func.count()).select_from(StudioOutput).join(
        StudioProject, StudioOutput.project_id == StudioProject.id).where(
        StudioProject.user_id == user.id, StudioOutput.kind == "final",
        StudioOutput.status == StudioOutputStatus.ready,
        StudioOutput.metadata_json["creative"]["referenceId"].as_string().is_not(None))) or 0
    return {"foundToday": await count(CreativeCandidate.created_at >= now.replace(hour=0, minute=0, second=0, microsecond=0)),
            "trending": await count(active, CreativeCandidate.trend_score >= 70),
            "emerging": await count(active, CreativeCandidate.published_at >= now - timedelta(hours=24),
                                    CreativeCandidate.views >= settings.mining_emerging_min_views,
                                    CreativeCandidate.velocity_acceleration > 0),
            "saved": await count(CreativeCandidate.status == "SAVED"),
            "createdFromReferences": created}


@router.get("/candidates")
async def list_candidates(user: CurrentUser, session: SessionDep,
                          status: str | None = None,
                          feed: str = Query("discover", pattern="^(discover|emerging|trending|saved|references|ready|rejected)$"),
                          q: str | None = Query(None, max_length=100),
                          provider: str | None = Query(None, pattern="^(youtube|tiktok)$"),
                          language: str | None = Query(None, max_length=10),
                          vertical: str | None = Query(None, max_length=60),
                          theme: str | None = Query(None, max_length=60),
                          usage_type: str | None = Query(None, pattern="^(REFERENCE_ONLY|LICENSED|OWNED|PARTNER_CONTENT|STOCK|UNKNOWN)$"),
                          min_views: int | None = Query(None, ge=0),
                          min_velocity: float | None = Query(None, ge=0),
                          min_engagement: float | None = Query(None, ge=0),
                          min_trend: float | None = Query(None, ge=0, le=100),
                          max_age_hours: int | None = Query(None, ge=1, le=720),
                          offset: int = Query(0, ge=0),
                          limit: int = Query(50, ge=1, le=100)) -> list[dict]:
    query = select(CreativeCandidate).where(CreativeCandidate.user_id == user.id)
    if status:
        query = query.where(CreativeCandidate.status == status.upper())
    elif feed == "saved":
        query = query.where(CreativeCandidate.status == "SAVED")
    elif feed == "references":
        query = query.join(CreativeDNA, CreativeDNA.candidate_id == CreativeCandidate.id).where(
            CreativeDNA.confirmed_at.is_not(None), CreativeCandidate.status.not_in(["REJECTED", "ARCHIVED"]))
    elif feed == "ready":
        query = query.join(CreativeDNA, CreativeDNA.candidate_id == CreativeCandidate.id).where(
            CreativeCandidate.status == "SAVED", CreativeDNA.confirmed_at.is_not(None))
    elif feed == "rejected":
        query = query.where(CreativeCandidate.status == "REJECTED")
    elif feed == "trending":
        query = query.where(CreativeCandidate.trend_score >= 70,
                            CreativeCandidate.status.not_in(["REJECTED", "ARCHIVED"]))
    elif feed == "emerging":
        query = query.where(CreativeCandidate.published_at >= datetime.now(UTC) - timedelta(hours=24),
                            CreativeCandidate.views >= settings.mining_emerging_min_views,
                            CreativeCandidate.velocity_acceleration > 0,
                            CreativeCandidate.status.not_in(["REJECTED", "ARCHIVED"]))
    else:
        query = query.where(CreativeCandidate.status.not_in(["REJECTED", "ARCHIVED"]))
    if q and q.strip():
        escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        query = query.where(or_(CreativeCandidate.title.ilike(pattern, escape="\\"),
                                CreativeCandidate.channel_name.ilike(pattern, escape="\\")))
    if provider:
        query = query.where(CreativeCandidate.provider == provider)
    if language:
        query = query.where(func.lower(CreativeCandidate.metadata_json["language"].as_string()) == language.lower())
    if vertical:
        query = query.where(func.lower(CreativeCandidate.metadata_json["vertical"].as_string()) == vertical.lower())
    if theme:
        query = query.where(func.lower(CreativeCandidate.metadata_json["theme"].as_string()) == theme.lower())
    if usage_type:
        query = query.where(CreativeCandidate.usage_type == usage_type)
    if min_views is not None:
        query = query.where(CreativeCandidate.views >= min_views)
    if min_velocity is not None:
        query = query.where(CreativeCandidate.views_velocity >= min_velocity)
    if min_engagement is not None:
        query = query.where(CreativeCandidate.engagement_rate >= min_engagement)
    if min_trend is not None:
        query = query.where(CreativeCandidate.trend_score >= min_trend)
    if max_age_hours is not None:
        query = query.where(CreativeCandidate.published_at >= datetime.now(UTC) - timedelta(hours=max_age_hours))
    if feed == "emerging":
        order_by = (CreativeCandidate.velocity_acceleration.desc().nullslast(),
                    CreativeCandidate.created_at.desc())
    elif feed == "trending":
        order_by = (CreativeCandidate.trend_score.desc().nullslast(), CreativeCandidate.created_at.desc())
    else:
        order_by = (CreativeCandidate.created_at.desc(),)
    rows = list(await session.scalars(query.order_by(*order_by).offset(offset).limit(limit)))
    return [candidate_data(row) for row in rows]


@router.get("/patterns")
async def list_pattern_performance(user: CurrentUser, session: SessionDep) -> list[dict]:
    return await pattern_performance(session, user.id)


@router.get("/funnel")
async def mining_funnel(user: CurrentUser, session: SessionDep) -> dict:
    return await winner_funnel(session, user.id)


@router.get("/queries/performance")
async def list_query_performance(user: CurrentUser, session: SessionDep) -> list[dict]:
    return await query_performance(session, user.id)


@router.get("/alerts")
async def list_mining_alerts(user: CurrentUser, session: SessionDep,
                             limit: int = Query(30, ge=1, le=100)) -> list[dict]:
    rows = await session.execute(select(MiningAlertEvent, CreativeCandidate, MiningProfile)
        .join(CreativeCandidate, MiningAlertEvent.candidate_id == CreativeCandidate.id)
        .join(MiningProfile, MiningAlertEvent.profile_id == MiningProfile.id)
        .where(MiningProfile.user_id == user.id)
        .order_by(MiningAlertEvent.created_at.desc()).limit(limit))
    return [{"id": str(alert.id), "candidateId": str(candidate.id),
             "title": candidate.title, "url": candidate.url, "profile": profile.name,
             "viewsVelocity": alert.views_velocity, "trendScore": alert.trend_score,
             "createdAt": alert.created_at} for alert, candidate, profile in rows]


@router.get("/candidates/{candidate_id}")
async def get_candidate(candidate_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    row = await _candidate(session, user, candidate_id)
    data = candidate_data(row)
    dna = await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == row.id))
    data["dna"] = ({**dna.data_json, "evidenceType": dna.evidence_type,
                    "confirmedAt": dna.confirmed_at} if dna else None)
    return data


async def _source_import(session: SessionDep, user: CurrentUser, candidate_id: UUID) -> ImportJob | None:
    return await session.scalar(select(ImportJob).where(
        ImportJob.user_id == user.id, ImportJob.provider == "youtube",
        ImportJob.source_metadata_json["referenceId"].as_string() == str(candidate_id),
        ImportJob.project_id.is_not(None),
    ).order_by(ImportJob.created_at.desc()).limit(1))


@router.get("/candidates/{candidate_id}/import", response_model=ImportJobOut | None)
async def get_candidate_import(candidate_id: UUID, user: CurrentUser, session: SessionDep):
    await _candidate(session, user, candidate_id)
    job = await _source_import(session, user, candidate_id)
    return ImportJobOut.of(job) if job else None


@router.post("/candidates/{candidate_id}/import", response_model=ImportJobOut, status_code=202)
async def import_candidate_video(candidate_id: UUID, user: CurrentUser, session: SessionDep):
    row = await session.scalar(select(CreativeCandidate).where(
        CreativeCandidate.id == candidate_id, CreativeCandidate.user_id == user.id).with_for_update())
    if row is None:
        raise NotFound("Ролик не найден")
    if row.provider != "youtube":
        raise Invalid("Скачивание этого источника пока не подключено", "DOWNLOAD_PROVIDER_UNSUPPORTED")
    youtube_id_from_url(row.url)
    previous = await _source_import(session, user, candidate_id)
    if previous and previous.status != ImportStatus.cancelled and (
        previous.status != ImportStatus.ready or previous.media_asset_id is not None
    ):
        return ImportJobOut.of(previous)
    project = StudioProject(user_id=user.id, name=f"Уникализатор: {row.title or row.provider_reference_id}"[:200],
                            settings_json={"miningReferenceId": str(row.id), "blocks": [],
                                           "importAnalysis": {"thumbnail": True, "scenes": False, "transcription": False},
                                           "output": {"count": 1}})
    session.add(project)
    await session.flush()
    job = ImportJob(user_id=user.id, project_id=project.id, source_type=ImportSourceType.external_provider,
                    provider="youtube", source_url=row.url, original_filename=row.title[:255],
                    source_metadata_json={"referenceId": str(row.id), "usageType": row.usage_type},
                    status=ImportStatus.queued, bytes_downloaded=0)
    session.add(job)
    if row.status != "SAVED":
        row.status = "SAVED"
        record_event(session, user.id, "candidate_saved", candidate_id=row.id)
    record_event(session, user.id, "download_requested", candidate_id=row.id,
                 details={"projectId": str(project.id)})
    await session.commit()
    await enqueue("studio_import", job_id=str(job.id))
    return ImportJobOut.of(job)


@router.get("/candidates/{candidate_id}/thumbnail")
async def candidate_thumbnail(candidate_id: UUID, user: CurrentUser, session: SessionDep) -> Response:
    row = await _candidate(session, user, candidate_id)
    if row.provider != "youtube" or not row.thumbnail_url:
        raise NotFound("Обложка не найдена")
    try:
        video_id = youtube_id_from_url(row.url)
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.get(f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg")
        if (response.status_code != 200 or len(response.content) > 2 * 1024 * 1024
                or not response.headers.get("content-type", "").startswith("image/")):
            raise NotFound("Обложка не найдена")
    except (httpx.HTTPError, MiningProviderError):
        raise NotFound("Обложка временно недоступна") from None
    return Response(response.content, media_type=response.headers["content-type"],
                    headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.get("/candidates/{candidate_id}/metrics")
async def candidate_metrics(candidate_id: UUID, user: CurrentUser, session: SessionDep) -> list[dict]:
    row = await _candidate(session, user, candidate_id)
    snaps = await session.scalars(select(CreativeMetricSnapshot).where(
        CreativeMetricSnapshot.candidate_id == row.id,
    ).order_by(CreativeMetricSnapshot.collected_at.asc()).limit(500))
    return [{"timestamp": item.collected_at, "views": item.views, "likes": item.likes,
             "comments": item.comments} for item in snaps]


@router.post("/candidates/{candidate_id}/analyze", status_code=202)
async def analyze_candidate(candidate_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    row = await _candidate(session, user, candidate_id)
    if not settings.creative_mining_enabled or not settings.creative_text_api_key:
        raise ApiError("Для анализа настройте Creative Mining и ключ AI-сервиса", "AI_ANALYSIS_NOT_CONFIGURED", 503)
    if row.status in {"REJECTED", "ARCHIVED"}:
        raise Invalid("Отклонённый референс нельзя анализировать", "CANDIDATE_NOT_ACTIVE")
    dna = await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == row.id))
    if dna and dna.confirmed_at:
        raise Invalid("Подтверждённая механика уже сохранена", "DNA_ALREADY_CONFIRMED")
    job = await queue_reference_analysis(session, row)
    if job is None:
        raise ApiError("Дневной лимит AI-анализа исчерпан", "AI_ANALYSIS_LIMIT", 429)
    await session.commit()
    return {"id": str(job.id), "status": job.status, "error": job.error_message}


@router.get("/candidates/{candidate_id}/analysis")
async def candidate_analysis(candidate_id: UUID, user: CurrentUser, session: SessionDep) -> dict | None:
    await _candidate(session, user, candidate_id)
    job = await session.scalar(select(StudioMediaJob).where(
        StudioMediaJob.user_id == user.id, StudioMediaJob.kind == "mining_analysis",
        StudioMediaJob.payload_json["candidateId"].as_string() == str(candidate_id),
    ).order_by(StudioMediaJob.created_at.desc()).limit(1))
    return {"id": str(job.id), "status": job.status, "error": job.error_message} if job else None


@router.get("/candidates/{candidate_id}/performance")
async def candidate_performance(candidate_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    """Attribute published, measured posts to an owned creative's reference."""
    await _candidate(session, user, candidate_id)
    outputs = list(await session.scalars(select(StudioOutput).join(
        StudioProject, StudioOutput.project_id == StudioProject.id).where(
        StudioProject.user_id == user.id, StudioOutput.kind == "final",
        StudioOutput.status == StudioOutputStatus.ready,
        StudioOutput.metadata_json["creative"]["referenceId"].as_string() == str(candidate_id),
        StudioOutput.video_id.is_not(None))))
    matched = outputs
    video_ids = [row.video_id for row in matched]
    posts = list(await session.scalars(select(Post).where(
        Post.video_id.in_(video_ids), Post.status == PostStatus.published))) if video_ids else []
    measured = [row for row in posts if row.stats_json and row.stats_json.get("collected_at")
                and isinstance(row.stats_json.get("views"), (int, float))]
    values = [int(row.stats_json["views"]) for row in measured]
    return {"referenceId": str(candidate_id), "readyOutputs": len(matched),
            "publishedPosts": len(posts), "measuredPosts": len(measured),
            "medianViews": median(values) if values else None,
            "totalViews": sum(values) if values else None}


@router.post("/candidates/{candidate_id}/refresh")
async def refresh_candidate(candidate_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    row = await _candidate(session, user, candidate_id)
    if row.provider != "youtube":
        raise Invalid("Для этого источника автоматическое обновление метрик пока недоступно", "UNSUPPORTED_PROVIDER")
    if not settings.creative_mining_enabled or not settings.youtube_api_key:
        raise _provider_error(MiningProviderError("YOUTUBE_NOT_CONFIGURED"))
    try:
        item = await YouTubeProvider(settings.youtube_api_key).get_details(row.provider_reference_id)
    except MiningProviderError as exc:
        raise _provider_error(exc) from None
    if item is None:
        raise NotFound("Видео YouTube больше недоступно")
    row = await upsert_candidate(session, user.id, item)
    await session.commit()
    return candidate_data(row)


@router.patch("/candidates/{candidate_id}")
async def patch_candidate(candidate_id: UUID, payload: CandidatePatch,
                          user: CurrentUser, session: SessionDep) -> dict:
    row = await _candidate(session, user, candidate_id)
    previous_status = row.status
    if payload.status is not None:
        row.status = payload.status
    if row.status != previous_status and row.status in {"SAVED", "REJECTED"}:
        record_event(session, user.id, "candidate_saved" if row.status == "SAVED" else "candidate_rejected",
                     candidate_id=row.id)
    metadata = dict(row.metadata_json or {})
    if "vertical" in payload.model_fields_set:
        metadata["vertical"] = payload.vertical.strip() if payload.vertical else None
    if "theme" in payload.model_fields_set:
        metadata["theme"] = payload.theme.strip() if payload.theme else None
    if "tags" in payload.model_fields_set:
        metadata["tags"] = list(dict.fromkeys(tag.strip()[:40] for tag in (payload.tags or []) if tag.strip()))
    row.metadata_json = metadata
    await session.commit()
    return candidate_data(row)


@router.put("/candidates/{candidate_id}/dna")
async def save_dna(candidate_id: UUID, payload: DNAInput, user: CurrentUser,
                   session: SessionDep) -> dict:
    row = await _candidate(session, user, candidate_id)
    if payload.payoff_time is not None and row.duration_seconds is not None and payload.payoff_time > row.duration_seconds:
        raise Invalid("Время развязки выходит за пределы ролика", "INVALID_PAYOFF_TIME")
    dna = await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == row.id))
    if dna is None:
        dna = CreativeDNA(candidate_id=row.id)
        session.add(dna)
        await session.flush()
    dna.data_json = payload.model_dump(by_alias=True)
    dna.evidence_type = "operator_review"
    dna.confirmed_at = utcnow() if payload.confirmed else None
    if payload.confirmed:
        record_event(session, user.id, "candidate_analyzed", candidate_id=row.id,
                     details={"evidence": "operator_review", "creativeDnaId": str(dna.id)})
    await session.commit()
    return {**dna.data_json, "evidenceType": dna.evidence_type, "confirmedAt": dna.confirmed_at}


@router.get("/audit")
async def mining_audit(user: CurrentUser, session: SessionDep,
                       candidate_id: UUID | None = None, limit: int = Query(100, ge=1, le=500)) -> list[dict]:
    if candidate_id is not None:
        await _candidate(session, user, candidate_id)
    query = select(MiningAuditEvent).where(MiningAuditEvent.user_id == user.id)
    if candidate_id is not None:
        query = query.where(MiningAuditEvent.candidate_id == candidate_id)
    rows = list(await session.scalars(query.order_by(MiningAuditEvent.created_at.desc()).limit(limit)))
    return [{"id": str(row.id), "candidateId": str(row.candidate_id) if row.candidate_id else None,
             "postId": row.post_id, "eventType": row.event_type, "details": row.details_json,
             "createdAt": row.created_at} for row in rows]


@router.get("/profiles")
async def list_profiles(user: CurrentUser, session: SessionDep) -> list[dict]:
    rows = await session.scalars(select(MiningProfile).where(MiningProfile.user_id == user.id).order_by(MiningProfile.created_at.desc()))
    return [_profile_data(row) for row in rows]


@router.post("/profiles")
async def create_profile(payload: ProfileInput, user: CurrentUser, session: SessionDep) -> dict:
    if payload.is_active and (not settings.creative_mining_enabled or not settings.youtube_api_key):
        raise _provider_error(MiningProviderError("YOUTUBE_NOT_CONFIGURED"))
    keywords = list(dict.fromkeys(item.strip()[:100] for item in payload.keywords if item.strip()))
    if not keywords:
        raise Invalid("Добавьте хотя бы одно поисковое слово")
    row = MiningProfile(user_id=user.id, name=payload.name.strip(), sources_json=["youtube"],
                        keywords_json=keywords, filters_json={"region": payload.region,
                        "language": payload.language, "duration": payload.duration,
                        "channelId": payload.channel_id, "order": payload.order,
                        "maxAgeHours": payload.max_age_hours,
                        "publishedBefore": payload.published_before.isoformat() if payload.published_before else None,
                        "minTrendScore": payload.min_trend_score,
                        "minVelocity": payload.min_velocity,
                        "minViews": payload.min_views,
                        "minEngagementRate": payload.min_engagement_rate,
                        "vertical": payload.vertical.strip() if payload.vertical else None,
                        "theme": payload.theme.strip() if payload.theme else None},
                        scan_interval_hours=payload.scan_interval_hours, is_active=payload.is_active)
    session.add(row)
    await session.commit()
    return _profile_data(row)


async def _profile(session: SessionDep, user: CurrentUser, profile_id: UUID) -> MiningProfile:
    row = await session.get(MiningProfile, profile_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Поисковый профиль не найден")
    return row


@router.patch("/profiles/{profile_id}")
async def patch_profile(profile_id: UUID, payload: ProfilePatch,
                        user: CurrentUser, session: SessionDep) -> dict:
    row = await _profile(session, user, profile_id)
    if payload.is_active is not None:
        if payload.is_active and (not settings.creative_mining_enabled or not settings.youtube_api_key):
            raise _provider_error(MiningProviderError("YOUTUBE_NOT_CONFIGURED"))
        row.is_active = payload.is_active
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.keywords is not None:
        keywords = list(dict.fromkeys(item.strip()[:100] for item in payload.keywords if item.strip()))
        if not keywords:
            raise Invalid("Добавьте хотя бы одно поисковое слово", "INVALID_KEYWORDS")
        row.keywords_json = keywords
    if payload.scan_interval_hours is not None:
        row.scan_interval_hours = payload.scan_interval_hours
    filters = dict(row.filters_json or {})
    for field, key in (("region", "region"), ("language", "language"),
                       ("duration", "duration"), ("channel_id", "channelId"),
                       ("order", "order"), ("max_age_hours", "maxAgeHours"),
                       ("published_before", "publishedBefore"),
                       ("min_trend_score", "minTrendScore"), ("min_velocity", "minVelocity"),
                       ("min_views", "minViews"), ("min_engagement_rate", "minEngagementRate"),
                       ("vertical", "vertical"), ("theme", "theme")):
        if field in payload.model_fields_set:
            value = getattr(payload, field)
            if value is None and field in {"order", "max_age_hours"}:
                value = "date" if field == "order" else 48
            if field == "published_before" and value is not None:
                value = value.isoformat()
            if field in {"vertical", "theme"} and value is not None:
                value = value.strip() or None
            filters[key] = value
    row.filters_json = filters
    await session.commit()
    return _profile_data(row)


@router.post("/profiles/{profile_id}/scan", status_code=202)
async def scan_profile(profile_id: UUID, user: CurrentUser, session: SessionDep) -> dict:
    row = await _profile(session, user, profile_id)
    if not settings.creative_mining_enabled or not settings.youtube_api_key:
        raise _provider_error(MiningProviderError("YOUTUBE_NOT_CONFIGURED"))
    if row.scan_requested_at is None:
        row.scan_requested_at = utcnow()
        row.last_error = None
    await session.commit()
    return {"profile": _profile_data(row), "queued": True}
