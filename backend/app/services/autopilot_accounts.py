"""Resolve cached UI readiness and refresh selected devices in background orchestration."""
import asyncio
from datetime import datetime,timedelta
from types import SimpleNamespace
from sqlalchemy import select
from app.core.config import settings
from app.db.models import Account,utcnow
from app.db.onboarding_models import OnboardingDevice
from app.services.autopilot_config import configuration,state


def language_code(value):
    value=str(value or '').casefold().strip()
    return {'english':'en','английский':'en','русский':'ru','russian':'ru','испанский':'es','spanish':'es'}.get(value,value.split('-')[0])


async def selected_accounts(session,flow):
    from app.services.autopilot_config import preview_only
    if preview_only(flow):return []
    from app.services.auto_creatives import accounts_for
    cfg=configuration(flow);base={k:v for k,v in flow.settings_json.items() if k!='autopilot'}
    selected={}
    # Each Saved View is resolved again; no static snapshot of its members.
    views=cfg.publishing.saved_view_ids or [None]
    for view in views:
        candidate={**base,'accountGroupIds':cfg.publishing.account_group_ids,
            'publishingSettings':{**base['publishingSettings'],'accountIds':[str(i) for i in cfg.publishing.account_ids],
                'savedViewId':str(view) if view else None}}
        proxy=SimpleNamespace(user_id=flow.user_id,name=flow.name,settings_json=candidate,id=None)
        for account in await accounts_for(session,proxy):selected[account.id]=account
    return sorted(selected.values(),key=lambda a:str(a.id))


async def readiness(session,flow,account,*,now=None):
    from app.services.posting import ПУБЛИКАТОРЫ
    cfg=configuration(flow);campaign=state(flow).get('campaignSnapshot',{})
    c=account.classification_json or {};why=[]
    from app.services.onboarding_network import publication_network_unavailable
    if publication_network_unavailable(account):why.append('Прокси телефона недоступен. Сначала восстановите подключение')
    if account.status.value not in {'active','warming_up'}:why.append('Аккаунт недоступен для публикации')
    if account.platform.value not in cfg.publishing.platforms:why.append('Платформа не выбрана')
    if c.get('campaign') and str(c['campaign']).casefold() not in {str(cfg.campaign_id),str(campaign.get('name','')).casefold()}:
        why.append('Аккаунт назначен другой кампании')
    lang=language_code(c.get('language'));expected=language_code(campaign.get('language'))
    if lang and expected and lang!=expected:why.append('Язык аккаунта не соответствует кампании')
    geo=str(c.get('geoCountry') or '').upper()
    if campaign.get('geo') and geo and geo not in campaign['geo']:why.append('GEO аккаунта не соответствует кампании')
    theme=str(c.get('theme') or '').casefold()
    wanted=set(cfg.strategy.content_types)
    if theme in {'gaming','gameplay','игры'} and wanted and wanted<={'LIFESTYLE','MUSIC','CARS','LUXURY'}:
        why.append('Тематика аккаунта не соответствует стратегии')
    adapter=(account.publish_via,account.platform) in ПУБЛИКАТОРЫ
    if not adapter:why.append('Публикация через adapter этой платформы ещё не готова')
    if account.publish_via.value=='vmos':
        from app.services.vmos_tasks import has_current_login
        if not settings.vmos_publishing_enabled:why.append('Публикация через телефон выключена')
        if not account.vmos_pad_code:why.append('Телефон не назначен')
        elif not await has_current_login(session,account):why.append('Вход в аккаунт на телефоне не подтверждён')
        if account.vmos_pad_code:
            device=await session.scalar(select(OnboardingDevice).where(OnboardingDevice.user_id==flow.user_id,
                OnboardingDevice.provider_ref==account.vmos_pad_code))
            checked=utcnow() if now is None else now
            if not device or not device.last_seen_at:why.append('Нет актуального подтверждения доступности телефона')
            else:
                from app.services.auto_creatives import utc
                if utc(device.last_seen_at)<checked-timedelta(hours=6) or str(device.status).upper() in {'OFFLINE','ERROR','DISABLED','DELETED'}:
                    why.append('Телефон недоступен или его состояние устарело')
    elif account.publish_via.value=='browser':
        if not account.session_data:why.append('Сессия аккаунта не подключена')
    elif account.publish_via.value=='api':
        if not account.external_ref:why.append('Аккаунт не подключён к сервису публикации')
    return {'id':str(account.id),'name':account.display_name or account.login,'platform':account.platform.value,
        'ready':not why,'adapterReady':adapter,'reasons':list(dict.fromkeys(why))}


async def account_pool(session,flow):
    accounts=await selected_accounts(session,flow)
    details=[await readiness(session,flow,a) for a in accounts]
    ready={v['id'] for v in details if v['ready']}
    return accounts,[a for a in accounts if str(a.id) in ready],details


async def refresh_selected_devices(session,flow,*,now=None):
    """Refresh stale VMOS inventory with the normal read-only device probe."""
    from app.services.instagram_onboarding import refresh_device
    from app.services.auto_creatives import utc
    checked=now or utcnow();attempted=0
    pads={a.vmos_pad_code for a in await selected_accounts(session,flow)
        if a.publish_via.value=='vmos' and a.vmos_pad_code}
    for pad in sorted(pads):
        device=await session.scalar(select(OnboardingDevice).where(
            OnboardingDevice.user_id==flow.user_id,OnboardingDevice.provider_ref==pad))
        if not device:continue
        if device.last_seen_at and utc(device.last_seen_at)>checked-timedelta(hours=5) and device.status=='ONLINE':continue
        environment=dict(device.observed_environment or {})
        probe=environment.get('autopilotReadinessProbe') or {}
        try:last=utc(datetime.fromisoformat(probe['attemptedAt']))
        except (KeyError,ValueError,TypeError):last=None
        if last and last>checked-timedelta(minutes=5):continue
        error=None
        try:
            async with asyncio.timeout(30):await refresh_device(session,device)
        except Exception as exc:error=type(exc).__name__
        device.observed_environment={**(device.observed_environment or {}),
            'autopilotReadinessProbe':{'attemptedAt':checked.isoformat(),'errorType':error}}
        attempted+=1
    await session.flush()
    return attempted
