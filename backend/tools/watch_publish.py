"""Публикация ролика в видимом браузере — чтобы смотреть каждый шаг.

Повторяет то, что делает публикатор на сервере: те же селекторы из
`selectors.yaml`, тот же порядок действий, тот же Chrome. Отличия только ради
наблюдения — окно видимое, действия замедлены, между шагами паузы.

Браузер запускается через канал `chrome`, а не встроенный Chromium: последний
собран без H.264 и AAC, и Instagram отвергает любой ролик со словами «Браузер
не смог считать этот видеофайл».

Профиль браузера общий с `open_instagram.py`, поэтому если вы уже входили
через него — вход не потребуется. Если сессии нет, скрипт подождёт, пока вы
войдёте руками.

Запуск из папки backend:

    .venv\\Scripts\\python.exe tools\\watch_publish.py --login ИМЯ ^
        --video tools\\ролики\\проверка.mp4 --caption "Текст подписи"

Пока не передан --publish, кнопка «Поделиться» не нажимается: скрипт доходит
до неё, показывает готовую публикацию и останавливается.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import Error as PlaywrightError, sync_playwright  # noqa: E402

from app.services import device_emulation  # noqa: E402
from app.services.publisher import load_selectors, parse_proxy  # noqa: E402
from app.services.socks_relay import SocksRelay, upstream_from  # noqa: E402

ЗДЕСЬ = Path(__file__).resolve().parent
ПРОФИЛИ = ЗДЕСЬ / "профили-браузера"
СНИМКИ = ЗДЕСЬ / "снимки-публикации"

СЕЛЕКТОРЫ = load_selectors("instagram")

ДЕСКТОП = device_emulation.DesktopProfile(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    1440,
    900,
)


ЖУРНАЛ = ЗДЕСЬ / "публикация.log"

# Сколько ждать подтверждения публикации. Три минуты оказались мало: окно
# закрывалось, пока Instagram ещё обрабатывал видео.
ОЖИДАНИЕ_ПУБЛИКАЦИИ = 480


def свежий_ролик(page, логин: str) -> str | None:
    """Ссылка на самый свежий ролик профиля — или None."""
    try:
        page.goto(
            f"https://www.instagram.com/{логин}/reels/",
            wait_until="domcontentloaded",
            timeout=60000,
        )
        page.wait_for_timeout(9000)
        ссылки = page.evaluate(
            "() => [...document.querySelectorAll('a[href*=\"/reel/\"]')]"
            ".slice(0, 3).map(a => a.getAttribute('href'))"
        )
        return ссылки[0] if ссылки else None
    except Exception as e:
        print(f"      профиль не открылся: {str(e).splitlines()[0][:70]}")
        return None


class Ветка:
    """Вывод одновременно в консоль и в файл.

    Окно смотрит человек, а журнал нужен, чтобы потом разобрать прогон — без
    него пришлось бы переписывать увиденное с экрана.
    """

    def __init__(self, поток, файл) -> None:
        self._поток = поток
        self._файл = файл

    def write(self, текст: str) -> int:
        self._файл.write(текст)
        self._файл.flush()
        return self._поток.write(текст)

    def flush(self) -> None:
        self._файл.flush()
        self._поток.flush()


def шаг(номер: str, текст: str) -> None:
    print(f"\n[{номер}] {текст}", flush=True)


def пауза(ждать: bool, секунд: float = 2.0) -> None:
    if ждать:
        input("      ...Enter — дальше ")
    else:
        time.sleep(секунд)


def снимок(page, имя: str) -> None:
    СНИМКИ.mkdir(exist_ok=True)
    путь = СНИМКИ / f"{имя}.png"
    try:
        page.screenshot(path=str(путь))
        print(f"      снимок: {путь.name}")
    except Exception as e:
        print(f"      снимок не вышел: {e}")


def найти(page, *ключи: str, таймаут: float = 15):
    """Первый видимый элемент по списку из selectors.yaml — как в публикаторе."""
    узел = СЕЛЕКТОРЫ
    for ключ in ключи:
        узел = узел[ключ]
    предел = time.monotonic() + таймаут
    while True:
        for селектор in узел:
            локатор = page.locator(селектор).first
            try:
                if локатор.is_visible(timeout=500):
                    return локатор, селектор
            except PlaywrightError:
                continue
        if time.monotonic() >= предел:
            return None, None
        time.sleep(0.5)


def нажать(page, *ключи: str, таймаут: float = 15) -> bool:
    локатор, селектор = найти(page, *ключи, таймаут=таймаут)
    if локатор is None:
        print(f"      не нашёл: {' / '.join(ключи)}")
        return False
    print(f"      сработал селектор: {селектор[:70]}")
    try:
        локатор.click(timeout=10_000)
        return True
    except PlaywrightError:
        try:
            локатор.evaluate("el => el.click()")
            return True
        except PlaywrightError as e:
            print(f"      клик не прошёл: {str(e).splitlines()[0][:70]}")
            return False


def закрыть_плашки(page) -> None:
    for селектор in СЕЛЕКТОРЫ["dismiss"]:
        локатор = page.locator(селектор).first
        try:
            if локатор.is_visible(timeout=400):
                локатор.click(timeout=4000)
                time.sleep(1)
        except PlaywrightError:
            continue


def доводы() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Публикация под наблюдением")
    parser.add_argument("--login", required=True, help="имя аккаунта Instagram")
    parser.add_argument("--video", required=True, help="путь к ролику")
    parser.add_argument("--caption", default="", help="подпись")
    parser.add_argument(
        "--proxy",
        help="адрес прокси. Выкладывать стоит с того же адреса, где входили: "
             "смена IP посреди сессии — верный способ её уронить",
    )
    parser.add_argument("--fast", action="store_true", help="не ждать Enter между шагами")
    parser.add_argument(
        "--publish",
        action="store_true",
        help="нажать «Поделиться». Без этого ключа скрипт остановится перед ней",
    )
    return parser.parse_args()


def main() -> int:
    a = доводы()
    ждать = not a.fast
    видео = Path(a.video).resolve()
    if not видео.exists():
        print(f"файла нет: {видео}")
        return 1

    профиль = ПРОФИЛИ / a.login
    профиль.mkdir(parents=True, exist_ok=True)

    print("=" * 66)
    print(f"  Аккаунт:    {a.login}")
    print(f"  Ролик:      {видео.name} ({видео.stat().st_size / 1024 / 1024:.1f} МБ)")
    print(f"  Подпись:    {a.caption or '(пусто)'}")
    print(f"  Публикуем:  {'ДА' if a.publish else 'нет — остановлюсь перед «Поделиться»'}")
    print("=" * 66)

    relay = None
    настройки_прокси = None
    if a.proxy:
        разобранный = parse_proxy(a.proxy)
        if разобранный and str(разобранный.get("server", "")).startswith("socks"):
            relay = SocksRelay(upstream_from(разобранный))
            настройки_прокси = {"server": relay.start()}
        else:
            настройки_прокси = разобранный

    with sync_playwright() as p:
        шаг("1", "Открываю Chrome в десктопном виде — выкладывать умеет только он.")
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(профиль),
            channel="chrome",
            headless=False,
            slow_mo=300,
            proxy=настройки_прокси,
            viewport=None,
            locale="ru-RU",
            args=["--disable-blink-features=AutomationControlled", "--start-maximized"],
        )
        context.add_init_script(device_emulation.ANTIDETECT_SCRIPT)
        page = context.pages[0] if context.pages else context.new_page()

        page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(5000)
        закрыть_плашки(page)

        if not any(c["name"] == "sessionid" for c in context.cookies()):
            шаг("2", "Сессии нет — войдите в окне сами. Жду.")
            while not any(c["name"] == "sessionid" for c in context.cookies()):
                time.sleep(3)
            print("      вход выполнен")
            page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
        else:
            шаг("2", "Сессия жива, вход не нужен.")

        закрыть_плашки(page)
        if "scraping_warning" in page.url:
            шаг("2а", "Предупреждение о сборе данных — закрываю.")
            нажать(page, "warning", "dismiss", таймаут=10)
            page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)

        снимок(page, "1-лента")
        пауза(ждать)

        шаг("3", "Жму «+» — создание публикации.")
        if not нажать(page, "create", "open_menu", таймаут=20):
            снимок(page, "ошибка-нет-кнопки")
            return завершить(context, ждать, relay=relay, успех=False)
        time.sleep(2)
        нажать(page, "create", "post_item", таймаут=5)

        диалог, _ = найти(page, "create", "dialog", таймаут=20)
        if диалог is None:
            print("      диалог не открылся")
            снимок(page, "ошибка-нет-диалога")
            return завершить(context, ждать, relay=relay, успех=False)
        снимок(page, "2-диалог")
        пауза(ждать)

        шаг("4", "Отдаю файл в форму. Здесь Instagram читает видео браузером.")
        page.locator(СЕЛЕКТОРЫ["create"]["file_input"][0]).first.set_input_files(
            str(видео), timeout=60_000
        )
        print("      файл отправлен, жду обработку")

        for секунда in range(0, 120, 5):
            time.sleep(5)
            отказ, _ = найти(page, "create", "rejected_marker", таймаут=0.5)
            if отказ is not None:
                print(f"      ПЛОЩАДКА ОТКАЗАЛА: {отказ.inner_text()[:120]}")
                снимок(page, "ошибка-файл-отвергнут")
                return завершить(context, ждать, relay=relay, успех=False)
            дальше, селектор = найти(page, "create", "next_button", таймаут=0.5)
            if дальше is not None:
                print(f"      готово за ~{секунда + 5} с, появилась кнопка «Далее»")
                break
        else:
            print("      кнопка «Далее» так и не появилась")
            снимок(page, "ошибка-нет-далее")
            return завершить(context, ждать, relay=relay, успех=False)

        снимок(page, "3-видео-загружено")
        пауза(ждать)

        шаг("5", "«Далее» — экран обрезки.")
        нажать(page, "create", "next_button", таймаут=15)
        time.sleep(3)
        снимок(page, "4-обрезка")
        пауза(ждать)

        шаг("6", "«Далее» — экран подписи.")
        нажать(page, "create", "next_button", таймаут=20)
        time.sleep(3)
        снимок(page, "5-подпись")

        поле, _ = найти(page, "create", "caption_field", таймаут=20)
        if поле is None:
            print("      поле подписи не найдено")
            снимок(page, "ошибка-нет-подписи")
            return завершить(context, ждать, relay=relay, успех=False)

        шаг("7", f"Ввожу подпись: {a.caption!r}")
        поле.click()
        time.sleep(0.5)
        поле.type(a.caption, delay=40)
        time.sleep(2)
        снимок(page, "6-подпись-введена")
        пауза(ждать)

        if not a.publish:
            шаг("8", "Останавливаюсь перед «Поделиться» — ключ --publish не передан.")
            print("      Всё готово к публикации. Осмотрите окно.")
            return завершить(context, ждать, relay=relay, успех=True)

        шаг("8", "Жму «Поделиться».")
        if not нажать(page, "create", "share_button", таймаут=20):
            снимок(page, "ошибка-нет-поделиться")
            return завершить(context, ждать, relay=relay, успех=False)

        # Instagram обрабатывает видео дольше, чем кажется: три минуты
        # оказались малы, окно закрылось посреди загрузки, и публикация не
        # состоялась. Ждём восемь и печатаем ход, чтобы было видно жизнь.
        for секунда in range(0, ОЖИДАНИЕ_ПУБЛИКАЦИИ, 5):
            time.sleep(5)
            готово, _ = найти(page, "create", "success_marker", таймаут=0.5)
            if готово is not None:
                print(f"      ОПУБЛИКОВАНО за ~{секунда + 5} с")
                снимок(page, "7-опубликовано")
                return завершить(context, ждать, relay=relay, успех=True)
            отказ, _ = найти(page, "create", "rejected_marker", таймаут=0.5)
            if отказ is not None:
                print(f"      ОТКАЗ: {отказ.inner_text()[:120]}")
                снимок(page, "ошибка-отказ-при-публикации")
                return завершить(context, ждать, relay=relay, успех=False)
            if секунда and секунда % 30 == 0:
                print(f"      ещё грузится, прошло {секунда} с")

        # Интерфейс мог зависнуть, а публикация всё-таки уйти. Боевой
        # публикатор в таком случае идёт в профиль и смотрит, не появился ли
        # свежий ролик, — здесь та же страховка.
        print("      подтверждения не дождался, проверяю профиль")
        снимок(page, "8-без-подтверждения")
        ссылка = свежий_ролик(page, a.login)
        if ссылка:
            print(f"      РОЛИК В ПРОФИЛЕ ЕСТЬ: {ссылка}")
            снимок(page, "9-найден-в-профиле")
            return завершить(context, ждать, relay=relay, успех=True)

        print("      в профиле ролика нет — публикация не прошла")
        return завершить(context, ждать, relay=relay, успех=False)


def завершить(context, ждать: bool, *, успех: bool, relay=None) -> int:
    print()
    print(f"  Снимки: {СНИМКИ}")
    if ждать:
        input("  Окно открыто. Нажмите Enter, чтобы закрыть. ")
    context.close()
    if relay is not None:
        relay.stop()
    return 0 if успех else 1


if __name__ == "__main__":
    with open(ЖУРНАЛ, "w", encoding="utf-8") as файл:
        sys.stdout = Ветка(sys.__stdout__, файл)
        try:
            код = main()
        except KeyboardInterrupt:
            print("\nпрервано")
            код = 130
        except Exception as e:  # noqa: BLE001 — журнал важнее красивой трассировки
            print(f"\nСБОЙ: {type(e).__name__}: {str(e).splitlines()[0][:200]}")
            код = 1
        finally:
            # Иначе интерпретатор при выходе попробует слить вывод в уже
            # закрытый файл.
            sys.stdout = sys.__stdout__
    sys.exit(код)
