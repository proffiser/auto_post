"""Compact, account-scoped Creative Mining history without media or secrets."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Account, CreativeCandidate, MiningAuditEvent, Post, StudioOutput


def record_event(session: AsyncSession, user_id: UUID, event_type: str, *,
                 candidate_id: UUID | None = None, post_id: int | None = None,
                 details: dict | None = None) -> None:
    session.add(MiningAuditEvent(user_id=user_id, candidate_id=candidate_id,
                                 post_id=post_id, event_type=event_type,
                                 details_json=details or {}))


async def record_published_event(session: AsyncSession, post: Post) -> bool:
    """Attribute a published post only when its final Studio output is unambiguous."""
    if post.id is None or post.video_id is None:
        return False
    prior = await session.scalar(select(MiningAuditEvent.id).where(
        MiningAuditEvent.event_type == "published", MiningAuditEvent.post_id == post.id))
    if prior is not None:
        return False
    account = await session.get(Account, post.account_id)
    if account is None:
        return False
    outputs = list(await session.scalars(select(StudioOutput).where(
        StudioOutput.video_id == post.video_id, StudioOutput.kind == "final")))
    attributed = []
    for output in outputs:
        creative = (output.metadata_json or {}).get("creative")
        reference_id = creative.get("referenceId") if isinstance(creative, dict) else None
        try:
            candidate_id = UUID(reference_id) if reference_id else None
        except (TypeError, ValueError):
            continue
        if candidate_id is None:
            continue
        candidate = await session.get(CreativeCandidate, candidate_id)
        if candidate is not None and candidate.user_id == account.user_id:
            attributed.append((output, creative, candidate_id))
    if len(attributed) != 1:
        return False
    output, creative, candidate_id = attributed[0]
    try:
        async with session.begin_nested():
            record_event(session, account.user_id, "published", candidate_id=candidate_id,
                         post_id=post.id,
                         details={"outputId": output.id, "variantId": creative.get("variantId"),
                                  "creativeDnaId": creative.get("creativeDnaId")})
            await session.flush()
    except IntegrityError:
        return False
    return True
