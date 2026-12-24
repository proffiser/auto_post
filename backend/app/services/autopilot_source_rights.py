"""Provider-backed open-license evidence; never infer rights from popularity or AI."""
import re
from datetime import datetime,UTC,timedelta
from app.core.errors import Invalid
from app.db.models import utcnow

LICENSE_TERMS='https://support.google.com/youtube/answer/2797468'


async def require_selected_file(session,flow,candidate,*,asset_id=None):
    from sqlalchemy import select
    from app.db.auto_creative_models import FlowSource
    from app.services.autopilot_config import is_autopilot,selected_files_only,configuration
    if not is_autopilot(flow) or not selected_files_only(flow):return
    if candidate is None:raise Invalid('Выбранный исходник не найден','SOURCE_NOT_SELECTED')
    strategy=configuration(flow).strategy
    query=select(FlowSource.id).where(FlowSource.creative_flow_id==flow.id,
        FlowSource.asset_id.in_(strategy.source_asset_ids),FlowSource.candidate_id==candidate.id)
    if asset_id is not None:query=query.where(FlowSource.asset_id==asset_id)
    if not await session.scalar(query.limit(1)):
        raise Invalid('Этот исходник не выбран для автопилота. Используем только файлы из его настроек','SOURCE_NOT_SELECTED')


def checked_at(candidate):
    value=(candidate.metadata_json or {}).get('licenseCheckedAt')
    try:
        at=datetime.fromisoformat(value)
        return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
    except (TypeError,ValueError):return None


def current_license(candidate):
    at=checked_at(candidate)
    return bool(candidate.provider=='youtube' and (candidate.metadata_json or {}).get('providerLicense')=='creativeCommon'
        and at and utcnow()-timedelta(minutes=30)<=at<=utcnow()+timedelta(minutes=1)
        and re.fullmatch(r'[A-Za-z0-9_-]{11}',candidate.provider_reference_id or '')
        and candidate.channel_name and candidate.title)


def attribution(candidate):
    # Keep the supplied title/author, the original source and the actual
    # provider license designation. The API does not expose a CC version.
    clean=lambda text:' '.join(str(text).split())
    return (f'Источник: «{clean(candidate.title)}» — {clean(candidate.channel_name)}. '
        f'https://www.youtube.com/watch?v={candidate.provider_reference_id}\n'
        f'CC BY (YouTube): {LICENSE_TERMS}. Монтаж и оформление изменены.')


def apply_license(flow,candidate):
    from app.services.autopilot_config import configuration,state,strategy_hash
    from app.services.auto_creative_sources import rights
    cfg=configuration(flow);s=state(flow)
    if cfg.strategy.source_policy!='OPEN_LICENSES' or s.get('confirmedStrategyHash')!=strategy_hash(cfg):return False
    if rights(candidate)=='BLOCKED' or not current_license(candidate):return False
    if rights(candidate) not in {'UNKNOWN','CREATIVE_COMMONS_VERIFIED'}:return False
    proof={'provider':'youtube','videoId':candidate.provider_reference_id,'license':'creativeCommon',
        'verifiedAt':candidate.metadata_json['licenseCheckedAt'],'termsUrl':LICENSE_TERMS,'attribution':attribution(candidate)}
    candidate.metadata_json={**candidate.metadata_json,'rightsStatus':'CREATIVE_COMMONS_VERIFIED','openLicenseProof':proof,
        'rightsVerificationMethod':'PROVIDER_LICENSE_API','autopilotSourceConsent':{
            'flowId':str(flow.id),'strategyHash':strategy_hash(cfg),'mode':'OPEN_LICENSES'}}
    return True


async def require_excerpt_parent(session,candidate):
    """Resolve a server-created library excerpt to its real licensed import."""
    import uuid,math
    from sqlalchemy import select
    from app.db.models import CreativeCandidate,MediaAsset,ImportJob
    from app.services.ai_cache import file_checksum
    from app.services.storage import storage
    metadata=candidate.metadata_json or {}
    invalid=Invalid('Не подтверждено происхождение сохранённого фрагмента','SOURCE_LICENSE_PROVENANCE_INVALID')
    try:
        asset=await session.get(MediaAsset,uuid.UUID(candidate.provider_reference_id))
        parent=await session.get(CreativeCandidate,uuid.UUID(metadata['originalCandidateId']))
        original=await session.get(MediaAsset,uuid.UUID((asset.metadata_json or {})['originalAssetId'])) if asset else None
    except (KeyError,ValueError,TypeError):raise invalid from None
    if (not asset or not parent or not original or parent.provider!='youtube'
            or candidate.user_id!=asset.user_id or asset.user_id!=parent.user_id or parent.user_id!=original.user_id
            or metadata.get('ownedAssetId')!=str(asset.id) or metadata.get('rightsStatus')=='BLOCKED'
            or (parent.metadata_json or {}).get('rightsStatus')=='BLOCKED'):
        raise invalid
    evidence=asset.metadata_json or {}
    if (evidence.get('origin')!='LICENSED_SOURCE_EXCERPT' or evidence.get('originalCandidateId')!=str(parent.id)
            or evidence.get('providerReferenceId')!=parent.provider_reference_id):raise invalid
    imported=await session.scalar(select(ImportJob.id).where(ImportJob.user_id==candidate.user_id,
        ImportJob.media_asset_id==original.id,ImportJob.source_url==parent.url,ImportJob.status=='ready').limit(1))
    if not imported:raise invalid
    try:
        a,b=map(float,evidence['sourceTimeRange'])
        if (not all(math.isfinite(v) for v in (a,b)) or not 0<=a<b<=(original.duration_ms or 0)/1000+.1
                or abs((b-a)-(asset.duration_ms or 0)/1000)>.25):raise invalid
        if (not evidence.get('checksum') or not evidence.get('originalSourceChecksum')
                or await file_checksum(storage.path(asset.source_path))!=evidence['checksum']
                or await file_checksum(storage.path(original.source_path))!=evidence['originalSourceChecksum']):raise invalid
    except (OSError,ValueError,TypeError,KeyError):raise invalid from None
    return parent


async def require_license(session,candidate):
    """Refresh stale provider evidence before reuse; unavailable evidence blocks use."""
    from app.services.ai_policy import ai_context
    if candidate.provider=='own_storage' and (candidate.metadata_json or {}).get('origin')=='LICENSED_SOURCE_EXCERPT':
        parent=await require_excerpt_parent(session,candidate)
        await require_license(session,parent)  # Keep the SAME current provider/revocation checks.
        candidate.metadata_json={**candidate.metadata_json,'parentOpenLicenseVerification':{
            'candidateId':str(parent.id),'provider':'youtube','videoId':parent.provider_reference_id,
            'licenseCheckedAt':parent.metadata_json.get('licenseCheckedAt'),
            'proof':(parent.metadata_json or {}).get('openLicenseProof')}}
        return
    if ai_context.get().cache_only_recovery:
        metadata=candidate.metadata_json or {};proof=metadata.get('openLicenseProof') or {}
        if (candidate.provider!='youtube' or metadata.get('rightsStatus')!='CREATIVE_COMMONS_VERIFIED'
                or metadata.get('providerLicense')!='creativeCommon' or proof.get('license')!='creativeCommon'
                or proof.get('videoId')!=candidate.provider_reference_id or not proof.get('verifiedAt')):
            raise Invalid('Нет сохранённого подтверждения прав для preview','RECOVERY_CACHE_MISSING')
        return  # Preview only; publication still enters the normal fresh-license path.
    if not current_license(candidate):
        from app.services.creative_mining_provider import YouTubeProvider,MiningProviderError
        from app.core.config import settings
        try:meta=await YouTubeProvider(settings.youtube_api_key).get_details(candidate.provider_reference_id)
        except MiningProviderError:
            raise Invalid('Не удалось проверить открытую лицензию исходника. Попробуем позже или возьмём другой материал','SOURCE_LICENSE_CHECK_FAILED') from None
        if not meta or not meta.license_checked or meta.license!='creativeCommon':
            candidate.metadata_json={**candidate.metadata_json,'rightsStatus':'UNKNOWN','openLicenseProof':None}
            raise Invalid('Открытая лицензия этого исходника больше не подтверждается. Выбираем другой материал','SOURCE_LICENSE_UNAVAILABLE')
        candidate.metadata_json={**candidate.metadata_json,'providerLicense':meta.license,'licenseCheckedAt':utcnow().isoformat()}
        if meta.title:candidate.title=meta.title
        if meta.channel_name:candidate.channel_name=meta.channel_name
    if not current_license(candidate):raise Invalid('Открытая лицензия исходника не подтверждена','SOURCE_LICENSE_UNAVAILABLE')
    previous=candidate.metadata_json.get('openLicenseProof') or {}
    candidate.metadata_json={**candidate.metadata_json,'openLicenseProof':{**previous,'verifiedAt':candidate.metadata_json['licenseCheckedAt'],
        'attribution':attribution(candidate)}}
