r"""Перенести сессию TikTok из обычного браузера в наш формат.

Зачем. Войти в TikTok из браузера под управлением Playwright не получается:
08.09.2026 мы перебрали десктопный и мобильный отпечатки, чистый профиль, три
разных прокси, вход по паролю и по QR-коду — площадка каждый раз отвечала
отказом, хотя тот же аккаунт спокойно работает в обычном браузере и в
приложении. Это не наша особенность: авторы `wkaisertexas/tiktok-uploader`
пришли к тому же и тоже авторизуются перенесёнными куками.

Поэтому вход делается руками в обычном браузере, а сюда попадает уже готовая
кука. Публикатор потом работает на ней и страницу входа не открывает.

Что кладём на вход — любое из двух:

* файл с одним значением `sessionid` (DevTools → Application → Cookies);
* выгрузку `cookies.txt` в формате Netscape (расширение «Get cookies.txt»).

Значение куки не печатается ни в консоль, ни в лог: наружу идёт только длина
и хвост из четырёх знаков — этого хватает, чтобы убедиться, что перенеслось
именно то, и не хватает, чтобы утечь.

Запуск из папки backend:

    .venv\Scripts\python.exe tools\import_tiktok_session.py \
        --login ИМЯ --file tools\tiktok-session.txt
"""

import argparse
import json
import sys
from pathlib import Path

ЗДЕСЬ = Path(__file__).resolve().parent
СЕССИИ = ЗДЕСЬ / "сессии"

# Куки, без которых сессия бесполезна. `sessionid` — основная; остальные
# площадка выдаёт рядом и они помогают выглядеть тем же браузером.
ГЛАВНАЯ = "sessionid"
ПОЛЕЗНЫЕ = (
    "sessionid",
    "sessionid_ss",
    "sid_tt",
    "sid_guard",
    "uid_tt",
    "uid_tt_ss",
    "tt_csrf_token",
    "tt_chain_token",
    "msToken",
    "ttwid",
    "passport_csrf_token",
)


def маска(значение: str) -> str:
    """Как показать секрет, ничего не выдав."""
    return f"{len(значение)} знаков, оканчивается на …{значение[-4:]}"


def из_netscape(текст: str) -> list[dict]:
    """Разбор выгрузки cookies.txt.

    Формат табличный: домен, флаг поддоменов, путь, secure, срок, имя,
    значение. Комментарии начинаются с `#`, но строка `#HttpOnly_.tiktok.com`
    — это не комментарий, а помеченная кука, и терять её нельзя: именно так
    выгружается `sessionid`.
    """
    куки = []
    for строка in текст.splitlines():
        строка = строка.strip()
        if not строка:
            continue
        if строка.startswith("#"):
            if not строка.startswith("#HttpOnly_"):
                continue
            строка = строка[len("#HttpOnly_"):]
        части = строка.split("\t")
        if len(части) < 7:
            continue
        домен, _, путь, secure, срок, имя, значение = части[:7]
        if имя not in ПОЛЕЗНЫЕ:
            continue
        кука = {
            "name": имя,
            "value": значение,
            "domain": домен if домен.startswith(".") else f".{домен.lstrip('.')}",
            "path": путь or "/",
            "secure": secure.upper() == "TRUE",
            "httpOnly": имя in (ГЛАВНАЯ, "sessionid_ss", "sid_tt", "sid_guard"),
        }
        try:
            if int(срок) > 0:
                кука["expires"] = int(срок)
        except ValueError:
            pass
        куки.append(кука)
    return куки


def из_значения(значение: str) -> list[dict]:
    """Одна строка — считаем её значением `sessionid`."""
    return [
        {
            "name": ГЛАВНАЯ,
            "value": значение,
            "domain": ".tiktok.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
        }
    ]


def разобрать(путь: Path) -> list[dict]:
    текст = путь.read_text(encoding="utf-8-sig").strip()
    if not текст:
        raise SystemExit(f"Файл {путь.name} пуст")

    # Табуляция — верный признак выгрузки Netscape; одиночное значение её
    # не содержит.
    if "\t" in текст:
        куки = из_netscape(текст)
        if not куки:
            raise SystemExit(
                f"В {путь.name} формат похож на cookies.txt, но нужных кук нет. "
                f"Проверьте, что среди них есть {ГЛАВНАЯ} — браузер прячет его "
                "как HttpOnly, и часть расширений его не выгружает."
            )
        return куки

    # Иногда копируют вместе с именем: `sessionid=abc…` или `sessionid\tabc…`.
    значение = текст.split()[-1]
    if значение.startswith(f"{ГЛАВНАЯ}="):
        значение = значение[len(ГЛАВНАЯ) + 1:]
    if len(значение) < 16:
        raise SystemExit(
            "Значение слишком короткое для sessionid — похоже, скопировалось "
            "не то. Нужно поле value куки sessionid, а не её имя."
        )
    return из_значения(значение)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Перенести сессию TikTok из обычного браузера"
    )
    parser.add_argument("--login", required=True, help="имя аккаунта — для имени файла")
    parser.add_argument(
        "--file",
        required=True,
        help="файл со значением sessionid или выгрузка cookies.txt",
    )
    доводы = parser.parse_args()

    источник = Path(доводы.file)
    if not источник.exists():
        raise SystemExit(f"Файл не найден: {источник}")

    куки = разобрать(источник)
    главная = next((к for к in куки if к["name"] == ГЛАВНАЯ), None)
    if главная is None:
        raise SystemExit(
            f"Среди кук нет {ГЛАВНАЯ} — без неё сессия не работает. "
            "Возьмите его в DevTools: Application → Cookies → tiktok.com."
        )

    СЕССИИ.mkdir(exist_ok=True)
    путь = СЕССИИ / f"tiktok-{доводы.login}.json"
    путь.write_text(
        json.dumps({"cookies": куки}, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    print(f"Сессия сохранена: {путь}")
    print(f"  кук перенесено: {len(куки)} — {', '.join(к['name'] for к in куки)}")
    print(f"  {ГЛАВНАЯ}: {маска(главная['value'])}")
    print()
    print("Значение куки я не печатаю и в переписку не передаю.")
    print("Дальше: разведка формы загрузки на этой сессии.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
