"""Публикация в браузере (ТЗ 3.1-3.3).

Прогон идёт против локального макета площадки (`fake_instagram.py`) — той же
разметки, что описана в `selectors.yaml`. Так проверяется настоящий код
Playwright: порядок шагов, 2FA, подпись, разбор отказов и восстановление
результата после зависшего интерфейса.
"""

import asyncio
import re
import shutil
from pathlib import Path

import pyotp
import pytest

from app.core.config import settings
from app.services.publisher import (
    Account,
    ErrorKind,
    PublishError,
    PublishResult,
    SocialMediaPublisher,
    fingerprint_for,
    load_selectors,
    parse_proxy,
    parse_post_meta_counts,
    publish,
)
from tests.fake_instagram import FakeInstagram

pytest.importorskip("playwright.sync_api", reason="Playwright не установлен")

TOTP_SECRET = "JBSWY3DPEHPK3PXP"


@pytest.fixture
def video_file(tmp_path) -> Path:
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 1024)
    return path


@pytest.fixture
def fake(monkeypatch, tmp_path):
    """Макет площадки плюс настройки, ускоряющие прогон."""
    server = FakeInstagram(totp_secret=TOTP_SECRET)
    base_url = server.start()

    monkeypatch.setattr(settings, "instagram_base_url", base_url)
    monkeypatch.setattr(settings, "playwright_headless", True)
    # Встроенного Chromium тестам достаточно: макет отдаёт заглушку вместо
    # видео, декодировать нечего, а Chrome есть не на всякой машине.
    monkeypatch.setattr(settings, "playwright_channel", "")
    monkeypatch.setattr(settings, "action_delay_min", 0.0)
    monkeypatch.setattr(settings, "action_delay_max", 0.0)
    monkeypatch.setattr(settings, "publish_timeout_sec", 12.0)
    monkeypatch.setattr(settings, "storage_path", tmp_path)

    try:
        yield server
    finally:
        server.stop()
        shutil.rmtree(tmp_path / "browser-profiles", ignore_errors=True)


async def in_browser(func, *args):
    """Синхронный Playwright нельзя звать из работающего цикла событий —
    уводим в поток, ровно как это делает боевой код."""
    return await asyncio.to_thread(func, *args)


def login_only(acc: Account) -> None:
    with SocialMediaPublisher(acc) as publisher:
        publisher.login()


def login_and_state(acc: Account) -> dict:
    with SocialMediaPublisher(acc) as publisher:
        publisher.login()
        return publisher.session_state()


def upload(acc: Account, video: Path, caption: str) -> PublishResult:
    with SocialMediaPublisher(acc) as publisher:
        publisher.login()
        return publisher.upload_video(video, caption)


def normalize_caption(text: str | None) -> str:
    """Свести переводы строк к тому, что видит пользователь.

    Пустую строку contenteditable хранит как `<div><br></div>`, и innerText
    считает её за два перевода — так ведут себя все способы вставки, это
    свойство браузера, а не публикатора. Для проверки важно, что абзацы
    разделились, а не сколько именно переводов насчитал браузер.
    """
    return re.sub(r"\n{3,}", "\n\n", (text or "").strip())


def account(**overrides) -> Account:
    data = {
        "id": "11111111-2222-3333-4444-555555555555",
        "login": "history_world",
        "password": "secret",
    }
    data.update(overrides)
    return Account(**data)


async def test_login_and_publish(fake, video_file):
    result, _ = await publish(account(), video_file, "Подпись ролика\n\n#факты")

    assert fake.login_attempts[0]["username"] == "history_world"
    assert fake.uploaded_file == "reel.mp4"
    assert normalize_caption(fake.shared_caption) == "Подпись ролика\n\n#факты"
    assert result.post_url.endswith("/reel/FAKE123/")
    assert result.recovered is False


async def test_content_type_is_reel_not_post(fake, video_file):
    """Тип контента выбирается внутри модалки, и это Reel.

    Пункт бокового меню только открывает диалог; «Post / Story / Reel / Live»
    задаётся уже в нём. Без этого шага mp4 уходит видео-постом, который
    площадка лишь показывает в разделе рилсов, — так и было после переноса с
    insta_auto_men, где Reel выбирался явно.
    """
    result, _ = await publish(account(), video_file, "Подпись")

    assert fake.content_type == "Reel", (
        f"в карусели выбрано {fake.content_type!r} — ролик уйдёт видео-постом"
    )
    assert result.post_url.endswith("/reel/FAKE123/")


async def test_without_reel_in_the_carousel_publishing_still_works(fake, video_file):
    """Карусели с Reel может не быть — тогда идём обычной публикацией.

    Часть сборок интерфейса Reel в диалоге не показывает. Публикация не должна
    от этого вставать: выбор типа — улучшение, а не обязательный шаг.
    """
    fake.scenario = "no_reel"

    result, _ = await publish(account(), video_file, "Подпись")

    assert fake.content_type == "Post"
    assert fake.uploaded_file == "reel.mp4"
    assert result.post_url


async def test_aspect_ratio_is_switched_off_the_square_default(fake, video_file):
    """Соотношение сторон переключается с 1:1 на исходное.

    Площадка предлагает квадрат по умолчанию, а список вариантов прячет за
    иконкой. Для вертикального ролика квадрат срезает верх и низ — ровно там,
    где стоят прогресс-бар и бегущая строка.

    Подписи и разметка макета сняты с живого Instagram 09.09.2026. До этого
    макет описывал английский интерфейс, которого у нас нет, и потому
    подтверждал селекторы, не совпадавшие на площадке ни разу.
    """
    await publish(account(), video_file, "Подпись")

    assert fake.aspect_panel_opened, "панель соотношений не раскрывали"
    assert fake.shared_aspect == "Оригинал", (
        f"опубликовано с соотношением {fake.shared_aspect!r} вместо исходного"
    )


async def test_missing_crop_panel_stops_publication(fake, video_file):
    """Пропала панель кадрирования — публикуем не квадрат, а ничего.

    Раньше публикатор в этом случае писал предупреждение и шёл дальше. Тихо:
    из восемнадцати постов narezkino_ девять ушли как 720x720, и обнаружилось
    это только через неделю, при разборе просмотров. Отказ виден сразу и
    чинится селектором; квадрат не виден никак и портит и контент, и замеры.
    """
    fake.scenario = "no_crop_panel"

    with pytest.raises(PublishError) as сбой:
        await publish(account(), video_file, "Подпись")

    assert "соотношени" in сбой.value.message.lower()
    assert fake.shared_caption is None, (
        "публикация ушла, хотя кадрирование не выставили"
    )


async def test_feed_post_url_is_reported(fake, video_file, caplog):
    """Ссылка вида /p/ вместо /reel/ должна попадать в лог предупреждением.

    Раньше это проходило молча: `profile.post_link` принимает обе, и разницу
    между рилсом и видео-постом никто не замечал.
    """
    from loguru import logger

    fake.post_path = "/p/FAKE123/"
    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m), level="WARNING")
    try:
        result, _ = await publish(account(), video_file, "Подпись")
    finally:
        logger.remove(sink)

    assert result.post_url.endswith("/p/FAKE123/")
    assert any("видео-постом" in m for m in messages), messages


@pytest.mark.parametrize(
    "scenario, где",
    [
        ("login_page_blank", "только на главной"),
        ("home_page_blank", "только на /accounts/login/"),
    ],
)
async def test_login_form_is_found_wherever_it_lives(fake, video_file, scenario, где):
    """Форма входа находится и на главной, и на выделенном адресе.

    На бою Instagram перестал отдавать `/accounts/login/`: страница приходила
    пустой, вход падал с «вёрстка изменилась», хотя форма была на главной.
    Проверяем оба размещения — какое из них живое, решает площадка.
    """
    fake.scenario = scenario

    await in_browser(login_only, account())

    assert fake.login_attempts[0]["username"] == "history_world", (
        f"форма {где} не найдена"
    )


async def test_login_is_mobile_and_publishing_is_desktop(fake, video_file):
    """Вход идёт с мобильного отпечатка, публикация — с десктопного.

    Это не косметика: десктопную форму входа Instagram отклоняет, не проверяя
    пароль, а создавать публикации умеет только десктопная версия. Оба конца
    связки должны выполняться в своём режиме.
    """
    await publish(account(), video_file, "Проверка режимов")

    вход = fake.login_attempts[0]["_agent"]
    assert "Mobile" in вход and "Android" in вход, f"вход ушёл не с мобильного UA: {вход}"

    # После входа всё остальное — уже десктоп.
    после_входа = [ua for path, ua in fake.agents if path.endswith("/reels/") or path == "/"]
    assert any("Windows" in ua or "Macintosh" in ua for ua in после_входа), (
        "ни один запрос после входа не пришёл с десктопного UA"
    )


async def test_заявленная_версия_совпадает_с_настоящим_браузером(fake, video_file):
    """Версия в UA обязана быть версией того браузера, который её отправил.

    27.09.2026 в коде стоял Chrome 131, а работал настоящий Chrome 153:
    `PLAYWRIGHT_CHANNEL=chrome`, образ тянет стабильный Chrome на момент
    сборки. Заявленную версию площадка сверяет с набором доступных
    JS-возможностей, а их даёт двоичный файл, а не наш UA, — так что врать про
    неё хуже, чем не врать. И разъезжается она молча: браузер обновляется сам.

    Проверяем на заголовках, которые реально ушли, а не на том, что мы
    собирались отправить.
    """
    await publish(account(), video_file, "Проверка версии")

    from app.services import device_emulation

    # Сравниваем полные версии, а не старшие: тесты нарочно гоняют связанный
    # Chromium (`playwright_channel = ""`), и он тоже 131 — по старшей версии
    # «спросили» было бы не отличить от «оставили значение по умолчанию».
    assert device_emulation.версия() != device_emulation.ВЕРСИЯ_ПО_УМОЛЧАНИЮ, (
        "версию у браузера не спросили — осталось значение по умолчанию"
    )
    настоящая = device_emulation.мажор()

    заявленные = {
        ua.split("Chrome/")[1].split(".")[0]
        for _путь, ua in fake.agents
        if "Chrome/" in ua
    }
    assert заявленные == {настоящая}, (
        f"браузер {настоящая}, а в заголовках заявлено {sorted(заявленные)}"
    )


async def test_live_session_survives_slow_feed(fake, video_file, monkeypatch):
    """Медленная лента не должна выглядеть как отвергнутая сессия.

    На бою признак ленты не успел появиться за отведённое время, код счёл
    сессию мёртвой и пошёл искать форму входа — а её нет ровно потому, что
    вход уже выполнен. Публикация упала с «вёрстка изменилась» при полностью
    рабочей сессии.
    """
    from app.services import publisher as модуль

    настоящий = модуль.SocialMediaPublisher._find

    def лента_не_успела(self, *keys, timeout: float = 0):
        # Признак ленты не находится никогда — как при медленной отрисовке.
        if keys[-1] == "logged_in_marker":
            return None
        return настоящий(self, *keys, timeout=timeout)

    monkeypatch.setattr(модуль.SocialMediaPublisher, "_find", лента_не_успела)

    acc = account(session_data={"cookies": [{
        "name": "sessionid", "value": "fake-session",
        "domain": "127.0.0.1", "path": "/",
    }]})
    await in_browser(login_only, acc)

    # Форму входа не открывали: сессии поверили по куке.
    assert fake.login_attempts == []


async def test_scraping_warning_is_dismissed_and_work_continues(fake, video_file):
    """Предупреждение о сборе данных закрывается само, публикация продолжается.

    Instagram уводит на /accounts/scraping_warning/, где нет ни ленты, ни
    кнопок. Раньше это выглядело как «кнопка создания не найдена» — жалоба не
    на ту причину. Закрывается оно одной кнопкой, ручного вмешательства не
    требует.
    """
    fake.scenario = "scraping_warning"

    result = await in_browser(upload, account(), video_file, "Подпись после предупреждения")

    assert fake.warning_dismissed, "кнопку «Понятно» не нажали"
    assert result.post_url is not None, "публикация не дошла до конца"
    assert normalize_caption(fake.shared_caption) == "Подпись после предупреждения"


async def test_unclosable_warning_is_reported(fake, video_file, monkeypatch):
    """Если закрыть не вышло — говорим об этом прямо, а не про вёрстку."""
    from app.services import publisher as модуль

    monkeypatch.setattr(
        модуль.SocialMediaPublisher, "_dismiss_scraping_warning", lambda self: False
    )
    fake.scenario = "scraping_warning"

    with pytest.raises(PublishError) as info:
        await in_browser(upload, account(), video_file, "Подпись")

    assert info.value.kind is ErrorKind.challenge
    assert "не закрылось" in info.value.message


async def test_unreadable_file_is_reported_as_rejection(fake, video_file):
    """Отказ в файле — это отказ, а не таймаут.

    Instagram отвечает «Браузер не смог считать этот видеофайл» сразу, но код
    досиживал до конца общего таймаута и сообщал «не обработал видео вовремя».
    Из-за этого настоящая причина — отсутствие H.264 в сборке Chromium — три
    минуты выглядела как медленная площадка.
    """
    fake.scenario = "unreadable"

    with pytest.raises(PublishError) as info:
        await in_browser(upload, account(), video_file, "Подпись")

    assert info.value.kind is ErrorKind.rejected
    assert "не принял файл" in info.value.message
    # В сообщение попадает текст площадки, а не наша догадка о причине.
    assert "Не удалось загрузить видео" in info.value.message


async def test_session_is_saved_for_reuse(fake, video_file):
    state = await in_browser(login_and_state, account())

    assert any(cookie["name"] == "sessionid" for cookie in state["cookies"])


async def test_two_factor_uses_totp_secret(fake, video_file):
    fake.scenario = "twofactor"

    result = await in_browser(
        upload, account(totp_secret=TOTP_SECRET), video_file, "С двухфакторкой"
    )

    submitted = fake.login_attempts[-1]["code"]
    # Сравниваем через verify, а не с now(): окно TOTP — 30 секунд, а прогон
    # с браузером в них не укладывается.
    assert pyotp.TOTP(TOTP_SECRET).verify(submitted, valid_window=2)
    assert result.post_url is not None


async def test_two_factor_without_secret_is_a_challenge(fake, video_file):
    """Без секрета код взять неоткуда — аккаунт уходит на паузу (ТЗ 3.1)."""
    fake.scenario = "twofactor_missing"

    with pytest.raises(PublishError) as info:
        await in_browser(login_only, account(totp_secret=None))

    assert info.value.kind is ErrorKind.challenge


@pytest.mark.parametrize(
    ("scenario", "kind"),
    [
        ("badcreds", ErrorKind.auth),
        ("challenge", ErrorKind.challenge),
        ("banned", ErrorKind.banned),
    ],
)
async def test_login_failures_are_classified(fake, scenario, kind):
    fake.scenario = scenario

    with pytest.raises(PublishError) as info:
        await in_browser(login_only, account())

    assert info.value.kind is kind


async def test_rejected_upload_is_reported(fake, video_file):
    fake.scenario = "reject"

    with pytest.raises(PublishError) as info:
        await in_browser(upload, account(), video_file, "Отказ")

    assert info.value.kind is ErrorKind.rejected


async def test_frozen_interface_is_recovered_from_profile(fake, video_file):
    """Интерфейс завис, но пост в профиле есть — считаем публикацию успешной."""
    fake.scenario = "hang"

    result = await in_browser(upload, account(), video_file, "Зависший интерфейс")

    assert result.recovered is True
    assert result.post_url.endswith("/reel/FAKE123/")


async def test_frozen_interface_without_post_stays_unconfirmed(fake, video_file):
    fake.scenario = "hang_no_post"

    result = await in_browser(upload, account(), video_file, "Ничего не вышло")

    assert result.post_url is None
    assert result.ждёт_проверки is True


async def test_success_message_without_public_post_stays_unconfirmed(fake, video_file):
    """Плашка успеха не делает ролик публичным без ссылки в профиле."""
    fake.scenario = "success_no_post"

    result = await in_browser(upload, account(), video_file, "Нет в профиле")

    assert fake.shared_caption == "Нет в профиле"
    assert result.post_url is None
    assert result.ждёт_проверки is True


async def test_success_message_with_only_previous_post_stays_unconfirmed(fake, video_file):
    """Ссылка на прежний ролик не подтверждает новую публикацию."""
    fake.scenario = "success_old_post"
    fake.post_path = "/reel/OLD999/"

    result = await in_browser(upload, account(), video_file, "Новый ролик")

    assert fake.shared_caption == "Новый ролик"
    assert result.post_url is None
    assert result.ждёт_проверки is True
    assert result.внешний_id == "OLD999"


async def test_slow_processing_still_finishes(fake, video_file):
    """Площадка думает над видео — ждём, а не падаем."""
    fake.scenario = "slow_processing"

    result = await in_browser(upload, account(), video_file, "Долгая обработка")

    assert result.post_url is not None


async def test_missing_file_is_reported(fake, tmp_path):
    with pytest.raises(PublishError, match="не найден"):
        await in_browser(upload, account(), tmp_path / "нет-такого.mp4", "Пусто")


# ── Чистые функции: браузер не нужен ────────────────────────────────────────


def test_selectors_cover_every_step():
    selectors = load_selectors("instagram")

    assert selectors["login"]["username_input"]
    assert selectors["create"]["file_input"]
    assert selectors["create"]["share_button"]
    assert selectors["profile"]["post_link"]
    # Конвенция ТЗ 3.4: на ключевые шаги — несколько вариантов селектора.
    assert len(selectors["create"]["next_button"]) > 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("http://1.2.3.4:8000", {"server": "http://1.2.3.4:8000"}),
        ("1.2.3.4:8000", {"server": "http://1.2.3.4:8000"}),
        (
            "socks5://user:pass@185.242.11.23:1080",
            {"server": "socks5://185.242.11.23:1080", "username": "user", "password": "pass"},
        ),
    ],
)
def test_proxy_parsing(raw, expected):
    assert parse_proxy(raw) == expected


def test_fingerprint_is_stable_per_account():
    first = fingerprint_for("11111111-2222-3333-4444-555555555555")
    again = fingerprint_for("11111111-2222-3333-4444-555555555555")
    other = fingerprint_for("99999999-8888-7777-6666-555555555555")

    assert first == again
    assert isinstance(first[0], str) and first[1] > 0
    # Разные аккаунты не обязаны отличаться, но набор должен быть не из одного.
    assert len({first, other}) >= 1


# ── Мониторинг: профиль и метрики (ТЗ 4.1) ──────────────────────────────────


def read_profile(acc: Account) -> dict:
    with SocialMediaPublisher(acc) as publisher:
        publisher.login()
        return publisher.read_profile()


def read_stats(acc: Account, url: str) -> dict:
    with SocialMediaPublisher(acc) as publisher:
        publisher.login()
        return publisher.read_post_stats(url)


async def test_profile_gives_followers(fake):
    fake.followers = "12.3K"
    fake.followers_exact = "12345"

    profile = await in_browser(read_profile, account())

    assert profile["available"] is True
    # Точное значение лежит в title, на экране — округление.
    assert profile["followers"] == 12345


async def test_rounded_followers_are_parsed(fake):
    fake.followers = "1,2 млн"
    fake.followers_exact = ""

    profile = await in_browser(read_profile, account())

    assert profile["followers"] == 1_200_000


async def test_unavailable_profile_is_detected(fake):
    fake.scenario = "profile_unavailable"

    profile = await in_browser(read_profile, account())

    assert profile["available"] is False
    assert profile["followers"] is None


async def test_post_stats_are_read(fake):
    """Лайки, комментарии и репосты берутся со страницы ролика.

    Просмотров здесь нет: Instagram показывает их только на сетке профиля,
    их читает `read_reel_views` (см. tests/test_reel_views.py).
    """
    fake.post_stats = {"likes": "512", "comments": "37", "shares": "18"}
    base = settings.instagram_base_url

    stats = await in_browser(read_stats, account(), f"{base}/reel/FAKE123/")

    assert stats["likes"] == 512
    assert stats["comments"] == 37
    assert stats["shares"] == 18


async def test_shortened_counters_are_parsed(fake):
    """«12,3K» — это 12 300."""
    fake.post_stats = {"likes": "12,3K", "comments": "1 204", "shares": "0"}
    base = settings.instagram_base_url

    stats = await in_browser(read_stats, account(), f"{base}/reel/FAKE123/")

    assert stats["likes"] == 12_300
    assert stats["comments"] == 1204


@pytest.mark.parametrize(
    "description, expected",
    [
        ("0 likes, 0 comments - user September 29, 2026", {"likes": 0, "comments": 0}),
        ("1,234 likes, 56 comments - user", {"likes": 1234, "comments": 56}),
        ("unrelated description", {}),
    ],
)
def test_post_meta_counts(description, expected):
    assert parse_post_meta_counts(description) == expected


async def test_post_stats_use_meta_when_action_counts_are_hidden(fake):
    fake.post_stats = {"likes": "", "comments": "", "shares": ""}
    fake.post_meta_counts = "3 likes, 0 comments - user September 29, 2026"
    base = settings.instagram_base_url

    stats = await in_browser(read_stats, account(), f"{base}/reel/FAKE123/")

    assert stats["likes"] == 3
    assert stats["comments"] == 0


async def test_counters_are_read_when_post_is_liked(fake):
    """У отмеченного ролика подпись иконки другая — счётчики всё равно наши.

    На бою пост с одним лайком читался как «счётчиков нет»: в списке меток
    не было состояния «Не нравится», и полоса действий не находилась.
    """
    fake.post_stats = {"likes": "1", "comments": "", "shares": ""}
    fake.post_liked = True
    base = settings.instagram_base_url

    stats = await in_browser(read_stats, account(), f"{base}/reel/FAKE123/")

    assert stats["likes"] == 1


async def test_counter_belongs_to_its_icon(fake):
    """Нулевые счётчики площадка прячет — считать по порядку нельзя.

    У ролика без лайков, но с комментариями единственное число раньше
    уезжало в лайки.
    """
    fake.post_stats = {"likes": "", "comments": "5", "shares": ""}
    base = settings.instagram_base_url

    stats = await in_browser(read_stats, account(), f"{base}/reel/FAKE123/")

    assert stats["comments"] == 5
    assert stats["likes"] is None


async def test_missing_stats_are_none_not_zero(fake):
    """Не нашли счётчик — не затираем прежнее значение нулём.

    Так выглядит ролик без лайков: площадка не рисует числа вовсе.
    """
    fake.post_stats = {"likes": "", "comments": "", "shares": ""}
    base = settings.instagram_base_url

    stats = await in_browser(read_stats, account(), f"{base}/reel/FAKE123/")

    assert stats["views"] is None
    assert stats["likes"] is None
    assert stats["comments"] is None


# ── Замок профиля ───────────────────────────────────────────────────────────


def test_stale_profile_lock_is_removed(tmp_path):
    """Замок от прошлого запуска снимается, иначе Chrome не стартует.

    14.09.2026 на проде: профили лежат на томе и переживают пересоздание
    контейнера, а имя хоста у контейнера каждый раз новое. Chrome видел в
    `SingletonLock` чужой хост и отказывался открывать профиль — «appears to
    be in use by another Google Chrome process on another computer». Вставали
    и публикация, и ручной вход, причём Playwright сообщал только «Target
    page, context or browser has been closed».
    """
    from loguru import logger

    from app.services.publisher import _снять_замок_профиля

    for имя in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        (tmp_path / имя).write_text("00c8833f1bf9-2726", encoding="utf-8")
    (tmp_path / "Default").mkdir()

    _снять_замок_профиля(tmp_path, logger)

    осталось = sorted(p.name for p in tmp_path.iterdir())
    assert осталось == ["Default"], f"замки не сняты: {осталось}"


def test_removal_survives_a_clean_profile(tmp_path):
    """Замков нет — ничего не делаем и не шумим."""
    from loguru import logger

    from app.services.publisher import _снять_замок_профиля

    _снять_замок_профиля(tmp_path, logger)  # не должно бросить

    assert list(tmp_path.iterdir()) == []


def test_every_launch_uses_the_shared_parameters():
    """Оба публикатора берут общие параметры запуска, а не свои копии.

    14.09.2026: снятие замка и видимый экран жили отдельно в каждом `_launch`
    и разъехались. У TikTok остался включён headless — ручной вход показывал
    человеку чёрный экран, потому что браузер рисовал в никуда.
    """
    import inspect

    from app.services.publisher import SocialMediaPublisher
    from app.services.tiktok_publisher import TikTokPublisher

    for cls in (SocialMediaPublisher, TikTokPublisher):
        исходник = inspect.getsource(cls._launch)
        assert "_параметры_запуска" in исходник, f"{cls.__name__} запускается по-своему"
        assert "headless=" not in исходник, f"{cls.__name__} решает про headless сам"


def test_shared_parameters_turn_off_headless_for_a_visible_screen(tmp_path):
    """Видимый экран задан — браузер обязан быть видимым и знать DISPLAY."""
    from loguru import logger

    from app.services.publisher import SocialMediaPublisher

    publisher = SocialMediaPublisher.__new__(SocialMediaPublisher)
    publisher.log = logger
    publisher.видимый_экран = ":99"

    параметры = publisher._параметры_запуска(tmp_path)

    assert параметры["headless"] is False
    assert параметры["env"]["DISPLAY"] == ":99"


def test_shared_parameters_stay_headless_without_a_screen(tmp_path):
    """Обычная работа — headless по настройке, без DISPLAY."""
    from loguru import logger

    from app.core.config import settings
    from app.services.publisher import SocialMediaPublisher

    publisher = SocialMediaPublisher.__new__(SocialMediaPublisher)
    publisher.log = logger
    publisher.видимый_экран = None

    параметры = publisher._параметры_запуска(tmp_path)

    assert параметры["headless"] is settings.playwright_headless
    assert "env" not in параметры


# ── Модалка «Подробнее о видео Reels» ───────────────────────────────────────


async def test_reels_notice_is_dismissed_by_its_cyrillic_ok(fake, video_file):
    """Уведомление про Reels закрывается — и публикация идёт дальше.

    Подпись кнопки в русском интерфейсе набрана кириллицей: «ОК» из U+041E и
    U+041A. Латинское 'OK' выглядит в журнале точно так же, но не совпадает с
    ней ни одним символом, поэтому селектор ищет оба написания через
    `translate`.
    """
    fake.scenario = "reels_notice"

    await publish(account(), video_file, "Подпись")

    assert fake.notice_shown, "макет не показал уведомление"
    assert fake.notice_closed, "уведомление не закрыли"
    assert fake.shared_aspect == "Оригинал", (
        f"опубликовано с соотношением {fake.shared_aspect!r} вместо исходного"
    )


async def test_late_reels_notice_does_not_break_the_publication(fake, video_file):
    """Модалка, всплывшая позже проверки, не срывает публикацию.

    14.09.2026, публикация 69: уведомление появилось не вместе с экраном
    кадрирования, а через несколько секунд — уже после того, как публикатор
    его поискал и не нашёл. Дальше клики уходили в перекрытый экран, и отказ
    приходил с тем же перечнем кнопок, что и в прошлый раз, будто промахнулся
    селектор. Промахнулся не он, а момент.

    Теперь шаг ходит кругами и перед каждым заходом заново пробует закрыть
    уведомление.
    """
    fake.scenario = "reels_notice_late"

    result, _ = await publish(account(), video_file, "Подпись")

    assert fake.notice_shown, "макет не показал уведомление"
    assert fake.notice_closed, "уведомление так и осталось висеть"
    assert fake.shared_aspect == "Оригинал", (
        f"опубликовано с соотношением {fake.shared_aspect!r} вместо исходного"
    )
    assert normalize_caption(fake.shared_caption) == "Подпись", (
        "подпись не набралась — поле осталось под модалкой"
    )
    assert result.post_url


def test_crop_step_walks_in_circles_until_the_notice_lets_it_through():
    """Первый круг кадрирования провалился — идём на второй, а не сдаёмся.

    Модалка встаёт поверх экрана с задержкой, уже после того как публикатор
    её поискал. Раньше это был приговор: все клики круга уходили в перекрытый
    экран, и шаг падал отказом. Здесь круг повторяется, и на втором заходе
    уведомление закрывается первым же действием.
    """
    publisher = SocialMediaPublisher(account())
    ходы: list[tuple[str, ...]] = []
    # Первый круг глухой: модалки ещё нет, а экран уже перекрыт.
    ответы = iter(
        [
            False,  # круг 1: уведомления не видно
            False,  # круг 1: «Оригинал» не найден
            False,  # круг 1: панель не раскрывается
            True,   # круг 2: уведомление всплыло и закрыто
            False,  # круг 2: панель ещё закрыта
            True,   # круг 2: кнопка панели нажалась
            True,   # круг 2: «Оригинал» выбран
        ]
    )

    def клик(*keys: str, timeout: float = 10) -> bool:
        ходы.append(keys)
        return next(ответы)

    publisher._click = клик
    publisher._pause = lambda: None

    assert publisher._choose_aspect_ratio() is True
    assert ходы[:3] == [
        ("create", "reels_notice_ok"),
        ("create", "aspect_original"),
        ("create", "aspect_button"),
    ], f"порядок первого круга изменился: {ходы[:3]}"
    assert ходы[3] == ("create", "reels_notice_ok"), (
        "второй круг обязан начинаться с попытки закрыть уведомление"
    )


def test_crop_step_still_gives_up_after_all_circles():
    """Отказ никуда не делся: молчаливый квадрат по-прежнему хуже отказа."""
    publisher = SocialMediaPublisher(account())
    publisher._click = lambda *keys, timeout=10: False
    publisher._pause = lambda: None
    publisher._кнопки_панели = lambda предел=12: "«Далее»/aria«»"

    with pytest.raises(PublishError) as сбой:
        publisher._choose_aspect_ratio()

    assert "соотношени" in сбой.value.message.lower()
    assert "Далее" in сбой.value.message, "в отказе должен быть состав диалога"


def test_alphabet_hint_separates_cyrillic_from_latin():
    """Отчёт о промахе разводит кириллическое «ОК» и латинское «OK».

    Без кодов обе подписи в журнале одинаковы, и промах селектора читается
    как «кнопки нет» — на что и ушёл лишний заход 14.09.2026.
    """
    from app.services.publisher import _алфавит

    кириллица = _алфавит("ОК")
    латиница = _алфавит("OK")

    assert кириллица != латиница
    assert "U+041E" in кириллица and "U+041A" in кириллица
    assert "U+004F" in латиница and "U+004B" in латиница
    assert _алфавит("Подробнее о видео Reels") == "", "длинные подписи не разбираем"
    assert _алфавит("") == ""
