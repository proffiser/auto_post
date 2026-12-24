"""Схема БД (ТЗ 1.1).

PK-стратегия из ТЗ: UUID для внешне-адресуемых сущностей (users, accounts,
templates), BIGSERIAL для внутренних (videos, posts, logs, notifications).

Отличия от таблиц ТЗ — все ради экранов, которые фронтенд уже рисует:

* `videos` дополнена полями проекта (name, description, account_id, progress,
  duration_sec, source_filename, source_size_mb, structure_json). В интерфейсе
  это «Проект»: одна загрузка = одна карточка проекта, поэтому отдельной
  таблицы нет, а posts.video_id из ТЗ остаётся ссылкой на неё же;
* `accounts.followers` — счётчик для карточек и статистики, обновляет
  мониторинг из Фазы 4;
* `templates` получила description/accent — подпись и цвет карточки в мастере
  создания проекта;
* добавлена таблица `notifications` — экран уведомлений (ТЗ 5.1) и адресат
  Telegram-рассылки из Фазы 4.

Перечисления сделаны как VARCHAR + CHECK (native_enum=False): добавить площадку
в Фазе 2 — правка constraint, а не ALTER TYPE на проде.
"""

import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from app.db.base import Base

# JSONB в Postgres, обычный JSON в SQLite (на нём гоняются тесты).
JSONType = JSON().with_variant(JSONB, "postgresql")
# BIGSERIAL в Postgres; SQLite умеет автоинкремент только для INTEGER.
BigIntPK = BigInteger().with_variant(Integer, "sqlite")
BigIntFK = BigInteger().with_variant(Integer, "sqlite")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Platform(str, enum.Enum):
    instagram = "instagram"
    # Значение схеме ничего не стоит: `_enum` создаёт VARCHAR без CHECK, и
    # DDL под новую площадку не нужен. Публикатор для неё — отдельная работа.
    tiktok = "tiktok"


class AccountStatus(str, enum.Enum):
    active = "active"
    paused = "paused"
    banned = "banned"
    restricted = "restricted"
    shadow_banned = "shadow_banned"
    warming_up = "warming_up"


class VideoStatus(str, enum.Enum):
    uploaded = "uploaded"
    processing = "processing"
    ready = "ready"
    error = "error"
    archived = "archived"


class StudioProjectStatus(str, enum.Enum):
    draft = "draft"
    configured = "configured"
    processing = "processing"
    ready = "ready"
    partially_failed = "partially_failed"
    failed = "failed"
    cancelled = "cancelled"


class StudioCreationMode(str, enum.Enum):
    single = "single"
    template = "template"
    batch = "batch"


class StudioAssetType(str, enum.Enum):
    video = "video"
    image = "image"
    audio = "audio"
    music = "music"
    logo = "logo"
    banner = "banner"
    voiceover = "voiceover"


class StudioAssetStatus(str, enum.Enum):
    uploading = "uploading"
    ready = "ready"
    processing = "processing"
    error = "error"


class ImportSourceType(str, enum.Enum):
    local_upload = "local_upload"
    direct_url = "direct_url"
    media_library = "media_library"
    google_drive = "google_drive"
    dropbox = "dropbox"
    onedrive = "onedrive"
    external_provider = "external_provider"


class ImportStatus(str, enum.Enum):
    queued = "queued"
    connecting = "connecting"
    downloading = "downloading"
    uploading = "uploading"
    validating = "validating"
    processing = "processing"
    ready = "ready"
    failed = "failed"
    cancelled = "cancelled"


class StudioOutputStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    ready = "ready"
    failed = "failed"
    cancelled = "cancelled"


class ProcessMode(str, enum.Enum):
    """Каким маршрутом обрабатывать ролик.

    `base` — только приведение к формату Reels: валидный файл не трогаем,
    невалидный проходит один перекод. Ни нарезки, ни оверлеев, ни шума.
    `full` — полный монтаж по `structure_json` (`composer.compose_video`).

    Режим живёт в строке, а не в параметрах задачи, по двум причинам:
    `tasks._key()` строит ключ дедупликации из параметров — база и полный
    маршрут получили бы разные ключи и пошли бы одновременно в один
    `processed_path`; а `scan_pending_videos()` перезапускает задачу только
    по `video_id`, и в раздельном деплое параметр режима потерялся бы.
    """

    base = "base"
    full = "full"


class PostStatus(str, enum.Enum):
    scheduled = "scheduled"
    publishing = "publishing"
    published = "published"
    # Ролик ушёл на площадку, но публичной страницы у него ещё нет.
    #
    # У TikTok успех подтверждается косвенно — приростом числа строк в студии,
    # потому что форма после «Опубликовать» не показывает ни маркера, ни смены
    # адреса. Прирост доказывает, что файл долетел, но не что ролик видно: в
    # студию попадает и то, что на проверке. 21.09.2026 `Juliana.Kate3` так и
    # получил «опубликовано» на ролик, которого нет ни в ленте, ни на профиле.
    #
    # Поэтому без ссылки публикация останавливается здесь, а не объявляется
    # вышедшей. Дальше её добивает `confirm_pending_posts`: найдёт ссылку —
    # переведёт в `published`, не дождётся за сутки — в `failed`.
    #
    # Миграции под это не нужно: статус хранится в `VARCHAR(20)` без
    # CHECK-ограничения (`_enum` создаёт его с `create_constraint=False`),
    # и новое значение ложится в колонку как есть.
    pending_review = "pending_review"
    failed = "failed"
    cancelled = "cancelled"


class PublishVia(str, enum.Enum):
    """Чем доставляем публикацию.

    `browser` — наш Playwright: ходит по интерфейсу площадки как человек.
    `api` — сторонний сервис Postmypost, публикующий официальным API площадки.

    Способ живёт на аккаунте, а не в настройках: у нас обе ветки работают
    одновременно — это условие сравнения, ради которого разделение и заведено.
    """

    browser = "browser"
    api = "api"
    vmos = "vmos"


class NotificationKind(str, enum.Enum):
    info = "info"
    success = "success"
    warning = "warning"
    error = "error"


def _enum(py_enum: type[enum.Enum], name: str) -> Enum:
    return Enum(
        py_enum,
        name=name,
        native_enum=False,
        length=20,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # name/role в ТЗ нет — нужны шапке интерфейса и странице настроек.
    name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(60), default="Владелец")
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    accounts: Mapped[list["Account"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[Platform] = mapped_column(
        _enum(Platform, "platform"), default=Platform.instagram
    )
    login: Mapped[str] = mapped_column(String(120), index=True)
    # Address TikTok sends login codes to. Mailbox access is managed separately.
    mailbox_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(30), nullable=True)
    profile_bio: Mapped[str | None] = mapped_column(String(80), nullable=True)
    avatar_asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    password_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    proxy: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Часовой пояс браузера этого аккаунта, как «Europe/Berlin».
    #
    # Пусто — выбираем по хешу id (`device_emulation.timezone_for`). Это и было
    # единственным способом до 27.09.2026, из-за чего пояс шёл вразрез с
    # прокси: аккаунт на немецком адресе заявлял Asia/Yekaterinburg —
    # географически невозможная пара, которую площадке ничего не стоит сверить.
    # Заполняется по геолокации выходного адреса при проверке аккаунта; человек
    # может переопределить руками.
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Cookies/persist-context Playwright вместо antidetect_profile_id (ТЗ 1.1).
    session_data: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    status: Mapped[AccountStatus] = mapped_column(
        _enum(AccountStatus, "account_status"),
        default=AccountStatus.warming_up,
        index=True,
    )
    group_tag: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    classification_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    # Чем публикуем: своим браузером или через Postmypost.
    publish_via: Mapped[PublishVia] = mapped_column(
        _enum(PublishVia, "publish_via"), default=PublishVia.browser
    )
    # Облачный телефон VMOS, закреплённый за этим аккаунтом.
    vmos_pad_code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # Android profile containing this account's TikTok session. NULL keeps
    # existing accounts on the legacy in-app account-switching path.
    vmos_android_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vmos_app_package: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # Explicitly verified on the phone after a manual login. The official VMOS
    # automation login is tracked separately in vmos_tasks.
    vmos_manual_login_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Идентификатор аккаунта в Postmypost. Нужен и для публикации через их API,
    # и — отдельно от неё — для чтения метрик: аккаунт может публиковаться
    # браузером, а измеряться через их аналитику. Иначе у двух веток сравнения
    # оказались бы разные приборы, и сравнивать пришлось бы по беднейшему из
    # наборов: у нас нет ни охвата, ни вовлечённости, а для TikTok нет вообще
    # ничего.
    external_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_check: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    followers: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="accounts")
    posts: Mapped[list["Post"]] = relationship(
        back_populates="account", cascade="all, delete-orphan"
    )


# A profile can run independent Instagram and TikTok app instances. Empty legacy
# package values resolve to that platform's standard package, so they cannot
# reserve the same app twice by alternating NULL and an explicit package.
Index(
    "uq_accounts_vmos_app_instance", Account.vmos_pad_code, Account.vmos_android_user_id,
    text("COALESCE(NULLIF(vmos_app_package, ''), CASE WHEN platform = 'instagram' THEN 'com.instagram.android' WHEN platform = 'tiktok' THEN 'com.zhiliaoapp.musically' ELSE '__legacy__' END)"),
    unique=True,
    postgresql_where=text("vmos_android_user_id > 0"),
    sqlite_where=text("vmos_android_user_id > 0"),
)


class VmosTask(Base):
    """VMOS flow dispatched for an account; survives worker restarts."""

    __tablename__ = "vmos_tasks"
    __table_args__ = (
        Index("uq_vmos_tasks_active_pad", "pad_code", unique=True,
              postgresql_where=text("status NOT IN ('success', 'failed', 'cancelled', 'uncertain')"),
              sqlite_where=text("status NOT IN ('success', 'failed', 'cancelled', 'uncertain')")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    post_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("posts.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    pad_code: Mapped[str] = mapped_column(String(64), index=True)
    operation: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    phase: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AccountProxyUsage(Base):
    """Сохраняет факт прошлой привязки, даже если прокси сменили или аккаунт удалили."""

    __tablename__ = "account_proxy_usage"
    __table_args__ = (
        Index("ix_account_proxy_usage_user_fingerprint", "user_id", "fingerprint"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE")
    )
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    login: Mapped[str] = mapped_column(String(120))
    platform: Mapped[str] = mapped_column(String(32))
    fingerprint: Mapped[str] = mapped_column(String(64))
    # Safe host/IP only; older history has NULL because fingerprints cannot be reversed.
    proxy_host: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class AccountSavedView(Base):
    __tablename__ = "account_saved_views"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    filters_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AccountExperiment(Base):
    __tablename__ = "account_experiments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


class AccountExperimentMember(Base):
    __tablename__ = "account_experiment_members"
    __table_args__ = (UniqueConstraint("experiment_id", "account_id", name="uq_experiment_account"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    experiment_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("account_experiments.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True)
    arm: Mapped[str] = mapped_column(String(60), default="A")


class AccountMailbox(Base):
    """Доступ к почте для кодов входа; токен никогда не отдаётся API."""

    __tablename__ = "account_mailboxes"

    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[str] = mapped_column(String(32), default="microsoft")
    mailbox_email: Mapped[str] = mapped_column(String(255))
    recipient_email: Mapped[str] = mapped_column(String(255))
    refresh_token_encrypted: Mapped[str] = mapped_column(Text)
    # For imported IMAP OAuth tokens, refresh is bound to the seller's app ID.
    # NULL for mailboxes connected through AutoPost's own Microsoft Graph app.
    oauth_client_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    connected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class Template(Base):
    __tablename__ = "templates"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # NULL = системный шаблон, доступен всем пользователям.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text, default="")
    accent: Mapped[str] = mapped_column(String(32), default="accent")
    structure_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    caption_template: Mapped[str] = mapped_column(Text, default="")
    # В ТЗ TEXT[]; храним JSON — тот же список, но переносимо между СУБД.
    hashtags: Mapped[list] = mapped_column(JSONType, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class Video(Base):
    """Загруженное видео вместе с настройками монтажа. В интерфейсе — «Проект»."""

    __tablename__ = "videos"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("templates.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    source_path: Mapped[str] = mapped_column(String(500), default="")
    source_filename: Mapped[str] = mapped_column(String(255), default="")
    source_size_mb: Mapped[float] = mapped_column(Float, default=0.0)
    processed_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[VideoStatus] = mapped_column(
        _enum(VideoStatus, "video_status"), default=VideoStatus.uploaded, index=True
    )
    # Прогресс монтажа 0..100 — крутится в карточке проекта.
    progress: Mapped[int] = mapped_column(Integer, default=0)
    # Маршрут обработки: базовый рендер или полный монтаж (см. ProcessMode).
    # По умолчанию базовый: типовой сценарий — «залил готовый ролик и
    # опубликовал», и полный монтаж в нём лишний перекод. Монтаж включается
    # явно (галочка в мастере, раздел «Монтаж»). До 10.09.2026 дефолт был
    # обратный — из-за него каждая загрузка занимала слот обработки, а пачка
    # роликов складывалась в очередь и валилась по таймауту нарезки.
    process_mode: Mapped[ProcessMode] = mapped_column(
        _enum(ProcessMode, "process_mode"),
        default=ProcessMode.base,
        server_default=ProcessMode.base.value,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Формат из ТЗ 1.1 (fragments/text_overlays/music/voiceover) плюс правки
    # пользователя в редакторе: scenes, audio, caption, hashtags.
    structure_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )

    posts: Mapped[list["Post"]] = relationship(
        back_populates="video", cascade="all, delete-orphan"
    )


class StudioProject(Base):
    """Черновик и настройки партии роликов; не подменяет старую таблицу videos."""

    __tablename__ = "studio_projects"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[StudioProjectStatus] = mapped_column(
        _enum(StudioProjectStatus, "studio_project_status"),
        default=StudioProjectStatus.draft, index=True,
    )
    creation_mode: Mapped[StudioCreationMode] = mapped_column(
        _enum(StudioCreationMode, "studio_creation_mode"),
        default=StudioCreationMode.single,
    )
    recipe_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("studio_recipes.id", ondelete="SET NULL"), nullable=True
    )
    output_count: Mapped[int] = mapped_column(Integer, default=0)
    ready_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    settings_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow,
        server_default=func.now(),
    )


class VideoRecipe(Base):
    """Переиспользуемые правила производства вариантов Студии."""

    __tablename__ = "studio_recipes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    structure_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    audio_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    subtitle_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    banner_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    output_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    randomization_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow,
        server_default=func.now(),
    )


class MediaAsset(Base):
    """Файл медиатеки принадлежит пользователю и может входить в много проектов."""

    __tablename__ = "studio_media_assets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[StudioAssetType] = mapped_column(_enum(StudioAssetType, "studio_asset_type"))
    source_path: Mapped[str] = mapped_column(String(500))
    filename: Mapped[str] = mapped_column(String(255))
    mime_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    tags_json: Mapped[list] = mapped_column(JSONType, default=list)
    status: Mapped[StudioAssetStatus] = mapped_column(
        _enum(StudioAssetStatus, "studio_asset_status"), default=StudioAssetStatus.ready
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class ImportJob(Base):
    """Одна попытка доставки исходника в общую медиатеку Студии."""

    __tablename__ = "studio_import_jobs"
    __table_args__ = (Index("uq_studio_import_idempotency", "user_id", "idempotency_key", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("studio_projects.id", ondelete="SET NULL"), nullable=True)
    source_type: Mapped[ImportSourceType] = mapped_column(_enum(ImportSourceType, "studio_import_source_type"))
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_metadata_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    status: Mapped[ImportStatus] = mapped_column(_enum(ImportStatus, "studio_import_status"), default=ImportStatus.queued, index=True)
    progress: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bytes_total: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    bytes_downloaded: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    media_asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("studio_media_assets.id", ondelete="SET NULL"), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StudioProjectAsset(Base):
    """Выбор исходника в проекте; удаление проекта не удаляет файл медиатеки."""

    __tablename__ = "studio_project_assets"

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("studio_projects.id", ondelete="CASCADE"), primary_key=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("studio_media_assets.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)


class SceneDetectionResult(Base):
    """Кэш границ сцен; пересчитывается по запросу для видео-ассета."""

    __tablename__ = "studio_scene_results"

    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("studio_media_assets.id", ondelete="CASCADE"), primary_key=True
    )
    scenes_json: Mapped[list] = mapped_column(JSONType, default=list)
    algorithm: Mapped[str] = mapped_column(String(60), default="ffmpeg-scene-0.3")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class StudioMediaJob(Base):
    """Фоновая расшифровка исходника или предпросмотр TTS."""

    __tablename__ = "studio_media_jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("studio_projects.id", ondelete="SET NULL"), nullable=True
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("studio_media_assets.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    payload_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    result_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    output_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now())


class CreativeSource(Base):
    """Classification and analysis state for an existing Studio MediaAsset."""

    __tablename__ = "studio_creative_sources"
    __table_args__ = (UniqueConstraint("user_id", "asset_id", name="uq_creative_source_user_asset"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("studio_media_assets.id", ondelete="CASCADE"), index=True)
    category: Mapped[str] = mapped_column(String(30), default="OTHER")
    license_type: Mapped[str] = mapped_column(String(30), default="USER_PROVIDED")
    analysis_status: Mapped[str] = mapped_column(String(20), default="queued")
    analysis_job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("studio_media_jobs.id", ondelete="SET NULL"), nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now())


class CreativeVariant(Base):
    """A durable, editable creative plan linked to Studio's shared render queue."""

    __tablename__ = "studio_creative_variants"
    __table_args__ = (UniqueConstraint("analysis_job_id", "plan_index", name="uq_creative_variant_job_index"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("studio_projects.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("studio_creative_sources.id", ondelete="CASCADE"), index=True)
    analysis_job_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("studio_media_jobs.id", ondelete="CASCADE"), index=True)
    plan_index: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="planned", index=True)
    plan_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    generation_seed: Mapped[int] = mapped_column(BigInteger)
    preview_output_id: Mapped[int | None] = mapped_column(BigIntFK, ForeignKey("studio_outputs.id", ondelete="SET NULL"), nullable=True)
    output_id: Mapped[int | None] = mapped_column(BigIntFK, ForeignKey("studio_outputs.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now())


class MiningProfile(Base):
    """A user's reusable search rules; scans run in the existing worker."""

    __tablename__ = "mining_profiles"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    sources_json: Mapped[list] = mapped_column(JSONType, default=list)
    keywords_json: Mapped[list] = mapped_column(JSONType, default=list)
    filters_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    scan_interval_hours: Mapped[int] = mapped_column(Integer, default=6)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    scan_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now())


class MiningSearchRun(Base):
    """Quota accounting and cache evidence for one external search request."""

    __tablename__ = "mining_search_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    profile_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("mining_profiles.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(String(32))
    query: Mapped[str] = mapped_column(String(150))
    filters_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    results_found: Mapped[int] = mapped_column(Integer, default=0)
    result_ids_json: Mapped[list] = mapped_column(JSONType, default=list)
    status: Mapped[str] = mapped_column(String(24), default="processing")
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CreativeCandidate(Base):
    """External reference metadata, never a publishable MediaAsset by default."""

    __tablename__ = "creative_candidates"
    __table_args__ = (
        UniqueConstraint("user_id", "provider", "provider_reference_id", name="uq_creative_candidate_provider_ref"),
        Index("ix_creative_candidates_user_score", "user_id", "trend_score"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    profile_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("mining_profiles.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(String(32))
    provider_reference_id: Mapped[str] = mapped_column(String(120))
    url: Mapped[str] = mapped_column(String(500))
    title: Mapped[str] = mapped_column(String(500), default="")
    channel_name: Mapped[str] = mapped_column(String(200), default="")
    channel_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    views: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    likes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    comments: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    views_velocity: Mapped[float | None] = mapped_column(Float, nullable=True)
    views_velocity_1h: Mapped[float | None] = mapped_column(Float, nullable=True)
    views_velocity_6h: Mapped[float | None] = mapped_column(Float, nullable=True)
    views_velocity_24h: Mapped[float | None] = mapped_column(Float, nullable=True)
    velocity_acceleration: Mapped[float | None] = mapped_column(Float, nullable=True)
    engagement_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    channel_subscribers: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    relative_performance_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    trend_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="DISCOVERED", index=True)
    usage_type: Mapped[str] = mapped_column(String(24), default="REFERENCE_ONLY")
    metadata_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now())


class CreativeMetricSnapshot(Base):
    __tablename__ = "creative_metric_snapshots"
    __table_args__ = (Index("ix_creative_metric_candidate_time", "candidate_id", "collected_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_candidates.id", ondelete="CASCADE"))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    views: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    likes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    comments: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class MiningAlertEvent(Base):
    """One notification per profile/candidate after observed thresholds are met."""

    __tablename__ = "mining_alert_events"
    __table_args__ = (
        UniqueConstraint("profile_id", "candidate_id", name="uq_mining_alert_profile_candidate"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("mining_profiles.id", ondelete="CASCADE"), index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_candidates.id", ondelete="CASCADE"), index=True)
    trend_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    views_velocity: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


class MiningAuditEvent(Base):
    """Structured history for reference discovery, review, variants and publishing."""

    __tablename__ = "mining_audit_events"
    __table_args__ = (
        Index("ix_mining_audit_user_time", "user_id", "created_at"),
        Index("ix_mining_audit_candidate_time", "candidate_id", "created_at"),
        UniqueConstraint("event_type", "post_id", name="uq_mining_audit_published_post"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("creative_candidates.id", ondelete="SET NULL"), nullable=True)
    post_id: Mapped[int | None] = mapped_column(
        BigIntFK, ForeignKey("posts.id", ondelete="SET NULL"), nullable=True)
    event_type: Mapped[str] = mapped_column(String(40))
    details_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


class MiningProfileCandidate(Base):
    """A reference may be discovered by more than one saved search profile."""

    __tablename__ = "mining_profile_candidates"

    profile_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("mining_profiles.id", ondelete="CASCADE"), primary_key=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_candidates.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


class CreativeDNA(Base):
    """Reviewable pattern claims with explicit evidence provenance."""

    __tablename__ = "creative_dna"
    __table_args__ = (UniqueConstraint("candidate_id", name="uq_creative_dna_candidate"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_candidates.id", ondelete="CASCADE"), index=True)
    data_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    evidence_type: Mapped[str] = mapped_column(String(32), default="manual")
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now())


class IntegrationUploadKey(Base):
    """Revocable, upload-only credential; plaintext is shown once to its owner."""

    __tablename__ = "integration_upload_keys"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("studio_projects.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())


class IntegrationUploadReceipt(Base):
    """One client upload attempt, including retry and daily quota accounting."""

    __tablename__ = "integration_upload_receipts"
    __table_args__ = (
        UniqueConstraint("key_id", "idempotency_key", name="uq_integration_upload_idempotency"),
        Index("ix_integration_upload_receipts_key_created", "key_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    key_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("integration_upload_keys.id", ondelete="CASCADE")
    )
    idempotency_key: Mapped[str] = mapped_column(String(80))
    filename: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default="processing")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("studio_media_assets.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StudioOutput(Base):
    """Вариант ролика и запись общей очереди рендера."""

    __tablename__ = "studio_outputs"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("studio_projects.id", ondelete="CASCADE"), index=True
    )
    video_id: Mapped[int | None] = mapped_column(
        BigIntFK, ForeignKey("videos.id", ondelete="SET NULL"), nullable=True
    )
    variant_number: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(10), default="final")
    output_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[StudioOutputStatus] = mapped_column(
        _enum(StudioOutputStatus, "studio_output_status"), default=StudioOutputStatus.queued
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    generation_seed: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    metadata_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class OverlayAsset(Base):
    """Картинка пользователя для наложения на кадр: логотип, водяной знак, баннер.

    Отдельная таблица, а не строка-ключ прямо в `structure_json`: во-первых,
    права на файл иначе пришлось бы выводить разбором сегмента пути, а это
    ровно то, от чего защищает `_get_own_video`; во-вторых, размер исходника
    нужен на рендере, чтобы предупредить об апскейле, и лишний ffprobe на
    каждый проход ради него запускать незачем.

    UUID в первичном ключе — по правилу из шапки модуля: ассет адресуется
    снаружи, его id уезжает в `structure_json` и обратно к фронтенду.
    """

    __tablename__ = "overlay_assets"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Ассет можно закрепить за проектом, а можно держать общим для всех:
    # логотип бренда один на аккаунт, баннер акции — на конкретный ролик.
    video_id: Mapped[int | None] = mapped_column(
        BigIntFK, ForeignKey("videos.id", ondelete="CASCADE"), nullable=True, index=True
    )
    storage_key: Mapped[str] = mapped_column(String(500), default="")
    filename: Mapped[str] = mapped_column(String(255), default="")
    # png или mjpeg — как их называет ffprobe, он же и определяет формат.
    image_codec: Mapped[str] = mapped_column(String(30), default="")
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    size_mb: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )


class Post(Base):
    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    video_id: Mapped[int] = mapped_column(
        BigIntFK, ForeignKey("videos.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[Platform] = mapped_column(
        _enum(Platform, "platform"), default=Platform.instagram
    )
    caption: Mapped[str] = mapped_column(Text, default="")
    post_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    scheduled_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    actual_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[PostStatus] = mapped_column(
        _enum(PostStatus, "post_status"), default=PostStatus.scheduled, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    stats_json: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    ab_test_group: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # Пачка, которой публикация была разложена планировщиком расписания.
    # Нужна, чтобы «моя раскладка из 50» существовала как объект: показать
    # целиком, отменить разом. Пусто у постов, поставленных поодиночке.
    # Идентификатор публикации на стороне сервиса, который её доставил.
    #
    # Нужен ветке `api`: чтобы позже спросить у Postmypost, вышел ли ролик и
    # какой у него адрес, надо знать номер публикации у них. Раньше мы его
    # получали и выбрасывали, и подтверждение было вынуждено искать ссылку в их
    # аналитике — а она отстаёт примерно на сутки: 24.09.2026 четыре публикации
    # провисели без ссылок от двух до тринадцати часов, потому что спросить
    # напрямую было нечем.
    #
    # У браузерной ветки TikTok сюда попадает item_id после чтения Studio.
    # Он нужен для однозначного сопоставления метрик при следующих сборах.
    external_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    # Счётчик попыток публикации — ретраи из ТЗ 1.2.
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )

    account: Mapped[Account] = relationship(back_populates="posts")
    video: Mapped[Video] = relationship(back_populates="posts")


class PostMetricSnapshot(Base):
    __tablename__ = "post_metric_snapshots"
    __table_args__ = (
        Index("ix_post_metric_snapshots_post_time", "post_id", "observed_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        BigIntFK, ForeignKey("posts.id", ondelete="CASCADE"), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    views: Mapped[int | None] = mapped_column(BigIntFK, nullable=True)
    likes: Mapped[int | None] = mapped_column(BigIntFK, nullable=True)
    comments: Mapped[int | None] = mapped_column(BigIntFK, nullable=True)
    shares: Mapped[int | None] = mapped_column(BigIntFK, nullable=True)
    extra_json: Mapped[dict | None] = mapped_column(JSONType, nullable=True)


class Log(Base):
    """WARNING+ дублируется сюда из loguru (упрощение из ТЗ 1.1)."""

    __tablename__ = "logs"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), index=True
    )
    level: Mapped[str] = mapped_column(String(16))
    module: Mapped[str] = mapped_column(String(60), index=True)
    account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    message: Mapped[str] = mapped_column(Text)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    kind: Mapped[NotificationKind] = mapped_column(
        _enum(NotificationKind, "notification_kind"), default=NotificationKind.info
    )
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    read: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), index=True
    )


class ManualLoginStatus(str, enum.Enum):
    """Стадия заявки на ручной вход."""

    requested = "requested"  # записана, воркер ещё не взял
    running = "running"      # браузер поднимается
    ready = "ready"          # можно подключаться: есть порт и пароль
    done = "done"            # сессия получена и сохранена
    failed = "failed"        # не вышло, причина в message
    expired = "expired"      # человек не пришёл, сеанс закрыт по сроку


class WarmupKind(str, enum.Enum):
    """Что аккаунт сделал за сеанс прогрева."""

    session = "session"  # сам заход: открыл ленту, полистал
    watch = "watch"      # досмотрел ролик
    like = "like"        # поставил лайк
    follow = "follow"    # подписался на автора просмотренного ролика
    blocked = "blocked"  # площадка показала ограничение — сеанс прерван


class WarmupAction(Base):
    """Журнал прогрева: что аккаунт делал и когда.

    Отдельная таблица, а не счётчики в `accounts`. Причин две. Лимиты у нас
    скользящие — «не больше N лайков за сутки», — и считать их по записям
    честнее, чем сбрасывать счётчик по расписанию: перезапуск сервиса не
    обнуляет историю. И вторая: по журналу видно, что именно делал аккаунт
    перед тем, как площадка его ограничила, — без него разбирать такие случаи
    нечем.

    `kind=session` пишется на каждый заход; по нему считается, сколько раз
    аккаунт вообще грелся, и от этого зависит, пускать ли его публиковать.
    """

    __tablename__ = "warmup_actions"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[WarmupKind] = mapped_column(
        _enum(WarmupKind, "warmup_kind"), default=WarmupKind.session
    )
    # Куда ходили и что смотрели — для разбора завалов. Ссылку на чужой ролик
    # держим как есть: она публичная и нужна, чтобы понять, на чём споткнулись.
    target: Mapped[str] = mapped_column(String(500), default="")
    # Сколько секунд смотрели; для лайков и сеансов — 0.
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    details: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), index=True
    )


class ManualLogin(Base):
    """Заявка «войдите в аккаунт руками» и её сеанс.

    Живёт в базе, а не в памяти, потому что заявку пишет HTTP-процесс `app`,
    а браузер поднимает `poster` — это разные процессы (ТЗ 7.2), и общаются
    они только через базу.
    """

    __tablename__ = "manual_logins"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("accounts.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE")
    )
    status: Mapped[ManualLoginStatus] = mapped_column(
        _enum(ManualLoginStatus, "manual_login_status"),
        default=ManualLoginStatus.requested,
        server_default=ManualLoginStatus.requested.value,
        index=True,
    )
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Куда подключаться. Порт живёт внутри сети compose и наружу не
    # публикуется; пароль одноразовый и умирает вместе с сеансом.
    vnc_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vnc_password: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

# Register onboarding tables in the shared SQLAlchemy metadata.
from app.db.onboarding_models import (CredentialSecret, GeoProfile, OnboardingProxy, OnboardingDevice, AppInstance, AccountImportBatch, InstagramAccount, InstagramAuthJob, AccountDeviceHistory, AccountProxyHistory, AccountGeoEvent)  # noqa: E402,F401

from app.db.tiktok_onboarding_models import (OnboardingMailbox, TikTokOnboardingAccount, TikTokAuthJob, TikTokOtpRequest, TikTokAuthEvidence)  # noqa: E402,F401
from app.db.mail_models import MailJob, MailWorkerHeartbeat  # noqa: E402,F401
from app.db.auto_creative_models import CreativeFlow, FlowSource, FlowItem, CreativeFlowJob, CreativeDistribution  # noqa: E402,F401
from app.db import youtube_models  # noqa: E402,F401 - existing staging migration 0044 metadata
from app.db import ai_models  # noqa: E402,F401 - usage, budgets and typed caches
from app.db import resource_models  # noqa: E402,F401 - durable production resource control
