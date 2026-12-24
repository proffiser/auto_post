"""Пачка раскладки у публикации

Revision ID: 0005
Revises: 0004
Create Date: 2026-09-10

Планировщик расписания раскладывает пачку видео по времени и создаёт из неё
пачку публикаций. Без общего признака такая раскладка не существует как
объект: её нельзя ни показать целиком, ни отменить разом — только перебирать
посты по одному и гадать, какие из них были вместе.

Колонка, а не занятое `ab_test_group`: у того поля своё назначение, и
переиспользование заминировало бы A/B-тесты.

Пусто у публикаций, поставленных поодиночке, — таких большинство, поэтому
`nullable`.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("posts", sa.Column("batch_id", sa.Uuid(), nullable=True))
    # По этому индексу выбирается вся пачка: показать календарь, отменить
    # остаток. Без него выборка шла бы полным сканом таблицы публикаций.
    op.create_index(op.f("ix_posts_batch_id"), "posts", ["batch_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_posts_batch_id"), table_name="posts")
    op.drop_column("posts", "batch_id")
