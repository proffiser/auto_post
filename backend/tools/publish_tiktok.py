r"""Публикация в TikTok со своей машины — обкатка публикатора.

Зачем отдельный запуск, а не сразу сервер. Кука выписана в вашем браузере, то
есть на вашем адресе выхода. Публикация с сервера пойдёт с другого адреса, и
если что-то сломается, будет непонятно — код виноват или смена адреса.
Поэтому первую выкладку делаем там, где сессия заведомо валидна: так сбой,
если он будет, укажет прямо на код.

Аккаунт собирается из локального файла сессии, к серверной базе скрипт не
ходит. Пароль публикатору не нужен: в TikTok он работает только на куках.

Окно браузера открыто намеренно — за первой публикацией стоит посмотреть
глазами. Ключ `--headless` его прячет.

Запуск из папки backend:

    .venv\Scripts\python.exe tools\publish_tiktok.py --login brooksivy17 ^
        --video tools\ролики\проверка-мягкая.mp4 --caption "текст"
"""

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.services import proxies  # noqa: E402
from app.services.publisher import Account, PublishError  # noqa: E402
from app.services.tiktok_publisher import publish_sync  # noqa: E402

ЗДЕСЬ = Path(__file__).resolve().parent
СЕССИИ = ЗДЕСЬ / "сессии"


def собрать_аккаунт(логин: str, файл: Path, прокси: str | None) -> Account:
    куки = json.loads(файл.read_text(encoding="utf-8")).get("cookies") or []
    if not any(к.get("name") == "sessionid" for к in куки):
        raise SystemExit(f"В {файл.name} нет куки sessionid — сессия не годится")
    return Account(
        # Идентификатор нужен только для имени папки профиля и отпечатка
        # устройства. Берём устойчивый: от логина, а не случайный, — иначе
        # каждый запуск выглядел бы новым телефоном.
        id=str(uuid.uuid5(uuid.NAMESPACE_DNS, f"tiktok:{логин}")),
        login=логин,
        password="",
        totp_secret=None,
        proxy=прокси,
        session_data={"cookies": куки},
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Публикация в TikTok со своей машины")
    parser.add_argument("--login", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--caption", default="", help="подпись; по умолчанию пустая")
    parser.add_argument("--session", help="файл сессии (по умолчанию tools/сессии/tiktok-ИМЯ.json)")
    parser.add_argument("--proxy", help="прокси; без него — с вашего адреса")
    parser.add_argument("--headless", action="store_true", help="без окна браузера")
    доводы = parser.parse_args()

    ролик = Path(доводы.video)
    if not ролик.exists():
        raise SystemExit(f"Файл не найден: {ролик}")
    файл = Path(доводы.session) if доводы.session else СЕССИИ / f"tiktok-{доводы.login}.json"
    if not файл.exists():
        raise SystemExit(
            f"Файл сессии {файл} не найден. Перенесите куки: "
            f"tools/import_tiktok_session.py --login {доводы.login} --file ФАЙЛ"
        )

    settings.playwright_headless = доводы.headless
    аккаунт = собрать_аккаунт(доводы.login, файл, доводы.proxy)

    print("=" * 64)
    print(f"  Аккаунт:  {доводы.login}")
    print(f"  Ролик:    {ролик.name} ({ролик.stat().st_size / 1048576:.1f} МБ)")
    print(f"  Подпись:  {доводы.caption or '(пустая)'}")
    print(f"  Прокси:   {proxies.describe(доводы.proxy) if доводы.proxy else 'нет, ваш адрес'}")
    print(f"  Профиль:  {settings.browser_profiles_path / ('tiktok-' + аккаунт.id)}")
    print("=" * 64)
    print("  ЭТО НАСТОЯЩАЯ ПУБЛИКАЦИЯ. Ролик уйдёт в аккаунт.")
    print()

    try:
        результат, состояние = publish_sync(аккаунт, ролик, доводы.caption)
    except PublishError as e:
        print(f"[!] Не опубликовано ({e.kind.value}): {e.message}")
        return 1

    откуда = " (подтверждение поймано по профилю)" if результат.recovered else ""
    print()
    print(f"[+] Опубликовано{откуда}: {результат.post_url or 'ссылку определить не удалось'}")

    # Куки могли обновиться за сессию — сохраняем, чтобы следующий запуск
    # пошёл с ними, а не с исходными.
    свежие = состояние.get("cookies") or []
    if свежие:
        файл.write_text(
            json.dumps({"cookies": свежие}, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"    сессия обновлена: {len(свежие)} кук")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
