"""A/B-тесты шаблонов (ТЗ 1.3 группа «A/B», ТЗ 6.1).

Тест — это две ветки публикаций одного замысла: разные проекты (а значит,
разные шаблоны монтажа) на разные аккаунты. Через сутки после последней
публикации считаем, у какой ветки выше средний охват.
"""

from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, status
from pydantic import Field
from sqlalchemy import select

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Conflict, Invalid, NotFound
from app.db.models import Account, Post, PostStatus, Video, VideoStatus
from app.schemas.common import CamelModel
from app.services import ab_tests, templating

router = APIRouter(prefix="/ab-tests", tags=["ab-tests"])


class BranchIn(CamelModel):
    branch: str = Field(min_length=1, max_length=8)
    project_id: str
    account_ids: list[str] = Field(min_length=1)


class AbTestIn(CamelModel):
    name: str = Field(min_length=1, max_length=60)
    start_at: datetime
    interval_minutes: int = 0
    branches: list[BranchIn] = Field(min_length=2)


class BranchOut(CamelModel):
    branch: str
    posts: int
    views: int
    likes: int
    comments: int
    views_per_post: float


class AbTestOut(CamelModel):
    name: str
    branches: list[BranchOut]
    winner: str | None
    settled: bool
    reason: str

    @classmethod
    def of(cls, result: ab_tests.TestResult) -> "AbTestOut":
        return cls(
            name=result.name,
            branches=[
                BranchOut(
                    branch=b.branch,
                    posts=b.posts,
                    views=b.views,
                    likes=b.likes,
                    comments=b.comments,
                    views_per_post=round(b.views_per_post, 1),
                )
                for b in result.branches
            ],
            winner=result.winner,
            settled=result.settled,
            reason=result.reason,
        )


@router.get("", response_model=list[str])
async def list_tests(user: CurrentUser, session: SessionDep) -> list[str]:
    return await ab_tests.list_names(session, user.id)


@router.post("", response_model=AbTestOut, status_code=status.HTTP_201_CREATED)
async def create_test(payload: AbTestIn, user: CurrentUser, session: SessionDep) -> AbTestOut:
    """Запланировать публикации обеих веток и пометить их именем теста."""
    if await ab_tests.load_posts(session, user.id, payload.name.strip()):
        raise Conflict("Тест с таким именем уже идёт", "AB_TEST_EXISTS")

    branch_names = {b.branch.strip().upper() for b in payload.branches}
    if len(branch_names) != len(payload.branches):
        raise Invalid("Ветки должны называться по-разному", "AB_BRANCH_DUPLICATE")

    created: list[Post] = []
    for branch in payload.branches:
        try:
            video = await session.get(Video, int(branch.project_id))
        except ValueError as e:
            raise Invalid("projectId должен быть числом", "INVALID_PROJECT_ID") from e
        if video is None or video.user_id != user.id:
            raise NotFound(f"Проект {branch.project_id} не найден")
        if video.status is VideoStatus.error:
            raise Conflict(
                f"Проект «{video.name}» не смонтирован", "PROJECT_ERROR"
            )

        try:
            account_ids = [UUID(a) for a in branch.account_ids]
        except ValueError as e:
            raise Invalid("accountIds должны быть UUID", "INVALID_ACCOUNT_ID") from e

        accounts = {
            a.id: a
            for a in await session.scalars(
                select(Account).where(Account.id.in_(account_ids), Account.user_id == user.id)
            )
        }
        missing = [str(i) for i in account_ids if i not in accounts]
        if missing:
            raise NotFound(f"Аккаунты не найдены: {', '.join(missing)}")

        for index, account_id in enumerate(account_ids):
            # Подпись собираем тем же способом, что и обычное планирование:
            # переменные шаблона должны работать и внутри теста.
            caption = templating.compose_caption(video, None, accounts[account_id])
            created.append(
                Post(
                    account_id=account_id,
                    video_id=video.id,
                    platform=accounts[account_id].platform,
                    caption=caption,
                    scheduled_time=payload.start_at
                    + timedelta(minutes=payload.interval_minutes * index),
                    status=PostStatus.scheduled,
                    ab_test_group=ab_tests.label(payload.name, branch.branch),
                )
            )

    session.add_all(created)
    await session.commit()
    return AbTestOut.of(ab_tests.summarize(payload.name.strip(), created))


@router.get("/{name}/results", response_model=AbTestOut)
async def test_results(name: str, user: CurrentUser, session: SessionDep) -> AbTestOut:
    posts = await ab_tests.load_posts(session, user.id, name)
    if not posts:
        raise NotFound("Тест не найден")
    return AbTestOut.of(ab_tests.summarize(name, posts))
