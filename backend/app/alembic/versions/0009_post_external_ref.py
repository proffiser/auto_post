"""Номер публикации у сервиса, который её доставил

Revision ID: 0009
Revises: 0008
Create Date: 2026-09-25

Ветка `api` отдаёт ролик в Postmypost и получает номер публикации у них. Этот
номер мы получали и выбрасывали — а он единственный способ спросить позже, вышел
ли ролик и какой у него адрес.

Без него подтверждение было вынуждено искать ссылку в их аналитике, а она
отстаёт примерно на сутки. 24.09.2026 четыре публикации провисели без ссылок от
двух до тринадцати часов: ролики вышли, а спросить напрямую было нечем.

Отдельно про адрес. Сразу после выхода их API отдаёт заготовку
`https://www.tiktok.com/@/video/v_pub_url~v2-1.<число>` — и число в ней не номер
ролика: проверено через oEmbed, такого ролика не существует. Настоящий номер
появляется позже, в виде `@/video/<число>`, уже без имени автора. Значит ждать
надо именно повторного запроса к публикации — вот ему и нужен этот столбец.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "posts", sa.Column("external_ref", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("posts", "external_ref")
