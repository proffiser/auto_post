"""Попытка выложить рилс через мобильную веб-версию.

Предыдущая разведка показала, что у всех полей выбора файла на мобильной
странице `accept` только картиночный, и я поспешил объявить видео невозможным.
Это неверно: `accept` управляет лишь диалогом выбора файла у пользователя, а
`set_input_files` кладёт файл в поле программно и этот атрибут не смотрит.
Примет ли Instagram mp4, решает его собственный JS — вот его и спрашиваем.

Скрипт идёт тремя путями и на каждом останавливается, если путь ведёт дальше:

1. прямые адреса создания (`/create/`, `/reels/create/` и т.п.) в мобильном виде;
2. подписи всех кнопок шапки — вдруг кнопка публикации там есть, но названа
   не так, как мы искали;
3. подстановка mp4 в каждое `input[type=file]` на странице с проверкой, что
   после этого меняется.

Публикацию до конца сам не доводит: доходит до появления редактора и
останавливается, чтобы решение «жать Поделиться» осталось за человеком.
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db.base import SessionMaker  # noqa: E402
from app.db.models import Account  # noqa: E402
from app.services.monitoring import credentials  # noqa: E402
from app.services.publisher import SocialMediaPublisher  # noqa: E402

# Адреса, по которым мобильная версия может отдавать создание публикации.
АДРЕСА = ["/create/", "/create/select/", "/reels/create/", "/create/reel/", "/create/style/"]

СОСТОЯНИЕ = """
() => {
  const кнопки = [];
  for (const узел of document.querySelectorAll("button, [role=button], a[href]")) {
    if (узел.offsetParent === null) continue;
    const текст = (узел.innerText || '').trim().slice(0, 30);
    const метка = узел.getAttribute('aria-label') || '';
    if (текст || метка) кнопки.push(текст || '[' + метка + ']');
  }
  const поля = [];
  document.querySelectorAll("input[type=file]").forEach((п, i) =>
    поля.push({номер: i, accept: п.getAttribute('accept') || ''}));
  return {
    адрес: location.pathname,
    диалог: !!document.querySelector("div[role='dialog']"),
    поля,
    кнопки: [...new Set(кнопки)].slice(0, 25),
    // Признаки редактора публикации: до них надо дойти, чтобы путь считался
    // рабочим.
    редактор: /Далее|Next|Поделиться|Share|Обрезка|Crop/.test(document.body.innerText || ''),
  };
}
"""

ЗАКРЫТЬ = """
() => {
  const мягкие = ['ОК','OK','Ок','Не сейчас','Not Now','Позже','Понятно'];
  let всего = 0;
  for (let к = 0; к < 4; к++) {
    let было = false;
    for (const у of document.querySelectorAll("button, [role=button]")) {
      if (у.offsetParent === null) continue;
      if (мягкие.includes((у.innerText || '').trim())) { у.click(); всего++; было = true; break; }
    }
    if (!было) break;
  }
  return всего;
}
"""


class Мобильный(SocialMediaPublisher):
    """Публикатор, который не уходит в десктоп."""

    def _promote_to_desktop(self) -> None:
        if not self._is_mobile:
            return
        self.page.goto(f"{self.base_url}/", wait_until="domcontentloaded")
        self._ensure_not_challenged()
        self._dismiss_dialogs()


def показать(состояние: dict, заголовок: str) -> None:
    print(f"\n--- {заголовок} ---")
    print(f"  адрес: {состояние['адрес']}   диалог: {состояние['диалог']}"
          f"   признаки редактора: {состояние['редактор']}")
    поля = состояние["поля"]
    print(f"  полей файла: {len(поля)}")
    for поле in поля:
        видео = "  <-- видео" if "video" in поле["accept"] else ""
        print(f"    #{поле['номер']}: accept={поле['accept'] or '(нет)'}{видео}")
    print(f"  кнопки: {', '.join(состояние['кнопки'][:14])}")


async def взять(логин: str):
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == логин))
        if account is None:
            raise SystemExit(f"Аккаунт {логин} не найден")
        return credentials(account)


def main() -> int:
    parser = argparse.ArgumentParser(description="Попробовать рилс через мобильную версию")
    parser.add_argument("--login", required=True)
    parser.add_argument("--video", required=True, help="путь к mp4 внутри контейнера")
    parser.add_argument("--screenshot", default="/tmp/mobile_try.png")
    доводы = parser.parse_args()

    ролик = Path(доводы.video)
    if not ролик.exists():
        raise SystemExit(f"Файл не найден: {ролик}")

    account = asyncio.run(взять(доводы.login))
    снимок = Path(доводы.screenshot)

    with Мобильный(account) as pub:
        pub.login()
        print(f"режим: {'мобильный' if pub._is_mobile else 'ДЕСКТОП (!)'}")

        # --- 1. Прямые адреса ------------------------------------------------
        print("\n=== 1. прямые адреса создания ===")
        рабочий_адрес = None
        for адрес in АДРЕСА:
            try:
                pub.page.goto(f"{pub.base_url}{адрес}", wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                print(f"  {адрес}: не открылся ({type(e).__name__})")
                continue
            pub.page.wait_for_timeout(2500)
            pub.page.evaluate(ЗАКРЫТЬ)
            состояние = pub.page.evaluate(СОСТОЯНИЕ)
            есть_видео = any("video" in п["accept"] for п in состояние["поля"])
            итог = "РЕДАКТОР" if состояние["редактор"] else ("поля есть" if состояние["поля"] else "пусто")
            print(f"  {адрес} -> {состояние['адрес']}  {итог}"
                  f"{'  ПОЛЕ ДЛЯ ВИДЕО' if есть_видео else ''}")
            if состояние["редактор"] or есть_видео:
                рабочий_адрес = адрес
                показать(состояние, f"страница {адрес}")
                break

        # --- 1б. Подстановка mp4 прямо на страницах создания ------------------
        # Первый заход смотрел только на признаки редактора, а поля на этих
        # страницах есть — значит надо и класть файл именно туда, а не на
        # главную.
        print("")
        print("=== 1б. mp4 в поля на страницах создания ===")
        for адрес in ("/create/", "/create/select/", "/create/reel/"):
            try:
                pub.page.goto(f"{pub.base_url}{адрес}", wait_until="domcontentloaded", timeout=30000)
            except Exception:
                continue
            pub.page.wait_for_timeout(2500)
            pub.page.evaluate(ЗАКРЫТЬ)
            поля_страницы = pub.page.locator("input[type=file]")
            сколько = поля_страницы.count()
            if not сколько:
                print(f"  {адрес}: полей нет")
                continue
            до = pub.page.evaluate(СОСТОЯНИЕ)
            положено = False
            for н in range(сколько):
                try:
                    поля_страницы.nth(н).set_input_files(str(ролик), timeout=60000)
                    положено = True
                except Exception as e:
                    print(f"  {адрес} поле #{н}: {type(e).__name__}")
            if not положено:
                continue
            pub.page.wait_for_timeout(8000)
            после = pub.page.evaluate(СОСТОЯНИЕ)
            сдвиг = (после["адрес"] != до["адрес"] or после["диалог"] != до["диалог"]
                     or после["редактор"] != до["редактор"])
            print(f"  {адрес}: полей {сколько}, файл положен; сдвиг: {сдвиг}"
                  f"  (адрес {после['адрес']}, редактор {после['редактор']})")
            if сдвиг:
                показать(после, f"после подстановки на {адрес}")
                pub.page.screenshot(path=str(снимок), full_page=True)
                print("")
                print(f"[!] ПУТЬ ЕСТЬ на {адрес}. Снимок: {снимок}")
                return 0

        # --- 2. Подписи в шапке ----------------------------------------------
        pub.page.goto(f"{pub.base_url}/", wait_until="domcontentloaded")
        pub.page.wait_for_timeout(2500)
        pub.page.evaluate(ЗАКРЫТЬ)
        показать(pub.page.evaluate(СОСТОЯНИЕ), "2. главная страница")

        # --- 3. Кладём mp4 в каждое поле -------------------------------------
        print("\n=== 3. подстановка mp4 в поля (accept игнорируется) ===")
        поля = pub.page.locator("input[type=file]")
        всего = поля.count()
        print(f"  полей на странице: {всего}, файл: {ролик.name}")

        for номер in range(всего):
            до = pub.page.evaluate(СОСТОЯНИЕ)
            try:
                поля.nth(номер).set_input_files(str(ролик), timeout=60000)
            except Exception as e:
                print(f"  #{номер}: положить не удалось — {type(e).__name__}: {e}")
                continue
            pub.page.wait_for_timeout(6000)
            после = pub.page.evaluate(СОСТОЯНИЕ)
            изменилось = (после["адрес"] != до["адрес"] or после["диалог"] != до["диалог"]
                          or после["редактор"] != до["редактор"])
            print(f"  #{номер}: файл принят полем; страница изменилась: {изменилось}"
                  f"  (адрес {после['адрес']}, редактор {после['редактор']})")
            if изменилось:
                показать(после, f"после подстановки в поле #{номер}")
                pub.page.screenshot(path=str(снимок), full_page=True)
                print(f"\n[!] ПУТЬ ЕСТЬ. Снимок: {снимок}")
                print("    Дальше нужен человек: жать «Далее»/«Поделиться» скрипт не будет.")
                return 0

        pub.page.screenshot(path=str(снимок), full_page=True)
        print(f"\n[-] Ни один путь не привёл к редактору публикации. Снимок: {снимок}")
        print(f"    Рабочий адрес: {рабочий_адрес or 'не найден'}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
