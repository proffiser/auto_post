"""Согласованная эмуляция устройства через CDP (ТЗ 3.2).

Зачем это нужно. Instagram отклоняет запрос входа с десктопной веб-версии:
на `/api/graphql` приходит `{"errors":[{"message":"Rate limit exceeded",
"code":1675004}]}`, причём одинаково с любого адреса и даже для несуществующего
логина — пароль при этом не проверяется вовсе. Интерфейс рисует на такой сбой
общую надпись «Введены неверные данные для входа», из-за чего отказ легко
принять за неверный пароль.

Мобильная версия ходит другим путём — `/async/wbloks/fetch/` — и отвечает
предметно. Поэтому вход делаем в мобильной эмуляции, а потом переводим сессию
в десктоп: создание публикаций есть только там (в мобильной вебе меню «+» не
даёт Reels).

Ключевая деталь — подменить один `user_agent` мало. Тогда UA говорит про
Android, а Client Hints (`sec-ch-ua-mobile`), `navigator.maxTouchPoints` и
метрики экрана остаются десктопными, и расхождение само по себе выдаёт
автоматизацию. `Emulation.setDeviceMetricsOverride` вместе с
`setUserAgentOverride` дают ту же картину, что DevTools Device Mode.

Проверено 31.08.2026: с десктопной эмуляцией вход не проходит, с мобильной —
площадка отвечает по существу.

Перепроверено 06.09.2026, теперь основательно: публикация видео из мобильной
веб-версии невозможна вовсе. Страницы `/create/`, `/create/select/` и
`/create/reel/` открываются и содержат по одному `input[type=file]`, mp4 в них
кладётся программно без ошибок (атрибут `accept` при `set_input_files` не
действует, так что дело не в нём) — и страница не реагирует ничем: ни
редактора, ни диалога, ни перехода. То же на трёх полях главной. Путь
подтверждён вручную человеком в том же мобильном окне.

Вывод: перевод сессии в десктоп перед созданием публикации — не обходной
манёвр, а единственный рабочий вариант для браузерного маршрута. Следующая
альтернатива лежит уже за пределами браузера: официальный Content Publishing
API (ТЗ 3.1, точка расширения описана в README) либо автоматизация настоящего
приложения на устройстве.

Отдельно про разнообразие. Отпечаток обязан отличаться от аккаунта к аккаунту,
иначе площадке нечего искать: одинаковый набор — это и есть готовый признак
фермы. До 27.09.2026 мобильная часть была набором констант, и все аккаунты
входили с одного и того же Pixel 6 с одним и тем же экраном, числом ядер и
видеоядром. Разнообразие давал только часовой пояс. Теперь устройство
выбирается по id аккаунта, как и десктопный отпечаток, и держится за ним.
"""

import hashlib
import json
import re
from dataclasses import dataclass

from playwright.sync_api import BrowserContext, CDPSession, Page

# Версию браузера спрашиваем у самого браузера, а не прописываем здесь.
#
# Прописанная разъезжается молча и незаметно. 27.09.2026 в коде стоял Chrome
# 131 (ноябрь 2024), а `Browser.getVersion` у настоящего Chrome в проде отвечал
# «153.0.8010.52»: `PLAYWRIGHT_CHANNEL=chrome`, и образ тянет стабильный Chrome
# на момент сборки. То есть браузер был свежий, а мы двадцать две версии врали
# про него — и это хуже, чем не врать вовсе: заявленную версию площадка
# сверяет с набором доступных JS-возможностей, а их даёт настоящий двоичный
# файл, не наш UA.
#
# Значение ниже — только на случай, если спросить пока некого: до первого
# запуска браузера в процессе. После первого запуска оно не используется.
ВЕРСИЯ_ПО_УМОЛЧАНИЮ = "131.0.6778.70"

_версия = ВЕРСИЯ_ПО_УМОЛЧАНИЮ

# «Chrome/153.0.8010.52» или «HeadlessChrome/153.0.8010.52» — берём числа.
_ВЕРСИЯ_ИЗ_ПРОДУКТА = re.compile(r"(\d+(?:\.\d+){1,3})")


def узнать_версию(cdp: CDPSession) -> str:
    """Спросить работающий браузер, какая он версия, и запомнить на процесс.

    `Browser.getVersion` отвечает настоящей версией двоичного файла, а не тем,
    что мы наговорили в UA. Ошибку глотаем: неверная версия в отпечатке хуже
    прописанной, но сорванная из-за неё публикация — хуже обеих.
    """
    global _версия
    try:
        продукт = str(cdp.send("Browser.getVersion").get("product") or "")
    except Exception:  # noqa: BLE001 — CDP мог закрыться, это не повод падать
        return _версия
    найдено = _ВЕРСИЯ_ИЗ_ПРОДУКТА.search(продукт)
    if найдено:
        _версия = найдено.group(1)
    return _версия


def версия() -> str:
    """Полная версия: «153.0.8010.52»."""
    return _версия


def мажор() -> str:
    """Старшая часть версии: «153». Её и показывают в UA и в бренд-листе."""
    return _версия.split(".")[0]


def версия_для_ua() -> str:
    """Версия в том виде, в каком её пишет сам Chrome в UA: «153.0.0.0»."""
    return f"{мажор()}.0.0.0"


def _бренды() -> list[dict[str, str]]:
    """Бренд-лист Client Hints. Версия обязана совпадать с UA — их сверяют."""
    return [
        {"brand": "Google Chrome", "version": мажор()},
        {"brand": "Chromium", "version": мажор()},
        {"brand": "Not_A Brand", "version": "24"},
    ]


# Сколько памяти отдаёт `navigator.deviceMemory`.
#
# Не произвольное число: браузер округляет объём до степени двойки и обрезает
# сверху восьмёркой — бывают только 0.25, 0.5, 1, 2, 4 и 8. До 27.09.2026 мы
# отдавали 6, чего не отдаёт ни один настоящий браузер. То есть поле, заведённое
# ради правдоподобия, само было уникальной меткой.
ПАМЯТЬ_БЫВАЕТ = (0.25, 0.5, 1, 2, 4, 8)


@dataclass(frozen=True)
class MobileProfile:
    """Телефон, с которого аккаунт ходит на площадку.

    Поля связаны между собой, и связь настоящая, а не декоративная: видеоядро
    обязано соответствовать модели. До 27.09.2026 Pixel 6 заявлял Adreno 660 —
    видеоядро Snapdragon 888, а у Pixel 6 стоит Tensor с Mali-G78. Проверяется
    это одним запросом к WebGL.
    """

    model: str
    android: str
    width: int
    height: int
    scale: float
    #: `UNMASKED_VENDOR_WEBGL` и `UNMASKED_RENDERER_WEBGL` — в том виде, в каком
    #: их отдаёт современный Chrome через ANGLE.
    vendor: str
    renderer: str
    cores: int
    memory: int
    #: `navigator.platform`. У Android Chrome это «Linux armv8l» — с буквой «l»
    #: на конце. До 27.09.2026 здесь стояло «Linux armv81» с цифрой: опечатка,
    #: которой нет ни у одного живого браузера, то есть готовая метка.
    platform: str = "Linux armv8l"
    touch: int = 5

    def __post_init__(self) -> None:
        assert self.memory in ПАМЯТЬ_БЫВАЕТ, (
            f"{self.model}: deviceMemory {self.memory} браузер не отдаёт — "
            f"бывают только {ПАМЯТЬ_БЫВАЕТ}"
        )

    @property
    def user_agent(self) -> str:
        return (
            f"Mozilla/5.0 (Linux; Android {self.android}; {self.model}) "
            f"AppleWebKit/537.36 (KHTML, like Gecko) "
            f"Chrome/{версия_для_ua()} Mobile Safari/537.36"
        )


# Телефоны, между которыми раскладываются аккаунты. Выбор — по id аккаунта, как
# у десктопного отпечатка и часового пояса: телефон не должен меняться между
# заходами, иначе площадка видит, как пользователь пересаживается с устройства
# на устройство.
#
# Пары «модель — видеоядро» настоящие: Tensor идёт с Mali, Snapdragon с Adreno,
# Exynos с Mali. Число ядер и память — тоже от настоящих характеристик.
МОБИЛЬНЫЕ: tuple[MobileProfile, ...] = (
    MobileProfile(
        model="Pixel 6", android="13",
        width=412, height=915, scale=2.625,
        vendor="Google Inc. (ARM)",
        renderer="ANGLE (ARM, Mali-G78 MP20, OpenGL ES 3.2)",
        cores=8, memory=8,
    ),
    MobileProfile(
        model="Pixel 7", android="14",
        width=412, height=915, scale=2.625,
        vendor="Google Inc. (ARM)",
        renderer="ANGLE (ARM, Mali-G710 MP7, OpenGL ES 3.2)",
        cores=8, memory=8,
    ),
    MobileProfile(
        model="SM-S918B", android="14",
        width=412, height=883, scale=3.5,
        vendor="Google Inc. (Qualcomm)",
        renderer="ANGLE (Qualcomm, Adreno (TM) 740, OpenGL ES 3.2)",
        cores=8, memory=8,
    ),
    MobileProfile(
        model="SM-A536B", android="13",
        width=412, height=915, scale=2.625,
        vendor="Google Inc. (ARM)",
        renderer="ANGLE (ARM, Mali-G68 MP4, OpenGL ES 3.2)",
        cores=8, memory=4,
    ),
    MobileProfile(
        model="2201117TY", android="12",
        width=393, height=873, scale=2.75,
        vendor="Google Inc. (Qualcomm)",
        renderer="ANGLE (Qualcomm, Adreno (TM) 610, OpenGL ES 3.2)",
        cores=8, memory=4,
    ),
)


def mobile_for(account_id: str) -> MobileProfile:
    """Телефон аккаунта — устойчиво к перезапускам."""
    digest = hashlib.sha256(f"mobile:{account_id}".encode("utf-8")).digest()
    return МОБИЛЬНЫЕ[digest[0] % len(МОБИЛЬНЫЕ)]


# Часовые пояса. Без явной установки браузер берёт пояс машины, а сервер живёт
# в UTC — и все аккаунты выглядят как один пользователь в нулевом поясе при
# русском интерфейсе. Выбор детерминирован по id аккаунта, как и остальной
# отпечаток: у одного аккаунта пояс не должен прыгать между запусками.
TIMEZONES = (
    "Europe/Moscow",
    "Europe/Moscow",
    "Europe/Samara",
    "Asia/Yekaterinburg",
    "Europe/Kaliningrad",
)
DEFAULT_TIMEZONE = "Europe/Moscow"


def timezone_for(account_id: str) -> str:
    """Часовой пояс аккаунта — устойчиво к перезапускам."""
    digest = hashlib.sha256(f"tz:{account_id}".encode("utf-8")).digest()
    return TIMEZONES[digest[0] % len(TIMEZONES)]


@dataclass(frozen=True)
class DesktopProfile:
    """Десктопный отпечаток: тот же, что уже выбирается по id аккаунта.

    Хранит не готовый UA, а заготовку с `{версия}`: версию подставляет
    настоящий браузер (см. `узнать_версию`), и прописать её здесь значило бы
    снова разъехаться с ним — ровно то, из-за чего мы двадцать две версии
    выдавали Chrome 153 за Chrome 131.
    """

    ua_шаблон: str
    width: int
    height: int
    cores: int = 8
    memory: int = 8

    @property
    def user_agent(self) -> str:
        return self.ua_шаблон.format(версия=версия_для_ua())

    @property
    def mac(self) -> bool:
        return "Macintosh" in self.ua_шаблон

    @property
    def platform(self) -> str:
        return "MacIntel" if self.mac else "Win32"

    @property
    def hints_platform(self) -> str:
        return "macOS" if self.mac else "Windows"

    @property
    def webgl(self) -> tuple[str, str]:
        """Вендор и рендерер под заявленную систему.

        До 27.09.2026 всё немобильное отдавало «Apple Inc.» и «Apple M1» — в
        том числе два отпечатка из трёх, которые в UA заявляли Windows.
        Windows-браузер с видеоядром Apple M1 — это не слабое место отпечатка,
        а прямое противоречие внутри него.
        """
        if self.mac:
            return (
                "Google Inc. (Apple)",
                "ANGLE (Apple, ANGLE Metal Renderer: Apple M1, Unspecified Version)",
            )
        return (
            "Google Inc. (Intel)",
            "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) "
            "Direct3D11 vs_5_0 ps_5_0, D3D11)",
        )


# Правки поверх Emulation: то, чего метрики и UA не покрывают.
#
# Скрипт один на обе эмуляции и сам смотрит на UA текущего документа: сессия
# начинается мобильной и после входа становится десктопной, а `add_init_script`
# снять уже нельзя. Поэтому значения выбираются в момент создания документа —
# после смены UA страница всё равно перезагружается. Оба набора приходят
# внутрь скрипта, и он берёт свой.
#
# Что здесь закрыто и почему (сверено с insta_auto_men, откуда переносили):
#
# * `languages` — главное. CDP получает `acceptLanguage` в виде HTTP-заголовка
#   («ru-RU,ru;q=0.9»), и Chrome раскладывает его в `navigator.languages`
#   вместе с весом: `['ru-RU', 'ru;q=0.9']`. Такого значения не бывает ни у
#   одного живого браузера — это готовый уникальный маркер. Собираем список
#   заново из `navigator.language`.
# * `plugins` — у Android Chrome их ноль, а мы отдавали пять: прямое
#   противоречие мобильному UA.
# * WebGL — вендор и рендерер должны соответствовать заявленному устройству.
# * `permissions.query` для уведомлений — в headless `Notification.permission`
#   равен `denied`, у обычного браузера `default`.
#
# Что добавлено 27.09.2026:
#
# * `Function.prototype.toString` — любая наша подмена сознавалась в одну
#   строку: `WebGLRenderingContext.prototype.getParameter.toString()` возвращал
#   наш код вместо «[native code]». Теперь подделки помнят, чем были, и врут
#   про себя так же, как про всё остальное.
# * шум canvas и audio — все аккаунты рисовали на одном сервере одним и тем же
#   браузером без видеокарты, то есть отдавали один и тот же хеш. Это самый
#   дешёвый способ склеить наши аккаунты между собой, и он был открыт. Шум
#   детерминирован по аккаунту: у одного он всегда один, у разных — разный.
_СКРИПТ = """
(() => {
  const НАБОРЫ = __НАБОРЫ__;
  const мобильный = /Android|Mobile/.test(navigator.userAgent);
  const о = мобильный ? НАБОРЫ.mobile : НАБОРЫ.desktop;

  // ── Подделки помнят, чем были ──────────────────────────────────────────
  //
  // Подменённая функция сознавалась первой же проверкой: `toString()` у неё
  // возвращал наш исходник вместо «function getParameter() { [native code] }».
  // Держим соответствие «подделка → исходная» и подменяем сам `toString`,
  // чтобы он отвечал за исходную. Себя он тоже обязан выдать за родной —
  // иначе маскировка выдаёт себя же.
  const подделки = new WeakMap();
  const родной_toString = Function.prototype.toString;
  const замаскировать = (подделка, исходная) => {
    try {
      подделки.set(подделка, исходная);
      Object.defineProperty(подделка, 'name', {
        value: исходная.name, configurable: true,
      });
    } catch (e) { /* не вышло — хуже прежнего не стало */ }
    return подделка;
  };
  Function.prototype.toString = замаскировать(function () {
    return родной_toString.call(подделки.get(this) || this);
  }, родной_toString);

  // Подменяем там же, где свойство лежит у настоящего браузера — на
  // прототипе. Определение прямо на `navigator` оставляло собственную
  // запись, которой у обычного Chrome нет: `Object.getOwnPropertyNames`
  // показывал её первому же детектору.
  const определить = (имя, значение) => {
    try {
      const цель = Object.getOwnPropertyDescriptor(Navigator.prototype, имя)
        ? Navigator.prototype
        : navigator;
      Object.defineProperty(цель, имя, {
        get: () => значение,
        configurable: true,
        enumerable: true,
      });
    } catch (e) { /* свойство могло быть уже переопределено */ }
  };

  // Список языков собираем сами: из CDP он приходит с весами вида «ru;q=0.9».
  const язык = navigator.language || 'ru-RU';
  const базовый = язык.split('-')[0];
  определить('languages', Object.freeze(базовый && базовый !== язык ? [язык, базовый] : [язык]));

  // Именно `false`, а не удаление. У настоящего Chrome свойство есть и
  // равно `false`; отсутствие заметнее исходного `true` — проверка
  // `'webdriver' in navigator` проваливается там, где у обычного браузера
  // проходит.
  определить('webdriver', false);
  определить('hardwareConcurrency', о.cores);
  определить('deviceMemory', о.memory);
  определить('maxTouchPoints', о.touch);
  if (мобильный) определить('plugins', Object.freeze([]));

  window.chrome = window.chrome || { runtime: {} };

  // Вендор и рендерер видеоядра под заявленное устройство. По умолчанию
  // отдавалось «WebKit», что не похоже ни на один настоящий набор.
  const подменить = (прототип) => {
    if (!прототип) return;
    const исходный = прототип.getParameter;
    прототип.getParameter = замаскировать(function (параметр) {
      if (параметр === 37445) return о.vendor;
      if (параметр === 37446) return о.renderer;
      return исходный.call(this, параметр);
    }, исходный);
  };
  подменить(window.WebGLRenderingContext && WebGLRenderingContext.prototype);
  подменить(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype);

  // ── Шум canvas ─────────────────────────────────────────────────────────
  //
  // Все аккаунты рисуют на одном сервере одним браузером без видеокарты, то
  // есть отдают один и тот же хеш картинки. Это самый дешёвый способ склеить
  // наши аккаунты между собой — дешевле, чем разбирать отпечаток по полям.
  //
  // Сдвигаем младший бит синего канала у горстки пикселей. Выбор пикселей и
  // сдвиг детерминированы по аккаунту: у одного аккаунта хеш всегда один
  // (прыгающий от захода к заходу хеш подозрительнее постоянного), у разных
  // аккаунтов — разный.
  //
  // Только маленькие полотна. Отпечаток снимают с полотна в пару сотен
  // пикселей, а большие — это кадры видео, которые площадка читает при
  // загрузке ролика: там и копирование дорого, и портить нечего.
  const ПРЕДЕЛ_ПЛОЩАДИ = 65536;
  const семя = о.seed;
  const сдвиг = (индекс) => ((семя >> (индекс % 24)) & 1) ? 1 : -1;

  const исказить = (данные) => {
    // Шагаем крупно и редко: тысяча правок на полотно не нужна, нужна
    // устойчивая и незаметная глазу разница.
    const шаг = Math.max(4, (данные.length / 64) | 0) * 4;
    for (let i = 0, n = 0; i < данные.length; i += шаг, n++) {
      const синий = i + 2;
      if (синий >= данные.length) break;
      const было = данные[синий];
      const стало = было + сдвиг(n + (семя % 7));
      данные[синий] = стало < 0 ? 0 : стало > 255 ? 255 : стало;
    }
    return данные;
  };

  const мелкое = (полотно) =>
    полотно && полотно.width * полотно.height <= ПРЕДЕЛ_ПЛОЩАДИ;

  if (window.CanvasRenderingContext2D) {
    const исходный = CanvasRenderingContext2D.prototype.getImageData;
    CanvasRenderingContext2D.prototype.getImageData = замаскировать(
      function (...аргументы) {
        const снимок = исходный.apply(this, аргументы);
        if (мелкое(this.canvas)) исказить(снимок.data);
        return снимок;
      },
      исходный,
    );
  }

  // Полотно перед снятием копируем: искажать исходное нельзя — страница с ним
  // продолжает работать, а мы обязаны остаться незаметными и для неё.
  const искажённая_копия = (полотно) => {
    try {
      const копия = document.createElement('canvas');
      копия.width = полотно.width;
      копия.height = полотно.height;
      const ctx = копия.getContext('2d');
      ctx.drawImage(полотно, 0, 0);
      const снимок = ctx.getImageData(0, 0, копия.width, копия.height);
      ctx.putImageData(снимок, 0, 0);
      return копия;
    } catch (e) {
      return null;  // другое происхождение, пустое полотно — отдаём как есть
    }
  };

  if (window.HTMLCanvasElement) {
    const исходный_url = HTMLCanvasElement.prototype.toDataURL;
    HTMLCanvasElement.prototype.toDataURL = замаскировать(
      function (...аргументы) {
        const копия = мелкое(this) ? искажённая_копия(this) : null;
        return исходный_url.apply(копия || this, аргументы);
      },
      исходный_url,
    );

    const исходный_blob = HTMLCanvasElement.prototype.toBlob;
    if (исходный_blob) {
      HTMLCanvasElement.prototype.toBlob = замаскировать(
        function (...аргументы) {
          const копия = мелкое(this) ? искажённая_копия(this) : null;
          return исходный_blob.apply(копия || this, аргументы);
        },
        исходный_blob,
      );
    }
  }

  // ── Шум audio ──────────────────────────────────────────────────────────
  //
  // То же самое, но через звук: отпечаток снимают с `OfflineAudioContext`,
  // считая сумму отсчётов. На одинаковых сборках она совпадает до последнего
  // знака. Сдвигаем отсчёты на величину порядка 1e-7 — на слух и на обработку
  // это не влияет никак, на сумму влияет однозначно.
  const звуковой_сдвиг = 1e-7 * (1 + (семя % 97));
  if (window.AudioBuffer) {
    const исходный = AudioBuffer.prototype.getChannelData;
    AudioBuffer.prototype.getChannelData = замаскировать(
      function (...аргументы) {
        const отсчёты = исходный.apply(this, аргументы);
        for (let i = 0; i < отсчёты.length; i += 337) {
          отсчёты[i] = отсчёты[i] + звуковой_сдвиг;
        }
        return отсчёты;
      },
      исходный,
    );
  }

  // В headless состояние уведомлений «denied», у живого браузера «default».
  if (window.navigator.permissions && Notification) {
    const исходный = window.navigator.permissions.query;
    window.navigator.permissions.query = замаскировать(function (параметры) {
      return параметры && параметры.name === 'notifications'
        ? Promise.resolve({ state: 'default', onchange: null })
        : исходный.call(window.navigator.permissions, параметры);
    }, исходный);
  }
})();
"""


def семя_для(account_id: str) -> int:
    """Число, которым искажаются canvas и audio у этого аккаунта.

    Одно и то же от захода к заходу: прыгающий хеш полотна подозрительнее
    постоянного — у живого браузера он не меняется вовсе.
    """
    digest = hashlib.sha256(f"noise:{account_id}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def antidetect_script(
    мобильный: MobileProfile, десктопный: DesktopProfile, семя: int = 0
) -> str:
    """Скрипт правок под конкретную пару отпечатков этого аккаунта.

    Оба набора кладутся внутрь замыкания, а не в глобальную переменную: лишнее
    свойство на `window` само по себе метка, и искать его проще, чем всё
    остальное, что мы прячем.
    """
    м_вендор, м_рендерер = мобильный.vendor, мобильный.renderer
    д_вендор, д_рендерер = десктопный.webgl
    наборы = {
        "mobile": {
            "cores": мобильный.cores,
            "memory": мобильный.memory,
            "touch": мобильный.touch,
            "vendor": м_вендор,
            "renderer": м_рендерер,
            "seed": семя,
        },
        "desktop": {
            "cores": десктопный.cores,
            "memory": десктопный.memory,
            # У настоящего десктопного Chrome без тач-экрана это ноль, но CDP
            # требует 1..16 при выключенной эмуляции — оставляем единицу, как
            # у ноутбуков с сенсорным экраном, чтобы не расходиться с CDP.
            "touch": 1,
            "vendor": д_вендор,
            "renderer": д_рендерер,
            "seed": семя,
        },
    }
    return _СКРИПТ.replace("__НАБОРЫ__", json.dumps(наборы, ensure_ascii=False))


def mobile_context_options(profile: MobileProfile, locale: str = "ru-RU") -> dict:
    """Параметры контекста для мобильной эмуляции.

    Playwright выставит вьюпорт и touch, а согласованность Client Hints
    доберёт `apply_mobile()` — их контекст сам не трогает.
    """
    return {
        "user_agent": profile.user_agent,
        "viewport": {"width": profile.width, "height": profile.height},
        "device_scale_factor": profile.scale,
        "is_mobile": True,
        "has_touch": True,
        "locale": locale,
    }


def open_session(context: BrowserContext, page: Page) -> CDPSession:
    return context.new_cdp_session(page)


def apply_mobile(
    cdp: CDPSession,
    profile: MobileProfile,
    locale: str = "ru-RU",
    timezone: str = DEFAULT_TIMEZONE,
) -> None:
    """Привести браузер к виду мобильного Chrome целиком."""
    узнать_версию(cdp)
    _apply_timezone(cdp, timezone)
    cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {
            "width": profile.width,
            "height": profile.height,
            "deviceScaleFactor": profile.scale,
            "mobile": True,
            "screenWidth": profile.width,
            "screenHeight": profile.height,
            "screenOrientation": {"type": "portraitPrimary", "angle": 0},
        },
    )
    cdp.send(
        "Emulation.setTouchEmulationEnabled",
        {"enabled": True, "maxTouchPoints": profile.touch},
    )
    cdp.send(
        "Emulation.setUserAgentOverride",
        {
            "userAgent": profile.user_agent,
            "acceptLanguage": f"{locale},{locale.split('-')[0]};q=0.9",
            "platform": profile.platform,
            "userAgentMetadata": {
                "brands": _бренды(),
                "fullVersion": версия(),
                "platform": "Android",
                "platformVersion": profile.android,
                # У Android Chrome оба поля пустые — там нечего сообщать.
                "architecture": "",
                "bitness": "",
                "model": profile.model,
                "mobile": True,
            },
        },
    )


def _apply_timezone(cdp: CDPSession, timezone: str) -> None:
    """Часовой пояс браузера.

    Без него берётся пояс машины, а сервер живёт в UTC: русский аккаунт с
    русским интерфейсом оказывается в нулевом поясе, и все аккаунты сразу
    похожи друг на друга. Старый Chrome команду мог не знать — тогда молча
    остаёмся как были, ронять из-за этого сессию незачем.
    """
    try:
        cdp.send("Emulation.setTimezoneOverride", {"timezoneId": timezone})
    except Exception:  # noqa: BLE001 — необязательная правка отпечатка
        pass


def apply_desktop(
    cdp: CDPSession,
    page: Page,
    profile: DesktopProfile,
    locale: str = "ru-RU",
    timezone: str = DEFAULT_TIMEZONE,
) -> None:
    """Перевести уже открытую сессию в десктопный вид.

    Куки живут в контексте и переключение переживают — перекладывать их
    руками, как приходилось на Selenium, не нужно. Страницу после этого надо
    перезагрузить: разметку Instagram отдаёт по заголовкам запроса.
    """
    узнать_версию(cdp)
    _apply_timezone(cdp, timezone)
    cdp.send("Emulation.clearDeviceMetricsOverride")
    # Плотность пикселей задаётся ещё и на уровне контекста (телефонные 3), а
    # `clearDeviceMetricsOverride` её не сбрасывает. Без этой перестановки
    # десктопный Mac отдавал `devicePixelRatio = 3` — у настоящих Mac бывает
    # 1 или 2, и тройка выдавала переключение из мобильного режима.
    cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {
            "width": profile.width,
            "height": profile.height,
            "deviceScaleFactor": 2 if profile.mac else 1,
            "mobile": False,
            "screenWidth": profile.width,
            "screenHeight": profile.height,
        },
    )
    # maxTouchPoints обязателен и при выключении: CDP требует значение 1..16.
    cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": False, "maxTouchPoints": 1})
    cdp.send(
        "Emulation.setUserAgentOverride",
        {
            "userAgent": profile.user_agent,
            "acceptLanguage": f"{locale},{locale.split('-')[0]};q=0.9",
            "platform": profile.platform,
            "userAgentMetadata": {
                "brands": _бренды(),
                "fullVersion": версия(),
                "platform": profile.hints_platform,
                # «15.0.0» — это Windows 11 и macOS 15. UA в обоих случаях
                # заморожен («Windows NT 10.0», «Mac OS X 10_15_7»), так что
                # противоречия здесь нет: Chrome сам так и отдаёт.
                "platformVersion": "15.0.0",
                "architecture": "x86",
                "bitness": "64",
                "model": "",
                "mobile": False,
            },
        },
    )
    page.set_viewport_size({"width": profile.width, "height": profile.height})
