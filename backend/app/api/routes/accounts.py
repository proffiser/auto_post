"""Аккаунты площадок (ТЗ 1.3 /accounts)."""

import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from uuid import UUID
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Response, WebSocket, WebSocketDisconnect, status
from sqlalchemy import func, or_, select, text

from app.api.deps import CurrentUser, SessionDep, user_from_websocket
from app.core.config import settings
from app.core.crypto import encrypt
from app.core.errors import ApiError, Conflict, Invalid, NotFound
from app.core.logging import db_log
from loguru import logger
from app.db.models import Account, AccountProxyUsage, AccountStatus, Log, ManualLoginStatus, Platform, PublishVia, VmosTask
from app.services import cookies, manual_login, monitoring, proxies, proxy_check, vmos_tiktok, vmos_tasks
from app.services.vmos_cloud import VMOSCloudError
from app.services.device_capacity import phone_capacity
from app.schemas.accounts import (
    AccountCreate,
    AccountOut,
    AccountPatch,
    ProxyCheck,
    ProxyUsageCheck,
    SessionImport,
)
from app.schemas.common import Paginated

router = APIRouter(prefix="/accounts", tags=["accounts"])

VMOS_ACCOUNTS_PER_DEVICE = 3


@router.get("/vmos-devices")
async def list_vmos_devices(user: CurrentUser, session: SessionDep) -> list[dict]:
    """Return available VMOS phones and the number of bound accounts."""
    bindings = (await session.execute(select(
        Account.vmos_pad_code, Account.user_id, Account.platform, Account.login,
    ).where(Account.vmos_pad_code.is_not(None)))).all()
    by_pad: dict[str, list] = {}
    for row in bindings:
        by_pad.setdefault(row.vmos_pad_code, []).append(row)
    try:
        async with vmos_tiktok.client() as vmos:
            devices = await vmos.list_devices()
    except (VMOSCloudError, ValueError) as exc:
        raise ApiError(str(exc), "VMOS_DEVICE_LIST_ERROR", 502) from None
    result = []
    allowed = {code.strip() for code in settings.vmos_allowed_pad_codes.split(",") if code.strip()}
    for device in devices:
        pad_code = device.get("padCode")
        if not isinstance(pad_code, str) or not pad_code:
            continue
        if allowed and pad_code not in allowed:
            continue
        linked = by_pad.get(pad_code, [])
        if any(row.user_id != user.id for row in linked):
            continue
        try:
            cvm_status = int(device.get("cvmStatus"))
        except (TypeError, ValueError):
            cvm_status = None
        try:
            power_status = int(device.get("status"))
        except (TypeError, ValueError):
            power_status = None
        # VMOS reports 100 as normal, 102 as restarting and 104 as abnormal.
        # Its userPadList also returns `status` (0/1) for availability.
        device_status = (
            "error" if cvm_status in (104, 105, 109, 112) else
            "busy" if cvm_status in (101, 102, 103) else
            "offline" if power_status == 0 else
            "online" if power_status == 1 and cvm_status == 100 else
            "unknown"
        )
        result.append({
            "padCode": pad_code,
            "name": str(device.get("padName") or pad_code),
            "provider": "VMOS",
            "deviceType": "cloud",
            "model": str(device.get("displayName") or device.get("configName") or "") or None,
            "androidVersion": str(device.get("androidVersion") or "") or None,
            "status": device_status,
            "countryCode": device.get("countryCode") or None,
            "countryName": device.get("armCountryMsg") or None,
            "accountCount": len(linked),
            "capacity": phone_capacity(pad_code),
            "accounts": [{"username": f"@{row.login}",
                          "platform": row.platform.value} for row in linked],
        })
    return result


async def _validate_phone_capacity(session: SessionDep, user_id: UUID,
                                   pad_code: str | None,
                                   exclude_id: UUID | None = None) -> None:
    if not pad_code:
        return
    allowed = {code.strip() for code in settings.vmos_allowed_pad_codes.split(",") if code.strip()}
    if allowed and pad_code not in allowed:
        raise Invalid("Сейчас доступен только выбранный телефон VMOS", "VMOS_DEVICE_NOT_AVAILABLE")
    # Serialize assignments to the same phone in production. A count check
    # without this lock could let two concurrent requests claim the last slot.
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:pad))"),
                              {"pad": pad_code})
    query = select(Account.user_id).where(Account.vmos_pad_code == pad_code)
    if exclude_id is not None:
        query = query.where(Account.id != exclude_id)
    owners = list(await session.scalars(query))
    if any(owner != user_id for owner in owners):
        raise Conflict("Телефон закреплён за другим пользователем", "VMOS_DEVICE_OWNED_BY_OTHER")
    from app.db.onboarding_models import OnboardingDevice
    managed_device=await session.scalar(select(OnboardingDevice).where(OnboardingDevice.provider=="VMOS",OnboardingDevice.provider_ref==pad_code,OnboardingDevice.user_id==user_id))
    capacity=managed_device.account_capacity if managed_device else phone_capacity(pad_code)
    existing=await session.get(Account,exclude_id) if exclude_id else None
    if managed_device and (managed_device.geo_profile_id or managed_device.proxy_id) and (not existing or existing.vmos_pad_code!=pad_code):
        raise Conflict("Для этого устройства используйте совместимое назначение в Instagram onboarding", "ONBOARDING_PLACEMENT_REQUIRED")
    if len(owners) >= capacity:
        raise Conflict("На телефоне достигнут лимит аккаунтов", "VMOS_DEVICE_FULL")


async def _validate_shared_phone_proxy(session: SessionDep, pad_code: str | None,
                                       publish_via: PublishVia, proxy: str | None,
                                       exclude_id: UUID | None = None) -> None:
    if not pad_code or publish_via is not PublishVia.vmos or not proxy:
        return
    query = select(Account.proxy).where(
        Account.vmos_pad_code == pad_code,
        Account.publish_via == PublishVia.vmos,
        Account.proxy.is_not(None),
    )
    if exclude_id is not None:
        query = query.where(Account.id != exclude_id)
    other_proxies = list(await session.scalars(query))
    if any(other != proxy for other in other_proxies):
        raise Conflict("На этом телефоне уже используется другой прокси", "VMOS_PROXY_MISMATCH")


async def _proxy(raw: str | None) -> str | None:
    """Разобрать адрес прокси в любом ходовом формате (ТЗ 3.2).

    Хранить приводим к одному виду, чтобы браузер получал предсказуемую
    строку, а в списке аккаунтов было видно, что именно сохранилось.

    Если схему не указали, определяем её опытом. Провайдеры раздают строку
    `host:port:логин:пароль`, по которой не понять, HTTP это или SOCKS5, и
    молчаливый выбор http трижды оборачивался `ERR_TUNNEL_CONNECTION_FAILED`
    в момент публикации — ошибкой, по которой причину не угадать. Проба
    занимает секунду и стоит того.
    """
    try:
        каноничный = proxies.normalize(raw)
    except proxies.ProxyFormatError as e:
        raise Invalid(str(e), "INVALID_PROXY") from e

    if каноничный is None or "://" in (raw or ""):
        return каноничный

    определённый = await proxy_check.detect(raw or "")
    if определённый:
        if определённый != каноничный:
            logger.bind(module="accounts").info(
                f"Прокси: протокол определён как {определённый.split('://')[0]}"
            )
        return определённый

    # Не достучались — сохраняем как разобрали. Блокировать сохранение
    # из-за временно недоступного прокси неправильно: адрес может подняться.
    logger.bind(module="accounts").warning(
        "Прокси не ответил ни по SOCKS5, ни по HTTP — сохраняю как http"
    )
    return каноничный


async def _get_own(session: SessionDep, user_id: UUID, account_id: UUID) -> Account:
    account = await session.scalar(
        select(Account).where(Account.id == account_id, Account.user_id == user_id)
    )
    if account is None:
        raise NotFound("Аккаунт не найден")
    return account


def _remember_proxy(session: SessionDep, account: Account, proxy: str | None) -> None:
    fingerprint = proxies.fingerprint(proxy)
    if fingerprint:
        session.add(AccountProxyUsage(
            user_id=account.user_id,
            account_id=account.id,
            login=account.login,
            platform=account.platform.value,
            fingerprint=fingerprint,
            proxy_host=urlsplit(proxy).hostname if proxy else None,
        ))


@router.get("", response_model=Paginated[AccountOut])
async def list_accounts(
    user: CurrentUser,
    session: SessionDep,
    search: str = "",
    group: str = "all",
    status_filter: str = Query("all", alias="status"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=500),
) -> Paginated[AccountOut]:
    query = select(Account).where(Account.user_id == user.id)

    if search.strip():
        pattern = f"%{search.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(Account.login).like(pattern),
                func.lower(func.coalesce(Account.group_tag, "")).like(pattern),
            )
        )
    if group and group != "all":
        query = query.where(Account.group_tag == group)
    if status_filter and status_filter != "all":
        query = query.where(Account.status == status_filter)

    total = await session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (
        await session.scalars(
            query.order_by(Account.created_at.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
    ).all()

    vmos_accounts = [a for a in rows if a.publish_via is PublishVia.vmos and a.vmos_pad_code]
    completed_logins = set()
    verified_times = {}
    if vmos_accounts:
        completed = (await session.execute(
            select(VmosTask.account_id, VmosTask.pad_code,
                   func.max(func.coalesce(VmosTask.finished_at, VmosTask.created_at))).where(
                VmosTask.account_id.in_([a.id for a in vmos_accounts]),
                VmosTask.operation.in_(vmos_tasks.LOGIN_PROOF),
                VmosTask.status == "success",
            ).group_by(VmosTask.account_id, VmosTask.pad_code)
        )).all()
        completed_logins = {(id_, pad) for id_, pad, _ in completed}
        verified_times = {(id_, pad): checked_at for id_, pad, checked_at in completed}

    latest_login_tasks = {}
    latest_session_tasks = {}
    if vmos_accounts:
        tasks = (await session.scalars(select(VmosTask).where(
            VmosTask.account_id.in_([a.id for a in vmos_accounts]),
            VmosTask.operation.in_(("login", "login_email", "login_prepare")),
        ).order_by(VmosTask.created_at.desc()))).all()
        for task in tasks:
            latest_login_tasks.setdefault((task.account_id, task.pad_code), task)
        checks = (await session.scalars(select(VmosTask).where(
            VmosTask.account_id.in_([a.id for a in vmos_accounts]),
            VmosTask.operation == "session_check",
        ).order_by(VmosTask.created_at.desc()))).all()
        for task in checks:
            key = (task.account_id, task.pad_code)
            current = latest_session_tasks.get(key)
            if (current is None or current.error_code == "PHONE_CHECK_UNAVAILABLE"
                    and task.error_code != "PHONE_CHECK_UNAVAILABLE"):
                latest_session_tasks[key] = task

    return Paginated[AccountOut](
        items=[AccountOut.of(
            a,
            has_vmos_login=(a.id, a.vmos_pad_code) in completed_logins,
            vmos_login_task=latest_login_tasks.get((a.id, a.vmos_pad_code)),
            vmos_session_task=latest_session_tasks.get((a.id, a.vmos_pad_code)),
            vmos_login_verified_at=verified_times.get((a.id, a.vmos_pad_code)),
        ) for a in rows], total=total, page=page, per_page=per_page
    )


@router.get("/groups", response_model=list[str])
async def account_groups(user: CurrentUser, session: SessionDep) -> list[str]:
    rows = await session.scalars(
        select(Account.group_tag).where(Account.user_id == user.id).distinct()
    )
    return sorted({(g or "Без группы") for g in rows})


@router.post("/check-proxy")
async def check_proxy(payload: ProxyCheck, user: CurrentUser) -> dict:
    """Проверить адрес прокси до того, как привязать его к аккаунту.

    Отвечает не «жив или нет», а тем, что реально важно: по какому протоколу
    он отзывается и пускает ли через себя страницу входа Instagram. Оба вопроса
    решаются только опытом — молча угаданная схема и выжженный адрес уже
    стоили нам несуществующих «неверных паролей».
    """
    report = await proxy_check.inspect(payload.proxy)
    return report.as_dict()


@router.post("/proxy-usage")
async def proxy_usage(
    payload: ProxyUsageCheck, user: CurrentUser, session: SessionDep
) -> dict:
    """Подсказать, где у пользователя уже указан тот же прокси; не блокировать выбор."""
    try:
        key = proxies.identity(payload.proxy)
    except proxies.ProxyFormatError as e:
        raise Invalid(str(e), "INVALID_PROXY") from e
    if key is None:
        return {"accounts": []}
    accounts = await session.scalars(
        select(Account).where(Account.user_id == user.id, Account.proxy.is_not(None))
    )
    matches = {}
    for account in accounts:
        if account.id != payload.account_id and proxies.identity(account.proxy) == key:
            matches[account.id] = {
                "id": str(account.id), "username": f"@{account.login}",
                "platform": account.platform.value, "current": True,
            }
    history = await session.scalars(select(AccountProxyUsage).where(
        AccountProxyUsage.user_id == user.id,
        AccountProxyUsage.fingerprint == proxies.fingerprint(payload.proxy),
    ))
    for used in history:
        if used.account_id != payload.account_id and used.account_id not in matches:
            matches[used.account_id] = {
                "id": str(used.account_id), "username": f"@{used.login}",
                "platform": used.platform, "current": False,
            }
    return {"accounts": list(matches.values())}


@router.post("", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
async def create_account(
    payload: AccountCreate, user: CurrentUser, session: SessionDep
) -> AccountOut:
    pad_code = (payload.vmos_pad_code or "").strip() or None
    publish_via = payload.publish_via
    if settings.vmos_only_publishing:
        if payload.platform not in {Platform.tiktok, Platform.instagram}:
            raise Invalid("Выберите TikTok или Instagram и телефон VMOS.", "VMOS_ONLY_PUBLISHING")
        # A tab opened before the rollout can still send the old browser value
        # while explicitly selecting a phone. The phone makes the intent clear.
        if publish_via is PublishVia.browser and pad_code:
            publish_via = PublishVia.vmos
        elif publish_via is not PublishVia.vmos:
            raise Invalid("Выберите телефон VMOS для аккаунта", "VMOS_DEVICE_REQUIRED")
    if publish_via is PublishVia.api:
        raise Invalid("Сейчас доступна только публикация через браузер", "BROWSER_PUBLISHING_ONLY")
    if publish_via is PublishVia.vmos and not settings.vmos_publishing_enabled:
        raise Invalid("Публикация через VMOS ещё не включена", "VMOS_PUBLISHING_DISABLED")
    if publish_via is PublishVia.vmos and (payload.platform not in {Platform.tiktok, Platform.instagram} or not pad_code):
        raise Invalid("Для публикации через VMOS укажите TikTok или Instagram и ID телефона", "VMOS_DEVICE_REQUIRED")
    login = payload.username.strip().lstrip("@")
    if not login:
        raise Conflict("Укажите логин аккаунта", "INVALID_LOGIN")

    taken = await session.scalar(
        select(Account.id).where(
            Account.user_id == user.id,
            func.lower(Account.login) == login.lower(),
            Account.platform == payload.platform,
        )
    )
    if taken:
        raise Conflict("Аккаунт с таким логином уже добавлен", "ACCOUNT_EXISTS")

    await _validate_phone_capacity(session, user.id, pad_code)
    normalized_proxy = await _proxy(payload.proxy)
    await _validate_shared_phone_proxy(session, pad_code, publish_via,
                                       normalized_proxy)

    account = Account(
        user_id=user.id,
        platform=payload.platform,
        login=login,
        mailbox_email=str(payload.mailbox_email).strip().lower() if payload.mailbox_email else None,
        password_encrypted=encrypt(payload.password),
        totp_secret_encrypted=encrypt(payload.totp_secret) if payload.totp_secret else None,
        proxy=normalized_proxy,
        group_tag=payload.group_tag.strip() or None,
        classification_json=payload.classification.model_dump(mode="json"),
        publish_via=publish_via,
        vmos_pad_code=pad_code,
        external_ref=(payload.external_ref or "").strip() or None,
        timezone=(payload.timezone or "").strip() or None,
        # Новый аккаунт сначала прогревается — вход проверит Фаза 3/4.
        status=AccountStatus.warming_up,
        last_check=datetime.now(UTC),
    )
    session.add(account)
    await session.flush()
    _remember_proxy(session, account, account.proxy)
    await session.commit()
    return AccountOut.of(account)


@router.patch("/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: UUID, payload: AccountPatch, user: CurrentUser, session: SessionDep
) -> AccountOut:
    account = await _get_own(session, user.id, account_id)

    # Смотрим, какие поля пришли в запросе, а не какие оказались непустыми:
    # `null` в PATCH означает «очистить», и отличить его от «поле не прислали»
    # можно только так. Иначе прокси и 2FA нельзя было бы снять — значение
    # молча оставалось бы прежним.
    provided = payload.model_fields_set

    from app.db.onboarding_models import InstagramAccount
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    onboarding=await session.get(InstagramAccount,account.id) or await session.get(TikTokOnboardingAccount,account.id)
    if onboarding:
        changed=(provided & {"password","totp_secret","timezone"}
                 or "vmos_pad_code" in provided and payload.vmos_pad_code!=account.vmos_pad_code
                 or "proxy" in provided and payload.proxy!=account.proxy
                 or "publish_via" in provided and payload.publish_via!=PublishVia.vmos)
        if changed:raise Conflict("Изменяйте GEO, привязки и секреты в Instagram onboarding", "ONBOARDING_MANAGED_ACCOUNT")
        if payload.classification and "geo_country" in payload.classification.model_fields_set and payload.classification.geo_country!=onboarding.account_geo_country:
            raise Conflict("Изменяйте GEO в Instagram onboarding", "ONBOARDING_MANAGED_ACCOUNT")
        if payload.status==AccountStatus.active and onboarding.status!="READY":
            raise Conflict("Сначала завершите проверку сессии в onboarding", "ONBOARDING_NOT_READY")

    if "group_tag" in provided:
        account.group_tag = (payload.group_tag or "").strip() or None
    if "classification" in provided and payload.classification is not None:
        account.classification_json = {
            **(account.classification_json or {}),
            **payload.classification.model_dump(exclude_unset=True, mode="json"),
        }
    if "proxy" in provided:
        новый = await _proxy(payload.proxy)
        # Прокси сменился — прежний пояс к нему не относится. Стираем, чтобы
        # проверка выяснила его заново: пояс от старого адреса хуже, чем
        # выбранный по хешу, потому что выглядит осмысленным и не является им.
        if новый != account.proxy and "timezone" not in provided:
            account.timezone = None
        if новый != account.proxy:
            _remember_proxy(session, account, account.proxy)
            _remember_proxy(session, account, новый)
            classification = dict(account.classification_json or {})
            supplied = payload.classification.model_fields_set if payload.classification else set()
            if "external_ip" not in supplied:
                classification["external_ip"] = None
            if "proxy_id" not in supplied:
                classification["proxy_id"] = None
            account.classification_json = classification
        account.proxy = новый
    if "status" in provided and payload.status is not None:
        account.status = payload.status
    if "password" in provided and payload.password:
        account.password_encrypted = encrypt(payload.password)
    if "mailbox_email" in provided:
        account.mailbox_email = str(payload.mailbox_email).strip().lower() if payload.mailbox_email else None
    if "totp_secret" in provided:
        secret = (payload.totp_secret or "").strip()
        account.totp_secret_encrypted = encrypt(secret) if secret else None
    if "publish_via" in provided and payload.publish_via is not None:
        if settings.vmos_only_publishing and payload.publish_via is not PublishVia.vmos and payload.publish_via is not account.publish_via:
            raise Invalid("Сейчас публикация доступна только через телефон VMOS", "VMOS_ONLY_PUBLISHING")
        if payload.publish_via is PublishVia.api:
            raise Invalid("Сейчас доступна только публикация через браузер", "BROWSER_PUBLISHING_ONLY")
        if payload.publish_via is PublishVia.vmos and not settings.vmos_publishing_enabled:
            raise Invalid("Публикация через VMOS ещё не включена", "VMOS_PUBLISHING_DISABLED")
        account.publish_via = payload.publish_via
    if "vmos_pad_code" in provided:
        if account.vmos_pad_code != ((payload.vmos_pad_code or "").strip() or None):
            account.vmos_manual_login_verified_at = None
            account.vmos_android_user_id = None
        account.vmos_pad_code = (payload.vmos_pad_code or "").strip() or None
    if account.publish_via is PublishVia.vmos:
        if not account.vmos_pad_code or (account.platform not in {Platform.tiktok, Platform.instagram}
                                         and {"publish_via", "vmos_pad_code"} & provided):
            raise Invalid("Для публикации через VMOS укажите TikTok или Instagram и ID телефона", "VMOS_DEVICE_REQUIRED")
    await _validate_phone_capacity(session, user.id, account.vmos_pad_code,
                                   exclude_id=account.id)
    await _validate_shared_phone_proxy(session, account.vmos_pad_code,
                                       account.publish_via, account.proxy,
                                       exclude_id=account.id)
    if "external_ref" in provided:
        account.external_ref = (payload.external_ref or "").strip() or None
    if "timezone" in provided:
        account.timezone = (payload.timezone or "").strip() or None

    await session.commit()
    return AccountOut.of(account)


# Почему подсказка именно про httpOnly. 27.09.2026 купленный набор пришёл без
# `sessionid`, и у всех пяти кук в нём стояло `httpOnly: false` — выгрузка
# содержала только не-httpOnly куки. А `sessionid` помечена httpOnly, и часть
# расширений её попросту не показывает. То есть «её нет» почти всегда значит «её
# не выгрузили», и человеку полезнее услышать, где искать, а не «вход не
# завершился».
ПОДСКАЗКА_HTTPONLY = (
    "Она помечена httpOnly, и часть расширений её не выгружает. Возьмите строку "
    "Cookie из вкладки сети (F12 → запрос к площадке → Request Headers) или "
    "файл cookies.txt."
)


@router.put("/{account_id}/session", response_model=AccountOut)
async def import_session(
    account_id: UUID, payload: SessionImport, user: CurrentUser, session: SessionDep
) -> AccountOut:
    """Положить аккаунту готовую сессию — снятую ручным входом или купленную.

    Нужно, когда площадка не пускает бота на форму входа. Публикатор и так
    сначала проверяет живую сессию и открывает форму только если её нет
    (`publisher.login`), поэтому с готовыми куками вход не понадобится вовсе.

    Принимаем куки в любом ходовом виде — разбором занят `services.cookies`.
    Продавец аккаунта отдаёт то, чем пользуется сам, и заставлять человека
    переделывать это руками незачем.

    Обязательные куки спрашиваем по площадке: у TikTok нет `ds_user_id`, и
    раньше его тиктоковская сессия отвергалась как неполная, хотя была цела.

    Аккаунт при этом снимается с паузы: на паузу его ставит как раз неудачный
    вход, а причина только что устранена.
    """
    account = await _get_own(session, user.id, account_id)

    try:
        куки = cookies.привести(payload.cookies, account.platform)
    except cookies.ФорматНеПонят as e:
        raise Invalid(str(e), "BAD_COOKIES") from e

    # Задвоенную куку браузеру отдавать нельзя: он молча оставит последнюю
    # запись, а в купленных наборах последняя как раз и бывает описка.
    двойные = cookies.повторы(куки)
    куки = cookies.без_повторов(куки)

    нехватка = cookies.нехватка(куки, account.platform)
    if нехватка:
        raise Invalid(
            f"В сессии нет обязательных куки: {', '.join(нехватка)}. "
            + (ПОДСКАЗКА_HTTPONLY if cookies.КЛЮЧЕВАЯ_КУКА in нехватка else "Похоже, вход не завершился."),
            "INCOMPLETE_SESSION",
        )

    account.session_data = {"cookies": куки}
    if account.status is AccountStatus.paused:
        account.status = AccountStatus.warming_up
    account.last_check = datetime.now(UTC)
    await db_log(
        session,
        "INFO",
        "accounts",
        f"{account.login}: загружена сессия из браузера ({len(куки)} куки)"
        + (f", повторы отброшены: {', '.join(двойные)}" if двойные else ""),
        account_id=account.id,
    )
    await session.commit()
    return AccountOut.of(account)


# ── Ручной вход ─────────────────────────────────────────────────────────────
#
# Автоматический вход возможен не всегда: страница входа с датацентрового
# адреса отвечает 429, сессия перестаёт приниматься, площадка просит
# подтверждение. Тогда человек входит сам — в браузере, который поднимается на
# сервере и показывается ему через VNC. Подробности в `services/manual_login`.


def _вид_заявки(заявка) -> dict:
    """Заявка для интерфейса. Пароль отдаём только пока сеанс живой."""
    return {
        "id": заявка.id,
        "status": заявка.status.value,
        "message": заявка.message,
        "vncPort": заявка.vnc_port,
        "vncPassword": заявка.vnc_password,
        "expiresAt": заявка.expires_at.isoformat() if заявка.expires_at else None,
        "createdAt": заявка.created_at.isoformat() if заявка.created_at else None,
    }


@router.post("/{account_id}/manual-login")
async def start_manual_login(
    account_id: UUID, user: CurrentUser, session: SessionDep
) -> dict:
    """Запросить ручной вход. Браузер поднимет воркер, ответ придёт статусом."""
    account = await _get_own(session, user.id, account_id)
    from app.db.onboarding_models import InstagramAccount
    from app.db.tiktok_onboarding_models import TikTokOnboardingAccount
    if await session.get(InstagramAccount,account.id) or await session.get(TikTokOnboardingAccount,account.id):
        raise Conflict("Откройте назначенный клон через Instagram onboarding", "ONBOARDING_DEVICE_LOGIN_REQUIRED")
    заявка = await manual_login.запросить(session, account, user.id)
    return _вид_заявки(заявка)


@router.get("/{account_id}/manual-login")
async def manual_login_status(
    account_id: UUID, user: CurrentUser, session: SessionDep
) -> dict:
    """Что сейчас с ручным входом этого аккаунта."""
    await _get_own(session, user.id, account_id)
    заявка = await manual_login.текущая(session, account_id)
    if заявка is None:
        return {"status": "none"}
    return _вид_заявки(заявка)


@router.delete("/{account_id}/manual-login", status_code=status.HTTP_204_NO_CONTENT)
async def stop_manual_login(
    account_id: UUID, user: CurrentUser, session: SessionDep
) -> Response:
    """Закрыть сеанс, не дожидаясь срока."""
    await _get_own(session, user.id, account_id)
    заявка = await manual_login.текущая(session, account_id)
    if заявка is not None:
        await manual_login.отменить(session, заявка)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.websocket("/{account_id}/manual-login/stream")
async def manual_login_stream(websocket: WebSocket, account_id: UUID) -> None:
    """Труба между noVNC в браузере человека и x11vnc на сервере.

    Свой проброс, а не websockify рядом: так авторизация остаётся нашей —
    к чужому экрану не подключиться, не войдя в AutoPost. Плюс одним
    процессом в контейнере меньше.

    Порт VNC наружу не опубликован; сюда ходят только по сети compose.
    """
    from app.db.base import SessionMaker

    # Проверяем ДО `accept`: иначе рукопожатие состоялось бы и у чужого, а
    # закрытие после него клиент видит как разрыв, а не как отказ в доступе.
    async with SessionMaker() as session:
        user = await user_from_websocket(websocket, session)
        if user is None:
            await websocket.close(code=4401, reason="Нужен вход в AutoPost")
            return
        account = await session.scalar(
            select(Account).where(Account.id == account_id, Account.user_id == user.id)
        )
        if account is None:
            await websocket.close(code=4404, reason="Аккаунт не найден")
            return
        заявка = await manual_login.текущая(session, account_id)
        if заявка is None or заявка.status is not ManualLoginStatus.ready:
            await websocket.close(code=4409, reason="Сеанс ручного входа не готов")
            return
        порт = заявка.vnc_port or manual_login.ПОРТ_VNC

    # noVNC просит подпротокол `binary`; без него часть клиентов не стартует.
    await websocket.accept(subprotocol="binary")

    try:
        reader, writer = await asyncio.open_connection(settings.manual_login_host, порт)
    except OSError as e:
        await websocket.close(code=4503, reason=f"VNC недоступен: {e}")
        return

    async def из_браузера() -> None:
        try:
            while True:
                данные = await websocket.receive_bytes()
                writer.write(данные)
                await writer.drain()
        except (WebSocketDisconnect, RuntimeError):
            pass

    async def в_браузер() -> None:
        try:
            while True:
                кусок = await reader.read(65536)
                if not кусок:
                    break
                await websocket.send_bytes(кусок)
        except (WebSocketDisconnect, RuntimeError):
            pass

    # Как только одна сторона отвалилась, вторую тоже гасим: полуоткрытая
    # труба держала бы соединение с x11vnc до самого конца сеанса.
    задачи = [asyncio.create_task(из_браузера()), asyncio.create_task(в_браузер())]
    try:
        await asyncio.wait(задачи, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for задача in задачи:
            задача.cancel()
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()
        with suppress(Exception):
            await websocket.close()


@router.delete("/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(account_id: UUID, user: CurrentUser, session: SessionDep) -> Response:
    account = await _get_own(session, user.id, account_id)
    _remember_proxy(session, account, account.proxy)
    await session.delete(account)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{account_id}/check", response_model=AccountOut)
async def check_account(account_id: UUID, user: CurrentUser, session: SessionDep) -> AccountOut:
    """Проверка живости сессии по кнопке (ТЗ 4.1).

    Для VMOS сверяет точный профиль на телефоне; остальные аккаунты проверяет
    существующим браузерным маршрутом. Результат сохраняется на сервере.
    """
    account = await _get_own(session, user.id, account_id)
    if account.platform in {Platform.tiktok, Platform.instagram} and account.publish_via is PublishVia.vmos:
        try:
            phone_check = await vmos_tasks.check_phone_account(account.id)
        except VMOSCloudError as exc:
            raise Conflict(str(exc), "VMOS_DEVICE_BUSY") from None
        await session.refresh(account)
        if phone_check.error_code == "PHONE_CHECK_UNAVAILABLE":
            meaningful_check = await session.scalar(select(VmosTask).where(
                VmosTask.account_id == account.id,
                VmosTask.pad_code == account.vmos_pad_code,
                VmosTask.operation == "session_check",
                or_(VmosTask.error_code.is_(None), VmosTask.error_code != "PHONE_CHECK_UNAVAILABLE"),
            ).order_by(VmosTask.created_at.desc()).limit(1))
            if meaningful_check is not None:
                phone_check = meaningful_check
        latest_proof = await session.scalar(select(func.max(func.coalesce(
            VmosTask.finished_at, VmosTask.created_at))).where(
                VmosTask.account_id == account.id,
                VmosTask.pad_code == account.vmos_pad_code,
                VmosTask.operation.in_(vmos_tasks.LOGIN_PROOF),
                VmosTask.status == "success",
            ))
        return AccountOut.of(
            account,
            has_vmos_login=latest_proof is not None,
            vmos_session_task=phone_check,
            vmos_login_verified_at=latest_proof,
        )
    if not settings.monitoring_enabled:
        raise Conflict(
            "Проверка аккаунтов выключена: включите MONITORING_ENABLED на сервере",
            "MONITORING_DISABLED",
        )

    начало = datetime.now(UTC)
    try:
        await monitoring.check_account_task(str(account.id))
    except Exception as e:  # noqa: BLE001 — наружу уходит понятный текст
        raise ApiError(f"Проверка не завершилась: {e}", "CHECK_FAILED", 502) from e

    await session.refresh(account)
    if account.status is AccountStatus.banned:
        raise ApiError(
            f"{account.login}: площадка сообщает, что аккаунт заблокирован",
            "ACCOUNT_BANNED",
            409,
        )
    if account.status is AccountStatus.paused:
        raise ApiError(
            f"{account.login}: войти не удалось, аккаунт поставлен на паузу",
            "ACCOUNT_PAUSED",
            409,
        )

    # Мёртвая сессия аккаунт с линии больше не снимает — и по статусу её
    # теперь не видно. Но человек нажал «Проверить» именно чтобы узнать,
    # и ответ «всё хорошо» был бы неправдой. Берём вердикт из журнала:
    # проверка пишет туда причину той же транзакцией.
    беда = await session.scalar(
        select(Log.message)
        .where(
            Log.account_id == account.id,
            Log.module == "health_check",
            Log.level == "ERROR",
            Log.timestamp >= начало,
        )
        .order_by(Log.id.desc())
        .limit(1)
    )
    if беда:
        raise ApiError(
            f"{account.login}: {беда.split('—')[-1].strip()}. "
            f"Аккаунт оставлен в работе — нажмите «Войти вручную».",
            "SESSION_DEAD",
            409,
        )
    return AccountOut.of(account)
