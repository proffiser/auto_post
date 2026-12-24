"""Способ публикации и связь аккаунта с Postmypost

Revision ID: 0008
Revises: 0007
Create Date: 2026-09-22

Появляется вторая ветка доставки: часть аккаунтов публикует нашим браузером,
часть — через API Postmypost. Обе работают одновременно, потому что это условие
сравнения, ради которого разделение и заводится.

`external_ref` отдельно от `publish_via` намеренно. Аккаунт может публиковаться
браузером, а измеряться через аналитику Postmypost: своих метрик у нас негусто
(просмотры и лайки, без охвата и вовлечённости), а для TikTok нет вообще
никаких. Без общего прибора две ветки сравнивались бы по беднейшему набору.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Значение по умолчанию проставляем и на уровне БД: существующие аккаунты
    # публикуются браузером, и колонка не должна оказаться пустой ни на миг.
    op.add_column(
        "accounts",
        sa.Column(
            "publish_via",
            sa.String(length=20),
            nullable=False,
            server_default="browser",
        ),
    )
    op.add_column(
        "accounts", sa.Column("external_ref", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("accounts", "external_ref")
    op.drop_column("accounts", "publish_via")
