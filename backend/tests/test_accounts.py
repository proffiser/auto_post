"""Аккаунты площадок (ТЗ 1.3 /accounts)."""

from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.crypto import decrypt
from app.db.base import SessionMaker
from app.db.models import Account, Platform


async def _create(client, username="history_bot", group="История", **extra):
    payload = {
        "username": username,
        "password": "ig-password",
        "groupTag": group,
        "proxy": None,
        "totpSecret": None,
        **extra,
    }
    return await client.post("/accounts", json=payload)


async def test_create_account_encrypts_secrets(auth_client):
    response = await _create(auth_client, totpSecret="JBSWY3DPEHPK3PXP")

    assert response.status_code == 201
    body = response.json()
    assert body["username"] == "@history_bot"
    assert body["status"] == "warming_up"
    assert body["hasTotp"] is True

    async with SessionMaker() as session:
        account = await session.scalar(select(Account))

    assert account.password_encrypted != "ig-password"
    assert decrypt(account.password_encrypted) == "ig-password"
    assert decrypt(account.totp_secret_encrypted) == "JBSWY3DPEHPK3PXP"


async def test_account_platform_is_chosen(auth_client):
    """Площадка приходит из формы, а не подставляется константой.

    Колонка — VARCHAR без CHECK, поэтому новая площадка не требует миграции;
    проверка нужна, чтобы значение доезжало до базы и возвращалось наружу.
    """
    response = await _create(auth_client, username="history_tt", platform="tiktok")

    assert response.status_code == 201
    assert response.json()["platform"] == "tiktok"

    async with SessionMaker() as session:
        account = await session.scalar(select(Account))

    assert account.platform.value == "tiktok"


async def test_account_platform_defaults_to_instagram(auth_client):
    """Старые вызовы без поля продолжают работать."""
    response = await _create(auth_client)

    assert response.json()["platform"] == "instagram"


async def test_only_browser_publication_can_be_selected(auth_client):
    rejected = await _create(auth_client, publishVia="api")
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "BROWSER_PUBLISHING_ONLY"

    account_id = (await _create(auth_client)).json()["id"]
    rejected = await auth_client.patch(
        f"/accounts/{account_id}", json={"publishVia": "api"}
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "BROWSER_PUBLISHING_ONLY"
    account = (await auth_client.get("/accounts")).json()["items"][0]
    assert account["publishVia"] == "browser"


async def test_same_login_allowed_on_different_platforms(auth_client):
    """Один ник на двух площадках — это два разных аккаунта.

    Проверка уникальности в ручке идёт по паре логин+площадка, и это не
    случайность: занятость ника в Instagram ничего не говорит о TikTok.
    """
    первый = await _create(auth_client, username="history_bot")
    второй = await _create(auth_client, username="history_bot", platform="tiktok")

    assert первый.status_code == 201
    assert второй.status_code == 201

    повтор = await _create(auth_client, username="history_bot", platform="tiktok")
    assert повтор.status_code == 409


async def test_secrets_never_leave_api(auth_client):
    await _create(auth_client)

    body = (await auth_client.get("/accounts")).json()["items"][0]

    assert "password" not in body
    assert "passwordEncrypted" not in body
    assert "totpSecret" not in body


async def test_duplicate_login_rejected(auth_client):
    await _create(auth_client)

    response = await _create(auth_client, username="@history_bot")

    assert response.status_code == 409
    assert response.json()["code"] == "ACCOUNT_EXISTS"


async def test_list_filters_and_pagination(auth_client):
    await _create(auth_client, username="history_bot", group="История")
    await _create(auth_client, username="facts_bot", group="Факты")
    await _create(auth_client, username="mystic_bot", group="Мистика")

    everything = (await auth_client.get("/accounts")).json()
    assert everything["total"] == 3

    by_group = (await auth_client.get("/accounts", params={"group": "Факты"})).json()
    assert [a["username"] for a in by_group["items"]] == ["@facts_bot"]

    by_search = (await auth_client.get("/accounts", params={"search": "mystic"})).json()
    assert by_search["total"] == 1

    page_two = (await auth_client.get("/accounts", params={"page": 2, "per_page": 2})).json()
    assert len(page_two["items"]) == 1
    assert page_two["page"] == 2


async def test_groups_endpoint(auth_client):
    await _create(auth_client, username="a", group="Факты")
    await _create(auth_client, username="b", group="История")

    response = await auth_client.get("/accounts/groups")

    assert response.status_code == 200
    assert response.json() == ["История", "Факты"]


async def test_patch_status_and_proxy(auth_client):
    account_id = (await _create(auth_client)).json()["id"]

    response = await auth_client.patch(
        f"/accounts/{account_id}",
        json={"status": "paused", "proxy": "http://user:pass@1.2.3.4:8000"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "paused"
    assert response.json()["proxy"] == "http://user:pass@1.2.3.4:8000"


async def test_proxy_usage_warns_about_other_accounts_without_blocking(auth_client):
    first = await _create(
        auth_client, username="first", proxy="socks5://user:pass@proxy.example:8000"
    )
    assert first.status_code == 201
    first_id = first.json()["id"]

    # Форма может прислать формат провайдера и ещё не знать схему; это тот же прокси.
    candidate = "proxy.example:8000:user:pass"
    usage = await auth_client.post("/accounts/proxy-usage", json={"proxy": candidate})
    assert usage.status_code == 200
    assert usage.json() == {
        "accounts": [{
            "id": first_id, "username": "@first", "platform": "instagram", "current": True,
        }]
    }
    own = await auth_client.post(
        "/accounts/proxy-usage", json={"proxy": candidate, "accountId": first_id}
    )
    assert own.json() == {"accounts": []}

    second = await _create(
        auth_client, username="second", proxy="socks5://user:pass@proxy.example:8000"
    )
    assert second.status_code == 201, "предупреждение не должно запрещать сохранение"
    third = await _create(auth_client, username="third")
    patched = await auth_client.patch(
        f"/accounts/{third.json()['id']}",
        json={"proxy": "socks5://user:pass@proxy.example:8000"},
    )
    assert patched.status_code == 200


async def test_proxy_usage_remembers_removed_and_deleted_assignments(auth_client):
    first = await _create(
        auth_client, username="former", proxy="http://user:pass@1.2.3.4:8000"
    )
    first_id = first.json()["id"]
    removed = await auth_client.patch(f"/accounts/{first_id}", json={"proxy": None})
    assert removed.status_code == 200

    usage = await auth_client.post(
        "/accounts/proxy-usage", json={"proxy": "1.2.3.4:8000:user:pass"}
    )
    assert usage.json() == {"accounts": [{
        "id": first_id, "username": "@former", "platform": "instagram", "current": False,
    }]}

    deleted = await auth_client.delete(f"/accounts/{first_id}")
    assert deleted.status_code == 204
    after_delete = await auth_client.post(
        "/accounts/proxy-usage", json={"proxy": "http://user:pass@1.2.3.4:8000"}
    )
    assert after_delete.json() == usage.json()


async def test_proxy_usage_does_not_expose_other_users_accounts(auth_client):
    await _create(auth_client, proxy="http://user:pass@1.2.3.4:8000")
    await auth_client.post("/auth/logout")
    registered = await auth_client.post(
        "/auth/register",
        json={"name": "Другой", "email": "other@example.com", "password": "secret123"},
    )
    assert registered.status_code == 201

    usage = await auth_client.post(
        "/accounts/proxy-usage", json={"proxy": "1.2.3.4:8000:user:pass"}
    )
    assert usage.json() == {"accounts": []}


async def test_check_requires_monitoring_to_be_enabled(auth_client):
    """Кнопка проверки лезет в браузер, поэтому без включённого мониторинга
    она честно отказывается, а не рисует выдуманный результат."""
    created = (await _create(auth_client)).json()

    response = await auth_client.post(f"/accounts/{created['id']}/check")

    assert response.status_code == 409
    assert response.json()["code"] == "MONITORING_DISABLED"


async def test_check_runs_the_real_verification(auth_client, monkeypatch):
    from app.core.config import settings
    from app.services import monitoring

    async def checker(account):
        return {"available": True, "followers": 9876}, {"cookies": []}

    monkeypatch.setattr(settings, "monitoring_enabled", True)
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker)
    created = (await _create(auth_client)).json()

    response = await auth_client.post(f"/accounts/{created['id']}/check")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "active"
    assert body["followers"] == 9876
    assert body["lastCheck"] >= created["lastCheck"]


async def test_check_reports_a_dead_session_without_pausing(auth_client, monkeypatch):
    """Сессия мертва — говорим об этом, но аккаунт с линии не снимаем.

    Человек нажал «Проверить» именно чтобы узнать, поэтому ответ «всё хорошо»
    был бы неправдой. А пауза тут ни при чём: у публикации свой вход, и
    проверка по сохранённой сессии за неё не отвечает.
    """
    from app.core.config import settings
    from app.db.models import AccountStatus
    from app.services import monitoring
    from app.services.publisher import ErrorKind, PublishError

    async def checker(account):
        raise PublishError(ErrorKind.auth, "Сохранённой сессии нет — войдите вручную")

    monkeypatch.setattr(settings, "monitoring_enabled", True)
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker)
    created = (await _create(auth_client)).json()

    response = await auth_client.post(f"/accounts/{created['id']}/check")

    assert response.status_code == 409
    assert response.json()["code"] == "SESSION_DEAD"
    assert "вручную" in str(response.json())

    async with SessionMaker() as session:
        account = await session.get(Account, UUID(created["id"]))
    assert account.status is not AccountStatus.paused, "аккаунт сняли с линии зря"


async def test_check_still_reports_a_checkpoint_as_a_pause(auth_client, monkeypatch):
    """Чекпоинт — по-прежнему пауза: туда нельзя ничем."""
    from app.core.config import settings
    from app.services import monitoring
    from app.services.publisher import ErrorKind, PublishError

    async def checker(account):
        raise PublishError(ErrorKind.challenge, "подтвердите, что это вы")

    monkeypatch.setattr(settings, "monitoring_enabled", True)
    monkeypatch.setitem(monitoring.ПРОВЕРЯЮЩИЕ, Platform.instagram, checker)
    created = (await _create(auth_client)).json()

    response = await auth_client.post(f"/accounts/{created['id']}/check")

    assert response.status_code == 409
    assert response.json()["code"] == "ACCOUNT_PAUSED"


async def test_delete_account(auth_client):
    account_id = (await _create(auth_client)).json()["id"]

    assert (await auth_client.delete(f"/accounts/{account_id}")).status_code == 204
    assert (await auth_client.get("/accounts")).json()["total"] == 0


async def test_other_user_cannot_touch_account(auth_client, client):
    account_id = (await _create(auth_client)).json()["id"]
    await client.post("/auth/logout")
    await client.post(
        "/auth/register",
        json={"name": "Чужой", "email": "other@example.com", "password": "secret123"},
    )

    assert (await client.get("/accounts")).json()["total"] == 0
    assert (await client.patch(f"/accounts/{account_id}", json={"status": "banned"})).status_code == 404
    assert (await client.delete(f"/accounts/{account_id}")).status_code == 404


async def test_proxy_can_be_cleared(auth_client):
    """null в PATCH means «очистить». Раньше он молча игнорировался, и снять
    прокси с аккаунта было нельзя."""
    account_id = (await _create(auth_client, proxy="socks5://user:pass@1.2.3.4:1080")).json()["id"]

    cleared = await auth_client.patch(f"/accounts/{account_id}", json={"proxy": None})

    assert cleared.status_code == 200
    assert cleared.json()["proxy"] is None


async def test_two_factor_can_be_switched_off(auth_client):
    account_id = (await _create(auth_client, totpSecret="JBSWY3DPEHPK3PXP")).json()["id"]

    off = await auth_client.patch(f"/accounts/{account_id}", json={"totpSecret": None})

    assert off.json()["hasTotp"] is False


async def test_untouched_fields_survive_a_patch(auth_client):
    """Правка одного поля не должна стирать соседние."""
    created = (
        await _create(auth_client, proxy="socks5://user:pass@1.2.3.4:1080", totpSecret="JBSWY3DPEHPK3PXP")
    ).json()

    patched = await auth_client.patch(f"/accounts/{created['id']}", json={"groupTag": "Другая"})

    body = patched.json()
    assert body["groupTag"] == "Другая"
    assert body["proxy"] == "socks5://user:pass@1.2.3.4:1080"
    assert body["hasTotp"] is True


async def test_project_account_can_be_detached(auth_client):
    from tests.test_posts import make_account, make_ready_project

    project_id = await make_ready_project(auth_client)
    account_id = await make_account(auth_client, "history_world")
    await auth_client.patch(f"/projects/{project_id}", json={"accountId": account_id})

    detached = await auth_client.patch(f"/projects/{project_id}", json={"accountId": None})

    assert detached.json()["accountId"] is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Ходовая выгрузка провайдера — то, что чаще всего копируют.
        ("187.126.33.120:64305:QMPbtgs8:8Z2cBMBz", "http://QMPbtgs8:8Z2cBMBz@187.126.33.120:64305"),
        ("1.2.3.4:8000", "http://1.2.3.4:8000"),
        ("user:pass@1.2.3.4:8000", "http://user:pass@1.2.3.4:8000"),
        ("socks5://user:pass@1.2.3.4:1080", "socks5://user:pass@1.2.3.4:1080"),
        ("  1.2.3.4:8000  ", "http://1.2.3.4:8000"),
        # Пароль с двоеточиями внутри не должен разваливаться.
        ("host.example:3128:user:pa:ss", "http://user:pa:ss@host.example:3128"),
    ],
)
async def test_proxy_formats_are_accepted(auth_client, raw, expected):
    response = await _create(auth_client, username=f"acc{abs(hash(raw)) % 10000}", proxy=raw)

    assert response.status_code == 201
    assert response.json()["proxy"] == expected


@pytest.mark.parametrize("raw", ["мусор", "1.2.3.4", "ftp://1.2.3.4:21", "1.2.3.4:99999"])
async def test_broken_proxy_is_rejected_with_a_hint(auth_client, raw):
    response = await _create(auth_client, proxy=raw)

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_PROXY"
    assert response.json()["detail"]


async def test_proxy_format_also_works_on_edit(auth_client):
    account_id = (await _create(auth_client)).json()["id"]

    patched = await auth_client.patch(
        f"/accounts/{account_id}", json={"proxy": "187.126.33.120:64305:QMPbtgs8:8Z2cBMBz"}
    )

    assert patched.json()["proxy"] == "http://QMPbtgs8:8Z2cBMBz@187.126.33.120:64305"


# ── Карточка аккаунта говорит правду про вход ───────────────────────────────


async def test_card_reports_whether_the_account_is_logged_in(auth_client):
    """Свежий аккаунт: сессии нет — и карточка это показывает.

    21.09.2026: поля про сессию в карточке не было вовсе, а свежий аккаунт
    заводится со статусом `warming_up`. Интерфейс честно рисовал «Прогрев» —
    хотя прогрев ходит только по сохранённой сессии и без неё не делает ни
    одного захода. Надпись обещала работу, которой не шло и пойти не могло.
    """
    созданный = (await _create(auth_client, "fresh_acc")).json()

    assert созданный["hasSession"] is False, "у свежего аккаунта сессии быть не может"
    assert созданный["status"] == "warming_up", "статус при этом прежний"


async def test_card_reports_a_saved_session(auth_client):
    """Сессия появилась — карточка это видит."""
    from app.db.models import Account

    account_id = (await _create(auth_client, "session_acc")).json()["id"]
    async with SessionMaker() as session:
        account = await session.get(Account, UUID(account_id))
        account.session_data = {"cookies": [{"name": "sessionid", "value": "x"}]}
        await session.commit()

    карточки = (await auth_client.get("/accounts")).json()["items"]
    карточка = next(a for a in карточки if a["id"] == account_id)

    assert карточка["hasSession"] is True
