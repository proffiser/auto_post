"""Настройки приложения. Значения читаются из окружения и файла backend/.env
(состав переменных — ТЗ 7.4)."""

from functools import lru_cache
from datetime import UTC, datetime
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    autocreative_resource_control_enabled: bool = Field(False, alias='AUTOCREATIVE_RESOURCE_CONTROL_ENABLED')
    autocreative_resource_profiles_json: str = Field('{}', alias='AUTOCREATIVE_RESOURCE_PROFILES_JSON')
    min_temp_storage_free_gb: float = Field(1.5, ge=0, alias='MIN_TEMP_STORAGE_FREE_GB')
    min_source_storage_free_gb: float = Field(1.5, ge=0, alias='MIN_SOURCE_STORAGE_FREE_GB')
    min_preview_storage_free_gb: float = Field(1.5, ge=0, alias='MIN_PREVIEW_STORAGE_FREE_GB')
    min_render_storage_free_gb: float = Field(2, ge=0, alias='MIN_RENDER_STORAGE_FREE_GB')
    autocreative_query_families: int = Field(2,ge=1,le=4,alias='AUTOCREATIVE_QUERY_FAMILIES')
    autocreative_resource_burst_limit: int = Field(60,ge=1,alias='AUTOCREATIVE_RESOURCE_BURST_LIMIT')
    autocreative_resource_failure_limit: int = Field(5,ge=1,alias='AUTOCREATIVE_RESOURCE_FAILURE_LIMIT')
    autocreative_results_per_family: int = Field(25,ge=1,le=25,alias='AUTOCREATIVE_RESULTS_PER_FAMILY')
    ai_optimization_enabled: bool = Field(True, alias='AI_OPTIMIZATION_ENABLED')
    ai_requests_enabled: bool = Field(False, alias='AI_REQUESTS_ENABLED')
    ai_allow_shared_credentials: bool = Field(False, alias='AI_ALLOW_SHARED_CREDENTIALS')
    ai_environment: str = Field('development', alias='AI_ENVIRONMENT')
    openai_api_key: SecretStr = Field(default=SecretStr(''), alias='OPENAI_API_KEY', repr=False)
    openai_project_id: str = Field('', alias='OPENAI_PROJECT_ID')
    ai_environment_key_fingerprints_json: str = Field('{}', alias='AI_ENVIRONMENT_KEY_FINGERPRINTS_JSON')
    ai_admin_user_ids: str = Field('', alias='AI_ADMIN_USER_IDS')
    ai_daily_budget_usd: float = Field(0, ge=0, le=100000, alias='AI_DAILY_BUDGET_USD')
    ai_daily_request_limit: int = Field(0, ge=0, alias='AI_DAILY_REQUEST_LIMIT')
    ai_source_budget_usd: float = Field(0, ge=0, alias='AI_SOURCE_BUDGET_USD')
    ai_source_request_limit: int = Field(12, ge=0, alias='AI_SOURCE_REQUEST_LIMIT')
    ai_model_routes_json: str = Field('{}', alias='AI_MODEL_ROUTES_JSON')
    ai_mode_profiles_json: str = Field('{}', alias='AI_MODE_PROFILES_JSON')
    ai_circuit_failure_limit: int = Field(5, ge=1, le=100, alias='AI_CIRCUIT_FAILURE_LIMIT')
    ai_circuit_burst_limit: int = Field(60, ge=1, le=10000, alias='AI_CIRCUIT_BURST_LIMIT')
    ai_circuit_window_seconds: int = Field(300, ge=60, le=3600, alias='AI_CIRCUIT_WINDOW_SECONDS')
    ai_request_timeout_seconds: int = Field(60, ge=5, le=180, alias='AI_REQUEST_TIMEOUT_SECONDS')
    ai_prompt_caching_enabled: bool = Field(True, alias='AI_PROMPT_CACHING_ENABLED')
    ai_batch_enabled: bool = Field(False, alias='AI_BATCH_ENABLED')
    video_ai_max_frames: int = Field(10, ge=8, le=12, alias='VIDEO_AI_MAX_FRAMES')
    video_ai_default_detail: str = Field('low', alias='VIDEO_AI_DEFAULT_DETAIL')
    video_ai_escalation_detail: str = Field('high', alias='VIDEO_AI_ESCALATION_DETAIL')
    mail_worker_enabled: bool = Field(True, alias="MAIL_WORKER_ENABLED")
    mail_worker_concurrency: int = Field(3, ge=1, le=10, alias="MAIL_WORKER_CONCURRENCY")
    mail_check_timeout_sec: int = Field(180, ge=20, le=600, alias="MAIL_CHECK_TIMEOUT_SEC")
    mail_otp_timeout_sec: int = Field(120, ge=10, le=600, alias="MAIL_OTP_TIMEOUT_SEC")
    mail_poll_interval_sec: int = Field(5, ge=1, le=30, alias="MAIL_POLL_INTERVAL_SEC")
    mail_job_lease_sec: int = Field(60, ge=30, le=300, alias="MAIL_JOB_LEASE_SEC")
    mail_result_ttl_sec: int = Field(60, ge=10, le=300, alias="MAIL_RESULT_TTL_SEC")
    tiktok_auth_concurrency: int = Field(3, ge=1, le=10, alias="TIKTOK_AUTH_CONCURRENCY")
    tiktok_incident_window_sec: int = Field(600, ge=60, le=3600, alias="TIKTOK_INCIDENT_WINDOW_SEC")
    tiktok_incident_pause_sec: int = Field(900, ge=60, le=7200, alias="TIKTOK_INCIDENT_PAUSE_SEC")
    tiktok_incident_min_accounts: int = Field(3, ge=3, le=100, alias="TIKTOK_INCIDENT_MIN_ACCOUNTS")
    tiktok_mail_timeout_sec: int = Field(25, ge=5, le=60, alias="TIKTOK_MAIL_TIMEOUT_SEC")
    tiktok_otp_timeout_sec: int = Field(120, ge=10, le=600, alias="TIKTOK_OTP_TIMEOUT_SEC")
    tiktok_otp_poll_interval_sec: int = Field(5, ge=1, le=30, alias="TIKTOK_OTP_POLL_INTERVAL_SEC")
    tiktok_evidence_ttl_hours: int = Field(72, ge=1, le=168, alias="TIKTOK_EVIDENCE_TTL_HOURS")
    instagram_auth_concurrency: int = Field(3,ge=1,le=10,alias="INSTAGRAM_AUTH_CONCURRENCY")
    max_auth_per_device: int = Field(1,ge=1,le=1,alias="MAX_AUTH_PER_DEVICE")
    instagram_proxy_check_ttl_sec: int = Field(300,ge=30,le=3600,alias="INSTAGRAM_PROXY_CHECK_TTL_SEC")
    instagram_device_health_ttl_sec: int = Field(900,ge=30,le=3600,alias="INSTAGRAM_DEVICE_HEALTH_TTL_SEC")
    instagram_proxy_max_latency_ms: int = Field(8000,ge=100,alias="INSTAGRAM_PROXY_MAX_LATENCY_MS")
    instagram_environment_warning_blocks: bool = Field(False,alias="INSTAGRAM_ENVIRONMENT_WARNING_BLOCKS")
    instagram_gps_tolerance_km: float = Field(80,ge=1,le=500,alias="INSTAGRAM_GPS_TOLERANCE_KM")
    instagram_ntp_servers: str = Field("time.cloudflare.com,time.google.com",alias="INSTAGRAM_NTP_SERVERS")
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Безопасность ---
    secret_key: str = Field("dev-secret-change-me", alias="SECRET_KEY")
    fernet_key: str = Field("", alias="FERNET_KEY")
    access_token_ttl_min: int = Field(60 * 24 * 7, alias="ACCESS_TOKEN_TTL_MIN")
    cookie_name: str = Field("autopost_session", alias="COOKIE_NAME")
    cookie_secure: bool = Field(False, alias="COOKIE_SECURE")

    # --- База ---
    database_url: str = Field(
        "postgresql://autoposter:autoposter@localhost:5432/autoposter",
        alias="DATABASE_URL",
    )

    # --- Хранилище ---
    storage_path: Path = Field(BACKEND_DIR / "storage", alias="STORAGE_PATH")
    max_upload_mb: int = Field(500, alias="MAX_UPLOAD_MB")
    # Держим готовый файл сутки после подтверждённого выхода последнего поста.
    video_delete_after_publish_hours: int = Field(24, ge=0, alias="VIDEO_DELETE_AFTER_PUBLISH_HOURS")
    integration_uploads_per_day: int = Field(100, ge=1, alias="INTEGRATION_UPLOADS_PER_DAY")
    integration_upload_mb_per_day: int = Field(5000, ge=1, alias="INTEGRATION_UPLOAD_MB_PER_DAY")
    max_import_mb: int = Field(5000, ge=1, alias="MAX_IMPORT_MB")
    import_concurrency: int = Field(2, ge=1, le=16, alias="IMPORT_CONCURRENCY")
    import_connect_timeout_sec: int = Field(10, ge=1, alias="IMPORT_CONNECT_TIMEOUT_SEC")
    import_read_timeout_sec: int = Field(30, ge=1, alias="IMPORT_READ_TIMEOUT_SEC")
    import_max_duration_sec: int = Field(7200, ge=1, alias="IMPORT_MAX_DURATION_SEC")
    import_max_redirects: int = Field(5, ge=0, le=10, alias="IMPORT_MAX_REDIRECTS")
    # Картинки-оверлеи (логотип, баннер). Потолок отдельный и много ниже
    # видео: логотип на 1080-пиксельный кадр весит килобайты, а десятки
    # мегабайт означают, что грузят не то — фотографию из камеры вместо лого.
    max_asset_mb: int = Field(20, alias="MAX_ASSET_MB")

    # --- Прокси и внешние сервисы (используются с Фазы 2-3) ---
    proxy_list: str = Field("", alias="PROXY_LIST")
    elevenlabs_api_key: str = Field("", alias="ELEVENLABS_API_KEY")
    yandex_speechkit_key: str = Field("", alias="YANDEX_SPEECHKIT_KEY")
    telegram_bot_token: str = Field("", alias="TELEGRAM_BOT_TOKEN")

    # Модель распознавания речи для субтитров. small — тот же выбор, что был
    # сделан в insta_auto_men: base на русском склеивает слова («Получи сто» →
    # «Получисто»), а субтитры уходят в опубликованный ролик. Скачивается при
    # первом монтаже (~500 МБ), распознавание ~7с на 4-секундную реплику.
    whisper_model: str = Field("small", alias="WHISPER_MODEL")
    creative_text_api_key: str = Field("", alias="CREATIVE_TEXT_API_KEY")
    creative_text_model: str = Field("gpt-4.1-mini", alias="CREATIVE_TEXT_MODEL")
    creative_audio_model: str = Field("gpt-audio-1.5", alias="CREATIVE_AUDIO_MODEL")
    creative_text_timeout_sec: int = Field(25, ge=3, le=120, alias="CREATIVE_TEXT_TIMEOUT_SEC")
    creative_text_calls_per_project: int = Field(20, ge=1, le=200, alias="CREATIVE_TEXT_CALLS_PER_PROJECT")
    creative_scene_max_scenes: int = Field(64, ge=12, le=120, alias="CREATIVE_SCENE_MAX_SCENES")
    creative_scene_batch_size: int = Field(8, ge=2, le=12, alias="CREATIVE_SCENE_BATCH_SIZE")
    creative_scene_timeout_sec: int = Field(90, ge=10, le=180, alias="CREATIVE_SCENE_TIMEOUT_SEC")
    creative_mining_enabled: bool = Field(False, alias="CREATIVE_MINING_ENABLED")
    auto_creatives_auto_enabled: bool = Field(False, alias='AUTO_CREATIVES_AUTO_ENABLED')
    auto_creatives_v2_enabled: bool = Field(False, alias='AUTO_CREATIVES_V2_ENABLED')
    auto_creatives_v2_publishing_enabled: bool = Field(False, alias='AUTO_CREATIVES_V2_PUBLISHING_ENABLED')
    auto_creatives_v2_auto_enabled: bool = Field(False, alias='AUTO_CREATIVES_V2_AUTO_ENABLED')
    auto_creatives_diagnostic_user_ids: str = Field('', alias='AUTO_CREATIVES_DIAGNOSTIC_USER_IDS')
    creative_video_max_frames: int = Field(600,ge=30,le=2000,alias='CREATIVE_VIDEO_MAX_FRAMES')
    creative_quarantine_ttl_hours: int = Field(24,ge=1,le=168,alias='CREATIVE_QUARANTINE_TTL_HOURS')
    youtube_api_key: str = Field("", alias="YOUTUBE_API_KEY")
    youtube_source_proxy_url: SecretStr = Field(default=SecretStr(""), alias="YOUTUBE_SOURCE_PROXY_URL", repr=False)
    youtube_source_sessions_path: str = Field("", alias="YOUTUBE_SOURCE_SESSIONS_PATH")
    mining_scan_interval_seconds: int = Field(7200, ge=300, alias="MINING_SCAN_INTERVAL")
    # Optional application cap; 0 disables it. Provider quotas remain enforced.
    mining_max_searches_per_day: int = Field(0, ge=0, alias="MINING_MAX_SEARCHES_PER_DAY")
    mining_search_results_per_query: int = Field(25, ge=1, le=50, alias="MINING_SEARCH_RESULTS_PER_QUERY")
    mining_emerging_min_views: int = Field(20000, ge=1, alias="MINING_EMERGING_MIN_VIEWS")
    mining_trend_weights: dict[str, float] = Field(
        default_factory=lambda: {"freshness": 20, "velocity": 30, "acceleration": 15,
                                 "engagement": 20, "views": 10, "channel": 5},
        alias="MINING_TREND_WEIGHTS")
    # Zero disables Nerra's request cap; audit events are still recorded.
    mining_ai_analysis_limit_daily: int = Field(100, ge=0, alias="AI_ANALYSIS_LIMIT_DAILY")
    mining_ai_analysis_limit_temporary: int | None = Field(None, ge=0, alias="AI_ANALYSIS_LIMIT_TEMPORARY")
    mining_ai_analysis_limit_temporary_until: datetime | None = Field(None, alias="AI_ANALYSIS_LIMIT_TEMPORARY_UNTIL")

    def effective_mining_ai_limit(self, at: datetime | None = None) -> int:
        until=self.mining_ai_analysis_limit_temporary_until
        if until and self.mining_ai_analysis_limit_temporary is not None:
            deadline=until.replace(tzinfo=UTC) if until.tzinfo is None else until
            if (at or datetime.now(UTC)) < deadline:
                return self.mining_ai_analysis_limit_temporary
        return self.mining_ai_analysis_limit_daily
    mining_auto_analysis_trend_score: float = Field(75, ge=0, le=100, alias="MINING_AUTO_ANALYSIS_TREND_SCORE")
    mining_winner_min_baseline_posts: int = Field(5, ge=1, alias="MINING_WINNER_MIN_BASELINE_POSTS")

    # --- Постинг (Фаза 3) ---
    instagram_base_url: str = Field("https://www.instagram.com", alias="INSTAGRAM_BASE_URL")
    playwright_headless: bool = Field(True, alias="PLAYWRIGHT_HEADLESS")
    # Канал браузера для Playwright. По умолчанию настоящий Google Chrome:
    # Chromium из поставки Playwright собран без проприетарных кодеков, и
    # H.264 в нём не читается — Instagram отвергает любой ролик с сообщением
    # «Браузер не смог считать этот видеофайл». Пустая строка означает
    # встроенный Chromium: годится для тестов, где видео не декодируется.
    playwright_channel: str = Field("chrome", alias="PLAYWRIGHT_CHANNEL")
    # Случайная пауза между действиями в браузере (ТЗ 3.1).
    action_delay_min: float = Field(3.0, alias="ACTION_DELAY_MIN")
    action_delay_max: float = Field(7.0, alias="ACTION_DELAY_MAX")
    # Сколько ждать обработку видео и подтверждение публикации.
    publish_timeout_sec: float = Field(180.0, alias="PUBLISH_TIMEOUT_SEC")
    # Попыток публикации на один пост, дальше — статус failed (ТЗ 3.3).
    publish_max_attempts: int = Field(3, alias="PUBLISH_MAX_ATTEMPTS")

    # Насколько публикация может опоздать относительно расписания, прежде чем
    # это попадёт в лог предупреждением. Браузерные сессии идут по одной,
    # поэтому при плотном расписании очередь неизбежно накапливает отставание.
    queue_lag_warn_min: int = Field(15, alias="QUEUE_LAG_WARN_MIN")

    # --- Прогрев новых аккаунтов (ТЗ 6.4) ---
    # Сколько дней аккаунт считается новым и сколько публикаций в день ему
    # разрешено по дням. Активность в браузере задаётся отдельными настройками.
    warmup_days: int = Field(3, alias="WARMUP_DAYS")
    warmup_ramp: str = Field("1,2,3", alias="WARMUP_RAMP")

    # --- Живой прогрев: аккаунт смотрит чужие ролики, изредка лайкает ---
    #
    # Выключается флагом: прогрев ходит в браузере и занимает тот же замок,
    # что публикация, поэтому на слабой машине его лучше глушить.
    warmup_activity_enabled: bool = Field(True, alias="WARMUP_ACTIVITY_ENABLED")
    # Лайков за сутки по дням прогрева. Первый день — ноль: свежий аккаунт,
    # который сразу начинает лайкать, ведёт себя нетипично.
    warmup_likes_ramp: str = Field("0,2,3", alias="WARMUP_LIKES_RAMP")
    # После прогрева темп не обнуляется, но и не растёт.
    warmup_likes_after: int = Field(5, alias="WARMUP_LIKES_AFTER")
    # Пробный предел новых подписок, выполненных прогревом, на один аккаунт.
    warmup_follows_total: int = Field(0, ge=0, le=100, alias="WARMUP_FOLLOWS_TOTAL")
    # После первой недели темп снижается с двух до одной подписки за 24 часа.
    warmup_follows_early_daily: int = Field(2, ge=0, le=2, alias="WARMUP_FOLLOWS_EARLY_DAILY")
    warmup_follows_late_daily: int = Field(1, ge=0, le=1, alias="WARMUP_FOLLOWS_LATE_DAILY")
    # Сколько роликов смотреть за заход — берётся жребием из диапазона.
    warmup_watch_min: int = Field(3, alias="WARMUP_WATCH_MIN")
    warmup_watch_max: int = Field(9, alias="WARMUP_WATCH_MAX")
    # Сколько заходов в сутки максимум и сколько ждать между ними.
    warmup_sessions_per_day: int = Field(3, alias="WARMUP_SESSIONS_PER_DAY")
    warmup_gap_hours: float = Field(2.5, alias="WARMUP_GAP_HOURS")
    # TikTok: отдельный темп длительных заходов, не меняющий Instagram.
    tiktok_warmup_minutes_min: int = Field(10, ge=1, le=30, alias="TIKTOK_WARMUP_MINUTES_MIN")
    tiktok_warmup_minutes_max: int = Field(15, ge=1, le=30, alias="TIKTOK_WARMUP_MINUTES_MAX")
    tiktok_warmup_sessions_min: int = Field(4, ge=1, le=8, alias="TIKTOK_WARMUP_SESSIONS_MIN")
    tiktok_warmup_sessions_max: int = Field(5, ge=1, le=8, alias="TIKTOK_WARMUP_SESSIONS_MAX")
    instagram_warmup_minutes_min: int = Field(10, ge=1, le=30, alias="INSTAGRAM_WARMUP_MINUTES_MIN")
    instagram_warmup_minutes_max: int = Field(15, ge=1, le=30, alias="INSTAGRAM_WARMUP_MINUTES_MAX")
    instagram_warmup_sessions_min: int = Field(4, ge=1, le=8, alias="INSTAGRAM_WARMUP_SESSIONS_MIN")
    instagram_warmup_sessions_max: int = Field(5, ge=1, le=8, alias="INSTAGRAM_WARMUP_SESSIONS_MAX")
    # Часы по поясу аккаунта, в которые заходы не делаются: живой человек
    # ночью спит.
    warmup_quiet_from: int = Field(1, alias="WARMUP_QUIET_FROM")
    warmup_quiet_to: int = Field(8, alias="WARMUP_QUIET_TO")
    # Сколько сеансов должно пройти, прежде чем аккаунту разрешено
    # публиковать. Ноль — не ждать вовсе.
    warmup_sessions_before_post: int = Field(2, alias="WARMUP_SESSIONS_BEFORE_POST")

    # --- Postmypost: вторая ветка доставки и общий прибор для метрик ---
    #
    # Токен выдаёт их поддержка, в интерфейсе его нет. Пустой токен просто
    # выключает ветку: аккаунты со способом `api` остановятся с внятной
    # причиной, а браузерные не заметят ничего.
    postmypost_token: str = Field("", alias="POSTMYPOST_TOKEN")
    postmypost_project_id: int = Field(0, alias="POSTMYPOST_PROJECT_ID")
    postmypost_base: str = Field("https://api.postmypost.io/v4.1", alias="POSTMYPOST_BASE")
    # Их лимиты: 10 запросов в минуту на загрузку и на создание публикации,
    # 30 на остальное. Держим свой потолок ниже, чтобы не ловить 429 на ровном
    # месте — и всё равно умеем ждать по `Retry-After`.
    postmypost_timeout_sec: float = Field(600.0, alias="POSTMYPOST_TIMEOUT_SEC")

    # Пилот VMOS Cloud: ключи выдаются в Developer → API. До проверки на
    # устройстве этот клиент не подключён к автоматическому планировщику.
    vmos_access_key: str = Field("", alias="VMOS_ACCESS_KEY")
    vmos_secret_key: str = Field("", alias="VMOS_SECRET_KEY")
    vmos_base_url: str = Field("https://api.vmoscloud.com", alias="VMOS_BASE_URL")
    vmos_sdk_base_url: str = Field("https://openapi-hk.armcloud.net", alias="VMOS_SDK_BASE_URL")
    # Public HTTPS origin used only for short-lived, signed avatar transfers
    # from our storage to VMOS uploadFileV3.
    vmos_transfer_base_url: str = Field("", alias="VMOS_TRANSFER_BASE_URL")
    vmos_screenshot_fallback_enabled: bool = Field(True, alias="VMOS_SCREENSHOT_FALLBACK_ENABLED")
    vmos_screenshot_connect_timeout: float = Field(5, ge=1, le=30, alias="VMOS_SCREENSHOT_CONNECT_TIMEOUT")
    vmos_screenshot_primary_cooldown: int = Field(120, ge=10, le=900, alias="VMOS_SCREENSHOT_PRIMARY_COOLDOWN")
    # Включать только на стенде после проверки официального шаблона с медиа.
    vmos_publishing_enabled: bool = Field(False, alias="VMOS_PUBLISHING_ENABLED")
    # Production rollout: only TikTok on a bound VMOS phone may be scheduled
    # or published. Existing accounts and publication history remain intact.
    vmos_only_publishing: bool = Field(False, alias="VMOS_ONLY_PUBLISHING")
    # Optional production allowlist; empty means all rented VMOS phones.
    vmos_allowed_pad_codes: str = Field("", alias="VMOS_ALLOWED_PAD_CODES")
    vmos_warmup_enabled: bool = Field(False, alias="VMOS_WARMUP_ENABLED")

    # Чтение одноразовых кодов из ящика Outlook/Hotmail по согласию владельца.
    # Redirect URI задаётся явно: нельзя собирать его из Host входящего запроса.
    microsoft_client_id: str = Field("", alias="MICROSOFT_CLIENT_ID")
    microsoft_client_secret: str = Field("", alias="MICROSOFT_CLIENT_SECRET")
    microsoft_redirect_uri: str = Field("", alias="MICROSOFT_REDIRECT_URI")

    # --- Планировщик расписания: раскладка пачки видео по времени ---
    #
    # Потолок площадки задан промежутком, а не счётчиком в сутки: из него
    # дневной максимум выводится сам, и правило не слепнет на стыке суток.
    posts_min_gap_minutes: int = Field(60, alias="POSTS_MIN_GAP_MINUTES")
    # Разброс времени по умолчанию: публикации ровно в :00 выглядят машинно.
    schedule_randomize_minutes: int = Field(10, alias="SCHEDULE_RANDOMIZE_MINUTES")
    # Слоты, которые предлагаются, если пользователь своих не задал. Это
    # ОБЩИЕ активные часы, а не подобранные под аудиторию: метрик для подбора
    # у нас пока нет, и выдавать общее за персональное нельзя.
    schedule_default_slots: str = Field("10:00,14:00,19:00", alias="SCHEDULE_DEFAULT_SLOTS")

    # --- Ручной вход (VNC) ---
    # Где поднимается браузер ручного входа. Локально это тот же процесс, в
    # боевом compose — сервис `poster`: HTTP отдаёт `app`, а браузер живёт у
    # воркера, и пробрасывать VNC надо туда.
    manual_login_host: str = Field("127.0.0.1", alias="MANUAL_LOGIN_HOST")

    # --- Мониторинг (Фаза 4) ---
    # Общий рубильник для джоб, которые ходят в браузер сами по себе.
    monitoring_enabled: bool = Field(False, alias="MONITORING_ENABLED")
    health_check_hours: int = Field(6, alias="HEALTH_CHECK_HOURS")
    stats_interval_hours: int = Field(3, alias="STATS_INTERVAL_HOURS")
    stats_dispatch_seconds: int = Field(30,ge=10,le=300,alias='STATS_DISPATCH_SECONDS')
    stats_first_delay_seconds: int = Field(120,ge=0,le=1800,alias='STATS_FIRST_DELAY_SECONDS')
    stats_hot_seconds: int = Field(300,ge=60,le=3600,alias='STATS_HOT_SECONDS')
    stats_warm_seconds: int = Field(900,ge=300,le=7200,alias='STATS_WARM_SECONDS')
    stats_daily_seconds: int = Field(3600,ge=900,le=86400,alias='STATS_DAILY_SECONDS')
    stats_retry_seconds: int = Field(300,ge=60,le=3600,alias='STATS_RETRY_SECONDS')
    stats_public_concurrency: int = Field(3,ge=1,le=8,alias='STATS_PUBLIC_CONCURRENCY')
    stats_public_timeout_seconds: int = Field(8,ge=2,le=20,alias='STATS_PUBLIC_TIMEOUT_SECONDS')
    # Метрики собираем у публикаций не старше N дней и не больше M штук.
    stats_window_days: int = Field(14, alias="STATS_WINDOW_DAYS")
    stats_max_posts: int = Field(20, alias="STATS_MAX_POSTS")
    # Reading statistics must not take the operator's phone by default.
    stats_phone_fallback_enabled: bool = Field(False, alias="STATS_PHONE_FALLBACK_ENABLED")
    # Пассивный сигнал теневого бана (ТЗ 4.1 п.2).
    shadow_ban_recent_posts: int = Field(3, alias="SHADOW_BAN_RECENT_POSTS")
    shadow_ban_min_history: int = Field(3, alias="SHADOW_BAN_MIN_HISTORY")
    shadow_ban_min_views: int = Field(100, alias="SHADOW_BAN_MIN_VIEWS")
    shadow_ban_drop_ratio: float = Field(0.4, alias="SHADOW_BAN_DROP_RATIO")
    shadow_ban_recovery_ratio: float = Field(0.8, alias="SHADOW_BAN_RECOVERY_RATIO")
    # Признаки аккаунта, который не работал никогда. Правило выше ловит только
    # просадку: ему нужна своя история и база охвата выше сотни просмотров.
    # Купленный аккаунт, которого площадка режет с первого дня, такой истории не
    # наберёт никогда — и по прежним меркам оставался здоровым.
    #
    # `silent` — сколько роликов подряд площадка приняла и не выпустила.
    # `dead` — сколько вышло с околонулевым охватом; `dead_views` — где эта
    # околонулевая граница, `dead_after_hours` — сколько ждём, прежде чем
    # считать ноль настоящим: у рилса просмотры появляются за минуты, но
    # сборщик статистики ходит не сразу.
    shadow_ban_silent_posts: int = Field(3, alias="SHADOW_BAN_SILENT_POSTS")
    shadow_ban_dead_posts: int = Field(3, alias="SHADOW_BAN_DEAD_POSTS")
    shadow_ban_dead_views: int = Field(5, alias="SHADOW_BAN_DEAD_VIEWS")
    shadow_ban_dead_after_hours: float = Field(6.0, alias="SHADOW_BAN_DEAD_AFTER_HOURS")

    # --- Роль процесса (ТЗ 7.2) ---
    # all    — всё в одном процессе: так удобнее локально;
    # api    — только HTTP, фоновую работу оставляем воркеру;
    # worker — сервис `poster` из compose: планировщик и задачи, без HTTP.
    role: str = Field("all", alias="ROLE")

    # --- Планировщик ---
    scheduler_enabled: bool = Field(True, alias="SCHEDULER_ENABLED")
    # Публикация появится в Фазе 3 (Playwright), до тех пор джоба постинга
    # только логирует наступившие публикации и не трогает их статус.
    posting_enabled: bool = Field(False, alias="POSTING_ENABLED")

    # --- Логи (ТЗ 7.3) ---
    log_dir: Path = Field(BACKEND_DIR / "logs", alias="LOG_DIR")
    log_level: str = Field("INFO", alias="LOG_LEVEL")

    # --- CORS: фронт на Vite ---
    cors_origins: str = Field("http://localhost:5173,http://127.0.0.1:5173", alias="CORS_ORIGINS")

    @field_validator("database_url")
    @classmethod
    def _to_async_driver(cls, value: str) -> str:
        """SQLAlchemy работает асинхронно, поэтому URL из ТЗ (`postgresql://`)
        приводим к драйверу psycopg3."""
        if value.startswith("postgresql://"):
            return value.replace("postgresql://", "postgresql+psycopg://", 1)
        if value.startswith("sqlite://") and "+aiosqlite" not in value:
            return value.replace("sqlite://", "sqlite+aiosqlite://", 1)
        return value

    @property
    def sync_database_url(self) -> str:
        """Тот же адрес для alembic — миграции гоняем синхронным драйвером.

        psycopg3 умеет оба режима, поэтому у Postgres драйвер не меняем; а вот
        aiosqlite синхронного API не имеет — там остаётся штатный sqlite3.
        """
        return self.database_url.replace("+aiosqlite", "")

    @property
    def runs_background_work(self) -> bool:
        """Выполняет ли этот процесс фоновые задачи сам."""
        return self.role in ("all", "worker")

    @property
    def browser_profiles_path(self) -> Path:
        """Профили Playwright по аккаунтам — persistent context из ТЗ 3.2.

        Путь обязан быть абсолютным. Настоящий Chrome (channel=chrome) с
        относительным `--user-data-dir` не запускается вовсе: процесс стартует
        и тут же закрывается, а Playwright сообщает лишь «Target page, context
        or browser has been closed» — по этой ошибке причину не угадать.
        В контейнере `STORAGE_PATH=/data/storage` и путь абсолютный сам собой,
        поэтому вылезло это только при локальном запуске (08.09.2026).
        """
        return (self.storage_path / "browser-profiles").resolve()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
