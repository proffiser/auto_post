"""Что наш браузер рассказывает о себе на самом деле.

Сравнение с insta_auto_men показало, что при переносе потерялась часть
антидетект-правок. Прежде чем возвращать их, надо увидеть, во что это
выливается: какие значения площадка получает от нас сейчас.

Скрипт поднимает тот же контекст, что и боевой публикатор (профиль аккаунта,
прокси, мобильная эмуляция, `ANTIDETECT_SCRIPT`), открывает пустую страницу и
снимает признаки, по которым отличают настоящий телефон от headless-браузера
на сервере.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.base import SessionMaker  # noqa: E402
from app.db.models import Account  # noqa: E402
from app.services.monitoring import credentials  # noqa: E402
from app.services.publisher import SocialMediaPublisher  # noqa: E402

ОТПЕЧАТОК = """
() => {
  const холст = document.createElement('canvas');
  const gl = холст.getContext('webgl') || холст.getContext('experimental-webgl');
  let вендор = 'нет webgl', рендерер = 'нет webgl';
  if (gl) {
    вендор = gl.getParameter(37445) || gl.getParameter(gl.VENDOR) || '?';
    рендерер = gl.getParameter(37446) || gl.getParameter(gl.RENDERER) || '?';
  }
  return {
    webgl_вендор: String(вендор),
    webgl_рендерер: String(рендерер),
    часовой_пояс: Intl.DateTimeFormat().resolvedOptions().timeZone,
    смещение_минут: new Date().getTimezoneOffset(),
    языки: navigator.languages,
    язык: navigator.language,
    плагинов: navigator.plugins ? navigator.plugins.length : -1,
    webdriver: navigator.webdriver,
    касаний: navigator.maxTouchPoints,
    ядер: navigator.hardwareConcurrency,
    память: navigator.deviceMemory,
    платформа: navigator.platform,
    user_agent: navigator.userAgent,
    экран: screen.width + 'x' + screen.height + ' dpr=' + window.devicePixelRatio,
    // Классический признак headless: в обычном Chrome состояние
    // уведомлений «default», в headless — «denied».
    уведомления: (typeof Notification !== 'undefined') ? Notification.permission : 'нет API',
  };
}
"""


async def взять(логин: str):
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == логин))
        if account is None:
            raise SystemExit(f"Аккаунт {логин} не найден")
        return credentials(account)


def main() -> int:
    parser = argparse.ArgumentParser(description="Снять отпечаток нашего браузера")
    parser.add_argument("--login", required=True)
    доводы = parser.parse_args()

    account = asyncio.run(взять(доводы.login))
    with SocialMediaPublisher(account) as pub:
        # Мерить на about:blank нельзя: разрешения браузера считаются на
        # origin, и `Notification.permission` там всегда «denied» — это
        # свойство пустой страницы, а не признак headless. Смотрим на том же
        # адресе, где потом работаем.
        pub.page.goto(f"{pub.base_url}/", wait_until="domcontentloaded")
        мобильный = pub.page.evaluate(ОТПЕЧАТОК)

        print("=== МОБИЛЬНЫЙ РЕЖИМ (в нём идёт вход) ===")
        for ключ, значение in мобильный.items():
            print(f"  {ключ:16s}: {значение}")

        pub._promote_to_desktop()
        десктоп = pub.page.evaluate(ОТПЕЧАТОК)
        print("")
        print("=== ДЕСКТОПНЫЙ РЕЖИМ (в нём идёт публикация) ===")
        for ключ, значение in десктоп.items():
            print(f"  {ключ:16s}: {значение}")

        print("")
        print(json.dumps({"мобильный": мобильный, "десктоп": десктоп},
                         ensure_ascii=False)[:200] + " …")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
