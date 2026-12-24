"""Локальный макет Instagram для тестов публикации.

Настоящую площадку трогать нельзя, а проверять надо именно то, что делает
`SocialMediaPublisher`: находит ли он элементы по `selectors.yaml`, в каком
порядке идёт по шагам, как разбирает 2FA, отказы и зависший интерфейс.

Поэтому здесь поднимается страничка с той же разметкой, что ждут селекторы:
те же `aria-label`, `role='dialog'`, тексты кнопок. Сценарий (успех, 2FA,
бан, отказ, зависание) переключается полем `scenario`.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SESSION_COOKIE = "sessionid=fake-session; Path=/"

LOGIN_PAGE = """<!doctype html><html lang="en"><body>
<form method="post" action="/accounts/login/">
  <input name="username" aria-label="Phone number, username, or email">
  <input name="password" type="password">
  <button type="submit">Log in</button>
</form>
</body></html>"""

TWO_FACTOR_PAGE = """<!doctype html><html lang="en"><body>
<form method="post" action="/accounts/login/two_factor">
  <input name="verificationCode" autocomplete="one-time-code" inputmode="numeric" maxlength="6"
         aria-label="Security code">
  <button type="submit">Confirm</button>
</form>
</body></html>"""

# Пустой ответ: именно так Instagram сейчас отдаёт /accounts/login/.
BLANK_PAGE = """<!doctype html><html lang="en"><body></body></html>"""

# Предупреждение о сборе данных: разметки интерфейса нет, только текст и
# кнопка закрытия.
WARNING_PAGE = """<!doctype html><html lang="ru"><body>
<p>Мы заподозрили в вашем аккаунте автоматизированные действия</p>
<a href="/terms">Условия использования</a>
<form method="post" action="/accounts/scraping_warning/">
  <button type="button" onclick="this.form.submit()">Закрыть</button>
</form>
</body></html>"""

ERROR_PAGE = """<!doctype html><html lang="en"><body>
<div id="slfErrorAlert">Sorry, your password was incorrect.</div>
</body></html>"""

CHALLENGE_PAGE = """<!doctype html><html lang="en"><body>
<p>Help us confirm it&#39;s you</p>
</body></html>"""

BANNED_PAGE = """<!doctype html><html lang="en"><body>
<p>Your account has been disabled for violating our terms.</p>
</body></html>"""

# Ссылка на свежую публикацию подставляется: рилс лежит по `/reel/`, а
# видео-пост — по `/p/`, и публикатор обязан различать эти случаи.
PROFILE_PAGE = """<!doctype html><html lang="en"><body>
<main><a href="%(post_path)s">Свежая публикация</a></main>
</body></html>"""

EMPTY_PROFILE_PAGE = """<!doctype html><html lang="en"><body><main>Постов пока нет</main></body></html>"""

# Сетка рилсов: единственное место, где площадка показывает просмотры.
REELS_GRID_PAGE = """<!doctype html><html lang="ru"><body>
<main>
  <a href="/history_world/reel/FAKE123/">
    <svg aria-label="Значок числа просмотров"></svg>%(views)s
  </a>
  <a href="/history_world/reel/OLD999/">
    <svg aria-label="Значок числа просмотров"></svg>1 234
  </a>
</main>
</body></html>"""

# Страница профиля: шапка со счётчиком подписчиков и ссылка на публикацию.
ACCOUNT_PAGE = """<!doctype html><html lang="en"><body>
<header><ul>
  <li><span>42</span> posts</li>
  <li><a href="/history_world/followers/"><span title="%(followers_exact)s">%(followers)s</span></a> followers</li>
  <li><span>180</span> following</li>
</ul></header>
<main><a href="/reel/FAKE123/">Свежий рилс</a></main>
</body></html>"""

UNAVAILABLE_PAGE = """<!doctype html><html lang="en"><body>
<p>Sorry, this page is not available.</p>
</body></html>"""

# Страница ролика с метриками.
# Страница ролика: счётчики лежат тремя `span[role=button]` подряд в секции
# с кнопками действий — так их рисует площадка (проверено 02.09.2026).
# Отдельных aria-меток у чисел нет, секция опознаётся по иконке лайка.
# Полоса действий под роликом. Как на бою: число идёт сразу за своей
# иконкой, а нулевой счётчик площадка не рисует вовсе — поэтому пустое
# значение выбрасывает число из разметки.
ДЕЙСТВИЯ = (("likes", "Нравится"), ("comments", "Комментировать"),
            ("shares", "Сделать репост"))

# Внешняя секция обёртывает всю страницу: на бою полоса действий вложена
# в неё, и поиск «первой секции с иконкой лайка» промахивался мимо.
КАРКАС = """<!doctype html><html lang="ru"><body>
<section><div>
  <section>
  %s
  </section>
</div></section>
</body></html>"""


def post_page(stats: dict, liked: bool = False, meta_counts: str = "") -> str:
    """Страница ролика с полосой действий.

    `liked=True` — ролик уже отмечен: у иконки другая подпись, и по
    прежней метке полосу было не найти.
    """
    куски = []
    for ключ, метка in ДЕЙСТВИЯ:
        if ключ == "likes" and liked:
            метка = "Не нравится"
        куски.append(f'<div role="button"><svg aria-label="{метка}"></svg></div>')
        значение = str(stats.get(ключ, "")).strip()
        if значение:
            куски.append(f'<span role="button">{значение}</span>')
    page = КАРКАС % ((chr(10) + "  ").join(куски))
    if meta_counts:
        from html import escape
        page = page.replace("<body>", f'<head><meta name="description" content="{escape(meta_counts, quote=True)}"></head><body>')
    return page


# Домашняя страница ведёт себя как настоящая: «+» открывает меню, «Post» —
# модальный диалог, дальше файл → Далее → подпись → публикация.
HOME_PAGE = """<!doctype html><html lang="en"><body>
<nav><a href="/explore/">Explore</a></nav>
<button aria-label="New post" onclick="showMenu()">+</button>
<div id="menu" style="display:none"><a href="#" onclick="openDialog();return false"><span>Post</span></a></div>
<div id="stage"></div>
<script>
const SCENARIO = "%(scenario)s";
const DELAY = %(delay)d;
// Карусель типов есть не в каждой сборке интерфейса: сценарий `no_reel`
// проверяет, что публикатор в этом случае не встаёт.
const HAS_REEL = SCENARIO !== 'no_reel';

function record(payload) {
  return fetch('/_record', {method: 'POST', body: JSON.stringify(payload)});
}
function showMenu() { document.getElementById('menu').style.display = 'block'; }

// Диалог открывается с каруселью типов контента, как на площадке:
// пункт бокового меню только открывает окно, а «Post / Story / Reel / Live»
// выбирается уже внутри него.
function openDialog() {
  document.getElementById('stage').innerHTML = `
    <div role="dialog">
      <div id="types">
        <div role="button" onclick="pickType('Post')"><span>Post</span></div>
        <div role="button" onclick="pickType('Story')"><span>Story</span></div>
        <div role="button" id="type-reel" onclick="pickType('Reel')"><span>Reel</span></div>
        <div role="button" onclick="pickType('Live')"><span>Live</span></div>
      </div>
      <div id="picker"></div>
    </div>`;
  // Карусель типов есть не в каждой сборке интерфейса — сценарий `no_reel`
  // убирает из неё Reel, оставляя только обычную публикацию.
  if (!HAS_REEL) document.getElementById('type-reel').remove();
}

function pickType(kind) {
  record({event: 'content_type', kind: kind});
  document.getElementById('types').remove();
  document.getElementById('picker').innerHTML = `
    <input type="file" id="file" onchange="onFile()">
    <div id="steps"></div>`;
}

function onFile() {
  const name = document.getElementById('file').files[0].name;
  record({event: 'file', name: name});
  setTimeout(() => {
    // Так площадка отвечает, когда браузер не смог прочитать видео:
    // отказ приходит сразу, кнопки «Далее» не будет вовсе.
    document.getElementById('steps').innerHTML = SCENARIO === 'unreadable'
      ? '<p>Не удалось загрузить видео</p>' +
        '<p>Браузер не смог считать этот видеофайл.</p>' +
        '<button>Выбрать другие файлы</button>'
      : CROP_SCREEN;
    if (SCENARIO === 'reels_notice') showNotice();
  }, DELAY);
}

// Обработанный файл открывается сразу на экране кадрирования — так же, как
// на площадке: кнопка «Далее», которая появляется после обработки, принадлежит
// уже ему. Соотношение по умолчанию 1:1, список вариантов спрятан за иконкой.
var aspect = '1:1';

// Разметка снята с живого Instagram 09.09.2026 (аккаунт narezushki).
// Раньше здесь стоял английский `aria-label="Select crop"` прямо на <svg> с
// role=button — и это была выдумка: на площадке метка висит на вложенной
// иконке ВНУТРИ div[role=button], а подписи русские. Из-за расхождения макет
// подтверждал работу селекторов, которые на живой странице не совпадали
// никогда, и девять постов ушли квадратом.
// Сценарий `no_crop_panel` убирает кнопку совсем — так выглядит смена
// разметки на площадке. Публикатор обязан на этом остановиться, а не выпустить
// квадрат.
const CROP_BUTTON = SCENARIO === 'no_crop_panel' ? '' : `
  <div role="button" onclick="openAspect()">
    <svg aria-label="Выбрать размер и обрезать"></svg>
  </div>`;

const CROP_SCREEN = CROP_BUTTON + `
  <div id="aspect"></div>
  <button onclick="toFilters()">Next</button>`;

// Следом экран фильтров — его публикатор просто пролистывает.
function toFilters() {
  document.getElementById('steps').innerHTML =
    '<button onclick="toCaption()">Next</button>';
}

function openAspect() {
  record({event: 'aspect_panel'});
  // Порядок и подписи как на живой площадке: Оригинал, 1:1, 9:16, 16:9.
  document.getElementById('aspect').innerHTML = `
    <div role="button" onclick="pickAspect('Оригинал')"><span>Оригинал</span></div>
    <div role="button" onclick="pickAspect('1:1')"><span>1:1</span></div>
    <div role="button" onclick="pickAspect('9:16')"><span>9:16</span></div>
    <div role="button" onclick="pickAspect('16:9')"><span>16:9</span></div>`;
  // Живая площадка показывает уведомление про Reels не в один миг с экраном
  // кадрирования, а спустя несколько секунд. Ждать эти секунды в прогоне
  // незачем: тот же порядок событий даёт всплытие по первому обращению к
  // панели — публикатор уже прошёл проверку на модалку, а она только теперь
  // встала поверх.
  if (SCENARIO === 'reels_notice_late' && !noticeShown) showNotice();
}

// Модалка «ваше видео опубликуется как Reels». Перекрывает экран целиком:
// пока она висит, под ней ничего не нажать — в этом вся её роль в прогоне.
//
// Подпись кнопки набрана кириллицей (ОК), как в русском интерфейсе
// площадки. Латинское 'OK' выглядит в отчёте точно так же, но не совпадает с
// ним ни одним символом, и 14.09.2026 публикация встала именно на этом.
var noticeShown = false;

function showNotice() {
  noticeShown = true;
  record({event: 'notice_shown'});
  const узел = document.createElement('div');
  узел.id = 'notice';
  узел.setAttribute(
    'style',
    'position:fixed;left:0;top:0;right:0;bottom:0;z-index:99;background:#fff'
  );
  // Подпись разрезана на два узла без пробела между ними — как на живой
  // площадке. Для глаза и для `innerText` это «Подробнее о видео Reels», а
  // для XPath строковое значение склеивается в «Подробнее о видеоReels», и
  // поиск по фразе не совпадает никогда. Ровно на этом 15.09.2026 три круга
  // кадрирования подряд уходили в пустоту.
  узел.innerHTML =
    '<p><span>Подробнее о видео</span><span>Reels</span></p>' +
    '<div role="button" onclick="closeNotice()"><span>ОК</span></div>';
  document.querySelector('[role=dialog]').appendChild(узел);
}

function closeNotice() {
  record({event: 'notice_closed'});
  document.getElementById('notice').remove();
}

function pickAspect(value) {
  aspect = value;
  record({event: 'aspect', value: value});
  document.getElementById('aspect').innerHTML = '';
}

function toCaption() {
  document.getElementById('steps').innerHTML = `
    <div contenteditable="true" role="textbox" aria-label="Write a caption"></div>
    <div role="button" onclick="share()">Share</div>`;
}

function share() {
  const caption = document.querySelector('[role=textbox]').innerText;
  record({event: 'share', caption: caption, aspect: aspect});
  if (SCENARIO === 'hang' || SCENARIO === 'hang_no_post') return;
  setTimeout(() => {
    document.getElementById('stage').innerHTML = SCENARIO === 'reject'
      ? '<div role="dialog"><p>Something went wrong</p></div>'
      : '<p>Your reel has been shared</p>';
  }, DELAY);
}
</script>
</body></html>"""


class FakeInstagram:
    """Поднимает макет на свободном порту. Состояние доступно тестам полями."""

    def __init__(self, scenario: str = "ok", totp_secret: str | None = None) -> None:
        self.scenario = scenario
        self.totp_secret = totp_secret
        self.events: list[dict] = []
        # Куда легла публикация. `/p/` — видео-пост, а не рилс.
        self.post_path = "/reel/FAKE123/"
        self.login_attempts: list[dict] = []
        # User-Agent каждого запроса: по нему тесты проверяют, что вход идёт
        # в мобильной эмуляции, а публикация — уже в десктопной.
        self.agents: list[tuple[str, str]] = []
        # Нажали ли «Понятно» на предупреждении о сборе данных.
        self.warning_dismissed = False
        # Сетка рилсов со счётчиками: включается тестами про метрики.
        self.serve_reels_grid = False
        self.reel_views = "29"
        # Что показывать на профиле и странице ролика — тесты это меняют.
        self.followers = "12.3K"
        self.followers_exact = "12345"
        self.post_stats = {"likes": "512", "comments": "37", "shares": "18"}
        self.post_meta_counts = ""
        # Ролик уже отмечен «нравится»: иконка меняет подпись.
        self.post_liked = False
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ── Управление ─────────────────────────────────────────────────────────

    def start(self) -> str:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    @property
    def shared_caption(self) -> str | None:
        for event in reversed(self.events):
            if event.get("event") == "share":
                return event.get("caption")
        return None

    @property
    def content_type(self) -> str | None:
        """Что выбрано в карусели «Post / Story / Reel / Live»."""
        for event in reversed(self.events):
            if event.get("event") == "content_type":
                return event.get("kind")
        return None

    @property
    def shared_aspect(self) -> str | None:
        """Соотношение сторон на момент публикации. По умолчанию 1:1."""
        for event in reversed(self.events):
            if event.get("event") == "share":
                return event.get("aspect")
        return None

    @property
    def aspect_panel_opened(self) -> bool:
        return any(event.get("event") == "aspect_panel" for event in self.events)

    @property
    def notice_shown(self) -> bool:
        return any(event.get("event") == "notice_shown" for event in self.events)

    @property
    def notice_closed(self) -> bool:
        return any(event.get("event") == "notice_closed" for event in self.events)

    @property
    def aspect_attempts(self) -> int:
        """Сколько раз публикатор раскрывал панель соотношений.

        По этому числу видно, что отказ не с первой попытки: при всплывшей
        модалке первый заход обязан провалиться, а второй — пройти.
        """
        return sum(1 for event in self.events if event.get("event") == "aspect_panel")

    @property
    def uploaded_file(self) -> str | None:
        for event in reversed(self.events):
            if event.get("event") == "file":
                return event.get("name")
        return None

    # ── Обработчик ─────────────────────────────────────────────────────────

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:  # тишина в выводе тестов
                pass

            def _send(self, body: str, status: int = 200, cookie: str | None = None) -> None:
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                if cookie:
                    self.send_header("Set-Cookie", cookie)
                self.end_headers()
                self.wfile.write(data)

            def _logged_in(self) -> bool:
                return "fake-session" in (self.headers.get("Cookie") or "")

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                fake.agents.append((path, self.headers.get("User-Agent") or ""))

                if path.endswith("/reels/"):
                    if fake.scenario in ("hang_no_post", "success_no_post"):
                        self._send(EMPTY_PROFILE_PAGE)
                        return
                    # Сетку отдаём, только когда её просят ради метрик: шаг
                    # восстановления после зависшего интерфейса ищет здесь
                    # ссылку на свежий ролик.
                    if fake.serve_reels_grid:
                        self._send(REELS_GRID_PAGE % {"views": fake.reel_views})
                        return
                    if fake.shared_caption is None and fake.scenario != "success_old_post":
                        self._send(EMPTY_PROFILE_PAGE)
                        return
                    self._send(PROFILE_PAGE % {"post_path": fake.post_path})
                    return
                if path.startswith("/reel/"):
                    self._send(post_page(fake.post_stats, fake.post_liked, fake.post_meta_counts))
                    return
                if path.startswith("/accounts/scraping_warning"):
                    self._send(WARNING_PAGE)
                    return
                if path.startswith("/accounts/login"):
                    # Сценарий с боя: выделенный адрес входа приходит пустым,
                    # форма остаётся только на главной.
                    blank = fake.scenario == "login_page_blank"
                    self._send(BLANK_PAGE if blank else LOGIN_PAGE)
                    return
                # Профиль аккаунта: /<login>/
                if path.count("/") == 2 and path.endswith("/") and len(path) > 2:
                    if fake.scenario == "profile_unavailable":
                        self._send(UNAVAILABLE_PAGE)
                        return
                    self._send(
                        ACCOUNT_PAGE
                        % {
                            "followers": fake.followers,
                            "followers_exact": fake.followers_exact,
                        }
                    )
                    return
                if path in ("/", "/explore/"):
                    # Площадка уводит на предупреждение о сборе данных: там
                    # нет ни ленты, ни кнопок — только текст.
                    if fake.scenario == "scraping_warning" and self._logged_in():
                        self.send_response(302)
                        self.send_header("Location", "/accounts/scraping_warning/")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if not self._logged_in():
                        # Обратный случай: формы на главной нет, нужен переход
                        # на выделенный адрес.
                        blank = fake.scenario == "home_page_blank"
                        self._send(BLANK_PAGE if blank else LOGIN_PAGE)
                        return
                    delay = 200 if fake.scenario != "slow_processing" else 1500
                    self._send(HOME_PAGE % {"scenario": fake.scenario, "delay": delay})
                    return
                self._send("<html><body>not found</body></html>", status=404)

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else ""

                if path == "/_record":
                    fake.events.append(json.loads(raw or "{}"))
                    self._send("ok")
                    return

                if path.startswith("/accounts/scraping_warning"):
                    fake.scenario = "ok"
                    fake.warning_dismissed = True
                    self.send_response(302)
                    self.send_header("Location", "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                if path == "/accounts/login/":
                    form = {k: v[0] for k, v in parse_qs(raw).items()}
                    form["_agent"] = self.headers.get("User-Agent") or ""
                    fake.login_attempts.append(form)
                    pages = {
                        "badcreds": ERROR_PAGE,
                        "challenge": CHALLENGE_PAGE,
                        "banned": BANNED_PAGE,
                    }
                    if fake.scenario in pages:
                        self._send(pages[fake.scenario])
                        return
                    if fake.scenario in ("twofactor", "twofactor_missing"):
                        self._send(TWO_FACTOR_PAGE)
                        return
                    self._send(
                        HOME_PAGE % {"scenario": fake.scenario, "delay": 200},
                        cookie=SESSION_COOKIE,
                    )
                    return

                if path == "/accounts/login/two_factor":
                    form = {k: v[0] for k, v in parse_qs(raw).items()}
                    code = form.get("verificationCode", "")
                    fake.login_attempts.append({"code": code})
                    import pyotp

                    valid = bool(
                        fake.totp_secret and pyotp.TOTP(fake.totp_secret).verify(code, valid_window=1)
                    )
                    if not valid:
                        self._send(ERROR_PAGE)
                        return
                    self._send(
                        HOME_PAGE % {"scenario": fake.scenario, "delay": 200},
                        cookie=SESSION_COOKIE,
                    )
                    return

                self._send("<html><body>not found</body></html>", status=404)

        return Handler
