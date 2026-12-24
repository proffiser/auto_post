"""Разведка: публикация через приватный API приложения (instagrapi).

Зачем. Замеры показали, что у одного и того же аккаунта публикация с телефона
набирает 1832 просмотра за полчаса, а всё, что уходит десктопной веб-загрузкой
— и наш публикатор, и ручная выкладка с ПК — держится на единицах. Разница не
в автоматизации, а в пути: браузер кликает по `www.instagram.com`, приложение
ходит в `i.instagram.com` своим протоколом.

instagrapi реализует именно протокол приложения: тот же хост, тот же
`User-Agent` вида `Instagram 428.0.0.47.67 Android (...)`, подписанные тела
запросов, устойчивые идентификаторы устройства. Скрипт проверяет одно —
изменятся ли просмотры, если пойти этим путём.

Это разведка, а не переход. Библиотека и способ неофициальные, риск для
аккаунта выше, чем у браузера; решение принималось с открытыми глазами.

Порядок безопасный: по умолчанию скрипт только входит и показывает, что
получилось. Публикация — отдельным ключом `--publish`.

Запуск внутри контейнера воркера (там база, файлы и прокси аккаунта):

    docker exec autopost-poster python /app/ig_probe.py --login narezkino_
    docker exec autopost-poster python /app/ig_probe.py --login narezkino_ \\
        --publish /data/storage/processed-videos/.../file.mp4 --caption "текст"
"""

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.crypto import decrypt  # noqa: E402
from app.db.base import SessionMaker  # noqa: E402
from app.db.models import Account  # noqa: E402
from app.services import ffmpeg as ff  # noqa: E402

# Регион аккаунта. По умолчанию instagrapi представляется американским
# пользователем: `locale=en_US`, `country=US`, пояс GMT-04:00. Для русского
# аккаунта с русской аудиторией это такая же несогласованность, как был `UTC`
# в браузере, — и локаль видна площадке прямо в `User-Agent`.
ЛОКАЛЬ = "ru_RU"
СТРАНА = "RU"
КОД_СТРАНЫ = 7
ПОЯС_СЕК = 3 * 3600  # Москва, UTC+3

# Паузы между запросами. У живого приложения запросы не летят вплотную;
# в браузерном публикаторе такая пауза есть (ACTION_DELAY_MIN/MAX), здесь по
# умолчанию её нет вовсе.
ПАУЗЫ = [1.0, 3.0]

# Файл с настройками устройства и сессией. Он обязан переживать запуски:
# аккаунт, у которого идентификатор устройства меняется от захода к заходу,
# выглядит как человек, прыгающий с телефона на телефон.
НАСТРОЙКИ = Path("/data/storage/instagrapi")


def взять_из_файла(путь: Path, логин: str) -> dict:
    """Учётка из сохранённого файла сессии — для запуска вне сервера.

    Локально базы с этим аккаунтом нет, а файл сессии вы уже сохраняли сами
    через `open_instagram.py`. Так ничего не приходится тянуть с сервера.
    """
    данные = json.loads(путь.read_text(encoding="utf-8"))
    куки = данные.get("cookies") or []
    sessionid = next((к.get("value") for к in куки if к.get("name") == "sessionid"), "")
    if not sessionid:
        raise SystemExit(f"В {путь.name} нет куки sessionid — сессия не годится")
    return {"login": логин, "password": "", "proxy": "", "sessionid": sessionid}


async def взять_аккаунт(логин: str) -> dict:
    async with SessionMaker() as session:
        account = await session.scalar(select(Account).where(Account.login == логин))
        if account is None:
            raise SystemExit(f"Аккаунт {логин} не найден")
        куки = (account.session_data or {}).get("cookies") or []
        sessionid = next(
            (к.get("value") for к in куки if к.get("name") == "sessionid"), ""
        )
        return {
            "login": account.login,
            "password": decrypt(account.password_encrypted or "") or "",
            "proxy": account.proxy or "",
            "sessionid": sessionid,
            # Второй фактор нужен только настоящему входу: у пересаженной
            # вебсессии его никто не спрашивает.
            "totp": decrypt(account.totp_secret_encrypted or "") or "",
        }


def собрать_клиента(данные: dict, файл_настроек: Path):
    from instagrapi import Client

    cl = Client()
    if данные["proxy"]:
        # Тот же прокси, что у браузерного публикатора: сравнение должно
        # отличаться протоколом, а не адресом выхода.
        cl.set_proxy(данные["proxy"])

    if файл_настроек.exists():
        cl.load_settings(файл_настроек)
        print(f"  настройки устройства восстановлены из {файл_настроек.name}")

    # Регион приводим к аккаунту — после `load_settings`, иначе сохранённые
    # американские значения перезатрут наши.
    cl.set_locale(ЛОКАЛЬ)
    cl.set_country(СТРАНА)
    cl.set_country_code(КОД_СТРАНЫ)
    cl.set_timezone_offset(ПОЯС_СЕК)
    cl.delay_range = ПАУЗЫ
    return cl


def без_ручного_ввода(cl) -> None:
    """Обработчики проверок, которые не пытаются читать с клавиатуры.

    Скрипт запускается через `docker exec` без терминала: стандартный
    обработчик instagrapi вызвал бы `input()` и упал бы с невнятным EOFError.
    Пусть лучше сразу скажет, что именно потребовалось.
    """

    def проверка(username, choice):
        print(f"  [!] Instagram запросил подтверждение личности ({choice}).")
        print("      Подтвердите вход в приложении на телефоне и повторите.")
        return False

    def смена_пароля(username):
        print("  [!] Instagram требует сменить пароль — сам этого делать не буду.")
        return False

    cl.challenge_code_handler = проверка
    cl.change_password_handler = смена_пароля


def войти_паролем(cl, данные: dict) -> str:
    """Настоящий вход изнутри приложения.

    Ради этого всё и затевалось. Пересаженная вебкука давала приложению
    пропуск, выписанный браузеру: `last_login` пустой, bearer-токена
    устройства нет. Замеры показали, что такие публикации набирают единицы —
    ровно как загрузка с ПК. Настоящий вход выдаёт токен, привязанный к
    устройству, и это единственное отличие телефона, которое мы ещё не
    воспроизводили.
    """
    # Сессия приложения уже могла быть добыта прошлым запуском. Входить
    # паролем ещё раз незачем: Instagram считает попытки логина и отвечает
    # на частые 429, а живой сессии для публикации достаточно.
    if (cl.authorization_data or {}).get("sessionid"):
        try:
            cl.account_info()
            return "по сохранённой сессии приложения"
        except Exception as e:
            print(f"  сохранённая сессия приложения не отозвалась "
                  f"({type(e).__name__}), вхожу паролем")

    if not данные["password"]:
        raise SystemExit("Пароля в базе нет — настоящий вход невозможен")

    код = ""
    if данные.get("totp"):
        import pyotp

        код = pyotp.TOTP(данные["totp"]).now()
        print(f"  код второго фактора получен ({len(код)} цифр)")

    cl.login(данные["login"], данные["password"], verification_code=код)
    return "паролем изнутри приложения"


def войти(cl, данные: dict) -> str:
    """Вход. Сначала по готовой сессии, и только потом паролем.

    Порядок не случаен: свежий вход паролем с серверного адреса — типовой
    повод для проверки личности, а у нас уже есть живая сессия из браузера.
    """
    if данные["sessionid"]:
        try:
            cl.login_by_sessionid(данные["sessionid"])
            return "по сессии из браузера"
        except Exception as e:
            print(f"  сессия не подошла ({type(e).__name__}: {e}), пробую пароль")

    if not данные["password"]:
        raise SystemExit("Ни живой сессии, ни пароля — входить нечем")
    cl.login(данные["login"], данные["password"])
    return "логином и паролем"


def main() -> int:
    parser = argparse.ArgumentParser(description="Разведка публикации через приватный API")
    parser.add_argument("--login", required=True)
    parser.add_argument("--publish", help="путь к ролику; без него — только вход")
    parser.add_argument("--caption", default="")
    parser.add_argument(
        "--session-file",
        help="файл сессии вместо базы — для запуска с локальной машины",
    )
    parser.add_argument(
        "--proxy",
        help="адрес прокси, через который публиковать (перебивает прокси из базы)",
    )
    parser.add_argument(
        "--no-proxy",
        action="store_true",
        help="публиковать напрямую, без прокси аккаунта. Нужен, чтобы проверить, "
             "не режет ли раздачу датацентровый адрес",
    )
    parser.add_argument(
        "--settings",
        help="куда класть настройки устройства (по умолчанию рядом с сессией)",
    )
    parser.add_argument(
        "--fresh-login",
        action="store_true",
        help="войти паролем изнутри приложения, а не подсовывать вебкуку. "
             "Настройки пишутся в отдельный файл, живая сессия не трогается",
    )
    доводы = parser.parse_args()

    if доводы.session_file:
        данные = взять_из_файла(Path(доводы.session_file), доводы.login)
    else:
        данные = asyncio.run(взять_аккаунт(доводы.login))
    if доводы.proxy:
        данные["proxy"] = доводы.proxy
    if доводы.no_proxy:
        данные["proxy"] = ""
    каталог = Path(доводы.settings) if доводы.settings else НАСТРОЙКИ
    каталог.mkdir(parents=True, exist_ok=True)
    # Настоящий вход пишем в отдельный файл: если он упрётся в проверку
    # личности, рабочая сессия из браузера должна остаться целой.
    файл_настроек = каталог / (
        f"{доводы.login}.app.json" if доводы.fresh_login else f"{доводы.login}.json"
    )
    if доводы.fresh_login and not файл_настроек.exists():
        # Устройство берём то же, что предъявляли раньше: менять модель
        # телефона одновременно со способом входа — значит смешать две
        # переменные в одном замере.
        прежние = каталог / f"{доводы.login}.json"
        if прежние.exists():
            настройки = json.loads(прежние.read_text(encoding="utf-8"))
            for ключ in ("authorization_data", "cookies", "last_login"):
                настройки.pop(ключ, None)
            файл_настроек.write_text(
                json.dumps(настройки, ensure_ascii=False), encoding="utf-8"
            )
            print(f"  отпечаток устройства перенесён из {прежние.name}")

    cl = собрать_клиента(данные, файл_настроек)
    без_ручного_ввода(cl)
    способ = войти_паролем(cl, данные) if доводы.fresh_login else войти(cl, данные)
    cl.dump_settings(файл_настроек)

    настройки = cl.get_settings()
    устройство = настройки.get("device_settings", {})
    print("")
    print(f"вход: {способ}")
    print(f"  user-agent: {настройки.get('user_agent', '—')}")
    print(f"  устройство: {устройство.get('model', '?')} / Android "
          f"{устройство.get('android_release', '?')}")
    print(f"  локаль:     {настройки.get('locale')}  страна: {настройки.get('country')}"
          f" ({настройки.get('country_code')})")
    print(f"  пояс:       {настройки.get('timezone_offset')} сек "
          f"({настройки.get('timezone_offset', 0) / 3600:+.0f} ч)")
    print(f"  паузы:      {cl.delay_range}")
    ид = настройки.get("uuids", {})
    print(f"  device_id:  {ид.get('android_device_id') or настройки.get('android_device_id') or '—'}")
    print(f"  uuid:       {ид.get('uuid', '—')}")
    print(f"  phone_id:   {ид.get('phone_id', '—')}")
    print(f"  прокси:     {'есть' if данные['proxy'] else 'НЕТ — идём напрямую'}")
    авторизация = настройки.get("authorization_data") or {}
    print(f"  last_login: {настройки.get('last_login') or '— (своего входа не было)'}")
    print(f"  поля авторизации: {', '.join(sorted(авторизация)) or 'пусто'}"
          f"  токен устройства: {'ЕСТЬ' if авторизация.get('authorization') else 'нет'}")

    я = cl.account_info()
    print(f"  аккаунт:    {я.username}, подписчиков {getattr(я, 'follower_count', '?')}")
    print(f"  настройки сохранены: {файл_настроек}")

    if not доводы.publish:
        print("")
        print("Публикации не было — это разведка. Для выкладки добавьте --publish ФАЙЛ.")
        return 0

    ролик = Path(доводы.publish)
    if not ролик.exists():
        raise SystemExit(f"Файл не найден: {ролик}")

    # Обложку делаем сами: instagrapi иначе тянет MoviePy, а ffmpeg у нас и
    # так под рукой — тот же, которым собирается сам ролик.
    обложка = каталог / f"{ролик.stem}.cover.jpg"
    subprocess.run(
        [
            ff.ffmpeg_bin(), "-v", "error", "-ss", "1", "-i", str(ролик),
            "-frames:v", "1", "-q:v", "2", "-y", str(обложка),
        ],
        check=True, timeout=120,
    )
    print(f"  обложка: {обложка.name} ({обложка.stat().st_size // 1024} КБ)")

    print("")
    print(f"публикую рилс через приватный API: {ролик.name} "
          f"({ролик.stat().st_size / 1048576:.1f} МБ)")
    медиа = cl.clip_upload(ролик, доводы.caption, thumbnail=обложка)

    ссылка = f"https://www.instagram.com/reel/{медиа.code}/"
    print(f"[+] опубликовано: {ссылка}")
    print(json.dumps({"code": медиа.code, "pk": str(медиа.pk), "url": ссылка},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
