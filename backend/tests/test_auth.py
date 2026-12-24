"""Регистрация, вход, профиль (ТЗ 1.3 /auth/*)."""

from uuid import uuid4

from sqlalchemy import select

from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import User


async def test_register_sets_cookie_and_returns_profile(client):
    response = await client.post(
        "/auth/register",
        json={"name": "Аня", "email": "anya@example.com", "password": "secret123"},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "anya@example.com"
    assert body["name"] == "Аня"
    assert body["role"] == "Владелец"
    assert body["telegramChatId"] is None
    assert settings.cookie_name in response.cookies


async def test_password_is_hashed(client):
    await client.post(
        "/auth/register",
        json={"name": "Аня", "email": "anya@example.com", "password": "secret123"},
    )

    async with SessionMaker() as session:
        user = await session.scalar(select(User).where(User.email == "anya@example.com"))

    assert user is not None
    assert user.password_hash != "secret123"
    assert user.password_hash.startswith("$2b$")


async def test_duplicate_email_rejected(client):
    payload = {"name": "Аня", "email": "anya@example.com", "password": "secret123"}
    await client.post("/auth/register", json=payload)

    response = await client.post("/auth/register", json=payload)

    assert response.status_code == 409
    assert response.json()["code"] == "EMAIL_TAKEN"


async def test_login_wrong_password(client):
    await client.post(
        "/auth/register",
        json={"name": "Аня", "email": "anya@example.com", "password": "secret123"},
    )

    response = await client.post(
        "/auth/login", json={"email": "anya@example.com", "password": "неверный"}
    )

    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_CREDENTIALS"


async def test_me_requires_auth(client):
    response = await client.get("/auth/me")

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


async def test_profile_update_and_password_change(auth_client):
    patched = await auth_client.patch(
        "/auth/me", json={"name": "Новое имя", "telegramChatId": "123456789"}
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Новое имя"
    assert patched.json()["telegramChatId"] == "123456789"

    changed = await auth_client.post(
        "/auth/password", json={"current": "secret123", "next": "newsecret1"}
    )
    assert changed.status_code == 204

    relogin = await auth_client.post(
        "/auth/login", json={"email": "smm@example.com", "password": "newsecret1"}
    )
    assert relogin.status_code == 200


async def test_wrong_current_password_rejected(auth_client):
    response = await auth_client.post(
        "/auth/password", json={"current": "не тот", "next": "newsecret1"}
    )

    assert response.status_code == 401
    assert response.json()["code"] == "WRONG_PASSWORD"


async def test_logout_clears_session(auth_client):
    assert (await auth_client.post("/auth/logout")).status_code == 204

    assert (await auth_client.get("/auth/me")).status_code == 401


async def test_bearer_token_works(client):
    """Postman ходит заголовком, фронтенд — кукой (ТЗ 1.3 и 5.2)."""
    registered = await client.post(
        "/auth/register",
        json={"name": "Аня", "email": "anya@example.com", "password": "secret123"},
    )
    token = registered.cookies[settings.cookie_name]
    client.cookies.clear()

    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["email"] == "anya@example.com"


async def test_two_browser_users_switch_without_reentering_password(client):
    first = await client.post("/auth/register", json={
        "name": "Первый", "email": "first@example.com", "password": "secret123",
    })
    first_id = first.json()["id"]
    account = await client.post("/accounts", json={
        "platform": "instagram", "username": "first_social", "password": "social-pass",
    })
    assert account.status_code == 201, account.text

    second = await client.post("/auth/register", json={
        "name": "Второй", "email": "second@example.com", "password": "secret456",
    })
    second_id = second.json()["id"]
    sessions = await client.get("/auth/sessions")
    assert sessions.json()["activeId"] == second_id
    assert [item["id"] for item in sessions.json()["users"]] == [first_id, second_id]
    assert (await client.get("/accounts")).json()["total"] == 0

    switched = await client.post("/auth/switch", json={"userId": first_id})
    assert switched.status_code == 200, switched.text
    assert (await client.get("/auth/me")).json()["id"] == first_id
    assert (await client.get("/accounts")).json()["total"] == 1
    assert (await client.get("/accounts", headers={"X-Active-User-Id": second_id})).json()[
        "code"] == "ACTIVE_USER_CHANGED"

    assert (await client.post("/auth/switch", json={"userId": second_id})).status_code == 200
    assert (await client.get("/accounts")).json()["total"] == 0
    assert (await client.post("/auth/switch", json={"userId": str(uuid4())})).status_code == 403
    client.cookies.set(f"{settings.cookie_name}_accounts", "tampered")
    assert (await client.post("/auth/switch", json={"userId": first_id})).status_code == 403

    logout = await client.post("/auth/logout")
    assert (await client.get("/auth/me")).status_code == 401
    assert settings.cookie_name not in client.cookies
    assert f"{settings.cookie_name}_accounts=" in logout.headers["set-cookie"]
