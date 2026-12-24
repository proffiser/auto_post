"""Saved account filters and account-based experiments.

These are organizational records. They never move accounts or change the
publishing pipeline.
"""

from uuid import UUID

from fastapi import APIRouter, Response, status
from pydantic import Field
from sqlalchemy import delete, select

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import NotFound
from app.db.models import (Account, AccountExperiment, AccountExperimentMember, Post, PostStatus,
                           AccountProxyUsage, AccountSavedView)
from app.schemas.common import CamelModel

router = APIRouter(prefix="/account-workspace", tags=["account-workspace"])


@router.get("/activity")
async def account_activity(user: CurrentUser, session: SessionDep) -> dict[str, dict]:
    """Saved metrics for published posts, scoped to the current user's accounts.

    These are cumulative post counts. A 24-hour increase needs historical
    snapshots, which the application does not store yet.
    """
    rows = (await session.execute(
        select(Post.account_id, Post.actual_time, Post.stats_json)
        .join(Account, Account.id == Post.account_id)
        .where(Account.user_id == user.id, Post.status == PostStatus.published)
        .order_by(Post.account_id, Post.actual_time.desc().nullslast(), Post.id.desc())
    )).all()
    result: dict[str, dict] = {}
    for account_id, posted_at, stats_json in rows:
        key = str(account_id)
        if key not in result:
            result[key] = {
                "lastPostAt": posted_at.isoformat() if posted_at else None,
                "lastPostViews": None,
                "postCount": 0,
                "measuredPostCount": 0,
                "views": None,
                "likes": None,
                "comments": None,
                "shares": None,
                "metricsUpdatedAt": None,
            }
        item = result[key]
        item["postCount"] += 1
        stats = stats_json if isinstance(stats_json, dict) else {}
        checked_at = stats.get("collected_at")
        has_values = any(isinstance(stats.get(metric), int) and stats[metric] > 0
                         for metric in ("views", "likes", "comments", "shares"))
        measured = isinstance(checked_at, str) or has_values
        if item["postCount"] == 1 and measured and isinstance(stats.get("views"), int):
            item["lastPostViews"] = stats["views"]
        if not measured:
            continue
        item["measuredPostCount"] += 1
        for metric in ("views", "likes", "comments", "shares"):
            value = stats.get(metric)
            if isinstance(value, int):
                item[metric] = (item[metric] or 0) + value
        if isinstance(checked_at, str) and (item["metricsUpdatedAt"] is None or checked_at > item["metricsUpdatedAt"]):
            item["metricsUpdatedAt"] = checked_at
    return result


class SavedViewIn(CamelModel):
    name: str = Field(min_length=1, max_length=100)
    filters: dict[str, str] = Field(default_factory=dict)


class SavedViewOut(CamelModel):
    id: str
    name: str
    filters: dict[str, str]

    @classmethod
    def of(cls, row: AccountSavedView) -> "SavedViewOut":
        return cls(id=str(row.id), name=row.name, filters=row.filters_json or {})


class ExperimentIn(CamelModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    status: str = Field(default="draft", pattern="^(draft|running|paused|completed)$")


class ExperimentMembersIn(CamelModel):
    account_ids: list[UUID] = Field(min_length=1, max_length=500)
    arm: str = Field(min_length=1, max_length=60)


class ExperimentOut(CamelModel):
    id: str
    name: str
    description: str
    status: str
    created_at: str
    members: list[dict[str, str]]


async def _experiment(session: SessionDep, user_id: UUID, experiment_id: UUID) -> AccountExperiment:
    row = await session.scalar(select(AccountExperiment).where(
        AccountExperiment.id == experiment_id, AccountExperiment.user_id == user_id))
    if row is None:
        raise NotFound("Эксперимент не найден")
    return row


async def _experiment_out(session: SessionDep, row: AccountExperiment) -> ExperimentOut:
    members = (await session.scalars(select(AccountExperimentMember).where(
        AccountExperimentMember.experiment_id == row.id))).all()
    return ExperimentOut(id=str(row.id), name=row.name, description=row.description,
                         status=row.status, created_at=row.created_at.isoformat(),
                         members=[{"accountId": str(member.account_id), "arm": member.arm}
                                  for member in members])


@router.get("/views", response_model=list[SavedViewOut])
async def list_views(user: CurrentUser, session: SessionDep) -> list[SavedViewOut]:
    rows = (await session.scalars(select(AccountSavedView).where(
        AccountSavedView.user_id == user.id).order_by(AccountSavedView.created_at))).all()
    return [SavedViewOut.of(row) for row in rows]


@router.post("/views", response_model=SavedViewOut, status_code=status.HTTP_201_CREATED)
async def create_view(payload: SavedViewIn, user: CurrentUser, session: SessionDep) -> SavedViewOut:
    row = AccountSavedView(user_id=user.id, name=payload.name.strip(), filters_json=payload.filters)
    session.add(row)
    await session.commit()
    return SavedViewOut.of(row)


@router.put("/views/{view_id}", response_model=SavedViewOut)
async def update_view(view_id: UUID, payload: SavedViewIn, user: CurrentUser,
                      session: SessionDep) -> SavedViewOut:
    row = await session.scalar(select(AccountSavedView).where(
        AccountSavedView.id == view_id, AccountSavedView.user_id == user.id))
    if row is None:
        raise NotFound("Представление не найдено")
    row.name = payload.name.strip()
    row.filters_json = payload.filters
    await session.commit()
    return SavedViewOut.of(row)


@router.delete("/views/{view_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_view(view_id: UUID, user: CurrentUser, session: SessionDep) -> Response:
    row = await session.scalar(select(AccountSavedView).where(
        AccountSavedView.id == view_id, AccountSavedView.user_id == user.id))
    if row is None:
        raise NotFound("Представление не найдено")
    await session.delete(row)
    await session.commit()
    return Response(status_code=204)


@router.get("/experiments", response_model=list[ExperimentOut])
async def list_experiments(user: CurrentUser, session: SessionDep) -> list[ExperimentOut]:
    rows = (await session.scalars(select(AccountExperiment).where(
        AccountExperiment.user_id == user.id).order_by(AccountExperiment.created_at.desc()))).all()
    return [await _experiment_out(session, row) for row in rows]


@router.post("/experiments", response_model=ExperimentOut, status_code=status.HTTP_201_CREATED)
async def create_experiment(payload: ExperimentIn, user: CurrentUser,
                            session: SessionDep) -> ExperimentOut:
    row = AccountExperiment(user_id=user.id, name=payload.name.strip(),
                            description=payload.description.strip(), status=payload.status)
    session.add(row)
    await session.commit()
    return await _experiment_out(session, row)


@router.put("/experiments/{experiment_id}", response_model=ExperimentOut)
async def update_experiment(experiment_id: UUID, payload: ExperimentIn,
                            user: CurrentUser, session: SessionDep) -> ExperimentOut:
    row = await _experiment(session, user.id, experiment_id)
    row.name = payload.name.strip()
    row.description = payload.description.strip()
    row.status = payload.status
    await session.commit()
    return await _experiment_out(session, row)


@router.post("/experiments/{experiment_id}/members", response_model=ExperimentOut)
async def add_members(experiment_id: UUID, payload: ExperimentMembersIn,
                      user: CurrentUser, session: SessionDep) -> ExperimentOut:
    row = await _experiment(session, user.id, experiment_id)
    wanted = set(payload.account_ids)
    owned = set((await session.scalars(select(Account.id).where(
        Account.user_id == user.id, Account.id.in_(wanted)))).all())
    if owned != wanted:
        raise NotFound("Один или несколько аккаунтов не найдены")
    existing = {member.account_id: member for member in (await session.scalars(
        select(AccountExperimentMember).where(
            AccountExperimentMember.experiment_id == row.id,
            AccountExperimentMember.account_id.in_(wanted),
        ))).all()}
    for account_id in wanted:
        if account_id in existing:
            existing[account_id].arm = payload.arm.strip()
        else:
            session.add(AccountExperimentMember(experiment_id=row.id, account_id=account_id,
                                                arm=payload.arm.strip()))
    await session.commit()
    return await _experiment_out(session, row)


@router.delete("/experiments/{experiment_id}/members/{account_id}", status_code=204)
async def remove_member(experiment_id: UUID, account_id: UUID, user: CurrentUser,
                        session: SessionDep) -> Response:
    row = await _experiment(session, user.id, experiment_id)
    await session.execute(delete(AccountExperimentMember).where(
        AccountExperimentMember.experiment_id == row.id,
        AccountExperimentMember.account_id == account_id))
    await session.commit()
    return Response(status_code=204)


@router.get("/proxy-history")
async def proxy_history(host: str, user: CurrentUser, session: SessionDep) -> list[dict]:
    """Past bindings by safe IP/host; pre-migration hash-only rows cannot match."""
    if len(host) > 255 or not host.strip():
        return []
    rows = (await session.scalars(select(AccountProxyUsage).where(
        AccountProxyUsage.user_id == user.id,
        AccountProxyUsage.proxy_host == host.strip().lower()).order_by(
            AccountProxyUsage.created_at.desc()))).all()
    result = {}
    for row in rows:
        result.setdefault(str(row.account_id), {
            "accountId": str(row.account_id), "username": f"@{row.login}",
            "platform": row.platform, "lastUsedAt": row.created_at.isoformat(),
        })
    return list(result.values())
