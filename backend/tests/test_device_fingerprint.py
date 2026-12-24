"""Отпечаток не должен расходиться с настоящим браузером.

27.09.2026 в коде была прописана версия Chrome 131 (ноябрь 2024), а в проде
работал настоящий Chrome — `Browser.getVersion` отвечал «153.0.8010.52»:
`PLAYWRIGHT_CHANNEL=chrome`, и образ тянет стабильный Chrome на момент сборки.
Двадцать две версии разницы.

Врать про версию хуже, чем не врать: заявленную версию сверяют с набором
доступных JS-возможностей, а их даёт настоящий двоичный файл, не наш UA. И
разъезжается такая прописанная версия молча — браузер обновляется сам, а
константа остаётся. Поэтому версию спрашиваем у браузера, а здесь стережём,
чтобы спрашивали.
"""

import pytest

from app.services import device_emulation as de
from app.services.publisher import FINGERPRINTS, fingerprint_for


class ФальшивыйCDP:
    """Отвечает на `Browser.getVersion` тем, что скажут."""

    def __init__(self, продукт: str | None = None, падать: bool = False):
        self.продукт = продукт
        self.падать = падать

    def send(self, метод, параметры=None):
        assert метод == "Browser.getVersion"
        if self.падать:
            raise RuntimeError("сессия закрыта")
        return {"product": self.продукт}


@pytest.fixture(autouse=True)
def свой_кэш_версии(monkeypatch):
    """Версия кэшируется на процесс — тесты не должны влиять друг на друга."""
    monkeypatch.setattr(de, "_версия", de.ВЕРСИЯ_ПО_УМОЛЧАНИЮ)


@pytest.mark.parametrize(
    "продукт, ожидаем",
    [
        ("Chrome/153.0.8010.52", "153.0.8010.52"),
        # В headless продукт зовётся иначе, а версия та же и нужна та же.
        ("HeadlessChrome/153.0.8010.52", "153.0.8010.52"),
        ("Chrome/140.0.1234.5", "140.0.1234.5"),
    ],
)
def test_версия_берётся_у_браузера(продукт, ожидаем):
    assert de.узнать_версию(ФальшивыйCDP(продукт)) == ожидаем
    assert de.версия() == ожидаем
    assert de.мажор() == ожидаем.split(".")[0]


@pytest.mark.parametrize("ответ", [None, "", "Chrome", "какая-то чушь"])
def test_непонятный_ответ_оставляет_прежнее(ответ):
    """Лучше прежнее значение, чем пустое: пустой UA сорвёт публикацию."""
    de.узнать_версию(ФальшивыйCDP(ответ))

    assert de.версия() == de.ВЕРСИЯ_ПО_УМОЛЧАНИЮ


def test_упавший_cdp_не_валит_публикацию():
    """Неверная версия в отпечатке хуже прописанной. Сорванная из-за неё
    публикация — хуже обеих."""
    assert de.узнать_версию(ФальшивыйCDP(падать=True)) == de.ВЕРСИЯ_ПО_УМОЛЧАНИЮ


def test_все_заявления_о_версии_говорят_одно(monkeypatch):
    """UA, бренд-лист и `fullVersion` сверяют между собой — они обязаны сойтись.

    И мобильный UA, и десктопный: вход идёт с мобильного, публикация с
    десктопного, и разойтись они могут независимо.
    """
    de.узнать_версию(ФальшивыйCDP("Chrome/153.0.8010.52"))

    assert all("Chrome/153.0.0.0" in п.user_agent for п in de.МОБИЛЬНЫЕ)
    assert all(б["version"] == "153" for б in de._бренды() if б["brand"] != "Not_A Brand")
    assert de.версия() == "153.0.8010.52"

    for шаблон, w, h in FINGERPRINTS:
        assert "Chrome/153.0.0.0" in de.DesktopProfile(шаблон, w, h).user_agent


def test_в_отпечатках_нет_прописанной_версии():
    """Заготовка обязана оставаться заготовкой.

    Стоит вписать сюда число — и оно снова начнёт молча отставать от браузера,
    который обновляется сам. Это и случилось: 131 против 153.
    """
    for шаблон, _w, _h in FINGERPRINTS:
        assert "{версия}" in шаблон, f"версия прописана в отпечатке: {шаблон}"
        assert "Chrome/1" not in шаблон.replace("Chrome/{версия}", "")


def test_платформа_читается_из_заготовки():
    """`platform` смотрит на заготовку, а не на собранный UA: собранный требует
    знать версию, а платформа от неё не зависит."""
    виндовый, _, маковый = (de.DesktopProfile(ш, w, h) for ш, w, h in FINGERPRINTS)

    assert виндовый.platform == "Win32" and виндовый.hints_platform == "Windows"
    assert маковый.platform == "MacIntel" and маковый.hints_platform == "macOS"


def test_отпечаток_аккаунта_не_прыгает():
    """Один аккаунт — один отпечаток, устойчиво к перезапускам: иначе площадка
    видит, как пользователь меняет устройство между заходами."""
    один = "11111111-2222-3333-4444-555555555555"

    assert fingerprint_for(один) == fingerprint_for(один)
    assert de.timezone_for(один) == de.timezone_for(один)


# ── Отпечаток телефона ──────────────────────────────────────────────────────
#
# До 27.09.2026 мобильная часть была набором констант: все аккаунты входили с
# одного Pixel 6 — один экран, одно число ядер, одно видеоядро. Вход при этом
# идёт именно с мобильного отпечатка, то есть самый проверяемый момент у всех
# аккаунтов был одинаков. Разнообразие давал только часовой пояс.


def test_телефон_выбирается_по_аккаунту_и_не_прыгает():
    """Иначе площадка видит, как пользователь пересаживается с устройства на
    устройство между заходами."""
    один = "11111111-2222-3333-4444-555555555555"
    другой = "99999999-8888-7777-6666-555555555555"

    assert de.mobile_for(один) is de.mobile_for(один)
    # Разные аккаунты не обязаны получить разные телефоны — их всего пять, —
    # но раскладка обязана зависеть от аккаунта.
    раскладка = {de.mobile_for(f"{i}1111111-2222-3333-4444-555555555555").model for i in range(9)}
    assert len(раскладка) > 1, "все аккаунты получили один телефон"
    assert de.mobile_for(другой) in de.МОБИЛЬНЫЕ


def test_видеоядро_соответствует_модели():
    """Pixel 6 заявлял Adreno 660 — видеоядро Snapdragon 888, тогда как у
    Pixel 6 стоит Tensor с Mali. Проверяется одним запросом к WebGL."""
    по_модели = {п.model: п for п in de.МОБИЛЬНЫЕ}

    assert "Mali" in по_модели["Pixel 6"].renderer
    assert "Mali" in по_модели["Pixel 7"].renderer
    assert "Adreno" in по_модели["SM-S918B"].renderer

    for п in de.МОБИЛЬНЫЕ:
        # Вендор и рендерер должны говорить об одном и том же производителе.
        свой = "ARM" if "Mali" in п.renderer else "Qualcomm"
        assert свой in п.vendor, f"{п.model}: {п.vendor} против {п.renderer}"


def test_память_бывает_только_степенью_двойки():
    """`navigator.deviceMemory` округляется до степени двойки и обрезается
    восьмёркой. Мы отдавали 6 — значения, которого не отдаёт ни один настоящий
    браузер, то есть поле ради правдоподобия само было меткой."""
    for п in de.МОБИЛЬНЫЕ:
        assert п.memory in de.ПАМЯТЬ_БЫВАЕТ

    with pytest.raises(AssertionError):
        de.MobileProfile(
            model="Ненастоящий", android="14", width=400, height=800, scale=3,
            vendor="Google Inc. (ARM)", renderer="ANGLE (ARM, Mali-G78 MP20, OpenGL ES 3.2)",
            cores=8, memory=6,
        )


def test_платформа_пишется_как_у_живого_android():
    """«Linux armv81» с цифрой на конце — опечатка, которой нет ни у одного
    браузера. Правильно «armv8l», с буквой."""
    for п in de.МОБИЛЬНЫЕ:
        assert п.platform == "Linux armv8l"


def test_модель_и_версия_android_попадают_в_ua(monkeypatch):
    de.узнать_версию(ФальшивыйCDP("Chrome/153.0.8010.52"))
    п = de.МОБИЛЬНЫЕ[0]

    assert f"Android {п.android}; {п.model}" in п.user_agent
    assert "Chrome/153.0.0.0 Mobile Safari" in п.user_agent


# ── Видеоядро десктопа ──────────────────────────────────────────────────────


def test_видеоядро_десктопа_соответствует_системе():
    """Всё немобильное отдавало «Apple M1» — включая два отпечатка из трёх,
    которые в UA заявляли Windows. Это не слабость отпечатка, а противоречие
    внутри него."""
    for шаблон, w, h in FINGERPRINTS:
        профиль = de.DesktopProfile(шаблон, w, h)
        вендор, рендерер = профиль.webgl
        if профиль.mac:
            assert "Apple" in вендор and "Apple M1" in рендерер
        else:
            assert "Apple" not in вендор and "Apple" not in рендерер
            assert "Direct3D11" in рендерер, "на Windows рисует D3D, а не Metal"


# ── Скрипт правок ───────────────────────────────────────────────────────────


def test_скрипт_несёт_оба_набора_и_ничего_не_оставляет_на_window():
    """Скрипт один на обе эмуляции: снять `add_init_script` нельзя, а сессия
    начинается мобильной и после входа становится десктопной.

    Наборы лежат внутри замыкания. Лишнее свойство на `window` — метка, и
    искать его проще, чем всё остальное, что мы прячем.
    """
    мобильный = de.МОБИЛЬНЫЕ[0]
    десктопный = de.DesktopProfile(*FINGERPRINTS[0])
    скрипт = de.antidetect_script(мобильный, десктопный)

    assert мобильный.renderer in скрипт
    assert десктопный.webgl[1] in скрипт
    assert "__НАБОРЫ__" not in скрипт, "подстановка не сработала"
    assert "window.НАБОРЫ" not in скрипт and "var НАБОРЫ" not in скрипт
    assert скрипт.lstrip().startswith("(() =>"), "наборы обязаны быть внутри замыкания"


# ── Шум canvas и audio ──────────────────────────────────────────────────────
#
# Все аккаунты рисуют на одном сервере одним браузером без видеокарты — и до
# 27.09.2026 отдавали один и тот же хеш полотна. Это самый дешёвый способ
# склеить наши аккаунты между собой: дешевле, чем разбирать отпечаток по полям.


def test_семя_шума_своё_у_аккаунта_и_не_меняется():
    """Постоянство здесь важнее разнообразия: у живого браузера хеш полотна не
    меняется вовсе, и прыгающий от захода к заходу подозрительнее одинакового."""
    один = "11111111-2222-3333-4444-555555555555"
    другой = "99999999-8888-7777-6666-555555555555"

    assert de.семя_для(один) == de.семя_для(один)
    assert de.семя_для(один) != de.семя_для(другой)


def test_разные_аккаунты_получают_разный_скрипт():
    м, д = de.МОБИЛЬНЫЕ[0], de.DesktopProfile(*FINGERPRINTS[0])

    первый = de.antidetect_script(м, д, de.семя_для("aaaa"))
    второй = de.antidetect_script(м, д, de.семя_для("bbbb"))

    assert первый != второй, "при одинаковом устройстве хеш полотна обязан отличаться"


def test_шум_накладывается_только_на_мелкие_полотна():
    """Большие полотна — это кадры видео, которые площадка читает при загрузке
    ролика. Там копирование дорого, а портить нечего: отпечаток снимают с
    полотна в пару сотен пикселей."""
    скрипт = de.antidetect_script(de.МОБИЛЬНЫЕ[0], de.DesktopProfile(*FINGERPRINTS[0]), 1)

    assert "ПРЕДЕЛ_ПЛОЩАДИ" in скрипт
    assert "getImageData" in скрипт and "toDataURL" in скрипт and "toBlob" in скрипт
    assert "getChannelData" in скрипт, "звуковой отпечаток тоже снимают"


def test_подделки_маскируются_под_родные():
    """Подменённая функция сознавалась в одну строку: `toString()` возвращал наш
    исходник вместо «[native code]». Проверено на живом браузере — теперь
    возвращает родной вид, и сам `toString` тоже."""
    скрипт = de.antidetect_script(de.МОБИЛЬНЫЕ[0], de.DesktopProfile(*FINGERPRINTS[0]), 1)

    assert "Function.prototype.toString = замаскировать" in скрипт
    # Каждая подмена обязана пройти через маскировку, иначе смысла в ней нет.
    assert скрипт.count("замаскировать(") >= 6


# ── WebRTC ──────────────────────────────────────────────────────────────────


def test_webrtc_не_ходит_в_обход_прокси():
    """Браузер ходит через `--proxy-server`, но WebRTC работает по UDP и прокси
    уважать не обязан: STUN-запрос уходит напрямую и отдаёт адрес сервера.
    Прокси у каждого аккаунта свой, а настоящий адрес один на всех — такая
    утечка склеивает аккаунты надёжнее любого отпечатка.
    """
    from app.services.publisher import АРГУМЕНТЫ_ЗАПУСКА

    политика = "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
    assert политика in АРГУМЕНТЫ_ЗАПУСКА
    assert "--disable-blink-features=AutomationControlled" in АРГУМЕНТЫ_ЗАПУСКА
    # Убирать сам `RTCPeerConnection` нельзя: его отсутствие — отдельная метка.
    assert not any("RTCPeerConnection" in а for а in АРГУМЕНТЫ_ЗАПУСКА)


def test_оба_публикатора_берут_общие_аргументы():
    """Аргументы уже однажды разъехались между площадками: 14.09.2026 у TikTok
    остался включён headless, потому что параметры запуска жили отдельно."""
    import inspect

    from app.services.publisher import SocialMediaPublisher
    from app.services.tiktok_publisher import TikTokPublisher

    for cls in (SocialMediaPublisher, TikTokPublisher):
        исходник = inspect.getsource(cls._launch)
        assert "АРГУМЕНТЫ_ЗАПУСКА" in исходник, f"{cls.__name__} собирает аргументы сам"


# ── Поведение ───────────────────────────────────────────────────────────────


def test_форма_входа_набирается_а_не_подставляется():
    """`fill()` подставляет значение целиком и не вызывает ни одного нажатия
    клавиши. Для формы входа это худший способ: именно её разглядывают
    внимательнее всего, а подпись к публикации мы при этом честно печатали
    посимвольно — то есть в самом проверяемом месте было хуже, чем в остальных.
    """
    import inspect

    from app.services.publisher import SocialMediaPublisher

    исходник = inspect.getsource(SocialMediaPublisher.login)
    assert ".fill(" not in исходник, "логин или пароль всё ещё подставляются целиком"
    assert "_набрать(" in исходник

    двухфакторка = inspect.getsource(SocialMediaPublisher._pass_two_factor)
    assert ".fill(" not in двухфакторка and "_набрать(" in двухфакторка


def test_подстановка_для_ручного_входа_остаётся_подстановкой():
    """Здесь `fill` осознан: подстановка идёт по кругу, пока человек входит в
    окне VNC, и набирать поверх того, что он печатает сам, — верный способ
    испортить ему вход. Нажатия клавиш даст он же."""
    import inspect

    from app.services.publisher import SocialMediaPublisher

    исходник = inspect.getsource(SocialMediaPublisher.подставить_учётные_данные)
    assert ".fill(" in исходник


def test_скорость_набора_выбирается_а_не_прописана():
    """Постоянный интервал между нажатиями так же узнаваем, как и отсутствие
    нажатий вовсе. У TikTok стояло ровно 60 мс на знак."""
    import inspect

    from app.services import tiktok_publisher
    from app.services.publisher import SocialMediaPublisher

    набор = inspect.getsource(SocialMediaPublisher._набрать)
    assert "random.uniform" in набор

    тикток = inspect.getsource(tiktok_publisher.TikTokPublisher)
    assert "delay=60" not in тикток, "скорость набора подписи прописана числом"


def test_технические_паузы_с_разбросом_но_не_короче():
    """Ряд одинаковых интервалов сам по себе описывает автоматику. Но пауза
    нужна площадке, чтобы дорисовать интерфейс, — поэтому разброс только вверх.
    """
    import inspect

    from app.services import publisher as модуль

    ждать = inspect.getsource(модуль.SocialMediaPublisher._ждать)
    assert "1.0 + random.uniform(0.0" in ждать, "разброс обязан идти только вверх"

    # Шаги публикации больше не ждут ровное число секунд.
    for метод in ("_publish_flow", "_await_publication"):
        если_есть = getattr(модуль.SocialMediaPublisher, метод, None)
        if если_есть is None:
            continue
        исходник = inspect.getsource(если_есть)
        assert "time.sleep(2)" not in исходник and "time.sleep(3)" not in исходник


# ── Часовой пояс под прокси ─────────────────────────────────────────────────
#
# Пояс браузера мы задаём сами — иначе берётся пояс машины, а сервер живёт в
# UTC. Но выбирался он по хешу id аккаунта, то есть вразрез с прокси: аккаунт на
# немецком адресе заявлял Asia/Yekaterinburg. Пару «IP в Германии, часы на
# Урале» площадке ничего не стоит сверить, а живой пользователь так не выглядит.


def test_пояс_аккаунта_важнее_выбора_по_хешу():
    from app.services.publisher import Account as ДанныеАккаунта
    from app.services.publisher import SocialMediaPublisher

    один = "11111111-2222-3333-4444-555555555555"
    по_хешу = de.timezone_for(один)

    свой = SocialMediaPublisher(
        ДанныеАккаунта(id=один, login="l", password="p", timezone="Europe/Berlin")
    )
    без_своего = SocialMediaPublisher(ДанныеАккаунта(id=один, login="l", password="p"))

    assert свой._timezone == "Europe/Berlin"
    assert без_своего._timezone == по_хешу, "без выясненного пояса остаётся выбор по хешу"


def test_пояс_доезжает_до_публикатора_из_всех_мест():
    """Данные аккаунта собираются в четырёх местах, и они уже однажды
    разъехались. Пояс, потерянный в одном из них, вернул бы прежнее поведение
    молча — публикация бы шла, просто с поясом вразрез с прокси.
    """
    import ast
    import pathlib

    места = []
    for путь in pathlib.Path("app/services").glob("*.py"):
        дерево = ast.parse(путь.read_text(encoding="utf-8"))
        for узел in ast.walk(дерево):
            if (
                isinstance(узел, ast.Call)
                and getattr(узел.func, "id", "") in ("PublisherAccount", "Account")
                and any(k.arg == "login" for k in узел.keywords)
            ):
                места.append((путь.name, узел.lineno, {k.arg for k in узел.keywords}))

    assert места, "не нашли ни одного места сборки — тест перестал проверять смысл"
    без_пояса = [(ф, л) for ф, л, поля in места if "timezone" not in поля]
    assert not без_пояса, f"пояс не передан: {без_пояса}"


def test_отпечаток_попадает_в_журнал():
    """Отпечаток нигде не записывался, и на вопрос «с какого устройства ходил
    этот аккаунт» ответить было нечем — ни при проверке выкатки, ни при разборе,
    почему аккаунт срезали.

    Строчка обязана назвать всё, что отличает один аккаунт от другого: модель,
    экран, видеоядро и пояс. Без любой из этих частей журнал не отвечает на
    вопрос, ради которого заведён.
    """
    import inspect

    from app.services.publisher import SocialMediaPublisher

    исходник = inspect.getsource(SocialMediaPublisher._записать_отпечаток)
    for часть in ("model", "android", "width", "renderer", "_timezone", "версия"):
        assert часть in исходник, f"в журнал не попадает {часть}"

    # Зовётся после эмуляции: до неё версия ещё значение по умолчанию.
    запуск = inspect.getsource(SocialMediaPublisher._launch)
    assert запуск.index("apply_mobile") < запуск.index("_записать_отпечаток")


def test_отпечаток_пишут_оба_публикатора():
    """У каждой площадки свой `_launch`, и они уже дважды разъезжались: сначала
    headless и снятие замка профиля, потом эта самая строчка. Её поставили только
    в инстаграмный, и проверка выкатки на тиктоковском аккаунте показала пустой
    журнал.
    """
    import inspect

    from app.services.publisher import SocialMediaPublisher
    from app.services.tiktok_publisher import TikTokPublisher

    for cls in (SocialMediaPublisher, TikTokPublisher):
        исходник = inspect.getsource(cls._launch)
        assert "_записать_отпечаток" in исходник, (
            f"{cls.__name__} запускает браузер молча — чем он вышел, не узнать"
        )


def test_строчка_рассказывает_про_тот_вид_в_котором_сессия_началась():
    """Инстаграмная сессия стартует мобильной, тиктоковская сразу десктопной.
    Печатать телефон для десктопной значило бы врать в журнале — а журнал для
    того и нужен, чтобы ему верить.
    """
    import inspect

    from app.services.publisher import SocialMediaPublisher

    исходник = inspect.getsource(SocialMediaPublisher._записать_отпечаток)
    assert "_is_mobile" in исходник
    assert "_desktop" in исходник and "_mobile" in исходник
