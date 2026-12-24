"""Публикация через мобильную веб-версию: разведка и пробная выкладка.

Зачем. Сейчас публикатор входит в мобильной эмуляции, но перед созданием
публикации переводит сессию в десктоп — так решено в `device_emulation`,
потому что 31.08.2026 меню «+» в мобильной вебе не давало Reels. Вёрстка с тех
пор могла поехать, и проверить это дешевле, чем переписывать маршрут вслепую.

Скрипт делает ровно одно отличие от боевого пути: **не переключается на
десктоп**. Всё остальное — профиль, прокси, отпечаток, куки — то же самое, что
у `SocialMediaPublisher`, поэтому увиденное здесь будет правдой и для боевого
кода.

Два режима:

* без `--publish` — только разведка. Открывает создание публикации и выписывает,
  что там на самом деле: тексты кнопок, `aria-label`, есть ли `input[type=file]`
  и попадают ли в разметку наши селекторы. Ничего не публикует.
* с `--publish ФАЙЛ` — проходит весь путь до конца и выкладывает ролик.

Запуск на сервере (тул в образ не входит, его кладут внутрь `docker cp`):

    docker cp tools/probe_mobile_create.py autopost-poster:/app/probe.py
    docker exec autopost-poster python /app/probe.py --login narezkino_
    docker exec autopost-poster python /app/probe.py --login narezkino_ \\
        --publish /data/storage/processed-videos/.../file.mp4 --caption "текст"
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
# Готовый снимок учётки — тот же, что берут постинг и мониторинг: строковый id,
# расшифрованные пароль и TOTP. Публикатор ждёт именно его, а не ORM-модель.
from app.services.monitoring import credentials  # noqa: E402
from app.services.publisher import SocialMediaPublisher  # noqa: E402

# Что собираем со страницы: всё, на что можно нажать, вместе с подписями.
# `innerText` обрезаем — интересуют короткие подписи пунктов меню, а не
# простыни постов из ленты позади модалки.
# Закрыть всё, что налипло поверх страницы. Мобильная веб встречает стопкой
# модалок («Сохранить данные для входа?», «Мы обновили дизайн вкладки…»), и
# пока они висят, разведка видит только их кнопки, а не интерфейс.
ЗАКРЫТЬ_МОДАЛКИ = """
() => {
  const закрыто = [];
  const мягкие = ['ОК','OK','Ок','Не сейчас','Not Now','Later','Позже','Понятно','Отмена'];
  for (let круг = 0; круг < 4; круг++) {
    let сделано = false;
    for (const узел of document.querySelectorAll("button, [role=button], div[role=button]")) {
      if (узел.offsetParent === null) continue;
      const текст = (узел.innerText || '').trim();
      if (мягкие.includes(текст)) { узел.click(); закрыто.push(текст); сделано = true; break; }
    }
    if (!сделано) {
      const крестик = document.querySelector(
        "div[role='dialog'] svg[aria-label='Close'], div[role='dialog'] svg[aria-label='Закрыть']");
      if (крестик) {
        (крестик.closest('button, [role=button], div') || крестик).click();
        закрыто.push('×'); сделано = true;
      }
    }
    if (!сделано) break;
  }
  return закрыто;
}
"""

# Мобильная веб начинает загрузку не с меню, а прямо с `input[type=file]`:
# «плюс» в шапке — это подпись к скрытому полю. Полей на странице несколько
# (публикация, история), и различать их приходится по `accept` и окружению.
ПОЛЯ_ФАЙЛОВ = """
() => {
  const поля = [];
  document.querySelectorAll("input[type=file]").forEach((поле, номер) => {
    const метки = [];
    let узел = поле;
    for (let вверх = 0; вверх < 6 && узел; вверх++) {
      узел = узел.parentElement;
      if (!узел) break;
      узел.querySelectorAll("svg[aria-label], [aria-label]").forEach(э => {
        const м = э.getAttribute('aria-label');
        if (м && !метки.includes(м)) метки.push(м);
      });
      const текст = (узел.innerText || '').trim().slice(0, 30);
      if (текст && !метки.includes(текст)) метки.push(текст);
      if (метки.length >= 4) break;
    }
    поля.push({
      номер,
      accept: поле.getAttribute('accept') || '',
      multiple: поле.hasAttribute('multiple'),
      окружение: метки.slice(0, 4),
    });
  });
  return поля;
}
"""

СБОР_ЭЛЕМЕНТОВ = """
() => {
  const корень = document.body;
  const узлы = корень.querySelectorAll("button, a, [role=button], svg[aria-label], input");
  const собрано = [];
  for (const узел of узлы) {
    const видим = узел.offsetParent !== null || узел.tagName === 'INPUT';
    if (!видим) continue;
    const текст = (узел.innerText || '').trim().slice(0, 40);
    const метка = узел.getAttribute('aria-label') || '';
    const тип = узел.getAttribute('type') || '';
    if (!текст && !метка && тип !== 'file') continue;
    собрано.push({тег: узел.tagName.toLowerCase(), текст, метка, тип});
  }
  return {
    в_диалоге: !!document.querySelector("div[role='dialog']"),
    есть_поле_файла: !!корень.querySelector("input[type=file]"),
    элементы: собрано.slice(0, 40),
  };
}
"""


class МобильныйПубликатор(SocialMediaPublisher):
    """Тот же публикатор, но остающийся в мобильной эмуляции.

    Переопределён единственный метод. Всё, что делает `login()` — проверка
    живой сессии, форма входа, 2FA, — работает как в бою; меняется только то,
    какую разметку отдаёт площадка.
    """

    def _promote_to_desktop(self) -> None:
        if not self._is_mobile:
            return
        self.log.info(f"{self.account.login}: остаёмся в мобильном режиме")
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._ensure_not_challenged()
        self._dismiss_dialogs()


def закрыть_модалки(pub: SocialMediaPublisher) -> None:
    """Убрать попапы, которыми мобильная веб встречает вошедшего."""
    закрыто = pub.page.evaluate(ЗАКРЫТЬ_МОДАЛКИ)
    if закрыто:
        print(f"  закрыты попапы: {', '.join(закрыто)}")
        pub.page.wait_for_timeout(1200)


def описать(заголовок: str, данные: dict) -> None:
    print(f"\n--- {заголовок} ---")
    print(f"  модалка на экране: {данные['в_диалоге']}")
    print(f"  поле выбора файла: {данные['есть_поле_файла']}")
    for элемент in данные["элементы"]:
        подпись = элемент["текст"] or f"[{элемент['метка']}]"
        метка = f" aria-label={элемент['метка']!r}" if элемент["метка"] and элемент["текст"] else ""
        тип = f" type={элемент['тип']}" if элемент["тип"] else ""
        print(f"    <{элемент['тег']}> {подпись!r}{метка}{тип}")


def проверить_селекторы(pub: SocialMediaPublisher, *ключи: str) -> None:
    """Попадают ли боевые селекторы в мобильную разметку."""
    print("\n--- боевые селекторы на этой странице ---")
    for ключ in ключи:
        найден = pub._find("create", ключ, timeout=2) is not None
        print(f"    create.{ключ}: {'НАЙДЕН' if найден else 'нет'}")


async def взять_аккаунт(логин: str):
    """Учётка в том виде, в каком её получает боевой публикатор."""
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == логин))
        if account is None:
            raise SystemExit(f"Аккаунт {логин} не найден в базе")
        return credentials(account)


# Кнопка создания в мобильной вебе подписана не так, как ждут боевые
# селекторы («New post» / «Новая публикация»): у неё aria-label вида
# «Значок "Плюс"». Ищем в браузере по подстроке — так кавычки в подписи не
# приходится протаскивать через XPath.
НАЖАТЬ_ПЛЮС = """
() => {
  const подходит = (м) =>
    м.includes('Плюс') || м.includes('Plus') || м === 'New post' || м === 'Новая публикация';
  for (const узел of document.querySelectorAll('[aria-label]')) {
    const метка = узел.getAttribute('aria-label') || '';
    if (!подходит(метка)) continue;
    const кликабельный = узел.closest('button, [role=button], a') || узел;
    кликабельный.click();
    return метка;
  }
  return null;
}
"""


def показать_поля(pub, заголовок: str) -> None:
    """Какие файлы принимает страница: по `accept` видно, берут ли видео."""
    print("")
    print(f"--- {заголовок} ---")
    поля = pub.page.evaluate(ПОЛЯ_ФАЙЛОВ)
    if not поля:
        print("    полей нет")
        return
    for поле in поля:
        accept = поле["accept"] or "(без accept)"
        отметка = "   <-- ПРИНИМАЕТ ВИДЕО" if "video" in accept else ""
        print(f"    #{поле['номер']}: accept={accept}{отметка}")
        print(f"        рядом: {поле['окружение']}")


def разведка(pub: МобильныйПубликатор, снимок: Path) -> None:
    """Пройти до создания публикации и выписать, что предлагает интерфейс."""
    pub.page.goto(f"{pub.base_url}/", wait_until="domcontentloaded")
    pub.page.wait_for_timeout(2500)
    pub._dismiss_dialogs()
    закрыть_модалки(pub)

    описать("главная страница", pub.page.evaluate(СБОР_ЭЛЕМЕНТОВ))
    проверить_селекторы(pub, "open_menu")
    показать_поля(pub, "поля выбора файла на главной")

    нажат = pub.page.evaluate(НАЖАТЬ_ПЛЮС)
    if not нажат:
        print("")
        print("[!] Кнопка создания в мобильной вебе не найдена ни по одной подписи.")
        pub.page.screenshot(path=str(снимок), full_page=True)
        print(f"    Снимок: {снимок}")
        return

    print("")
    print(f"[+] Нажата кнопка с подписью: {нажат!r}")
    pub.page.wait_for_timeout(3500)
    закрыть_модалки(pub)

    описать("после нажатия плюса", pub.page.evaluate(СБОР_ЭЛЕМЕНТОВ))
    показать_поля(pub, "поля выбора файла ПОСЛЕ плюса")
    проверить_селекторы(
        pub, "dialog", "post_item", "content_type_reel", "content_type_post", "file_input"
    )

    pub.page.screenshot(path=str(снимок), full_page=True)
    print("")
    print(f"Снимок: {снимок}")



def main() -> int:
    parser = argparse.ArgumentParser(
        description="Проверить и попробовать публикацию через мобильную веб-версию"
    )
    parser.add_argument("--login", required=True, help="логин аккаунта из базы")
    parser.add_argument("--publish", help="путь к ролику; без него — только разведка")
    parser.add_argument("--caption", default="", help="подпись при публикации")
    parser.add_argument(
        "--screenshot", default="/tmp/mobile_create.png", help="куда сохранить снимок"
    )
    args = parser.parse_args()

    account = asyncio.run(взять_аккаунт(args.login))
    снимок = Path(args.screenshot)

    with МобильныйПубликатор(account) as pub:
        pub.login()
        print(f"\nрежим страницы: {'мобильный' if pub._is_mobile else 'ДЕСКТОП (!)'}")

        if not args.publish:
            разведка(pub, снимок)
            return 0

        файл = Path(args.publish)
        if not файл.exists():
            raise SystemExit(f"Файл не найден: {файл}")

        print(f"\nпробная выкладка через мобильную версию: {файл.name}")
        try:
            результат = pub.upload_video(файл, args.caption)
        except Exception as e:
            pub.page.screenshot(path=str(снимок), full_page=True)
            print(f"[!] не получилось: {e}")
            print(f"    снимок: {снимок}")
            print(json.dumps(pub.page.evaluate(СБОР_ЭЛЕМЕНТОВ), ensure_ascii=False, indent=2))
            return 1

        print(f"[+] опубликовано: {результат.post_url} (восстановлено: {результат.recovered})")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
