"""The observed home feed must not be confused with a composer or another copy."""
import pytest
from app.services.vmos_phone_instagram import _native_home_feed


def home():
    prefix='com.instagram.android:id/'
    result=[{'resource-id':prefix+name} for name in ('action_bar_title_view',
        'row_feed_profile_header','row_feed_photo_profile_name','media_group')]
    result.extend({'resource-id':prefix+name,'clickable':'true','enabled':'true',
        'selected':'false','bounds':f'[{index*216},2070][{(index+1)*216},2205]'}
        for index,name in enumerate(('feed_tab','clips_tab','direct_tab','search_tab','profile_tab')))
    return result


@pytest.mark.parametrize('fault',[None,'missing_header','missing_media','missing_tab',
    'duplicate_tab','disabled','not_clickable','wrong_bounds','wrong_package','composer'])
def test_native_home_requires_complete_known_feed_and_navigation(fault):
    nodes=home();package='com.instagram.android'
    if fault=='missing_header':nodes.pop(0)
    elif fault=='missing_media':nodes.pop(3)
    elif fault=='missing_tab':nodes.pop()
    elif fault=='duplicate_tab':nodes.append(dict(nodes[-1]))
    elif fault=='disabled':nodes[-1]['enabled']='false'
    elif fault=='not_clickable':nodes[-1]['clickable']='false'
    elif fault=='wrong_bounds':nodes[-1]['bounds']='[0,300][100,400]'
    elif fault=='wrong_package':package='other.app'
    elif fault=='composer':nodes.append({'class':'android.widget.EditText','enabled':'true'})
    assert _native_home_feed(nodes,package) is (fault is None)


@pytest.mark.parametrize('fault',[None,'composer','wrong_user','missing_header'])
async def test_uncertain_send_reader_can_leave_only_verified_native_home(monkeypatch,fault):
    from contextlib import asynccontextmanager
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.services import vmos_instagram_review as ig
    from app.services.vmos_screen import PhoneScreen
    from test_vmos_instagram_review import media_url
    state={'screen':'home'};prefix='com.instagram.android:id/'
    tile={'resource-id':prefix+'image_button','content-desc':'Reels 1'}
    option={'resource-id':prefix+'media_option_button'}
    menu=[{'text':name,'clickable':'true','enabled':'true'} for name in ('Архив','Редактировать','QR-код')]
    initial=home()
    if fault=='composer':initial.append({'class':'android.widget.EditText','enabled':'true'})
    elif fault=='missing_header':initial.pop(0)
    async def nodes(*args):
        return {'home':initial,'grid':[tile],
            'media':[{'resource-id':prefix+'row_feed_photo_profile_name','text':'fixture_owner'},option],
            'menu':menu,'qr':[{'resource-id':prefix+'qr_code'},{'text':'От @fixture_owner'}]}[state['screen']]
    class Phone:
        package_name='com.instagram.android';android_user_id=12;pad_code='PAD'
        async def _open_app(self):pass
        async def _screen(self):return PhoneScreen(())
        def _owner_profile(self,screen):return False
        async def _back(self):state['screen']={'qr':'media','media':'grid'}[state['screen']]
    async def ensure(phone):state['screen']='grid'
    async def tap(phone,node):state['screen']='media' if node is tile else 'menu' if node is option else 'qr'
    actual_user=0 if fault=='wrong_user' else 12
    vmos=SimpleNamespace(phone_command=AsyncMock(return_value=f'topResumedActivity=ActivityRecord{{x u{actual_user} com.instagram.android/com.instagram.mainactivity.InstagramMainActivity t1}}'),
        screenshot=AsyncMock(return_value=b'qr'))
    @asynccontextmanager
    async def client():yield vmos
    monkeypatch.setattr(ig.vmos_tiktok,'client',client)
    monkeypatch.setattr(ig,'InstagramPhone',lambda *_args,**_kwargs:Phone())
    monkeypatch.setattr(ig,'account_app_options',lambda _: {})
    monkeypatch.setattr(ig,'read_native_profile_nodes',nodes)
    monkeypatch.setattr(ig,'_native_tap',tap)
    verifier=AsyncMock(side_effect=ensure)
    monkeypatch.setattr(ig,'_ensure_owner_profile',verifier)
    monkeypatch.setattr(ig.asyncio,'sleep',AsyncMock())
    now=datetime.now(UTC);url=media_url(now)
    monkeypatch.setattr(ig,'decode_media_qr',lambda _:url)
    account=SimpleNamespace(login='fixture_owner',vmos_pad_code='PAD')
    if fault:
        with pytest.raises(ig.SubmissionStillStaged):
            await ig.read_media_link(account,now-timedelta(seconds=10),now,after_uncertain=True)
        verifier.assert_not_awaited()
        assert state['screen']=='home'
    else:
        assert await ig.read_media_link(account,now-timedelta(seconds=10),now,after_uncertain=True)==url
        verifier.assert_awaited_once()
        assert state['screen']=='grid'
