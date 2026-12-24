"""Локальный HTTP-прокси поверх SOCKS5 с авторизацией (ТЗ 3.2).

Chromium не умеет логин и пароль для SOCKS5: Playwright даже не запускает
браузер с таким адресом, а сразу отвечает «Browser does not support socks5
proxy authentication». Провайдеры при этом раздают в основном такие прокси.

Поэтому на время сессии поднимаем на 127.0.0.1 крошечный HTTP-прокси без
пароля. Браузер ходит в него, а он уже здоровается с SOCKS5, передаёт логин с
паролем и просто переливает байты. Снаружи ничего не видно: слушаем только
петлевой адрес, порт выбирает система, живёт всё ровно столько же, сколько
браузер.

Имена хостов резолвит сам SOCKS-сервер (ATYP=domain, то есть поведение
socks5h) — иначе DNS-запросы уходили бы с адреса сервера и выдавали настоящее
местоположение.
"""

import socket
import socketserver
import struct
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.core.logging import logger

MODULE = "socks"

_VERSION = 0x05
_AUTH_NONE = 0x00
_AUTH_USERPASS = 0x02
_AUTH_REJECT = 0xFF
_CMD_CONNECT = 0x01
_ATYP_IPV4 = 0x01
_ATYP_DOMAIN = 0x03
_ATYP_IPV6 = 0x04

# Сколько ждать SOCKS-сервер на этапе рукопожатия. Дальше таймаутами
# распоряжается браузер: у него свои ожидания на каждый запрос.
_HANDSHAKE_TIMEOUT = 30.0
_CHUNK = 64 * 1024
_MAX_HEAD = 256 * 1024

_REPLY_ERRORS = {
    0x01: "общий сбой SOCKS-сервера",
    0x02: "соединение запрещено правилами",
    0x03: "сеть недоступна",
    0x04: "хост недоступен",
    0x05: "соединение отклонено",
    0x06: "истекло время жизни пакета",
    0x07: "команда не поддерживается",
    0x08: "тип адреса не поддерживается",
}

# Заголовки, адресованные самому прокси: дальше по туннелю они не нужны.
_HOP_BY_HOP = (b"proxy-connection", b"proxy-authorization")


class RelayError(RuntimeError):
    """Не получилось построить туннель через SOCKS5."""


@dataclass(frozen=True)
class Upstream:
    """Вышестоящий SOCKS5-прокси."""

    host: str
    port: int
    username: str = ""
    password: str = ""


def needs_relay(proxy_settings: dict | None) -> bool:
    """Нужен ли переходник для таких настроек Playwright.

    Только для SOCKS с логином: SOCKS без пароля и обычный HTTP-прокси (в том
    числе с паролем) Chromium тянет сам.
    """
    if not proxy_settings:
        return False
    server = str(proxy_settings.get("server", ""))
    return server.startswith("socks") and bool(proxy_settings.get("username"))


def upstream_from(proxy_settings: dict) -> Upstream:
    parts = urlsplit(str(proxy_settings.get("server", "")))
    if not parts.hostname or not parts.port:
        raise RelayError("В адресе прокси нет хоста или порта")
    return Upstream(
        host=parts.hostname,
        port=parts.port,
        username=str(proxy_settings.get("username") or ""),
        password=str(proxy_settings.get("password") or ""),
    )


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise RelayError("SOCKS-сервер закрыл соединение во время рукопожатия")
        data += chunk
    return data


def _authenticate(sock: socket.socket, upstream: Upstream) -> None:
    methods = [_AUTH_NONE, _AUTH_USERPASS] if upstream.username else [_AUTH_NONE]
    sock.sendall(bytes([_VERSION, len(methods)] + methods))

    _, method = _recv_exact(sock, 2)
    if method == _AUTH_REJECT:
        raise RelayError("Прокси отверг предложенные способы авторизации")
    if method == _AUTH_NONE:
        return
    if method != _AUTH_USERPASS:
        raise RelayError(f"Прокси предложил неизвестный способ авторизации {method:#04x}")

    user = upstream.username.encode()
    secret = upstream.password.encode()
    if len(user) > 255 or len(secret) > 255:
        raise RelayError("Логин или пароль длиннее 255 байт — SOCKS5 такое не передаёт")
    sock.sendall(bytes([0x01, len(user)]) + user + bytes([len(secret)]) + secret)
    _, status = _recv_exact(sock, 2)
    if status != 0x00:
        raise RelayError("Прокси не принял логин или пароль")


def _read_bound_address(sock: socket.socket, atyp: int) -> None:
    """Вычитать адрес привязки из ответа.

    Он не нужен, но остаться в потоке не должен: иначе уедет браузеру мусором
    в начале ответа.
    """
    if atyp == _ATYP_IPV4:
        _recv_exact(sock, 4)
    elif atyp == _ATYP_DOMAIN:
        _recv_exact(sock, _recv_exact(sock, 1)[0])
    elif atyp == _ATYP_IPV6:
        _recv_exact(sock, 16)
    else:
        raise RelayError(f"Прокси вернул неизвестный тип адреса {atyp:#04x}")
    _recv_exact(sock, 2)


def open_tunnel(
    upstream: Upstream, host: str, port: int, timeout: float | None = None
) -> socket.socket:
    """Соединиться с SOCKS5 и попросить туннель до host:port.

    `timeout` задаётся, когда рукопожатие идёт ради проверки, а не ради
    работы. Обычные 30 секунд там неуместны: у HTTP-прокси порт открыт, но на
    приветствие SOCKS он не отвечает, и проба честно ждёт полминуты. При
    сохранении карточки аккаунта это выглядит зависшей формой.
    """
    срок = _HANDSHAKE_TIMEOUT if timeout is None else timeout
    try:
        sock = socket.create_connection((upstream.host, upstream.port), срок)
    except OSError as e:
        raise RelayError(f"Прокси {upstream.host}:{upstream.port} не отвечает: {e}") from e

    try:
        sock.settimeout(срок)
        _authenticate(sock, upstream)

        name = host.encode("idna") if not host.isascii() else host.encode()
        if not name or len(name) > 255:
            raise RelayError(f"Не передать имя хоста: {host}")
        sock.sendall(
            bytes([_VERSION, _CMD_CONNECT, 0x00, _ATYP_DOMAIN, len(name)])
            + name
            + struct.pack("!H", port)
        )

        reply = _recv_exact(sock, 4)
        if reply[1] != 0x00:
            reason = _REPLY_ERRORS.get(reply[1], f"код {reply[1]:#04x}")
            raise RelayError(f"Прокси не открыл туннель до {host}:{port} — {reason}")
        _read_bound_address(sock, reply[3])
    except Exception:
        sock.close()
        raise

    sock.settimeout(None)
    return sock


def _pump(src: socket.socket, dst: socket.socket) -> None:
    """Переливать байты, пока источник не иссякнет."""
    try:
        while True:
            data = src.recv(_CHUNK)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _read_head(sock: socket.socket) -> tuple[bytes, bytes]:
    """Прочитать заголовки запроса. Возвращает (заголовки, хвост тела)."""
    buffer = b""
    while b"\r\n\r\n" not in buffer:
        chunk = sock.recv(_CHUNK)
        if not chunk:
            raise RelayError("Браузер закрыл соединение, не дослав запрос")
        buffer += chunk
        if len(buffer) > _MAX_HEAD:
            raise RelayError("Слишком длинные заголовки запроса")
    head, _, tail = buffer.partition(b"\r\n\r\n")
    return head, tail


def _without_proxy_headers(raw_headers: bytes) -> bytes:
    kept = [
        line
        for line in raw_headers.split(b"\r\n")
        if line and line.split(b":", 1)[0].strip().lower() not in _HOP_BY_HOP
    ]
    return b"\r\n".join(kept)


class _Handler(socketserver.BaseRequestHandler):
    """Один запрос браузера: CONNECT для HTTPS, обычный метод для HTTP."""

    def handle(self) -> None:
        server: _RelayServer = self.server  # type: ignore[assignment]
        client = self.request
        tunnel: socket.socket | None = None
        try:
            head, tail = _read_head(client)
            request_line, _, raw_headers = head.partition(b"\r\n")
            try:
                method, target, version = request_line.decode("latin-1").split(" ", 2)
            except ValueError:
                raise RelayError("Непонятная строка запроса от браузера") from None

            if method.upper() == "CONNECT":
                tunnel = self._connect_tunnel(server, target)
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if tail:
                    tunnel.sendall(tail)
            else:
                tunnel = self._plain_tunnel(server, method, target, version, raw_headers, tail)

            client.settimeout(None)
            upward = threading.Thread(
                target=_pump, args=(client, tunnel), daemon=True, name="socks-relay-up"
            )
            upward.start()
            _pump(tunnel, client)
            upward.join(timeout=5)
        except RelayError as e:
            server.log.warning(f"Туннель не построен: {e}")
            self._say_bad_gateway(client)
        except OSError:
            pass
        finally:
            if tunnel is not None:
                server.forget(tunnel)
                try:
                    tunnel.close()
                except OSError:
                    pass

    @staticmethod
    def _connect_tunnel(server: "_RelayServer", target: str) -> socket.socket:
        host, _, port = target.rpartition(":")
        if not host or not port.isdigit():
            raise RelayError(f"Непонятный адрес в CONNECT: {target[:80]}")
        tunnel = open_tunnel(server.upstream, host, int(port))
        server.track(tunnel)
        return tunnel

    @staticmethod
    def _plain_tunnel(
        server: "_RelayServer",
        method: str,
        target: str,
        version: str,
        raw_headers: bytes,
        tail: bytes,
    ) -> socket.socket:
        """Обычный HTTP: адрес приходит целиком, дальше нужен только путь."""
        parts = urlsplit(target)
        if not parts.hostname:
            raise RelayError("В запросе нет адреса хоста")
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        tunnel = open_tunnel(server.upstream, parts.hostname, parts.port or 80)
        server.track(tunnel)
        rebuilt = f"{method} {path} {version}\r\n".encode("latin-1")
        tunnel.sendall(rebuilt + _without_proxy_headers(raw_headers) + b"\r\n\r\n" + tail)
        return tunnel

    @staticmethod
    def _say_bad_gateway(client: socket.socket) -> None:
        try:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
        except OSError:
            pass


class _RelayServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, upstream: Upstream) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.upstream = upstream
        self.log = logger.bind(module=MODULE)
        self._open: set[socket.socket] = set()
        self._guard = threading.Lock()

    def track(self, sock: socket.socket) -> None:
        with self._guard:
            self._open.add(sock)

    def forget(self, sock: socket.socket) -> None:
        with self._guard:
            self._open.discard(sock)

    def close_open(self) -> None:
        """Оборвать живые туннели, чтобы потоки не остались висеть."""
        with self._guard:
            open_sockets, self._open = list(self._open), set()
        for sock in open_sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def handle_error(self, request: object, client_address: object) -> None:
        # По умолчанию socketserver печатает трассировку в stderr мимо логов.
        self.log.debug("Соединение с браузером оборвалось")


class SocksRelay:
    """HTTP-прокси на 127.0.0.1, ведущий в SOCKS5 с авторизацией.

        relay = SocksRelay(upstream)
        settings = {"server": relay.start()}
        ...
        relay.stop()
    """

    def __init__(self, upstream: Upstream) -> None:
        self.upstream = upstream
        self._server: _RelayServer | None = None
        self._thread: threading.Thread | None = None
        self.log = logger.bind(module=MODULE)

    @classmethod
    def from_settings(cls, proxy_settings: dict) -> "SocksRelay":
        return cls(upstream_from(proxy_settings))

    def start(self) -> str:
        """Поднять переходник. Возвращает адрес для Playwright."""
        self._server = _RelayServer(self.upstream)
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True, name="socks-relay"
        )
        try:
            self._thread.start()
        except BaseException:
            # shutdown() waits for serve_forever(), which has not started here.
            self._server.server_close()
            self._server = self._thread = None
            raise
        host, port = self._server.server_address[:2]
        address = f"http://{host}:{port}"
        self.log.info(
            f"Переходник к SOCKS5 {self.upstream.host}:{self.upstream.port} слушает {address}"
        )
        return address

    def stop(self) -> None:
        if self._server is None:
            return
        self._server.close_open()
        # A failed Thread.start() or an unstarted relay must not hold the global
        # browser lock forever and exhaust the worker's shared executor.
        if self._thread is not None and self._thread.is_alive():
            self._server.shutdown()
        self._server.server_close()
        if self._thread is not None and self._thread.ident is not None:
            self._thread.join(timeout=5)
        self._server = self._thread = None

    def __enter__(self) -> str:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()
