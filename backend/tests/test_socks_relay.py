"""Переходник HTTP → SOCKS5 (ТЗ 3.2).

Проверяем против собственного крошечного SOCKS5-сервера: настоящий прокси
здесь не нужен, а рукопожатие с авторизацией по RFC 1928/1929 воспроизводится
целиком.
"""

import socket
import socketserver
import struct
import threading

import pytest

from app.services import socks_relay
from app.services.socks_relay import RelayError, SocksRelay, Upstream

USER = "логин-байты-длиннее-символов"
PASSWORD = "секрет:с:двоеточиями"


class _FakeSocks(socketserver.ThreadingTCPServer):
    """SOCKS5, который вместо туннеля отдаёт заранее заданный ответ."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *, require_auth: bool = True, reply: int = 0x00) -> None:
        super().__init__(("127.0.0.1", 0), _FakeSocksHandler)
        self.require_auth = require_auth
        self.reply = reply
        self.seen_credentials: tuple[str, str] | None = None
        self.seen_target: tuple[str, int] | None = None

    @property
    def address(self) -> tuple[str, int]:
        return self.server_address[0], self.server_address[1]

    def handle_error(self, request: object, client_address: object) -> None:
        pass


class _FakeSocksHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        server: _FakeSocks = self.server  # type: ignore[assignment]
        sock = self.request

        version, count = sock.recv(2)
        assert version == 0x05
        methods = sock.recv(count)

        if server.require_auth:
            if 0x02 not in methods:
                sock.sendall(bytes([0x05, 0xFF]))
                return
            sock.sendall(bytes([0x05, 0x02]))
            sock.recv(1)  # версия подпротокола
            user = sock.recv(sock.recv(1)[0]).decode()
            secret = sock.recv(sock.recv(1)[0]).decode()
            server.seen_credentials = (user, secret)
            sock.sendall(bytes([0x01, 0x00]))
        else:
            sock.sendall(bytes([0x05, 0x00]))

        header = sock.recv(4)
        assert header[1] == 0x01 and header[3] == 0x03
        host = sock.recv(sock.recv(1)[0]).decode()
        port = struct.unpack("!H", sock.recv(2))[0]
        server.seen_target = (host, port)

        sock.sendall(bytes([0x05, server.reply, 0x00, 0x01]) + b"\x00\x00\x00\x00" + b"\x00\x00")
        if server.reply != 0x00:
            return

        # Дальше притворяемся сайтом: отвечаем на всё одинаково.
        received = sock.recv(65536)
        if received.startswith(b"GET"):
            sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        else:
            sock.sendall("ЭХО:".encode() + received)


@pytest.fixture
def fake_socks():
    servers: list[_FakeSocks] = []

    def make(**kwargs) -> _FakeSocks:
        server = _FakeSocks(**kwargs)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server

    yield make
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def relay():
    started: list[SocksRelay] = []

    def make(server: _FakeSocks, **kwargs) -> tuple[SocksRelay, str, int]:
        host, port = server.address
        instance = SocksRelay(Upstream(host=host, port=port, **kwargs))
        address = instance.start()
        started.append(instance)
        _, _, host_port = address.partition("://")
        relay_host, _, relay_port = host_port.rpartition(":")
        return instance, relay_host, int(relay_port)

    yield make
    for instance in started:
        instance.stop()


def _connect(host: str, port: int) -> socket.socket:
    sock = socket.create_connection((host, port), timeout=10)
    sock.settimeout(10)
    return sock


# ── needs_relay ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "settings_dict, expected",
    [
        (None, False),
        ({}, False),
        ({"server": "http://1.2.3.4:8080"}, False),
        ({"server": "http://1.2.3.4:8080", "username": "u", "password": "p"}, False),
        ({"server": "socks5://1.2.3.4:1080"}, False),
        ({"server": "socks5://1.2.3.4:1080", "username": "u", "password": "p"}, True),
        ({"server": "socks4://1.2.3.4:1080", "username": "u"}, True),
    ],
)
def test_needs_relay(settings_dict, expected):
    """Переходник нужен только для SOCKS с логином."""
    assert socks_relay.needs_relay(settings_dict) is expected


def test_upstream_from_requires_host_and_port():
    with pytest.raises(RelayError):
        socks_relay.upstream_from({"server": "socks5://"})


# ── Туннель ─────────────────────────────────────────────────────────────────


def test_connect_passes_credentials_and_target(fake_socks, relay):
    """CONNECT доходит до SOCKS5 вместе с логином, паролем и адресом."""
    server = fake_socks()
    _, host, port = relay(server, username=USER, password=PASSWORD)

    sock = _connect(host, port)
    sock.sendall(b"CONNECT www.instagram.com:443 HTTP/1.1\r\nHost: www.instagram.com:443\r\n\r\n")
    answer = sock.recv(1024)
    sock.close()

    assert answer.startswith(b"HTTP/1.1 200")
    assert server.seen_credentials == (USER, PASSWORD)
    assert server.seen_target == ("www.instagram.com", 443)


def test_connect_tunnel_carries_bytes(fake_socks, relay):
    """После ответа 200 соединение становится прозрачным."""
    server = fake_socks()
    _, host, port = relay(server, username="u", password="p")

    sock = _connect(host, port)
    sock.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
    assert sock.recv(1024).startswith(b"HTTP/1.1 200")

    sock.sendall(b"tls-hello")
    assert sock.recv(1024) == "ЭХО:".encode() + b"tls-hello"
    sock.close()


def test_plain_http_rewrites_request_line(fake_socks, relay):
    """Обычный HTTP: абсолютный адрес превращается в путь, служебные
    заголовки не уезжают дальше."""
    server = fake_socks()
    _, host, port = relay(server, username="u", password="p")

    sock = _connect(host, port)
    sock.sendall(
        b"GET http://example.com/feed?page=2 HTTP/1.1\r\n"
        b"Host: example.com\r\n"
        b"Proxy-Connection: keep-alive\r\n"
        b"Proxy-Authorization: Basic xxx\r\n\r\n"
    )
    sock.recv(1024)
    sock.close()

    assert server.seen_target == ("example.com", 80)


def test_plain_http_forwards_clean_headers(fake_socks, relay):
    """Прокси-заголовки вырезаются, остальные доходят как есть."""
    server = fake_socks(require_auth=False)
    _, host, port = relay(server)

    sock = _connect(host, port)
    sock.sendall(
        b"POST http://example.com/upload HTTP/1.1\r\n"
        b"Host: example.com\r\n"
        b"Proxy-Connection: keep-alive\r\n"
        b"X-Marker: 1\r\n\r\n" + "тело".encode()
    )
    echoed = sock.recv(65536)
    sock.close()

    assert b"POST /upload HTTP/1.1" in echoed
    assert b"X-Marker: 1" in echoed
    assert b"Proxy-Connection" not in echoed
    assert "тело".encode() in echoed


def test_upstream_refusal_becomes_502(fake_socks, relay):
    """Отказ SOCKS5 браузер видит как 502, а не как обрыв."""
    server = fake_socks(reply=0x05)
    _, host, port = relay(server, username="u", password="p")

    sock = _connect(host, port)
    sock.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
    answer = sock.recv(1024)
    sock.close()

    assert answer.startswith(b"HTTP/1.1 502")


def test_wrong_credentials_rejected(fake_socks):
    """Сервер, требующий пароль, не пускает без него."""
    server = fake_socks()
    host, port = server.address

    with pytest.raises(RelayError, match="способы авторизации"):
        socks_relay.open_tunnel(Upstream(host=host, port=port), "example.com", 443)


def test_dead_upstream_reported(relay):
    """Недоступный прокси называется по имени."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]

    with pytest.raises(RelayError, match="не отвечает"):
        socks_relay.open_tunnel(
            Upstream(host="127.0.0.1", port=dead_port, username="u", password="p"),
            "example.com",
            443,
        )


def test_stop_closes_listener(fake_socks):
    """После stop() порт освобождается и подключиться уже нельзя."""
    server = fake_socks()
    host, port = server.address
    instance = SocksRelay(Upstream(host=host, port=port, username="u", password="p"))
    address = instance.start()
    relay_port = int(address.rpartition(":")[2])
    instance.stop()

    with pytest.raises(OSError):
        _connect("127.0.0.1", relay_port)
