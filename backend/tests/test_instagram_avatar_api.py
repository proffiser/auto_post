from uuid import UUID,uuid4
from unittest.mock import AsyncMock
import pytest
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.models import Account,MediaAsset,StudioAssetType,StudioAssetStatus
from app.services import vmos_tiktok
from app.services.storage import storage
from app.services.vmos_avatar_media import AvatarError
from tests.test_vmos_account_api import FakeClient
from app.services.vmos_cloud import VMOSCloudError,VMOSScreenUnavailable
from app.services.vmos_phone_instagram import InstagramAccountMissing,InstagramSecurityChallenge


@pytest.mark.asyncio
@pytest.mark.parametrize('confirmed',[True,False])
async def test_instagram_avatar_is_applied_only_after_phone_confirmation(auth_client,monkeypatch,confirmed):
    monkeypatch.setattr(settings,'vmos_transfer_base_url','https://stage.example')
    created=await auth_client.post('/accounts',json={'platform':'instagram','username':'avatar_instagram',
        'password':'synthetic','vmosPadCode':'IG-AVATAR','publishVia':'browser'})
    assert created.status_code==201,created.text
    aid=UUID(created.json()['id'])
    assert (await auth_client.post(f'/accounts/{aid}/vmos/manual-login-confirmed')).status_code==200
    asset_id=uuid4();key=f'studio/assets/{asset_id}.png'
    path=storage.path(key);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'owned-image')
    async with SessionMaker() as s:
        account=await s.get(Account,aid);account.vmos_android_user_id=11
        s.add(MediaAsset(id=asset_id,user_id=account.user_id,type=StudioAssetType.image,source_path=key,
            filename='avatar.png',mime_type='image/png',size_bytes=11,width=256,height=256,status=StudioAssetStatus.ready))
        await s.commit()
    class Phone:
        android_user_id=11;package_name='com.instagram.android'
        def __init__(self,_client,pad,handle,**options):
            assert (pad,handle,options)==('IG-AVATAR','avatar_instagram',{'android_user_id':11})
        async def open_editor(self):pass
    async def prepare(_client,pad,url,name,image,user_id,*,package_name):
        assert pad=='IG-AVATAR' and name==f'avatar-{asset_id.hex}.png'
        assert image==b'owned-image' and user_id==11 and package_name=='com.instagram.android'
    async def change(_phone,image,before_save):
        assert image==b'owned-image';await before_save()
        if not confirmed:raise AvatarError('AVATAR_SAVE_UNCONFIRMED','Not confirmed')
    monkeypatch.setattr(vmos_tiktok,'client',lambda:FakeClient())
    monkeypatch.setattr('app.api.routes.vmos.InstagramPhone',Phone)
    monkeypatch.setattr('app.api.routes.vmos.TikTokPhone',AsyncMock(side_effect=AssertionError('Wrong app')))
    monkeypatch.setattr('app.api.routes.vmos.prepare_avatar',prepare)
    monkeypatch.setattr('app.services.vmos_phone_instagram.change_avatar',change)
    result=await auth_client.post(f'/accounts/{aid}/vmos/profile',json={'avatar_asset_id':str(asset_id)})
    assert result.status_code==200,result.text
    state=(await auth_client.get(f"/accounts/{aid}/vmos/tasks/{result.json()['task_id']}")).json()
    assert state['status']==('success' if confirmed else 'failed')
    assert state['result']['applied']==({'avatar':str(asset_id)} if confirmed else {})
    assert state['result']['avatar_save_submitted_at']
    if not confirmed:assert state['error_code']=='AVATAR_SAVE_UNCONFIRMED'
    async with SessionMaker() as s:assert (await s.get(Account,aid)).avatar_asset_id==(asset_id if confirmed else None)


@pytest.mark.parametrize('detail,diagnostic',[
    ('Instagram не показал собственный профиль','OWNER_PROFILE_NOT_VISIBLE'),
    ('Instagram не открыл редактор профиля','EDITOR_NOT_VISIBLE'),
    ('provider https://example.test/private-token','EDITOR_OPEN_FAILED'),
])
async def test_instagram_editor_failure_reports_safe_stage_without_marking_fields_applied(auth_client,monkeypatch,detail,diagnostic):
    created=await auth_client.post('/accounts',json={'platform':'instagram','username':'editor_instagram',
        'password':'synthetic','vmosPadCode':'IG-EDITOR','publishVia':'browser'})
    assert created.status_code==201
    aid=created.json()['id']
    assert (await auth_client.post(f'/accounts/{aid}/vmos/manual-login-confirmed')).status_code==200
    class Phone:
        def __init__(self,*args,**kwargs):pass
        async def open_editor(self):raise VMOSCloudError(detail)
    monkeypatch.setattr(vmos_tiktok,'client',lambda:FakeClient())
    monkeypatch.setattr('app.api.routes.vmos.InstagramPhone',Phone)
    result=await auth_client.post(f'/accounts/{aid}/vmos/profile',json={'nickname':'New name'})
    assert result.status_code==200
    state=(await auth_client.get(f"/accounts/{aid}/vmos/tasks/{result.json()['task_id']}")).json()
    assert state['status']=='failed' and state['error_code']=='INSTAGRAM_EDITOR_NOT_OPENED'
    assert state['result'].get('applied',{})=={} and state['result']['editor_diagnostic']==diagnostic
    assert 'private-token' not in str(state) and 'https://' not in state['error_message']


@pytest.mark.parametrize('case',['transient','outage','identity'])
async def test_instagram_editor_retries_only_fresh_screen_transport_failure(auth_client,monkeypatch,case):
    created=await auth_client.post('/accounts',json={'platform':'instagram','username':'screen_instagram',
        'password':'synthetic','vmosPadCode':'IG-SCREEN','publishVia':'browser'})
    aid=created.json()['id']
    assert (await auth_client.post(f'/accounts/{aid}/vmos/manual-login-confirmed')).status_code==200
    opened=[];edited=[]
    class Phone:
        def __init__(self,*args,**kwargs):pass
        async def open_editor(self):
            opened.append(True)
            if case=='identity':raise InstagramAccountMissing('Wrong bound account')
            if case=='outage' or len(opened)==1:raise VMOSScreenUnavailable()
        async def _edit_text(self,field,value):edited.append((field,value))
    monkeypatch.setattr(vmos_tiktok,'client',lambda:FakeClient())
    monkeypatch.setattr('app.api.routes.vmos.InstagramPhone',Phone)
    monkeypatch.setattr('app.api.routes.vmos.asyncio.sleep',AsyncMock())
    result=await auth_client.post(f'/accounts/{aid}/vmos/profile',json={'nickname':'New name'})
    state=(await auth_client.get(f"/accounts/{aid}/vmos/tasks/{result.json()['task_id']}")).json()
    assert len(opened)==(1 if case=='identity' else 2)
    if case=='transient':
        assert state['status']=='success' and state['result']['applied']=={'nickname':'New name'}
        assert edited==[('nickname','New name')]
    else:
        assert state['status']=='failed' and not edited
        assert state['error_code']==('ACCOUNT_NOT_ON_DEVICE' if case=='identity' else 'VMOS_DEVICE_UNAVAILABLE')
        assert state['result'].get('applied',{})=={}


async def test_instagram_security_challenge_invalidates_automation_without_retry(auth_client,monkeypatch):
    created=await auth_client.post('/accounts',json={'platform':'instagram','username':'challenge_instagram',
        'password':'synthetic','vmosPadCode':'IG-CHALLENGE','publishVia':'browser'})
    aid=created.json()['id']
    assert (await auth_client.post(f'/accounts/{aid}/vmos/manual-login-confirmed')).status_code==200
    opened=[]
    class Phone:
        def __init__(self,*args,**kwargs):pass
        async def open_editor(self):opened.append(True);raise InstagramSecurityChallenge()
    monkeypatch.setattr(vmos_tiktok,'client',lambda:FakeClient())
    monkeypatch.setattr('app.api.routes.vmos.InstagramPhone',Phone)
    result=await auth_client.post(f'/accounts/{aid}/vmos/profile',json={'nickname':'New name'})
    state=(await auth_client.get(f"/accounts/{aid}/vmos/tasks/{result.json()['task_id']}")).json()
    assert state['status']=='failed' and state['error_code']=='INSTAGRAM_SECURITY_CHALLENGE'
    assert len(opened)==1 and state['result'].get('applied',{})=={}
    retry=await auth_client.post(f'/accounts/{aid}/vmos/profile',json={'nickname':'New name'})
    assert retry.status_code==422 and retry.json()['code']=='VMOS_LOGIN_REQUIRED'
