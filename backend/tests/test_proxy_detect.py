"""Определение протокола прокси при сохранении (ТЗ 3.2).

Провайдеры выдают строку `host:port:логин:пароль` без схемы. Раньше молча
подставлялся http, и на SOCKS5-прокси публикация падала с
`ERR_TUNNEL_CONNECTION_FAILED` — ошибкой, по которой причину не угадать.
Теперь протокол определяется опытом.

Сеть здесь не трогаем: подменяется проба одного адреса.
"""

import pytest

from app.services import proxy_check
from tests.test_posts import make_account

СОКС = "socks5://user:pass@1.2.3.4:1080"
ХТТП = "http://user:pass@1.2.3.4:1080"


@pytest.fixture
def отвечает(monkeypatch):
    """Задать, какие адреса «отзываются»."""

    def применить(*рабочие: str):
        живые = set(рабочие)
        monkeypatch.setattr(proxy_check, "_reachable", lambda адрес: адрес in живые)

    return применить


@pytest.mark.anyio
async def test_socks_detected_first(отвечает):
    """SOCKS5 проверяется первым — провайдеры раздают в основном его."""
    отвечает(СОКС, ХТТП)

    assert await proxy_check.detect("1.2.3.4:1080:user:pass") == СОКС


@pytest.mark.anyio
async def test_falls_back_to_http(отвечает):
    """Не отозвался SOCKS5 — пробуем HTTP."""
    отвечает(ХТТП)

    assert await proxy_check.detect("1.2.3.4:1080:user:pass") == ХТТП


@pytest.mark.anyio
async def test_nothing_answers(отвечает):
    отвечает()

    assert await proxy_check.detect("1.2.3.4:1080:user:pass") is None


@pytest.mark.anyio
async def test_explicit_scheme_is_not_probed(отвечает, monkeypatch):
    """Схему указали — верим и лишних проб не делаем."""
    пробы: list[str] = []

    def запомнить(адрес: str) -> bool:
        пробы.append(адрес)
        return True

    monkeypatch.setattr(proxy_check, "_reachable", запомнить)

    assert await proxy_check.detect(СОКС) == СОКС
    assert пробы == [СОКС], "проверяли лишние варианты"


@pytest.mark.anyio
async def test_garbage_is_not_probed(отвечает):
    отвечает(СОКС, ХТТП)

    assert await proxy_check.detect("совсем не адрес") is None


# ── Через API ───────────────────────────────────────────────────────────────


async def test_saved_scheme_comes_from_probe(auth_client, отвечает):
    """При сохранении без схемы записывается тот протокол, что ответил."""
    отвечает(СОКС)

    account_id = await make_account(auth_client, "acc_socks")
    response = await auth_client.patch(
        f"/accounts/{account_id}", json={"proxy": "1.2.3.4:1080:user:pass"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["proxy"] == СОКС


async def test_unreachable_proxy_still_saves(auth_client, отвечает):
    """Недоступный адрес сохраняется, а не отвергается: он может подняться."""
    отвечает()

    account_id = await make_account(auth_client, "acc_dead")
    response = await auth_client.patch(
        f"/accounts/{account_id}", json={"proxy": "1.2.3.4:1080:user:pass"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["proxy"] == ХТТП


async def test_explicit_scheme_is_kept(auth_client, отвечает):
    """Явно указанную схему не переопределяем, даже если она молчит."""
    отвечает(ХТТП)

    account_id = await make_account(auth_client, "acc_explicit")
    response = await auth_client.patch(f"/accounts/{account_id}", json={"proxy": СОКС})

    assert response.json()["proxy"] == СОКС


async def test_invalid_proxy_still_rejected(auth_client, отвечает):
    отвечает(СОКС)

    account_id = await make_account(auth_client, "acc_bad")
    response = await auth_client.patch(
        f"/accounts/{account_id}", json={"proxy": "совсем не адрес"}
    )

    assert response.status_code == 422
