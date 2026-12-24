"""Вторая ветка доставки: публикация через Postmypost.

Зачем она есть. Наш публикатор водит браузер по интерфейсу площадки и потому
упирается в вёрстку, сессии, прокси и капчи. Postmypost публикует официальным
API площадки — ничего этого там нет. Что из двух работает лучше, мы не знаем;
обе ветки работают одновременно именно затем, чтобы это выяснить на живых
аккаунтах, а не в рассуждении.

Отсюда устройство: способ доставки живёт на аккаунте, а не в настройках, и
выбирается таблицей — парой «способ + площадка». Тот же приём, что для площадок:
неизвестное сочетание останавливает задачу с внятной причиной вместо того,
чтобы уехать в чужой публикатор.
"""

from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from app.db.base import SessionMaker
from app.db.models import Account, Platform, Post, PostStatus, PublishVia, VmosTask
from app.services import posting
from app.services.publisher import ErrorKind, PublishError, PublishResult
from tests.test_posting import prepare, publisher_returning


async def _способ(account_id: str, способ: PublishVia, ref: str | None = "2286151") -> None:
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.publish_via = способ
        account.external_ref = ref
        await session.commit()


async def _пост(post_id: int) -> Post:
    async with SessionMaker() as session:
        return await session.get(Post, post_id)


async def test_phone_warmup_yields_to_due_publication_without_consuming_attempt(auth_client, monkeypatch):
    async def must_not_publish(*_args):
        raise AssertionError("Телефон занят прогревом")

    _, account_id, post_id = await prepare(auth_client, monkeypatch, must_not_publish)
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        account.publish_via = PublishVia.vmos
        account.vmos_pad_code = "PAD-WARMUP"
        session.add(VmosTask(id=-12345, account_id=account.id,
                             pad_code="PAD-WARMUP", operation="warmup_direct",
                             status="processing"))
        await session.commit()
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ,
                        (PublishVia.vmos, Platform.tiktok), must_not_publish)
    await posting.publish_post(int(post_id))
    post = await _пост(int(post_id))
    assert post.status is PostStatus.scheduled
    assert post.attempts == 0
    assert post.scheduled_time.replace(tzinfo=UTC) > datetime.now(UTC)


# ── Разбор по паре ──────────────────────────────────────────────────────────


def test_every_pair_has_a_publisher():
    """Каждая пара «способ + площадка» умеет публиковать."""
    ожидаем = {(с, п) for с in PublishVia for п in Platform}
    assert set(posting.ПУБЛИКАТОРЫ) == ожидаем, "пара осталась без публикатора"


async def test_api_account_goes_to_postmypost(auth_client, monkeypatch):
    """Аккаунт со способом `api` уходит в Postmypost, а не в браузер."""
    звали: list[str] = []

    async def через_браузер(creds, path, caption):
        звали.append("браузер")
        raise AssertionError("браузер трогать не должны были")

    async def через_api(creds, path, caption):
        звали.append("api")
        assert creds.external_ref == "2286151", "идентификатор должен доехать"
        return PublishResult(post_url="https://www.instagram.com/reel/PMP/"), {}

    _, account_id, post_id = await prepare(auth_client, monkeypatch, через_браузер)
    await _способ(account_id, PublishVia.api)
    monkeypatch.setitem(
        posting.ПУБЛИКАТОРЫ, (PublishVia.api, Platform.instagram), через_api
    )
    monkeypatch.setitem(
        posting.ПУБЛИКАТОРЫ, (PublishVia.browser, Platform.instagram), через_браузер
    )

    await posting.publish_post(int(post_id))

    assert звали == ["api"]
    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.published
    assert пост.post_url.endswith("/reel/PMP/")


async def test_browser_account_is_untouched(auth_client, monkeypatch):
    """Браузерная ветка работает ровно как раньше.

    Это условие сравнения: если бы новая ветка заодно меняла старую, сравнивать
    было бы нечего — обе оказались бы новыми.
    """
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher_returning())
    await _способ(account_id, PublishVia.browser, ref=None)

    await posting.publish_post(int(post_id))

    assert (await _пост(int(post_id))).status is PostStatus.published


async def test_unknown_pair_stops_the_task(auth_client, monkeypatch):
    """Неизвестное сочетание останавливает задачу, а не уезжает в чужой путь."""
    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher_returning())
    await _способ(account_id, PublishVia.api)
    monkeypatch.delitem(posting.ПУБЛИКАТОРЫ, (PublishVia.api, Platform.instagram))

    with pytest.raises(Exception):
        await posting.publish_post(int(post_id))

    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.failed
    assert "api" in (пост.error_message or "")


# ── Сам публикатор ──────────────────────────────────────────────────────────


def test_missing_reference_is_an_auth_error():
    """Без идентификатора в Postmypost публиковать нечем — и это видно сразу.

    У них аккаунт адресуется числовым id (`account_ids`), логин с ним не
    совпадает: у `narezushki` это было 2286151.
    """
    from app.services.pmp_publisher import publish_sync
    from app.services.publisher import Account as PA

    creds = PA(id="1", login="acc", password="x", external_ref=None)
    with pytest.raises(PublishError) as сбой:
        publish_sync(creds, Path(__file__), "подпись")

    assert сбой.value.kind is ErrorKind.auth
    assert "Postmypost" in сбой.value.message


@pytest.mark.parametrize(
    ("код", "текст", "ожидаем"),
    [
        (401, "Unauthorized", ErrorKind.auth),
        (403, "Forbidden", ErrorKind.auth),
        # Их формулировка ровно такая.
        (422, "Вы пытаетесь опубликовать пост в аккаунт, который сейчас не подключён", ErrorKind.auth),
        (429, "Too Many Requests", ErrorKind.timeout),
        (503, "Service Unavailable", ErrorKind.timeout),
        (422, "Файл не принят", ErrorKind.rejected),
        (0, "что-то странное", ErrorKind.unknown),
    ],
)
def test_their_errors_map_to_ours(код, текст, ожидаем):
    """Отказ их API переводится в нашу классификацию из ТЗ 3.3.

    Без перевода `posting` не знал бы, что повторять, что считать терминальным
    и за что снимать аккаунт с линии.
    """
    from app.services.pmp_publisher import _вид_ошибки
    from app.services.postmypost import PostmypostError

    assert _вид_ошибки(PostmypostError(текст, код)) is ожидаем


def test_their_time_format_is_strict():
    """`post_at` — ISO 8601 с `T` и зоной: пробел они отклоняют."""
    from app.services.postmypost import Клиент

    момент = Клиент.момент(datetime(2026, 9, 22, 12, 0, tzinfo=UTC))
    assert момент == "2026-09-22T12:00:00Z"
    assert " " not in момент, "пробел вместо T они не принимают"


def test_publication_numbers_are_theirs():
    """Числа статусов и типов — их, не наши: подкрутить нельзя, можно ошибиться."""
    from app.services import postmypost as pmp

    assert pmp.ЗАПЛАНИРОВАНА == 5
    assert pmp.ПУБЛИКУЕТСЯ == 2
    assert pmp.ОПУБЛИКОВАНА == 1
    assert pmp.ОШИБКА == 3
    assert pmp.РОЛИК == 4


# ── Метрики: один прибор на обе ветки ───────────────────────────────────────


async def test_connected_account_is_measured_by_postmypost(auth_client, monkeypatch):
    """Есть `external_ref` — метрики берём из их аналитики, а не из браузера.

    Это общий прибор для обеих веток сравнения. Своё чтение даёт только
    просмотры и лайки, и только у Instagram; у них есть ещё охват и
    вовлечённость, и есть TikTok, которого у нас нет вовсе.
    """
    from app.services import stats

    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher_returning())
    await posting.publish_post(int(post_id))
    await _способ(account_id, PublishVia.browser, ref="2286151")
    адрес = (await _пост(int(post_id))).post_url

    через_браузер: list[str] = []

    async def браузером(creds, urls):
        через_браузер.append("браузер")
        raise AssertionError("браузер трогать не должны были")

    monkeypatch.setattr(stats, "collect_stats", браузером)
    monkeypatch.setattr(
        stats.pmp, "в_потоке",
        lambda ф, *д: _аналитика(адрес),
    )

    await stats.collect_account_stats(account_id)

    assert через_браузер == []
    пост = await _пост(int(post_id))
    assert пост.stats_json["views"] == 174
    assert пост.stats_json["reach"] == 132, "охват — то, чего из браузера не видно"
    assert пост.stats_json["engagement_rate"] > 0


async def _аналитика(адрес: str) -> list[dict]:
    """Ответ их аналитики — как он приходил на живом аккаунте 17.09.2026."""
    return [
        {
            "external_url": адрес,
            "created_at": "2026-09-17T04:23:30+03:00",
            "analytics": {
                "views": 174,
                "likes": 5,
                "comments": 0,
                "shares": 0,
                "reach": 132,
                "engagement_rate_reach": 3.787878787878788,
            },
        }
    ]


async def test_account_without_reference_still_uses_the_browser(auth_client, monkeypatch):
    """Нет `external_ref` — читаем по-старому, из браузера."""
    from app.services import stats

    _, account_id, post_id = await prepare(auth_client, monkeypatch, publisher_returning())
    await posting.publish_post(int(post_id))
    await _способ(account_id, PublishVia.browser, ref=None)

    звали: list[str] = []

    async def браузером(creds, urls):
        звали.append("браузер")
        return {}, {"cookies": [{"name": "sessionid", "value": "живая"}]}

    monkeypatch.setattr(stats, "collect_stats", браузером)

    await stats.collect_account_stats(account_id)

    assert звали == ["браузер"]


# ── Прогрев и ветка доставки ────────────────────────────────────────────────


async def test_api_account_is_not_held_by_warmup(auth_client, monkeypatch):
    """Аккаунт ветки `api` не ждёт заходов прогрева.

    Прогрев ходит по сохранённой сессии в нашем браузере, а у такого аккаунта
    её нет и не будет: он живёт в кабинете Postmypost, и публикует тоже он.
    Держать его публикации в ожидании заходов, которых не случится, — та же
    беда, что была у TikTok до того, как ему написали прогрев: аккаунт трое
    суток числился бы прогревающимся, ничего не делая.
    """
    from app.core.config import settings
    from app.db.models import AccountStatus
    from app.services import warmup_activity as wa
    from tests.test_posts import make_account

    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    account_id = await make_account(auth_client, "api_warm")
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        account.status = AccountStatus.warming_up
        account.publish_via = PublishVia.api
        account.external_ref = "2299054"
        await session.commit()

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert await wa.готов_публиковать(session, account) is True
        assert await wa.пора_греть(session, account) is False, (
            "браузер ради аккаунта без сессии запускать не с чем"
        )
        assert wa.греем_аккаунт(account) is False


async def test_browser_account_is_still_warmed(auth_client, monkeypatch):
    """Браузерный аккаунт прогревается, но публикации его не ждут."""
    from app.core.config import settings
    from app.db.models import AccountStatus
    from app.services import warmup_activity as wa
    from tests.test_posts import make_account

    monkeypatch.setattr(settings, "warmup_sessions_before_post", 2)
    account_id = await make_account(auth_client, "browser_warm")
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        account.status = AccountStatus.warming_up
        account.publish_via = PublishVia.browser
        await session.commit()

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        assert wa.греем_аккаунт(account) is True
        assert await wa.готов_публиковать(session, account) is True


# ── Заготовка вместо адреса ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("адрес", "годен"),
    [
        # Ровно то, что приехало 24.09.2026 по трём публикациям `darwin.w`.
        ("https://www.tiktok.com/@/video/v_pub_url~v2-1.7688998170163939349", False),
        ("https://www.tiktok.com/@/video/123", False),
        ("", False),
        (None, False),
        ("   ", False),
        ("https://www.tiktok.com/@darwin.w/video/7688998170163939349", True),
        ("https://www.instagram.com/acc/reel/ABC/", True),
    ],
)
def test_placeholder_is_not_a_link(адрес, годен):
    """Их заготовка адресом не считается.

    24.09.2026 три вышедших публикации получили `post_url` вида
    `https://www.tiktok.com/@/video/v_pub_url~v2-…`: пустое имя после
    «собачки» и служебная метка вместо номера. По такому адресу ролик не
    откроется, и метрики по нему не сойдутся — они сопоставляются как раз по
    адресу.

    Собрать настоящий адрес из этой строки самим нельзя: проверить догадку
    нечем, TikTok отдаёт одну и ту же оболочку SPA и на живой ролик, и на
    несуществующий.
    """
    from app.services.postmypost import настоящая_ссылка

    assert (настоящая_ссылка(адрес) is not None) is годен


def test_publication_with_a_placeholder_waits_for_the_platform():
    """Публикация с заготовкой вместо адреса уходит ждать, а не в «вышло»."""
    from app.services.pmp_publisher import _ссылка

    состояние = {
        "publication_status": 1,
        "posts": [
            {
                "account_id": 2299054,
                "url": "https://www.tiktok.com/@/video/v_pub_url~v2-1.7688998170163939349",
                "post_status": 1,
            }
        ],
    }
    assert _ссылка(состояние) is None, "заготовку принимать за адрес нельзя"

    состояние["posts"][0]["url"] = "https://www.tiktok.com/@darwin.w/video/7688998170163939349"
    assert _ссылка(состояние).endswith("/video/7688998170163939349")


# ── Номер публикации у доставщика ───────────────────────────────────────────


def test_video_id_is_told_from_their_placeholder():
    """Номер ролика берём только настоящий.

    Их поле проходит три состояния: заготовка `@/video/v_pub_url~v2-1.<число>`,
    потом `@/video/<номер>` без имени автора, потом полный адрес. Число внутри
    заготовки — **не** номер ролика: 24.09.2026 проверено через oEmbed, по
    собранному из него адресу ролика не существует.
    """
    from app.services.postmypost import номер_ролика, настоящая_ссылка

    заготовка = "https://www.tiktok.com/@/video/v_pub_url~v2-1.7689117814461024277"
    без_имени = "https://www.tiktok.com/@/video/7689166547629214996"
    полный = "https://www.tiktok.com/@darwin.w1w/video/7689166547629214996"

    assert номер_ролика(заготовка) is None, "число из заготовки за номер не берём"
    assert номер_ролика(без_имени) == "7689166547629214996"
    assert номер_ролика(полный) == "7689166547629214996"

    # Два разных вопроса: «годится как адрес» и «есть ли настоящий номер».
    assert настоящая_ссылка(без_имени) is None, "пустое имя автора — не адрес"
    assert настоящая_ссылка(полный) is not None


async def test_publisher_remembers_their_publication_id(auth_client, monkeypatch):
    """Номер публикации у доставщика доезжает до базы.

    Раньше мы его получали и выбрасывали, и подтверждение было вынуждено искать
    ссылку в их аналитике — а та отстаёт примерно на сутки: 24.09.2026 четыре
    публикации провисели без ссылок от двух до тринадцати часов.
    """
    async def через_api(creds, path, caption):
        return PublishResult(post_url=None, ждёт_проверки=True, внешний_id="32364372"), {}

    _, account_id, post_id = await prepare(auth_client, monkeypatch, публикатор_заглушка())
    await _способ(account_id, PublishVia.api)
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.api, Platform.instagram), через_api)

    await posting.publish_post(int(post_id))

    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.pending_review
    assert пост.external_ref == "32364372", "номер публикации не сохранился"


def публикатор_заглушка():
    async def выложить(creds, path, caption):
        return PublishResult(post_url="https://example.com/x"), {}

    return выложить


async def test_confirmation_asks_the_publication_by_id(auth_client, monkeypatch):
    """Подтверждение спрашивает публикацию по номеру, а не ищет в аналитике."""
    спросили: list[str | None] = []

    async def подтвердить(creds, номер=None):
        спросили.append(номер)
        return "https://www.tiktok.com/@darwin.w1w/video/7689166547629214996", True

    async def через_api(creds, path, caption):
        return PublishResult(post_url=None, ждёт_проверки=True, внешний_id="32364372"), {}

    _, account_id, post_id = await prepare(auth_client, monkeypatch, публикатор_заглушка())
    await _способ(account_id, PublishVia.api)
    monkeypatch.setitem(posting.ПУБЛИКАТОРЫ, (PublishVia.api, Platform.instagram), через_api)
    monkeypatch.setitem(
        posting.ПОДТВЕРЖДАЮЩИЕ, (PublishVia.api, Platform.instagram), подтвердить
    )
    await posting.publish_post(int(post_id))

    await posting.confirm_pending_posts()

    assert спросили == ["32364372"], f"номер публикации не передали: {спросили}"
    пост = await _пост(int(post_id))
    assert пост.status is PostStatus.published
    assert пост.post_url.endswith("/video/7689166547629214996")
