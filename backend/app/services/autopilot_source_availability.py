"""Bound provider access failures without blocking already available source files."""
from datetime import datetime,UTC,timedelta
from sqlalchemy import select
from app.db.models import ImportJob,ImportStatus,MediaAsset,utcnow
from app.services.autopilot_config import state,update_state


def moment(value):
    try:
        at=datetime.fromisoformat(value)
        return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
    except (TypeError,ValueError):return None


async def discovery_blocked(session,flow):
    """An unresolved file-access exception must not buy another metadata pool.

    Call after advancing available files: this only holds new discovery and
    never pauses publishing, rendering or local/cache recovery.
    """
    from app.db.autopilot_models import AutoCreativeException
    issue=await session.scalar(select(AutoCreativeException).where(
        AutoCreativeException.flow_id==flow.id,AutoCreativeException.item_id.is_(None),
        AutoCreativeException.error_code=='SOURCE_PROVIDER_ACCESS_REQUIRED',
        AutoCreativeException.status=='OPEN'))
    if issue is None:return False
    if not (issue.metadata_json or {}).get('discoveryBlocked'):
        issue.metadata_json={**(issue.metadata_json or {}),'discoveryBlocked':True}
        issue.user_message='Не удаётся получить исходные видеофайлы. Новый поиск и AI-анализ кандидатов остановлены; доступные файлы продолжают обрабатываться.'
        issue.recommended_action='Восстановить разрешённый доступ к источнику или добавить запись игры в исходники потока'
        from app.services.autopilot_orchestrator import event
        event(flow,'Новый поиск остановлен: сначала нужен доступный видеофайл. Сохранённые материалы продолжают обрабатываться.')
    return True


async def defer_acquisition(session,flow,candidate):
    if candidate.provider!='youtube':return False
    until=moment(state(flow).get('youtubeDownloadUnavailableUntil'))
    if not until or until<=utcnow():return False
    # Cached/imported files remain usable through the SAME gate and rights
    # checks. A cooldown is never permission to bypass source validation.
    from app.services.auto_creative_sources import cached_import_asset
    return await cached_import_asset(session,flow.user_id,candidate.url) is None


async def provider_challenged(session,flow):
    from app.services.autopilot_exceptions import report
    now=utcnow();until=moment(state(flow).get('youtubeDownloadUnavailableUntil'))
    if not until or until<=now:
        update_state(flow,youtubeDownloadBlockedAt=now.isoformat(),
            youtubeDownloadUnavailableUntil=(now+timedelta(minutes=15)).isoformat())
    await report(session,flow,'SOURCE_PROVIDER_ACCESS_REQUIRED',
        'YouTube временно ограничил автоматическое получение файлов. Доступные исходники продолжают обрабатываться.',
        category='SOURCE',severity='BLOCKING',retry=False,
        action='Проверить доступ к источнику. Nerra повторит получение позже; можно использовать разрешённые материалы из хранилища')


async def proxy_unavailable(session,flow,code):
    """One provider-level exception; cached files and other providers still work."""
    from app.services.autopilot_exceptions import report
    now=utcnow();until=moment(state(flow).get('youtubeDownloadUnavailableUntil'))
    if not until or until<=now:
        update_state(flow,youtubeDownloadBlockedAt=now.isoformat(),
            youtubeDownloadUnavailableUntil=(now+timedelta(minutes=15)).isoformat())
    message=('Подключение для получения исходников настроено неверно.' if code=='SOURCE_PROXY_INVALID'
        else 'Подключение для получения исходников сейчас недоступно.')
    await report(session,flow,'SOURCE_PROVIDER_ACCESS_REQUIRED',
        message+' Доступные файлы продолжают обрабатываться.',category='SOURCE',severity='BLOCKING',retry=False,
        action='Проверить подключение сервера к источникам. Уже сохранённые материалы доступны')


async def session_unavailable(session,flow):
    from app.services.autopilot_exceptions import report
    now=utcnow()
    update_state(flow,youtubeDownloadBlockedAt=now.isoformat(),
        youtubeDownloadUnavailableUntil=(now+timedelta(minutes=15)).isoformat())
    await report(session,flow,'SOURCE_PROVIDER_ACCESS_REQUIRED',
        'Сеанс YouTube для получения исходников требует повторного входа. Новый поиск остановлен; сохранённые ролики доступны.',
        category='SOURCE',severity='BLOCKING',retry=False,
        action='Выполнить повторный вход в подключение YouTube для исходников')


async def provider_recovered(session,flow,imported):
    if imported.provider!='youtube' or imported.status!=ImportStatus.ready:return
    if (getattr(imported,'source_metadata_json',None) or {}).get('acquisitionMethod')=='EXISTING_OPERATOR_CACHE':return
    blocked=moment(state(flow).get('youtubeDownloadBlockedAt'))
    finished=imported.finished_at
    if finished and finished.tzinfo is None:finished=finished.replace(tzinfo=UTC)
    if blocked and finished and finished>=blocked:
        from app.services.autopilot_exceptions import resolve
        update_state(flow,youtubeDownloadBlockedAt=None,youtubeDownloadUnavailableUntil=None)
        await resolve(session,flow,code='SOURCE_PROVIDER_ACCESS_REQUIRED')
