"""The first-Reel download notice can appear before the editor, not only after it."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramPhone
from app.services.vmos_screen import PhoneScreen,ScreenLine

PKG='com.instagram.android'
def frame(*lines):
    return PhoneScreen(tuple(ScreenLine(text,40,y,600,y+40) for text,y in lines))
def notice_nodes():
    return [{'resource-id':PKG+':id/clips_download_privacy_nux_title','text':'Теперь другие пользователи могут скачивать ваши видео\u00a0Reels и делиться ими'},
        {'resource-id':PKG+':id/clips_download_privacy_nux_button','text':'','content-desc':'Продолжить','enabled':'true','bounds':'[45,1912][1035,2036]'}]


@pytest.mark.parametrize('next_screen',['editor','caption'])
async def test_notice_resumes_selected_video_without_selecting_it_again(monkeypatch,next_screen):
    command=AsyncMock();p=InstagramPhone(SimpleNamespace(phone_command=command),'PAD','expected.profile')
    notice=frame(('Теперь другие пользователи',1440))
    editor=frame(('Субтитры',1800),('Редактировать видео',2150))
    caption=frame(('Новое видео Reels',100),('Добавьте подпись',1100))
    p._screen=AsyncMock(side_effect=[notice,editor,caption] if next_screen=='editor' else [notice,caption]);p._tap=AsyncMock()
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=notice_nodes()))
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    assert await p._finish_reel_preparation() is caption
    command.assert_awaited_once_with('PAD','input tap 540 1974')
    if next_screen=='editor':p._tap.assert_awaited_once_with(920,2180)
    else:p._tap.assert_not_awaited()


@pytest.mark.parametrize('failure',['different_notice','disabled','ambiguous','invalid_bounds'])
async def test_unconfirmed_notice_never_gets_clicked(monkeypatch,failure):
    command=AsyncMock();p=InstagramPhone(SimpleNamespace(phone_command=command),'PAD','expected.profile')
    nodes=notice_nodes()
    if failure=='different_notice':nodes[0]['resource-id']=PKG+':id/security_challenge'
    if failure=='disabled':nodes[1]['enabled']='false'
    if failure=='ambiguous':nodes.append(dict(nodes[1]))
    if failure=='invalid_bounds':nodes[1]['bounds']='[0,0][100,100]'
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    with pytest.raises(VMOSCloudError):await p._dismiss_reel_download_notice(frame(('Теперь другие пользователи',1440)))
    command.assert_not_awaited()
