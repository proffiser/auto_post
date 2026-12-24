"""Маршрут обработки ролика: базовый рендер или полный монтаж

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-04

Колонка нужна потому, что режим должен пережить передачу задачи воркеру:
`scan_pending_videos()` перезапускает `video_processing` только по `video_id`,
а `tasks._key()` строит ключ дедупликации из параметров — режим в параметрах
задачи и терялся бы, и разводил бы два прогона над одним файлом.

Существующим строкам ставится `full`: до этой миграции все точки входа шли
полным монтажом, и поведение не должно измениться.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROCESS_MODES = ("base", "full")

MODE_TYPE = sa.Enum(
    *PROCESS_MODES,
    name="process_mode",
    native_enum=False,
    length=20,
    create_constraint=True,
)


def upgrade() -> None:
    op.add_column(
        "videos",
        sa.Column("process_mode", MODE_TYPE, nullable=False, server_default="full"),
    )


def downgrade() -> None:
    op.drop_column("videos", "process_mode")
