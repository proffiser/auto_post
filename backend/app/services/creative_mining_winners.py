"""Observed 24-hour winner funnel; missing post metrics stay unevaluated."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from math import ceil
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import (Account, CreativeCandidate, CreativeVariant, Post, PostMetricSnapshot,
                           PostStatus, StudioOutput, StudioOutputStatus, StudioProject)


def _age_24h_view(post: Post, snapshots: list[PostMetricSnapshot]) -> int | None:
    if post.actual_time is None:
        return None
    published = post.actual_time if post.actual_time.tzinfo else post.actual_time.replace(tzinfo=UTC)
    matches = []
    for snapshot in snapshots:
        if snapshot.views is None:
            continue
        observed = snapshot.observed_at if snapshot.observed_at.tzinfo else snapshot.observed_at.replace(tzinfo=UTC)
        hours = (observed - published).total_seconds() / 3600
        if 18 <= hours <= 30:
            matches.append((abs(hours - 24), snapshot.views))
    return min(matches)[1] if matches else None


async def winner_funnel(session: AsyncSession, user_id: UUID) -> dict:
    saved = set(await session.scalars(select(CreativeCandidate.id).where(
        CreativeCandidate.user_id == user_id, CreativeCandidate.status == "SAVED")))
    variants = list(await session.scalars(select(CreativeVariant).where(CreativeVariant.user_id == user_id)))
    variant_refs: dict[str, str] = {}
    for variant in variants:
        raw = (variant.plan_json or {}).get("referenceId")
        try:
            reference_id = UUID(raw) if isinstance(raw, str) else None
        except ValueError:
            continue
        if reference_id in saved:
            variant_refs[str(variant.id)] = str(reference_id)
    outputs = list(await session.scalars(select(StudioOutput).join(
        StudioProject, StudioOutput.project_id == StudioProject.id).where(
        StudioProject.user_id == user_id, StudioOutput.kind == "final",
        StudioOutput.status == StudioOutputStatus.ready, StudioOutput.video_id.is_not(None))))
    creative_posts: dict[int, tuple[Post, str, str]] = {}
    ambiguous_posts: set[int] = set()
    accounts = list(await session.scalars(select(Account).where(Account.user_id == user_id)))
    account_ids = [row.id for row in accounts]
    posts = list(await session.scalars(select(Post).where(
        Post.account_id.in_(account_ids), Post.status == PostStatus.published,
        Post.actual_time >= datetime.now(UTC) - timedelta(days=180)))) if account_ids else []
    posts_by_video: dict[int, list[Post]] = defaultdict(list)
    for post in posts:
        posts_by_video[post.video_id].append(post)
    for output in outputs:
        creative = (output.metadata_json or {}).get("creative") or {}
        variant_id = creative.get("variantId") if isinstance(creative, dict) else None
        if variant_id not in variant_refs or creative.get("referenceId") != variant_refs[variant_id]:
            continue
        for post in posts_by_video.get(output.video_id, []):
            if post.id in ambiguous_posts:
                continue
            if post.id in creative_posts:
                creative_posts.pop(post.id)
                ambiguous_posts.add(post.id)
                continue
            creative_posts[post.id] = (post, variant_id, variant_refs[variant_id])
    published_variant_ids = {variant_id for _, variant_id, _ in creative_posts.values()}
    snapshots = list(await session.scalars(select(PostMetricSnapshot).where(
        PostMetricSnapshot.post_id.in_([post.id for post in posts])))) if posts else []
    by_post: dict[int, list[PostMetricSnapshot]] = defaultdict(list)
    for snapshot in snapshots:
        by_post[snapshot.post_id].append(snapshot)
    measured = {post.id: value for post in posts
                if (value := _age_24h_view(post, by_post[post.id])) is not None}
    account_baselines: dict[UUID, list[tuple[int, int]]] = defaultdict(list)
    for post in posts:
        if post.id in measured:
            account_baselines[post.account_id].append((post.id, measured[post.id]))
    evaluated = 0
    winners: set[int] = set()
    winning_variants: set[str] = set()
    winning_refs: set[str] = set()
    for post, variant_id, reference_id in creative_posts.values():
        views = measured.get(post.id)
        baseline = sorted(value for other_id, value in account_baselines[post.account_id]
                          if other_id != post.id)
        if views is None or len(baseline) < settings.mining_winner_min_baseline_posts:
            continue
        p75 = baseline[ceil(0.75 * len(baseline)) - 1]
        evaluated += 1
        if views > p75:
            winners.add(post.id)
            winning_variants.add(variant_id)
            winning_refs.add(reference_id)
    return {"savedReferences": len(saved),
            "referencesWithVariants": len(set(variant_refs.values())),
            "variantsCreated": len(variant_refs),
            "variantsPublished": len(published_variant_ids),
            "publishedPosts": len(creative_posts),
            "postsEvaluated24h": evaluated,
            "winningPosts": len(winners),
            "winningVariants": len(winning_variants),
            "winningReferences": len(winning_refs),
            "minBaselinePosts": settings.mining_winner_min_baseline_posts,
            "winnerRule": f"views_24h > account P75; at least {settings.mining_winner_min_baseline_posts} other measured posts"}
