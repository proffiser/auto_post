"""Просмотры роликов берутся с сетки профиля (ТЗ 4.3).

На странице самого ролика Instagram счётчик просмотров не показывает — там
только иконки лайка и комментария. Раньше метрики искались именно там и
всегда возвращались пустыми: в базе у опубликованных роликов стояли нули,
хотя просмотры были.

Проверено на живой вёрстке 02.09.2026: число живёт на сетке `/логин/reels/`,
плитка — ссылка на рилс с иконкой «Значок числа просмотров» внутри.
"""

import pytest

from app.services.publisher import SocialMediaPublisher, collect_stats
# Фикстуры и помощники живут рядом, в тестах публикатора.
from tests.test_publisher import (  # noqa: F401 — это фикстуры pytest
    account,
    fake,
    in_browser,
    login_and_state,
    video_file,
)
from app.core.config import settings

pytest.importorskip("playwright.sync_api", reason="Playwright не установлен")

ССЫЛКА = "/reel/FAKE123/"


async def аккаунт_с_сессией():
    """Аккаунт с живой сессией — так он и выглядит в работе.

    Сбор метрик входит не паролем, а по сохранённой сессии (`resume_session`):
    метрики — это чтение, ради него открывать форму входа незачем, а страница
    входа с датацентрового адреса отвечает 429. Значит сессия должна быть у
    аккаунта заранее.

    Именно в `session_data`, а не «войти и оставить профиль»: `sessionid` —
    сеансовая кука, профиль браузера её не переживает. В работе она и живёт в
    базе, оттуда её и подкладывает `_launch`.
    """
    состояние = await in_browser(login_and_state, account())
    return account(session_data=состояние)


def читать_просмотры(acc):
    with SocialMediaPublisher(acc) as publisher:
        publisher.login()
        return publisher.read_reel_views()


@pytest.mark.parametrize(
    "ссылка, ожидание",
    [
        ("https://www.instagram.com/acc/reel/ABC123/", "ABC123"),
        ("https://www.instagram.com/acc/reel/ABC123", "ABC123"),
        ("/acc/reel/ABC123/", "ABC123"),
        ("https://www.instagram.com/p/XYZ/", None),
        ("совсем не ссылка", None),
    ],
)
def test_reel_code_is_extracted(ссылка, ожидание):
    """Код ролика — то, по чему сходятся сетка и запись публикации."""
    assert SocialMediaPublisher._reel_code(ссылка) == ожидание


async def test_views_are_read_from_grid(fake, video_file):
    """Число с плитки попадает в метрики."""
    fake.serve_reels_grid = True
    fake.reel_views = "29"

    просмотры = await in_browser(читать_просмотры, account())

    assert просмотры.get("FAKE123") == 29
    # На сетке несколько роликов — читаем все за один заход.
    assert просмотры.get("OLD999") == 1234


async def test_shortened_numbers_are_parsed(fake, video_file):
    """«12,3K» — это 12 300, а не 12."""
    fake.serve_reels_grid = True
    fake.reel_views = "12,3K"

    просмотры = await in_browser(читать_просмотры, account())

    assert просмотры.get("FAKE123") == 12_300


async def test_collect_stats_uses_grid_views(fake, video_file):
    """Сбор метрик подставляет просмотры с сетки.

    Именно этого не хватало: `read_post_stats` на странице ролика возвращал
    None, и в базу уходили нули.
    """
    fake.serve_reels_grid = True
    fake.reel_views = "29"
    адрес = f"{settings.instagram_base_url}/history_world{ССЫЛКА}"
    acc = await аккаунт_с_сессией()

    собрано, _ = await collect_stats(acc, [адрес])

    assert собрано[адрес]["views"] == 29


async def test_grid_failure_does_not_break_collection(fake, video_file, monkeypatch):
    """Сетка не открылась — остальные метрики всё равно собираются."""
    from app.services import publisher as модуль

    monkeypatch.setattr(модуль.SocialMediaPublisher, "read_reel_views", lambda self: {})
    адрес = f"{settings.instagram_base_url}/history_world{ССЫЛКА}"
    acc = await аккаунт_с_сессией()

    собрано, _ = await collect_stats(acc, [адрес])

    # Запись есть, просмотры не проставлены — затирать нулями нельзя.
    assert адрес in собрано
    assert собрано[адрес].get("views") is None
