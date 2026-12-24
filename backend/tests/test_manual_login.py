"""Ручной вход: заявка, сеанс и проброс VNC.

Зачем это вообще есть. Автоматический вход возможен не всегда: страница
`/accounts/login/` с датацентрового адреса отвечает 429, сохранённая сессия
однажды перестаёт приниматься. 12.09.2026 на этом встали 17 публикаций
подряд. Дальше нужен человек — он входит сам в браузере, который поднят на
сервере и показан ему через VNC.

Браузер здесь не запускается: в тестах нет ни Xvfb, ни площадки. Проверяется
всё вокруг него — состояния заявки, кто имеет право подключиться к экрану и
что происходит с аккаунтом после успешного входа.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, ManualLogin, ManualLoginStatus
from app.services import manual_login
from tests.test_posts import make_account


async def _заявка(account_id: str) -> ManualLogin | None:
    async with SessionMaker() as session:
        return await manual_login.текущая(session, UUID(account_id))


async def _статус(account_id: str, статус: AccountStatus) -> None:
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.status = статус
        await session.commit()


# ── Заявка ──────────────────────────────────────────────────────────────────


async def test_request_creates_a_pending_session(auth_client):
    """Кнопка заводит заявку; браузер поднимет воркер."""
    account_id = await make_account(auth_client, "manual_one")

    ответ = await auth_client.post(f"/accounts/{account_id}/manual-login")

    assert ответ.status_code == 200, ответ.text
    тело = ответ.json()
    assert тело["status"] == ManualLoginStatus.requested.value
    # Пароль и порт появляются только когда сеанс поднят.
    assert тело["vncPassword"] is None
    assert тело["expiresAt"]


async def test_second_request_replaces_the_first(auth_client):
    """Две заявки на один аккаунт — это два браузера с одним профилем.

    Профиль на параллельную запись не рассчитан, поэтому прежняя закрывается.
    """
    account_id = await make_account(auth_client, "manual_twice")
    первая = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()
    вторая = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()

    assert вторая["id"] != первая["id"]
    async with SessionMaker() as session:
        старая = await session.get(ManualLogin, первая["id"])
        assert старая.status is ManualLoginStatus.expired


async def test_status_reports_none_when_idle(auth_client):
    """Ничего не запрошено — так и говорим, а не выдумываем сеанс."""
    account_id = await make_account(auth_client, "manual_idle")

    тело = (await auth_client.get(f"/accounts/{account_id}/manual-login")).json()

    assert тело["status"] == "none"


async def test_cancel_closes_the_session(auth_client):
    """Человек передумал — сеанс закрывается сразу, не дожидаясь срока."""
    account_id = await make_account(auth_client, "manual_cancel")
    await auth_client.post(f"/accounts/{account_id}/manual-login")

    ответ = await auth_client.delete(f"/accounts/{account_id}/manual-login")

    assert ответ.status_code == 204
    assert await _заявка(account_id) is None


async def test_foreign_account_is_hidden(auth_client, client):
    """К чужому аккаунту ручной вход не запросить."""
    account_id = await make_account(auth_client, "manual_mine")
    await client.post(
        "/auth/register",
        json={"name": "Чужой", "email": "stranger@example.com", "password": "secret123"},
    )

    ответ = await client.post(f"/accounts/{account_id}/manual-login")

    assert ответ.status_code == 404


# ── Срок ────────────────────────────────────────────────────────────────────


async def test_expired_request_is_closed_by_the_scan(auth_client):
    """Человек не пришёл — заявка закрывается и не занимает место следующей."""
    account_id = await make_account(auth_client, "manual_expire")
    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()
    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, тело["id"])
        заявка.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()

    await manual_login.scan_requests()

    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, тело["id"])
    assert заявка.status is ManualLoginStatus.expired
    assert заявка.vnc_password is None, "пароль должен стираться вместе с сеансом"


async def test_scan_does_nothing_without_requests(auth_client):
    """Пустая очередь — пустой проход, без побочных эффектов."""
    assert await manual_login.scan_requests() == 0


async def test_scan_survives_a_broken_session(auth_client, monkeypatch):
    """Сорвавшийся сеанс не роняет джобу планировщика."""
    account_id = await make_account(auth_client, "manual_broken")
    await auth_client.post(f"/accounts/{account_id}/manual-login")

    async def падать(login_id):
        raise RuntimeError("Xvfb не запустился")

    monkeypatch.setattr(manual_login, "провести", падать)

    assert await manual_login.scan_requests() == 0  # не бросило наружу


# ── Итог сеанса ─────────────────────────────────────────────────────────────


async def test_successful_login_saves_session_and_unpauses(auth_client, monkeypatch):
    """Вход удался — сессия в базе, аккаунт снят с паузы.

    Снимать паузу обязательно: её ставит наш же предохранитель при мёртвой
    сессии, и без снятия человек вошёл бы, а публикации всё равно стояли.
    """
    account_id = await make_account(auth_client, "manual_ok")
    await _статус(account_id, AccountStatus.paused)
    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()

    monkeypatch.setattr(
        manual_login, "_сеанс_sync",
        lambda *a, **k: {"cookies": [{"name": "sessionid", "value": "x"}]},
    )

    await manual_login.провести(тело["id"])

    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, тело["id"])
        account = await session.get(Account, UUID(account_id))
    assert заявка.status is ManualLoginStatus.done
    assert заявка.vnc_password is None, "пароль не должен переживать сеанс"
    assert account.session_data == {"cookies": [{"name": "sessionid", "value": "x"}]}
    assert account.status is AccountStatus.active


async def test_unfinished_login_is_marked_expired(auth_client, monkeypatch):
    """Не вошёл за отведённое время — заявка закрыта, сессия не тронута."""
    account_id = await make_account(auth_client, "manual_timeout")
    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()

    monkeypatch.setattr(manual_login, "_сеанс_sync", lambda *a, **k: None)

    await manual_login.провести(тело["id"])

    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, тело["id"])
        account = await session.get(Account, UUID(account_id))
    assert заявка.status is ManualLoginStatus.expired
    assert account.session_data in (None, {})


async def test_broken_session_is_reported_with_reason(auth_client, monkeypatch):
    """Сеанс не поднялся — причина видна человеку, а не теряется в логах."""
    account_id = await make_account(auth_client, "manual_fail")
    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()

    # Звёздочки намеренно: сигнатура сеанса росла дважды, и жёсткие
    # позиционные заглушки каждый раз ломали тесты на ровном месте.
    def падать(*a, **k):
        raise manual_login.ManualLoginError("На сервере нет Xvfb")

    monkeypatch.setattr(manual_login, "_сеанс_sync", падать)

    await manual_login.провести(тело["id"])

    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, тело["id"])
    assert заявка.status is ManualLoginStatus.failed
    assert "Xvfb" in (заявка.message or "")


# ── Доступ к экрану ─────────────────────────────────────────────────────────


async def test_stream_needs_authentication(client, auth_client):
    """К чужому экрану не подключиться без входа в AutoPost."""
    account_id = await make_account(auth_client, "manual_stream")
    await auth_client.post(f"/accounts/{account_id}/manual-login")
    client.cookies.clear()

    from starlette.testclient import TestClient

    from app.main import app

    with TestClient(app) as сырой, pytest.raises(Exception):
        with сырой.websocket_connect(f"/api/accounts/{account_id}/manual-login/stream"):
            pass


async def test_stream_refuses_when_session_is_not_ready(auth_client):
    """Пока сеанс не поднят, подключаться некуда — и мы это говорим."""
    account_id = await make_account(auth_client, "manual_notready")
    await auth_client.post(f"/accounts/{account_id}/manual-login")

    async with SessionMaker() as session:
        заявка = await manual_login.текущая(session, UUID(account_id))
        assert заявка.status is ManualLoginStatus.requested
        assert заявка.vnc_port is None


# ── Подстановка учётных данных ──────────────────────────────────────────────


def test_prefill_fills_only_empty_fields():
    """Подстановка не затирает то, что человек начал набирать сам.

    Набирать длинный пароль в окне VNC мучительно, поэтому подставляем его
    сами — но если человек уже что-то ввёл, его ввод главнее.
    """
    from app.services.publisher import SocialMediaPublisher

    class Поле:
        def __init__(self, было: str = "") -> None:
            self.значение = было
            self.заполняли = False

        def input_value(self) -> str:
            return self.значение

        def fill(self, текст: str) -> None:
            self.значение = текст
            self.заполняли = True

    логин, пароль = Поле(), Поле("уже набрано")
    publisher = SocialMediaPublisher.__new__(SocialMediaPublisher)
    publisher.account = type("Кто", (), {"login": "acc", "password": "s3cret", "totp_secret": None})()
    publisher.log = __import__("loguru").logger
    publisher._login_form = lambda **k: (логин, пароль)
    publisher._find = lambda *a, **k: None

    assert publisher.подставить_учётные_данные() is True
    assert логин.значение == "acc", "пустое поле должно заполниться"
    assert пароль.значение == "уже набрано", "чужой ввод затирать нельзя"


def test_prefill_is_silent_without_a_form():
    """Формы нет — это норма, а не ошибка: человек ещё не дошёл до входа."""
    from app.services.publisher import SocialMediaPublisher

    publisher = SocialMediaPublisher.__new__(SocialMediaPublisher)
    publisher.account = type("Кто", (), {"login": "acc", "password": "x", "totp_secret": None})()
    publisher.log = __import__("loguru").logger
    publisher._login_form = lambda **k: (None, None)

    assert publisher.подставить_учётные_данные() is False


def test_prefill_does_not_submit():
    """Кнопку «Войти» жмёт человек: ради подтверждения всё и затевалось."""
    import inspect

    from app.services.publisher import SocialMediaPublisher

    исходник = inspect.getsource(SocialMediaPublisher.подставить_учётные_данные)
    assert "_click(" not in исходник, "подстановка не должна нажимать кнопки"
    assert "press(" not in исходник, "и не должна отправлять форму клавишей"


# ── Площадка аккаунта ───────────────────────────────────────────────────────


def test_publisher_is_chosen_by_platform():
    """У TikTok-аккаунта открывается TikTok, а не Instagram.

    14.09.2026 было наоборот: `manual_login` создавал базовый публикатор, у
    которого площадка инстаграмная по умолчанию, и владелец TikTok-аккаунта
    видел чужой сайт.
    """
    from app.db.models import Platform
    from app.services.publisher import SocialMediaPublisher
    from app.services.tiktok_publisher import TikTokPublisher

    assert manual_login.ПУБЛИКАТОРЫ[Platform.tiktok] is TikTokPublisher
    assert manual_login.ПУБЛИКАТОРЫ[Platform.instagram] is SocialMediaPublisher


def test_tiktok_opens_its_own_login_page():
    """Адрес входа берётся из селекторов площадки, а не из настроек Instagram."""
    import inspect

    from app.services.publisher import load_selectors
    from app.services.tiktok_publisher import TikTokPublisher

    исходник = inspect.getsource(TikTokPublisher.открыть_вход)
    # Адрес обязан приходить из селекторов площадки или её base_url; жёсткой
    # ссылки на Instagram в коде быть не должно.
    код = [с for с in исходник.splitlines() if "goto" in с or "адрес =" in с]
    assert код, "метод должен куда-то переходить"
    assert any("selectors" in с or "base_url" in с for с in код)
    assert all("instagram" not in с.lower() for с in код)

    адреса = load_selectors("tiktok")["urls"]
    assert адреса["main"].startswith("https://www.tiktok.com")
    assert адреса["login"].startswith("https://www.tiktok.com")


def test_tiktok_prefills_only_empty_fields():
    """Логин и пароль подставляются, чужой ввод не затирается."""
    from loguru import logger

    from app.services.tiktok_publisher import TikTokPublisher

    class Поле:
        def __init__(self, было: str = "") -> None:
            self.значение = было

        def input_value(self) -> str:
            return self.значение

        def fill(self, текст: str) -> None:
            self.значение = текст

    логин, пароль = Поле(), Поле("уже набрано")
    publisher = TikTokPublisher.__new__(TikTokPublisher)
    publisher.log = logger
    publisher.account = type("Кто", (), {"login": "tt_acc", "password": "s3cret"})()
    publisher._find = lambda *k, **kw: логин if "username_input" in k else пароль

    assert publisher.подставить_учётные_данные() is True
    assert логин.значение == "tt_acc"
    assert пароль.значение == "уже набрано", "чужой ввод затирать нельзя"


def test_tiktok_prefill_is_silent_without_a_form():
    """Формы ещё нет — это норма: человек мог не дойти до неё."""
    from loguru import logger

    from app.services.tiktok_publisher import TikTokPublisher

    publisher = TikTokPublisher.__new__(TikTokPublisher)
    publisher.log = logger
    publisher._find = lambda *k, **kw: None

    assert publisher.подставить_учётные_данные() is False


def test_tiktok_prefill_does_not_submit():
    """Кнопку «Войти» и капчу оставляем человеку: машинный вход заворачивают."""
    import inspect

    from app.services.tiktok_publisher import TikTokPublisher

    исходник = inspect.getsource(TikTokPublisher.подставить_учётные_данные)
    assert "_click(" not in исходник
    assert "press(" not in исходник


def test_tiktok_login_is_detected_by_cookie():
    """Признак входа у TikTok — кука sessionid, без инстаграмной доппроверки."""
    from app.services.tiktok_publisher import TikTokPublisher

    publisher = TikTokPublisher.__new__(TikTokPublisher)
    publisher._has_session_cookie = lambda: True
    assert publisher.вход_состоялся() is True
    publisher._has_session_cookie = lambda: False
    assert publisher.вход_состоялся() is False


async def test_session_runner_receives_the_platform(auth_client, monkeypatch):
    """Площадка аккаунта доезжает до запуска браузера, а не теряется по пути."""
    from app.db.models import Platform

    account_id = await make_account(auth_client, "tt_manual")
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.platform = Platform.tiktok
        await session.commit()

    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()
    полученная: list = []

    def запомнить(creds, пароль, срок, platform=Platform.instagram, *a, **k):
        полученная.append(platform)
        return None

    monkeypatch.setattr(manual_login, "_сеанс_sync", запомнить)
    await manual_login.провести(тело["id"])

    assert полученная == [Platform.tiktok], f"площадка потерялась: {полученная}"


# ── Отмена действительно закрывает сеанс ────────────────────────────────────


async def test_cancel_during_session_keeps_the_reason(auth_client, monkeypatch):
    """Отмена во время сеанса сворачивает браузер и не переписывает причину.

    14.09.2026: человек отменил сеанс, строка стала `expired`, а Xvfb, x11vnc
    и Chrome продолжали работать до 15-минутного срока. Браузер один на
    процесс, поэтому две следующие заявки простояли в очереди зря.
    """
    from app.services.publisher import ОтмененоПользователем

    account_id = await make_account(auth_client, "cancel_live")
    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()

    def сеанс(creds, пароль, срок, platform=None, прервать=None):
        assert прервать is not None, "проверку отмены не передали в сеанс"
        # Так это выглядит в жизни: человек нажал «Прервать», цикл ожидания
        # это заметил и свернулся.
        raise ОтмененоПользователем()

    monkeypatch.setattr(manual_login, "_сеанс_sync", сеанс)
    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, тело["id"])
        заявка.message = "Отменено пользователем"
        await session.commit()

    await manual_login.провести(тело["id"])

    async with SessionMaker() as session:
        заявка = await session.get(ManualLogin, тело["id"])
    assert заявка.message == "Отменено пользователем", "причину отмены переписали"
    assert заявка.status is not ManualLoginStatus.failed, "отмена — не сбой"


async def test_cancelled_row_is_reported_to_the_session(auth_client):
    """Закрытая заявка видна проверке — по ней сеанс и сворачивается."""
    account_id = await make_account(auth_client, "cancel_seen")
    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()

    assert await manual_login._отменена(тело["id"]) is False, "живую заявку не трогаем"

    await auth_client.delete(f"/accounts/{account_id}/manual-login")

    assert await manual_login._отменена(тело["id"]) is True


async def test_live_session_is_not_interrupted(auth_client, monkeypatch):
    """Пока заявка жива, проверка не должна просить сворачиваться."""
    account_id = await make_account(auth_client, "cancel_alive")
    тело = (await auth_client.post(f"/accounts/{account_id}/manual-login")).json()

    ответы: list[bool] = []

    def сеанс(creds, пароль, срок, platform=None, прервать=None):
        ответы.append(прервать())
        return None

    monkeypatch.setattr(manual_login, "_сеанс_sync", сеанс)
    await manual_login.провести(тело["id"])

    assert ответы == [False], f"живой сеанс просили свернуться: {ответы}"


async def test_missing_request_counts_as_cancelled():
    """Удалённая заявка — тоже повод свернуться, а не крутиться до срока."""
    assert await manual_login._отменена(10_000_000) is True


# ── Ручной вход не трогает страницу ─────────────────────────────────────────


class Страница:
    """Страница, которая жалуется, если её пробуют увести."""

    def __init__(self, адрес: str = "https://www.instagram.com/challenge/") -> None:
        self.url = адрес
        self.переходы: list[str] = []

    def goto(self, адрес: str, **k) -> None:
        self.переходы.append(адрес)
        self.url = адрес


def _публикатор(страница: Страница, *, кука: bool, вошли: bool):
    from app.services.publisher import SocialMediaPublisher

    publisher = SocialMediaPublisher.__new__(SocialMediaPublisher)
    publisher.account = type("Кто", (), {"login": "acc", "password": "x", "totp_secret": None})()
    publisher.log = __import__("loguru").logger
    publisher._page = страница
    publisher.base_url = "https://www.instagram.com"
    publisher._has_session_cookie = lambda: кука
    publisher._looks_logged_in = lambda timeout=0: вошли
    # Признак ленты — единственное, по чему считается вход.
    publisher._find = lambda *a, **k: (object() if (вошли and a[1:2] == ("logged_in_marker",)) else None)
    publisher._click = lambda *a, **k: False
    publisher._dismiss_dialogs = lambda: None
    publisher._promote_to_desktop = lambda: страница.goto("ПЕРЕКЛЮЧЕНИЕ В ДЕСКТОП")
    publisher._demote_to_mobile = lambda: страница.goto("ВОЗВРАТ НА ГЛАВНУЮ")
    return publisher


def test_login_check_does_not_touch_the_page():
    """Проверка «вошёл ли» не перезагружает страницу.

    17.09.2026: проверка шла по кругу раз в три секунды и на каждом круге
    переключала вид в десктопный и обратно, а возврат в мобильный кончается
    переходом на главную. Человека выкидывало с экрана ввода кода каждые три
    секунды — войти было нельзя в принципе.
    """
    страница = Страница()
    publisher = _публикатор(страница, кука=True, вошли=False)

    assert publisher.вход_состоялся() is False
    assert страница.переходы == [], f"страницу увели: {страница.переходы}"
    assert страница.url == "https://www.instagram.com/challenge/"


def test_login_check_still_recognises_a_finished_login():
    """И при этом по-прежнему отличает вошедшего от невошедшего."""
    лента = Страница("https://www.instagram.com/")
    assert _публикатор(лента, кука=True, вошли=True).вход_состоялся() is True
    assert _публикатор(лента, кука=False, вошли=True).вход_состоялся() is False, (
        "без куки вход не считается состоявшимся"
    )
    assert _публикатор(лента, кука=True, вошли=False).вход_состоялся() is False, (
        "без признака ленты вход не считается состоявшимся"
    )
    assert лента.переходы == []


def test_prefill_does_not_navigate_when_there_is_no_form():
    """Подстановка не уходит на /accounts/login/, если полей на экране нет.

    На экране ввода кода поля логина нет — и прежний поиск формы уводил туда
    сам, каждые три секунды.
    """
    страница = Страница()
    publisher = _публикатор(страница, кука=True, вошли=False)

    assert publisher.подставить_учётные_данные() is False
    assert страница.переходы == [], f"подстановка увела страницу: {страница.переходы}"


def test_automatic_login_may_still_navigate():
    """Автоматическому входу ходить по страницам по-прежнему можно.

    Запрет касается только ручного режима: там страницей распоряжается
    человек. У автоматического входа своей страницы нет, и поиск формы на
    `/accounts/login/` ему нужен.
    """
    страница = Страница("https://www.instagram.com/")
    publisher = _публикатор(страница, кука=False, вошли=False)

    publisher._login_form(сам_ходить=True)

    assert страница.переходы == ["https://www.instagram.com/accounts/login/"]


def test_login_check_does_not_count_the_code_screen_as_success():
    """Экран ввода кода — это ещё не вход.

    Формы логина на нём нет, и запасной признак «кука есть, формы нет» принял
    бы его за успех: сеанс закрылся бы, не дождавшись подтверждения, и сохранил
    бы полусессию.
    """
    страница = Страница("https://www.instagram.com/challenge/action/")
    publisher = _публикатор(страница, кука=True, вошли=True)

    assert publisher.вход_состоялся() is False
    assert страница.переходы == []


# ── Строка студии знает больше счётчика ─────────────────────────────────────


def _студия(текст: str):
    """Публикатор TikTok с одной строкой в списке публикаций."""
    from app.services.tiktok_publisher import TikTokPublisher

    p = TikTokPublisher.__new__(TikTokPublisher)
    p.account = type("Кто", (), {"login": "tt"})()
    p.log = __import__("loguru").logger
    p._paths = lambda *k: ["[data-tt='row']"]

    class Строка:
        @property
        def first(self):
            return self

        def is_visible(self, timeout=0):
            return текст != ""

        def inner_text(self, timeout=0):
            return текст

    p._page = type("Стр", (), {"locator": lambda self, sel: Строка()})()
    return p


def test_studio_row_tells_a_released_video_from_a_held_one():
    """Строка в студии различает вышедшее и лежащее на проверке.

    Прирост числа строк этого не умеет: 21.09.2026 он дал «опубликовано» на
    ролик, которого не было ни в ленте, ни на профиле.
    """
    # Так выглядела живая строка того вечера — приватность «Все».
    assert _студия("02:48 Нет описания 21 сент, 23:08 Все 0 0 0")._выпущен() is True
    assert _студия("02:48 Нет описания На проверке 0 0 0")._выпущен() is False
    assert _студия("01:10 Ролик Under review 0 0 0")._выпущен() is False
    assert _студия("01:10 Ролик Только я 0 0 0")._выпущен() is False
    assert _студия("01:10 Черновик")._выпущен() is False
    assert _студия("")._выпущен() is None, "не прочитали — так и скажем, а не выдумаем"
