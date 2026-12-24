"""Разрешить запись подписок в журнал прогрева.

Revision ID: 0011
Revises: 0010
Create Date: 2026-09-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("warmup_actions") as batch:
        batch.drop_constraint(op.f("ck_warmup_actions_ck_warmup_actions_kind"), type_="check")
        batch.create_check_constraint(
            op.f("ck_warmup_actions_ck_warmup_actions_kind"),
            "kind IN ('session', 'watch', 'like', 'follow', 'blocked')",
        )


def downgrade() -> None:
    with op.batch_alter_table("warmup_actions") as batch:
        batch.drop_constraint(op.f("ck_warmup_actions_ck_warmup_actions_kind"), type_="check")
        batch.create_check_constraint(
            op.f("ck_warmup_actions_ck_warmup_actions_kind"),
            "kind IN ('session', 'watch', 'like', 'blocked')",
        )
