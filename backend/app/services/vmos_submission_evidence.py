"""Validate persisted phone evidence independently of anonymous web availability."""
from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.models import Post, Video, VmosTask, Account
from app.services.storage import storage
from app.services.vmos_cloud import VMOSCloudError


class PhoneSubmissionStillStaged(VMOSCloudError):
    """An unfinished/unknown composer cannot be navigated away from safely."""


class PhoneLink(str):
    def __new__(cls, url, evidence):
        value = super().__new__(cls, url)
        value.evidence = dict(evidence)
        return value


async def review_has_phone_priority(session, pad_code, now) -> bool:
    """Only eligible bounded reads hold the phone; manual exceptions do not."""
    from app.services.vmos_publication_review import _due
    from app.services.vmos_tasks import has_current_login
    rows = (await session.execute(select(Post, Account).join(Account, Post.account_id == Account.id).where(
        Account.vmos_pad_code == pad_code, Account.status.in_(("active", "warming_up")),
        Post.status == "pending_review", Post.external_ref.like("vmos:%"),
        Post.actual_time >= now-timedelta(days=7)))).all()
    for post, account in rows:
        if not await has_current_login(session, account):
            continue
        state = (post.stats_json or {}).get("publication_confirmation") or {}
        if state.get("state") in {"waiting_phone", "checking_phone"} and _due(state, now+timedelta(minutes=5)):
            return True
        if not state.get("state"):
            job = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id))
            data = (job.result_json or {}) if job else {}
            if (job and job.status in {"success", "uncertain"} and job.finished_at
                    and job.error_code in {"PUBLIC_URL_UNAVAILABLE", "SUBMISSION_INCOMPLETE"}
                    and not (data.get("candidate_url") or data.get("post_url"))
                    and source_checks_match(post, account, job, completed=False, require_caption_digest=True)):
                return True
    return False


def caption_digest(caption: str) -> str:
    return hashlib.sha256((caption or "").encode("utf-8")).hexdigest()


def source_checks_match(post, account, job, *, completed: bool = True,
                        require_caption_digest: bool = False) -> bool:
    proof = (job.result_json or {}).get("phone_review_proof") or {}
    checks = ("source_selected", "source_match_verified", "caption_verified",
              "submit_intent", "publish_tap_acknowledged")
    digest = proof.get("caption_sha256")
    return bool(job.account_id == account.id == post.account_id
                and job.post_id == post.id and job.pad_code == account.vmos_pad_code
                and proof.get("source_id") == str(post.video_id)
                and proof.get("account_id") == str(account.id)
                and proof.get("android_user_id") == (account.vmos_android_user_id or 0)
                and re.fullmatch(r"[0-9a-f]{64}", str(proof.get("source_sha256", "")))
                and all(proof.get(key) is True for key in checks)
                and (not completed or proof.get("submit_completed") is True)
                and (not require_caption_digest or digest is not None)
                and (digest is None or digest == caption_digest(post.caption)))


async def source_file_matches(session, post, job) -> bool:
    video = await session.get(Video, post.video_id)
    if video is None or not video.processed_path:
        return False
    expected = ((job.result_json or {}).get("phone_review_proof") or {}).get("source_sha256")
    def checksum():
        try:
            with storage.path(video.processed_path).open("rb") as source:
                return hashlib.file_digest(source, "sha256").hexdigest()
        except (OSError, ValueError):
            return None
    return bool(expected and await asyncio.to_thread(checksum) == expected)


def utc(moment):
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def unique_tiktok_send(session, post, account, job, url, *, completed=True,
                             require_caption_digest=True) -> bool:
    match = re.fullmatch(r"https://www\.tiktok\.com/@([A-Za-z0-9._]+)/video/(\d{15,20})", url or "")
    if (not match or match[1].casefold() != account.login.casefold()
            or job.finished_at is None or not source_checks_match(
                post, account, job, completed=completed, require_caption_digest=require_caption_digest)):
        return False
    try:
        created = datetime.fromtimestamp(int(match[2]) >> 32, UTC)
    except (ValueError, OverflowError, OSError):
        return False
    if not utc(job.created_at)-timedelta(minutes=2) <= created <= utc(job.finished_at)+timedelta(minutes=2):
        return False
    if await session.scalar(select(Post.id).where(Post.id != post.id, Post.post_url == url).limit(1)):
        return False
    # Another submission in this interval makes the association ambiguous.
    rows = await session.scalars(select(VmosTask).where(
        VmosTask.account_id == account.id, VmosTask.id != job.id,
        VmosTask.operation == "publish_direct",
        VmosTask.created_at <= created+timedelta(minutes=2),
    ))
    for other in rows:
        if other.finished_at and utc(other.finished_at) < utc(job.created_at)-timedelta(minutes=2):
            continue
        data = other.result_json or {}; proof = data.get("phone_review_proof") or {}
        if any(data.get(key) or proof.get(key) for key in (
                "submit_intent", "publish_tap_acknowledged", "submit_completed", "candidate_url", "post_url")):
            return False
    return await source_file_matches(session, post, job)


async def confirm_persisted_tiktok_evidence(session, post, account, job, url, now) -> bool:
    from app.db.models import PostStatus, Platform
    from app.services.creative_mining_audit import record_published_event
    from app.services.vmos_publication_review import _state
    proof = (job.result_json or {}).get("phone_review_proof") or {}
    if (post.status is not PostStatus.pending_review or account.platform is not Platform.tiktok
            or not (post.external_ref or "").startswith("vmos:")
            or job.status not in {"success", "uncertain"} or proof.get("candidate_url") != url
            or not all(proof.get(key) is True for key in (
                "owner_handle_verified", "public_grid_verified", "audience_everyone_verified"))):
        return False
    try:
        checked = utc(datetime.fromisoformat(proof.get("checked_at", "")))
    except (TypeError, ValueError):
        return False
    if not utc(job.created_at) <= checked <= now or not await unique_tiktok_send(session, post, account, job, url):
        return False
    post.status = PostStatus.published;post.post_url = url
    _state(post, "verified_phone", "Публикация подтверждена в приложении по исходнику, аккаунту и ссылке.",
           now, confirmation_source="persisted_phone_evidence", public_page_verified=False)
    job.status = "success";job.phase = "phone_review_confirmed";job.error_code = job.error_message = None
    job.result_json = {**job.result_json, "post_url": url, "confirmation_source": "persisted_phone_evidence",
                       "public_page_verified": False}
    await record_published_event(session, post)
    return True
