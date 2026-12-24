"""Шаблоны монтажа (ТЗ 1.3 /templates)."""

from uuid import UUID

from fastapi import APIRouter, Response, status
from sqlalchemy import or_, select

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import Conflict, NotFound
from app.db.models import Template
from app.schemas.projects import TemplateIn, TemplateOut

router = APIRouter(prefix="/templates", tags=["templates"])


@router.get("", response_model=list[TemplateOut])
async def list_templates(user: CurrentUser, session: SessionDep) -> list[TemplateOut]:
    """Системные шаблоны (user_id IS NULL) плюс собственные."""
    rows = await session.scalars(
        select(Template)
        .where(or_(Template.user_id.is_(None), Template.user_id == user.id))
        .order_by(Template.user_id.is_(None).desc(), Template.created_at)
    )
    return [TemplateOut.of(t) for t in rows]


@router.post("", response_model=TemplateOut, status_code=status.HTTP_201_CREATED)
async def create_template(
    payload: TemplateIn, user: CurrentUser, session: SessionDep
) -> TemplateOut:
    template = Template(user_id=user.id, **payload.model_dump())
    session.add(template)
    await session.commit()
    return TemplateOut.of(template)


async def _get_own_template(session: SessionDep, user_id: UUID, template_id: UUID) -> Template:
    template = await session.get(Template, template_id)
    if template is None:
        raise NotFound("Шаблон не найден")
    if template.user_id is None:
        raise Conflict("Системный шаблон нельзя менять — сделайте копию", "SYSTEM_TEMPLATE")
    if template.user_id != user_id:
        raise NotFound("Шаблон не найден")
    return template


@router.put("/{template_id}", response_model=TemplateOut)
async def update_template(
    template_id: UUID, payload: TemplateIn, user: CurrentUser, session: SessionDep
) -> TemplateOut:
    template = await _get_own_template(session, user.id, template_id)
    for field, value in payload.model_dump().items():
        setattr(template, field, value)
    await session.commit()
    return TemplateOut.of(template)


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_template(template_id: UUID, user: CurrentUser, session: SessionDep) -> Response:
    template = await _get_own_template(session, user.id, template_id)
    await session.delete(template)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
