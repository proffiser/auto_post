"""Открыть TikTok в браузере и дождаться, пока вы войдёте руками.

НЕ РАБОТАЕТ, и это проверено. 08.09.2026 перебрали десктопный и мобильный
отпечатки, чистый профиль, три разных прокси, вход паролем и вход по
QR-коду — TikTok отказывает каждый раз, хотя тот же аккаунт спокойно
работает в обычном браузере и в приложении. Площадка заворачивает
авторизацию именно из браузера под управлением Playwright; к тому же выводу
пришли авторы `wkaisertexas/tiktok-uploader`.

Рабочий путь — `import_tiktok_session.py`: вы входите в своём обычном
браузере, а сюда переносятся готовые куки. Этот скрипт оставлен на случай,
если площадка смягчится, и как описание того, что уже пробовали.

Зачем именно так. У Instagram вход можно автоматизировать: форма обычная, а
двухфакторный код мы генерируем сами через `pyotp`. У TikTok на входе стоит
пазл-капча со слайдером, которая селекторами не берётся, — поэтому по
договорённости публикатор в аккаунт не логинится вовсе и работает только на
готовой сессии. Эту сессию и заводит настоящий скрипт.

Что происходит: поднимается браузер с профилем аккаунта и его прокси, вы
логинитесь сами, а как только появляется кука сессии — профиль и куки
сохраняются. Дальше публикатор берёт их и форму входа не открывает.

Прокси обязателен по той же причине, что и в Instagram: если войти с одного
адреса, а публиковать с другого, площадка увидит смену IP у свежей сессии.

Запуск из папки backend:

    .venv\\Scripts\\python.exe tools\\open_tiktok.py --login ИМЯ --proxy "socks5://..."

Окно остаётся открытым, пока вы его не закроете.
"""

import argparse
import json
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

БАЗА = "https://www.tiktok.com"

# Куки, по которым видно, что вход состоялся. TikTok кладёт несколько; хватает
# любой из этих — они появляются одновременно с авторизацией.
ПРИЗНАКИ_ВХОДА = ("sessionid", "sessionid_ss", "sid_tt")

# Страница загрузки живёт только в десктопной версии, поэтому по умолчанию и
# сессию заводим десктопную — иначе публикатор получит разметку, которой не ждёт.
#
# Ключ `--mobile` заводит её с мобильного отпечатка. Нужен, когда десктопный
# вход упирается в «слишком много попыток»: мобильному вебу площадка мерит
# лимиты отдельно. Куки принадлежат контексту, а не странице, поэтому добытая
# так сессия работает и в десктопной разметке — тем же приёмом входит
# инстаграмный публикатор (`_promote_to_desktop`). Профиль браузера при этом
# отдельный: смешивать в одной папке два отпечатка нельзя.
ДЕСКТОП = device_emulation.DesktopProfile(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    1440,
    900,
)


def сохранить(context, имя: str) -> Path:
    """Куки контекста в файл — тем же форматом, что у Instagram."""
    СЕССИИ.mkdir(exist_ok=True)
    путь = СЕССИИ / f"tiktok-{имя}.json"
    путь.write_text(
        json.dumps({"cookies": context.cookies()}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    return путь


def вошли(context) -> bool:
    имена = {кука.get("name") for кука in context.cookies()}
    return any(признак in имена for признак in ПРИЗНАКИ_ВХОДА)


def main() -> int:
    parser = argparse.ArgumentParser(description="Открыть TikTok и дождаться входа")
    parser.add_argument("--login", required=True, help="имя аккаунта — для имён файлов")
    parser.add_argument(
        "--proxy",
        help="адрес прокси аккаунта. Без него сессия заведётся с вашего адреса, "
             "а публиковать мы будем с серверного — площадка увидит расхождение",
    )
    parser.add_argument(
        "--channel",
        default="chrome",
        help="канал браузера. По умолчанию настоящий Chrome — тот же, что на сервере: "
             "встроенный Chromium собран без H.264 и видео в форму не отдаёт",
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="голый Chrome: без наших подмен и без CDP-эмуляции. Нужен, когда "
             "площадка отклоняет вход, а в обычном браузере он проходит — "
             "каждая подмена сама по себе повод для подозрений",
    )
    parser.add_argument(
        "--mobile",
        action="store_true",
        help="войти с мобильного отпечатка. Помогает, когда десктопный вход "
             "упёрся в «слишком много попыток»",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="стереть профиль браузера перед запуском",
    )
    доводы = parser.parse_args()

    профиль = ПРОФИЛИ / (
        f"tiktok-{доводы.login}-mob" if доводы.mobile else f"tiktok-{доводы.login}"
    )
    if доводы.fresh and профиль.exists():
        shutil.rmtree(профиль, ignore_errors=True)
        print("  Профиль браузера очищен.")
    профиль.mkdir(parents=True, exist_ok=True)

    relay = None
    настройки_прокси = None
    if доводы.proxy:
        разобранный = parse_proxy(доводы.proxy)
        if разобранный and str(разобранный.get("server", "")).startswith("socks"):
            # Chromium не умеет SOCKS5 с логином и паролем — поднимаем локальный
            # переходник, который авторизуется сам. Тот же приём, что в бою.
            relay = SocksRelay(upstream_from(разобранный))
            настройки_прокси = {"server": relay.start()}
        else:
            настройки_прокси = разобранный

    print("=" * 64)
    print("  Открываю TikTok. Войдите в окне браузера сами.")
    print(f"  Аккаунт: {доводы.login}")
    # Через `describe`: в адресе прокси лежат логин и пароль, и печатать их
    # в терминал нельзя.
    print(f"  Прокси: {proxies.describe(доводы.proxy) if доводы.proxy else 'нет, ваш адрес'}")
    print(f"  Отпечаток: {'мобильный' if доводы.mobile else 'десктопный'}")
    print(f"  Профиль браузера: {профиль}")
    print("=" * 64)
    print("  Как войдёте — сессия сохранится сама, я об этом напишу.")
    print("  Окно можно закрыть, когда закончите.")
    print()

    try:
        with sync_playwright() as p:
            канал = (доводы.channel or "").strip()
            общее = {
                "user_data_dir": str(профиль),
                "headless": False,
                "proxy": настройки_прокси,
                # Playwright по умолчанию поднимает Chrome с
                # `--enable-automation`. Флаг зажигает плашку «браузером
                # управляет автоматизация» и виден странице; обычный Chrome
                # его не несёт, а мы притворяемся именно им.
                "ignore_default_args": ["--enable-automation"],
                **({"channel": канал} if канал else {}),
            }
            if доводы.mobile:
                # Вьюпорт, touch и мобильный User-Agent ставит сам Playwright;
                # согласованность Client Hints доберёт `apply_mobile` ниже.
                context = p.chromium.launch_persistent_context(
                    **общее,
                    args=["--disable-blink-features=AutomationControlled"],
                    **device_emulation.mobile_context_options(),
                )
            else:
                context = p.chromium.launch_persistent_context(
                    **общее,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--start-maximized",
                    ],
                    viewport=None,
                    locale="ru-RU",
                    user_agent=ДЕСКТОП.user_agent,
                )
            if not доводы.raw:
                context.add_init_script(device_emulation.ANTIDETECT_SCRIPT)

            page = context.pages[0] if context.pages else context.new_page()
            cdp = device_emulation.open_session(context, page)
            # Тот же согласованный отпечаток, что у публикатора: часовой пояс,
            # Client Hints, метрики экрана.
            пояс = device_emulation.timezone_for(доводы.login)
            if доводы.raw:
                # Ни Client Hints, ни метрик, ни пояса: любая правка через CDP
                # оставляет след, а мы притворяемся обычным браузером.
                print("  Режим: голый Chrome, подмен нет")
            elif доводы.mobile:
                device_emulation.apply_mobile(cdp, timezone=пояс)
            else:
                device_emulation.apply_desktop(cdp, page, ДЕСКТОП, timezone=пояс)
            page.goto(f"{БАЗА}/", wait_until="domcontentloaded", timeout=60000)

            уже = вошли(context)
            if уже:
                print("  Сессия из профиля уже живая — вход не нужен.")
                путь = сохранить(context, доводы.login)
                print(f"  Сессия сохранена: {путь}\n")

            while True:
                try:
                    if not context.pages:
                        break
                    if not уже and вошли(context):
                        уже = True
                        print("\n  ВХОД ВЫПОЛНЕН.")
                        путь = сохранить(context, доводы.login)
                        print(f"  Сессия сохранена: {путь}")
                        print("\n  Можно закрывать окно — или пройдите на /upload,")
                        print("  если хотите заодно посмотреть форму загрузки.\n")
                    time.sleep(2)
                except Exception:
                    # Окно закрыли — это штатное завершение, а не сбой.
                    break

            if уже:
                # Куки могли обновиться, пока вы ходили по сайту.
                try:
                    сохранить(context, доводы.login)
                except Exception:
                    pass
            print("  Окно закрыто." + ("" if уже else " Вход так и не выполнен."))
            return 0 if уже else 1
    finally:
        if relay is not None:
            relay.stop()


if __name__ == "__main__":
    raise SystemExit(main())
