"""Публикация в TikTok через браузер (ТЗ, пункт 7 плана — вторая площадка).

Отличие от Instagram одно, но определяющее: **входить нельзя**. TikTok
заворачивает авторизацию из браузера под управлением Playwright — 08.09.2026
мы перебрали десктопный и мобильный отпечатки, чистый профиль, три разных
прокси, вход паролем и вход по QR-коду, и площадка отказала каждый раз, хотя
тот же аккаунт спокойно работал в обычном браузере и в приложении. К тому же
выводу независимо пришли авторы `wkaisertexas/tiktok-uploader`.

Поэтому здесь нет ни формы входа, ни двухфакторной аутентификации, ни пароля.
Публикатор работает на готовых куках, снятых из обычного браузера
(`tools/import_tiktok_session.py` кладёт их в `accounts.session_data`), и
страницу входа не открывает вовсе. Если куки протухли — это `ErrorKind.auth`,
и лечится он переносом свежих, а не повтором задачи.

Второе отличие: сессия сразу десктопная. Форма загрузки живёт только в
десктопной версии студии, мобильной разметки у неё нет — то есть приём
«войти с телефона, потом перейти в десктоп», нужный Instagram, здесь не к
месту.

Остальное унаследовано: замок на единственный браузер, прокси с переходником
для SOCKS5, эмуляция устройства, поиск по списку вариантов селекторов, пауза
между действиями.
"""

import random
import re
import time
import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from app.core.config import settings
from app.services import device_emulation
from app.services.publisher import (
    АРГУМЕНТЫ_ЗАПУСКА,
    Account,
    ErrorKind,
    PublishError,
    PublishResult,
    SocialMediaPublisher,
    fingerprint_for,
)

# Сколько ждём, пока площадка примет и обработает файл. Ролики у нас
# трёхминутные и под сотню мегабайт, а студия ещё и перекодирует их у себя —
# инстаграмных 60 секунд тут не хватит.
UPLOAD_TIMEOUT = 600.0

# Ссылка на опубликованный ролик: /@имя/video/1234567890.
POST_URL_PATTERN = re.compile(r"/@[\w.\-]+/video/(\d+)")


def parse_studio_item(raw: dict) -> dict | None:
    """Метрики ролика из ответа TikTok Studio. Неполные строки пропускаем."""
    try:
        item_id = str(raw["item_id"])
        post_time = int(raw["post_time"])
        stats = {
            "views": int(raw["play_count"]),
            "likes": int(raw["like_count"]),
            "comments": int(raw["comment_count"]),
            "shares": int(raw["share_count"]),
        }
    except (KeyError, TypeError, ValueError):
        return None
    if not item_id.isdigit() or post_time <= 0 or any(n < 0 for n in stats.values()):
        return None
    return {"item_id": item_id, "post_time": post_time, **stats}


class TikTokPublisher(SocialMediaPublisher):
    """Одна сессия браузера под один TikTok-аккаунт.

    Использование то же, что у инстаграмного, но `login()` ничего не вводит:

        with TikTokPublisher(account) as publisher:
            publisher.login()          # только проверяет куки
            result = publisher.upload_video(path, caption)
    """

    def __init__(self, account: Account, видимый_экран: str | None = None) -> None:
        super().__init__(account, platform="tiktok", видимый_экран=видимый_экран)
        self.base_url = self.selectors["urls"]["main"].rstrip("/")

    # ── Ручной вход ─────────────────────────────────────────────────────────

    def открыть_вход(self) -> None:
        """Открыть форму входа TikTok по почте или имени пользователя.

        Раньше ручной вход всегда вёл на Instagram: `manual_login` создавал
        базовый публикатор, а у того площадка по умолчанию инстаграмная.
        Владелец TikTok-аккаунта нажимал «Войти вручную» и видел чужой сайт.

        Идём сразу на форму, а не на общий `/login`: там сначала выбор способа
        (QR, телефон, почта, Google), и до полей человеку три клика мышью в
        окне VNC.
        """
        адрес = self.selectors["urls"].get("login") or f"{self.base_url}/login"
        self.page.goto(адрес, wait_until="domcontentloaded")

    def вход_состоялся(self) -> bool:
        """У TikTok признак один — кука `sessionid`.

        Инстаграмной доппроверки «лента признаёт нас вошедшими» здесь нет и не
        нужно: публикатор и так работает ровно на этой куке (см. `login`).
        """
        return self._has_session_cookie()

    def подставить_учётные_данные(self) -> bool:
        """Заполнить форму входа сохранёнными логином и паролем.

        Форму заполняем, но **не отправляем**: кнопку «Войти» и капчу жмёт
        человек. Полностью машинный вход TikTok заворачивает — 08.09.2026 это
        перебрали на трёх прокси, двух отпечатках и чистом профиле. Здесь
        машина только избавляет от набора длинного пароля в окне VNC.

        Инстаграмный `подставить_учётные_данные` сюда не годится: он умеет
        экран «Продолжить как …» и поле двухфакторной, которых тут нет.
        """
        поле = self._find("login", "username_input", timeout=2)
        пароль = self._find("login", "password_input", timeout=2)
        if поле is None or пароль is None:
            return False

        подставили = False
        try:
            # Только пустые поля: если человек уже начал набирать сам, его
            # ввод главнее нашего.
            if not (поле.input_value() or "").strip():
                поле.fill(self.account.login)
                подставили = True
            if not (пароль.input_value() or "").strip():
                пароль.fill(self.account.password)
                подставили = True
        except PlaywrightError as e:
            self.log.debug(f"Подстановка не прошла: {e}")
            return False

        if подставили:
            self.log.info(f"{self.account.login}: логин и пароль подставлены")
        return подставили

    # ── Жизненный цикл ──────────────────────────────────────────────────────

    def _launch(self) -> None:
        """Запуск браузера. Сразу десктопный — мобильной студии не существует.

        Инстаграмный `_launch` стартует в мобильной эмуляции, потому что там
        десктопный вход отклоняют. Здесь входа нет вовсе, а форма загрузки
        десктопная, так что мобильный этап был бы лишним переключением на
        пустом месте.
        """
        self._desktop = device_emulation.DesktopProfile(*fingerprint_for(self.account.id))
        # Мобильного этапа здесь нет, но скрипт правок один на обе эмуляции и
        # выбирает набор сам — значит оба набора надо ему дать.
        self._mobile = device_emulation.mobile_for(self.account.id)
        width, height = self._desktop.width, self._desktop.height
        user_agent = self._desktop.user_agent
        profile_dir = settings.browser_profiles_path / f"tiktok-{self.account.id}"
        profile_dir.mkdir(parents=True, exist_ok=True)

        self._playwright = sync_playwright().start()
        # channel=chrome — по той же причине, что у Instagram: встроенный
        # Chromium собран без H.264, и видео в форму не отдаётся.
        канал = settings.playwright_channel.strip()
        self._context = self._playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            proxy=self._browser_proxy(),
            args=АРГУМЕНТЫ_ЗАПУСКА,
            # Замок профиля и видимый экран — общие для всех площадок, см.
            # `_параметры_запуска`. Раньше эти строки жили отдельно в каждом
            # `_launch` и разъехались: у TikTok остался headless, и ручной
            # вход показывал чёрный экран.
            **self._параметры_запуска(profile_dir),
            **({"channel": канал} if канал else {}),
            viewport={"width": width, "height": height},
            user_agent=user_agent,
            locale="ru-RU",
        )
        self._context.set_default_timeout(30_000)
        self._context.add_init_script(
            device_emulation.antidetect_script(
                self._mobile, self._desktop, device_emulation.семя_для(self.account.id)
            )
        )

        куки = (self.account.session_data or {}).get("cookies") or []
        if куки:
            # Куки кладём до первого перехода: иначе площадка успеет отдать
            # страницу гостю и увести на форму входа.
            try:
                self._context.add_cookies(куки)
            except PlaywrightError as e:
                raise PublishError(
                    ErrorKind.auth, f"Куки аккаунта не легли в браузер: {e}"
                ) from e

        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._cdp = device_emulation.open_session(self._context, self._page)
        device_emulation.apply_desktop(
            self._cdp, self._page, self._desktop, timezone=self._timezone
        )
        self._is_mobile = False
        self._записать_отпечаток()

    # ── «Вход» ──────────────────────────────────────────────────────────────

    def login(self) -> None:
        """Проверка сессии. Ничего не вводит и формы входа не открывает.

        Признак живой сессии — та же страница загрузки: если куки протухли,
        студия уводит на вход, и поля файла на странице не будет.
        """
        куки = (self.account.session_data or {}).get("cookies") or []
        if not any(к.get("name") == "sessionid" for к in куки):
            raise PublishError(
                ErrorKind.auth,
                f"У {self.account.login} нет куки sessionid. Войти автоматически "
                "TikTok не даёт — перенесите сессию из обычного браузера "
                "(tools/import_tiktok_session.py).",
            )
        self.log.info(f"{self.account.login}: работаем на перенесённой сессии")

    # ── Проверка аккаунта ───────────────────────────────────────────────────

    def проверить_сессию(self) -> None:
        """Убедиться, что площадка принимает сохранённые куки.

        `login()` смотрит только наличие `sessionid` в сохранённой сессии —
        этого мало: кука бывает на месте и уже недействительна. Настоящий
        ответ даёт студия: примет куки — отдаст форму загрузки, не примет —
        уведёт на вход.

        Проверка читающая: страницу открываем, ничего не заполняем и не
        отправляем.
        """
        self._open_upload_form()
        self.log.info(f"{self.account.login}: сессия принята студией")

    def read_profile(self) -> dict:
        """Данные профиля TikTok.

        Отдельно от инстаграмного: там профиль лежит по `/имя/`, здесь — по
        `/@имя`, и разметка своя. Раньше этот метод доставался по наследству
        вместе с адресом instagram.com — см. `check_account_sync` ниже.
        """
        адрес = f"{self.base_url}/@{self.account.login}"
        try:
            self.page.goto(адрес, wait_until="domcontentloaded")
            time.sleep(2)
        except PlaywrightError as e:
            self.log.warning(f"{self.account.login}: профиль не открылся ({e})")
            return {"available": False, "followers": None}

        if self._find("profile", "unavailable_marker") is not None:
            return {"available": False, "followers": None}

        return {"available": True, "followers": self._read_number("profile", "followers")}

    # ── Публикация ──────────────────────────────────────────────────────────

    def _find_attached(self, *keys: str, timeout: float = 0):
        """Первый элемент из списка селекторов, БЕЗ требования видимости.

        Унаследованный `_find` проверяет `is_visible()`, и для поля выбора
        файла это неверно: TikTok прячет `<input type=file>` за стилизованной
        кнопкой, поэтому оно невидимо всегда. Проверено 08.09.2026 —
        разведчик с `wait_for_selector` по умолчанию отчитывался «поля нет»
        на всех трёх адресах, хотя поле было в разметке.
        """
        предел = time.monotonic() + timeout
        while True:
            for селектор in self._paths(*keys):
                локатор = self.page.locator(селектор).first
                try:
                    локатор.wait_for(state="attached", timeout=500)
                    return локатор
                except PlaywrightError:
                    continue
            if time.monotonic() >= предел:
                return None
            time.sleep(0.5)

    def _open_upload_form(self) -> None:
        """Открыть форму загрузки. Ждём поле, а не время.

        Все известные адреса ведут на /tiktokstudio/upload, перебор — страховка
        от смены маршрута. Ждать надо именно появления поля: на холодную студия
        успевает отрисовать только оболочку, и фиксированная пауза давала
        ложное «формы нет».
        """
        последняя = None
        for адрес in self.selectors["urls"]["upload"]:
            try:
                self.page.goto(адрес, wait_until="domcontentloaded", timeout=60_000)
            except PlaywrightError as e:
                последняя = e
                continue
            self._dismiss_dialogs()
            if self._find_attached("create", "file_input", timeout=25) is not None:
                return
            self.log.debug(f"{адрес}: поля файла не дождался")

        # Формы нет ни по одному адресу. Самая частая причина — протухшие
        # куки: тогда студия увела нас на вход.
        адрес_сейчас = self.page.url
        if "login" in адрес_сейчас or "/foryou" in адрес_сейчас:
            raise PublishError(
                ErrorKind.auth,
                f"{self.account.login}: сессия не принята, студия увела на "
                f"{адрес_сейчас}. Нужны свежие куки из обычного браузера.",
            )
        raise PublishError(
            ErrorKind.timeout,
            f"Форма загрузки не открылась ни по одному адресу (сейчас "
            f"{адрес_сейчас}){f': {последняя}' if последняя else ''}",
        )

    def upload_video(self, video_path: Path, caption: str) -> PublishResult:
        """Загрузка ролика и публикация."""
        if not video_path.exists():
            raise PublishError(ErrorKind.unknown, f"Файл не найден: {video_path}")

        # Сколько публикаций было ДО. Единственный надёжный признак успеха —
        # прирост этого числа: интерфейс формы после нажатия «Опубликовать»
        # ничего не сообщает, адрес страницы не меняется, а публичный профиль
        # у TikTok регулярно не отрисовывается вовсе (проверено 08.09.2026 на
        # первой боевой публикации — ролик ушёл, а публикатор отчитался
        # таймаутом).
        было = self._count_posts()

        self._open_upload_form()

        поле = self._find_attached("create", "file_input", timeout=10)
        if поле is None:
            raise PublishError(ErrorKind.timeout, "Поле выбора файла пропало со страницы")
        try:
            поле.set_input_files(str(video_path), timeout=120_000)
        except PlaywrightError as e:
            raise PublishError(ErrorKind.rejected, f"Площадка не приняла файл: {e}") from e
        self.log.info(f"{self.account.login}: файл отдан, жду обработку")

        self._await_processing()
        # Модалка «Включить автоматическую проверку контента?» всплывает
        # именно здесь и перекрывает форму. Ждём, пока затемнение уйдёт: она
        # появляется с задержкой, и разовой попытки закрыть окна не хватает.
        self._clear_overlays()

        подпись = self._find("create", "caption_field", timeout=30)
        if подпись is None:
            raise PublishError(ErrorKind.timeout, "Поле подписи не появилось")
        self._fill_caption(подпись, caption)
        self._pause()

        self._clear_overlays()
        self._await_post_button()
        if not self._click("create", "post_button", timeout=20):
            raise PublishError(ErrorKind.timeout, "Кнопка публикации не нажалась")
        self.log.info(f"{self.account.login}: нажата публикация")

        return self._await_publication(было)

    def _await_processing(self) -> None:
        """Дождаться, пока площадка примет и обработает файл."""
        предел = time.monotonic() + UPLOAD_TIMEOUT
        while time.monotonic() < предел:
            причина = self._reject_reason()
            if причина:
                raise PublishError(ErrorKind.rejected, причина)
            # Второй экран появился — значит файл принят.
            if self._find("create", "caption_field", timeout=2) is not None:
                return
            time.sleep(2)
        raise PublishError(
            ErrorKind.timeout,
            f"Площадка не обработала файл за {UPLOAD_TIMEOUT / 60:.0f} минут",
        )

    def _clear_overlays(self, timeout: float = 40.0) -> None:
        """Закрыть модальные окна и дождаться, пока они перестанут ловить клики.

        Разового `_dismiss_dialogs()` мало. Модалка «Включить автоматическую
        проверку контента?» всплывает не сразу после того, как файл принят, а
        через несколько секунд — то есть уже ПОСЛЕ разовой попытки закрыть
        окна. 08.09.2026 на этом сорвалась вторая публикация: клик по полю
        подписи ушёл в затемнение, Playwright написал «subtree intercepts
        pointer events» и молча ретраил, пока не кончился таймаут.

        Поэтому закрываем в цикле и уходим только когда затемнения на странице
        действительно нет.
        """
        предел = time.monotonic() + timeout
        while True:
            видно = False
            for селектор in self._paths("overlay"):
                локатор = self.page.locator(селектор).first
                try:
                    if локатор.is_visible(timeout=500):
                        видно = True
                        break
                except PlaywrightError:
                    continue
            if not видно:
                return
            self._dismiss_dialogs()
            if time.monotonic() >= предел:
                self.log.warning(
                    f"{self.account.login}: модальное окно не закрылось за "
                    f"{timeout:.0f}с — пробую работать сквозь него"
                )
                return
            time.sleep(2)

    def _await_post_button(self) -> None:
        """Дождаться, пока кнопка публикации станет активной.

        Появление поля подписи означает лишь, что файл начали принимать, — а
        публиковать можно только после того, как площадка его дозагрузит и
        обработает. Пока это не так, кнопка неактивна, и клик по ней прошёл бы
        вхолостую. На пятимегабайтном ролике разница незаметна, на наших
        стомегабайтных — минуты.
        """
        предел = time.monotonic() + UPLOAD_TIMEOUT
        while time.monotonic() < предел:
            причина = self._reject_reason()
            if причина:
                raise PublishError(ErrorKind.rejected, причина)
            кнопка = self._find("create", "post_button", timeout=2)
            if кнопка is not None:
                try:
                    if кнопка.is_enabled(timeout=2_000):
                        return
                except PlaywrightError:
                    pass
            time.sleep(3)
        raise PublishError(
            ErrorKind.timeout,
            f"Кнопка публикации так и не стала активной за "
            f"{UPLOAD_TIMEOUT / 60:.0f} минут — площадка не дообработала файл",
        )

    def _reject_reason(self) -> str | None:
        отказ = self._find("create", "rejected_marker", timeout=0)
        if отказ is None:
            return None
        try:
            текст = (отказ.inner_text(timeout=3_000) or "").strip()
        except PlaywrightError:
            текст = ""
        return текст or "Площадка отклонила ролик"

    def _fill_caption(self, поле, caption: str) -> None:
        """Заполнить подпись и убедиться, что она набралась целиком.

        Поле — `contenteditable`, а не `input`, и площадка сама подставляет
        туда имя файла. Без очистки текст склеился бы с этим именем.

        Печатаем медленно и с проверкой. Быстрый ввод (15 мс на символ)
        09.09.2026 дал в живой публикации вот что:

            «в России #однаждыросси #урлскиепельмениОднажд»
            вместо «Однажды в России #однаждывроссии #уральскиепельмени»

        Слово из начала уехало в конец, из хэштегов выпали буквы. Причина —
        гонка: редактор TikTok перестраивает содержимое на лету (ловит
        хэштеги, показывает подсказки, двигает курсор), и часть нажатий
        приходится на момент, когда он уже переписал поле. Поэтому пауза
        больше, а результат сверяется с исходником.
        """
        if not caption:
            self._очистить_подпись(поле)
            return

        for попытка in range(1, 4):
            self._очистить_подпись(поле)
            try:
                # Печатаем, а не вставляем: площадка ловит хэштеги и
                # упоминания на ввод, и вставленный целиком текст остаётся
                # простым.
                # Скорость выбирается на публикацию, а не прописывается:
                # ровно 60 мс на знак каждый раз — такой же узнаваемый
                # признак, как и подстановка текста целиком. У инстаграмной
                # подписи это уже сделано так же.
                поле.type(caption, delay=random.uniform(45.0, 95.0), timeout=120_000)
            except PlaywrightError as e:
                raise PublishError(ErrorKind.unknown, f"Не удалось ввести подпись: {e}") from e

            # Даём редактору доработать: подсказку хэштега он может закрыть
            # уже после последнего нажатия.
            time.sleep(2)
            вышло = self._прочитать_подпись(поле)
            if self._совпадает(вышло, caption):
                if попытка > 1:
                    self.log.info(f"{self.account.login}: подпись набралась с {попытка}-й попытки")
                return
            self.log.warning(
                f"{self.account.login}: подпись набралась неверно "
                f"(попытка {попытка}): {вышло!r}"
            )

        raise PublishError(
            ErrorKind.unknown,
            f"Подпись не удалось набрать за три попытки — публикация отменена. "
            f"Последнее, что вышло: {вышло!r}",
        )

    def _очистить_подпись(self, поле) -> None:
        """Опустошить поле подписи вместе с подставленным именем файла.

        Очистку обязательно проверяем. `Control+A` попадает в поле только
        если фокус действительно в нём, а это не всегда так: 09.09.2026 на
        новом аккаунте очистка молча не срабатывала, и каждая повторная
        попытка ДОПИСЫВАЛА текст к прежнему. В итоге подпись выглядела как
        три склеенные копии плюс имя файла.
        """
        for приём in ("fill", "клавиши"):
            try:
                поле.click(timeout=10_000)
                time.sleep(0.4)
                if приём == "fill":
                    # Playwright умеет `fill` и для contenteditable: он сам
                    # выделяет содержимое и заменяет его.
                    поле.fill("", timeout=10_000)
                else:
                    self.page.keyboard.press("Control+A")
                    time.sleep(0.2)
                    self.page.keyboard.press("Delete")
                time.sleep(0.5)
            except PlaywrightError as e:
                self.log.debug(f"Очистка подписи приёмом «{приём}» не прошла: {e}")
                continue
            if not self._прочитать_подпись(поле):
                return
            self.log.debug(f"После очистки приёмом «{приём}» поле не пустое")

        raise PublishError(
            ErrorKind.unknown,
            "Поле подписи не очищается — публикация отменена, иначе текст "
            "склеится с прежним содержимым.",
        )

    def _прочитать_подпись(self, поле) -> str:
        try:
            return " ".join((поле.inner_text(timeout=5_000) or "").split())
        except PlaywrightError:
            return ""

    @staticmethod
    def _совпадает(вышло: str, ожидалось: str) -> bool:
        """Сверка без придирок к пробелам.

        Точное равенство требовать нельзя: редактор оборачивает хэштеги в
        свои узлы, и между ними появляются лишние пробелы. А вот пропавшие
        или переставленные буквы такая сверка ловит.
        """
        убрать = str.maketrans("", "", "  \n\t")
        return вышло.translate(убрать) == ожидалось.translate(убрать)

    def _count_posts(self) -> int | None:
        """Сколько публикаций в студии. None — страницу прочитать не вышло.

        Считаем строки списка, а не разбираем надпись «Публикации: N»:
        надпись переводится вместе с интерфейсом, а `data-tt` у строки — нет.
        """
        адрес = self.selectors["content"]["url"]
        try:
            # `networkidle` здесь недопустим: у TikTok постоянные соединения,
            # и ожидание тишины в сети не наступает никогда — проверено,
            # `goto` отваливался по таймауту в 90 секунд.
            self.page.goto(адрес, wait_until="domcontentloaded", timeout=60_000)
        except PlaywrightError as e:
            self.log.debug(f"Список публикаций не открылся: {e}")
            return None
        self._dismiss_dialogs()
        for селектор in self._paths("content", "row"):
            try:
                self.page.wait_for_selector(селектор, state="attached", timeout=15_000)
            except PlaywrightError:
                continue
            return self.page.locator(селектор).count()
        # Строк нет — это законно, если публикаций ещё не было.
        return 0

    def read_studio_stats(self) -> list[dict]:
        """Прочитать ID и счётчики роликов из списка Studio за один заход.

        Публичный профиль TikTok бывает недоступен даже при рабочей Studio.
        Поэтому слушаем ответ, которым сама Studio наполняет таблицу, а не
        сопоставляем одинаковые строки по позиции или пытаемся угадать URL.
        """
        items: dict[str, dict] = {}
        received = False
        complete = False

        def capture(response) -> None:
            nonlocal received, complete
            if urlsplit(response.url).path != "/tiktok/creator/manage/item_list/v1/":
                return
            try:
                body = response.json()
            except (PlaywrightError, ValueError):
                return
            if not isinstance(body, dict) or not isinstance(body.get("item_list"), list):
                return
            received = True
            for raw in body["item_list"]:
                if isinstance(raw, dict) and (item := parse_studio_item(raw)) is not None:
                    items[item["item_id"]] = item
            if body.get("has_more") is False:
                complete = True

        self.page.on("response", capture)
        try:
            self.page.goto(
                self.selectors["content"]["url"],
                wait_until="domcontentloaded",
                timeout=60_000,
            )
            deadline = time.monotonic() + 20
            started = time.monotonic()
            while time.monotonic() < deadline:
                self.page.wait_for_timeout(500)
                if complete and (items or time.monotonic() - started >= 3):
                    break
        except PlaywrightError as e:
            raise PublishError(ErrorKind.timeout, f"Список TikTok Studio не открылся: {e}") from e
        finally:
            self.page.remove_listener("response", capture)

        if not received:
            kind = ErrorKind.auth if "login" in self.page.url else ErrorKind.timeout
            raise PublishError(kind, f"TikTok Studio не отдала список роликов ({self.page.url})")
        if not complete:
            raise PublishError(ErrorKind.timeout, "Список роликов TikTok Studio прочитан не полностью")
        return list(items.values())

    # Слова, по которым в строке студии видно, что ролик ещё не выпущен.
    # Колонка приватности у вышедшего показывает «Все»/«Everyone», у ролика на
    # рассмотрении — отметку проверки, у скрытого — «Только я».
    НЕ_ВЫПУЩЕН = (
        "провер", "рассмотр", "review", "processing", "обработ",
        "только я", "only you", "private", "черновик", "draft",
    )

    def _строка_студии(self) -> str:
        """Текст первой строки списка публикаций. Пусто — прочитать не вышло."""
        for селектор in self._paths("content", "row"):
            try:
                строка = self.page.locator(селектор).first
                if not строка.is_visible(timeout=2_000):
                    continue
                return " ".join((строка.inner_text(timeout=3_000) or "").split())
            except PlaywrightError:
                continue
        return ""

    def _выпущен(self) -> bool | None:
        """Вышел ли свежий ролик. None — состояние прочитать не удалось.

        Смотрим ту же строку, по которой считали прирост. Она знает больше
        счётчика: там есть колонка приватности и отметка проверки, а прирост
        числа строк не отличает вышедшее от лежащего на рассмотрении.
        """
        текст = self._строка_студии().lower()
        if not текст:
            return None
        if any(слово in текст for слово in self.НЕ_ВЫПУЩЕН):
            self.log.info(f"{self.account.login}: в студии ролик ещё не выпущен — «{текст[:70]}»")
            return False
        return True

    def _await_publication(self, было: int | None) -> PublishResult:
        """Дождаться подтверждения — по приросту числа публикаций.

        Почему так, а не по интерфейсу. На первой боевой выкладке 08.09.2026
        форма после нажатия «Опубликовать» не показала ни маркера успеха, ни
        смены адреса, а публичный профиль отдал собственную ошибку площадки.
        Ролик при этом ушёл, и публикатор объявил таймаут — то есть ложный
        отказ, а он дороже всего: задача идёт на повтор и публикует второй раз.

        Список в студии от этого свободен: он отдаётся сразу и не зависит от
        того, что показала форма.
        """
        предел = time.monotonic() + 300
        отказ_до = time.monotonic() + 45  # первые секунды следим за отказом

        while time.monotonic() < предел:
            # Отказ ищем только пока мы ещё на форме: уйдя со страницы, мы
            # всё равно его не увидим, а лишние проверки замедляют опрос.
            if time.monotonic() < отказ_до:
                причина = self._reject_reason()
                if причина:
                    raise PublishError(ErrorKind.rejected, причина)
                if self._find("create", "success_marker", timeout=1) is not None:
                    self.log.info(f"{self.account.login}: интерфейс подтвердил публикацию")
                    # Правило одно на всю функцию: доказательство выхода —
                    # ссылка, и ничто другое. Маркер в интерфейсе говорит лишь
                    # «форма отработала». 26.09.2026 публикация 147 ушла отсюда
                    # в «опубликовано» с пустой ссылкой — я починил ветку со
                    # счётчиком и пропустил соседнюю в той же функции.
                    ссылка = self._find_post_url()
                    return self._published(ссылка, ждёт_проверки=not ссылка)
                time.sleep(3)
                continue

            стало = self._count_posts()
            if стало is not None and (было is None or стало > было):
                self.log.info(
                    f"{self.account.login}: публикаций в студии {было} → {стало}"
                )
                # Прирост доказывает, что файл долетел, — и только это.
                #
                # Виден ли ролик людям, доказывает **ссылка на него**, и ничто
                # другое. 22.09.2026 публикация 104 ушла в «опубликовано» без
                # ссылки: строка в студии показывала приватность «Все», её
                # приняли за выход, а ролика не было. Так же выглядела и строка
                # публикации 95 днём раньше — «Все», 0 просмотров, профиль
                # пустой. Значит текст строки права перебить отсутствие ссылки
                # не имеет: «Все» говорит о настройке приватности, а не о том,
                # что площадка ролик выпустила.
                #
                # Состояние строки остаётся в журнале — оно полезно человеку,
                # когда он пойдёт разбираться, — но решения больше не принимает.
                ссылка = self._find_post_url()
                if ссылка:
                    return self._published(ссылка)
                состояние = self._выпущен()
                self.log.info(
                    f"{self.account.login}: ссылки на ролик нет; строка в студии "
                    f"{'выглядит выпущенной' if состояние else 'показывает, что ролик придержан'}"
                )
                return self._published(None, ждёт_проверки=True)
            time.sleep(10)

        # Не дождались — это **не отказ**, и повторять нельзя.
        #
        # К этому месту файл уже отдан площадке и кнопка публикации нажата.
        # Список в студии обновляется медленнее нашего окна: 24.09.2026 у
        # `Juliana.Kate3` ролики появлялись в нём спустя десятки минут, и за
        # пять минут прирост не успевал показаться. Публикация объявлялась
        # упавшей, задача шла на повтор — и загружала копию. В студии осели
        # три экземпляра одного ролика на каждую «упавшую» публикацию: 123 и
        # 124 ушли на площадку по три раза.
        #
        # Дублировать контент хуже, чем ждать. Поэтому уходим в `pending_review`:
        # `confirm_pending_posts` спросит студию и профиль позже, когда список
        # догонит, и доищет ссылку — или через сутки честно скажет, что ролика
        # нет.
        self.log.info(
            f"{self.account.login}: за 5 минут подтверждения нет (в студии было "
            f"{было}) — ждём площадку, повторять нельзя: файл уже отдан"
        )
        return self._published(None, ждёт_проверки=True)

    def _find_post_url(self) -> str | None:
        """Ссылка на свежий ролик из профиля. Часто её просто нет.

        Проверено 08.09.2026 после двух боевых публикаций: адреса поста в
        интерфейсе TikTok не найти нигде — ни в списке публикаций студии (там
        только обложка с непрозрачной ссылкой на CDN), ни в статистике, ни на
        публичном профиле, сетка которого регулярно отдаёт собственную ошибку
        площадки.

        Поэтому попытка одна и короткая: повезёт — вернём адрес, не повезёт —
        публикация всё равно засчитана, `post_url` останется пустым. Метрики
        для TikTok в любом случае придётся брать из таблицы в студии: там на
        каждую строку есть просмотры, лайки и комментарии, и это надёжнее
        разбора публичной страницы.
        """
        try:
            self.page.goto(
                f"{self.base_url}/@{self.account.login}",
                wait_until="domcontentloaded",
                timeout=60_000,
            )
        except PlaywrightError:
            return None
        self._dismiss_dialogs()
        ссылка = self._find("profile", "latest_post", timeout=8)
        if ссылка is None:
            return None
        try:
            адрес = ссылка.get_attribute("href", timeout=5_000)
        except PlaywrightError:
            return None
        if not адрес:
            return None
        return адрес if адрес.startswith("http") else f"{self.base_url}{адрес}"

    def _published(
        self, url: str | None, *, recovered: bool = False, ждёт_проверки: bool = False
    ) -> PublishResult:
        if ждёт_проверки:
            self.log.info(
                f"{self.account.login}: файл принят, но публичной страницы у ролика "
                f"ещё нет — ждём площадку"
            )
            return PublishResult(post_url=url, recovered=recovered, ждёт_проверки=True)
        подпись = " (по профилю)" if recovered else ""
        self.log.info(f"{self.account.login}: опубликовано{подпись}: {url or 'без ссылки'}")
        return PublishResult(post_url=url, recovered=recovered)


def подтвердить_sync(account: Account, номер_публикации: str | None = None) -> tuple[str | None, bool]:
    """Вышел ли наконец ролик. Возвращает (ссылка, выпущен).

    Для публикаций, застрявших в `pending_review`: файл площадка приняла, а
    публичной страницы у ролика тогда ещё не было. Спрашиваем то же самое, что
    и при публикации, — строку в студии и профиль, — но уже спустя время.

    `выпущен=False` означает «всё ещё держат», а не отказ: решение, сколько
    ждать, принимает вызывающая задача.
    """
    with TikTokPublisher(account) as publisher:
        publisher.login()
        publisher._count_posts()  # открывает список студии
        выпущен = publisher._выпущен()
        if выпущен is not True:
            return None, False
        return publisher._find_post_url(), True


async def подтвердить(
    account: Account, номер_публикации: str | None = None
) -> tuple[str | None, bool]:
    """Подпись общая с ветками API: обе лежат в одной таблице `ПОДТВЕРЖДАЮЩИЕ`.

    Браузерной ветке номер не нужен — публикацию там никто не нумерует, — но
    принять его она обязана, иначе таблица перестала бы быть таблицей.
    """
    import asyncio

    return await asyncio.to_thread(подтвердить_sync, account, номер_публикации)


# Открытая справка TikTok об одном ролике. Браузер для неё не нужен — обычный
# запрос, и отвечает она честно: по живому ролику отдаёт данные, по выдуманному
# возвращает `{"message": "Something went wrong", "code": 400}`.
OEMBED = "https://www.tiktok.com/oembed"


def _public_video_item(number: str, login: str, *, timeout: float = 20.0) -> dict | None:
    """Return a verified item from TikTok's anonymous public video page.

    oEmbed can respond with 429 even while the video itself is publicly
    accessible. A successful HTTP response alone is insufficient because
    TikTok also returns its error page with HTTP 200.
    """
    if not re.fullmatch(r"\d{15,20}", number) or not re.fullmatch(r"[\w.]+", login):
        return None
    url = f"https://www.tiktok.com/@{login}/video/{number}"
    try:
        response = httpx.get(url, timeout=httpx.Timeout(timeout,connect=min(3.0,timeout) if timeout<20 else timeout), headers={"User-Agent": "Mozilla/5.0"})
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    match = re.search(
        r'<script\s+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
        response.text, re.S,
    )
    if match is None:
        return None
    try:
        detail = json.loads(match.group(1))["__DEFAULT_SCOPE__"]["webapp.video-detail"]
        item = detail["itemInfo"]["itemStruct"]
        author = item["author"]["uniqueId"]
        if (detail.get("statusCode") != 0 or str(item["id"]) != number
                or author.casefold() != login.casefold()):
            return None
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None
    return item


def public_video_detail(number: str, login: str) -> tuple[str, str, datetime] | None:
    item = _public_video_item(number, login)
    if item is None:
        return None
    try:
        caption = str(item.get("desc") or "")
        created = datetime.fromtimestamp(int(item["createTime"]), UTC)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None
    url = f"https://www.tiktok.com/@{login}/video/{number}"
    return url, caption, created


def public_video_stats(number: str, login: str) -> dict[str, int] | None:
    item = _public_video_item(number, login,timeout=settings.stats_public_timeout_seconds)
    if item is None:
        return None
    stats = item.get("stats") or {}
    try:
        return {
            key: max(0, int(stats[source]))
            for key, source in (("views", "playCount"), ("likes", "diggCount"),
                                ("comments", "commentCount"), ("shares", "shareCount"))
        }
    except (KeyError, TypeError, ValueError):
        return None


def канонический_адрес(номер: str, логин: str) -> str | None:
    """Адрес ролика по его номеру. `None` — такого ролика нет.

    Зачем через oEmbed, а не склейкой. Postmypost отдаёт адрес без имени автора
    (`@/video/<номер>`), и подставить туда наш логин нельзя: он не совпадает с
    именем на площадке. 24.09.2026 у аккаунта, который у нас записан как
    `darwin.w`, настоящее имя оказалось `darwin.w1w` — oEmbed это и показал в
    `author_url`. Собранный «на глаз» адрес открывался бы не туда, а метрики
    сопоставляются как раз по адресу.

    Заодно это проверка существования: пока площадка ролик не выпустила, oEmbed
    отвечает отказом, и мы честно продолжаем ждать вместо того, чтобы записать
    адрес, по которому ничего нет.
    """
    предполагаемый = f"https://www.tiktok.com/@{логин}/video/{номер}"
    try:
        ответ = httpx.get(OEMBED, params={"url": предполагаемый}, timeout=20.0)
    except httpx.HTTPError:
        return None
    if ответ.status_code >= 400:
        return None
    try:
        тело = ответ.json()
    except ValueError:
        return None
    if тело.get("code") or тело.get("type") != "video":
        return None
    автор = (тело.get("author_url") or "").rstrip("/")
    if not автор:
        # Ролик есть, а имени автора нет — берём то, что предполагали: адрес
        # всё равно рабочий, TikTok находит ролик по номеру.
        return предполагаемый
    return f"{автор}/video/{номер}"


def check_account_sync(account: Account) -> tuple[dict, dict]:
    """Проверка TikTok-аккаунта для мониторинга.

    Своя, а не инстаграмная. До 15.09.2026 мониторинг звал `check_account` из
    `publisher.py` для аккаунта любой площадки — то есть нёс куки TikTok на
    instagram.com. Там они, разумеется, не принимались, и каждые шесть часов
    рабочий TikTok-аккаунт уходил на паузу с приговором «сессия отвергнута
    площадкой». `5x4esxblgdtioputs` в этот день опубликовал ролик в 10:00 и
    был объявлен мёртвым в 12:36.

    Пароля здесь нет и быть не может: TikTok заворачивает вход из-под
    Playwright, аккаунт живёт на перенесённых куках.
    """
    with TikTokPublisher(account) as publisher:
        publisher.login()
        publisher.проверить_сессию()
        return publisher.read_profile(), publisher.session_state()


async def check_account(account: Account) -> tuple[dict, dict]:
    """Асинхронная обёртка: браузер работает в отдельном потоке."""
    import asyncio

    return await asyncio.to_thread(check_account_sync, account)


def publish_sync(account: Account, video_path: Path, caption: str) -> tuple[PublishResult, dict]:
    with TikTokPublisher(account) as publisher:
        publisher.login()
        result = publisher.upload_video(video_path, caption)
        return result, publisher.session_state()


async def publish(account: Account, video_path: Path, caption: str) -> tuple[PublishResult, dict]:
    """Асинхронная обёртка: браузер работает в отдельном потоке."""
    import asyncio

    return await asyncio.to_thread(publish_sync, account, video_path, caption)


def collect_studio_stats_sync(account: Account) -> tuple[list[dict], dict]:
    """Счётчики TikTok и обновлённая сессия из одного браузерного захода."""
    with TikTokPublisher(account) as publisher:
        if account.proxy:
            # Prime Chromium's proxy-auth cache before its first HTTPS CONNECT.
            # A failed first CONNECT can otherwise send a valid Studio session
            # to Chrome's error page. No TikTok cookies go to this origin.
            try:
                publisher.page.goto("http://example.com/", wait_until="domcontentloaded", timeout=15_000)
            except PlaywrightError:
                raise PublishError(ErrorKind.timeout, "Не удалось подготовить прокси для чтения TikTok Studio") from None
        publisher.login()
        return publisher.read_studio_stats(), publisher.session_state()


async def collect_studio_stats(account: Account) -> tuple[list[dict], dict]:
    import asyncio

    return await asyncio.to_thread(collect_studio_stats_sync, account)
