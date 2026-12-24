"""Canonical campaign settings, importing existing account campaign labels losslessly."""
import uuid
from sqlalchemy import select
from app.core.errors import NotFound,Conflict,Invalid
from app.db.models import Account,AccountSavedView,MediaAsset,User
from app.db.autopilot_models import ContentCampaign
from app.schemas.autopilot import CampaignProfile


async def own_campaign(session,owner,ident):
    row=await session.get(ContentCampaign,ident)
    if not row or row.user_id!=owner:raise NotFound('Кампания не найдена')
    return row


async def validate_assets(session,owner,profile):
    if profile.design.music_asset_id:
        asset=await session.get(MediaAsset,profile.design.music_asset_id)
        if not asset or asset.user_id!=owner or asset.type.value not in {'audio','music'} or asset.status.value!='ready' or not profile.design.music_rights_confirmed:
            raise Invalid('Выберите свою доступную музыку и подтвердите право использования','INVALID_CAMPAIGN_MUSIC')
    locale=profile.design.localization
    if locale and (locale.translate or locale.voiceover) and locale.target_language!=profile.language:
        raise Invalid('Язык озвучки и перевода должен совпадать с языком кампании','CAMPAIGN_LANGUAGE_MISMATCH')
    banner=profile.design.banner
    if banner:
        asset=await session.get(MediaAsset,banner.asset_id)
        if not asset or asset.user_id!=owner or asset.type.value not in {'image','banner','logo'} or asset.status.value!='ready' or not banner.rights_confirmed:
            raise Invalid('Выберите доступный баннер и подтвердите права','INVALID_CAMPAIGN_BANNER')
    for ident in profile.saved_view_ids:
        view=await session.get(AccountSavedView,ident)
        if not view or view.user_id!=owner:raise NotFound('Подборка аккаунтов кампании не найдена')
    if profile.design.cta and profile.design.cta not in profile.allowed_ctas:
        raise Invalid('Выберите разрешённый CTA кампании','CAMPAIGN_CTA_NOT_APPROVED')


async def save_campaign(session,owner,value,ident=None):
    await session.get(User,owner,with_for_update=True)
    await validate_assets(session,owner,value)
    row=await own_campaign(session,owner,ident) if ident else None
    duplicate=await session.scalar(select(ContentCampaign).where(ContentCampaign.user_id==owner,
        ContentCampaign.name_key==value.name.casefold()))
    if duplicate and (not row or duplicate.id!=row.id):raise Conflict('Кампания с таким названием уже есть','CAMPAIGN_EXISTS')
    if row is None:
        row=ContentCampaign(user_id=owner,name=value.name,name_key=value.name.casefold());session.add(row)
    row.name=value.name;row.name_key=value.name.casefold();row.settings_json=value.model_dump(mode='json',by_alias=True)
    await session.flush();return row


async def import_labels(session,owner):
    await session.get(User,owner,with_for_update=True)
    rows=list(await session.scalars(select(ContentCampaign).where(ContentCampaign.user_id==owner)))
    existing={r.name_key for r in rows}
    accounts=list(await session.scalars(select(Account).where(Account.user_id==owner)))
    names={str((a.classification_json or {}).get('campaign') or '').strip() for a in accounts}
    for name in sorted(n for n in names if n and len(n)<=160):
        if name.casefold() in existing:continue
        members=[a for a in accounts if str((a.classification_json or {}).get('campaign') or '').strip().casefold()==name.casefold()]
        languages={str((a.classification_json or {}).get('language') or '').strip() for a in members}-{''}
        geos={str((a.classification_json or {}).get('geoCountry','')).upper().strip() for a in members}
        from app.services.autopilot_accounts import language_code
        language=language_code(next(iter(languages))) if len(languages)==1 else 'ru'
        profile=CampaignProfile(name=name,language=language if 2<=len(language)<=12 else 'ru',
            platforms=sorted({a.platform.value for a in members}),geo=sorted(g for g in geos if len(g)==2 and g.isalpha()),
            account_group_ids=sorted({a.group_tag for a in members if a.group_tag}))
        row=ContentCampaign(user_id=owner,name=name,name_key=name.casefold(),settings_json=profile.model_dump(mode='json',by_alias=True),imported_from='ACCOUNT_CLASSIFICATION')
        session.add(row);rows.append(row);existing.add(name.casefold())
    await session.flush();return rows


def campaign_data(row):
    profile=CampaignProfile.model_validate(row.settings_json)
    return {'id':str(row.id),**profile.model_dump(mode='json',by_alias=True),
        'needsReview':not profile.compliance_confirmed,'imported':bool(row.imported_from)}
