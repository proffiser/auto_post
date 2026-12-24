"""Начальная схема: users, accounts, templates, videos, posts, logs, notifications

Revision ID: 0001
Revises:
Create Date: 2026-08-24

Соответствует ТЗ 1.1. Типы описаны здесь целиком, а не импортом из моделей:
миграция должна остаться рабочей, даже когда модели уедут вперёд.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# JSONB в Postgres, JSON в остальных СУБД (на SQLite гоняются тесты).
JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB, "postgresql")
# BIGSERIAL в Postgres; SQLite умеет автоинкремент только для INTEGER.
BIG_PK = sa.BigInteger().with_variant(sa.Integer, "sqlite")

PLATFORMS = ("instagram",)
ACCOUNT_STATUSES = ("active", "paused", "banned", "shadow_banned", "warming_up")
VIDEO_STATUSES = ("uploaded", "processing", "ready", "error")
POST_STATUSES = ("scheduled", "publishing", "published", "failed", "cancelled")
NOTIFICATION_KINDS = ("info", "success", "warning", "error")


def _enum(name: str, values: tuple[str, ...]) -> sa.Enum:
    """VARCHAR + CHECK вместо нативного ENUM: расширить список площадок в
    Фазе 2 будет правкой ограничения, а не ALTER TYPE на живой базе."""
    return sa.Enum(*values, name=name, native_enum=False, length=20)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("role", sa.String(60), nullable=False),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
    )
    # unique=True + index=True в модели дают один уникальный индекс,
    # отдельного UNIQUE-ограничения SQLAlchemy не создаёт.
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("platform", _enum("platform", PLATFORMS), nullable=False),
        sa.Column("login", sa.String(120), nullable=False),
        sa.Column("password_encrypted", sa.Text(), nullable=False),
        sa.Column("totp_secret_encrypted", sa.Text(), nullable=True),
        sa.Column("proxy", sa.String(255), nullable=True),
        sa.Column("session_data", JSON_TYPE, nullable=True),
        sa.Column("status", _enum("account_status", ACCOUNT_STATUSES), nullable=False),
        sa.Column("group_tag", sa.String(120), nullable=True),
        sa.Column("last_check", sa.DateTime(timezone=True), nullable=True),
        sa.Column("followers", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_accounts_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_accounts"),
    )
    op.create_index("ix_accounts_user_id", "accounts", ["user_id"])
    op.create_index("ix_accounts_login", "accounts", ["login"])
    op.create_index("ix_accounts_status", "accounts", ["status"])
    op.create_index("ix_accounts_group_tag", "accounts", ["group_tag"])

    op.create_table(
        "templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("accent", sa.String(32), nullable=False),
        sa.Column("structure_json", JSON_TYPE, nullable=False),
        sa.Column("caption_template", sa.Text(), nullable=False),
        sa.Column("hashtags", JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_templates_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_templates"),
    )
    op.create_index("ix_templates_user_id", "templates", ["user_id"])

    op.create_table(
        "videos",
        sa.Column("id", BIG_PK, autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("template_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source_path", sa.String(500), nullable=False),
        sa.Column("source_filename", sa.String(255), nullable=False),
        sa.Column("source_size_mb", sa.Float(), nullable=False),
        sa.Column("processed_path", sa.String(500), nullable=True),
        sa.Column("duration_sec", sa.Float(), nullable=False),
        sa.Column("status", _enum("video_status", VIDEO_STATUSES), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("structure_json", JSON_TYPE, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_videos_user_id_users", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["account_id"], ["accounts.id"], name="fk_videos_account_id_accounts", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["template_id"], ["templates.id"], name="fk_videos_template_id_templates", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_videos"),
    )
    op.create_index("ix_videos_user_id", "videos", ["user_id"])
    op.create_index("ix_videos_status", "videos", ["status"])

    op.create_table(
        "posts",
        sa.Column("id", BIG_PK, autoincrement=True, nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("video_id", BIG_PK, nullable=False),
        sa.Column("platform", _enum("platform", PLATFORMS), nullable=False),
        sa.Column("caption", sa.Text(), nullable=False),
        sa.Column("post_url", sa.String(500), nullable=True),
        sa.Column("scheduled_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actual_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", _enum("post_status", POST_STATUSES), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("stats_json", JSON_TYPE, nullable=True),
        sa.Column("ab_test_group", sa.String(60), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"], ["accounts.id"], name="fk_posts_account_id_accounts", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["video_id"], ["videos.id"], name="fk_posts_video_id_videos", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_posts"),
    )
    op.create_index("ix_posts_account_id", "posts", ["account_id"])
    op.create_index("ix_posts_video_id", "posts", ["video_id"])
    op.create_index("ix_posts_scheduled_time", "posts", ["scheduled_time"])
    op.create_index("ix_posts_status", "posts", ["status"])

    op.create_table(
        "logs",
        sa.Column("id", BIG_PK, autoincrement=True, nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("module", sa.String(60), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_logs"),
    )
    op.create_index("ix_logs_timestamp", "logs", ["timestamp"])
    op.create_index("ix_logs_module", "logs", ["module"])

    op.create_table(
        "notifications",
        sa.Column("id", BIG_PK, autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("kind", _enum("notification_kind", NOTIFICATION_KINDS), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("read", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_notifications_user_id_users", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_notifications"),
    )
    op.create_index("ix_notifications_user_id", "notifications", ["user_id"])
    op.create_index("ix_notifications_read", "notifications", ["read"])
    op.create_index("ix_notifications_created_at", "notifications", ["created_at"])


def downgrade() -> None:
    op.drop_table("notifications")
    op.drop_table("logs")
    op.drop_table("posts")
    op.drop_table("videos")
    op.drop_table("templates")
    op.drop_table("accounts")
    op.drop_table("users")
