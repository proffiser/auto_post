"""Просто открыть Instagram в браузере и дождаться, пока вы войдёте.

Окно обычное, десктопное, ничем не управляем — вход делаете руками. Смысл
скрипта в том, что происходит после: как только появляется кука `sessionid`,
сессия сохраняется в файл. Её потом можно положить аккаунту на сервере, и
публикатор будет работать на готовой сессии, не открывая форму входа совсем
(он и так сначала проверяет живую сессию, см. `publisher.login`).

Профиль браузера тоже сохраняется — в следующий раз вход уже не потребуется.

Запуск из папки backend:

    .venv\\Scripts\\python.exe tools\\open_instagram.py --login ИМЯ_АККАУНТА

Окно остаётся открытым, пока вы его не закроете.
"""

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright  # noqa: E402

from app.services import device_emulation  # noqa: E402
from app.services import proxies  # noqa: E402
from app.services.publisher import parse_proxy  # noqa: E402
from app.services.socks_relay import SocksRelay, upstream_from  # noqa: E402

ЗДЕСЬ = Path(__file__).resolve().parent
ПРОФИЛИ = ЗДЕСЬ / "профили-браузера"
СЕССИИ = ЗДЕСЬ / "сессии"

# Куки, без которых сессия бесполезна.
ОБЯЗАТЕЛЬНЫЕ = ("sessionid", "ds_user_id", "csrftoken")


def сохранить(context, имя: str) -> Path:
    СЕССИИ.mkdir(exist_ok=True)
    путь = СЕССИИ / f"{имя}.json"
    куки = context.cookies()
    путь.write_text(
        json.dumps({"cookies": куки}, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return путь


ДЕСКТОП = device_emulation.DesktopProfile(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    1440,
    900,
)


def войти(page, логин: str, пароль: str, секрет: str) -> None:
    """Заполнить форму входа мобильной версии.

    Форма живёт на /accounts/login/, а не на главной, и открывать её надо
    после главной: та ставит начальные куки.
    """
    print("  Пробую войти сам…")
    page.wait_for_timeout(5000)
    поле = page.locator("input[name='email'], input[name='username']").first
    try:
        видно = поле.is_visible(timeout=5000)
    except Exception:
        видно = False
    if not видно:
        try:
            page.goto("https://www.instagram.com/accounts/login/",
                      wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"  страница входа не открылась: {str(e).splitlines()[0][:80]}")
            return
        page.wait_for_timeout(6000)
        поле = page.locator("input[name='email'], input[name='username']").first
        try:
            видно = поле.is_visible(timeout=6000)
        except Exception:
            видно = False
    if not видно:
        print("  формы входа нет — войдите руками")
        return

    поле.fill(логин)
    page.wait_for_timeout(700)
    page.locator("input[name='pass'], input[type='password']").first.fill(пароль)
    page.wait_for_timeout(700)
    кнопка = page.locator(
        "//div[@role='button'][normalize-space()='Войти' or normalize-space()='Log in']"
        " | //button[normalize-space()='Войти' or normalize-space()='Log in']"
    ).first
    try:
        if кнопка.is_visible(timeout=4000):
            кнопка.click()
        else:
            page.locator("input[name='pass'], input[type='password']").first.press("Enter")
    except Exception as e:
        print(f"  не нажалось: {str(e).splitlines()[0][:70]}")
        return
    page.wait_for_timeout(12000)

    код = page.locator("input[autocomplete='one-time-code'], input[name='verificationCode']").first
    try:
        нужен = код.is_visible(timeout=4000)
    except Exception:
        нужен = False
    if нужен and секрет:
        import pyotp
        print("  запрошен код 2FA, ввожу из секрета")
        код.fill(pyotp.TOTP(секрет).now())
        page.wait_for_timeout(600)
        try:
            page.locator(
                "//div[@role='button'][contains(., 'Подтвердить') or contains(., 'Confirm')]"
                " | //button[contains(., 'Подтвердить') or contains(., 'Confirm')]"
            ).first.click(timeout=6000)
        except Exception:
            код.press("Enter")
        page.wait_for_timeout(12000)
    elif нужен:
        print("  запрошен код 2FA, а секрета нет — введите руками")

    print(f"  на странице: {page.inner_text('body')[:110].replace(chr(10), ' | ')}")


def перевести_в_десктоп(cdp, page) -> None:
    """Снять мобильную эмуляцию и растянуть окно до десктопного размера."""
    device_emulation.apply_desktop(cdp, page, ДЕСКТОП)
    try:
        # Вьюпорт мы не фиксировали, поэтому размер задаёт само окно —
        # его и меняем, иначе десктопная вёрстка ужмётся в телефонную ширину.
        цель = cdp.send("Browser.getWindowForTarget")
        cdp.send(
            "Browser.setWindowBounds",
            {
                "windowId": цель["windowId"],
                "bounds": {"windowState": "normal",
                           "width": ДЕСКТОП.width, "height": ДЕСКТОП.height},
            },
        )
    except Exception as e:
        print(f"  окно растянуть не вышло: {str(e).splitlines()[0][:70]}")
    page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)


def main() -> int:
    parser = argparse.ArgumentParser(description="Открыть Instagram и дождаться входа")
    parser.add_argument("--login", default="instagram", help="имя аккаунта — для имени файла")
    parser.add_argument("--proxy", help="адрес прокси; по умолчанию без прокси")
    parser.add_argument(
        "--channel",
        default="chrome",
        help="канал браузера. По умолчанию настоящий Chrome — тот же, что на "
             "сервере. Встроенный Chromium не читает H.264 и вдобавок не "
             "открывает профиль, который уже открывали Chrome",
    )
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="открыть десктопную версию. По умолчанию мобильная: десктопную "
             "форму входа Instagram отклоняет, не проверяя пароль",
    )
    parser.add_argument(
        "--keep-mobile",
        action="store_true",
        help="остаться в мобильном виде после входа. По умолчанию окно "
             "переключается в десктоп — публикации создаются только там",
    )
    parser.add_argument(
        "--session",
        help="файл с сохранённой сессией: куки подставятся до открытия "
             "страницы, и вход руками не понадобится",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="стереть профиль браузера перед запуском. На залежавшемся "
             "профиле вход часто не проходит вовсе",
    )
    доводы = parser.parse_args()

    профиль = ПРОФИЛИ / доводы.login
    if доводы.fresh and профиль.exists():
        # Старый профиль тащит за собой куки и следы прошлых попыток, и вход
        # на нём нередко не проходит вовсе. Чистим — сессия всё равно
        # сохраняется отдельным файлом.
        shutil.rmtree(профиль, ignore_errors=True)
        print("  Профиль браузера очищен.")
    профиль.mkdir(parents=True, exist_ok=True)

    relay = None
    настройки_прокси = None
    if доводы.proxy:
        разобранный = parse_proxy(доводы.proxy)
        if разобранный and str(разобранный.get("server", "")).startswith("socks"):
            relay = SocksRelay(upstream_from(разобранный))
            настройки_прокси = {"server": relay.start()}
        else:
            настройки_прокси = разобранный

    print("=" * 64)
    print("  Открываю Instagram. Войдите в окне браузера сами.")
    print(f"  Аккаунт для имени файла: {доводы.login}")
    # Через `describe`, а не строкой как есть: в адресе прокси лежат логин и
    # пароль, и печатать их в терминал (а значит и в логи, и в скриншоты
    # переписки) нельзя.
    print(f"  Прокси: {proxies.describe(доводы.proxy) if доводы.proxy else 'нет, ваш обычный адрес'}")
    print(f"  Браузер: {доводы.channel or 'встроенный Chromium'}"
          f", вид: {'десктопный' if доводы.desktop else 'мобильный'}")
    print(f"  Профиль браузера: {профиль}")
    print("=" * 64)
    print("  Как войдёте — сессия сохранится сама, я об этом напишу.")
    print("  Окно можно закрыть, когда закончите.")
    print()

    try:
        with sync_playwright() as p:
            канал = (доводы.channel or "").strip()
            # Вход открываем в мобильной версии: десктопную форму Instagram
            # отклоняет, не проверяя пароль (см. device_emulation). Десктоп
            # оставлен ключом — он нужен разве что для сравнения.
            окно = "--start-maximized" if доводы.desktop else (
                f"--window-size={device_emulation.MOBILE_WIDTH},"
                f"{device_emulation.MOBILE_HEIGHT}"
            )
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(профиль),
                headless=False,
                proxy=настройки_прокси,
                **({"channel": канал} if канал else {}),
                args=["--disable-blink-features=AutomationControlled", окно],
                # Вьюпорт задаёт размер окна, а не настройки контекста: иначе
                # после снятия мобильной эмуляции страница осталась бы в
                # телефонной ширине.
                viewport=None,
                locale="ru-RU",
                user_agent=None if доводы.desktop else device_emulation.MOBILE_USER_AGENT,
            )
            context.add_init_script(device_emulation.ANTIDETECT_SCRIPT)

            if доводы.session:
                # Куки кладём в контекст до первого перехода: иначе Instagram
                # успевает отдать страницу для гостя, и сессия «не видна».
                данные = json.loads(Path(доводы.session).read_text(encoding="utf-8"))
                куки = данные.get("cookies") or данные
                context.add_cookies(куки)
                print(f"  Подставлена сессия: {len(куки)} кук из {доводы.session}")

            page = context.pages[0] if context.pages else context.new_page()
            cdp = device_emulation.open_session(context, page)
            if not доводы.desktop:
                # Одного user_agent мало: без согласованных Client Hints и
                # touch площадка видит расхождение и режет вход.
                device_emulation.apply_mobile(cdp)
            page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)

            # Пароль и TOTP берём из окружения, а не из аргументов: в списке
            # процессов командная строка видна целиком.
            пароль = os.environ.get("IG_PASSWORD", "")
            секрет = os.environ.get("IG_TOTP", "")
            есть_сессия = any(c["name"] == "sessionid" for c in context.cookies())
            if пароль and not есть_сессия:
                войти(page, доводы.login, пароль, секрет)

            вошли = False
            while True:
                time.sleep(2)
                try:
                    куки = {c["name"] for c in context.cookies()}
                except Exception:
                    # Контекст закрыт — значит окно закрыли.
                    break

                if not вошли and "sessionid" in куки:
                    вошли = True
                    путь = сохранить(context, доводы.login)
                    нехватка = [имя for имя in ОБЯЗАТЕЛЬНЫЕ if имя not in куки]
                    print()
                    print("  ВХОД ВЫПОЛНЕН.")
                    print(f"  Сессия сохранена: {путь}")
                    if нехватка:
                        print(f"  Внимание, не хватает куки: {', '.join(нехватка)}")
                    print()
                    if not доводы.desktop and not доводы.keep_mobile:
                        # Вход прошёл — дальше нужен десктоп: публикации
                        # создаются только в нём. Переключаем то же окно,
                        # сессия при этом остаётся, куки принадлежат
                        # контексту, а не странице.
                        перевести_в_десктоп(cdp, page)
                        print("  Окно переведено в десктопный вид — можно выкладывать.")
                    elif доводы.keep_mobile:
                        print("  Остаюсь в мобильном виде — как просили.")
                    print("  Закройте окно, когда закончите.")
                    print()

            if вошли:
                # Перед закрытием окна куки могли обновиться — перечитывать
                # уже поздно, но файл записан в момент входа и этого хватает.
                print("  Окно закрыто. Файл сессии на месте.")
            else:
                print("  Окно закрыто, вход так и не выполнен — сохранять нечего.")
            return 0 if вошли else 1
    finally:
        if relay is not None:
            relay.stop()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nпрервано")
        sys.exit(130)
