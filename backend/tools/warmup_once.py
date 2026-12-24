r"""Один сеанс прогрева со своей машины — обкатка перед развёртыванием.

Зачем отдельная запускалка. Сам прогрев (`warmup_activity`) ведёт журнал в
базе и считает по нему скользящие лимиты, а база живёт на сервере, куда код
ещё не выкатывали. Здесь берётся только браузерная часть: аккаунт собирается
из локального файла сессии, лимит лайков задаётся ключом, журнал не пишется.

Смотреть в первую очередь надо на две вещи: открылась ли лента и нашлась ли
кнопка лайка. Её селекторы выписаны по аналогии и на живой разметке не
проверялись — если лайк не встал, дело в них.

Запуск из папки backend:

    .venv\Scripts\python.exe tools\warmup_once.py --login narezushki ^
        --proxy "socks5://..." --likes 1
"""

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.services import proxies  # noqa: E402
from app.services.publisher import Account, PublishError, SocialMediaPublisher  # noqa: E402
from app.services.warmup_activity import Прогрев  # noqa: E402

ЗДЕСЬ = Path(__file__).resolve().parent
СЕССИИ = ЗДЕСЬ / "сессии"


def main() -> int:
    parser = argparse.ArgumentParser(description="Один сеанс прогрева")
    parser.add_argument("--login", required=True)
    parser.add_argument("--proxy", help="адрес прокси аккаунта")
    parser.add_argument(
        "--likes",
        type=int,
        default=1,
        help="потолок лайков за сеанс; 0 — только смотреть",
    )
    parser.add_argument("--session", help="файл сессии (по умолчанию tools/сессии/ИМЯ.json)")
    parser.add_argument("--headless", action="store_true", help="без окна браузера")
    доводы = parser.parse_args()

    файл = Path(доводы.session) if доводы.session else СЕССИИ / f"{доводы.login}.json"
    if not файл.exists():
        raise SystemExit(f"Файл сессии {файл} не найден")
    куки = json.loads(файл.read_text(encoding="utf-8")).get("cookies") or []
    if not any(к.get("name") == "sessionid" for к in куки):
        raise SystemExit(f"В {файл.name} нет куки sessionid")

    settings.playwright_headless = доводы.headless
    аккаунт = Account(
        # Идентификатор устойчивый: от него зависят отпечаток устройства и
        # часовой пояс, и меняться от запуска к запуску они не должны.
        id=str(uuid.uuid5(uuid.NAMESPACE_DNS, f"instagram:{доводы.login}")),
        login=доводы.login,
        password="",
        totp_secret=None,
        proxy=доводы.proxy,
        session_data={"cookies": куки},
    )

    print("=" * 64)
    print(f"  Аккаунт: {доводы.login}")
    print(f"  Прокси:  {proxies.describe(доводы.proxy) if доводы.proxy else 'нет, ваш адрес'}")
    print(f"  Лайков не больше: {доводы.likes}")
    print("=" * 64)
    print("  Публикаций не будет: сеанс только смотрит и, может быть, лайкает.")
    print()

    try:
        with SocialMediaPublisher(аккаунт) as publisher:
            publisher.login()
            сводка = Прогрев(publisher).провести(доводы.likes)
    except PublishError as e:
        print(f"[!] Сеанс прерван ({e.kind.value}): {e.message}")
        return 1

    print()
    print(f"[+] Готово: {сводка['маршрут']}, роликов {сводка['просмотрено']}, "
          f"лайков {сводка['лайков']}, суммарно {сводка['секунд']} с")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
