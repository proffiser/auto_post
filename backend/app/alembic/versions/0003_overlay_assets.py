"""Картинки-ассеты для наложения на кадр

Revision ID: 0003
Revises: 0002
Create Date: 2026-09-04

Отдельная таблица, а не ключ хранилища строкой в `videos.structure_json`.
Причины две. Права: ключ в JSON никем не проверяется, и `asset_id` из чужого
проекта отрисовался бы молча — с таблицей владелец сверяется тем же способом,
что и у видео. Размер исходника: он нужен на рендере, чтобы предупредить об
апскейле, и держать его здесь дешевле, чем гонять ffprobe на каждый проход.

`video_id` необязателен: логотип бренда живёт дольше одного ролика, а баннер
акции привязывается к конкретному. Обе связи каскадные — удаление проекта или
пользователя уносит и записи; сами файлы чистит вызывающий код.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Тот же приём, что в 0001: BIGSERIAL в Postgres, INTEGER в SQLite, на
# котором гоняются тесты. Без варианта `alembic check` видит расхождение с
# метаданными модели.
BIG_FK = sa.BigInteger().with_variant(sa.Integer, "sqlite")

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "overlay_assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("video_id", BIG_FK, nullable=True),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("image_codec", sa.String(length=30), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("size_mb", sa.Float(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["video_id"], ["videos.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_overlay_assets_user_id"), "overlay_assets", ["user_id"], unique=False
    )
    op.create_index(
        op.f("ix_overlay_assets_video_id"), "overlay_assets", ["video_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_overlay_assets_video_id"), table_name="overlay_assets")
    op.drop_index(op.f("ix_overlay_assets_user_id"), table_name="overlay_assets")
    op.drop_table("overlay_assets")
