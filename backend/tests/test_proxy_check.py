"""Проверка прокси перед привязкой к аккаунту (ТЗ 3.2).

Сеть здесь не трогаем: проверяется разбор вариантов адреса и то, как отчёт
объясняет каждый исход. Сам туннель через SOCKS5 гоняется в
tests/test_socks_relay.py.
"""

import pytest

from app.services import proxy_check
from app.services.proxy_check import ProxyReport, candidates, inspect


# ── Какие варианты пробуем ──────────────────────────────────────────────────


def test_explicit_scheme_is_trusted():
    """Схему указали — гадать не нужно."""
    assert candidates("socks5://user:pass@1.2.3.4:1080") == [
        "socks5://user:pass@1.2.3.4:1080"
    ]


def test_missing_scheme_tries_socks_first():
    """Без схемы пробуем SOCKS5, потом HTTP — в таком порядке они и попадались."""
    assert candidates("1.2.3.4:1080:user:pass") == [
        "socks5://user:pass@1.2.3.4:1080",
        "http://user:pass@1.2.3.4:1080",
    ]


def test_empty_gives_nothing():
    assert candidates("   ") == []


# ── Отчёт ───────────────────────────────────────────────────────────────────


@pytest.fixture
def подменить(monkeypatch):
    """Подменить обращения к сети заранее заданными исходами."""

    def применить(исходы: dict[str, object]):
        async def fake(proxy_url: str, check: str):
            результат = исходы.get(check)
            if isinstance(результат, Exception):
                raise результат
            return результат

        monkeypatch.setattr(proxy_check, "_through", fake)

    return применить


@pytest.mark.anyio
async def test_working_proxy_is_reported_ok(подменить):
    подменить({"ip": (True, "203.0.113.7"), "instagram": (True, "200")})

    report = await inspect("1.2.3.4:1080:user:pass")

    assert report.ok is True
    assert report.scheme == "socks5"
    assert report.exit_ip == "203.0.113.7"
    assert report.instagram_status == 200
    assert "203.0.113.7" in report.summary


@pytest.mark.anyio
async def test_rate_limited_proxy_says_so_plainly(подменить):
    """429 на странице входа — та самая ловушка, из-за которой отказ выглядел
    как неверный пароль. Отчёт обязан называть её своим именем."""
    подменить({"ip": (True, "203.0.113.7"), "instagram": (False, "429")})

    report = await inspect("socks5://user:pass@1.2.3.4:1080")

    assert report.ok is False
    assert report.instagram_status == 429
    assert "429" in report.summary
    assert "другой прокси" in report.summary


@pytest.mark.anyio
async def test_dead_proxy_reports_both_attempts(подменить):
    подменить({"ip": OSError("нет соединения")})

    report = await inspect("1.2.3.4:1080:user:pass")

    assert report.ok is False
    assert report.exit_ip is None
    # Пробовали оба протокола, и это видно.
    assert len(report.details) == 2
    assert "не отвечает" in report.summary


@pytest.mark.anyio
async def test_unparsable_address_is_rejected_without_network(подменить):
    подменить({"ip": AssertionError("сеть трогать нельзя")})

    report = await inspect("совсем не адрес")

    assert report.ok is False
    assert report.exit_ip is None


@pytest.mark.anyio
async def test_instagram_unreachable_is_distinct_from_dead_proxy(подменить):
    """Прокси жив, а площадка не открылась — это другой случай."""
    подменить({"ip": (True, "203.0.113.7"), "instagram": TimeoutError()})

    report = await inspect("socks5://user:pass@1.2.3.4:1080")

    assert report.ok is False
    assert report.exit_ip == "203.0.113.7"
    assert "Instagram недоступен" in report.summary


def test_report_serialises_in_camel_case():
    """Интерфейс ждёт camelCase, как от остальных ручек."""
    поля = ProxyReport().as_dict()
    assert {"ok", "scheme", "exitIp", "latencyMs", "instagramStatus", "summary"} <= set(поля)
    assert not any("_" in ключ for ключ in поля)


# ── Через API ───────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_endpoint_returns_report(auth_client, monkeypatch):
    async def fake(raw: str):
        отчёт = ProxyReport(ok=True, proxy=raw, scheme="socks5", exit_ip="203.0.113.7")
        отчёт.summary = "Прокси работает"
        return отчёт

    monkeypatch.setattr(proxy_check, "inspect", fake)

    response = await auth_client.post(
        "/accounts/check-proxy", json={"proxy": "1.2.3.4:1080:user:pass"}
    )

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert response.json()["summary"] == "Прокси работает"


@pytest.mark.anyio
async def test_endpoint_needs_authentication(client):
    response = await client.post("/accounts/check-proxy", json={"proxy": "1.2.3.4:1080"})
    assert response.status_code == 401
