"""Уведомления интерфейса.

Отдельного раздела в ТЗ нет — это витрина тех же событий, что Фаза 4 шлёт в
Telegram (ТЗ 4.3).
"""

from fastapi import APIRouter, Query, Response, status
from sqlalchemy import select, update

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import NotFound
from app.db.models import Notification
from app.schemas.misc import NotificationOut

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=list[NotificationOut])
async def list_notifications(
    user: CurrentUser, session: SessionDep, limit: int = Query(50, ge=1, le=200)
) -> list[NotificationOut]:
    rows = await session.scalars(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(limit)
    )
    return [NotificationOut.of(n) for n in rows]


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def mark_all_read(user: CurrentUser, session: SessionDep) -> Response:
    await session.execute(
        update(Notification)
        .where(Notification.user_id == user.id, Notification.read.is_(False))
        .values(read=True)
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def mark_read(notification_id: int, user: CurrentUser, session: SessionDep) -> Response:
    item = await session.get(Notification, notification_id)
    if item is None or item.user_id != user.id:
        raise NotFound("Уведомление не найдено")
    item.read = True
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
