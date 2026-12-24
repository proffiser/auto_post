"""Загрузка готовой сессии в аккаунт (ТЗ 3.2).

Нужна, когда площадка не пускает бота на форму входа: сессию снимают ручным
входом в браузере, а публикатор дальше работает на ней.
"""

from uuid import UUID

import pytest

from app.db.base import SessionMaker
from app.db.models import Account, AccountStatus
from tests.test_posts import make_account


def куки(*имена: str) -> list[dict]:
    return [
        {"name": имя, "value": f"значение-{имя}", "domain": ".instagram.com", "path": "/"}
        for имя in имена
    ]


ПОЛНАЯ_СЕССИЯ = куки("sessionid", "ds_user_id", "csrftoken", "mid")


async def test_session_is_stored(auth_client):
    """Куки попадают туда, откуда их берёт публикатор."""
    account_id = await make_account(auth_client, "history_world")

    response = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": ПОЛНАЯ_СЕССИЯ}
    )

    assert response.status_code == 200, response.text
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        имена = {c["name"] for c in account.session_data["cookies"]}
    assert "sessionid" in имена and "ds_user_id" in имена


@pytest.mark.parametrize(
    "набор, чего_нет",
    [
        (куки("ds_user_id", "csrftoken"), "sessionid"),
        (куки("sessionid", "csrftoken"), "ds_user_id"),
        ([], "sessionid"),
    ],
)
async def test_incomplete_session_is_rejected(auth_client, набор, чего_нет):
    """Неполный набор не принимаем: молча сохранённая пустышка выглядела бы
    как рабочая сессия, а вход всё равно бы не прошёл."""
    account_id = await make_account(auth_client, f"acc_{чего_нет}")

    response = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": набор}
    )

    assert response.status_code == 422, response.text
    assert чего_нет in response.text


async def test_paused_account_is_resumed(auth_client):
    """Аккаунт на паузе после неудачного входа возвращается в работу."""
    account_id = await make_account(auth_client, "paused_one")
    await auth_client.patch(f"/accounts/{account_id}", json={"status": "paused"})

    response = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": ПОЛНАЯ_СЕССИЯ}
    )

    assert response.status_code == 200
    assert response.json()["status"] == AccountStatus.warming_up.value


async def test_active_account_keeps_its_status(auth_client):
    """Рабочему аккаунту статус не меняем."""
    account_id = await make_account(auth_client, "active_one")
    await auth_client.patch(f"/accounts/{account_id}", json={"status": "active"})

    response = await auth_client.put(
        f"/accounts/{account_id}/session", json={"cookies": ПОЛНАЯ_СЕССИЯ}
    )

    assert response.json()["status"] == AccountStatus.active.value


async def test_someone_elses_account_is_not_found(auth_client, client):
    """Чужой аккаунт недоступен."""
    account_id = await make_account(auth_client, "mine")

    await client.post(
        "/auth/register",
        json={"name": "Другой", "email": "other@example.com", "password": "secret123"},
    )
    response = await client.put(
        f"/accounts/{account_id}/session", json={"cookies": ПОЛНАЯ_СЕССИЯ}
    )

    assert response.status_code == 404
