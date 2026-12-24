"""Живую сессию нельзя затереть обломками.

Разбор 21.09.2026. Три аккаунта из четырёх перестали прогреваться: у
`narezushki` 94 неудачных захода подряд, у `show_narezki12` — 26. Все задачи
отвечали одинаково — «сохранённой сессии нет», — хотя вход делали вручную
несколько дней назад.

Причина оказалась не в площадке, а в одной строке, повторённой в четырёх
местах::

    account.session_data = session_state or account.session_data

`session_state()` отдаёт снимок кук браузера, и пустым он не бывает никогда:
даже у неавторизованного гостя есть `csrftoken`, `datr`, `mid`. Поэтому `or`
не защищал ни от чего. Стоило площадке сбросить вход — и поверх живой сессии
ложились её обломки. Разовый сброс превращался в мёртвый аккаунт навсегда:
дальше всё видело «сессии нет», и лечилось это только ручным входом.

У `sfjbctyiewa` в базе так и осталось 11 кук без `sessionid`.
"""

import pytest

from app.services.publisher import КЛЮЧЕВАЯ_КУКА, годная_сессия


ЖИВАЯ = {"cookies": [{"name": "sessionid", "value": "abc"}, {"name": "csrftoken", "value": "x"}]}
# Ровно то, что осталось у `sfjbctyiewa`: гость, которого площадка помнит.
ОБЛОМКИ = {
    "cookies": [
        {"name": "csrftoken", "value": "x"},
        {"name": "datr", "value": "y"},
        {"name": "ds_user_id", "value": "17841"},
        {"name": "mid", "value": "z"},
    ]
}


# ── Сам признак ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("снимок", "годен"),
    [
        (ЖИВАЯ, True),
        (ОБЛОМКИ, False),
        ({"cookies": []}, False),
        ({}, False),
        (None, False),
        # Площадка гасит куку, присылая её пустой — это отсутствие, а не наличие.
        ({"cookies": [{"name": "sessionid", "value": ""}]}, False),
        ({"cookies": [{"name": "sessionid", "value": "   "}]}, False),
        ({"cookies": [{"name": "sessionid"}]}, False),
    ],
)
def test_usable_session_is_recognised(снимок, годен):
    assert годная_сессия(снимок) is годен


def test_key_cookie_is_the_same_for_both_platforms():
    """`sessionid` — и у Instagram, и у TikTok. Отдельных имён не заводим."""
    assert КЛЮЧЕВАЯ_КУКА == "sessionid"


# ── Ни один писатель не затирает живую сессию ───────────────────────────────


ПИСАТЕЛИ = (
    "app/services/monitoring.py",
    "app/services/posting.py",
    "app/services/stats.py",
    "app/services/warmup_activity.py",
)


@pytest.mark.parametrize("путь", ПИСАТЕЛИ)
def test_no_writer_saves_a_snapshot_blindly(путь):
    """Запись сессии всегда под проверкой.

    Проверяем исходник: прежняя строка `= session_state or ...` выглядела
    безопасной и потому прожила в четырёх местах. Пусть попытка вернуть её
    падает сразу.
    """
    import io
    import re

    исходник = io.open(путь, encoding="utf-8").read()
    # Только исполняемые строки: в пояснениях старый вид упоминается нарочно.
    код = "\n".join(
        строка for строка in исходник.splitlines() if not строка.lstrip().startswith("#")
    )
    записи = re.findall(r"^\s*account\.session_data = .*$", код, re.MULTILINE)
    assert записи, f"в {путь} нет записи сессии — тест устарел"
    for запись in записи:
        assert " or account.session_data" not in запись, (
            f"{путь}: снимок пишется без проверки — {запись.strip()}"
        )
    assert "годная_сессия(" in код, f"{путь}: запись сессии не прикрыта проверкой"
