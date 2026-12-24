"""Задача публикации (ТЗ 1.2 тип `posting`, ТЗ 3.1-3.3) и сканер расписания.

Здесь живёт всё, что делается вокруг браузера: расшифровка кредов, ведение
статусов публикации и аккаунта, обработка сбоев по таблице ТЗ 3.3, ротация
внутри группы и уведомления. Сам браузер — в `publisher.py`.

Включается флагом POSTING_ENABLED: пока он выключен, сканер только сообщает,
что публикации наступили, и ничего не трогает.
"""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from loguru import logger

from sqlalchemy import select, or_
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.crypto import decrypt
from app.core.logging import db_log
from app.db.base import SessionMaker
from app.db.models import (
    Account,
    AccountStatus,
    NotificationKind,
    Platform,
    Post,
    PostStatus,
    PublishVia,
    Video,
    VmosTask,
)
from app.services import rotation, tasks, warmup, warmup_activity
from app.services.notifications import notify
from app.services.creative_mining_audit import record_published_event
from app.services.publisher import (
    Account as PublisherAccount,
    ErrorKind,
    PublishError,
    PublishResult,
    publish,
    recent_post_urls,
    годная_сессия,
)
from app.services.storage import storage
from app.services import monitoring
from app.services.onboarding_network import publication_network_unavailable
from app.services.tasks import TerminalTaskError, enqueue, task
from app.services.pmp_publisher import publish as publish_pmp
from app.services.pmp_publisher import подтвердить as подтвердить_pmp
from app.services.tiktok_publisher import publish as publish_tiktok
from app.services.tiktok_publisher import подтвердить as подтвердить_tiktok
from app.services.tiktok_publisher import public_video_detail
from app.services.vmos_publisher import publish as publish_vmos, PhoneConnectionDeferred

MODULE = "posting"

# Публикатор на площадку. Таблицей, а не цепочкой условий: третья площадка
# добавляется одной строкой, а неизвестная останавливает задачу с внятной
# причиной вместо того, чтобы уехать в чужую форму входа.
#
# Подписи совпадают: (Account, Path, str) -> (PublishResult, dict).
# Обёртки не лишние: в таблице лежат не сами функции, а обращения к модульным
# переменным. Иначе таблица навсегда запомнила бы исходные функции, и подмена
# `posting.publish` в тестах перестала бы работать.
ПУБЛИКАТОРЫ = {
    (PublishVia.browser, Platform.instagram): lambda *доводы: publish(*доводы),
    (PublishVia.browser, Platform.tiktok): lambda *доводы: publish_tiktok(*доводы),
    # Вторая ветка доставки: публикует не браузер, а Postmypost официальным API
    # площадки. Публикатор один на обе площадки — разницу между ними держит
    # сам сервис. Ключ всё равно парный: так неизвестное сочетание
    # останавливает задачу, а не уезжает в чужой публикатор.
    (PublishVia.api, Platform.instagram): lambda *доводы: publish_pmp(*доводы),
    (PublishVia.api, Platform.tiktok): lambda *доводы: publish_pmp(*доводы),
    (PublishVia.vmos, Platform.tiktok): lambda *доводы: publish_vmos(*доводы),
    (PublishVia.vmos, Platform.instagram): lambda *доводы: publish_vmos(*доводы),
}


def _as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)

# ТЗ 3.3: таймаут — повтор через 5 минут, до трёх попыток.
RETRY_DELAYS = (300, 300, 300)

EMPTY_STATS = {"views": 0, "likes": 0, "comments": 0, "shares": 0}

# Что делать со сбоем — таблица из ТЗ 3.3.
# kind → (ставить ли аккаунт на паузу, банить ли, повторять ли)
#
# Пауза значит «этим аккаунтом нельзя работать, пока не вмешается человек».
# Ставить её надо ровно тогда, когда это правда: иначе она стоит дороже
# сбоя — очередь встаёт целиком, и вернуть её может только человек.
#
# `rejected` под это не подходит и паузу больше не ставит. Площадка не
# приняла ФАЙЛ — про аккаунт это не говорит ничего. 15.09.2026 `narezushki`
# сняли с линии из-за одного отклонённого ролика на 85 секунд, при живой
# сессии и рабочем прокси; днём раньше — из-за ролика на 244 секунды, и тот
# случай уже закрыт предполётной проверкой длины. Публикация в обоих случаях
# должна упасть сама, а аккаунт остаться в строю.
REACTIONS: dict[ErrorKind, tuple[bool, bool, bool]] = {
    ErrorKind.auth: (True, False, False),
    ErrorKind.challenge: (True, False, False),
    ErrorKind.banned: (False, True, False),
    ErrorKind.rejected: (False, False, False),
    ErrorKind.timeout: (False, False, True),
    ErrorKind.unknown: (False, False, True),
}


# Потолок длительности ролика у площадки. Больше — публикацию не примут.
#
# У Instagram здесь стояло 180 секунд, и это было **неверно**. Число взялось
# из разбора 14.09.2026: четырёхминутный ролик отклонили, мы потратили на него
# четыре попытки и поставили живой аккаунт на паузу. Отказ пришёл без указания
# причины, в дни, когда у нас ломалась модалка кадрирования и разваливались
# сессии, — и связь с длиной я предположил, а не установил.
#
# 17.09.2026 предположение опровергнуто на живых аккаунтах: через официальный
# API площадки опубликовались ролики на 191 и 242 секунды. Значит трёхминутный
# порог был нашей выдумкой, и из-за него 21 готовый ролик из 30 не выходил
# вовсе.
#
# Теперь здесь настоящие числа площадок: у Instagram Reels это 15 минут, у
# TikTok — 10. В настройки не выносим: подкрутить их «под себя» нельзя, можно
# только ошибиться — что однажды и вышло.
ПОТОЛОК_ДЛИТЕЛЬНОСТИ = {
    Platform.instagram: 900.0,
    Platform.tiktok: 600.0,
}

# Отдельно от потолка: за этим порогом ролик принимают, но раздают заметно
# хуже. Проверено на `narezushki` 09.09.2026 — 182 с дали 4 просмотра при
# 125–173 у роликов до двух минут. Не запрещаем, но предупреждаем.
ПОРОГ_ОХВАТА = 120.0


async def _defer_account_queue(session, post: Post, *, minutes: int,
                               allow_publishing: bool = False) -> bool:
    """Move a deferred post and the later posts on its account by one delta.

    This preserves the gaps the operator selected in the scheduler. Locking the
    account serializes overlapping worker attempts for posts on one phone.
    """
    await session.execute(select(Account.id).where(Account.id == post.account_id).with_for_update())
    await session.refresh(post)
    allowed = (PostStatus.scheduled, PostStatus.publishing) if allow_publishing else (PostStatus.scheduled,)
    if post.status not in allowed:
        return False
    now = datetime.now(UTC)
    old_time = post.scheduled_time
    if old_time.tzinfo is None:
        old_time = old_time.replace(tzinfo=UTC)
    if old_time > now:
        return False
    new_time = now + timedelta(minutes=minutes)
    shift = new_time - old_time
    following = list(await session.scalars(select(Post).where(
        Post.account_id == post.account_id,
        Post.id != post.id,
        Post.status == PostStatus.scheduled,
        Post.scheduled_time > post.scheduled_time,
    ).order_by(Post.scheduled_time, Post.id).with_for_update()))
    for item in following:
        item.scheduled_time += shift
    post.scheduled_time = new_time
    post.status = PostStatus.scheduled
    return True


async def _align_recovered_queue_after_delivery(session, post: Post) -> bool:
    """Keep restored intervals even when the phone finishes a post late."""
    connection = (post.stats_json or {}).get("phone_connectivity") or {}
    next_gap = connection.get("next_gap_seconds")
    if isinstance(next_gap, (int, float)) and next_gap > 0 and post.actual_time is not None:
        await session.execute(select(Account.id).where(Account.id == post.account_id).with_for_update())
        following = list(await session.scalars(select(Post).where(
            Post.account_id == post.account_id, Post.id != post.id,
            Post.status == PostStatus.scheduled, Post.scheduled_time > post.scheduled_time,
        ).order_by(Post.scheduled_time, Post.id).with_for_update()))
        if following:
            shift = _as_utc(post.actual_time) + timedelta(seconds=next_gap) - _as_utc(following[0].scheduled_time)
            if shift > timedelta(0):
                for item in following:item.scheduled_time += shift
                return True
    recovery = (post.stats_json or {}).get("queue_recovery") or {}
    raw = recovery.get("spacing_anchor_time") or recovery.get("original_scheduled_time")
    if not isinstance(raw, str) or post.actual_time is None:
        return False
    try:
        original = _as_utc(datetime.fromisoformat(raw))
    except ValueError:
        return False
    await session.execute(select(Account.id).where(Account.id == post.account_id).with_for_update())
    following = list(await session.scalars(select(Post).where(
        Post.account_id == post.account_id,
        Post.id != post.id,
        Post.status == PostStatus.scheduled,
        Post.scheduled_time > post.scheduled_time,
    ).order_by(Post.scheduled_time, Post.id).with_for_update()))
    if not following:
        return False
    next_recovery = (following[0].stats_json or {}).get("queue_recovery") or {}
    next_raw = next_recovery.get("original_scheduled_time")
    if not isinstance(next_raw, str) or next_recovery.get("release") != recovery.get("release"):
        return False
    try:
        gap = _as_utc(datetime.fromisoformat(next_raw)) - original
    except ValueError:
        return False
    shift = _as_utc(post.actual_time) + gap - _as_utc(following[0].scheduled_time)
    if gap.total_seconds() <= 0 or shift.total_seconds() <= 0:
        return False
    for item in following:
        item.scheduled_time += shift
    await db_log(session, "INFO", MODULE,
                 f"После позднего завершения публикации {post.id} очередь сдвинута "
                 f"на {shift.total_seconds():.0f} с; исходные интервалы сохранены",
                 account_id=post.account_id)
    return True


@task("posting", retry_delays=RETRY_DELAYS)
async def publish_post(post_id: int) -> None:
    async with SessionMaker() as session:
        post = await session.scalar(
            select(Post)
            .where(Post.id == post_id)
            .options(selectinload(Post.account), selectinload(Post.video))
        )
        if post is None:
            await db_log(session, "WARNING", MODULE, f"Публикация {post_id} не найдена")
            await session.commit()
            return

        # Идемпотентность: опубликованное второй раз не отправляем.
        if post.status is PostStatus.published:
            return

        account: Account = post.account
        video: Video = post.video
        from app.services.auto_creatives import require_flow_approval
        try:
            approval=await require_flow_approval(session, video)
            if isinstance(approval,dict) and approval.get('sourceAttribution'):
                from app.services.autopilot_actions import with_attribution
                post.caption=with_attribution(post.caption,approval['sourceAttribution'])
        except Exception:
            await _fail(session,post,"Ролик автопотока больше не проходит проверку или права на исходник отозваны")
            await session.commit()
            raise TerminalTaskError("автокреатив не прошёл проверку") from None
        if settings.vmos_only_publishing and (
            account.platform not in {Platform.tiktok, Platform.instagram}
            or account.publish_via is not PublishVia.vmos
            or not account.vmos_pad_code
        ):
            await _fail(
                session, post,
                "Публикация доступна через телефон VMOS. Привяжите телефон к TikTok или Instagram аккаунту и запланируйте пост заново.",
            )
            await session.commit()
            raise TerminalTaskError("способ публикации отключён на проде")
        if account.publish_via is PublishVia.vmos:
            # A delayed retry may wake after an operator has rescheduled or
            # stopped the post. Do not bypass that decision with the old task.
            if post.status in (PostStatus.failed, PostStatus.cancelled,
                               PostStatus.pending_review):
                return
            scheduled = post.scheduled_time
            if scheduled and scheduled.tzinfo is None:
                scheduled = scheduled.replace(tzinfo=UTC)
            if (post.status is PostStatus.scheduled
                    and scheduled and scheduled > datetime.now(UTC)):
                return
        if account.status in (AccountStatus.banned, AccountStatus.shadow_banned):
            await _fail(
                session, post, f"Аккаунт {account.login} заблокирован — публикация отменена"
            )
            await session.commit()
            raise TerminalTaskError("аккаунт заблокирован")

        if account.publish_via is PublishVia.vmos and publication_network_unavailable(account):
            post.error_message = "Публикации приостановлены: прокси телефона недоступен. Расписание сохранено."
            await session.commit()
            return

        # Пауза — это либо решение человека, либо наш собственный
        # предохранитель (мёртвая сессия, подозрение площадки). Публиковать
        # туда нельзя, а молча откладывать — прятать причину: публикация
        # висела бы в расписании, пока кто-нибудь не догадается посмотреть
        # статус аккаунта.
        if account.status in (AccountStatus.paused, AccountStatus.restricted):
            await _fail(
                session,
                post,
                f"Аккаунт {account.login} на паузе или ограничен — проверьте статус и поставьте публикацию заново",
            )
            await session.commit()
            raise TerminalTaskError("аккаунт на паузе")

        # Публикатор выбирается парой «способ доставки + площадка». Неизвестное
        # сочетание останавливаем здесь и с понятной причиной: без этого креды
        # ушли бы в чужую форму входа.
        способ = account.publish_via
        публикатор = ПУБЛИКАТОРЫ.get((способ, account.platform))
        if публикатор is None:
            название = (
                f"{getattr(способ, 'value', способ)}/"
                f"{getattr(account.platform, 'value', account.platform)}"
            )
            await _fail(
                session,
                post,
                f"Публикатор {название} ещё не готов — публикация отменена",
            )
            await session.commit()
            raise TerminalTaskError(f"публикатор {название} не готов")

        # Свежий аккаунт, у которого первое в жизни действие — загрузка
        # ролика, выглядит нетипично. Держим публикацию, пока он не сделает
        # несколько заходов: задача не проваливается, а возвращается к сроку.
        if not await warmup_activity.готов_публиковать(session, account):
            сеансов = await warmup_activity.сеансов_было(session, account.id)
            нужно = settings.warmup_sessions_before_post
            from app.services.vmos_tasks import has_current_login
            login_missing = способ is PublishVia.vmos and not await has_current_login(session, account)
            if not await _defer_account_queue(session, post, minutes=40):
                return
            prefix = "Ожидается вход в аккаунт:" if login_missing else "Ожидается прогрев:"
            first_deferral = not (post.error_message or "").startswith(prefix)
            post.error_message = ("Ожидается вход в аккаунт: вход на назначенной копии телефона не подтверждён. "
                                  "Откройте аккаунт на телефоне и завершите вход; затем смогут начаться прогрев и публикации."
                                  if login_missing else (
                f"Ожидается прогрев: {сеансов} из {нужно} завершённых заходов. "
                "Публикация и следующие посты аккаунта перенесены с сохранением интервалов; "
                "следующий срок указан в расписании."
            ))
            if first_deferral:
                await notify(
                    session, account.user_id, NotificationKind.warning,
                    "Публикация ожидает входа" if login_missing else "Публикация отложена до прогрева",
                    f"@{account.login}: {post.error_message}",
                    account_id=account.id, telegram=False,
                )
            await db_log(
                session,
                "INFO",
                MODULE,
                f"Публикация {post_id} отложена: {account.login} прогревался "
                f"{сеансов} раз из {нужно}",
            )
            await session.commit()
            return

        if способ is PublishVia.vmos:
            from app.services.vmos_submission_evidence import review_has_phone_priority
            if post.status is PostStatus.scheduled and await review_has_phone_priority(
                    session, account.vmos_pad_code, datetime.now(UTC)):
                post.error_message = "Сверяем уже отправленный ролик на этом телефоне. Новая отправка ожидает завершения проверки."
                await session.commit()
                return
            incomplete = (await session.execute(select(Post.id, VmosTask.error_code).join(
                VmosTask, VmosTask.post_id == Post.id).where(
                Post.account_id == account.id, Post.id != post.id,
                Post.status == PostStatus.pending_review,
                Post.scheduled_time < post.scheduled_time,
                VmosTask.error_code.in_(("SUBMISSION_INCOMPLETE", "DRAFT_SAVED_ONLY", "MUSIC_RIGHTS_CONFIRMATION_REQUIRED", "PUBLIC_URL_UNAVAILABLE")),
            ).limit(1))).first()
            if incomplete is not None:
                from app.services.publication_queue import hold_tail
                blocker = await session.get(Post, incomplete[0])
                await hold_tail(session, post, blocker, incomplete[1])
                await session.commit()
                return
            active_phone_task = await session.scalar(select(VmosTask.id).where(
                VmosTask.pad_code == account.vmos_pad_code,
                VmosTask.status.not_in(("success", "failed", "cancelled", "uncertain")),
            ).limit(1))
            if active_phone_task is not None:
                # Every operation shares one phone slot. Wait without moving
                # the queue or spending a publication attempt. Actual late
                # delivery is aligned once by the normal delivery handler.
                post.error_message = "Телефон занят другой задачей. Отправка ожидает освобождения; расписание сохранено."
                await session.commit()
                return
            outage = await session.scalar(select(VmosTask.finished_at).where(
                VmosTask.pad_code == account.vmos_pad_code,
                VmosTask.error_code == "SCREEN_UNAVAILABLE",
                VmosTask.finished_at > datetime.now(UTC) - timedelta(seconds=60),
            ).order_by(VmosTask.finished_at.desc()).limit(1))
            if outage is not None:
                await _wait_for_phone(session, post)
                await session.commit()
                return
            from app.services.vmos_tasks import has_current_login
            if not await has_current_login(session, account):
                if await _defer_account_queue(session, post, minutes=40):
                    post.error_message = "Ожидается подтверждение входа на телефоне. Очередь аккаунта сохраняет интервалы."
                    await session.commit()
                return

        # Длительность проверяем до браузера: ролик длиннее потолка площадка
        # не примет, и повторы его короче не сделают.
        потолок = ПОТОЛОК_ДЛИТЕЛЬНОСТИ.get(account.platform)
        if потолок and video.duration_sec and video.duration_sec > потолок:
            название = getattr(account.platform, "value", account.platform)
            await _fail(
                session,
                post,
                f"Ролик длиннее, чем принимает {название}: "
                f"{video.duration_sec:.0f} с при потолке {потолок:.0f} с. "
                f"Обрежьте его и поставьте заново.",
            )
            await session.commit()
            raise TerminalTaskError("ролик длиннее потолка площадки")

        if video.duration_sec and ПОРОГ_ОХВАТА < video.duration_sec <= (потолок or 0):
            await db_log(
                session,
                "WARNING",
                MODULE,
                f"Публикация {post_id}: ролик {video.duration_sec:.0f} с — длиннее "
                f"{ПОРОГ_ОХВАТА:.0f} с, площадка раздаёт такие заметно хуже",
                account_id=account.id,
            )

        if not video.processed_path or not storage.exists(video.processed_path):
            await _fail(session, post, "Смонтированный файл не найден — перезапустите монтаж")
            await session.commit()
            raise TerminalTaskError("нет смонтированного файла")

        post.status = PostStatus.publishing
        post.error_message = None
        post.attempts += 1
        if способ is PublishVia.vmos:
            # Если воркер погибнет после отправки задачи VMOS, но до записи её
            # номера, не ставим пост на автоматический повтор.
            post.external_ref = "vmos:dispatching"
        attempts = post.attempts
        caption = post.caption
        video_path = storage.path(video.processed_path)

        creds = PublisherAccount(
            id=str(account.id),
            login=account.login,
            password=decrypt(account.password_encrypted),
            totp_secret=decrypt(account.totp_secret_encrypted or "") or None,
            proxy=account.proxy,
            timezone=account.timezone,
            session_data=account.session_data,
            external_ref=account.external_ref,
            vmos_pad_code=account.vmos_pad_code,
            post_id=post.id,
        )
        account_id = account.id
        user_id = account.user_id
        from app.services.resource_activity import publication
        await publication(session,post,attempts)
        await session.commit()

    try:
        result, session_state = await публикатор(creds, video_path, caption)
    except Exception as raw:  # noqa: BLE001 — статус публикации важнее типа ошибки
        from app.services.resource_activity import publication
        async with SessionMaker() as usage_session:
            usage_post=await usage_session.get(Post,post_id)
            if usage_post:await publication(usage_session,usage_post,attempts,status='UNKNOWN',error_code='PUBLISH_RESULT_UNAVAILABLE')
            await usage_session.commit()
        # Ловим всё, а не только `PublishError`. Playwright бросает свои
        # исключения (`net::ERR_...`), и раньше они пролетали мимо: задача
        # уходила в ретраи и в конце сдавалась, а строка публикации навсегда
        # оставалась в статусе `publishing` — без времени, без причины.
        # 12.09.2026 так зависли 17 публикаций подряд на одном аккаунте:
        # сессии не было, вход шёл паролем, а `/accounts/login/` с этого
        # адреса отдаёт 429.
        error = (
            raw
            if isinstance(raw, PublishError)
            else PublishError(
                ErrorKind.rejected if способ is PublishVia.vmos else ErrorKind.unknown,
                "Результат отправки на телефон неизвестен. Проверьте TikTok перед повтором."
                if способ is PublishVia.vmos else str(raw),
            )
        )
        await _handle_error(post_id, account_id, user_id, error, attempts)
        return

    # Публичной страницы у ролика может ещё не быть: площадка приняла файл, но
    # держит его на проверке. Называть это «опубликовано» нельзя — 21.09.2026
    # `Juliana.Kate3` получил такую отметку на ролик, которого не было ни в
    # ленте, ни на профиле, и разбираться пришлось человеку.
    # Ссылка — доказательство публичного выхода. Даже если публикатор по ошибке
    # не выставил «ждёт проверки», пустой URL нельзя назвать опубликованным.
    вышло = bool(result.post_url) and not result.ждёт_проверки
    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        account = await session.get(Account, account_id)
        if post is not None:
            post.status = PostStatus.published if вышло else PostStatus.pending_review
            from app.services.resource_activity import publication
            await publication(session,post,attempts,status='SUCCEEDED' if вышло else 'PENDING_REVIEW')
            post.post_url = result.post_url
            # Номер публикации у доставщика: по нему подтверждение потом
            # спросит, вышел ли ролик. Без него оно искало бы ссылку в их
            # аналитике, а та отстаёт примерно на сутки.
            post.external_ref = result.внешний_id or post.external_ref
            post.actual_time = datetime.now(UTC)
            post.error_message = None
            post.stats_json = post.stats_json or dict(EMPTY_STATS)
            if not вышло and способ is PublishVia.vmos:
                mobile = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id))
                if mobile and mobile.error_code in {"SUBMISSION_INCOMPLETE", "DRAFT_SAVED_ONLY"}:
                    from app.services.vmos_publication_review import _state
                    _state(post, "submission_incomplete",
                           "Завершение отправки не подтверждено: ролик может оставаться в форме публикации или черновиках. "
                           "Проверьте телефон; повторная отправка остановлена.", datetime.now(UTC))
            await _align_recovered_queue_after_delivery(session, post)
        if account is not None:
            # Только годный снимок — см. `годная_сессия`.
            if годная_сессия(session_state):
                account.session_data = session_state
            account.last_check = datetime.now(UTC)
            # Прогрев закрывается по сроку, а не по первой публикации:
            # смысл в том, чтобы темп нарастал постепенно (ТЗ 6.4).
            await warmup.finish_if_ready(session, account)
        if вышло:
            if post is not None:
                await record_published_event(session, post)
            await notify(
                session,
                user_id,
                NotificationKind.success,
                "Публикация вышла",
                f"{creds.login}: {result.post_url or 'ссылка не определилась'}"
                + (" (подтверждено по профилю)" if result.recovered else ""),
                account_id=account_id,
            )
            await db_log(
                session, "INFO", MODULE,
                f"Публикация {post_id} опубликована: {result.post_url}",
                account_id=account_id,
            )
        else:
            incomplete = bool(post and (post.stats_json or {}).get("publication_confirmation", {}).get("state") == "submission_incomplete")
            ожидание = (
                f"Задача отправлена на телефон VMOS. Проверьте ролик в {'Instagram' if account.platform is Platform.instagram else 'TikTok'} "
                "и подтвердите ссылкой; успешная задача VMOS ещё не означает "
                "публичную публикацию."
                if способ is PublishVia.vmos else
                "Файл принят, но публичной страницы у ролика ещё нет — "
                "площадка держит его на проверке. Проверим сами и сообщим."
            )
            if incomplete:
                ожидание = post.error_message
            await notify(
                session,
                user_id,
                NotificationKind.warning if incomplete else NotificationKind.info,
                "Отправка ролика не завершена" if incomplete else "Ролик отправлен, ждём площадку",
                f"{creds.login}: {ожидание}",
                account_id=account_id,
            )
            await db_log(
                session, "INFO", MODULE,
                (f"Публикация {post_id}: отправка не завершена, нужна проверка телефона" if incomplete else
                 f"Публикация {post_id} отправлена, ждёт подтверждения площадки"),
                account_id=account_id,
            )
        await session.commit()


async def _handle_error(
    post_id: int, account_id, user_id, error: PublishError, attempts: int
) -> None:
    """Реакция на сбой по таблице ТЗ 3.3."""
    if isinstance(error, PhoneConnectionDeferred):
        async with SessionMaker() as session:
            await session.execute(select(Account.id).where(Account.id == account_id).with_for_update())
            post = await session.get(Post, post_id, with_for_update=True)
            if post is None or post.status != PostStatus.publishing or post.attempts != attempts:
                return
            # The publisher retains a task's post binding after staging. Such
            # an attempt can only enter reconciliation, never an upload retry.
            attached = await session.scalar(select(VmosTask.id).where(VmosTask.post_id == post_id).limit(1))
            if attached is not None:
                post.status = PostStatus.pending_review
                post.external_ref = f"vmos:{attached}"
                post.error_message = "Отправка требует сверки на телефоне перед повтором."
            else:
                if getattr(error, "waiting_for_resource", False):
                    # Reservation races preserve both dates and retry budget.
                    post.status = PostStatus.scheduled
                    post.error_message = "Телефон занят другой задачей. Отправка ожидает освобождения; расписание сохранено."
                else:
                    await _wait_for_phone(session, post, allow_publishing=True)
                post.attempts = max(0, post.attempts - 1)
                post.external_ref = None
            await db_log(session, "WARNING", MODULE, f"Публикация {post_id}: {error.message}",
                         account_id=account_id)
            await session.commit()
        return
    pause, ban, retryable = REACTIONS.get(error.kind, (False, False, True))
    give_up = not retryable or attempts >= settings.publish_max_attempts

    async with SessionMaker() as session:
        post = await session.get(Post, post_id)
        account = await session.get(Account, account_id)

        if post is not None:
            # A phone retry is a real schedule move: keep every later post on
            # this account at the same relative distance from the failed one.
            if not give_up and account is not None and account.publish_via is PublishVia.vmos:
                if not await _defer_account_queue(session, post, minutes=5, allow_publishing=True):
                    return
            else:
                post.status = PostStatus.failed if give_up else PostStatus.scheduled
            post.error_message = error.message

        if account is not None:
            if ban:
                account.status = AccountStatus.banned
                replacement, moved = await rotation.rotate(session, account)
                if replacement is not None:
                    await notify(
                        session, user_id, NotificationKind.warning,
                        "Аккаунт заблокирован, очередь перенесена",
                        f"{account.login} → {replacement.login}, публикаций: {moved}",
                        account_id=account_id,
                    )
                else:
                    await notify(
                        session, user_id, NotificationKind.error,
                        "Аккаунт заблокирован",
                        f"{account.login}: заменить некем — публикаций снято с "
                        f"расписания {moved}. Добавьте аккаунт в группу "
                        f"«{account.group_tag or 'без группы'}» и повторите их.",
                        account_id=account_id,
                    )
            elif pause:
                account.status = AccountStatus.paused
                await notify(
                    session, user_id, NotificationKind.error,
                    "Аккаунт на паузе",
                    f"{account.login}: {error.message}",
                    account_id=account_id,
                )

        if give_up and not ban and not pause:
            await notify(
                session, user_id, NotificationKind.error,
                "Публикация не удалась",
                f"Попыток: {attempts}. {error.message}",
                account_id=account_id,
            )

        await db_log(
            session, "ERROR", MODULE,
            f"Публикация {post_id}: {error.kind.value} — {error.message}",
            account_id=account_id,
        )
        await session.commit()

    if give_up:
        raise TerminalTaskError(error.message)
    # Повторяемая ошибка — пусть отработает механика ретраев из ТЗ 1.2.
    raise RuntimeError(error.message)


async def _wait_for_phone(session, post: Post, *, allow_publishing: bool = False) -> None:
    """One queue shift per outage probe; network retries have no post budget."""
    metadata = dict((post.stats_json or {}).get("phone_connectivity") or {})
    if "next_gap_seconds" not in metadata:
        next_time = await session.scalar(select(Post.scheduled_time).where(
            Post.account_id == post.account_id, Post.id != post.id,
            Post.status == PostStatus.scheduled, Post.scheduled_time > post.scheduled_time,
        ).order_by(Post.scheduled_time, Post.id).limit(1))
        if next_time is not None:
            metadata["next_gap_seconds"] = (_as_utc(next_time) - _as_utc(post.scheduled_time)).total_seconds()
    now = datetime.now(UTC).isoformat()
    metadata.update(first_failed_at=metadata.get("first_failed_at", now), last_failed_at=now,
                    failures=int(metadata.get("failures", 0)) + 1)
    await _defer_account_queue(session, post, minutes=1, allow_publishing=allow_publishing)
    metadata["next_probe_at"] = _as_utc(post.scheduled_time).isoformat()
    post.stats_json = {**(post.stats_json or {}), "phone_connectivity": metadata}
    post.error_message = "Ожидается связь с телефоном. Очередь перенесена с сохранением интервалов."


async def _fail(session, post: Post, message: str) -> None:
    post.status = PostStatus.failed
    post.error_message = message
    await db_log(session, "ERROR", MODULE, f"Публикация {post.id}: {message}")


# Сколько ждём, пока площадка выпустит принятый ролик. Дольше суток держать
# публикацию в подвешенном состоянии незачем: если за это время ролик не
# показался, человеку пора смотреть самому.
СРОК_ПОДТВЕРЖДЕНИЯ = timedelta(hours=24)

_IG_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_IG_EPOCH_MS = 1314220021721


def _instagram_identity(url: str) -> tuple[int, datetime] | None:
    """Идентификатор и время создания из короткого кода Instagram."""
    found = re.search(r"/(?:reel|p)/([A-Za-z0-9_-]+)", url)
    if not found:
        return None
    try:
        media_id = 0
        for char in found.group(1):
            media_id = media_id * 64 + _IG_ALPHABET.index(char)
        created = datetime.fromtimestamp(
            ((media_id >> 23) + _IG_EPOCH_MS) / 1000, UTC
        )
    except (ValueError, OverflowError, OSError):
        return None
    return media_id, created


def _instagram_candidate(
    urls: list[str], claimed: set[str], sent_at: datetime, baseline_code: str | None,
) -> str | None:
    """Сопоставить ровно один ещё не учтённый ролик с моментом отправки."""
    baseline = _instagram_identity(f"/reel/{baseline_code}") if baseline_code else None
    before = timedelta(minutes=10 if baseline else 5)
    after = timedelta(minutes=5)
    candidates = []
    for url in urls:
        identity = _instagram_identity(url)
        if url in claimed or identity is None:
            continue
        media_id, created = identity
        if baseline and media_id <= baseline[0]:
            continue
        if _as_utc(sent_at) - before <= created <= _as_utc(sent_at) + after:
            candidates.append(url)
    return candidates[0] if len(candidates) == 1 else None

# Кто умеет узнать судьбу публикации, застрявшей в `pending_review`. Ключ —
# пара, как и у публикаторов: спрашивать надо ту сторону, через которую
# выкладывали, иначе браузер пошёл бы искать ролик, который ушёл через API.
ПОДТВЕРЖДАЮЩИЕ = {
    (PublishVia.browser, Platform.tiktok): подтвердить_tiktok,
    (PublishVia.api, Platform.instagram): подтвердить_pmp,
    (PublishVia.api, Platform.tiktok): подтвердить_pmp,
}


async def confirm_pending_posts() -> None:
    """Добить публикации, застрявшие в `pending_review`.

    Файл площадка приняла, но публичной страницы у ролика тогда не было. Ждём
    её и спрашиваем снова: нашлась ссылка — публикация вышла; сутки прошли, а
    ролика так и нет — отказ с внятной причиной, а не вечное «ждём».

    До 21.09.2026 такие публикации объявлялись вышедшими сразу: `Juliana.Kate3`
    получил «опубликовано» на ролик, которого не было ни в ленте, ни на
    профиле, и разбираться пришлось человеку.
    """
    async with SessionMaker() as session:
        ждущие = list(
            await session.scalars(
                select(Post).where(Post.status == PostStatus.pending_review)
            )
        )
    if not ждущие:
        return

    # Аккаунты, у которых ролик так и не вышел. Приговор выносим один раз на
    # аккаунт и после обхода: протухнуть за один заход может сразу несколько
    # публикаций одного и того же аккаунта.
    не_выпустили: set = set()

    for post in ждущие:
        async with SessionMaker() as session:
            свежий = await session.get(Post, post.id)
            if свежий is None:
                continue
            account = await session.get(Account, свежий.account_id)
            if account is None:
                continue
            подтвердить = ПОДТВЕРЖДАЮЩИЕ.get((account.publish_via, account.platform))
            creds = PublisherAccount(
                id=str(account.id),
                login=account.login,
                password=decrypt(account.password_encrypted),
                totp_secret=decrypt(account.totp_secret_encrypted or "") or None,
                proxy=account.proxy,
                timezone=account.timezone,
                session_data=account.session_data,
                vmos_pad_code=account.vmos_pad_code,
            )
            номер_публикации = свежий.external_ref
            отправлено = свежий.actual_time or datetime.now(UTC)
            отправлено = отправлено if отправлено.tzinfo else отправлено.replace(tzinfo=UTC)
            user_id = account.user_id
            логин = account.login

        if (post.external_ref or "").startswith("vmos:"):
            if account.platform in (Platform.tiktok, Platform.instagram):
                from app.services.vmos_publication_review import review_post
                await review_post(post.id, public_probe=public_video_detail, respect_due=False)
                continue
            # A phone task without a URL has an unknown outcome. Time alone
            # cannot prove the post failed: TikTok may have published it while
            # the share-link UI failed. Keep it available for reconciliation.
            candidate_url = None
            task_started = task_finished = None
            async with SessionMaker() as session:
                свежий = await session.get(Post, post.id)
                mobile = await session.scalar(select(VmosTask).where(VmosTask.post_id == post.id))
                if mobile is not None:
                    candidate_url = (mobile.result_json or {}).get("candidate_url")
                    task_started = mobile.created_at
                    task_finished = mobile.finished_at
                if свежий is not None and свежий.status is PostStatus.pending_review:
                    failed = mobile is not None and mobile.status in {"failed", "cancelled"}
                    if failed:
                        свежий.status = PostStatus.failed
                        свежий.error_message = (
                            "Задача на телефоне не подтвердила публичный пост. "
                            f"Проверьте профиль {'Instagram' if account.platform is Platform.instagram else 'TikTok'}; если ролик виден, "
                            "подтвердите его ссылкой. Не повторяйте выкладку вслепую."
                        )
                        await session.commit()
            match = re.fullmatch(
                r"https://www\.tiktok\.com/@[A-Za-z0-9._]+/video/(\d{15,20})",
                candidate_url or "",
            )
            if match is not None and task_started is not None and task_finished is not None:
                detail = await asyncio.to_thread(public_video_detail, match.group(1), логин)
                if detail is not None:
                    canonical, public_caption, created_at = detail
                    same_caption = re.sub(r"\s+", " ", public_caption).strip() == re.sub(
                        r"\s+", " ", post.caption
                    ).strip()
                    in_window = (_as_utc(task_started) - timedelta(minutes=10)
                                 <= created_at <= _as_utc(task_finished) + timedelta(minutes=10))
                    if same_caption and in_window:
                        async with SessionMaker() as session:
                            свежий = await session.get(Post, post.id)
                            mobile = await session.scalar(select(VmosTask).where(
                                VmosTask.post_id == post.id,
                            ))
                            occupied = await session.scalar(select(Post.id).where(
                                Post.post_url == canonical, Post.id != post.id,
                            ))
                            if (свежий is not None and свежий.status is PostStatus.pending_review
                                    and mobile is not None and occupied is None):
                                свежий.status = PostStatus.published
                                свежий.post_url = canonical
                                свежий.error_message = None
                                mobile.status = "success"
                                mobile.phase = "public_url_verified"
                                mobile.error_code = mobile.error_message = None
                                mobile.result_json = {"post_url": canonical}
                                await record_published_event(session, свежий)
                                await notify(
                                    session, user_id, NotificationKind.success,
                                    "Публикация вышла",
                                    f"{логин}: {canonical} (подтверждено публичной страницей)",
                                    account_id=свежий.account_id,
                                )
                                await session.commit()
            continue

        if подтвердить is None:
            if (account.publish_via, account.platform) == (
                PublishVia.browser, Platform.instagram
            ):
                try:
                    ссылки = await recent_post_urls(creds)
                except Exception as e:  # noqa: BLE001 — чтение профиля может оборваться
                    logger.bind(module=MODULE).warning(
                        f"Подтверждение Instagram {post.id} не удалось: {e}"
                    )
                    ссылки = []
                async with SessionMaker() as session:
                    свежий = await session.get(Post, post.id)
                    if свежий is None or свежий.status is not PostStatus.pending_review:
                        continue
                    занятые = set(await session.scalars(
                        select(Post.post_url).where(
                            Post.account_id == свежий.account_id,
                            Post.post_url.is_not(None),
                        )
                    ))
                    ссылка = _instagram_candidate(
                        ссылки, занятые, отправлено, свежий.external_ref
                    )
                    if ссылка:
                        свежий.status = PostStatus.published
                        свежий.post_url = ссылка
                        свежий.error_message = None
                        await record_published_event(session, свежий)
                        await notify(
                            session, user_id, NotificationKind.success,
                            "Публикация вышла",
                            f"{логин}: {ссылка} (подтверждено по профилю)",
                            account_id=свежий.account_id,
                        )
                        await db_log(
                            session, "INFO", MODULE,
                            f"Публикация {post.id} найдена в профиле: {ссылка}",
                            account_id=свежий.account_id,
                        )
                    elif datetime.now(UTC) - отправлено > СРОК_ПОДТВЕРЖДЕНИЯ:
                        свежий.status = PostStatus.failed
                        свежий.error_message = (
                            "Не удалось подтвердить выход ролика за сутки. "
                            "Проверьте профиль площадки перед повтором: файл мог быть принят."
                        )
                        await notify(
                            session, user_id, NotificationKind.warning,
                            "Выход ролика не подтверждён",
                            f"{логин}: проверьте профиль площадки перед повтором публикации.",
                            account_id=свежий.account_id,
                        )
                        await db_log(
                            session, "WARNING", MODULE,
                            f"Публикация {post.id}: выход за сутки не подтверждён",
                            account_id=свежий.account_id,
                        )
                    await session.commit()
                continue
            continue

        try:
            ссылка, выпущен = await подтвердить(creds, номер_публикации)
        except Exception as e:  # noqa: BLE001 — фоновая задача не падает наружу
            logger.bind(module=MODULE).warning(f"Подтверждение {post.id} не удалось: {e}")
            continue

        async with SessionMaker() as session:
            свежий = await session.get(Post, post.id)
            if свежий is None or свежий.status is not PostStatus.pending_review:
                continue
            if выпущен:
                свежий.status = PostStatus.published
                свежий.post_url = ссылка or свежий.post_url
                await record_published_event(session, свежий)
                await notify(
                    session, user_id, NotificationKind.success,
                    "Публикация вышла",
                    f"{логин}: {ссылка or 'площадка выпустила ролик, ссылку получить не вышло'}",
                    account_id=свежий.account_id,
                )
                await db_log(
                    session, "INFO", MODULE,
                    f"Публикация {post.id} подтверждена площадкой: {ссылка}",
                    account_id=свежий.account_id,
                )
            elif datetime.now(UTC) - отправлено > СРОК_ПОДТВЕРЖДЕНИЯ:
                свежий.status = PostStatus.failed
                свежий.error_message = (
                    "Площадка приняла файл, но за сутки так и не выпустила ролик. "
                    "Посмотрите его в студии: он может лежать на проверке или быть скрыт."
                )
                await notify(
                    session, user_id, NotificationKind.error,
                    "Ролик так и не вышел",
                    f"{логин}: файл принят сутки назад, публичной страницы у ролика нет.",
                    account_id=свежий.account_id,
                )
                await db_log(
                    session, "ERROR", MODULE,
                    f"Публикация {post.id}: площадка не выпустила ролик за сутки",
                    account_id=свежий.account_id,
                )
                не_выпустили.add(свежий.account_id)
            await session.commit()

    # Череда невышедших роликов — признак того, что площадка режет аккаунт.
    # Судим сразу, а не ждём планового обхода раз в шесть часов: пока аккаунт
    # числится здоровым, он продолжает получать очередь и тратить её впустую.
    #
    # Браузер для приговора не нужен — он складывается из двух запросов к базе,
    # — поэтому считаем на месте, а не ставим задачу проверки.
    for account_id in не_выпустили:
        async with SessionMaker() as session:
            account = await session.get(Account, account_id)
            if account is None:
                continue
            # `лечить=False`: мы знаем ровно один признак и браузером не
            # ходили — объявлять по нему аккаунт здоровым не вправе.
            приговор = await monitoring.применить_приговор(
                session, account, account.user_id, лечить=False
            )
            if приговор:
                await db_log(
                    session, "WARNING", MODULE,
                    f"Аккаунт {account.login}: ролики не выходят — снят с расписания",
                    account_id=account.id,
                )
            await session.commit()


async def recover_stuck_posts(при_старте: bool = True) -> None:
    """Вернуть в очередь публикации, застрявшие в статусе `publishing`.

    Статус ставится перед заходом в браузер и снимается только по итогу
    попытки. Если процесс в этот момент умер — упал контейнер, вышло
    обновление, — публикация остаётся в этом статусе навсегда: сканер берёт
    только `scheduled`, и до неё уже никто не дойдёт.

    Два режима. **При старте** сбрасываем всё: выполняться ещё ничего не
    может, живую попытку не заденем. **Периодически** — только то, чья задача
    в этом процессе не крутится: иначе мы бы отбирали публикацию у самой себя
    посреди загрузки ролика.

    Периодический проход добавлен 13.09.2026. До него чинить зависшие мог
    только перезапуск, и 17 публикаций провисели полтора дня, хотя причина
    (мёртвая сессия аккаунта) была понятна с первой же попытки.

    Счётчик попыток не трогаем: оборванная попытка была настоящей, и
    бесконечно ходить по кругу публикация не должна.
    """
    async with SessionMaker() as session:
        stuck = list(
            await session.scalars(select(Post).where(Post.status == PostStatus.publishing))
        )
        if not при_старте:
            stuck = [p for p in stuck if not tasks.выполняется("posting", post_id=p.id)]
        if not stuck:
            return

        for post in stuck:
            if (post.external_ref or "").startswith("vmos:"):
                post.status = PostStatus.pending_review
                post.error_message = (
                    "Воркер прервался при отправке на телефон. Проверьте TikTok "
                    "и задачу VMOS перед повторной публикацией."
                )
            else:
                post.status = PostStatus.scheduled
        причина = "оборванные перезапуском" if при_старте else "брошенные без итога"
        await db_log(
            session,
            "WARNING",
            MODULE,
            f"Обработаны публикации, {причина}: "
            f"{', '.join(str(post.id) for post in stuck)}",
        )
        await session.commit()


async def scan_due_posts() -> None:
    """Периодическая джоба: забрать публикации, у которых наступило время."""
    now = datetime.now(UTC)
    network_reason = Account.classification_json["network_hold"]["reason"].as_string()
    async with SessionMaker() as session:
        from app.services.publication_queue import refresh_holds
        if settings.posting_enabled:
            await refresh_holds(session, now=now)
            await session.commit()
        due = list(
            await session.scalars(
                select(Post)
                .join(Account, Post.account_id == Account.id)
                .where(Post.status == PostStatus.scheduled, Post.scheduled_time <= now,
                       or_(network_reason.is_(None), network_reason != "DEVICE_PROXY_UNAVAILABLE"),
                       Post.stats_json['queue_hold']['blocker_id'].as_integer().is_(None))
                .order_by(Post.scheduled_time)
                .limit(50)
            )
        )

        if not due:
            return

        if not settings.posting_enabled:
            await db_log(
                session,
                "INFO",
                MODULE,
                f"Готовы к публикации: {len(due)} шт. Постинг выключен "
                f"(POSTING_ENABLED=false).",
            )
            await session.commit()
            return

    async with SessionMaker() as session:
        # Прогрев мог закончиться, пока сканер спал.
        await warmup.finish_ready_accounts(session)

        # Публикации идут по одной, поэтому плотное расписание неизбежно
        # накапливает отставание. Молча — плохо: это выглядит как «не
        # опубликовалось», хотя очередь просто длинная.
        oldest = min(_as_utc(post.scheduled_time) for post in due)
        lag = (now - oldest).total_seconds() / 60
        if lag > settings.queue_lag_warn_min:
            await db_log(
                session, "WARNING", MODULE,
                f"Очередь публикаций отстаёт на {lag:.0f} мин: "
                f"{len(due)} наступивших, выполняются по одной",
            )

        allowed: list[int] = []
        for post in due:
            account = await session.get(Account, post.account_id)
            if account is None:
                continue
            if publication_network_unavailable(account):
                continue
            if await warmup.allowed_now(session, account):
                allowed.append(post.id)
            else:
                await db_log(
                    session, "INFO", MODULE,
                    f"Аккаунт {account.login} на прогреве: дневной лимит публикаций "
                    f"исчерпан, публикация {post.id} подождёт",
                    account_id=account.id,
                )
        await session.commit()

    for post_id in allowed:
        await enqueue("posting", post_id=post_id)
