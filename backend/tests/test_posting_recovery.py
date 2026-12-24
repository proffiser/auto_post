"""Возврат в очередь публикаций, оборванных перезапуском (ТЗ 1.2).

Статус `publishing` снимается только по итогу попытки. Если процесс умер
посреди неё, публикация зависает: сканер берёт лишь `scheduled`. Проверяем,
что стартовая уборка это чинит и не задевает остальные.
"""

import pathlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Post, PostStatus
from app.services import posting
from tests.test_posting import schedule
from tests.test_posts import make_account, make_ready_project


@pytest.fixture(autouse=True)
def posting_enabled(monkeypatch):
    monkeypatch.setattr(settings, "posting_enabled", True)


async def make_post(client, status: PostStatus, attempts: int = 0) -> int:
    project_id = await make_ready_project(client)
    account_id = await make_account(client, f"acc_{status.value}")
    post_id = int(await schedule(client, project_id, account_id))

    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        post.status = status
        post.attempts = attempts
        await session.commit()
    return post_id


async def status_of(post_id: int) -> PostStatus:
    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        return post.status


async def test_stuck_post_returns_to_queue(auth_client):
    """Оборванная попытка снова становится запланированной."""
    post_id = await make_post(auth_client, PostStatus.publishing, attempts=2)

    await posting.recover_stuck_posts()

    async with SessionMaker() as session:
        post = await session.get(Post, post_id)

    assert post.status is PostStatus.scheduled
    # Счётчик попыток сохраняется: попытка действительно была, и крутиться по
    # кругу вечно публикация не должна.
    assert post.attempts == 2


@pytest.mark.parametrize(
    "status", [PostStatus.published, PostStatus.failed, PostStatus.cancelled, PostStatus.scheduled]
)
async def test_other_statuses_untouched(auth_client, status):
    """Все прочие состояния уборка не трогает."""
    post_id = await make_post(auth_client, status)

    await posting.recover_stuck_posts()

    assert await status_of(post_id) is status


async def test_recovered_post_is_picked_up_by_scanner(auth_client, monkeypatch):
    """После уборки публикация доходит до сканера — ради этого всё и затевалось."""
    taken: list[int] = []

    async def fake_enqueue(name, **kwargs):
        taken.append(kwargs["post_id"])

    post_id = await make_post(auth_client, PostStatus.publishing)
    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        post.scheduled_time = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()

    await posting.scan_due_posts()
    assert taken == [], "зависшая публикация не должна подбираться до уборки"

    monkeypatch.setattr(posting, "enqueue", fake_enqueue)
    await posting.recover_stuck_posts()
    await posting.scan_due_posts()

    assert taken == [post_id]


def test_both_entrypoints_recover_on_start():
    """Уборку зовут оба входа: и `app` с ROLE=all, и отдельный `poster`.

    Их стартовые последовательности живут в разных файлах и уже расходились —
    из-за этого зависшая публикация пережила перезапуск на бою.
    """
    root = pathlib.Path(__file__).resolve().parents[1]
    for entrypoint in ("main.py", "worker.py"):
        path = root / "app" / entrypoint if entrypoint == "main.py" else root / entrypoint
        source = path.read_text(encoding="utf-8")
        assert "recover_stuck_posts()" in source, f"{entrypoint} не убирает зависшие публикации"


async def test_nothing_to_recover_is_quiet(auth_client):
    """Без зависших публикаций вызов ничего не меняет и не падает."""
    await posting.recover_stuck_posts()

    async with SessionMaker() as session:
        remaining = await session.scalars(
            select(Post).where(Post.status == PostStatus.publishing)
        )
        assert remaining.all() == []
