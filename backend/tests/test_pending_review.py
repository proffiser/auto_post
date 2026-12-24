"""Принятый файл — ещё не вышедший ролик.

Разбор 21.09.2026. `Juliana.Kate3` получил отметку «опубликовано» на ролик,
которого не было ни в ленте, ни на профиле. В журнале всё выглядело успехом::

    19:08:14  нажата публикация
    19:09:03  публикаций в студии 0 → 1
    19:09:13  опубликовано: без ссылки

Успех у TikTok подтверждается косвенно — приростом числа строк в студии.
Сделано это намеренно: форма после «Опубликовать» не показывает ни маркера, ни
смены адреса, и 08.09.2026 из-за этого случился ложный таймаут и вторая
публикация того же ролика.

Но прирост строки доказывает лишь, что файл долетел. В студию попадает и то,
что лежит на проверке: в тот вечер строка была, приватность «Все», а публичной
страницы не было — и ссылки поэтому тоже.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, Notification, Platform, Post, PostStatus, PublishVia, VmosTask
from app.services import posting
from app.services.publisher import PublishResult
from tests.test_posting import prepare, publisher_returning
from tests.test_posts import make_account


def публикатор(результат: PublishResult):
    async def выложить(creds, path, caption):
        return результат, {"cookies": [{"name": "sessionid", "value": "живая"}]}

    return выложить


async def _пост(post_id: int) -> Post:
    async with SessionMaker() as session:
        return await session.get(Post, post_id)


async def _уведомления() -> list[Notification]:
    async with SessionMaker() as session:
        return list(await session.scalars(select(Notification)))


# ── Момент публикации ───────────────────────────────────────────────────────


async def test_unconfirmed_upload_is_not_called_published(auth_client, monkeypatch):
    """Без публичной страницы публикация не объявляется вышедшей."""
    _, _, post_id = await prepare(
        auth_client, monkeypatch,
        публикатор(PublishResult(post_url=None, ждёт_проверки=True)),
    )

    await posting.publish_post(int(post_id))

    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.pending_review
    assert пост.post_url in (None, "")
    assert пост.actual_time is not None, "время отправки всё равно фиксируем"
    сообщения = await _уведомления()
    assert not any("вышла" in i.title for i in сообщения), (
        "нельзя сообщать о выходе ролика, которого не видно"
    )
    assert any("ждём площадку" in i.title.lower() for i in сообщения)


async def test_missing_url_cannot_be_published_even_without_review_flag(auth_client, monkeypatch):
    """Пустую ссылку не считаем выходом, даже если публикатор ошибся с флагом."""
    _, _, post_id = await prepare(
        auth_client, monkeypatch, публикатор(PublishResult(post_url=None))
    )

    await posting.publish_post(int(post_id))

    assert (await _пост(int(post_id))).status is PostStatus.pending_review


async def test_confirmed_upload_is_published_as_before(auth_client, monkeypatch):
    """А подтверждённая ссылкой публикация по-прежнему «опубликовано»."""
    _, _, post_id = await prepare(auth_client, monkeypatch, publisher_returning())

    await posting.publish_post(int(post_id))

    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.published
    assert пост.post_url
    assert any("вышла" in i.title for i in await _уведомления())


# ── Добивание ───────────────────────────────────────────────────────────────


async def _ждущая(auth_client, monkeypatch, *, отправлено_часов_назад: float) -> int:
    _, account_id, post_id = await prepare(
        auth_client, monkeypatch,
        публикатор(PublishResult(post_url=None, ждёт_проверки=True)),
    )
    await posting.publish_post(int(post_id))
    async with SessionMaker() as session:
        пост = await session.get(Post, int(post_id))
        пост.actual_time = datetime.now(UTC) - timedelta(hours=отправлено_часов_назад)
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        пост.platform = Platform.tiktok
        await session.commit()
    return int(post_id)


async def test_vmos_unknown_outcome_stays_pending_after_one_day(auth_client, monkeypatch):
    post_id = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=30)
    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        account = await session.get(Account, post.account_id)
        post.external_ref = "vmos:123"
        account.publish_via = PublishVia.vmos
        await session.commit()

    await posting.confirm_pending_posts()
    assert (await _пост(post_id)).status is PostStatus.pending_review


async def test_vmos_candidate_is_reconciled_only_with_matching_public_caption(auth_client, monkeypatch):
    post_id = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=1)
    now = datetime.now(UTC)
    # The mobile reviewer also validates the timestamp encoded in TikTok IDs.
    video_id = str(int((now - timedelta(minutes=1)).timestamp()) << 32)
    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        account = await session.get(Account, post.account_id)
        account.publish_via = PublishVia.vmos
        post.external_ref = "vmos:123"
        account_login, caption = account.login, post.caption
        session.add(VmosTask(
            id=123, account_id=account.id, post_id=post_id, pad_code="PAD-1",
            operation="publish_direct", status="uncertain",
            result_json={"candidate_url": f"https://www.tiktok.com/@{account_login}/video/{video_id}"},
            created_at=now - timedelta(minutes=3), finished_at=now,
        ))
        await session.commit()

    url = f"https://www.tiktok.com/@{account_login}/video/{video_id}"
    monkeypatch.setattr(posting, "public_video_detail",
                        lambda *_: (url, "another video's caption", now - timedelta(minutes=1)))
    await posting.confirm_pending_posts()
    assert (await _пост(post_id)).status is PostStatus.pending_review

    monkeypatch.setattr(posting, "public_video_detail",
                        lambda *_: (url, caption, now - timedelta(minutes=1)))
    await posting.confirm_pending_posts()
    assert (await _пост(post_id)).status is PostStatus.published
    async with SessionMaker() as session:
        task = await session.get(VmosTask, 123)
        assert task.status == "success"
        assert task.result_json["post_url"] == url


async def test_pending_post_becomes_published_when_the_link_appears(auth_client, monkeypatch):
    """Площадка выпустила ролик — публикация становится вышедшей."""
    post_id = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=2)

    async def подтвердить(*a, **k):
        return "https://www.tiktok.com/@acc/video/777", True

    monkeypatch.setitem(posting.ПОДТВЕРЖДАЮЩИЕ, (PublishVia.browser, Platform.tiktok), подтвердить)

    await posting.confirm_pending_posts()

    пост = await _пост(post_id)
    assert пост.status is PostStatus.published
    assert пост.post_url == "https://www.tiktok.com/@acc/video/777"


async def test_pending_post_waits_while_the_platform_holds_it(auth_client, monkeypatch):
    """Всё ещё держат — ждём дальше, а не выдумываем итог."""
    post_id = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=2)

    async def подтвердить(*a, **k):
        return None, False

    monkeypatch.setitem(posting.ПОДТВЕРЖДАЮЩИЕ, (PublishVia.browser, Platform.tiktok), подтвердить)

    await posting.confirm_pending_posts()

    assert (await _пост(post_id)).status is PostStatus.pending_review


async def test_pending_post_gives_up_after_a_day(auth_client, monkeypatch):
    """Сутки прошли, ролика нет — отказ с причиной, а не вечное ожидание."""
    post_id = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=30)

    async def подтвердить(*a, **k):
        return None, False

    monkeypatch.setitem(posting.ПОДТВЕРЖДАЮЩИЕ, (PublishVia.browser, Platform.tiktok), подтвердить)

    await posting.confirm_pending_posts()

    пост = await _пост(post_id)
    assert пост.status is PostStatus.failed
    assert "сутки" in (пост.error_message or "").lower()
    assert "студии" in (пост.error_message or "").lower(), "человеку надо сказать, где смотреть"


async def test_unverifiable_instagram_post_expires_without_retry(auth_client, monkeypatch):
    """Без номера заявки не приписываем посту следующую ссылку из профиля."""
    _, _, post_id = await prepare(
        auth_client, monkeypatch,
        публикатор(PublishResult(post_url=None, ждёт_проверки=True)),
    )
    await posting.publish_post(int(post_id))

    async with SessionMaker() as session:
        пост = await session.get(Post, int(post_id))
        пост.actual_time = datetime.now(UTC) - timedelta(hours=30)
        await session.commit()

    async def пустая_сетка(*_):
        return []

    monkeypatch.setattr(posting, "recent_post_urls", пустая_сетка)
    await posting.confirm_pending_posts()

    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.failed
    assert пост.attempts == 1, "сомнительный выход нельзя повторять автоматически"
    assert "перед повтором" in (пост.error_message or "")


def test_instagram_code_time_matches_the_real_publication():
    """Время из короткого кода совпадает с зафиксированным выходом ролика."""
    identity = posting._instagram_identity(
        "https://www.instagram.com/test_account/reel/Dd2CWFhxxZf/"
    )
    assert identity is not None
    assert identity[1] == datetime(2026, 9, 28, 20, 24, 36, 764000, UTC)


async def test_instagram_pending_post_is_recovered_by_time(auth_client, monkeypatch):
    """Поздно появившуюся ссылку сопоставляем с отправкой, а не с верхом сетки."""
    _, _, post_id = await prepare(
        auth_client, monkeypatch,
        публикатор(PublishResult(post_url=None, ждёт_проверки=True)),
    )
    await posting.publish_post(int(post_id))
    async with SessionMaker() as session:
        пост = await session.get(Post, int(post_id))
        пост.actual_time = datetime(2026, 9, 28, 20, 26, 8, tzinfo=UTC)
        пост.external_ref = "Dd1tFDJx9t8"
        await session.commit()

    url = "https://www.instagram.com/test_account/reel/Dd2CWFhxxZf/"

    async def сетка(*_):
        return [
            "https://www.instagram.com/test_account/reel/Dd2rx84xHu8/",
            url,
            "https://www.instagram.com/test_account/reel/Dd1tFDJx9t8/",
        ]

    monkeypatch.setattr(posting, "recent_post_urls", сетка)
    await posting.confirm_pending_posts()

    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.published
    assert пост.post_url == url
    assert пост.attempts == 1


def test_instagram_ambiguous_time_is_not_assigned():
    sent = datetime(2026, 9, 28, 20, 26, 8, tzinfo=UTC)
    url = "https://www.instagram.com/reel/Dd2CWFhxxZf/"
    another = "https://www.instagram.com/reel/Dd2CWFhxxZg/"
    assert posting._instagram_candidate([url, another], set(), sent, None) is None


async def test_confirmation_survives_a_broken_browser(auth_client, monkeypatch):
    """Сорвалась проверка — публикация остаётся ждать, задача не падает."""
    post_id = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=2)

    async def падать(*a, **k):
        raise RuntimeError("net::ERR_TUNNEL_CONNECTION_FAILED")

    monkeypatch.setitem(posting.ПОДТВЕРЖДАЮЩИЕ, (PublishVia.browser, Platform.tiktok), падать)

    await posting.confirm_pending_posts()  # не должно бросить

    assert (await _пост(post_id)).status is PostStatus.pending_review


def test_deadline_is_a_day():
    assert posting.СРОК_ПОДТВЕРЖДЕНИЯ == timedelta(hours=24)


# ── Ссылка — единственное доказательство выхода ─────────────────────────────


def _публикатор_студии(ссылка: str | None, строка: str):
    """Публикатор TikTok с заданным итогом поиска ссылки и строкой студии."""
    from app.services.tiktok_publisher import TikTokPublisher

    p = TikTokPublisher.__new__(TikTokPublisher)
    p.account = type("Кто", (), {"login": "tt"})()
    p.log = __import__("loguru").logger
    p._paths = lambda *k: ["[data-tt='row']"]
    p._find_post_url = lambda: ссылка
    p._count_posts = lambda: 1
    p._reject_reason = lambda: None
    p._find = lambda *a, **k: None

    class Строка:
        @property
        def first(self):
            return self

        def is_visible(self, timeout=0):
            return строка != ""

        def inner_text(self, timeout=0):
            return строка

    p._page = type("Стр", (), {"locator": lambda self, sel: Строка()})()
    return p


def test_a_released_looking_row_cannot_fake_a_publication():
    """Строка «Все» не делает ролик вышедшим, если ссылки на него нет.

    22.09.2026: публикация 104 ушла в «опубликовано» без ссылки — строка в
    студии показывала приватность «Все», её приняли за выход. Ролика не было.
    Так же выглядела строка публикации 95 днём раньше: «Все», 0 просмотров,
    профиль пустой. «Все» — это настройка приватности, а не факт выпуска.
    """
    p = _публикатор_студии(None, "02:48 Нет описания 22 сент, 23:08 Все 0 0 0")

    итог = p._await_publication(0)

    assert итог.ждёт_проверки is True, "без ссылки выход объявлять нельзя"
    assert итог.post_url is None


def test_a_link_still_means_published():
    """А со ссылкой — по-прежнему «опубликовано», без всякого ожидания."""
    p = _публикатор_студии("https://www.tiktok.com/@tt/video/777", "02:48 Всё хорошо Все")

    итог = p._await_publication(0)

    assert итог.ждёт_проверки is False
    assert итог.post_url.endswith("/video/777")


def test_timeout_after_upload_never_retries():
    """Не дождались подтверждения — ждём, а не повторяем.

    24.09.2026 у `Juliana.Kate3` в студии осели по три копии одного ролика:
    список там обновляется медленнее нашего пятиминутного окна, прирост не
    успевал показаться, публикация объявлялась упавшей, задача шла на повтор —
    и загружала копию. Публикации 123 и 124 ушли на площадку по три раза, а у
    нас числились провалами.

    К моменту ожидания файл уже отдан и кнопка нажата. Дублировать контент
    хуже, чем подождать.
    """
    import app.services.tiktok_publisher as m

    # Счётчик не растёт — ровно то состояние, в котором рождались дубликаты.
    p = _публикатор_студии(None, "02:49 Нет описания Все 0 0 0")
    p._count_posts = lambda: 5

    # Время двигаем сами, большими шагами: ждать по-настоящему пять минут в
    # прогоне незачем. Шаг обязателен — иначе срок не наступит никогда и
    # ожидание закрутится навсегда.
    часы = iter(range(0, 10_000, 120))
    было_monotonic, было_sleep = m.time.monotonic, m.time.sleep
    try:
        m.time.monotonic = lambda: next(часы)
        m.time.sleep = lambda _: None
        итог = p._await_publication(5)
    finally:
        m.time.monotonic, m.time.sleep = было_monotonic, было_sleep

    assert итог.ждёт_проверки is True, "таймаут после загрузки не должен быть отказом"
    assert итог.post_url is None


def test_no_retryable_timeout_is_raised_after_upload():
    """В коде ожидания не осталось повторяемого отказа.

    Прежний `PublishError(timeout)` был повторяемым по таблице ТЗ 3.3 — именно
    он и множил копии.
    """
    import inspect

    from app.services.tiktok_publisher import TikTokPublisher

    код = inspect.getsource(TikTokPublisher._await_publication)
    исполняемый = "\n".join(
        s for s in код.splitlines() if not s.lstrip().startswith("#")
    )
    assert "ErrorKind.timeout" not in исполняемый, (
        "таймаут после отданного файла снова стал поводом для повтора"
    )


def test_the_success_marker_alone_does_not_prove_a_release():
    """Маркер в интерфейсе — не доказательство выхода.

    26.09.2026: публикация 147 ушла в «опубликовано» с пустой ссылкой. Я
    починил ветку со счётчиком и пропустил соседнюю в той же функции — ту, где
    форма показывает маркер успеха. Маркер говорит лишь «форма отработала»,
    а виден ли ролик людям, доказывает ссылка.
    """
    p = _публикатор_студии(None, "02:49 Нет описания Все 0 0 0")
    p._find = lambda *a, **k: object() if a[1:2] == ("success_marker",) else None

    итог = p._await_publication(0)

    assert итог.ждёт_проверки is True, "маркер без ссылки выходом не считается"
    assert итог.post_url is None


def test_the_success_marker_with_a_link_publishes():
    """А маркер вместе со ссылкой — по-прежнему «опубликовано»."""
    p = _публикатор_студии("https://www.tiktok.com/@tt/video/777", "02:49 Все")
    p._find = lambda *a, **k: object() if a[1:2] == ("success_marker",) else None

    итог = p._await_publication(0)

    assert итог.ждёт_проверки is False
    assert итог.post_url.endswith("/video/777")


def test_every_exit_of_the_wait_obeys_one_rule():
    """Каждый выход из ожидания: либо есть ссылка, либо ждём площадку.

    Проверяем всю функцию, а не отдельную ветку. Именно проверка одной ветки
    и подвела: соседняя осталась с прежним поведением, и публикация снова
    объявила выход без ссылки.
    """
    import ast
    import inspect
    import textwrap

    from app.services.tiktok_publisher import TikTokPublisher

    исходник = textwrap.dedent(inspect.getsource(TikTokPublisher._await_publication))
    узел = ast.parse(исходник).body[0]
    выходы = [
        ast.unparse(x)
        for x in ast.walk(узел)
        if isinstance(x, ast.Return) and "_published" in ast.unparse(x)
    ]

    assert выходы, "функция перестала возвращать результат публикации — тест устарел"
    for выход in выходы:
        безопасен = "ждёт_проверки" in выход or "None" not in выход
        assert безопасен, (
            f"выход объявляет публикацию вышедшей, не убедившись в ссылке: {выход}"
        )


# ── Приговор аккаунту сразу, а не через полдня ───────────────────────────────


async def test_невышедший_ролик_сразу_приводит_к_приговору(auth_client, monkeypatch):
    """Череда невышедших роликов — признак того, что площадка режет аккаунт.

    Судить об этом умеет проверка аккаунта, но плановый обход идёт раз в шесть
    часов, и всё это время аккаунт числится здоровым и получает очередь. Признак
    же появляется ровно здесь — в момент, когда подтверждение сдаётся.

    Браузер для приговора не нужен: он складывается из двух запросов к базе.
    Поэтому считаем на месте. Задача проверки поднимала бы браузер ради уже
    посчитанного и, как выяснилось, доживала бы до сноса таблиц в тестах.
    """
    from app.db.models import AccountStatus

    post_id = await _ждущая(auth_client, monkeypatch, отправлено_часов_назад=30)

    async def подтвердить(*a, **k):
        return None, False

    monkeypatch.setitem(posting.ПОДТВЕРЖДАЮЩИЕ, (PublishVia.browser, Platform.tiktok), подтвердить)

    # Два невышедших ролика уже за плечами: этот станет третьим и добьёт порог.
    async with SessionMaker() as session:
        пост = await session.get(Post, post_id)
        account = await session.get(Account, пост.account_id)
        account.status = AccountStatus.active
        for сдвиг in (3, 4):
            session.add(
                Post(
                    account_id=account.id,
                    video_id=пост.video_id,
                    caption="Не вышло",
                    platform=Platform.tiktok,
                    scheduled_time=пост.scheduled_time - timedelta(days=сдвиг),
                    actual_time=пост.actual_time - timedelta(days=сдвиг),
                    status=PostStatus.failed,
                    post_url=None,
                )
            )
        await session.commit()
        account_id = account.id

    await posting.confirm_pending_posts()

    async with SessionMaker() as session:
        account = await session.get(Account, account_id)

    assert account.status is AccountStatus.shadow_banned, (
        "аккаунт, не выпустивший ни одного ролика, продолжал получать очередь"
    )
    письма = await _уведомления()
    assert any("не выпустила" in п.body for п in письма), (
        "уведомление обязано назвать причину, а не говорить про охват"
    )
