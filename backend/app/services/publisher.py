"""`SocialMediaPublisher` — публикация в Instagram через Playwright (ТЗ 3.1-3.2).

Сценарий перенесён из `instagram_bridge.py` + `instagram_uploader.py`
(insta_auto_men): вход с 2FA, persistent-профиль на аккаунт, прокси, случайные
паузы, восстановление результата через профиль после зависшего интерфейса.
Код новый — там был Selenium, здесь Playwright, — а логика та же.

**Почему синхронный Playwright.** Асинхронный запускает браузер через
`asyncio.create_subprocess_exec`, а он на Windows работает только на
ProactorEventLoop — том самом, на котором отказывается работать psycopg
(см. `run.py`). Синхронный API от политики цикла не зависит, поэтому вся сессия
браузера живёт в отдельном потоке, а наружу торчит одна корутина `publish()`.
Заодно граница получилась честнее: поток занят браузером от логина до
публикации и ничего не делит с обработчиками запросов.

**Вход мобильный, публикация десктопная.** Сессия начинается в мобильной
эмуляции и после входа переводится в десктоп (`device_emulation`). Причина
двусторонняя: десктопную форму входа Instagram отклоняет, не проверяя пароль,
а создавать публикации умеет только десктопная версия — в мобильной вебе меню
«+» не предлагает Reels. Ровно так же делал исходный проект.

Ещё одно осознанное отступление от буквы ТЗ: **отпечаток постоянный для
аккаунта**, а не случайный на каждый запуск. Браузер, который каждый раз
приходит с новым разрешением экрана, выглядит подозрительнее стабильного.

Graph API (ТЗ 3.1 «приоритетно для бизнес-аккаунтов») не реализован: он требует
токена приложения и id бизнес-аккаунта, а таких полей в схеме ТЗ 1.1 нет.
Точка расширения — функция `publish()`. Подробности в README.
"""

import asyncio
import hashlib
import os
import random
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import TracebackType
from urllib.parse import urlparse

import yaml
from loguru import logger
from playwright.sync_api import (
    BrowserContext,
    Error as PlaywrightError,
    Locator,
    Page,
    sync_playwright,
)

from app.core.config import settings
from app.services import device_emulation, proxies, socks_relay
from app.services.cookies import КЛЮЧЕВАЯ_КУКА

MODULE = "posting"

# Адреса, куда Instagram уводит вместо интерфейса, когда что-то заподозрил.
# Их нужно узнавать по URL: разметки там нет, и поиск обычных элементов
# заканчивается сообщением вроде «кнопка не найдена» — то есть жалобой не на
# ту причину.
CHALLENGE_PATHS = (
    "/accounts/scraping_warning",
    "/challenge",
    "/accounts/suspended",
    "/accounts/disabled",
)

# Ограничения, о которых площадка сообщает ТЕКСТОМ на обычной странице, не
# уводя на отдельный адрес. Проверка по пути их не видит вовсе — приём взят
# из `insta_auto_men/logs/warmup_session.py`, где он ловил запрет действий
# в момент появления.
BLOCK_TEXTS = (
    "try again later",
    "попробуйте позже",
    "please wait a few",
    "подождите несколько",
    "we restrict certain activity",
    "action blocked",
    "действие заблокировано",
)

def _алфавит(подпись: str) -> str:
    """Коды символов короткой подписи — для отчёта о промахе селектора.

    Русское «ОК» набрано кириллицей, английское «OK» — латиницей, и в журнале
    они выглядят одинаково. 14.09.2026 на этом потеряли заход: селектор искал
    латинское написание, отчёт показывал «OK», и промах читался как «кнопки
    нет». Коды разводят их сразу.

    Только для коротких подписей: у длинных разночтения такой цены не имеют,
    а строку отчёта они бы раздули.
    """
    if not подпись or len(подпись) > 4:
        return ""
    return "[" + " ".join(f"U+{ord(c):04X}" for c in подпись) + "]"


# Сколько раз пробуем выставить кадрирование. Модалка «Подробнее о видео
# Reels» всплывает с задержкой, уже после того как экран кадрирования на
# месте, поэтому одной попытки не хватает: см. `_choose_aspect_ratio`.
КРУГОВ_КАДРИРОВАНИЯ = 3

SELECTORS_PATH = Path(__file__).with_name("selectors.yaml")

# Браузерные сессии идут по одной: параллельные Chromium съедают память, а
# исходный проект по той же причине держал общий замок на драйвер.
_browser_lock = threading.Lock()

# Аргументы запуска браузера, общие для всех площадок.
#
# `AutomationControlled` — снимает `navigator.webdriver` на уровне сборки.
#
# WebRTC — про утечку настоящего адреса. Браузер ходит через `--proxy-server`,
# но WebRTC работает по UDP, и прокси он не обязан уважать: STUN-запрос уходит
# напрямую и отдаёт адрес сервера. Прокси у каждого аккаунта свой, а настоящий
# адрес — один на всех, то есть утечка склеивает аккаунты между собой надёжнее
# любого отпечатка. Политика `disable_non_proxied_udp` запрещает UDP в обход
# прокси; сам `RTCPeerConnection` при этом остаётся на месте — его отсутствие
# было бы отдельной меткой.
# Насколько растягиваются технические паузы между шагами публикации.
РАЗБРОС_ПАУЗЫ = 0.4

# Скорость набора в полях входа, миллисекунды на знак. Диапазон человеческий:
# быстрый набор — около 60 мс, задумчивый — около 200.
ЗНАК_МИН_МС = 55.0
ЗНАК_МАКС_МС = 190.0
ШАНС_ЗАДУМАТЬСЯ = 0.08

АРГУМЕНТЫ_ЗАПУСКА = [
    "--disable-blink-features=AutomationControlled",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--enforce-webrtc-ip-permission-check",
]

# Десктопные отпечатки: пара «заготовка UA + вьюпорт», выбирается по id
# аккаунта. Версия в заготовке не прописана — её подставляет настоящий браузер
# (`device_emulation.версия_для_ua`). Раньше здесь стояли 131 и 130, а работал
# Chrome 153: разные аккаунты врали про версию по-разному, и это не добавляло
# разнообразия, а добавляло по две несостыковки на каждый отпечаток.
FINGERPRINTS: tuple[tuple[str, int, int], ...] = (
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{версия} Safari/537.36",
        1440, 900,
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{версия} Safari/537.36",
        1536, 864,
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/{версия} Safari/537.36",
        1512, 982,
    ),
)


class ErrorKind(str, Enum):
    """Как обрабатывать сбой — по таблице из ТЗ 3.3."""

    auth = "auth"            # логин/пароль не подошли
    challenge = "challenge"  # капча, чекпоинт, подтверждение личности
    banned = "banned"        # аккаунт отключён площадкой
    rejected = "rejected"    # площадка отказалась принимать файл
    timeout = "timeout"      # интерфейс не ответил вовремя
    unknown = "unknown"


class ОтмененоПользователем(Exception):
    """Сеанс ручного входа закрыт человеком, не дожидаясь срока."""


class PublishError(RuntimeError):
    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(slots=True)
class PublishResult:
    post_url: str | None = None
    # Публикация подтверждена не интерфейсом, а свежим постом в профиле.
    recovered: bool = False
    # Файл площадка приняла, но публичной страницы у ролика ещё нет.
    #
    # Так бывает у TikTok: успех там подтверждается приростом числа строк в
    # студии, а в студию попадает и то, что лежит на проверке. Прирост
    # доказывает, что файл долетел, — не что ролик видно. Публикация с этим
    # признаком уходит в `pending_review`, а не в `published`.
    ждёт_проверки: bool = False
    # Номер публикации у сервиса, который её доставил. Заполняет ветка `api`:
    # по нему потом спрашивают, вышел ли ролик и какой у него адрес. У
    # браузерной ветки остаётся пустым — там публикацию никто не нумерует.
    внешний_id: str | None = None


@dataclass(slots=True)
class Account:
    """Данные аккаунта для публикации — уже расшифрованные."""

    id: str
    login: str
    password: str
    totp_secret: str | None = None
    proxy: str | None = None
    session_data: dict | None = field(default=None)
    # Идентификатор аккаунта в Postmypost. Браузерной ветке не нужен, но
    # данные аккаунта одни на обе — отдельного датакласса под это не заводим.
    external_ref: str | None = None
    # Часовой пояс браузера. Пусто — выберем по хешу id, но такой выбор идёт
    # вразрез с прокси, а несовпадение пояса с геолокацией адреса площадке
    # ничего не стоит заметить.
    timezone: str | None = None
    vmos_pad_code: str | None = None
    post_id: int | None = None


def load_selectors(platform: str = "instagram") -> dict:
    data = yaml.safe_load(SELECTORS_PATH.read_text(encoding="utf-8")) or {}
    if platform not in data:
        raise KeyError(f"В selectors.yaml нет секции {platform}")
    return data[platform]


def parse_proxy(proxy: str | None) -> dict | None:
    """Адрес прокси → настройки Playwright.

    Строку сначала приводим к каноническому виду: в базе может лежать запись,
    сохранённая до того, как разбор форматов появился.
    """
    if not proxy or not proxy.strip():
        return None
    try:
        raw = proxies.normalize(proxy) or ""
    except proxies.ProxyFormatError as e:
        raise PublishError(ErrorKind.unknown, f"Адрес прокси не разобрать: {e}") from e
    if not raw:
        return None
    parsed = urlparse(raw)
    if not parsed.hostname:
        raise PublishError(ErrorKind.unknown, f"Не разобрать адрес прокси: {proxy}")

    server = f"{parsed.scheme}://{parsed.hostname}"
    if parsed.port:
        server = f"{server}:{parsed.port}"
    result: dict = {"server": server}
    if parsed.username:
        result["username"] = parsed.username
    if parsed.password:
        result["password"] = parsed.password
    return result


_MULTIPLIERS = {"k": 1_000, "к": 1_000, "m": 1_000_000, "м": 1_000_000, "тыс": 1_000, "млн": 1_000_000}


def parse_count(raw: str | None) -> int | None:
    """«12,3K», «1 234», «5.6 млн» → число. Не разобрали — None."""
    if not raw:
        return None
    # Instagram разделяет разряды неразрывным пробелом — приводим к обычному.
    text = raw.strip().lower().replace("\u00a0", " ")
    match = re.search(r"(\d[\d\s.,]*)\s*(k|к|m|м|тыс|млн)?", text)
    if not match:
        return None

    number, suffix = match.group(1), match.group(2)
    number = number.strip().replace(" ", "")
    if suffix:
        # У сокращений разделитель дробный: 12,3K → 12.3 тысячи.
        number = number.replace(",", ".")
        try:
            return int(float(number) * _MULTIPLIERS[suffix])
        except ValueError:
            return None

    number = number.replace(",", "").replace(".", "")
    return int(number) if number.isdigit() else None


def parse_post_meta_counts(raw: str | None) -> dict[str, int]:
    """Лайки и комментарии из description страницы Instagram, включая нули."""
    if not raw:
        return {}
    match = re.search(
        r"([\d][\d,\s]*)\s+likes?,\s*([\d][\d,\s]*)\s+comments?\b",
        raw,
        flags=re.IGNORECASE,
    )
    if not match:
        return {}
    likes = parse_count(match.group(1))
    comments = parse_count(match.group(2))
    if likes is None or comments is None:
        return {}
    return {"likes": likes, "comments": comments}


def _снять_замок_профиля(profile_dir: Path, log) -> None:
    """Убрать замок Chrome, оставшийся от прошлого запуска.

    Профили живут на томе и переживают пересоздание контейнера, а имя хоста у
    контейнера каждый раз новое. Chrome пишет в `SingletonLock` имя хоста и
    pid, при старте сверяет их — и, увидев чужой хост, отказывается открывать
    профиль: «The profile appears to be in use by another Google Chrome
    process on another computer». Браузер просто не запускается, а Playwright
    сообщает лишь «Target page, context or browser has been closed».

    14.09.2026 из-за этого встали и публикация, и ручной вход — после каждого
    перезапуска воркера.

    Снимать безопасно: браузер у нас один на процесс (`_browser_lock`), и
    живого владельца у этого замка быть не может. Chrome заведёт файлы заново.
    """
    for имя in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        путь = profile_dir / имя
        try:
            # `is_symlink`, а не `exists`: это символические ссылки, и
            # `exists()` у битой ссылки отвечает False.
            if путь.is_symlink() or путь.exists():
                путь.unlink()
                log.info(f"Снят замок профиля: {имя}")
        except OSError as e:
            log.warning(f"Не снять замок профиля {имя}: {e}")


def годная_сессия(состояние: dict | None) -> bool:
    """Есть ли в снимке ключевая кука с непустым значением.

    Нужна перед записью в `accounts.session_data`. Раньше записывали без
    разбора: `session_data = session_state or account.session_data`, а снимок
    пустым не бывает никогда — в нём всегда есть гостевые куки. Поэтому стоило
    площадке сбросить вход, как поверх живой сессии ложились её обломки, и
    разовый сброс превращался в мёртвый аккаунт навсегда: дальше все задачи
    видели «сохранённой сессии нет» и лечилось это только ручным входом.

    Так 21.09.2026 умер `sfjbctyiewa`: в базе 11 кук, `sessionid` среди них
    нет. Пустое значение считаем отсутствием — гашение куки площадка делает
    именно так, присылая её пустой.
    """
    куки = (состояние or {}).get("cookies") or []
    return any(
        c.get("name") == КЛЮЧЕВАЯ_КУКА and str(c.get("value") or "").strip() for c in куки
    )


def fingerprint_for(account_id: str) -> tuple[str, int, int]:
    digest = hashlib.sha256(account_id.encode("utf-8")).digest()
    return FINGERPRINTS[digest[0] % len(FINGERPRINTS)]


def _prepare_loop_policy() -> object | None:
    """Windows: временно вернуть ProactorEventLoop.

    Playwright запускает браузер дочерним процессом, а это на Windows умеет
    только Proactor. Приложение же работает на Selector — иначе не работает
    psycopg (см. `run.py`). Политика глобальная, поэтому подменяем её ровно на
    время создания цикла Playwright и держим при этом общий замок. На Linux,
    где и живёт сервис `poster` из ТЗ 7.2, ничего этого не нужно.
    """
    if sys.platform != "win32":
        return None
    previous = asyncio.get_event_loop_policy()
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    return previous


def _restore_loop_policy(previous: object | None) -> None:
    if previous is not None:
        asyncio.set_event_loop_policy(previous)  # type: ignore[arg-type]


class SocialMediaPublisher:
    """Одна сессия браузера под один аккаунт. Синхронный класс.

    Использование:

        with SocialMediaPublisher(account) as publisher:
            publisher.login()
            result = publisher.upload_video(path, caption)

    Из асинхронного кода зовите `publish()` — она сама уводит работу в поток.
    """

    def __init__(
        self,
        account: Account,
        platform: str = "instagram",
        видимый_экран: str | None = None,
    ) -> None:
        """`видимый_экран` — номер X-дисплея вида «:99» для ручного входа.

        Задан — браузер запускается видимым и рисует на этот экран, который
        человек смотрит через VNC. Не задан — обычный headless, как всегда.
        """
        self.account = account
        self.видимый_экран = видимый_экран
        self.platform = platform
        self.selectors = load_selectors(platform)
        self.base_url = settings.instagram_base_url.rstrip("/")
        self.log = logger.bind(module=MODULE)

        self._playwright = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._holds_lock = False
        self._previous_policy: object | None = None
        self._relay: socks_relay.SocksRelay | None = None
        self._cdp = None
        self._is_mobile = False
        self._desktop = device_emulation.DesktopProfile(*fingerprint_for(account.id))
        self._mobile = device_emulation.mobile_for(account.id)
        # Часовой пояс — такая же часть отпечатка аккаунта, как UA и
        # разрешение, и должен быть известен до запуска браузера.
        # Пояс аккаунта, если его выяснили по прокси; иначе — по хешу id.
        self._timezone = account.timezone or device_emulation.timezone_for(account.id)

    # ── Жизненный цикл ──────────────────────────────────────────────────────

    def __enter__(self) -> "SocialMediaPublisher":
        self.start()
        return self

    def __exit__(self, exc_type, exc: BaseException | None, tb: TracebackType | None) -> None:
        self.close()

    def start(self) -> None:
        _browser_lock.acquire()
        self._holds_lock = True
        self._previous_policy = _prepare_loop_policy()
        try:
            self._launch()
        except BaseException:
            # Если запуск сорвался, `with` до __exit__ не доходит: Python не
            # зовёт его, когда упал __enter__. Без этой уборки замок и
            # подменённая политика цикла остались бы висеть, а все следующие
            # публикации встали бы намертво.
            self.close()
            raise

    def _параметры_запуска(self, profile_dir: Path) -> dict:
        """Общее для всех площадок: снять замок и решить про видимый экран.

        Отдельный метод, потому что `_launch` у каждой площадки свой, и эти
        две вещи в них уже разъезжались. 14.09.2026 у TikTok остался включён
        headless, и ручной вход показывал человеку чёрный экран: браузер
        рисовал в никуда. Снятие замка профиля туда тоже не попало.
        """
        _снять_замок_профиля(profile_dir, self.log)
        параметры: dict = {
            # На видимом экране headless выключаем принудительно: смысл
            # ручного входа в том, чтобы человек увидел окно.
            "headless": False if self.видимый_экран else settings.playwright_headless,
        }
        if self.видимый_экран:
            # DISPLAY передаём через `env`, а не через `os.environ`: в этом же
            # процессе крутятся публикации, и глобальная переменная сбила бы
            # им запуск.
            параметры["env"] = {**os.environ, "DISPLAY": self.видимый_экран}
        return параметры

    def _launch(self) -> None:
        self._desktop = device_emulation.DesktopProfile(*fingerprint_for(self.account.id))
        self._mobile = device_emulation.mobile_for(self.account.id)
        profile_dir = settings.browser_profiles_path / self.account.id
        profile_dir.mkdir(parents=True, exist_ok=True)

        self._playwright = sync_playwright().start()
        # Сессия начинается в мобильной эмуляции: десктопный вход Instagram
        # отклоняет (см. device_emulation). После входа переходим в десктоп —
        # создавать публикации умеет только он.
        # channel=chrome — не прихоть: встроенный Chromium собран без H.264 и
        # AAC, и Instagram отвергает любой ролик ещё на выборе файла.
        канал = settings.playwright_channel.strip()
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            proxy=self._browser_proxy(),
            args=АРГУМЕНТЫ_ЗАПУСКА,
            **self._параметры_запуска(profile_dir),
            **({"channel": канал} if канал else {}),
            **device_emulation.mobile_context_options(self._mobile),
        )
        self._context.set_default_timeout(30_000)
        self._context.add_init_script(
            device_emulation.antidetect_script(
                self._mobile, self._desktop, device_emulation.семя_для(self.account.id)
            )
        )

        cookies = (self.account.session_data or {}).get("cookies")
        if cookies:
            # Профиль мог не переехать вместе с базой — тогда куки из БД
            # избавляют от лишнего логина.
            try:
                self._context.add_cookies(cookies)
            except PlaywrightError as e:
                self.log.warning(f"Не удалось восстановить куки аккаунта: {e}")

        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()

        # Client Hints и метрики экрана контекст сам не выравнивает: без этого
        # UA говорит про Android, а всё остальное остаётся десктопным, и такое
        # расхождение площадка режет.
        self._cdp = device_emulation.open_session(self._context, self._page)
        device_emulation.apply_mobile(self._cdp, self._mobile, timezone=self._timezone)
        self._is_mobile = True
        self._записать_отпечаток()

    def _записать_отпечаток(self) -> None:
        """Сказать в журнал, чем именно аккаунт вышел на площадку.

        Отпечаток нигде не записывался, и на вопрос «а с какого устройства ходил
        этот аккаунт» ответить было нечем: ни при проверке выкатки, ни при
        разборе, почему аккаунт срезали. Строчка одна на запуск браузера.

        Зовут из обоих `_launch`, и пишет она про тот вид, в котором сессия
        началась: инстаграмная стартует мобильной, тиктоковская сразу
        десктопной. Сначала строчка стояла только в инстаграмном и печатала
        телефон всегда — в тиктоковском её не было вовсе, и проверка выкатки
        показала пустоту. Ровно так же однажды разъехался headless.

        Версию берём после эмуляции: до неё она ещё значение по умолчанию,
        потому что спрашивают её у самого браузера.
        """
        общее = f"пояс {self._timezone}, Chrome {device_emulation.версия()}"
        if self._is_mobile:
            м = self._mobile
            чем = (
                f"{м.model} (Android {м.android}), {м.width}x{м.height}@{м.scale}, "
                f"{м.renderer}, ядер {м.cores}, память {м.memory}"
            )
        else:
            д = self._desktop
            чем = (
                f"{д.hints_platform}, {д.width}x{д.height}, {д.webgl[1]}, "
                f"ядер {д.cores}, память {д.memory}"
            )
        self.log.info(f"{self.account.login}: отпечаток — {чем}, {общее}")

    def _promote_to_desktop(self) -> None:
        """Перевести вошедшую сессию в десктопный режим.

        Куки переживают переключение сами — они принадлежат контексту, а не
        странице. Разметку Instagram выбирает по заголовкам запроса, поэтому
        после смены отпечатка страницу перезагружаем.
        """
        if not self._is_mobile or self._cdp is None:
            return
        device_emulation.apply_desktop(
            self._cdp, self.page, self._desktop, timezone=self._timezone
        )
        self._is_mobile = False
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        # Проверку узнаём сразу: дальше по коду её отсутствие разметки выглядит
        # как пропавшие элементы, и жалоба уходит не на ту причину.
        self._ensure_not_challenged()
        self._dismiss_dialogs()
        self.log.info(f"{self.account.login}: сессия переведена в десктопный режим")

    def _looks_logged_in(self, timeout: float) -> bool:
        """Вошли ли мы — по совокупности признаков, а не по одному.

        Признак ленты появляется не сразу: страница тяжёлая, а воркер в этот
        момент может молотить ffmpeg. Ждать её бесконечно нельзя, но и считать
        её отсутствие отказом — неверно: так рабочая сессия однажды была
        объявлена отвергнутой, после чего код пошёл искать форму входа,
        которой нет как раз потому, что мы уже вошли.

        Поэтому запасной признак — от обратного: кука на месте, а формы входа
        на странице нет.
        """
        if self._find("login", "logged_in_marker", timeout=timeout) is not None:
            return True
        return self._has_session_cookie() and self._find("login", "username_input") is None

    def _has_session_cookie(self) -> bool:
        """Есть ли признак входа. Смотрим куку, а не разметку.

        Разметка у мобильной и десктопной версий разная, а `sessionid` один и
        тот же — по нему видно, нужен вход или нет, ещё до переключения.
        """
        if self._context is None:
            return False
        return any(cookie["name"] == "sessionid" for cookie in self._context.cookies())

    def _browser_proxy(self) -> dict | None:
        """Настройки прокси для браузера, при необходимости через переходник.

        SOCKS5 с логином Chromium не поддерживает — Playwright отказывается
        запускаться. Для таких адресов поднимаем локальный HTTP-прокси, он
        авторизуется сам, а браузер видит обычный адрес без пароля.
        """
        proxy_settings = parse_proxy(self.account.proxy)
        if not socks_relay.needs_relay(proxy_settings):
            return proxy_settings

        assert proxy_settings is not None  # needs_relay уже это проверила
        try:
            self._relay = socks_relay.SocksRelay.from_settings(proxy_settings)
            return {"server": self._relay.start()}
        except (socks_relay.RelayError, OSError) as e:
            self._relay = None
            raise PublishError(
                ErrorKind.unknown, f"Не поднять переходник к SOCKS5-прокси: {e}"
            ) from e

    def close(self) -> None:
        try:
            try:
                if self._context is not None:
                    self._context.close()
            except Exception as e:  # noqa: BLE001 — закрытие не должно ронять задачу
                self.log.debug(f"Закрытие контекста: {e}")
            try:
                if self._playwright is not None:
                    self._playwright.stop()
            except Exception as e:  # noqa: BLE001
                self.log.debug(f"Остановка Playwright: {e}")
            # Переходник глушим последним: пока браузер жив, через него идёт
            # трафик.
            try:
                if self._relay is not None:
                    self._relay.stop()
            except Exception as e:  # noqa: BLE001
                self.log.debug(f"Остановка переходника: {e}")
            self._context = self._page = self._playwright = self._relay = None
            self._cdp = None
            self._is_mobile = False
        finally:
            _restore_loop_policy(self._previous_policy)
            self._previous_policy = None
            if self._holds_lock:
                self._holds_lock = False
                _browser_lock.release()

    @property
    def page(self) -> Page:
        if self._page is None:
            raise PublishError(ErrorKind.unknown, "Браузер не запущен")
        return self._page

    def session_state(self) -> dict:
        """Куки для `accounts.session_data`.

        Снимок как есть, без разбора: годен он или нет — решает `годная_сессия`
        перед записью в базу. Здесь нарочно ничего не отсеиваем, иначе снимок
        перестал бы быть снимком.
        """
        if self._context is None:
            return {}
        return {"cookies": self._context.cookies()}

    # ── Поиск элементов ─────────────────────────────────────────────────────

    def _paths(self, *keys: str) -> list[str]:
        node: object = self.selectors
        for key in keys:
            node = (node or {}).get(key, {}) if isinstance(node, dict) else {}
        if isinstance(node, str):
            return [node]
        return list(node) if isinstance(node, list) else []

    def _find(self, *keys: str, timeout: float = 0) -> Locator | None:
        """Первый видимый элемент из списка селекторов. None — не нашли."""
        deadline = time.monotonic() + timeout
        while True:
            for selector in self._paths(*keys):
                locator = self.page.locator(selector).first
                try:
                    if locator.is_visible(timeout=500):
                        return locator
                except PlaywrightError:
                    continue
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.5)

    def _wait_any(self, keys: list[tuple[str, ...]], timeout: float) -> str | None:
        """Дождаться любого из состояний. Возвращает имя сработавшего."""
        deadline = time.monotonic() + timeout
        while True:
            for key in keys:
                if self._find(*key) is not None:
                    return key[-1]
            if time.monotonic() >= deadline:
                return None
            time.sleep(1)

    def _click(self, *keys: str, timeout: float = 10) -> bool:
        locator = self._find(*keys, timeout=timeout)
        if locator is None:
            return False
        try:
            locator.click(timeout=10_000)
            return True
        except PlaywrightError:
            # Элемент могло перекрыть плашкой — пробуем программный клик.
            try:
                locator.evaluate("el => el.click()")
                return True
            except PlaywrightError as e:
                self.log.debug(f"Клик по {keys} не прошёл: {e}")
                return False

    def _pause(self) -> None:
        """Случайная задержка между действиями (ТЗ 3.1)."""
        low, high = settings.action_delay_min, settings.action_delay_max
        if high <= 0:
            return
        time.sleep(random.uniform(min(low, high), high))

    def _ждать(self, сколько: float) -> None:
        """Технические паузы между шагами публикации — с разбросом.

        Шаги ждали ровно по две-три секунды, и ряд одинаковых интервалов сам
        по себе описывает автоматику: у человека так не бывает. При этом
        сокращать паузу нельзя — она нужна площадке, чтобы дорисовать
        интерфейс, — поэтому разброс идёт только вверх.

        Выключается тем же переключателем, что и поведенческие задержки:
        тестам лишние секунды не нужны.
        """
        доля = РАЗБРОС_ПАУЗЫ if settings.action_delay_max > 0 else 0.0
        time.sleep(сколько * (1.0 + random.uniform(0.0, доля)))

    def _набрать(self, поле, текст: str) -> None:
        """Набрать текст в поле по-человечески: знак за знаком.

        `fill()` подставляет значение целиком и не вызывает ни одного нажатия
        клавиши. Для формы входа это худший из возможных способов: именно её
        площадка разглядывает внимательнее всего, а у нас там до 27.09.2026
        стоял `fill` и на логине, и на пароле, и на коде 2FA — при том что
        подпись к публикации мы честно печатали посимвольно.

        Скорость набора выбирается на поле, а не на знак: постоянный интервал
        между нажатиями так же узнаваем, как и отсутствие нажатий вовсе.
        """
        поле.click()
        поле.fill("")
        задержка = random.uniform(ЗНАК_МИН_МС, ЗНАК_МАКС_МС)
        for кусок in текст:
            self.page.keyboard.type(кусок, delay=задержка)
            # Человек изредка задумывается — но не на каждом знаке.
            if random.random() < ШАНС_ЗАДУМАТЬСЯ:
                time.sleep(random.uniform(0.2, 0.7))

    def _dismiss_dialogs(self) -> None:
        """Закрыть плашки уведомлений, cookie-баннеры и «сохранить вход»."""
        for _ in range(3):
            closed = False
            for selector in self._paths("dismiss"):
                locator = self.page.locator(selector).first
                try:
                    if locator.is_visible(timeout=400):
                        locator.click(timeout=5_000)
                        closed = True
                        self._ждать(1)
                        break
                except PlaywrightError:
                    continue
            if not closed:
                return

    # ── Вход ────────────────────────────────────────────────────────────────

    def _login_form(self, *, сам_ходить: bool = True) -> tuple[Locator | None, Locator | None]:
        """Найти поля логина и пароля.

        Форма отдаётся прямо на главной — мы уже там, раз сессия не подошла.
        Отдельный `/accounts/login/` Instagram сейчас возвращает пустым: тело
        страницы пустое, заголовка нет. Поэтому сначала пробуем главную и
        только потом уходим на выделенный адрес — вдруг вернут обратно.

        `сам_ходить=False` запрещает и переход, и клик по «Продолжить как»:
        поля либо есть на текущей странице, либо нет. Это режим ручного входа,
        где страницей распоряжается человек. 17.09.2026 без этого запрета
        подстановка, идущая по кругу раз в три секунды, уводила человека с
        экрана ввода кода обратно на форму — код набрать было невозможно.
        """
        # Страница уже загружена и осмотрена, форме появляться неоткуда —
        # ждать долго незачем, а промах стоит лишнего перехода.
        username = self._find("login", "username_input", timeout=5 if сам_ходить else 1)
        if username is None and сам_ходить and self._find("login", "continue_as") is not None:
            # Площадка помнит аккаунт, но сессию сбросила: вместо формы —
            # экран «Продолжить как …». Пока по нему не нажмёшь, полей нет.
            self.log.info(f"{self.account.login}: экран «Продолжить как», нажимаю")
            self._click("login", "continue_as", timeout=10)
            self._ждать(3)
            username = self._find("login", "username_input", timeout=10)
        if username is None and сам_ходить:
            self.log.info("Формы входа на главной нет, пробуем /accounts/login/")
            self.page.goto(f"{self.base_url}/accounts/login/", wait_until="domcontentloaded")
            self._dismiss_dialogs()
            username = self._find("login", "username_input", timeout=15)
        if username is None:
            return None, None
        return username, self._find("login", "password_input", timeout=5 if сам_ходить else 1)

    def открыть_вход(self) -> None:
        """Показать человеку страницу, с которой он начнёт вход."""
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._dismiss_dialogs()

    def подставить_учётные_данные(self) -> bool:
        """Заполнить форму входа сохранёнными логином и паролем.

        Для ручного входа: набирать длинный пароль руками в окне VNC — мучение.
        Подстановка идёт здесь, на сервере, поэтому пароль не уходит в браузер
        человека и не появляется на экране в открытом виде.

        Ничего не отправляем: кнопку «Войти» нажимает человек. Он же проходит
        подтверждение, ради которого ручной вход и затевался.

        Заполняем только пустые поля — иначе затирали бы то, что человек уже
        начал набирать сам.
        """
        try:
            # Без хождения по страницам: подстановка идёт по кругу, пока
            # человек входит, и любой переход сбросил бы то, что он делает.
            username, password = self._login_form(сам_ходить=False)
        except Exception:  # noqa: BLE001 — формы может не быть, это норма
            return False
        if username is None or password is None:
            return False

        подставили = False
        try:
            if not (username.input_value() or "").strip():
                username.fill(self.account.login)
                подставили = True
            if not (password.input_value() or "").strip():
                password.fill(self.account.password)
                подставили = True

            # Код двухфакторной — если секрет у нас есть. Он живёт 30 секунд,
            # поэтому подставляем в тот момент, когда поле появилось.
            if self.account.totp_secret:
                поле = self._find("login", "two_factor_input", timeout=1)
                if поле is not None and not (поле.input_value() or "").strip():
                    import pyotp

                    поле.fill(pyotp.TOTP(self.account.totp_secret).now())
                    подставили = True
        except Exception as e:  # noqa: BLE001 — подстановка не обязана удаться
            self.log.debug(f"Подстановка учётных данных не прошла: {e}")
            return False

        if подставили:
            self.log.info(f"{self.account.login}: логин и пароль подставлены")
        return подставили

    def вход_состоялся(self) -> bool:
        """Человек уже вошёл? Признак у каждой площадки свой.

        У Instagram одной куки мало: она заводится и на неавторизованном
        посетителе, поэтому дополнительно смотрим, признаёт ли нас лента.

        **Страницу при этом не трогаем.** Проверка идёт по кругу раз в три
        секунды, пока человек входит, и любая перезагрузка сбрасывает то, что
        он делает. 17.09.2026 здесь стояло переключение в десктопный вид и
        обратно, а `_demote_to_mobile` заканчивается переходом на главную —
        человека выкидывало с экрана ввода кода каждые три секунды, и войти
        было нельзя в принципе.

        Признак ищем только прямой — навигацию ленты. Запасной из
        `_looks_logged_in` («кука есть, а формы входа нет») здесь не годится:
        на экране ввода кода формы входа тоже нет, и вход засчитался бы, пока
        человек ещё набирает код. Заодно смотрим адрес: на странице проверки
        личности мы точно не вошли, чем бы там ни была размечена навигация.
        """
        if not self._has_session_cookie():
            return False
        if any(путь in (self.page.url or "") for путь in CHALLENGE_PATHS):
            return False
        return self._find("login", "logged_in_marker", timeout=3) is not None

    def дождаться_ручного_входа(
        self, до: float, шаг: float = 3.0, прервать=None
    ) -> bool:
        """Подождать, пока человек войдёт. `до` — момент по `time.monotonic`.

        `прервать` — необязательная проверка «сеанс ещё нужен?». Без неё
        отмена в интерфейсе меняла только запись в базе, а браузер продолжал
        работать до самого срока и держал общий замок: 14.09.2026 из-за этого
        две следующие заявки простояли в очереди, хотя человек уже отменил
        первую.
        """
        while time.monotonic() < до:
            if прервать is not None and прервать():
                raise ОтмененоПользователем()
            if self.вход_состоялся():
                return True
            # Форма могла появиться только сейчас: человек сам перешёл на
            # страницу входа или нажал «Продолжить как…». Пробуем каждый
            # круг — подстановка трогает только пустые поля.
            self.подставить_учётные_данные()
            time.sleep(шаг)
        return False

    def resume_session(self) -> None:
        """Продолжить работу по сохранённой сессии. Пароль не вводим.

        Нужно прогреву. Прогрев — это активность аккаунта, который уже
        работает; свежий вход ему не нужен, а вреден. Страница входа с
        датацентрового адреса отвечает 429, и попытки логина с такого IP —
        ровно тот приём, которым 09.09.2026 сожгли `brooksivy17`.

        Нет живой сессии — задача не наша: об этом сообщаем и останавливаемся,
        а перевход делает человек.
        """
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._dismiss_dialogs()

        if not self._has_session_cookie():
            # Два разных случая, и путать их дорого. «Сессии нет» — в базе
            # действительно пусто, аккаунт ни разу не входил. «Сессию сбросили»
            # — снимок был годный, но площадка погасила куку при загрузке
            # страницы; это про здоровье аккаунта, а не про то, что мы забыли
            # войти. До 21.09.2026 оба случая писались одним текстом, и разбор
            # каждый раз начинался с ложного следа.
            было = годная_сессия(self.account.session_data)
            raise PublishError(
                ErrorKind.auth,
                (
                    "Площадка сбросила сохранённую сессию — нужен ручной перевход"
                    if было
                    else "Сохранённой сессии нет — войдите в аккаунт вручную"
                ),
            )

        self._promote_to_desktop()
        if not self._looks_logged_in(timeout=25):
            raise PublishError(
                ErrorKind.auth,
                "Сохранённая сессия отвергнута площадкой — нужен ручной перевход",
            )
        self.log.info(f"{self.account.login}: сессия жива")

    def login(self) -> None:
        """Войти в аккаунт и оставить сессию в десктопном режиме.

        Вход идёт в мобильной эмуляции: десктопную форму Instagram отклоняет,
        не проверяя пароль (см. `device_emulation`). Живая сессия из профиля
        переиспользуется — тогда форму не открываем вовсе.
        """
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._dismiss_dialogs()

        if self._has_session_cookie():
            self._promote_to_desktop()
            if self._looks_logged_in(timeout=25):
                self.log.info(f"{self.account.login}: сессия жива, вход не нужен")
                return
            # Кука осталась, но площадка её не приняла — входим заново.
            self.log.info(f"{self.account.login}: сохранённая сессия отвергнута")
            self._demote_to_mobile()

        self.log.info(f"{self.account.login}: вход по логину и паролю")
        username, password = self._login_form()
        if username is None or password is None:
            # Формы может не быть по обратной причине: мы уже вошли, и
            # Instagram уводит со страницы входа в ленту. Отличать это от
            # сломанной вёрстки обязательно — иначе рабочая сессия выглядит
            # как поломка.
            if self._has_session_cookie():
                self._promote_to_desktop()
                if self._looks_logged_in(timeout=25):
                    self.log.info(f"{self.account.login}: сессия всё-таки жива")
                    return
            raise PublishError(ErrorKind.unknown, "Форма входа не найдена — вёрстка изменилась")

        self._набрать(username, self.account.login)
        time.sleep(random.uniform(0.4, 1.2))
        self._набрать(password, self.account.password)
        self._pause()

        if not self._click("login", "submit"):
            password.press("Enter")

        state = self._wait_login_outcome(with_two_factor=True)

        if state == "two_factor_input":
            self._pass_two_factor()
            state = self._wait_login_outcome(with_two_factor=False)

        if state == "logged_in":
            self._dismiss_dialogs()
            self._promote_to_desktop()
            self.log.info(f"{self.account.login}: вход выполнен")
            return
        if state == "banned_marker":
            raise PublishError(ErrorKind.banned, "Instagram сообщает, что аккаунт отключён")
        if state == "challenge_marker":
            raise PublishError(
                ErrorKind.challenge,
                "Instagram просит подтвердить личность — нужен ручной вход",
            )
        if state == "error_marker":
            raise PublishError(ErrorKind.auth, "Instagram не принял логин или пароль")
        raise PublishError(ErrorKind.timeout, "Вход не завершился за отведённое время")

    def _wait_login_outcome(self, *, with_two_factor: bool, timeout: float = 45) -> str:
        """Чем закончилась отправка формы входа.

        Успех определяем по куке `sessionid`, а не по разметке: вход идёт в
        мобильном виде, где десктопных признаков ленты попросту нет. Отказы
        по-прежнему узнаём по селекторам — их тексты общие для обеих версий.
        """
        отказы = [
            ("login", "banned_marker"),
            ("login", "challenge_marker"),
            ("login", "error_marker"),
        ]
        if with_two_factor:
            отказы.insert(0, ("login", "two_factor_input"))

        deadline = time.monotonic() + timeout
        while True:
            if self._has_session_cookie():
                return "logged_in"
            for key in отказы:
                if self._find(*key) is not None:
                    return key[-1]
            if time.monotonic() >= deadline:
                return "timeout"
            time.sleep(1)

    def _demote_to_mobile(self) -> None:
        """Вернуться в мобильный вид: форму входа открываем только в нём."""
        if self._is_mobile or self._cdp is None:
            return
        device_emulation.apply_mobile(self._cdp, self._mobile)
        self.page.set_viewport_size(
            {"width": self._mobile.width, "height": self._mobile.height}
        )
        self._is_mobile = True
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._dismiss_dialogs()

    def _pass_two_factor(self) -> None:
        """Код из `totp_secret` через pyotp (ТЗ 3.1)."""
        if not self.account.totp_secret:
            raise PublishError(
                ErrorKind.challenge,
                "Instagram запросил код двухфакторной авторизации, а секрет не сохранён",
            )

        import pyotp

        code = pyotp.TOTP(self.account.totp_secret).now()
        field_locator = self._find("login", "two_factor_input", timeout=10)
        if field_locator is None:
            raise PublishError(ErrorKind.unknown, "Поле кода 2FA пропало со страницы")

        self._набрать(field_locator, code)
        time.sleep(random.uniform(0.5, 1.5))
        if not self._click("login", "two_factor_submit", timeout=5):
            field_locator.press("Enter")
        self.log.info(f"{self.account.login}: код 2FA отправлен")

    # ── Публикация ──────────────────────────────────────────────────────────

    def _reject_reason(self) -> str | None:
        """Текст отказа из диалога — чтобы в журнале была причина, а не факт."""
        локатор = self._find("create", "rejected_marker")
        if локатор is None:
            return None
        try:
            текст = (локатор.inner_text(timeout=3_000) or "").strip()
        except PlaywrightError:
            return None
        # Диалог многословен, а в журнал нужна первая содержательная строка.
        строки = [строка.strip() for строка in текст.splitlines() if строка.strip()]
        return " ".join(строки[:2])[:160] or None

    def _dismiss_scraping_warning(self) -> bool:
        """Нажать «Понятно» на предупреждении о сборе данных.

        Возвращает True, если после этого мы снова в обычном интерфейсе.
        Проверяем именно по адресу: кнопка могла нажаться, а площадка всё
        равно оставить нас на странице предупреждения.
        """
        if not self._click("warning", "dismiss", timeout=10):
            return False
        self._ждать(2)
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._dismiss_dialogs()
        return not any(путь in self.page.url for путь in CHALLENGE_PATHS)

    def blocked_text(self) -> str | None:
        """Сообщение об ограничении в тексте страницы, если оно есть.

        Отдельно от `_ensure_not_challenged`: тот смотрит адрес, а эти
        сообщения приходят на обычной странице и адрес не меняют.
        """
        try:
            текст = (self.page.inner_text("body", timeout=4_000) or "").lower()
        except PlaywrightError:
            return None
        return next((м for м in BLOCK_TEXTS if м in текст), None)

    def _ensure_not_challenged(self) -> None:
        """Не увела ли площадка на страницу проверки.

        Сюда попадают предупреждение о сборе данных, чекпоинты и блокировки.
        Разметки интерфейса там нет, поэтому без этой проверки сбой выглядел
        бы как пропавшая кнопка — жалоба не на ту причину.
        """
        адрес = self.page.url
        for путь in CHALLENGE_PATHS:
            if путь not in адрес:
                continue
            if "scraping_warning" in путь:
                # Это не чекпоинт: закрывается одной кнопкой, и интерфейс
                # возвращается. Ручного вмешательства не требует.
                self.log.warning(
                    f"{self.account.login}: предупреждение о сборе данных, закрываю"
                )
                if self._dismiss_scraping_warning():
                    self.log.info(f"{self.account.login}: предупреждение закрыто")
                    return
                raise PublishError(
                    ErrorKind.challenge,
                    f"{self.account.login}: предупреждение о сборе данных не закрылось — "
                    f"откройте аккаунт в браузере и подтвердите его вручную.",
                )
            raise PublishError(
                ErrorKind.challenge,
                f"{self.account.login}: Instagram увёл на страницу проверки ({путь}) — "
                f"нужен ручной вход.",
            )

    def upload_video(self, video_path: Path, caption: str) -> PublishResult:
        """Загрузить ролик и опубликовать его с подписью."""
        if not video_path.exists():
            raise PublishError(ErrorKind.unknown, f"Файл не найден: {video_path.name}")

        # Ссылка из профиля после Share может вести на предыдущий ролик.
        # Запоминаем её до загрузки, чтобы старую ссылку не принять за новый
        # выход, если форма показала успех раньше, чем площадка выпустила файл.
        предыдущий_пост = self.check_status()
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._ensure_not_challenged()
        self._dismiss_dialogs()
        self._pause()

        if not self._click("create", "open_menu", timeout=20):
            # Кнопки может не быть и потому, что нас увели уже после загрузки.
            self._ensure_not_challenged()
            # «Не нашли» и «нашли, но не нажимается» — разные поломки, и чинят
            # их по-разному. Один раз это уже стоило лишнего круга: селектор
            # попадал в <svg>, клик по которому до обработчика не доходит.
            найдена = self._find("create", "open_menu") is not None
            raise PublishError(
                ErrorKind.unknown,
                "Кнопка создания публикации не нажимается"
                if найдена
                else "Кнопка создания публикации не найдена",
            )
        self._ждать(1.5)
        # Пункта меню может не быть — часть сборок открывает диалог сразу.
        self._click("create", "post_item", timeout=5)

        if self._find("create", "dialog", timeout=20) is None:
            raise PublishError(ErrorKind.unknown, "Диалог создания публикации не открылся")

        self._choose_content_type()

        file_input = self.page.locator(self._paths("create", "file_input")[0]).first
        file_input.set_input_files(str(video_path), timeout=60_000)
        self.log.info(f"{self.account.login}: файл {video_path.name} отправлен в форму")

        # Видео обрабатывается на стороне площадки — ждём дольше обычного.
        # Но ждём не вслепую: отказ в файле приходит сразу, и досиживать до
        # конца таймаута незачем — так один отвергнутый ролик выглядел
        # трёхминутным зависанием площадки.
        исход = self._wait_any(
            [("create", "next_button"), ("create", "rejected_marker")],
            timeout=settings.publish_timeout_sec,
        )
        if исход == "rejected_marker":
            raise PublishError(
                ErrorKind.rejected,
                f"Instagram не принял файл {video_path.name}: "
                f"{self._reject_reason() or 'причина не указана'}",
            )
        if исход is None:
            raise PublishError(ErrorKind.timeout, "Instagram не обработал видео вовремя")

        self._choose_aspect_ratio()

        # Шаги «обрезка» и «фильтры» проходим кнопкой Далее, пока не покажут подпись.
        # Уведомление про Reels проверяем и здесь: оно всплывает по готовности
        # файла, а не на определённом шаге, и однажды встало уже после
        # кадрирования — поле подписи тогда оказалось под ним, и клик по нему
        # не проходил до самого таймаута.
        for _ in range(3):
            self._закрыть_уведомление_reels(timeout=1)
            self._dismiss_dialogs()
            if self._find("create", "caption_field") is not None:
                break
            if not self._click("create", "next_button", timeout=10):
                break
            self._pause()

        caption_field = self._find("create", "caption_field", timeout=45)
        if caption_field is None:
            raise PublishError(ErrorKind.unknown, "Поле подписи не появилось")
        self._fill_caption(caption_field, caption)
        self._pause()

        if not self._click("create", "share_button", timeout=20):
            raise PublishError(ErrorKind.unknown, "Кнопка публикации не найдена")
        self.log.info(f"{self.account.login}: публикация отправлена, ждём подтверждения")

        return self._await_publication(предыдущий_пост)

    def _choose_content_type(self) -> str:
        """Выбрать «Reel» в карусели типов внутри модалки.

        Пункт бокового меню открывает диалог, но тип контента задаётся уже в
        нём — «Post / Story / Reel / Live». Шага мало кто замечает: без него
        диалог спокойно идёт дальше, файл принимается, публикация проходит, и
        ролик даже виден в разделе рилсов. Но это видео-пост, показанный как
        рилс, а не рилс — площадка сама сообщает об этом всплывашкой «Video
        posts are now shared as reels». В insta_auto_men Reel выбирался явно;
        при переносе шаг потерялся.

        Не находим — не падаем: в части сборок карусели нет вовсе, и mp4
        обрабатывает обычная публикация. Возвращаем, что получилось, чтобы это
        было видно в логе.
        """
        if self._click("create", "content_type_reel", timeout=5):
            self.log.info(f"{self.account.login}: тип публикации — Reel")
            self._pause()
            return "reel"
        if self._click("create", "content_type_post", timeout=3):
            self.log.warning(
                f"{self.account.login}: Reel в диалоге не найден, выбран Post — "
                f"ролик уйдёт видео-постом"
            )
            self._pause()
            return "post"
        self.log.info(
            f"{self.account.login}: карусели типов нет, идём обычной публикацией"
        )
        return "none"

    def _закрыть_уведомление_reels(self, timeout: float = 3) -> bool:
        """Снять модалку «ваше видео опубликуется как Reels», если она висит.

        Площадка показывает её поверх экрана создания, и пока она на месте,
        под ней ничего не нажать. Появляется не в один определённый момент, а
        когда площадка дожуёт загруженный файл, — поэтому проверяем её на
        каждом шаге, а не однажды.

        Общий разборщик плашек (`_dismiss_dialogs`) для этого не годится: он
        кликает в том числе «Закрыть», а здесь это отменило бы всю публикацию.
        """
        if self._click("create", "reels_notice_ok", timeout=timeout):
            self.log.info(f"{self.account.login}: закрыл уведомление про Reels")
            self._pause()
            return True
        return False

    def _choose_aspect_ratio(self) -> bool:
        """Поставить на экране кадрирования исходное соотношение сторон.

        По умолчанию площадка предлагает 1:1. Для вертикального ролика это
        значит срезанные верх и низ — как раз там, где стоят прогресс-бар и
        бегущая строка, — и квадрат вместо 9:16. Публикацию это не ломает, а
        досмотры ломает.

        Панель соотношений скрыта за иконкой внизу слева, поэтому сначала
        пробуем ткнуть в готовый вариант (в части сборок он виден сразу), и
        только потом раскрываем панель.

        Не получилось — публикацию прерываем, а не выпускаем квадрат. Молчание
        здесь обходится дороже отказа: из восемнадцати постов narezkino_ девять
        ушли как 720x720, и заметили мы это только 09.09.2026, разбирая
        просмотры. Отказ виден сразу и чинится селектором; квадрат не виден
        никак и портит и контент, и замеры.
        """
        # Поверх экрана кадрирования площадка показывает модалку «ваше видео
        # опубликуется как Reels». Пока она висит, под ней ничего не нажать:
        # 13.09.2026 публикация встала именно на этом — в диалоге были
        # «Далее», «Подробнее о видео Reels» и «OK», а мы искали «Оригинал».
        #
        # Одной проверки мало, и это выяснилось 14.09.2026 на публикации 69.
        # Модалка появляется не вместе с экраном кадрирования, а через
        # несколько секунд, когда площадка дожуёт загруженный файл. Разовая
        # проверка успевала пройти ДО её появления, дальше клики уходили в
        # пустоту, и отказ приходил с тем же перечнем кнопок, что и в прошлый
        # раз, — будто селектор промахивался. Промахивался не он, а момент.
        #
        # Поэтому ходим кругами: перед каждой попыткой заново пробуем закрыть
        # уведомление. Круг дешёвый — если модалки нет, поиск просто ничего
        # не находит за отведённый таймаут.
        панель_открывалась = False

        for круг in range(КРУГОВ_КАДРИРОВАНИЯ):
            self._закрыть_уведомление_reels()

            # В части сборок панель уже раскрыта — тогда кнопка есть сразу.
            if self._click("create", "aspect_original", timeout=2):
                self.log.info(f"{self.account.login}: соотношение сторон — исходное")
                return True

            if self._click("create", "aspect_button", timeout=4):
                панель_открывалась = True
                if self._click("create", "aspect_original", timeout=5):
                    self.log.info(
                        f"{self.account.login}: соотношение сторон — исходное"
                    )
                    return True

            if круг + 1 < КРУГОВ_КАДРИРОВАНИЯ:
                self.log.info(
                    f"{self.account.login}: кадрирование не поддалось "
                    f"({круг + 1} из {КРУГОВ_КАДРИРОВАНИЯ}), пробуем ещё раз"
                )
                self._pause()

        if not панель_открывалась:
            self.log.warning(
                f"{self.account.login}: разбор уведомления про Reels — "
                f"{self._разбор_уведомления()}"
            )
            raise PublishError(
                ErrorKind.unknown,
                "Панель соотношения сторон не найдена — публикация отменена, "
                "иначе площадка срежет вертикальный ролик до квадрата. "
                f"Что есть в диалоге: {self._кнопки_панели()}. "
                "Проверьте селектор create.aspect_button в selectors.yaml.",
            )

        self.log.warning(
            f"{self.account.login}: разбор уведомления про Reels — "
            f"{self._разбор_уведомления()}"
        )
        raise PublishError(
            ErrorKind.unknown,
            "Панель соотношения сторон открылась, но «Оригинал» в ней не найден — "
            "публикация отменена, чтобы не выпустить квадрат. "
            f"Что есть в панели: {self._кнопки_панели()}. "
            "Проверьте селектор create.aspect_original в selectors.yaml.",
        )

    # Разбор модалки про Reels: почему селектор её не видит.
    #
    # 15.09.2026 круги кадрирования отработали все три, уведомление осталось
    # висеть, а в отчёте о промахе оно же и перечислено — «Подробнее о видео
    # Reels» и «OK», причём «OK» латинское, ровно как в селекторе. То есть
    # промахивается не подпись, а что-то в устройстве разметки, и угадывать
    # это селекторами дорого: каждый круг — шесть минут прода.
    #
    # Поэтому снимаем факты. `textContent` против `innerText` разводит случай
    # со скрытой подписью внутри кнопки: XPath `normalize-space()` считает
    # первое, а глазами в отчёте виднелось второе. `offsetParent` показывает,
    # видит ли кнопку Playwright — невидимую он не возьмёт. Путь до узла
    # отвечает, лежит ли уведомление внутри `div[role=dialog]`, на чём
    # построены все варианты селектора.
    # Строка сырая: внутри JS-регулярка `\s`, и обычная строка на ней даёт
    # SyntaxWarning при каждом импорте модуля.
    РАЗБОР_УВЕДОМЛЕНИЯ = r"""
    () => {
      const диалоги = [...document.querySelectorAll('[role=dialog]')];
      if (!диалоги.length) return 'диалогов на странице нет';
      const d = диалоги[диалоги.length - 1];
      const срез = (s) => (s || '').replace(/\s+/g, ' ').trim().slice(0, 300);
      const кнопки = [...d.querySelectorAll('button,[role=button]')]
        .slice(0, 20)
        .map((b) => b.tagName.toLowerCase()
          + '[role=' + (b.getAttribute('role') || '-') + ']'
          + ' content«' + срез(b.textContent).slice(0, 30) + '»'
          + ' inner«' + срез(b.innerText).slice(0, 30) + '»'
          + ' vis=' + (b.offsetParent !== null));
      return 'диалогов: ' + диалоги.length
        + ' | textContent: ' + срез(d.textContent)
        + ' | innerText: ' + срез(d.innerText)
        + ' | кнопки: ' + кнопки.join('; ');
    }
    """

    def _разбор_уведомления(self) -> str:
        try:
            return str(self.page.evaluate(self.РАЗБОР_УВЕДОМЛЕНИЯ))[:2000]
        except Exception as e:  # noqa: BLE001 — диагностика не должна ронять отказ
            return f"не разобрать ({e})"

    def _кнопки_панели(self, предел: int = 12) -> str:
        """Что за кнопки сейчас в диалоге — для отчёта о промахе селектора.

        Вёрстка площадки меняется, и сообщение «не нашёл» без списка того, что
        там всё-таки есть, заставляет лезть в браузер руками. Список приходит
        прямо в текст ошибки и в журнал, поэтому чинится селектор с первого
        раза, а не после отдельного захода.
        """
        try:
            кнопки = self.page.locator(
                "//div[@role='dialog']//*[@role='button' or self::button]"
            )
            всего = min(кнопки.count(), предел)
            подписи = []
            for i in range(всего):
                элемент = кнопки.nth(i)
                try:
                    if not элемент.is_visible(timeout=200):
                        continue
                    текст = " ".join((элемент.inner_text(timeout=200) or "").split())[:40]
                    ярлык = (элемент.get_attribute("aria-label") or "")[:40]
                except PlaywrightError:
                    continue
                if текст or ярлык:
                    подписи.append(f"«{текст}»{_алфавит(текст)}/aria«{ярлык}»")
            return "; ".join(подписи) if подписи else "видимых кнопок нет"
        except Exception as e:  # noqa: BLE001 — диагностика не должна ронять отказ
            return f"не осмотреть ({e})"

    def _fill_caption(self, field_locator: Locator, caption: str) -> None:
        """Подпись в редактор Instagram.

        Поле — contenteditable (rich-text), а не textarea. Порядок попыток тот
        же, что выработался в insta_auto_men:

        1. вставка целиком (`insert_text`) — аналог Ctrl+V, редактор получает
           текст одним событием и не плодит лишние абзацы на переводах строк;
        2. `fill` — если вставка не сработала;
        3. посимвольный ввод — последний шанс для упрямых редакторов.

        После каждой попытки проверяем, что в поле действительно что-то есть.
        """
        field_locator.click()

        for attempt in ("insert", "fill", "type"):
            try:
                if attempt == "insert":
                    self.page.keyboard.insert_text(caption)
                elif attempt == "fill":
                    field_locator.fill(caption)
                else:
                    field_locator.type(caption, delay=random.uniform(12, 35))
            except PlaywrightError as e:
                self.log.debug(f"Подпись, способ {attempt}: {e}")
                continue

            if not caption.strip() or field_locator.inner_text().strip():
                return

        self.log.warning(f"{self.account.login}: подпись вставить не удалось")

    def _await_publication(self, предыдущий_пост: str | None = None) -> PublishResult:
        """Дождаться подтверждения.

        Текст об успехе или закрывшийся диалог доказывают лишь, что форма
        завершилась. Публичный выход подтверждает ссылка в профиле. Если её
        нет, оставляем публикацию на проверке без автоматического повтора:
        повтор после нажатия Share может создать дубль.
        """
        deadline = time.monotonic() + settings.publish_timeout_sec
        while time.monotonic() < deadline:
            if self._find("create", "rejected_marker") is not None:
                raise PublishError(ErrorKind.rejected, "Instagram отклонил публикацию")
            if self._find("create", "success_marker") is not None:
                return self._published(self.check_status(), previous_url=предыдущий_пост)
            if self._find("create", "dialog") is None:
                return self._published(self.check_status(), previous_url=предыдущий_пост)
            self._ждать(2)

        self.log.warning(
            f"{self.account.login}: интерфейс не подтвердил публикацию, проверяем профиль"
        )
        url = self.check_status()
        if url:
            return self._published(url, recovered=True, previous_url=предыдущий_пост)
        return self._published(None)

    def _published(
        self, url: str | None, *, recovered: bool = False,
        previous_url: str | None = None,
    ) -> PublishResult:
        """Оформить результат и сказать в лог, куда именно он лёг.

        `/p/` вместо `/reel/` означает видео-пост: он виден в разделе рилсов,
        но живёт по другим правилам раздачи. Раньше это молча проходило мимо —
        `profile.post_link` принимает оба вида ссылки.
        """
        if url and url == previous_url:
            self.log.warning(f"{self.account.login}: в профиле пока только прежний ролик")
            url = None
        if url and "/p/" in url and "/reel/" not in url:
            self.log.warning(
                f"{self.account.login}: публикация ушла видео-постом ({url}), "
                f"а не рилсом — проверьте выбор типа контента в диалоге"
            )
        # Пока ссылка не появилась, запоминаем код прежнего ролика. Поздняя
        # проверка сможет отличить его от нового, не подставляя ссылку на
        # чужую публикацию из того же профиля.
        прежний_код = re.search(r"/(?:reel|p)/([A-Za-z0-9_-]+)", previous_url or "")
        return PublishResult(
            post_url=url,
            recovered=recovered,
            ждёт_проверки=not bool(url),
            внешний_id=прежний_код.group(1) if not url and прежний_код else None,
        )

    # ── Мониторинг (ТЗ 4.1) ─────────────────────────────────────────────────

    def read_profile(self) -> dict:
        """Данные профиля: доступен ли и сколько подписчиков.

        Профиль недоступен — это ещё не бан: страница могла не отдаться из-за
        прокси или разлогина. Решение принимает вызывающий код, здесь только факт.
        """
        try:
            self.page.goto(
                f"{self.base_url}/{self.account.login}/", wait_until="domcontentloaded"
            )
            self._ждать(2)
        except PlaywrightError as e:
            self.log.warning(f"{self.account.login}: профиль не открылся ({e})")
            return {"available": False, "followers": None}

        if self._find("profile", "unavailable_marker") is not None:
            return {"available": False, "followers": None}

        return {"available": True, "followers": self._read_number("profile", "followers")}

    def read_reel_views(self) -> dict[str, int]:
        """Просмотры всех роликов профиля: {короткий код → число}.

        На странице ролика счётчика просмотров нет — Instagram показывает его
        только на сетке профиля. Плитка там это ссылка на рилс с иконкой
        просмотров внутри, а число лежит текстом самой ссылки.
        """
        метки = self._paths("reels_grid", "views_icon")
        # Строка сырая: внутри JS-регулярка со слешами, и Python иначе ругается
        # на escape-последовательность.
        разбор = r"""(метки) => {
          const итог = {};
          for (const a of document.querySelectorAll('a[href*="/reel/"]')) {
            const иконки = [...a.querySelectorAll('svg[aria-label]')]
              .map(s => s.getAttribute('aria-label'));
            if (!иконки.some(и => метки.includes(и))) continue;
            const код = (a.getAttribute('href') || '').split('/reel/')[1];
            if (код) итог[код.replace(/\/+$/, '')] = (a.innerText || '').trim();
          }
          return итог;
        }"""
        try:
            self.page.goto(
                f"{self.base_url}/{self.account.login}/reels/",
                wait_until="domcontentloaded",
            )
            self._ждать(3)
            сырое = self.page.evaluate(разбор, метки)
        except PlaywrightError as e:
            self.log.warning(f"{self.account.login}: сетка рилсов не открылась ({e})")
            return {}

        просмотры: dict[str, int] = {}
        for код, текст in (сырое or {}).items():
            число = parse_count(текст)
            if число is not None:
                просмотры[код] = число
        return просмотры

    @staticmethod
    def _reel_code(post_url: str) -> str | None:
        """Короткий код ролика из ссылки — по нему сходятся сетка и публикация."""
        часть = post_url.split("/reel/")
        if len(часть) < 2:
            return None
        return часть[1].strip("/").split("/")[0] or None

    def read_post_stats(self, post_url: str) -> dict:
        """Просмотры, лайки и комментарии одного ролика.

        Чего не нашли — None, а не ноль: затирать нулями уже собранные цифры
        из-за смены вёрстки нельзя.
        """
        try:
            self.page.goto(post_url, wait_until="domcontentloaded")
            self._ждать(2)
        except PlaywrightError as e:
            self.log.warning(f"{self.account.login}: пост {post_url} не открылся ({e})")
            return {}

        счётчики = self._read_counters()
        # Instagram не рисует нулевые числа в полосе действий, но указывает
        # оба счётчика в description даже при нуле. Этот источник также
        # подстраховывает сбор при изменении разметки полосы.
        try:
            описание = self.page.locator('meta[name="description"]').get_attribute(
                "content", timeout=1000
            )
        except PlaywrightError:
            описание = None
        метаданные = parse_post_meta_counts(описание)
        лайки = счётчики.get("likes", метаданные.get("likes"))
        комментарии = счётчики.get("comments", метаданные.get("comments"))
        return {
            "views": self._read_number("post_stats", "views"),
            "likes": лайки if лайки is not None else self._read_number("post_stats", "likes"),
            "comments": (
                комментарии if комментарии is not None
                else self._read_number("post_stats", "comments")
            ),
            "shares": счётчики.get("shares"),
        }

    def _read_counters(self) -> dict[str, int]:
        """Лайки, комментарии и репосты из полосы действий.

        Собственных aria-меток у чисел нет: они идут в разметке сразу за
        своей иконкой. Поэтому обходим полосу по порядку и приписываем
        каждое число последней встреченной иконке.

        Нулевые счётчики площадка не рисует вовсе — по позиции считать
        нельзя: у ролика без лайков, но с комментариями единственное число
        уехало бы в лайки.
        """
        разбор = r"""(метки) => {
          const тип = метка => {
            for (const [имя, список] of Object.entries(метки))
              if (список.includes(метка)) return имя;
            return null;
          };
          const иконка = [...document.querySelectorAll('svg[aria-label]')]
            .find(i => тип(i.getAttribute('aria-label')) === 'likes');
          const секция = иконка && иконка.closest('section');
          if (!секция) return [];
          const найдено = [];
          let текущий = null;
          for (const узел of секция.querySelectorAll('svg[aria-label], span[role="button"]')) {
            if (узел.tagName.toLowerCase() === 'svg') {
              const имя = тип(узел.getAttribute('aria-label'));
              if (имя) текущий = имя;
              continue;
            }
            const текст = (узел.innerText || '').trim();
            if (текущий && /^[\d\s.,]+(K|M|тыс|млн)?$/i.test(текст)) {
              найдено.push([текущий, текст]);
              текущий = null;
            }
          }
          return найдено;
        }"""
        метки = {
            имя: self._paths("post_stats", ключ)
            for имя, ключ in (
                ("likes", "counters_like"),
                ("comments", "counters_comment"),
                ("shares", "counters_share"),
            )
        }
        try:
            пары = self.page.evaluate(разбор, метки)
        except PlaywrightError as e:
            self.log.debug(f"Счётчики не прочитались: {e}")
            return {}

        итог: dict[str, int] = {}
        for имя, сырое in пары or []:
            значение = parse_count(сырое)
            if значение is not None:
                итог.setdefault(имя, значение)
        return итог

    def _read_number(self, *keys: str) -> int | None:
        locator = self._find(*keys, timeout=5)
        if locator is None:
            return None
        try:
            # У Instagram точное значение часто лежит в title, а на экране —
            # округление вида «12.3K».
            raw = locator.get_attribute("title") or locator.inner_text()
        except PlaywrightError:
            return None
        return parse_count(raw)

    def check_status(self) -> str | None:
        """Ссылка на самую свежую публикацию профиля (ТЗ 3.1)."""
        try:
            self.page.goto(
                f"{self.base_url}/{self.account.login}/reels/", wait_until="domcontentloaded"
            )
            self._ждать(2)
            link = self._find("profile", "post_link", timeout=10)
            if link is None:
                return None
            href = link.get_attribute("href")
        except PlaywrightError as e:
            self.log.warning(f"{self.account.login}: не удалось прочитать профиль ({e})")
            return None

        if not href:
            return None
        return href if href.startswith("http") else f"{self.base_url}{href}"

    def recent_post_urls(self) -> list[str]:
        """Ссылки из сетки профиля для позднего подтверждения публикации."""
        try:
            self.page.goto(
                f"{self.base_url}/{self.account.login}/reels/",
                wait_until="domcontentloaded",
            )
            self._ждать(3)
            hrefs = self.page.eval_on_selector_all(
                "a[href*='/reel/'], a[href*='/p/']",
                "nodes => [...new Set(nodes.map(n => n.getAttribute('href')).filter(Boolean))]",
            )
        except PlaywrightError as e:
            self.log.warning(f"{self.account.login}: сетка публикаций недоступна ({e})")
            return []
        return [
            href if href.startswith("http") else f"{self.base_url}{href}"
            for href in hrefs
        ]


def publish_sync(account: Account, video_path: Path, caption: str) -> tuple[PublishResult, dict]:
    """Весь путь в браузере: вход, загрузка, подтверждение."""
    with SocialMediaPublisher(account) as publisher:
        publisher.login()
        result = publisher.upload_video(video_path, caption)
        return result, publisher.session_state()


async def publish(account: Account, video_path: Path, caption: str) -> tuple[PublishResult, dict]:
    """Асинхронная обёртка: браузер работает в отдельном потоке."""
    return await asyncio.to_thread(publish_sync, account, video_path, caption)


def check_account_sync(account: Account) -> tuple[dict, dict]:
    """Проверка аккаунта: жива ли сессия и что с профилем (ТЗ 4.1).

    Именно `resume_session`, а не `login`. Проверка отвечает на вопрос «этот
    аккаунт ещё работает», и вход паролем на него не отвечает — он его
    подменяет. Хуже того: страница входа с датацентрового адреса отдаёт 429,
    и проверка раз в шесть часов превращалась бы в регулярный стук в неё с
    того же IP, с которого мы публикуем.

    Сессия мертва — так и скажем. Дальше человек нажимает «Войти вручную».
    """
    with SocialMediaPublisher(account) as publisher:
        publisher.resume_session()
        return publisher.read_profile(), publisher.session_state()


async def check_account(account: Account) -> tuple[dict, dict]:
    return await asyncio.to_thread(check_account_sync, account)


def recent_post_urls_sync(account: Account) -> list[str]:
    """Чтение профиля по сохранённой сессии, без входа паролем."""
    with SocialMediaPublisher(account) as publisher:
        publisher.resume_session()
        return publisher.recent_post_urls()


async def recent_post_urls(account: Account) -> list[str]:
    return await asyncio.to_thread(recent_post_urls_sync, account)


def collect_stats_sync(account: Account, post_urls: list[str]) -> tuple[dict[str, dict], dict]:
    """Метрики нескольких роликов за один вход в браузер.

    Просмотры берём с сетки профиля — на странице ролика их нет. Одной
    загрузки сетки хватает на все ролики сразу, поэтому она идёт первой.
    """
    collected: dict[str, dict] = {}
    with SocialMediaPublisher(account) as publisher:
        # По сохранённой сессии, а не паролем: метрики — чтение, ради него
        # входить заново незачем, а страница входа с датацентрового адреса
        # отвечает 429. Сессия мертва — так и скажем, дальше человек нажмёт
        # «Войти вручную».
        publisher.resume_session()
        просмотры = publisher.read_reel_views()
        for url in post_urls:
            stats = publisher.read_post_stats(url)
            код = publisher._reel_code(url)
            if код and код in просмотры:
                stats = dict(stats or {})
                stats["views"] = просмотры[код]
            if stats:
                collected[url] = stats
        return collected, publisher.session_state()


async def collect_stats(account: Account, post_urls: list[str]) -> tuple[dict[str, dict], dict]:
    return await asyncio.to_thread(collect_stats_sync, account, post_urls)
