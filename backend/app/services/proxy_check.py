"""Проверка прокси перед тем, как доверить ему аккаунт (ТЗ 3.2).

Два вопроса, на которых мы уже спотыкались, и оба видны только опытным путём:

* **Какой протокол.** Провайдеры выдают строку `host:port:логин:пароль` без
  схемы, и по ней не понять, HTTP это или SOCKS5. Молчаливый выбор http
  оборачивался `ERR_TUNNEL_CONNECTION_FAILED` в момент публикации.
* **Пустит ли Instagram.** Адрес может исправно открывать любые сайты, но
  отдавать 429 именно на странице входа — так ведут себя выжженные пулы
  residential-прокси. Наружу это выглядело как «неверный пароль».

Поэтому проверяем не «жив ли адрес», а весь путь: соединение, выходной IP и
ответ страницы входа Instagram.
"""

import asyncio
import base64
import json
import socket
import time
from dataclasses import asdict, dataclass, field

import httpx

from app.core.logging import logger
from app.services import device_emulation, proxies, socks_relay

MODULE = "proxy"

IP_ECHO_URL = "https://api.ipify.org"
# Страна и часовой пояс выходного адреса. Бесплатно, по https, без ключа.
#
# Зачем вообще. Часовой пояс браузера мы задаём сами, и до 27.09.2026 он
# выбирался по хешу id аккаунта — то есть вразрез с прокси. Аккаунт на немецком
# адресе заявлял Asia/Yekaterinburg: географически невозможная пара, и сверить
# её площадке ничего не стоит. Спрашиваем пояс у самого прокси.
#
# Запрос идёт через тот же прокси, а не напрямую: свой адрес серверу geo-сервиса
# показывать незачем, да и отвечает он про того, кто спросил.
GEO_URL = "https://ipwho.is/"
INSTAGRAM_HOME = "https://www.instagram.com/"
INSTAGRAM_LOGIN = "https://www.instagram.com/accounts/login/"

# UA берём из общего описания устройств, а не пишем здесь: прописанная версия
# разъезжается с браузером молча (см. `device_emulation`). Проверка прокси живёт
# в веб-процессе, который браузер может и не запускать, — тогда версия остаётся
# значением по умолчанию. Для проверки доступности адреса этого достаточно:
# сессию аккаунта этот запрос не представляет.
def _mobile_ua() -> str:
    return device_emulation.МОБИЛЬНЫЕ[0].user_agent

# Дольше ждать незачем: проверку запускает человек и смотрит на спиннер.
CONNECT_TIMEOUT = 12.0
REQUEST_TIMEOUT = 20.0


@dataclass
class ProxyReport:
    """Что удалось выяснить про адрес."""

    ok: bool = False
    proxy: str | None = None
    scheme: str | None = None
    exit_ip: str | None = None
    latency_ms: int | None = None
    instagram_status: int | None = None
    instagram_ok: bool = False
    #: Страна выходного адреса, двухбуквенным кодом, и её часовой пояс.
    country: str | None = None
    timezone: str | None = None
    summary: str = ""
    details: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        """Ключи в camelCase — как во всём остальном API (ТЗ 1.3)."""
        def в_camel(имя: str) -> str:
            первое, *прочие = имя.split("_")
            return первое + "".join(часть.title() for часть in прочие)

        return {в_camel(ключ): значение for ключ, значение in asdict(self).items()}


def candidates(raw: str) -> list[str]:
    """Какие варианты адреса пробовать.

    Схему указали — верим и пробуем только её. Не указали — сначала SOCKS5:
    провайдеры, раздающие строкой `host:port:логин:пароль`, в наших случаях
    оба раза оказывались SOCKS5, а http идёт запасным.
    """
    text = (raw or "").strip()
    if not text:
        return []
    if "://" in text:
        return [proxies.normalize(text) or ""]
    return [
        proxies.normalize(f"socks5://{text}") or "",
        proxies.normalize(f"http://{text}") or "",
    ]


PROBE_HOST = "www.instagram.com"
PROBE_PORT = 443
PROBE_TIMEOUT = 8.0
# Отдельный, более короткий срок на пробу SOCKS5. У живого прокси
# рукопожатие занимает доли секунды; ждать дольше приходится ровно в одном
# случае — когда порт открыт, но говорит не по SOCKS. Тогда это чистое
# ожидание впустую, и платит за него форма сохранения аккаунта.
SOCKS_PROBE_TIMEOUT = 4.0


def _reachable(proxy_url: str) -> bool:
    """Отзывается ли прокси по этому протоколу.

    Проверяем только рукопожатие: полный запрос к площадке здесь избыточен,
    а сохранение карточки не должно ждать секунды.
    """
    parsed = httpx.URL(proxy_url)
    host, port = parsed.host, parsed.port or (1080 if parsed.scheme.startswith("socks") else 8080)

    if parsed.scheme.startswith("socks"):
        try:
            канал = socks_relay.open_tunnel(
                socks_relay.Upstream(
                    host=host, port=port,
                    username=parsed.username or "", password=parsed.password or "",
                ),
                PROBE_HOST, PROBE_PORT,
                # Свой короткий срок: у HTTP-прокси порт открыт, но на
                # приветствие SOCKS он не отвечает — с боевыми 30 секундами
                # форма сохранения аккаунта висела полминуты впустую.
                timeout=SOCKS_PROBE_TIMEOUT,
            )
        except (socks_relay.RelayError, OSError):
            return False
        канал.close()
        return True

    # HTTP-прокси: обычный CONNECT, ответ 200 означает, что туннель открыт.
    try:
        гнездо = socket.create_connection((host, port), PROBE_TIMEOUT)
    except OSError:
        return False
    try:
        гнездо.settimeout(PROBE_TIMEOUT)
        строки = [
            f"CONNECT {PROBE_HOST}:{PROBE_PORT} HTTP/1.1",
            f"Host: {PROBE_HOST}",
        ]
        if parsed.username:
            токен = base64.b64encode(
                f"{parsed.username}:{parsed.password or ''}".encode()
            ).decode()
            строки.append(f"Proxy-Authorization: Basic {токен}")
        # CRLF собираем через chr(), чтобы литерал не пострадал при
        # переносе кода между инструментами.
        крлф = chr(13) + chr(10)
        гнездо.sendall((крлф.join(строки) + крлф + крлф).encode())
        ответ = гнездо.recv(64).decode("latin-1", "replace")
        return " 200 " in ответ
    except OSError:
        return False
    finally:
        гнездо.close()


async def detect(raw: str) -> str | None:
    """Определить протокол адреса, если пользователь его не указал.

    Провайдеры выдают строку `host:port:логин:пароль`, и по ней не понять,
    HTTP это или SOCKS5. Молчаливый выбор http трижды оборачивался
    `ERR_TUNNEL_CONNECTION_FAILED` в момент публикации — ошибкой, по которой
    не догадаться о причине.

    Возвращает канонический адрес с рабочим протоколом или None.
    """
    try:
        варианты = [c for c in candidates(raw) if c]
    except proxies.ProxyFormatError:
        return None

    for адрес in варианты:
        if await asyncio.to_thread(_reachable, адрес):
            return адрес
    return None


async def _through(proxy_url: str, check: str) -> tuple[bool, str]:
    """Выполнить проверку через адрес. Возвращает (получилось, описание)."""
    relay: socks_relay.SocksRelay | None = None
    settings_dict = {"server": proxy_url}
    try:
        parsed = httpx.URL(proxy_url)
        if parsed.scheme.startswith("socks") and parsed.username:
            # httpx сам SOCKS не умеет, а переходник у нас уже есть и проверен
            # тем же кодом, что работает в бою.
            relay = socks_relay.SocksRelay(
                socks_relay.Upstream(
                    host=parsed.host,
                    port=parsed.port or 1080,
                    username=parsed.username,
                    password=parsed.password or "",
                )
            )
            settings_dict = {"server": await asyncio.to_thread(relay.start)}
        return await _run_check(settings_dict["server"], check)
    finally:
        if relay is not None:
            await asyncio.to_thread(relay.stop)


async def _run_check(proxy_url: str, check: str) -> tuple[bool, str]:
    timeout = httpx.Timeout(REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT)
    async with httpx.AsyncClient(
        proxy=proxy_url,
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": _mobile_ua(), "Accept-Language": "ru-RU,ru;q=0.9"},
    ) as client:
        if check == "ip":
            response = await client.get(IP_ECHO_URL)
            return True, response.text.strip()[:60]
        if check == "geo":
            response = await client.get(GEO_URL)
            return response.status_code == 200, response.text[:2000]
        # Instagram отдаёт страницу входа только после главной: она ставит
        # начальные куки. Без этого шага 429 приходит и на здоровом адресе.
        await client.get(INSTAGRAM_HOME)
        response = await client.get(INSTAGRAM_LOGIN, headers={"Referer": INSTAGRAM_HOME})
        return response.status_code == 200, str(response.status_code)


async def inspect(raw: str) -> ProxyReport:
    """Проверить адрес целиком: связь, выходной IP и вход в Instagram."""
    report = ProxyReport()
    try:
        варианты = [c for c in candidates(raw) if c]
    except proxies.ProxyFormatError as e:
        report.summary = str(e)
        return report

    if not варианты:
        report.summary = "Адрес не указан"
        return report

    for proxy_url in варианты:
        scheme = proxy_url.split("://", 1)[0]
        started = time.monotonic()
        try:
            _, exit_ip = await _through(proxy_url, "ip")
        except Exception as e:  # noqa: BLE001 — наружу уходит понятный текст
            report.details.append(f"{scheme}: не отвечает ({type(e).__name__})")
            continue

        report.proxy = proxy_url
        report.scheme = scheme
        report.exit_ip = exit_ip
        report.latency_ms = int((time.monotonic() - started) * 1000)
        report.details.append(f"{scheme}: соединение есть, выходной адрес {exit_ip}")
        # Страну и пояс спрашиваем сразу: человек видит их в том же отчёте и
        # может тут же понять, что купил не тот адрес.
        report.country, report.timezone = await геолокация(proxy_url)
        if report.timezone:
            report.details.append(
                f"страна {report.country or '?'}, часовой пояс {report.timezone}"
            )
        break
    else:
        report.summary = (
            "Прокси не отвечает ни по SOCKS5, ни по HTTP. Проверьте адрес, "
            "порт и учётные данные."
        )
        return report

    try:
        instagram_ok, статус = await _through(report.proxy or "", "instagram")
    except Exception as e:  # noqa: BLE001
        report.summary = f"Соединение есть, но Instagram недоступен: {type(e).__name__}"
        report.details.append("страница входа Instagram: не открылась")
        return report

    report.instagram_ok = instagram_ok
    report.instagram_status = int(статус) if статус.isdigit() else None
    report.details.append(f"страница входа Instagram: код {статус}")

    if instagram_ok:
        report.ok = True
        report.summary = f"Прокси работает, выходной адрес {report.exit_ip}"
    elif report.instagram_status == 429:
        report.summary = (
            "Instagram ограничивает этот адрес: страница входа отвечает 429. "
            "Публиковать через него не выйдет — нужен другой прокси, лучше "
            "мобильный."
        )
    else:
        report.summary = (
            f"Instagram отвечает кодом {статус} — вход через этот адрес "
            f"работать не будет."
        )

    logger.bind(module=MODULE).info(
        f"Проверка прокси {report.scheme}://…{(report.exit_ip or '?')}: {report.summary}"
    )
    return report


def _разобрать_гео(текст: str) -> tuple[str | None, str | None]:
    """Код страны и часовой пояс из ответа geo-сервиса.

    Ответ чужой, поэтому ничему в нём не верим: сервис отвечает двумястами и на
    неудачу, помечая её полем `success`, а `timezone` у него — то объект, то
    строка, смотря по версии. Не разобрали — значит не знаем, и это нормально:
    пояс тогда остаётся выбранным по хешу.
    """
    try:
        данные = json.loads(текст)
    except ValueError:
        return None, None
    if not isinstance(данные, dict) or данные.get("success") is False:
        return None, None
    страна = данные.get("country_code") or None
    пояс = данные.get("timezone")
    if isinstance(пояс, dict):
        пояс = пояс.get("id")
    if not isinstance(пояс, str) or "/" not in пояс:
        пояс = None
    return (страна if isinstance(страна, str) else None), пояс


async def геолокация(raw: str) -> tuple[str | None, str | None]:
    """Страна и часовой пояс выходного адреса. `(None, None)` — не выяснили.

    Ошибку не поднимаем ни при какой беде: пояс — украшение отпечатка, и ронять
    из-за него проверку аккаунта или его заведение незачем.
    """
    proxy_url = proxies.normalize(raw or "")
    if not proxy_url:
        return None, None
    try:
        получилось, текст = await _through(proxy_url, "geo")
    except Exception as e:  # noqa: BLE001 — сеть, чужой сервис, что угодно
        logger.debug(f"Геолокация прокси не определилась: {e}")
        return None, None
    return _разобрать_гео(текст) if получилось else (None, None)


async def выяснить_пояс(session, account) -> str | None:
    """Определить часовой пояс аккаунта по его прокси и запомнить в базе.

    Живёт здесь, а не в мониторинге, потому что зовут её из двух мест: проверка
    аккаунта ходит только по активным, а купленный аккаунт первые сутки на
    прогреве — и браузер ему первым открывает как раз прогрев. Пояс, выясненный
    после, опоздал бы ровно к тому моменту, когда аккаунт особенно разглядывают.

    Один раз на аккаунт: дальше значение лежит в базе, и трогать geo-сервис при
    каждом заходе незачем. Ничего не выяснили — возвращаем `None`, и остаётся
    выбор по хешу id.
    """
    if not account.proxy or account.timezone:
        return account.timezone
    страна, пояс = await геолокация(account.proxy)
    if not пояс:
        return None
    account.timezone = пояс
    logger.info(
        f"Аккаунт {account.login}: прокси в {страна or '?'}, часовой пояс — {пояс}"
    )
    await session.commit()
    return пояс
