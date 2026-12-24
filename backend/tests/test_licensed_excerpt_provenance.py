import hashlib
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from sqlalchemy import select
from app.db.models import User,CreativeCandidate,MediaAsset,ImportJob,utcnow
from app.db.base import SessionMaker
from app.services.storage import storage
from app.services.autopilot_source_rights import require_license
from app.services.creative_mining_provider import YouTubeProvider
from app.services.ai_policy import scoped_context
from app.core.errors import Invalid
from app.core.config import settings


async def fixture(session):
    owner=await session.scalar(select(User));tag=str(uuid4())
    original_key='fixtures/'+tag+'/original.mp4';child_key='fixtures/'+tag+'/excerpt.mp4'
    a=storage.path(original_key);a.parent.mkdir(parents=True,exist_ok=True);a.write_bytes(b'original licensed bytes')
    b=storage.path(child_key);b.write_bytes(b'derived excerpt bytes')
    meta={'rightsStatus':'CREATIVE_COMMONS_VERIFIED','providerLicense':'creativeCommon','licenseCheckedAt':utcnow().isoformat(),
        'openLicenseProof':{'videoId':'a'*11,'license':'creativeCommon','verifiedAt':utcnow().isoformat()}}
    parent=CreativeCandidate(user_id=owner.id,provider='youtube',provider_reference_id='a'*11,
        url='https://www.youtube.com/watch?v='+'a'*11,title='Original fixture',channel_name='Source creator',metadata_json=meta)
    original=MediaAsset(user_id=owner.id,type='video',source_path=original_key,filename='original.mp4',mime_type='video/mp4',size_bytes=a.stat().st_size,duration_ms=150000,status='ready')
    session.add_all([parent,original]);await session.flush()
    child_asset=MediaAsset(user_id=owner.id,type='video',source_path=child_key,filename='excerpt.mp4',mime_type='video/mp4',size_bytes=b.stat().st_size,duration_ms=15000,status='ready',
        metadata_json={'origin':'LICENSED_SOURCE_EXCERPT','originalAssetId':str(original.id),'originalCandidateId':str(parent.id),
            'providerReferenceId':parent.provider_reference_id,'sourceTimeRange':[130,145],
            'checksum':hashlib.sha256(b.read_bytes()).hexdigest(),'originalSourceChecksum':hashlib.sha256(a.read_bytes()).hexdigest()})
    session.add(child_asset);await session.flush()
    child=CreativeCandidate(user_id=owner.id,provider='own_storage',provider_reference_id=str(child_asset.id),url='nerra://asset/'+str(child_asset.id),title='Licensed excerpt',
        metadata_json={'origin':'LICENSED_SOURCE_EXCERPT','originalCandidateId':str(parent.id),'ownedAssetId':str(child_asset.id),'rightsStatus':'CREATIVE_COMMONS_VERIFIED'})
    imported=ImportJob(user_id=owner.id,source_type='external_provider',provider='youtube',source_url=parent.url,status='ready',media_asset_id=original.id)
    session.add_all([child,imported]);await session.flush()
    return child,parent,child_asset,a,b


async def test_real_cached_parent_license_is_reused_without_sending_a_library_uuid_to_youtube(auth_client,monkeypatch):
    get=AsyncMock(side_effect=AssertionError('Fresh parent proof must not call the provider'))
    monkeypatch.setattr(YouTubeProvider,'get_details',get)
    async with SessionMaker() as s:
        child,parent,asset,a,b=await fixture(s)
        await require_license(s,child)
        assert child.metadata_json['parentOpenLicenseVerification']['videoId']==parent.provider_reference_id
        get.assert_not_awaited()


@pytest.mark.parametrize('damage',['child_bytes','original_bytes','owner','range','blocked'])
async def test_a_licence_cannot_be_borrowed_for_unrelated_or_modified_bytes(auth_client,monkeypatch,damage):
    get=AsyncMock(side_effect=AssertionError('Invalid lineage must fail before provider access'))
    monkeypatch.setattr(YouTubeProvider,'get_details',get)
    async with SessionMaker() as s:
        child,parent,asset,a,b=await fixture(s)
        if damage=='child_bytes':b.write_bytes(b'changed child')
        elif damage=='original_bytes':a.write_bytes(b'changed original')
        elif damage=='owner':asset.user_id=uuid4()
        elif damage=='range':asset.metadata_json={**asset.metadata_json,'sourceTimeRange':[148,163]}
        else:parent.metadata_json={**parent.metadata_json,'rightsStatus':'BLOCKED'}
        with pytest.raises(Invalid) as caught:await require_license(s,child)
        assert caught.value.code=='SOURCE_LICENSE_PROVENANCE_INVALID'
        get.assert_not_awaited()


async def test_parent_revocation_check_uses_the_original_video_id_and_still_blocks_publication(auth_client,monkeypatch):
    monkeypatch.setattr(settings,'youtube_api_key','fixture-key')
    get=AsyncMock(return_value=SimpleNamespace(license_checked=True,license='youtube'))
    monkeypatch.setattr(YouTubeProvider,'get_details',get)
    async with SessionMaker() as s:
        child,parent,asset,a,b=await fixture(s)
        parent.metadata_json={**parent.metadata_json,'providerLicense':'youtube'}
        with pytest.raises(Invalid) as caught:await require_license(s,child)
        assert caught.value.code=='SOURCE_LICENSE_UNAVAILABLE'
        get.assert_awaited_once_with(parent.provider_reference_id)


async def test_cache_only_recovery_of_a_licensed_excerpt_never_calls_the_provider(auth_client,monkeypatch):
    get=AsyncMock(side_effect=AssertionError('Offline recovery must stay offline'))
    monkeypatch.setattr(YouTubeProvider,'get_details',get)
    async with SessionMaker() as s:
        child,parent,asset,a,b=await fixture(s)
        with scoped_context(allow_paid_ai_calls=False,cache_only_recovery=True):await require_license(s,child)
        get.assert_not_awaited()
