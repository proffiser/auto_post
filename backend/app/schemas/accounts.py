"""Схемы аккаунтов (ТЗ 1.3 /accounts)."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import EmailStr, Field

from app.core.config import settings
from app.db.models import Account, AccountStatus, Platform, PublishVia
from app.schemas.common import CamelModel


class AccountClassification(CamelModel):
    geo_country: str | None = Field(default=None, max_length=3)
    geo_region: str | None = Field(default=None, max_length=80)
    geo_city: str | None = Field(default=None, max_length=80)
    device_type: str | None = Field(default=None, max_length=40)
    device_id: str | None = Field(default=None, max_length=100)
    device_provider: str | None = Field(default=None, max_length=40)
    device_name: str | None = Field(default=None, max_length=100)
    device_model: str | None = Field(default=None, max_length=100)
    device_android_version: str | None = Field(default=None, max_length=20)
    theme: str | None = Field(default=None, max_length=80)
    campaign: str | None = Field(default=None, max_length=120)
    network_type: str | None = Field(default=None, max_length=40)
    proxy_id: str | None = Field(default=None, max_length=100)
    external_ip: str | None = Field(default=None, max_length=64)
    account_source: str | None = Field(default=None, max_length=40)
    language: str | None = Field(default=None, max_length=20)
    monetization: str | None = Field(default=None, max_length=80)
    operator: str | None = Field(default=None, max_length=100)
    tags: list[str] = Field(default_factory=list, max_length=30)
    favorite: bool = False


class AccountCreate(CamelModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=200)
    mailbox_email: EmailStr | None = None
    group_tag: str = ""
    proxy: str | None = None
    totp_secret: str | None = None
    platform: Platform = Platform.instagram
    publish_via: PublishVia = PublishVia.browser
    vmos_pad_code: str | None = Field(default=None, max_length=64)
    external_ref: str | None = None
    #: Часовой пояс браузера. Пусто — выясним по геолокации прокси при первой
    #: проверке, а до тех пор выберем по хешу id.
    timezone: str | None = None
    classification: AccountClassification = Field(default_factory=AccountClassification)


class AccountPatch(CamelModel):
    """PATCH из интерфейса приходит куском карточки аккаунта."""

    group_tag: str | None = None
    proxy: str | None = None
    status: AccountStatus | None = None
    password: str | None = None
    mailbox_email: EmailStr | None = None
    totp_secret: str | None = None
    publish_via: PublishVia | None = None
    vmos_pad_code: str | None = Field(default=None, max_length=64)
    external_ref: str | None = None
    timezone: str | None = None
    classification: AccountClassification | None = None


class ProxyCheck(CamelModel):
    """Адрес для проверки — в любом из принимаемых форматов."""

    proxy: str


class ProxyUsageCheck(CamelModel):
    proxy: str
    account_id: UUID | None = None


class SessionImport(CamelModel):
    """Куки живой сессии — снятые ручным входом или купленные вместе с аккаунтом.

    Поле принимает и список словарей (снимок Playwright, выгрузка расширения), и
    строку — файл `cookies.txt`, JSON из расширения, строку заголовка
    `sessionid=...; csrftoken=...`. Приводит их к одному виду
    `services.cookies`: продавец аккаунта отдаёт то, чем пользуется сам, и
    выбирать формат не приходится ни ему, ни покупателю.
    """

    cookies: list[dict] | str


def warmup_until(account: Account) -> datetime | None:
    """Когда у аккаунта закончится прогрев. None — он не на прогреве."""
    if account.status is not AccountStatus.warming_up:
        return None
    created = account.created_at
    created = created if created.tzinfo else created.replace(tzinfo=UTC)
    return created + timedelta(days=settings.warmup_days)


class AccountOut(CamelModel):
    id: str
    created_at: datetime | None = None
    platform: Platform
    username: str
    mailbox_email: str | None
    display_name: str | None
    profile_bio: str | None
    avatar_url: str | None
    group_tag: str
    classification: AccountClassification
    proxy: str | None
    #: Пояс, с которым ходит браузер этого аккаунта. Пусто — выбирается по хешу
    #: id, и такой выбор идёт вразрез с прокси.
    timezone: str | None
    status: AccountStatus
    last_check: datetime
    followers: int
    has_totp: bool
    # Есть ли сохранённая сессия. Без неё аккаунт не работает: прогрев и сбор
    # метрик ходят ТОЛЬКО по сессии, а публикация вынуждена входить паролем.
    #
    # Поля не было вовсе, и интерфейс не мог сказать правду: свежий аккаунт
    # заводится со статусом «прогрев», и карточка честно показывала «Прогрев»,
    # хотя ни одного захода не случилось и случиться не могло. 21.09.2026 на
    # этом встали два аккаунта — статус обещал работу, которой не шло.
    has_session: bool
    # VMOS не использует браузерные cookies: успешный сценарий входа хранится
    # отдельно. Привязанный телефон сам по себе не означает вход в TikTok.
    has_vmos_login: bool
    has_vmos_manual_login: bool
    vmos_login_state: str | None
    vmos_login_error: str | None
    vmos_login_checked_at: datetime | None
    # До какого момента аккаунт на прогреве. None — прогрев не идёт.
    #
    # Считает сервер, а не интерфейс: срок задаётся настройкой `WARMUP_DAYS`,
    # и дублировать её на клиенте значило бы завести второй источник правды,
    # который однажды разойдётся с первым.
    warmup_until: datetime | None
    # Чем публикуем и чем меряем. Второе отдельно от первого: аккаунт может
    # публиковаться браузером, а измеряться аналитикой Postmypost.
    publish_via: PublishVia
    vmos_pad_code: str | None
    external_ref: str | None

    @classmethod
    def of(cls, account: Account, *, has_vmos_login: bool = False,
           vmos_login_task=None, vmos_session_task=None,
           vmos_login_verified_at: datetime | None = None) -> "AccountOut":
        def utc(value: datetime) -> datetime:
            return value if value.tzinfo else value.replace(tzinfo=UTC)

        login_proven = has_vmos_login or bool(account.vmos_manual_login_verified_at)
        proof_at = vmos_login_verified_at
        if account.vmos_manual_login_verified_at and (
            proof_at is None or utc(account.vmos_manual_login_verified_at) > utc(proof_at)
        ):
            proof_at = account.vmos_manual_login_verified_at
        check_newer = bool(vmos_session_task and (
            proof_at is None or utc(vmos_session_task.created_at) > utc(proof_at)
        ))
        unavailable_check = bool(check_newer and vmos_session_task.status == "failed"
                                 and vmos_session_task.error_code == "PHONE_CHECK_UNAVAILABLE")
        failed_check = bool(check_newer and vmos_session_task.status == "failed"
                            and not unavailable_check)
        security_check = bool(failed_check and vmos_session_task.error_code in {
            "SECURITY_CHALLENGE", "CAPTCHA", "EMAIL_VERIFICATION_REQUIRED",
            "PHONE_VERIFICATION_REQUIRED", "DEVICE_APPROVAL_REQUIRED",
        })
        login_proven = login_proven and not failed_check
        task_status = vmos_login_task.status if vmos_login_task else None
        mobile_account = (account.platform in {Platform.tiktok, Platform.instagram}
                          and account.publish_via is PublishVia.vmos)
        login_state = (
            "processing" if task_status in ("pending", "processing") else
            "checking" if check_newer and vmos_session_task.status == "processing" else
            "needs_review" if security_check or unavailable_check and not login_proven else
            "required" if failed_check else
            "success" if login_proven else
            "failed" if task_status in ("failed", "cancelled", "uncertain") else
            "required"
        ) if mobile_account else None
        return cls(
            id=str(account.id),
            created_at=account.created_at,
            platform=account.platform,
            # В БД логин без «собачки», в интерфейсе — с ней.
            username=f"@{account.login}",
            mailbox_email=account.mailbox_email,
            display_name=account.display_name,
            profile_bio=account.profile_bio,
            avatar_url=(f"/api/studio/assets/{account.avatar_asset_id}/file"
                        if account.avatar_asset_id else None),
            group_tag=account.group_tag or "Без группы",
            classification=AccountClassification.model_validate(account.classification_json or {}),
            proxy=account.proxy,
            timezone=account.timezone,
            status=account.status,
            last_check=account.last_check or account.created_at,
            followers=account.followers,
            has_totp=bool(account.totp_secret_encrypted),
            has_session=bool(account.session_data),
            has_vmos_login=mobile_account and has_vmos_login and not failed_check,
            has_vmos_manual_login=bool(account.vmos_pad_code and account.vmos_manual_login_verified_at
                                       and not failed_check),
            vmos_login_state=login_state,
            vmos_login_error=(vmos_session_task.error_message if mobile_account and (failed_check or unavailable_check) else
                              vmos_login_task.error_message
                              if login_state == "failed" and vmos_login_task else None),
            vmos_login_checked_at=(vmos_session_task.finished_at if mobile_account and vmos_session_task else None),
            warmup_until=warmup_until(account),
            publish_via=account.publish_via,
            vmos_pad_code=account.vmos_pad_code,
            external_ref=account.external_ref,
        )
