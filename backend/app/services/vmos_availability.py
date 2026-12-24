"""Estimate lock availability without treating a forecast as completion."""
from datetime import UTC, datetime, timedelta
from math import ceil

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased

from app.db.models import Account, Post, PostStatus, VmosTask


async def upcoming_phone_publication(session, pad_code: str, *, now: datetime | None = None):
    """A deferred tail cannot reserve a phone while an earlier send needs review."""
    now = utc(now or datetime.now(UTC))
    previous = aliased(Post)
    blocked_by_review = select(previous.id).join(
        VmosTask, VmosTask.post_id == previous.id,
    ).where(
        previous.account_id == Post.account_id,
        previous.id != Post.id,
        previous.status == PostStatus.pending_review,
        previous.scheduled_time < Post.scheduled_time,
        VmosTask.error_code.in_(("SUBMISSION_INCOMPLETE", "DRAFT_SAVED_ONLY")),
    ).correlate(Post).exists()
    return await session.scalar(select(Post.scheduled_time).join(
        Account, Account.id == Post.account_id,
    ).where(
        Account.vmos_pad_code == pad_code,
        Post.scheduled_time <= now + timedelta(minutes=3),
        or_(Post.status == PostStatus.publishing,
            and_(Post.status == PostStatus.scheduled, ~blocked_by_review)),
    ).order_by(Post.scheduled_time).limit(1))


def utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def timestamp(raw) -> datetime | None:
    try:
        return utc(datetime.fromisoformat(raw)) if isinstance(raw, str) else None
    except ValueError:
        return None


async def estimate_availability(session, pad_code: str, task: VmosTask | None,
                                *, now: datetime | None = None,
                                scheduled_publication: datetime | None = None) -> dict:
    now = utc(now or datetime.now(UTC))
    result = {"estimatedAvailableAt": None, "estimatedRemainingSeconds": None,
              "estimateKind": "unknown", "estimateOverdue": False}
    if task is None and scheduled_publication is None:
        return {**result, "estimateKind": "free"}
    operation = task.operation if task is not None else "publish_direct"
    data = (task.result_json or {}) if task is not None else {}
    target = None
    kind = "unknown"
    if task is not None and operation == "warmup_direct":
        target = timestamp(data.get("estimated_finish_at"))
        if target is not None:
            kind = "planned"
    elif task is not None and operation == "live_control":
        if task.phase != "collecting_metrics" or data.get("purpose") != "stats_collection":
            # Browser leases renew their TTL: its expiry cannot predict when
            # the operator will finish looking at the phone.
            return result
        expiry = timestamp(data.get("expires_at"))
        if expiry is not None:
            # Both mobile collectors reserve budget + 60 seconds for cleanup.
            target = expiry - timedelta(seconds=60)
            kind = "limit"
    if target is None:
        query = select(VmosTask).where(
            VmosTask.pad_code == pad_code, VmosTask.operation == operation,
            VmosTask.status.in_(("success", "uncertain")), VmosTask.finished_at.is_not(None),
            VmosTask.created_at >= now-timedelta(days=14),
        ).order_by(VmosTask.created_at.desc()).limit(30)
        samples = []
        for previous in await session.scalars(query):
            if operation == "live_control" and (previous.result_json or {}).get("purpose") != "stats_collection":
                continue
            seconds = (utc(previous.finished_at)-utc(previous.created_at)).total_seconds()
            if 10 <= seconds <= 3600:
                samples.append(seconds)
        if len(samples) >= 3:
            samples.sort()
            duration = samples[ceil(len(samples)*.75)-1]
            start = utc(task.created_at) if task is not None else utc(scheduled_publication)
            # An overdue scheduled post has not necessarily started yet.
            if task is not None or start >= now:
                target = start+timedelta(seconds=duration)
                kind = "history"
    if target is None:
        return result
    if target <= now:
        return {**result, "estimateKind": kind, "estimateOverdue": True}
    return {**result, "estimatedAvailableAt": target.isoformat(),
            "estimatedRemainingSeconds": ceil((target-now).total_seconds()), "estimateKind": kind}
