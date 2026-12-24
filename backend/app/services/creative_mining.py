"""Persist discovery and measured growth without inventing missing metrics."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import logging
from math import log1p
from statistics import median
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import (Account, CreativeCandidate, CreativeDNA, CreativeMetricSnapshot, MiningAlertEvent, NotificationKind,
                           MiningProfile, MiningProfileCandidate, MiningSearchRun, Post, PostStatus,
                           StudioMediaJob, StudioOutput, StudioOutputStatus, StudioProject)
from app.services.creative_mining_provider import ReferenceMetadata, YouTubeProvider, MiningProviderError
from app.services.creative_mining_audit import record_event
from app.services.notifications import notify

logger = logging.getLogger(__name__)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _score(candidate: CreativeCandidate, now: datetime) -> float | None:
    """A provisional metadata trend score; it requires observed growth."""
    if candidate.views_velocity is None or candidate.published_at is None:
        return None
    age_hours = max(0.0, (now - _utc(candidate.published_at)).total_seconds() / 3600)
    components = {
        "freshness": max(0.0, 1 - age_hours / 168),
        "velocity": min(1.0, log1p(max(0.0, candidate.views_velocity)) / log1p(50000)),
        "acceleration": (min(1.0, max(0.0, candidate.velocity_acceleration) /
                             max(1.0, candidate.views_velocity))
                         if candidate.velocity_acceleration is not None else None),
        "engagement": (min(1.0, candidate.engagement_rate / 0.12)
                       if candidate.engagement_rate is not None else None),
        "views": (min(1.0, log1p(candidate.views) / log1p(1_000_000))
                  if candidate.views is not None else None),
        "channel": (candidate.relative_performance_score / 100
                    if candidate.relative_performance_score is not None else None),
    }
    weights = settings.mining_trend_weights
    available = [(value, max(0.0, weights.get(name, 0.0))) for name, value in components.items()
                 if value is not None]
    weight_sum = sum(weight for _, weight in available)
    return round(100 * sum(value * weight for value, weight in available) / weight_sum, 1) if weight_sum else None


async def record_metrics(session: AsyncSession, candidate: CreativeCandidate,
                         item: ReferenceMetadata, *, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    if item.views is None and item.likes is None and item.comments is None:
        return False
    for key in ("views", "likes", "comments"):
        value = getattr(item, key)
        if value is not None:
            setattr(candidate, key, value)
    candidate.engagement_rate = (round((candidate.likes + candidate.comments) / candidate.views, 5)
                                 if candidate.views and candidate.likes is not None and candidate.comments is not None
                                 else None)
    subscribers = item.channel_subscribers if item.channel_subscribers is not None else candidate.channel_subscribers
    candidate.channel_subscribers = subscribers
    candidate.relative_performance_score = (
        round(100 * min(1.0, log1p(candidate.views / subscribers) / log1p(100)), 1)
        if candidate.views is not None and subscribers and subscribers > 0 else None)
    history = list(await session.scalars(select(CreativeMetricSnapshot).where(
        CreativeMetricSnapshot.candidate_id == candidate.id,
    ).order_by(CreativeMetricSnapshot.collected_at.desc()).limit(500)))
    previous = history[0] if history else None
    if previous and _utc(previous.collected_at) >= now - timedelta(minutes=10) and (
        previous.views, previous.likes, previous.comments) == (item.views, item.likes, item.comments):
        candidate.trend_score = _score(candidate, now)
        return False
    session.add(CreativeMetricSnapshot(candidate_id=candidate.id, collected_at=now,
                                      views=item.views, likes=item.likes, comments=item.comments))
    record_event(session, candidate.user_id, "metrics_updated", candidate_id=candidate.id,
                 details={"views": item.views, "likes": item.likes, "comments": item.comments})
    for horizon in (1, 6, 24):
        value = None
        if item.views is not None:
            observed = [(abs(span - horizon), point, span) for point in history
                        if point.views is not None and item.views >= point.views
                        and 0.75 * horizon <= (span := (now - _utc(point.collected_at)).total_seconds() / 3600)
                        <= 1.25 * horizon]
            if observed:
                _, point, span = min(observed, key=lambda entry: entry[0])
                value = round((item.views - point.views) / span, 2)
        setattr(candidate, f"views_velocity_{horizon}h", value)
    if previous and previous.views is not None and item.views is not None:
        hours = (now - _utc(previous.collected_at)).total_seconds() / 3600
        if hours >= 0.1 and item.views >= previous.views:
            observed = round((item.views - previous.views) / hours, 2)
            candidate.velocity_acceleration = (round(observed - candidate.views_velocity, 2)
                                               if candidate.views_velocity is not None else None)
            candidate.views_velocity = observed
        elif item.views < previous.views:
            candidate.views_velocity = None
            candidate.velocity_acceleration = None
    if item.views is None:
        candidate.views_velocity = None
        candidate.velocity_acceleration = None
    candidate.trend_score = _score(candidate, now)
    return True


async def emit_alert_for_candidate(session: AsyncSession, candidate: CreativeCandidate,
                                   profile_id: UUID | None) -> bool:
    """Alert on measured growth only; repeated scans never notify twice."""
    if profile_id is None or candidate.views_velocity is None or candidate.trend_score is None:
        return False
    profile = await session.get(MiningProfile, profile_id)
    if profile is None or profile.user_id != candidate.user_id or not profile.is_active:
        return False
    filters = profile.filters_json or {}
    min_trend = filters.get("minTrendScore")
    min_velocity = filters.get("minVelocity")
    min_views = filters.get("minViews")
    min_engagement = filters.get("minEngagementRate")
    if all(value is None for value in (min_trend, min_velocity, min_views, min_engagement)):
        return False
    if (min_trend is not None and candidate.trend_score < min_trend) or (
        min_velocity is not None and candidate.views_velocity < min_velocity
    ) or (min_views is not None and (candidate.views is None or candidate.views < min_views)
    ) or (min_engagement is not None and (candidate.engagement_rate is None or
                                          candidate.engagement_rate < min_engagement)
    ):
        return False
    metadata = candidate.metadata_json or {}
    for key in ("vertical", "theme"):
        expected = filters.get(key)
        if expected and str(metadata.get(key) or "").casefold() != str(expected).casefold():
            return False
    existing = await session.scalar(select(MiningAlertEvent.id).where(
        MiningAlertEvent.profile_id == profile_id,
        MiningAlertEvent.candidate_id == candidate.id,
    ))
    if existing is not None:
        return False
    try:
        async with session.begin_nested():
            session.add(MiningAlertEvent(profile_id=profile_id, candidate_id=candidate.id,
                                         trend_score=candidate.trend_score,
                                         views_velocity=candidate.views_velocity))
            await session.flush()
    except IntegrityError:
        return False
    await notify(session, candidate.user_id, NotificationKind.info,
                 "Растущий референс Creative Mining",
                 f"{candidate.title or candidate.url}\nСкорость: {candidate.views_velocity:,.0f} просмотров/ч · тренд: {candidate.trend_score:.0f}/100\n{candidate.url}",
                 telegram=False)
    return True


async def link_candidate_profile(session: AsyncSession, candidate: CreativeCandidate,
                                 profile_id: UUID) -> None:
    existing = await session.get(MiningProfileCandidate, (profile_id, candidate.id))
    if existing is not None:
        return
    try:
        async with session.begin_nested():
            session.add(MiningProfileCandidate(profile_id=profile_id, candidate_id=candidate.id))
            await session.flush()
    except IntegrityError:
        pass


async def emit_linked_alerts(session: AsyncSession, candidate: CreativeCandidate,
                             profile_id: UUID | None = None) -> None:
    profile_ids = set(await session.scalars(select(MiningProfileCandidate.profile_id).where(
        MiningProfileCandidate.candidate_id == candidate.id)))
    if candidate.profile_id is not None:
        profile_ids.add(candidate.profile_id)
    if profile_id is not None:
        profile_ids.add(profile_id)
    for linked_id in profile_ids:
        await emit_alert_for_candidate(session, candidate, linked_id)


async def upsert_candidate(session: AsyncSession, user_id: UUID, item: ReferenceMetadata,
                           *, profile_id: UUID | None = None) -> CreativeCandidate:
    where = (CreativeCandidate.user_id == user_id,
             CreativeCandidate.provider == item.provider,
             CreativeCandidate.provider_reference_id == item.reference_id)
    row = await session.scalar(select(CreativeCandidate).where(*where).with_for_update())
    created = row is None
    if row is None:
        try:
            async with session.begin_nested():
                row = CreativeCandidate(user_id=user_id, profile_id=profile_id,
                                        provider=item.provider, provider_reference_id=item.reference_id,
                                        url=item.url, title=item.title, channel_name=item.channel_name,
                                        status="DISCOVERED", usage_type="REFERENCE_ONLY")
                session.add(row)
                await session.flush()
        except IntegrityError:
            created = False
            row = await session.scalar(select(CreativeCandidate).where(*where).with_for_update())
            if row is None:
                raise
    if created:
        record_event(session, user_id, "candidate_found", candidate_id=row.id,
                     details={"provider": item.provider, "providerReferenceId": item.reference_id})
    if item.title:
        row.title = item.title
    if item.channel_name:
        row.channel_name = item.channel_name
    if item.channel_id:
        row.channel_id = item.channel_id
    if item.thumbnail_url:
        row.thumbnail_url = item.thumbnail_url
    if item.published_at:
        row.published_at = item.published_at
    if item.duration_seconds is not None:
        row.duration_seconds = item.duration_seconds
    metadata = dict(row.metadata_json or {})
    if item.license_checked:
        metadata.update(providerLicense=item.license,licenseCheckedAt=datetime.now(UTC).isoformat())
    for key, value in (("description", item.description[:8000]), ("language", item.language),
                       ("category", item.category)):
        if value:
            metadata[key] = value
    row.metadata_json = metadata
    if profile_id and row.profile_id is None:
        row.profile_id = profile_id
    if profile_id:
        await link_candidate_profile(session, row, profile_id)
    recorded = await record_metrics(session, row, item)
    if recorded:
        await emit_linked_alerts(session, row, profile_id)
    return row


async def queue_reference_analysis(session: AsyncSession, candidate: CreativeCandidate,
                                   *, automatic: bool = False) -> StudioMediaJob | None:
    """Reserve a bounded background job; suggestions never approve a reference."""
    from app.services.ai_policy import configured
    if not settings.creative_mining_enabled or automatic and not configured():
        return None
    if candidate.status in {"REJECTED", "ARCHIVED"}:
        return None
    if automatic and (candidate.trend_score is None or
                      candidate.trend_score < settings.mining_auto_analysis_trend_score):
        return None
    dna = await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == candidate.id))
    if dna and dna.confirmed_at:
        return None
    jobs = list(await session.scalars(select(StudioMediaJob).where(
        StudioMediaJob.user_id == candidate.user_id, StudioMediaJob.kind == "mining_analysis",
        StudioMediaJob.payload_json["candidateId"].as_string() == str(candidate.id),
        StudioMediaJob.status.in_(["queued", "processing"]))))
    if jobs:
        return jobs[0]
    if automatic and dna is not None:
        return None
    day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    used = await session.scalar(select(func.count()).select_from(StudioMediaJob).where(
        StudioMediaJob.kind == "mining_analysis", StudioMediaJob.created_at >= day_start))
    limit = settings.effective_mining_ai_limit()
    if limit > 0 and (used or 0) >= limit:
        return None
    job = StudioMediaJob(user_id=candidate.user_id, kind="mining_analysis", status="queued",
                         payload_json={"candidateId": str(candidate.id), "priorStatus": candidate.status})
    session.add(job)
    candidate.status = "ANALYZING"
    await session.flush()
    return job


async def remaining_youtube_searches(session: AsyncSession, *, now: datetime | None = None) -> int | None:
    """Cheap preflight; actual collection still enforces the shared quota."""
    if settings.mining_max_searches_per_day==0:return None
    now=now or datetime.now(UTC)
    day=now.astimezone(ZoneInfo('America/Los_Angeles')).replace(hour=0,minute=0,second=0,microsecond=0).astimezone(UTC)
    used=await session.scalar(select(func.count()).select_from(MiningSearchRun).where(
        MiningSearchRun.provider=='youtube',MiningSearchRun.created_at>=day))
    return max(0,settings.mining_max_searches_per_day-int(used or 0))


async def search_youtube(session: AsyncSession, user_id: UUID, query: str, *,
                         region: str | None = None, language: str | None = None,
                         duration: str | None = None, channel_id: str | None = None,
                         order: str = "date",
                         max_age_hours: int | None = 48, published_before: datetime | None = None,
                         profile_id: UUID | None = None,
                         limit: int | None = None, hd_only: bool = False,video_license: str | None=None) -> list[CreativeCandidate]:
    if not settings.creative_mining_enabled or not settings.youtube_api_key:
        raise MiningProviderError("YOUTUBE_NOT_CONFIGURED")
    now = datetime.now(UTC)
    published_after = now - timedelta(hours=max_age_hours) if max_age_hours else None
    normalized = query.strip()[:500]
    # The legacy history column is varchar(150). Retain the complete provider
    # query in the cache filters so long exclusions neither overflow PostgreSQL
    # nor collide with another query sharing the same display prefix.
    history_query = normalized[:150]
    if (not normalized or max_age_hours is not None and not 1 <= max_age_hours <= 87600
            or duration not in {None, "short", "medium", "long"}
            or order not in {"date", "viewCount", "relevance"}
            or (channel_id is not None and not channel_id.strip())
            or (published_before is not None and
                (published_before.tzinfo is None or published_after is not None and published_before <= published_after))):
        raise MiningProviderError("INVALID_SEARCH")
    channel_id = channel_id.strip() if channel_id else None
    filters = {"region": region, "language": language, "duration": duration,
               "channelId": channel_id, "order": order, "maxAgeHours": max_age_hours,
               "publishedBefore": published_before.isoformat() if published_before else None,
               "hdOnly":hd_only,"limit":limit or settings.mining_search_results_per_query}
    if len(normalized) > 150:
        filters["fullQuery"] = normalized
    if video_license:
        if video_license not in {'youtube','creativeCommon'}:raise MiningProviderError('INVALID_SEARCH')
        filters['videoLicense']=video_license
    # A successful recent run is a cache hit. It reuses stored candidates and
    # does not spend another YouTube search request.
    cached = await session.scalar(select(MiningSearchRun).where(
        MiningSearchRun.user_id == user_id, MiningSearchRun.provider == "youtube",
        MiningSearchRun.query == history_query, MiningSearchRun.filters_json == filters,
        MiningSearchRun.status == "ready", MiningSearchRun.created_at > now - timedelta(minutes=30),
    ).order_by(MiningSearchRun.created_at.desc()).limit(1))
    if cached:
        ids = [UUID(value) for value in cached.result_ids_json or []]
        if not ids:
            return []
        rows = list(await session.scalars(select(CreativeCandidate).where(
            CreativeCandidate.user_id == user_id, CreativeCandidate.id.in_(ids),
        )))
        by_id = {row.id: row for row in rows}
        if profile_id is not None:
            for row in rows:
                await link_candidate_profile(session, row, profile_id)
                await emit_linked_alerts(session, row, profile_id)
            await session.commit()
        return [by_id[item] for item in ids if item in by_id]
    # YouTube resets daily search quota at midnight Pacific Time.
    pacific = now.astimezone(ZoneInfo("America/Los_Angeles"))
    day_start = pacific.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    count = await session.scalar(select(func.count()).select_from(MiningSearchRun).where(
        MiningSearchRun.provider == "youtube",
        MiningSearchRun.created_at >= day_start,
    ))
    if settings.mining_max_searches_per_day>0 and (count or 0) >= settings.mining_max_searches_per_day:
        raise MiningProviderError("SEARCH_DAILY_LIMIT_REACHED")
    run = MiningSearchRun(user_id=user_id, profile_id=profile_id, provider="youtube",
                          query=history_query, filters_json=filters, status="processing")
    session.add(run)
    await session.commit()
    provider = YouTubeProvider(settings.youtube_api_key)
    try:
        found = await provider.search(normalized, published_after=published_after,
                                      published_before=published_before,
                                      region=region, language=language, duration=duration,
                                      channel_id=channel_id, order=order,
                                      limit=limit or settings.mining_search_results_per_query,
                                      **({'video_license':video_license} if video_license else {}),
                                      **({'hd_only':True} if hd_only else {}))
        rows = [await upsert_candidate(session, user_id, item, profile_id=profile_id) for item in found]
        run.results_found = len(rows)
        run.result_ids_json = [str(row.id) for row in rows]
        run.status = "ready"
        run.finished_at = datetime.now(UTC)
        await session.commit()
        return rows
    except MiningProviderError as exc:
        run.status = "failed"
        run.error_code = exc.code
        run.finished_at = datetime.now(UTC)
        await session.commit()
        raise
    except Exception as exc:
        await session.rollback()
        run = await session.get(MiningSearchRun, run.id)
        if run is not None:
            run.status = "failed"
            run.error_code = "SOURCE_ERROR"
            run.finished_at = datetime.now(UTC)
            await session.commit()
        logger.warning("Creative Mining search failed: %s", type(exc).__name__)
        raise MiningProviderError("SOURCE_ERROR") from exc


def candidate_data(row: CreativeCandidate) -> dict:
    age_hours = ((datetime.now(UTC) - _utc(row.published_at)).total_seconds() / 3600
                 if row.published_at else None)
    emerging = bool(age_hours is not None and 0 <= age_hours <= 24 and
                    (row.views or 0) >= settings.mining_emerging_min_views and
                    row.velocity_acceleration is not None and row.velocity_acceleration > 0)
    return {"id": str(row.id), "provider": row.provider,
            "providerReferenceId": row.provider_reference_id, "url": row.url,
            "title": row.title, "channelName": row.channel_name,
            "thumbnailUrl": (f"/api/studio/mining/candidates/{row.id}/thumbnail"
                             if row.provider == "youtube" and row.thumbnail_url else row.thumbnail_url),
            "publishedAt": row.published_at,
            "durationSeconds": row.duration_seconds, "views": row.views,
            "likes": row.likes, "comments": row.comments,
            "viewsVelocity": row.views_velocity, "velocityAcceleration": row.velocity_acceleration,
            "viewsVelocity1h": row.views_velocity_1h, "viewsVelocity6h": row.views_velocity_6h,
            "viewsVelocity24h": row.views_velocity_24h,
            "isEmerging": emerging, "engagementRate": row.engagement_rate,
            "trendScore": row.trend_score,
            "channelSubscribers": row.channel_subscribers,
            "relativePerformanceScore": row.relative_performance_score,
            "status": row.status,
            "usageType": row.usage_type, "metadata": row.metadata_json,
            "createdAt": row.created_at}


async def pattern_performance(session: AsyncSession, user_id: UUID) -> list[dict]:
    """Summarize measured own posts by confirmed reference DNA, with sample sizes."""
    outputs = list(await session.scalars(select(StudioOutput).join(
        StudioProject, StudioOutput.project_id == StudioProject.id).where(
        StudioProject.user_id == user_id, StudioOutput.kind == "final",
        StudioOutput.status == StudioOutputStatus.ready,
        StudioOutput.video_id.is_not(None))))
    video_refs: dict[int, str] = {}
    ambiguous: set[int] = set()
    for output in outputs:
        creative = (output.metadata_json or {}).get("creative")
        reference = creative.get("referenceId") if isinstance(creative, dict) else None
        if not isinstance(reference, str) or not reference:
            continue
        if output.video_id in video_refs and video_refs[output.video_id] != reference:
            ambiguous.add(output.video_id)
        video_refs[output.video_id] = reference
    for video_id in ambiguous:
        video_refs.pop(video_id, None)
    if not video_refs:
        return []
    dna_rows = list(await session.scalars(select(CreativeDNA).join(
        CreativeCandidate, CreativeDNA.candidate_id == CreativeCandidate.id).where(
        CreativeCandidate.user_id == user_id,
        CreativeDNA.confirmed_at.is_not(None))))
    patterns = {str(dna.candidate_id): dna.data_json or {} for dna in dna_rows}
    posts = list(await session.scalars(select(Post).join(Account, Post.account_id == Account.id).where(
        Account.user_id == user_id, Post.video_id.in_(video_refs),
        Post.status == PostStatus.published)))
    groups: dict[tuple[str, str, str], dict] = {}
    for post in posts:
        dna = patterns.get(video_refs[post.video_id])
        if not dna:
            continue
        stats = post.stats_json or {}
        raw_views = stats.get("views") if stats.get("collected_at") else None
        views = raw_views if type(raw_views) is int and raw_views >= 0 else None
        for attribute in ("hook_type", "structure", "pacing", "emotion"):
            value = dna.get(attribute)
            if not isinstance(value, str) or not value.strip():
                continue
            key = (attribute, value.strip().upper(), post.platform.value)
            group = groups.setdefault(key, {"attribute": attribute, "value": key[1],
                                            "platform": key[2], "posts": 0, "views": []})
            group["posts"] += 1
            if views is not None:
                group["views"].append(views)
    result = []
    for group in groups.values():
        values = sorted(group.pop("views"))
        group.update({"measuredPosts": len(values),
                      "medianViews": median(values) if values else None,
                      "p75Views": values[(3 * (len(values) - 1)) // 4] if len(values) >= 4 else None,
                      "p90Views": values[(9 * (len(values) - 1)) // 10] if len(values) >= 10 else None})
        result.append(group)
    return sorted(result, key=lambda row: (-row["measuredPosts"], row["attribute"], row["value"]))


async def query_performance(session: AsyncSession, user_id: UUID) -> list[dict]:
    """Show which recent search terms produced saved references and rendered work."""
    runs = list(await session.scalars(select(MiningSearchRun).where(
        MiningSearchRun.user_id == user_id, MiningSearchRun.status == "ready",
    ).order_by(MiningSearchRun.created_at.desc()).limit(500)))
    groups: dict[str, dict] = {}
    all_ids: set[str] = set()
    for run in runs:
        group = groups.setdefault(run.query.casefold(), {
            "query": run.query, "runs": 0, "candidateIds": set(), "lastRunAt": run.created_at,
        })
        group["runs"] += 1
        ids = set(run.result_ids_json or [])
        group["candidateIds"].update(ids)
        all_ids.update(ids)
    if not groups:
        return []
    candidates = list(await session.scalars(select(CreativeCandidate).where(
        CreativeCandidate.user_id == user_id,
        CreativeCandidate.id.in_([UUID(raw) for raw in all_ids])))) if all_ids else []
    statuses = {str(row.id): row.status for row in candidates}
    outputs = list(await session.scalars(select(StudioOutput).join(
        StudioProject, StudioOutput.project_id == StudioProject.id).where(
        StudioProject.user_id == user_id, StudioOutput.kind == "final",
        StudioOutput.status == StudioOutputStatus.ready)))
    rendered: set[str] = set()
    for output in outputs:
        creative = (output.metadata_json or {}).get("creative")
        raw = creative.get("referenceId") if isinstance(creative, dict) else None
        if isinstance(raw, str):
            rendered.add(raw)
    return [{"query": group["query"], "runs": group["runs"],
             "found": len(group["candidateIds"]),
             "saved": sum(statuses.get(raw) == "SAVED" for raw in group["candidateIds"]),
             "renderedReferences": len(group["candidateIds"] & rendered),
             "lastRunAt": group["lastRunAt"]}
            for group in groups.values()]


async def scan_due_profiles() -> None:
    if not settings.creative_mining_enabled or not settings.youtube_api_key:
        return
    now = datetime.now(UTC)
    async with SessionMaker() as session:
        profiles = list(await session.scalars(select(MiningProfile).where(
            or_(MiningProfile.is_active.is_(True), MiningProfile.scan_requested_at.is_not(None)),
        ).order_by(MiningProfile.scan_requested_at.desc().nullslast(),
                   MiningProfile.last_scanned_at.asc().nullsfirst()).limit(20)))
        due = [row for row in profiles if row.scan_requested_at is not None or
               (row.is_active and (row.last_scanned_at is None or
                _utc(row.last_scanned_at) <= now - timedelta(
                    seconds=max(row.scan_interval_hours * 3600, settings.mining_scan_interval_seconds))))]
        # Bound work in one scheduler tick so render and publishing stay responsive.
        for profile in due[:3]:
            filters = profile.filters_json or {}
            try:
                for query in (profile.keywords_json or [])[:20]:
                    await search_youtube(session, profile.user_id, query, profile_id=profile.id,
                                         region=filters.get("region"), language=filters.get("language"),
                                         duration=filters.get("duration"), channel_id=filters.get("channelId"),
                                         order=filters.get("order", "date"),
                                         max_age_hours=filters.get("maxAgeHours", 48),
                                         published_before=(datetime.fromisoformat(filters["publishedBefore"])
                                                           if filters.get("publishedBefore") else None))
                profile.last_error = None
            except MiningProviderError as exc:
                profile.last_error = exc.code
            profile.scan_requested_at = None
            profile.last_scanned_at = datetime.now(UTC)
            await session.commit()


async def refresh_tracking_candidates() -> None:
    if not settings.creative_mining_enabled or not settings.youtube_api_key:
        return
    async with SessionMaker() as session:
        rows = list(await session.scalars(select(CreativeCandidate).where(
            CreativeCandidate.provider == "youtube",
            CreativeCandidate.status.in_(["DISCOVERED", "TRACKING", "SAVED"]),
            or_(CreativeCandidate.status.in_(["TRACKING", "SAVED"]),
                CreativeCandidate.published_at >= datetime.now(UTC) - timedelta(days=7)),
        ).order_by(CreativeCandidate.updated_at.asc()).limit(100)))
        provider = YouTubeProvider(settings.youtube_api_key)
        for start in range(0, len(rows), 50):
            batch = rows[start:start + 50]
            try:
                found = await provider.get_many([row.provider_reference_id for row in batch])
            except MiningProviderError:
                break
            by_ref = {item.reference_id: item for item in found}
            refreshed = []
            for row in batch:
                item = by_ref.get(row.provider_reference_id)
                if item:
                    refreshed.append(await upsert_candidate(session, row.user_id, item))
            for candidate in sorted(refreshed, key=lambda row: row.trend_score or -1, reverse=True)[:3]:
                await queue_reference_analysis(session, candidate, automatic=True)
            await session.commit()
