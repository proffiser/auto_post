"""Журнал прогрева аккаунтов

Revision ID: 0004
Revises: 0003
Create Date: 2026-09-10

Отдельная таблица, а не счётчики в `accounts`. Лимиты прогрева скользящие —
«не больше N лайков за сутки», — и считать их по записям надёжнее, чем
сбрасывать счётчик по расписанию: перезапуск сервиса не обнуляет историю.
Вторая причина — разбор завалов: если площадка ограничила аккаунт, по журналу
видно, что он делал перед этим.

Вид действия хранится строкой с CHECK, как все прочие перечисления в этой
схеме (`native_enum=False`): новое значение добавляется правкой ограничения, а
не `ALTER TYPE`, который в Postgres до 12 нельзя откатить.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Тот же приём, что в 0001: BIGSERIAL в Postgres, INTEGER в SQLite, на
# котором гоняются тесты.
BIG_PK = sa.BigInteger().with_variant(sa.Integer, "sqlite")

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ВИДЫ = ("session", "watch", "like", "blocked")


def upgrade() -> None:
    op.create_table(
        "warmup_actions",
        sa.Column("id", BIG_PK, autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column(
            "kind",
            sa.String(length=20),
            nullable=False,
            server_default="session",
        ),
        sa.Column("target", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("details", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN (" + ", ".join(f"'{в}'" for в in ВИДЫ) + ")",
            name="ck_warmup_actions_kind",
        ),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_warmup_actions_account_id"),
        "warmup_actions",
        ["account_id"],
        unique=False,
    )
    # По этому индексу считаются скользящие лимиты: «сколько лайков за сутки».
    op.create_index(
        op.f("ix_warmup_actions_created_at"),
        "warmup_actions",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_warmup_actions_created_at"), table_name="warmup_actions")
    op.drop_index(op.f("ix_warmup_actions_account_id"), table_name="warmup_actions")
    op.drop_table("warmup_actions")
