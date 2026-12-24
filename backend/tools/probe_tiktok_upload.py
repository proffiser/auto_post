"""Разведка страницы загрузки TikTok: что там на самом деле в разметке.

Селекторы по памяти писать нельзя — тот же принцип, по которому эндпоинты API
брались из живой документации. Скрипт заходит на готовой сессии на страницу
загрузки и выписывает всё, за что можно зацепиться: поля файла, поля ввода,
кнопки с их подписями и `aria-label`. Плюс скриншот.

Ничего не публикует и файлов не отправляет: только смотрит. С ключом
`--video` кладёт ролик в поле выбора файла и показывает, что изменилось на
странице, — это нужно, чтобы увидеть второй экран (подпись, настройки,
кнопку публикации), который до выбора файла не существует. Кнопку публикации
скрипт не нажимает ни при каких условиях.

Сессия берётся из файла, который пишет `import_tiktok_session.py`, — то есть
из кук вашего обычного браузера. Входить отсюда бесполезно: TikTok
заворачивает авторизацию из управляемого браузера, это проверено 08.09.2026
на десктопном и мобильном отпечатках, чистом профиле, трёх прокси и входе по
QR-коду.

Запуск на своей машине:

    .venv\\Scripts\\python.exe tools\\probe_tiktok_upload.py --login ИМЯ --proxy "socks5://..."
    .venv\\Scripts\\python.exe tools\\probe_tiktok_upload.py --login ИМЯ --video путь.mp4
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright  # noqa: E402

from app.services import device_emulation  # noqa: E402
from app.services import proxies  # noqa: E402
from app.services.publisher import load_selectors, parse_proxy  # noqa: E402
from app.services.socks_relay import SocksRelay, upstream_from  # noqa: E402

ЗДЕСЬ = Path(__file__).resolve().parent
ПРОФИЛИ = ЗДЕСЬ / "профили-браузера"
СЕССИИ = ЗДЕСЬ / "сессии"
БАЗА = "https://www.tiktok.com"

ДЕСКТОП = device_emulation.DesktopProfile(
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    1440,
    900,
)

# Собираем всё, за что можно зацепиться селектором. Тексты режем: нужны
# подписи кнопок, а не содержимое страницы целиком.
РАЗМЕТКА = """
() => {
  const внутри = (узел) => {
    const рамка = узел.getBoundingClientRect();
    return рамка.width > 0 && рамка.height > 0;
  };
  const собрать = (селектор, вид) =>
    Array.from(document.querySelectorAll(селектор))
      .filter((у) => вид === 'input' || внутри(у))
      .map((у) => ({
        тег: у.tagName.toLowerCase(),
        текст: (у.innerText || '').trim().slice(0, 45),
        метка: у.getAttribute('aria-label') || '',
        тип: у.getAttribute('type') || '',
        accept: у.getAttribute('accept') || '',
        placeholder: у.getAttribute('placeholder') || '',
        contenteditable: у.getAttribute('contenteditable') || '',
        data_e2e: у.getAttribute('data-e2e') || '',
      }));

  return {
    адрес: location.pathname,
    заголовок: document.title,
    поля_файла: собрать('input[type=file]', 'input'),
    кнопки: собрать('button, [role=button]').filter((э) => э.текст || э.метка),
    поля_ввода: собрать('input:not([type=file]), textarea, [contenteditable=true]'),
    // `data-e2e` у TikTok расставлен по всему интерфейсу и меняется реже, чем
    // классы, — если он есть, селекторы лучше строить на нём.
    e2e: Array.from(document.querySelectorAll('[data-e2e]'))
      .filter(внутри)
      .map((у) => у.getAttribute('data-e2e'))
      .filter((з, i, м) => м.indexOf(з) === i)
      .slice(0, 60),
    // Форма загрузки нередко живёт в iframe — если так, искать надо там.
    рамки: Array.from(document.querySelectorAll('iframe')).map((р) => r_src(р)),
  };
  function r_src(р) { return р.getAttribute('src') || '(без src)'; }
}
"""


def описать(данные: dict, заголовок: str) -> None:
    print(f"\n=== {заголовок} ===")
    print(f"  адрес: {данные['адрес']}")
    print(f"  заголовок вкладки: {данные['заголовок']}")

    if данные["рамки"]:
        print(f"  ВНИМАНИЕ, на странице есть iframe ({len(данные['рамки'])}):")
        for адрес in данные["рамки"][:5]:
            print(f"      {адрес[:90]}")

    print(f"  поля файла: {len(данные['поля_файла'])}")
    for поле in данные["поля_файла"]:
        print(f"      accept={поле['accept'] or '(нет)'}  data-e2e={поле['data_e2e'] or '—'}")

    print(f"  поля ввода: {len(данные['поля_ввода'])}")
    for поле in данные["поля_ввода"][:10]:
        подпись = поле["placeholder"] or поле["метка"] or поле["текст"] or "(без подписи)"
        редактируемое = " contenteditable" if поле["contenteditable"] == "true" else ""
        print(f"      <{поле['тег']}>{редактируемое} {подпись!r}  data-e2e={поле['data_e2e'] or '—'}")

    print(f"  кнопки: {len(данные['кнопки'])}")
    for кнопка in данные["кнопки"][:20]:
        подпись = кнопка["текст"] or f"[{кнопка['метка']}]"
        print(f"      {подпись!r}  data-e2e={кнопка['data_e2e'] or '—'}")

    if данные["e2e"]:
        print(f"  все data-e2e на странице ({len(данные['e2e'])}):")
        print("      " + ", ".join(данные["e2e"]))


def main() -> int:
    parser = argparse.ArgumentParser(description="Разведка страницы загрузки TikTok")
    parser.add_argument("--login", required=True, help="имя аккаунта (профиль от open_tiktok)")
    parser.add_argument("--proxy", help="адрес прокси аккаунта")
    parser.add_argument("--channel", default="chrome")
    parser.add_argument(
        "--video",
        help="положить ролик в поле выбора файла, чтобы увидеть следующий экран. "
             "Кнопка публикации НЕ нажимается",
    )
    parser.add_argument(
        "--session",
        help="файл сессии. По умолчанию tools/сессии/tiktok-ИМЯ.json — тот, "
             "что пишет import_tiktok_session.py",
    )
    parser.add_argument("--out", default="tiktok-upload", help="куда класть снимки и дамп")
    доводы = parser.parse_args()

    # Профиль создастся сам, если его нет: входить в нём мы всё равно не
    # будем. Вход в TikTok из управляемого браузера площадка заворачивает —
    # проверено 08.09.2026 на десктопном и мобильном отпечатках, чистом
    # профиле, трёх прокси и входе по QR. Авторизация только куками.
    профиль = ПРОФИЛИ / f"tiktok-{доводы.login}"
    файл_сессии = (
        Path(доводы.session) if доводы.session else СЕССИИ / f"tiktok-{доводы.login}.json"
    )
    if not файл_сессии.exists():
        raise SystemExit(
            f"Файл сессии {файл_сессии} не найден. Сначала перенесите куки из "
            f"обычного браузера:\n"
            f"    tools/import_tiktok_session.py --login {доводы.login} --file ФАЙЛ"
        )
    куки = json.loads(файл_сессии.read_text(encoding="utf-8")).get("cookies") or []
    if not any(к.get("name") == "sessionid" for к in куки):
        raise SystemExit(f"В {файл_сессии.name} нет куки sessionid — сессия не годится")

    вывод = ЗДЕСЬ / доводы.out
    вывод.mkdir(parents=True, exist_ok=True)

    relay = None
    настройки_прокси = None
    if доводы.proxy:
        разобранный = parse_proxy(доводы.proxy)
        if разобранный and str(разобранный.get("server", "")).startswith("socks"):
            relay = SocksRelay(upstream_from(разобранный))
            настройки_прокси = {"server": relay.start()}
        else:
            настройки_прокси = разобранный

    print(f"прокси: {proxies.describe(доводы.proxy) if доводы.proxy else 'нет'}")
    дамп: dict = {}

    try:
        with sync_playwright() as p:
            канал = (доводы.channel or "").strip()
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(профиль),
                headless=False,
                proxy=настройки_прокси,
                **({"channel": канал} if канал else {}),
                args=["--disable-blink-features=AutomationControlled", "--start-maximized"],
                viewport=None,
                locale="ru-RU",
                user_agent=ДЕСКТОП.user_agent,
            )
            context.add_init_script(device_emulation.ANTIDETECT_SCRIPT)
            page = context.pages[0] if context.pages else context.new_page()
            cdp = device_emulation.open_session(context, page)
            device_emulation.apply_desktop(
                cdp, page, ДЕСКТОП, timezone=device_emulation.timezone_for(доводы.login)
            )

            # Куки кладём до первого перехода: иначе площадка успеет показать
            # страницу гостю и увести на форму входа.
            context.add_cookies(куки)
            print(f"перенесено кук: {len(куки)}")

            # Адрес формы у TikTok менялся, поэтому пробуем все известные по
            # порядку и берём первый, где появилось поле выбора файла.
            открыт = None
            for адрес in load_selectors("tiktok")["urls"]["upload"]:
                page.goto(адрес, wait_until="domcontentloaded", timeout=60000)
                # Ждём именно поле, а не время. С фиксированной паузой в 6
                # секунд первый заход стабильно «не находил» форму: студия
                # успевает только отрисовать оболочку. Все известные адреса
                # всё равно ведут на /tiktokstudio/upload, так что перебор
                # здесь — страховка от смены маршрута, а не от медленной
                # загрузки.
                #
                # `state="attached"` обязателен: TikTok прячет
                # `<input type=file>` за стилизованной кнопкой, поэтому поле
                # невидимо всегда, а `wait_for_selector` по умолчанию ждёт
                # именно видимости. С состоянием по умолчанию разведчик
                # отчитывался «поля нет» на всех трёх адресах, хотя поле было
                # в разметке — 08.09.2026.
                try:
                    page.wait_for_selector(
                        "input[type=file]", state="attached", timeout=25000
                    )
                    открыт = адрес
                    break
                except Exception:
                    print(f"  {адрес} — поля файла не дождался, пробую следующий")
            if открыт is None:
                print("\n[!] Ни по одному адресу поле файла не появилось.")
                print("    Вероятнее всего сессия не принята и нас увели на вход.")
                print("    Смотрите снимок и адрес страницы ниже.")
            else:
                print(f"\nформа открылась: {открыт}")

            дамп["страница_загрузки"] = page.evaluate(РАЗМЕТКА)
            описать(дамп["страница_загрузки"], "страница загрузки")
            page.screenshot(path=str(вывод / "1-upload.png"), full_page=True)

            if доводы.video:
                ролик = Path(доводы.video)
                if not ролик.exists():
                    raise SystemExit(f"Файл не найден: {ролик}")
                поля = page.locator("input[type=file]")
                if not поля.count():
                    print("\n[!] Поля выбора файла на странице нет — смотрите снимок.")
                else:
                    поля.first.set_input_files(str(ролик), timeout=120_000)
                    print(f"\nФайл {ролик.name} положен в поле, жду обработки…")
                    page.wait_for_timeout(20000)
                    дамп["после_файла"] = page.evaluate(РАЗМЕТКА)
                    описать(дамп["после_файла"], "после выбора файла")
                    page.screenshot(path=str(вывод / "2-after-file.png"), full_page=True)

            (вывод / "dump.json").write_text(
                json.dumps(дамп, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            print(f"\nСнимки и дамп: {вывод}")
            print("Окно оставлю открытым 2 минуты — можно посмотреть глазами.")
            print("КНОПКУ ПУБЛИКАЦИИ Я НЕ НАЖИМАЛ.")
            time.sleep(120)
            return 0
    finally:
        if relay is not None:
            relay.stop()


if __name__ == "__main__":
    raise SystemExit(main())
