"""Часовой пояс аккаунта под его прокси

Revision ID: 0010
Revises: 0009
Create Date: 2026-09-27

Часовой пояс браузера мы задаём сами — иначе берётся пояс машины, а сервер живёт
в UTC, и все аккаунты оказываются одним пользователем в нулевом поясе при
русском интерфейсе.

Но выбирался он по хешу id аккаунта, то есть вразрез с прокси. Аккаунт на
немецком адресе заявлял Asia/Yekaterinburg — пару «IP в Германии, часы на
Урале» площадке ничего не стоит сверить, и живой пользователь так не выглядит.
Выходной адрес мы при этом знаем: его возвращает проверка прокси.

Столбец хранит выясненный пояс. Пусто — работает прежний выбор по хешу: пояс
украшение отпечатка, и ронять из-за него публикацию незачем. Человек может
задать значение руками — например когда прокси резидентный и geo-сервис врёт.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "accounts", sa.Column("timezone", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("accounts", "timezone")
