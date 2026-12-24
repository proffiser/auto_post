"""Разбор адреса прокси (ТЗ 3.2).

Провайдеры выдают адреса в разном виде: кто-то ссылкой со схемой, кто-то
строкой `хост:порт:логин:пароль`, кто-то без пароля вовсе. Заставлять
пользователя переписывать это руками — лишний повод ошибиться, поэтому
принимаем все ходовые формы и приводим к одному виду:

    scheme://логин:пароль@хост:порт

Именно он хранится в `accounts.proxy` и уходит в Playwright.
"""

import hashlib
import re

# Схемы, которые понимает Chromium. Остальные отклоняем: молча подставить
# http вместо непонятной схемы — значит отправить трафик не туда.
SCHEMES = ("http", "https", "socks4", "socks5", "socks5h")
# Без схемы считаем http: так отдаёт большинство провайдеров, а socks
# в их выгрузках всегда помечен явно.
DEFAULT_SCHEME = "http"

_HOST = re.compile(r"^[A-Za-z0-9._-]+$")


class ProxyFormatError(ValueError):
    """Строку не удалось разобрать. Текст показывается пользователю."""


def normalize(raw: str | None) -> str | None:
    """Привести адрес к каноническому виду. Пустая строка → None.

    Понимает:
    * `socks5://user:pass@host:port` — канонический вид;
    * `http://host:port` — без пароля;
    * `host:port` — без схемы и пароля;
    * `host:port:user:pass` — выгрузка провайдера;
    * `user:pass@host:port` — без схемы.
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None

    scheme = DEFAULT_SCHEME
    rest = text
    if "://" in text:
        scheme, rest = text.split("://", 1)
        scheme = scheme.strip().lower()
        if scheme not in SCHEMES:
            raise ProxyFormatError(
                f"Неизвестный протокол «{scheme}». Допустимые: {', '.join(SCHEMES)}"
            )
        rest = rest.strip()

    if not rest:
        raise ProxyFormatError("Не указан адрес прокси")

    if "@" in rest:
        credentials, _, host_port = rest.rpartition("@")
        user, _, password = credentials.partition(":")
    else:
        # Пароль может содержать двоеточие, поэтому режем ровно на четыре части
        # и всё, что осталось, считаем паролем.
        parts = rest.split(":", 3)
        if len(parts) == 4:
            host, port, user, password = parts
            host_port = f"{host}:{port}"
        elif len(parts) == 2:
            host_port, user, password = rest, "", ""
        else:
            raise ProxyFormatError(
                "Не разобрать адрес. Ожидается host:port, host:port:логин:пароль "
                "или протокол://логин:пароль@host:port"
            )

    host, _, port = host_port.rpartition(":")
    if not host or not port:
        raise ProxyFormatError("Укажите хост и порт, например 187.126.33.120:64305")
    if not _HOST.match(host):
        raise ProxyFormatError(f"Похоже, «{host}» — не адрес хоста")
    if not port.isdigit() or not (1 <= int(port) <= 65535):
        raise ProxyFormatError(f"Порт «{port}» должен быть числом от 1 до 65535")

    if user and password:
        return f"{scheme}://{user}:{password}@{host}:{port}"
    if user:
        return f"{scheme}://{user}@{host}:{port}"
    return f"{scheme}://{host}:{port}"


def identity(raw: str | None) -> str | None:
    """Ключ совпадения прокси без протокола: один адрес бывает записан как HTTP
    или SOCKS5 до определения схемы. Учётные данные различают разные прокси
    одного провайдера; ключ наружу не отдаём, поскольку он содержит пароль.
    """
    canonical = normalize(raw)
    if canonical is None:
        return None
    rest = canonical.partition("://")[2]
    credentials, separator, host_port = rest.rpartition("@")
    if not separator:
        host_port = rest
    host, _, port = host_port.rpartition(":")
    endpoint = f"{host.lower()}:{int(port)}"
    return f"{credentials}@{endpoint}" if separator else endpoint


def fingerprint(raw: str | None) -> str | None:
    """Отпечаток для истории привязок без повторного хранения пароля прокси."""
    key = identity(raw)
    return hashlib.sha256(key.encode("utf-8")).hexdigest() if key else None


def describe(proxy: str | None) -> str:
    """Короткое описание для интерфейса — без пароля.

    Строку сначала приводим к каноническому виду. Раньше разбиралась только
    запись `схема://логин:пароль@хост:порт`, а форматов у провайдеров
    несколько: выгрузка вида `хост:порт:логин:пароль` не содержит ни `://`,
    ни `@`, проваливалась мимо разбора — и функция возвращала исходную
    строку целиком, вместе с паролем. Ровно то, чего она должна не допускать.
    """
    if not proxy or not proxy.strip():
        return "нет"
    try:
        raw = normalize(proxy) or ""
    except ProxyFormatError:
        # Разобрать не вышло — о содержимом молчим: в нём может быть пароль.
        return "адрес не разобрать"
    if not raw:
        return "нет"
    scheme, _, rest = raw.partition("://")
    host_port = rest.rpartition("@")[2] if "@" in rest else rest
    return f"{scheme}://{host_port}" + (" (с паролем)" if "@" in rest else "")
