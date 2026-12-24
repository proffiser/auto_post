"""Вход в Instagram в видимом браузере — чтобы смотреть, где ломается.

Повторяет ровно то, что делает боевой публикатор (`app/services/publisher.py`
и `device_emulation.py`): мобильная эмуляция через CDP, вход, затем перевод в
десктопный режим. Отличий три, и все ради наблюдения:

* окно браузера видимое, действия замедлены;
* каждый шаг печатается и, по желанию, ждёт нажатия Enter;
* ответы Instagram на запрос с учётными данными выводятся дословно — по ним
  видно, проверила площадка пароль или отказала раньше.

Запуск из папки backend:

    .venv\\Scripts\\python.exe tools\\watch_login.py --login ИМЯ_АККАУНТА

Пароль спросит при запуске и на экране не покажет. Прокси не используется,
пока не указан явно:

    ... --login ИМЯ --proxy socks5://логин:пароль@host:port

Ключи: --fast без пауз, --desktop войти по-старому (десктопный режим) —
второй нужен, только чтобы своими глазами увидеть разницу.
"""

import argparse
import getpass
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright  # noqa: E402

from app.services import device_emulation  # noqa: E402
from app.services.socks_relay import SocksRelay, upstream_from  # noqa: E402
from app.services.publisher import parse_proxy  # noqa: E402

СНИМКИ = Path(__file__).resolve().parent / "снимки-входа"

ДЕСКТОП = device_emulation.DesktopProfile(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    1440,
    900,
)

ИНТЕРЕСНЫЕ_ОТВЕТЫ: list[str] = []


def шаг(номер: str, текст: str) -> None:
    print(f"\n[{номер}] {текст}", flush=True)


def подождать(пауза: bool, секунд: float = 2.0) -> None:
    if пауза:
        input("      ...Enter — дальше ")
    else:
        time.sleep(секунд)


def снимок(page, имя: str) -> None:
    СНИМКИ.mkdir(exist_ok=True)
    путь = СНИМКИ / f"{имя}.png"
    try:
        page.screenshot(path=str(путь))
        print(f"      снимок: {путь}")
    except Exception as e:
        print(f"      снимок не вышел: {e}")


def запомнить_ответ(response, метка: str) -> None:
    """Ответы на запросы, где встретился логин: по ним и видно вердикт."""
    запрос = response.request
    if запрос.method != "POST" or метка not in (запрос.post_data or ""):
        return
    try:
        тело = response.text()[:300]
    except Exception as e:
        тело = f"<не прочитать: {e}>"
    адрес = запрос.url.split("?")[0].replace("https://www.instagram.com", "")
    ИНТЕРЕСНЫЕ_ОТВЕТЫ.append(f"{response.status} {адрес}\n      {тело}")
    print(f"\n      >>> Instagram ответил на вход: {response.status} {адрес}")
    print(f"      >>> {тело[:200]}")


def разобрать_доводы() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Вход в Instagram под наблюдением")
    parser.add_argument("--login", required=True, help="имя аккаунта Instagram")
    parser.add_argument("--password", help="пароль; без него спросит при запуске")
    parser.add_argument("--proxy", help="адрес прокси; по умолчанию без прокси")
    parser.add_argument("--totp", help="TOTP-секрет, если включена 2FA")
    parser.add_argument("--fast", action="store_true", help="не ждать Enter между шагами")
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="войти в десктопном режиме — так было раньше, для сравнения",
    )
    return parser.parse_args()


def main() -> int:
    доводы = разобрать_доводы()
    пароль = доводы.password or getpass.getpass("Пароль (не отображается): ")
    пауза = not доводы.fast

    print("=" * 66)
    print(f"  Аккаунт: {доводы.login}")
    print(f"  Режим:   {'десктопный (как было)' if доводы.desktop else 'мобильный (как сейчас)'}")
    print(f"  Прокси:  {доводы.proxy or 'нет, ваш обычный адрес'}")
    print("=" * 66)

    relay = None
    настройки_прокси = None
    if доводы.proxy:
        разобранный = parse_proxy(доводы.proxy)
        if разобранный and str(разобранный.get("server", "")).startswith("socks"):
            relay = SocksRelay(upstream_from(разобранный))
            настройки_прокси = {"server": relay.start()}
        else:
            настройки_прокси = разобранный

    try:
        return прогон(доводы, пароль, пауза, настройки_прокси)
    finally:
        if relay is not None:
            relay.stop()


def прогон(доводы, пароль: str, пауза: bool, настройки_прокси) -> int:
    with sync_playwright() as p:
        шаг("1", "Открываю браузер. Окно должно появиться на экране.")
        browser = p.chromium.launch(
            headless=False,
            slow_mo=350,  # замедление, чтобы действия было видно
            proxy=настройки_прокси,
            args=["--disable-blink-features=AutomationControlled", "--start-maximized"],
        )

        if доводы.desktop:
            context = browser.new_context(
                locale="ru-RU",
                viewport={"width": ДЕСКТОП.width, "height": ДЕСКТОП.height},
                user_agent=ДЕСКТОП.user_agent,
            )
        else:
            context = browser.new_context(**device_emulation.mobile_context_options())
        context.add_init_script(device_emulation.ANTIDETECT_SCRIPT)

        page = context.new_page()
        page.on("response", lambda r: запомнить_ответ(r, доводы.login))

        cdp = device_emulation.open_session(context, page)
        if not доводы.desktop:
            шаг("2", "Включаю мобильную эмуляцию (метрики экрана, touch, Client Hints).")
            device_emulation.apply_mobile(cdp)
        else:
            шаг("2", "Мобильную эмуляцию НЕ включаю — так делали раньше.")

        print("      браузер представляется так:")
        page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        for имя, выражение in {
            "UA": "() => navigator.userAgent",
            "Client Hints": "() => (navigator.userAgentData?.brands || []).map(b => b.brand).join(', ')",
            "мобильный": "() => navigator.userAgentData?.mobile",
            "webdriver": "() => navigator.webdriver",
        }.items():
            try:
                print(f"        {имя}: {page.evaluate(выражение)}")
            except Exception:
                pass

        шаг("3", "Открыл главную Instagram. Посмотрите, что видно в окне.")
        снимок(page, "1-главная")
        подождать(пауза)

        поле_логина = page.locator(
            "input[name='email'], input[name='username'], input[autocomplete='username']"
        ).first
        if not поле_логина.is_visible(timeout=6000):
            шаг("4", "Формы на главной нет — перехожу на страницу входа.")
            try:
                page.goto(
                    "https://www.instagram.com/accounts/login/",
                    wait_until="domcontentloaded", timeout=60000,
                )
            except Exception as e:
                print(f"      ПЕРЕХОД НЕ УДАЛСЯ: {str(e).splitlines()[0][:110]}")
                print("      Обычно это 429: площадка не отдаёт страницу входа с этого адреса.")
                снимок(page, "2-страница-входа-не-открылась")
                return завершить(page, browser, пауза, успех=False)
            page.wait_for_timeout(4000)
            поле_логина = page.locator(
                "input[name='email'], input[name='username'], input[autocomplete='username']"
            ).first

        if not поле_логина.is_visible(timeout=6000):
            шаг("!", "Форма входа так и не появилась. Дальше идти некуда.")
            снимок(page, "2-формы-нет")
            return завершить(page, browser, пауза, успех=False)

        шаг("5", "Форма входа найдена. Ввожу логин.")
        поле_логина.fill(доводы.login)
        подождать(пауза, 1.0)

        шаг("6", "Ввожу пароль.")
        page.locator("input[name='pass'], input[type='password']").first.fill(пароль)
        снимок(page, "3-форма-заполнена")
        подождать(пауза, 1.0)

        шаг("7", "Нажимаю «Войти». Смотрите на окно и на вывод ниже.")
        кнопка = page.locator(
            "//div[@role='button'][normalize-space()='Войти' or normalize-space()='Log in']"
            " | //button[normalize-space()='Войти' or normalize-space()='Log in']"
        ).first
        if кнопка.is_visible(timeout=4000):
            кнопка.click()
        else:
            page.locator("input[name='pass'], input[type='password']").first.press("Enter")

        for _ in range(20):
            page.wait_for_timeout(1000)
            if any(c["name"] == "sessionid" for c in context.cookies()):
                break

        вошли = any(c["name"] == "sessionid" for c in context.cookies())
        снимок(page, "4-после-входа")

        код = page.locator(
            "input[autocomplete='one-time-code'], input[name='verificationCode']"
        ).first
        if not вошли and код.is_visible(timeout=2500):
            шаг("8", "Instagram просит код двухфакторной авторизации.")
            if доводы.totp:
                import pyotp
                код.fill(pyotp.TOTP(доводы.totp).now())
                page.locator(
                    "//div[@role='button'][contains(., 'Подтвердить')]"
                    " | //button[contains(., 'Подтвердить')]"
                ).first.click()
            else:
                введённый = input("      Введите код из приложения: ").strip()
                код.fill(введённый)
                page.keyboard.press("Enter")
            page.wait_for_timeout(10000)
            вошли = any(c["name"] == "sessionid" for c in context.cookies())
            снимок(page, "5-после-2fa")

        print()
        print("=" * 66)
        if вошли:
            print("  ВХОД ВЫПОЛНЕН — кука sessionid получена.")
        else:
            print("  ВОЙТИ НЕ УДАЛОСЬ — куки sessionid нет.")
        print(f"  Текст на странице: {page.inner_text('body')[:200]}")
        if ИНТЕРЕСНЫЕ_ОТВЕТЫ:
            print("  Ответы Instagram на отправку формы:")
            for строка in ИНТЕРЕСНЫЕ_ОТВЕТЫ:
                print(f"    {строка}")
        else:
            print("  Запрос с учётными данными не зафиксирован — форма его не отправила.")
        print("=" * 66)

        if вошли and not доводы.desktop:
            шаг("9", "Перевожу сессию в десктопный режим — публикации создаются только там.")
            device_emulation.apply_desktop(cdp, page, ДЕСКТОП)
            page.goto("https://www.instagram.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)
            снимок(page, "6-десктоп")
            держится = any(c["name"] == "sessionid" for c in context.cookies())
            print(f"      сессия после перевода: {'жива' if держится else 'потеряна'}")

        return завершить(page, browser, пауза, успех=вошли)


def завершить(page, browser, пауза: bool, *, успех: bool) -> int:
    print()
    print(f"  Снимки экрана: {СНИМКИ}")
    if пауза:
        input("  Окно останется открытым. Осмотрите его и нажмите Enter, чтобы закрыть. ")
    browser.close()
    return 0 if успех else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nпрервано")
        sys.exit(130)
