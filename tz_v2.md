# Техническое задание v2: Платформа автопостинга видео (с учётом наработок)

> **Статус:** переработка `tz_improved.md` под реальные наработки существующего
> проекta (Instagram-бот dark-history) + упрощение до MVP-контура.
> **Что изменилось относительно v1:** зафиксирован реюз готовых модулей,
> упрощён стек для старта (без Celery/MinIO/антидетекта на MVP), выбрана
> одна площадка (Instagram) первой, отложены дорогие фичи в v2.

> **Назначение:** веб-сервис для загрузки видео, авто-монтажа по шаблону,
> публикации в Instagram Reels (TikTok — Фаза 2) по расписанию и мониторинга
> аккаунтов.
> **Целевой пользователь:** SMM-менеджер / владелец сети аккаунтов, работает
> через браузер, без технических навыков.

---

## Раздел 0. Наработки для переиспользования

Источник: существующий проект `D:\insta_auto_men` (Instagram-бот). Ниже —
что берём, откуда, и степень готовности. Код копируется в новый репозиторий
(`D:\casino`) и адаптируется, НЕ импортируется как зависимость.

### 0.1. Берём почти как есть 🟢

| Потребность ТЗ | Файл-источник | Что реюзаем | Готовность | Правки |
|---|---|---|---|---|
| Шифрование паролей аккаунтов (7.1) | `tg_bot/crypto_helper.py` (101 стр.) | Fernet-обёртка `encrypt/decrypt`, кэш по ключу, CLI-генерация `python -m crypto_helper` | 95% | env `CREDENTIALS_KEY` → `FERNET_KEY` |
| TTS-озвучка (2.2) | `tg_bot/services/tts_client.py` (347 стр.) | `synthesize_speech()`, `get_audio_duration()`, `YandexTTSClient`, pitch-shift `_apply_pitch`, авто-откат провайдеров | 80% | добавить ElevenLabs-провайдер рядом с Yandex/edge |
| Субтитры (2.2) | `tg_bot/services/subtitle_generator.py` (250 стр.) | faster-whisper → SRT → burn через ffmpeg, fallback на равномерное распределение | 85% | почти без правок |
| Монтаж/ресайз/склейка (2.1) | `tg_bot/services/video_composer.py` (362 стр.) + `multi_scene_composer.py` (426 стр.) | `_ig_video_args`/`_ig_audio_args` (нормализация 1080×1920 9:16 30fps), `_xfade_concat`, `_demuxer_concat` (fallback), `validate_video_for_instagram()`, `fix_video_for_instagram()` | 70% | добавить нарезку фрагментов по `structure_json`, текст-оверлеи, микрошум |
| Микрошум-уникализация (2.1 п.7) | тот же ffmpeg-пайплайн | добавить фильтр `noise=alls=…:allf=t` | 90% | одна строка в фильтр-цепочку |

### 0.2. Берём логику, переписываем код 🟡

| Потребность ТЗ | Файл-источник | Что реюзаем (идею, не код) | Почему не как есть |
|---|---|---|---|
| Login + 2FA + cookies (3.1) | `tg_bot/instagram_bridge.py` (`ensure_logged_in_as`, `_check_session_alive`, `init_uploader`, `publish_post`) + `pyotp` | сценарий: persist cookies по аккаунту, 2FA→пауза+уведомление, проверка живости сессии, timeout-recovery через проверку появления рила | наш код на **Selenium**, ТЗ хочет **Playwright** |
| Публикация Reels (3.1) | `instagram_bridge.publish_post`, `instagram_uploader` | caption fallback-цепочка (pyperclip→send_keys→JS), рандомные задержки, посимвольный ввод | Selenium → Playwright |
| Прокси per-account (3.2) | proxy-bridge (HTTP→SOCKS5 туннель, `CHROME_PROXY_URL`) | привязка прокси к сессии браузера, единый exit-IP | Playwright умеет прокси нативно — bridge не нужен |
| Планировщик (4.1) | `tg_bot/scheduler.py` (1756 стр.) | паттерны APScheduler-джоб (периодические задачи каждые N часов, per-client расписание) | берём как основу планировщика MVP (см. упрощение) |
| Telegram-уведомления (4.3) | `tg_bot/bot.py`, python-telegram-bot | обёртка отправки в чат по chat_id, форматирование событий | привязать к `users.telegram_chat_id` вместо hardcoded |

### 0.3. НЕ переносим (специфика dark-history генерации)

Higgsfield (Soul+Kling), `story_planner`, `scriptwriter`, критики
(`critics/`, Gemini/Haiku), `account_dna`, `google_trends_client`,
`parser_client`, `media_finder`, `figure_source`. В новом продукте видео
**загружает пользователь**, а не генерирует AI.

### 0.4. Пишем с нуля (в текущем проекте отсутствует)

PostgreSQL+SQLAlchemy (сейчас SQLite+sqlite3), FastAPI REST+JWT (API нет),
React-фронтенд (нет), MinIO (нет, локальная ФС), Playwright (сейчас
Selenium), TikTok (нет), shadow-ban детект, ротация по group_tag, шаблоны
монтажа со `structure_json`, A/B по шаблонам.

**Оценка реюза:** инфраструктура (крипта, TTS, ffmpeg-композер/валидатор,
субтитры, login/2FA-логика, паттерны джоб, TG-обвязка) экономит ~3-4 недели.
Ядро (API + фронт + монтаж-по-шаблону + Playwright-постинг) — новое.

---

## Стек

| Слой | MVP (Фаза 1) | Scale (v2, когда упрёмся) |
|---|---|---|
| БД | PostgreSQL 16 + SQLAlchemy ORM | +read-replica |
| Очереди/задачи | **APScheduler + asyncio** (реюз паттернов) | Redis + Celery (3 очереди) |
| API | FastAPI + JWT (httpOnly cookie) | — |
| Фронт | React + Vite + Tailwind, тёмная тема | остальные страницы |
| Хранилище | локальные тома за интерфейсом `Storage` | MinIO/S3 (подмена интерфейса) |
| Видео | ffmpeg-python (реюз композера) | — |
| TTS | ElevenLabs + Yandex + edge (реюз обёртки) | — |
| Браузер-постинг | Playwright + persistent context + прокси | +антидетект Dolphin/Multilogin |
| Площадки | **Instagram** | +TikTok |
| Деплой | Docker Compose (5 сервисов) | +worker/redis/minio контейнеры |

---

## ФАЗА 1. Бэкенд

### 1.1. База данных (PostgreSQL 16 + SQLAlchemy ORM)

Шесть таблиц. PK-стратегия: **UUID** для внешне-адресуемых сущностей
(`users`, `accounts`), **BIGSERIAL** для внутренних логов/сущностей
(`logs`, `posts`, `videos`) — проще и быстрее по индексам.

**users**

| Поле | Тип | Описание |
|---|---|---|
| id | UUID, PK | |
| email | VARCHAR, unique | |
| password_hash | VARCHAR | bcrypt |
| telegram_chat_id | BIGINT, nullable | для уведомлений |
| created_at | TIMESTAMP | |

**accounts**

| Поле | Тип | Описание |
|---|---|---|
| id | UUID, PK | |
| user_id | UUID, FK → users | |
| platform | ENUM('instagram') | на MVP только IG; ENUM расширяется в Фазе 2 |
| login | VARCHAR | |
| password_encrypted | TEXT | Fernet (реюз `crypto_helper`) |
| totp_secret_encrypted | TEXT, nullable | 2FA-секрет, Fernet (наш проект уже так хранит) |
| proxy | VARCHAR, nullable | `protocol://user:pass@host:port` |
| session_data | JSONB, nullable | cookies/persist-context (вместо antidetect_profile_id на MVP) |
| status | ENUM('active','paused','banned','shadow_banned','warming_up') | |
| group_tag | VARCHAR, nullable | ротация внутри группы |
| last_check | TIMESTAMP | |

> Отличие от v1: `antidetect_profile_id` заменён на `session_data` (persist
> context Playwright). Антидетект-профиль вернётся полем в Фазе 2. Добавлен
> `totp_secret_encrypted` — в текущем проекте 2FA уже хранится шифрованным.

**templates**

| Поле | Тип | Описание |
|---|---|---|
| id | UUID, PK | |
| user_id | UUID, FK → users | |
| name | VARCHAR | |
| structure_json | JSONB | структура монтажа (формат ниже) |
| caption_template | TEXT | переменные `{{account_name}}`, `{{game_name}}`, `{{bonus}}` |
| hashtags | TEXT[] | |
| created_at | TIMESTAMP | |

Формат `structure_json` (без изменений от v1):
```json
{
  "fragments": [
    {"source_index": 0, "start_sec": 0, "end_sec": 5},
    {"source_index": 1, "start_sec": 2, "end_sec": 8}
  ],
  "text_overlays": [
    {"text": "Бонус {{bonus}}!", "position": "center", "animation": "slide_left", "start_sec": 1, "duration_sec": 3}
  ],
  "music": {"tag": "energetic", "volume": 0.3},
  "voiceover": {"text": "Получи бонус прямо сейчас!", "voice_id": "ru_male_1"}
}
```

**videos**

| Поле | Тип | Описание |
|---|---|---|
| id | BIGSERIAL, PK | |
| user_id | UUID, FK → users | |
| source_path | VARCHAR | путь в `Storage` |
| processed_path | VARCHAR, nullable | смонтированный файл |
| template_id | UUID, FK → templates, nullable | |
| status | ENUM('uploaded','processing','ready','error') | |
| error_message | TEXT, nullable | |
| created_at | TIMESTAMP | |

**posts**

| Поле | Тип | Описание |
|---|---|---|
| id | BIGSERIAL, PK | |
| account_id | UUID, FK → accounts | |
| video_id | BIGSERIAL, FK → videos | |
| platform | ENUM('instagram') | |
| caption | TEXT | с подставленными переменными |
| post_url | VARCHAR, nullable | |
| scheduled_time | TIMESTAMP | |
| actual_time | TIMESTAMP, nullable | |
| status | ENUM('scheduled','publishing','published','failed','cancelled') | |
| error_message | TEXT, nullable | |
| stats_json | JSONB, nullable | `{"views":0,"likes":0,"comments":0,"shares":0}` |
| ab_test_group | VARCHAR, nullable | поле оставляем, механику — в v2 |

**logs**

| Поле | Тип | Описание |
|---|---|---|
| id | BIGSERIAL, PK | |
| timestamp | TIMESTAMP | |
| level | VARCHAR | DEBUG/INFO/WARNING/ERROR |
| module | VARCHAR | posting, video_processing, health_check |
| account_id | UUID, nullable | |
| message | TEXT | |

> **Упрощение:** на MVP loguru пишет в файл; в таблицу `logs` дублируем
> только WARNING+ (не каждое действие). Полное зеркалирование INFO в БД —
> когда логи понадобятся в UI (v2).

### 1.2. Фоновые задачи (APScheduler + asyncio, БЕЗ Celery на MVP)

> **Упрощение относительно v1:** Celery+Redis+beat+отдельный worker-контейнер
> избыточны для одного пользователя/десятков аккаунтов. Реюзаем обкатанный
> `scheduler.py`-паттерн. Абстрагируем «постановку задачи» за функцией
> `enqueue(task, **params)`, чтобы позже подменить на Celery без переписывания
> вызовов.

Три логических типа задач (в MVP — asyncio-таски + APScheduler):

| Тип | Назначение | Приоритет |
|---|---|---|
| video_processing | монтаж по шаблону | обычный |
| posting | публикация | высокий |
| health_check | проверка банов | низкий |

Требования (сохраняются из v1):
- **Идемпотентность** — повторный запуск не создаёт дублей.
- **Retry**: 3 попытки, экспоненциальная задержка (30с → 2м → 10м).
- Результат пишется в `logs` и обновляет статус (`videos.status`/`posts.status`).

### 1.3. REST API (FastAPI, JWT)

JSON, авторизация `Authorization: Bearer <token>`. Эндпоинты без изменений
от v1, но помечены MVP / v2:

| Группа | Метод | Путь | MVP? |
|---|---|---|---|
| Авторизация | POST | `/auth/register` | ✅ |
| | POST | `/auth/login` | ✅ |
| Аккаунты | GET/POST | `/accounts` | ✅ |
| | PATCH/DELETE | `/accounts/{id}` | ✅ |
| | POST | `/accounts/{id}/warmup` | v2 |
| Шаблоны | GET/POST/PUT/DELETE | `/templates` | ✅ (конструктор — базовый) |
| Видео | POST | `/videos/upload` (multipart, chunked) | ✅ |
| | POST | `/videos/{id}/process` | ✅ |
| | GET | `/videos/{id}/status` | ✅ |
| Публикации | POST | `/posts/schedule` | ✅ |
| | POST | `/posts/schedule/bulk` | ✅ |
| | DELETE | `/posts/{id}` | ✅ |
| | GET | `/posts` (фильтры) | ✅ |
| A/B | POST `/ab-tests`, GET `/ab-tests/{id}/results` | v2 |
| Аналитика | GET | `/analytics/overview` | ✅ (базовая) |
| | GET | `/analytics/accounts/{id}`, `/analytics/posts` | v2 |

> **Упрощение:** `/videos/upload` — сразу **chunked/resumable** (файлы до
> 500 МБ через обычный multipart дают таймауты). Либо ограничить размер на MVP.

Формат ошибок: `{"detail": "...", "code": "ACCOUNT_BANNED"}`.

---

## ФАЗА 2. Монтаж видео

### 2.1. Сервис `compose_video(source_paths, template_id, user_id) → str`

Реюз ffmpeg-пайплайна из `video_composer.py` + `multi_scene_composer.py`.
Шаги (v1 без изменений по сути):
1. Загрузить шаблон, распарсить `structure_json`.
2. Нарезать фрагменты по `start_sec`/`end_sec` *(новый код)*.
3. Склеить в порядке — **реюз** `_xfade_concat` / `_demuxer_concat` (fallback).
4. Текст-оверлеи с анимацией *(новый код, ffmpeg drawtext/overlay)*.
5. Фоновая музыка по тегу (`energetic`/`calm`/`gaming`), громкость из шаблона.
6. Ресайз 1080×1920 9:16 — **реюз** `_ig_video_args`.
7. Микрошум ~0.5% — **реюз** пайплайна + фильтр `noise=`.
8. Сохранить через `Storage`, обновить `videos.processed_path`/`status='ready'`.
Промежуточные файлы удаляются. Валидация результата — **реюз**
`validate_video_for_instagram()` + авто-фикс `fix_video_for_instagram()`.

### 2.2. Озвучка и субтитры

- **Реюз** `tts_client.synthesize_speech()`: ElevenLabs (осн.) → Yandex →
  edge (авто-откат уже реализован). Возвращает путь к аудио.
- Наложение — ffmpeg (у нас так; **не pydub** — лишняя зависимость, ffmpeg уже в стеке).
- Субтитры — **реюз** `subtitle_generator.py` (faster-whisper → SRT → burn).

> **Упрощение относительно v1:** v1 требовал pydub; у нас всё наложение на
> ffmpeg — оставляем ffmpeg, pydub не тянем.

### 2.3. Хранилище

> **Упрощение относительно v1:** на MVP — **локальные тома** за интерфейсом
> `Storage` (`save(path)`, `get(id)`, `url(id)`). MinIO подключается в v2
> подменой реализации интерфейса — вызовы не меняются.

Логические «бакеты» (папки на MVP): `raw-videos/`, `processed-videos/`,
`music-library/`, `voiceovers/`. Отдача через FastAPI StaticFiles/nginx.

---

## ФАЗА 3. Постинг

### 3.1. Класс `SocialMediaPublisher` (Playwright)

**Реюз логики** из `instagram_bridge.py` (наш код на Selenium — переносим
сценарий, не строки).

**`login(account_id)`**
- Прокси + persistent context из БД (`accounts.proxy`, `session_data`).
- Playwright, мобильная эмуляция.
- 2FA: секрет из `totp_secret_encrypted` (Fernet) через `pyotp`; если не
  проходит — аккаунт на паузу + уведомление (как в текущем проекте).
- Cookies/context сохраняются в `session_data`.

**`upload_video(video_path, caption, hashtags)`**
- Загрузка через интерфейс IG, подпись с подставленными переменными.
- **Случайные задержки 3–7 сек** между действиями (реюз антидетект-конвенций).
- Instagram Reels: приоритетно **Graph API** (бизнес-аккаунты), fallback —
  эмуляция через браузер.

**`check_status()`** — появилась ли ссылка; обновить `post_url`/`actual_time`.
Реюз timeout-recovery: после таймаута проверить `/<username>/reels/` — если
новый рил появился, считать публикацию успешной.

### 3.2. Антидетект и прокси

> **Упрощение относительно v1:** на MVP — **Playwright persistent context +
> резидентный прокси на аккаунт + рандомизация UA/viewport**. Внешние платные
> Dolphin{anty}/Multilogin — **v2**, когда пойдут баны по фингерпринту.
> `session_data` на MVP хранит context; поле `antidetect_profile_id`
> добавится в Фазе 2.

### 3.3. Обработка ошибок (без изменений от v1)

| Ситуация | Действие |
|---|---|
| HTTP 400/403 при загрузке | ошибка в `posts.error_message`, аккаунт на паузу, уведомить в TG |
| Таймаут | повтор через 5 мин (до 3 попыток) |
| Капча | аккаунт на паузу, уведомить |
| Аккаунт заблокирован | `status='banned'`, ротация на след. аккаунт группы |

### 3.4. Селекторы в `selectors.yaml`

Сохраняем из v1 — CSS/XPath вынесены в файл, при смене вёрстки правится
только он. На MVP — секция `instagram:`; `tiktok:` добавляется в Фазе 2.
(Согласуется с нашей конвенцией «множественные селекторы для устойчивости».)

---

## ФАЗА 4. Мониторинг аккаунтов

### 4.1. Проверка (APScheduler, каждые 6 часов)

Для аккаунтов `active`:
1. Попытка авторизации — не удалась → `banned`.
2. **Пассивный сигнал охвата** *(упрощение)*: если охват свежих постов резко
   ниже среднего по аккаунту И профиль доступен — пометить как подозрение на
   `shadow_banned`.

> **Упрощение относительно v1:** активный shadow-ban детект (публикация
> тестового чёрного видео + поиск хештега `#shadowtest_*` с контрольного
> аккаунта через 15 мин) **убран из MVP** — жжёт контрольные аккаунты, мусорит
> в ленты, ненадёжен (поиск по хештегу нестабилен). Пассивная эвристика
> дешевле и без риска. Активный детект — опция v2.

### 4.2. Ротация (без изменений от v1)
`banned`/`shadow_banned` → найти аккаунты с тем же `group_tag` и статусом
`active` → перенести запланированные посты → если некуда, пауза + уведомление.

### 4.3. Уведомления (Telegram, реюз обвязки)

Через python-telegram-bot в `users.telegram_chat_id`. События: бан/теневой
бан, восстановление, публикация не удалась (3 попытки), прогрев завершён (v2),
A/B готов (v2).

---

## ФАЗА 5. Веб-интерфейс (React + Vite + Tailwind, тёмная тема)

> **Упрощение относительно v1:** MVP-контур — 4 страницы. Остальные — v2.

### MVP-страницы ✅
- **`/login`, `/register`** — email+пароль, редирект на дашборд.
- **`/accounts`** — таблица (платформа, логин, группа, статус-бейдж, посл.
  проверка), кнопки «Добавить»/«Удалить», фильтры. («Прогрев» — v2).
- **`/upload`** — drag-and-drop, прогресс-бары, «Смонтировать» (выбор
  шаблона), статусы обработки, масс-редактирование (подпись+хештеги).
- **`/scheduler`** — календарь (недельный вид), карточки постов, создание
  (видео → аккаунт/группа → время), отмена, массовое планирование.

### Страницы v2
- **`/dashboard`** — счётчики, график Chart.js, лента уведомлений, ближайшие посты.
- **`/templates`** — **drag-and-drop конструктор шаблонов** (самый дорогой
  фронт; на MVP шаблон создаётся простой формой / JSON).
- **`/analytics`** — графики, таблица по постам, результаты A/B.

### 5.2. Авторизация (без изменений)
JWT в **httpOnly cookie** (не localStorage). Все страницы кроме
`/login`/`/register` защищены. Истёк токен → авто-logout.

### 5.3. UX (без изменений)
Подтверждение действий модалкой, ошибки API как toast, сортировка+пагинация
таблиц, адаптив от 360px.

---

## ФАЗА 6. Дополнительные функции (v2)

Целиком за пределами MVP:
- **6.1. A/B-тесты** — два шаблона, N аккаунтов, сбор `stats_json` через 24ч,
  подсветка победителя. (Поле `ab_test_group` в схеме уже есть.)
- **6.2. Масс-редактирование** — базовое (подпись+хештеги) уже в MVP `/upload`;
  расширенное (шаблон ко всем) — v2.
- **6.3. Переменные шаблона** — `{{account_name}}`/`{{game_name}}`/`{{bonus}}`,
  подстановка при публикации, пустая строка если не задано. (Нужно и на MVP
  для caption — базовая подстановка входит в Фазу 3.)
- **6.4. Прогрев аккаунтов** `warm_up(account_id)` — 3 дня по нарастающей
  (просмотры/лайки/подписки/коммент), затем `active` + уведомление. Playwright
  с задержками и persist-context.

---

## ФАЗА 7. Безопасность и деплой

### 7.1. Шифрование (реюз `crypto_helper.py`)
- Пароли аккаунтов + 2FA-секреты — **cryptography.fernet**, ключ `FERNET_KEY`
  только в env. (Наш проект уже так делает — модуль переносится.)
- Пароли пользователей платформы — **bcrypt**.

### 7.2. Docker Compose (MVP — 5 сервисов вместо 7)

| Сервис | Образ | Назначение |
|---|---|---|
| `postgres` | postgres:16 | БД |
| `app` | Dockerfile (Python) | FastAPI + APScheduler (планировщик встроен) |
| `poster` | Dockerfile (Python) | Playwright-воркер публикаций/монтажа |
| `frontend` | nginx | React-статика |
| `backup` | Dockerfile / cron | pg_dump |

> **Упрощение относительно v1:** убраны `redis`, `worker` (Celery), `minio`.
> `scheduler` слит в `app` (APScheduler in-process). Хранилище — named volume,
> монтируется в `app`/`poster`. В v2 при переходе на Celery/MinIO добавляются
> `redis`, `worker`, `minio` — структура compose расширяется, не переписывается.

Данные PostgreSQL и файловое хранилище — named volumes.

### 7.3. Логирование (loguru)
Файл `/var/log/app/`, ротация ежедневно, хранение 30 дней. В таблицу `logs` —
WARNING+ (см. упрощение 1.1).

### 7.4. Переменные окружения (.env)
```env
# Безопасность
SECRET_KEY=              # JWT
FERNET_KEY=             # шифрование паролей/2FA аккаунтов (реюз crypto_helper)

# База данных
DATABASE_URL=postgresql://user:pass@postgres:5432/autoposter

# Хранилище (MVP — локальный путь; v2 — MinIO)
STORAGE_PATH=/data/storage
# MINIO_ENDPOINT=       # v2
# MINIO_ACCESS_KEY=     # v2
# MINIO_SECRET_KEY=     # v2

# Прокси (MVP — Playwright нативно; антидетект — v2)
PROXY_LIST=
# MULTILOGIN_API_KEY=   # v2
# DOLPHIN_API_KEY=      # v2

# TTS (реюз tts_client)
ELEVENLABS_API_KEY=
YANDEX_SPEECHKIT_KEY=   # резерв
# edge-tts — без ключа, финальный fallback

# Уведомления
TELEGRAM_BOT_TOKEN=

# v2
# REDIS_URL=
```

### 7.5. Резервное копирование
Ежедневный `pg_dump` → на MVP в отдельный том/папку `backups/` (в v2 — бакет
MinIO). Хранение 14 дампов. Cron в контейнере `backup`.

---

## Нефункциональные требования (без изменений от v1)

| Параметр | Требование |
|---|---|
| Монтаж 1 видео (60 сек) | < 2 минут |
| Параллельная обработка | ≥ 5 видео (на MVP — asyncio + пул процессов ffmpeg; v2 — воркеры) |
| Отклик API | < 500 мс (кроме загрузки файлов) |
| Аккаунтов на пользователя | до 200 |
| Доступность | 99% uptime |
| Браузеры | Chrome 90+, Firefox 90+, Safari 15+ |

---

## Порядок разработки (MVP → v2)

### MVP (Instagram)
1. **БД + API + auth** (Фаза 1): PostgreSQL+SQLAlchemy, FastAPI, JWT,
   регистрация/вход. Реюз `crypto_helper`. Результат: API тестируется в Postman.
2. **Загрузка + монтаж** (Фаза 2): upload, `compose_video` на реюзе
   ffmpeg-композера + TTS + субтитры + `Storage`-интерфейс. Результат: видео
   грузится и монтируется по шаблону.
3. **Фронт MVP** (Фаза 5, параллельно с 3-4): login/accounts/upload/scheduler.
4. **Постинг IG** (Фаза 3): `SocialMediaPublisher` на Playwright (реюз логики
   login/2FA/cookies/публикации), `selectors.yaml`, обработка ошибок.
5. **Мониторинг** (Фаза 4): проверка авторизации каждые 6ч, пассивный
   shadow-ban сигнал, ротация по group_tag, TG-уведомления (реюз обвязки).
6. **Безопасность+деплой** (Фаза 7): Docker Compose 5 сервисов, loguru, бэкапы.

### v2 (когда MVP работает и есть нагрузка)
7. **TikTok** — вторая секция `selectors.yaml`, эмуляция iPhone 12, ENUM+платформа.
8. **Celery+Redis** — вынести video_processing/posting/health_check в очереди.
9. **MinIO** — подменить `Storage`-интерфейс.
10. **Антидетект** — Dolphin/Multilogin, `antidetect_profile_id`.
11. **A/B-тесты, прогрев, /dashboard, /analytics, конструктор шаблонов.**
12. **Активный shadow-ban детект** (если пассивного недостаточно).
```
