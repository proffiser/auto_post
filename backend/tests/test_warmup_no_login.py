"""Прогрев не вводит пароль и не роняет планировщик.

Разбор 11.09.2026 на проде: джоба `scan_accounts` падала каждые 17 минут с
`net::ERR_HTTP_RESPONSE_CODE_FAILURE at instagram.com/accounts/login/`.

Что выяснилось при проверке живого прокси: сам адрес рабочий — `/` и
`/explore/` отдают 200, а вот `/accounts/login/` отвечает **429**. То есть
страница входа с этого датацентрового адреса закрыта, и прогрев ломился
именно в неё: сохранённая сессия аккаунта была отвергнута, а `login()` после
этого честно шёл вводить пароль.

Три дефекта, по одному на каждую проверку ниже:

* прогрев логинился паролем, хотя это активность уже работающего аккаунта —
  и попытки входа с помеченного IP это ровно то, чем сожгли `brooksivy17`;
* исключения Playwright летели мимо обработчика прямо в планировщик: в
  журнале ни строки, статус аккаунта не менялся, заход повторялся вечно;
* после неудачи ничего не тормозило — стучались в 429 каждые 17 минут.
"""

import asyncio

import pytest
from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus, WarmupAction, WarmupKind
from app.services import warmup_activity
from app.services.publisher import ErrorKind, PublishError
from tests.test_posts import make_account


async def _аккаунт(client, login: str) -> str:
    """Аккаунт в состоянии, при котором прогрев к нему пойдёт."""
    account_id = await make_account(client, login)
    async with SessionMaker() as session:
        account = await session.get(Account, __import__("uuid").UUID(account_id))
        account.status = AccountStatus.warming_up
        account.session_data = {"cookies": []}
        await session.commit()
    return account_id


async def _состояние(account_id: str) -> Account:
    async with SessionMaker() as session:
        return await session.get(Account, __import__("uuid").UUID(account_id))


async def _журнал(account_id: str, вид: WarmupKind) -> list[WarmupAction]:
    async with SessionMaker() as session:
        return list(
            await session.scalars(
                select(WarmupAction).where(
                    WarmupAction.account_id == __import__("uuid").UUID(account_id),
                    WarmupAction.kind == вид,
                )
            )
        )


# ── Пароль не вводим ────────────────────────────────────────────────────────


async def test_warmup_resumes_session_and_never_logs_in(auth_client, monkeypatch):
    """Сеанс идёт через `resume_session`, метод `login` не зовётся вовсе."""
    account_id = await _аккаунт(auth_client, "resume_acc")
    звали: list[str] = []

    class Публикатор:
        def __init__(self, creds):
            self.creds = creds
            self.page = type("Страница", (), {
                "set_default_navigation_timeout": lambda self, timeout: None,
            })()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def resume_session(self):
            звали.append("resume_session")

        def login(self):
            звали.append("login")

        def session_state(self):
            return {"cookies": []}

    # Подменяем записи в разборе по площадкам, а не имена в модуле: заход и
    # публикатор выбираются из них, как публикаторы в `posting.py`.
    from app.db.models import Platform

    Заглушка = type(
        "Заглушка", (), {
            "__init__": lambda self, publisher: setattr(self, "действия", []),
            "провести": lambda self, лимит: {
                "маршрут": "/explore/", "секунд": 30, "просмотрено": 3, "лайков": 0,
            },
        },
    )
    monkeypatch.setitem(warmup_activity.ПУБЛИКАТОРЫ_ПРОГРЕВА, Platform.instagram, Публикатор)
    monkeypatch.setitem(warmup_activity.ПРОГРЕВЫ, Platform.instagram, Заглушка)

    await warmup_activity.провести_сеанс(__import__("uuid").UUID(account_id))

    assert звали == ["resume_session"], f"позвали не то: {звали}"


async def test_dead_session_is_recorded_but_does_not_pause(auth_client, monkeypatch):
    """Сессия отвергнута — записываем и уходим, но аккаунт не трогаем.

    Входить самим нельзя: прогрев ходит только по сохранённой сессии. Но и
    снимать аккаунт с линии не за что — у публикации свой вход, паролем.
    15.09.2026 прогрев снял `narezushki` в 10:11, а в 10:20 публикатор вошёл
    и дошёл до загрузки файла.
    """
    account_id = await _аккаунт(auth_client, "dead_acc")
    было = (await _состояние(account_id)).status

    def падать(*a, **k):
        raise PublishError(
            ErrorKind.auth, "Сохранённая сессия отвергнута площадкой — нужен ручной перевход"
        )

    monkeypatch.setattr(warmup_activity, "_провести_sync", падать)

    await warmup_activity.провести_сеанс(__import__("uuid").UUID(account_id))

    account = await _состояние(account_id)
    assert account.status is было, "прогрев снял аккаунт с линии"
    assert account.status is not AccountStatus.paused
    записи = await _журнал(account_id, WarmupKind.blocked)
    assert записи, "неудача не попала в журнал прогрева"


async def test_paused_account_is_not_warmed_again(auth_client):
    """На паузе заходов не делаем — иначе повтор каждые 17 минут продолжится."""
    account_id = await _аккаунт(auth_client, "paused_warm")
    async with SessionMaker() as session:
        account = await session.get(Account, __import__("uuid").UUID(account_id))
        account.status = AccountStatus.paused
        await session.commit()
        assert await warmup_activity.пора_греть(session, account) is False


# ── Планировщик не роняем ───────────────────────────────────────────────────


async def test_raw_playwright_error_does_not_escape(auth_client, monkeypatch):
    """Чужое исключение не улетает наружу и оставляет след в журнале.

    Раньше `net::ERR_HTTP_RESPONSE_CODE_FAILURE` проходил мимо обработчика:
    джоба падала, а в базе не оставалось ничего.
    """
    account_id = await _аккаунт(auth_client, "raw_err_acc")

    def падать(*a, **k):
        raise RuntimeError("Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE")

    monkeypatch.setattr(warmup_activity, "_провести_sync", падать)

    # Именно не должно бросить.
    итог = await warmup_activity.провести_сеанс(__import__("uuid").UUID(account_id))

    assert итог is None
    записи = await _журнал(account_id, WarmupKind.blocked)
    assert записи, "сырая ошибка не попала в журнал"
    assert "ERR_HTTP_RESPONSE_CODE_FAILURE" in (записи[0].details or "")


async def test_scan_survives_a_failing_account(auth_client, monkeypatch):
    """Один сломанный аккаунт не срывает обход остальных."""
    await _аккаунт(auth_client, "scan_one")

    async def падать(account_id):
        raise RuntimeError("что угодно")

    monkeypatch.setattr(warmup_activity, "провести_сеанс", падать)
    monkeypatch.setattr(warmup_activity, "пора_греть", lambda session, account: _да())

    async def _да():
        return True

    # Обход не должен бросить наружу — иначе падает джоба планировщика.
    try:
        await warmup_activity.scan_accounts()
    except Exception as e:  # noqa: BLE001 — ровно это и проверяем
        pytest.fail(f"scan_accounts бросил наружу: {e}")


# ── Тихий час и выключатель ─────────────────────────────────────────────────


async def test_disabled_switch_stops_everything(auth_client, monkeypatch):
    """Выключенный прогрев не ходит в браузер вообще."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "warmup_activity_enabled", False)
    сколько = await warmup_activity.scan_accounts()
    assert сколько == 0


async def test_await_is_not_needed_for_sync_helpers():
    """Мелочь, но полезная: помощники расчёта синхронные и не ходят в базу."""
    assert asyncio.iscoroutinefunction(warmup_activity.провести_сеанс)
    assert not asyncio.iscoroutinefunction(warmup_activity.тихий_час)
