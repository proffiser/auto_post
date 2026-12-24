"""Дефолт обработки — базовый маршрут

Revision ID: 0006
Revises: 0005
Create Date: 2026-09-10

Типовой сценарий оказался не тем, под который выбирали дефолт. Ролик чаще
приносят уже готовым и ждут от сервиса одной вещи — публикации; полный монтаж
в этом случае лишний перекод, который вдобавок занимает единственный слот
обработки. Пачка загрузок складывалась в очередь и валилась по таймауту
нарезки (07.09.2026, видео 10-18 на боевом сервере).

Меняется только `server_default` — то, что достанется строкам, созданным без
явного режима. Существующие строки не трогаем: у них режим уже выбран, и
переписывать чужой выбор миграцией нельзя. По той же причине нет `UPDATE`:
проекты, смонтированные полным маршрутом, обязаны остаться полными, иначе
повторная сборка тихо выдала бы другой результат.

Перечисления у нас VARCHAR + CHECK (`native_enum=False`), поэтому смена
значения по умолчанию — это `ALTER COLUMN SET DEFAULT`, без возни с типом.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "videos",
        "process_mode",
        existing_type=sa.String(length=20),
        server_default="base",
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "videos",
        "process_mode",
        existing_type=sa.String(length=20),
        server_default="full",
        existing_nullable=False,
    )
