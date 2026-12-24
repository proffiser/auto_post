"""Скользящая сессия: работающий человек не выпадает посреди дела.

11.09.2026 на проде: токен жил ровно семь суток от входа и умер посреди
работы. Все запросы начали отвечать 401 — загрузка роликов, список аккаунтов,
создание аккаунта. Интерфейс показывал это как ошибку загрузки, потому что
401 никто не ловил, и выглядело как поломка загрузки пачкой.

Здесь проверяется серверная половина: кука переставляется, когда позади
половина срока, и не переставляется раньше.
"""

from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import settings
from app.core.security import create_access_token, пора_продлить


def _токен(выдан_минут_назад: float) -> dict:
    """Полезная нагрузка токена, выданного столько-то минут назад."""
    выдан = datetime.now(UTC) - timedelta(minutes=выдан_минут_назад)
    истекает = выдан + timedelta(minutes=settings.access_token_ttl_min)
    return {"sub": "x", "iat": int(выдан.timestamp()), "exp": int(истекает.timestamp())}


# ── Когда продлевать ────────────────────────────────────────────────────────


def test_fresh_token_is_not_refreshed():
    """Свежий токен не трогаем: иначе кука переставлялась бы на каждый запрос."""
    assert пора_продлить(_токен(1)) is False


def test_token_past_half_life_is_refreshed():
    """За половиной срока — продлеваем."""
    assert пора_продлить(_токен(settings.access_token_ttl_min * 0.6)) is True


def test_boundary_is_the_half():
    """Ровно половина уже считается поводом продлить."""
    assert пора_продлить(_токен(settings.access_token_ttl_min * 0.49)) is False
    assert пора_продлить(_токен(settings.access_token_ttl_min * 0.51)) is True


def test_broken_payload_does_not_crash():
    """Токен без меток времени не должен ронять запрос."""
    assert пора_продлить({}) is False
    assert пора_продлить({"iat": 100}) is False
    assert пора_продлить({"iat": 100, "exp": 100}) is False


# ── Поведение ручек ─────────────────────────────────────────────────────────


async def test_cookie_is_reissued_for_a_working_user(auth_client, monkeypatch):
    """Полежавшая сессия продлевается обычным запросом, без перевхода."""
    user = (await auth_client.get("/auth/me")).json()

    # Подкладываем токен, выданный давно, но ещё живой.
    старый = jwt.encode(
        {
            "sub": user["id"],
            "iat": int((datetime.now(UTC) - timedelta(days=6)).timestamp()),
            "exp": int((datetime.now(UTC) + timedelta(days=1)).timestamp()),
        },
        settings.secret_key,
        algorithm="HS256",
    )
    auth_client.cookies.set(settings.cookie_name, старый)

    ответ = await auth_client.get("/auth/me")
    assert ответ.status_code == 200
    assert settings.cookie_name in ответ.cookies, "куку не переставили"
    assert ответ.cookies[settings.cookie_name] != старый, "выдан тот же самый токен"


async def test_fresh_session_is_left_alone(auth_client):
    """Только что вошли — куку трогать незачем."""
    ответ = await auth_client.get("/auth/me")

    assert ответ.status_code == 200
    assert settings.cookie_name not in ответ.cookies


async def test_expired_session_is_refused_with_its_reason(client):
    """Истёкший токен — 401 с внятным кодом, по нему фронт уводит на вход."""
    просроченный = jwt.encode(
        {
            "sub": "00000000-0000-4000-8000-000000000000",
            "iat": int((datetime.now(UTC) - timedelta(days=9)).timestamp()),
            "exp": int((datetime.now(UTC) - timedelta(days=2)).timestamp()),
        },
        settings.secret_key,
        algorithm="HS256",
    )
    client.cookies.set(settings.cookie_name, просроченный)

    ответ = await client.get("/auth/me")

    assert ответ.status_code == 401
    assert "истекла" in ответ.json()["detail"].lower()


async def test_bearer_header_does_not_get_a_cookie(client):
    """Вход заголовком куки не получает: её некому ставить и незачем."""
    зарегистрирован = await client.post(
        "/auth/register",
        json={"name": "Хедер", "email": "header@example.com", "password": "secret123"},
    )
    assert зарегистрирован.status_code in (200, 201), зарегистрирован.text
    client.cookies.clear()

    старый = jwt.encode(
        {
            "sub": зарегистрирован.json()["id"],
            "iat": int((datetime.now(UTC) - timedelta(days=6)).timestamp()),
            "exp": int((datetime.now(UTC) + timedelta(days=1)).timestamp()),
        },
        settings.secret_key,
        algorithm="HS256",
    )

    ответ = await client.get("/auth/me", headers={"Authorization": f"Bearer {старый}"})

    assert ответ.status_code == 200
    assert settings.cookie_name not in ответ.cookies


async def test_login_still_issues_a_cookie(client):
    """Обычный вход куку по-прежнему ставит."""
    await client.post(
        "/auth/register",
        json={"name": "Вход", "email": "login@example.com", "password": "secret123"},
    )
    client.cookies.clear()

    ответ = await client.post(
        "/auth/login", json={"email": "login@example.com", "password": "secret123"}
    )

    assert ответ.status_code == 200, ответ.text
    assert settings.cookie_name in ответ.cookies


@pytest.mark.parametrize("метод,путь", [("get", "/projects"), ("get", "/accounts")])
async def test_no_session_is_refused(client, метод, путь):
    """Без куки обычные ручки отвечают 401 — на это фронт и реагирует."""
    ответ = await getattr(client, метод)(путь)
    assert ответ.status_code == 401
