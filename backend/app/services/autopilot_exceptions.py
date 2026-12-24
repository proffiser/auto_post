"""One visible exception per actual issue; resolved history is retained."""
from sqlalchemy import select
from app.db.models import utcnow
from app.db.autopilot_models import AutoCreativeException


def user_message(message):
    if not message:return message
    text=message.casefold()
    if any(value in text for value in ('обязательное ядро','ии не смог подтвердить связную историю',
            'no_complete_utterance_candidates')):
        return 'Из этого исходника не удалось собрать законченный ролик выбранной длительности.'
    if 'scene_semantic_coverage_failed' in text:
        return 'Не удалось надёжно проверить содержание части видео. Нужна проверка или другой исходник.'
    return message


async def report(session,flow,code,message,*,item=None,category='PIPELINE',action='Проверить настройки',retry=False,severity='WARNING',metadata=None,automatic_retry=False):
    key=f'{item.id if item else "flow"}:{category}:{code}'[:240]
    row=await session.scalar(select(AutoCreativeException).where(AutoCreativeException.flow_id==flow.id,AutoCreativeException.dedup_key==key))
    if row is None:
        row=AutoCreativeException(flow_id=flow.id,item_id=item.id if item else None,dedup_key=key);session.add(row)
    row.category=category;row.error_code=code;row.user_message=user_message(message);row.recommended_action=action
    row.retry_allowed=retry;row.severity=severity;row.status='RETRYING' if automatic_retry else 'OPEN';row.updated_at=utcnow()
    row.metadata_json=metadata or {}
    await session.flush();return row


async def resolve(session,flow,*,code=None,item=None):
    query=select(AutoCreativeException).where(AutoCreativeException.flow_id==flow.id,AutoCreativeException.status.in_(['OPEN','RETRYING']))
    if code:query=query.where(AutoCreativeException.error_code==code)
    if item:query=query.where(AutoCreativeException.item_id==item.id)
    rows=list(await session.scalars(query))
    for row in rows:row.status='RESOLVED';row.updated_at=utcnow()
    if rows:await session.flush()


async def list_open(session,flow):
    return list(await session.scalars(select(AutoCreativeException).where(AutoCreativeException.flow_id==flow.id,
        AutoCreativeException.status=='OPEN').order_by(AutoCreativeException.created_at.desc())))


async def resolve_stage_failure(session,flow,stage):
    """Clear a global stage error only after that same stage really succeeds."""
    rows=await session.scalars(select(AutoCreativeException).where(AutoCreativeException.flow_id==flow.id,
        AutoCreativeException.item_id.is_(None),AutoCreativeException.category=='PIPELINE',AutoCreativeException.status=='OPEN'))
    for row in rows:
        previous=(row.metadata_json or {}).get('stage')
        legacy_candidate_error=not previous and stage=='AUTOPILOT_RECONCILE' and row.error_code=='CANDIDATE_REJECTED'
        if previous==stage or legacy_candidate_error:
            row.status='RESOLVED';row.updated_at=utcnow()
            if user_message(flow.last_error)==user_message(row.user_message):flow.last_error=None


def exception_data(row):
    return {'id':str(row.id),'itemId':str(row.item_id) if row.item_id else None,'category':row.category,
        'errorCode':row.error_code,'message':user_message(row.user_message),'recommendedAction':row.recommended_action,
        'retryAllowed':row.retry_allowed,'severity':row.severity,'status':row.status,'createdAt':row.created_at}
