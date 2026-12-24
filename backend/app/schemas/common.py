"""Общее для всех схем.

Фронтенд написан на camelCase (`frontend/src/types.ts`), БД — на snake_case.
Стык делаем здесь: наружу поля отдаются алиасами в camelCase, внутрь принимаются
и в том, и в другом написании.
"""

from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

T = TypeVar("T")


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


class Paginated(CamelModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    per_page: int


class PageQuery(CamelModel):
    page: int = 1
    per_page: int = 20
