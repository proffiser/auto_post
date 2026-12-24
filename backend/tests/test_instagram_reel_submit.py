"""Some Instagram builds label the first guarded submission button Next."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramPhone
from app.services.vmos_screen import PhoneScreen,ScreenLine

def frame(title='Новое видео Reels'):
    return PhoneScreen((ScreenLine(title,200,100,700,180),))
def button():
    return {'resource-id':'com.instagram.android:id/share_button','content-desc':'Далее',
        'enabled':'true','bounds':'[563,2025][1035,2149]'}


async def test_native_next_records_intent_before_one_tap(monkeypatch):
    p=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','expected.profile')
    p.phone_review_proof['caption_verified']=True
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=[button()]))
    monkeypatch.setattr(p,'_blue_button_visible',lambda *_:True)
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    p._tap=AsyncMock();p._wait_screen=AsyncMock(return_value=frame('Reels'))
    phases=[]
    async def progress(phase,proof):
        phases.append(phase)
        if phase=='submit_intent':assert p._tap.await_count==0
    p.on_publish_progress=progress
    assert await p._submit_reel(frame()) is None
    p._tap.assert_awaited_once_with(799,2087)
    assert phases==['submit_intent','submit_acknowledged','submission_accepted']


@pytest.mark.parametrize('failure',['caption_not_verified','different_button','wrong_form','disabled','outside_bounds','not_blue'])
async def test_next_is_not_a_generic_permission_to_click(monkeypatch,failure):
    p=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','expected.profile')
    p.phone_review_proof['caption_verified']=failure!='caption_not_verified'
    n=button()
    if failure=='different_button':n['resource-id']='com.instagram.android:id/unrelated_button'
    if failure=='disabled':n['enabled']='false'
    if failure=='outside_bounds':n['bounds']='[0,0][100,100]'
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=[n]))
    monkeypatch.setattr(p,'_blue_button_visible',lambda *_:failure!='not_blue')
    with pytest.raises(VMOSCloudError):await p._reel_share_button(frame('Other screen' if failure=='wrong_form' else 'Новое видео Reels'))
