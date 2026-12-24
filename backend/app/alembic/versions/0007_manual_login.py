"""Заявки на ручной вход в аккаунт

Revision ID: 0007
Revises: 0006
Create Date: 2026-09-13

Автоматический вход возможен не всегда. Страница `/accounts/login/` с
датацентрового адреса отвечает 429, а сохранённая сессия однажды перестаёт
приниматься — 12.09.2026 на этом встали 17 публикаций подряд. Дальше нужен
человек: он входит сам, а сервис забирает готовую сессию.

Браузер при этом живёт на сервере, в контейнере `poster`, и показывается
человеку через VNC. Значит, заявку надо где-то хранить: HTTP-процесс `app`
её записывает, воркер подбирает и ведёт — тем же способом, что и монтаж.
Держать это в памяти нельзя, процессы разные.

Пароль VNC и номер экрана живут в строке, а не в настройках: они свои у
каждого сеанса и умирают вместе с ним.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "manual_logins",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        # requested — записана, воркер ещё не взял;
        # running   — браузер поднимается;
        # ready     — можно подключаться, в строке есть порт и пароль;
        # done      — сессия получена и сохранена;
        # failed    — не вышло, причина в message;
        # expired   — человек не пришёл, сеанс закрыт по сроку.
        sa.Column("status", sa.String(length=20), nullable=False, server_default="requested"),
        sa.Column("message", sa.Text(), nullable=True),
        # Куда подключаться и с каким паролем. Порт — внутри сети compose,
        # наружу он не публикуется; пароль одноразовый, свой у каждого сеанса.
        sa.Column("vnc_port", sa.Integer(), nullable=True),
        sa.Column("vnc_password", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    # По этому индексу воркер ищет свежие заявки, а интерфейс — текущий сеанс
    # аккаунта. Без него оба запроса шли бы полным сканом.
    op.create_index(
        op.f("ix_manual_logins_account_id"), "manual_logins", ["account_id"], unique=False
    )
    op.create_index(op.f("ix_manual_logins_status"), "manual_logins", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_manual_logins_status"), table_name="manual_logins")
    op.drop_index(op.f("ix_manual_logins_account_id"), table_name="manual_logins")
    op.drop_table("manual_logins")
