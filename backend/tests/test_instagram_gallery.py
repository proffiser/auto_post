"""Select a verified video-only album across observed Instagram menu versions."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramPhone
from app.services.vmos_screen import PhoneScreen,ScreenLine

PKG='com.instagram.android'
def node(resource,text='',desc='',box='[40,700][740,850]',enabled='true'):
    return {'package':PKG,'resource-id':resource,'text':text,'content-desc':desc,'bounds':box,'enabled':enabled}
def screen(album):
    return PhoneScreen((ScreenLine('Новое видео Reels',300,60,700,120),ScreenLine(album,40,370,340,430)))


@pytest.mark.parametrize('nested',[False,True])
async def test_select_video_album_with_direct_or_nested_menu(monkeypatch,nested):
    command=AsyncMock()
    p=InstagramPhone(SimpleNamespace(phone_command=command),'PAD','expected.profile',android_user_id=17)
    menu=[node(PKG+':id/context_menu_item',desc='Все альбомы' if nested else 'Видео')]
    sheet=[node(PKG+':id/title_text_view',text='Выбор альбома'),
        node('ig_text',text='Видео',box='[534,499][665,553]'),
        node('ig_text',text='Видео',box='[518,1064][632,1111]')]
    read=AsyncMock(side_effect=[menu,sheet] if nested else [menu])
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',read)
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    p._tap=AsyncMock();p._wait_screen=AsyncMock(return_value=screen('Видео'))
    assert (await p._select_video_album(screen('Недавние'))).find('Видео',min_y=300,max_y=480)
    p._tap.assert_awaited_once_with(190,400)
    assert [c.args[1] for c in command.await_args_list]==(['input tap 390 775','input tap 599 526'] if nested else ['input tap 390 775'])


@pytest.mark.parametrize('failure',['missing','ambiguous','disabled','outside_bounds','wrong_sheet'])
async def test_unknown_or_ambiguous_album_never_selects_a_file(monkeypatch,failure):
    command=AsyncMock();p=InstagramPhone(SimpleNamespace(phone_command=command),'PAD','expected.profile')
    menu=[node(PKG+':id/context_menu_item',desc='Все альбомы')]
    video=node('ig_text',text='Видео',box='[534,499][665,553]')
    sheet=[node(PKG+':id/title_text_view',text='Выбор альбома')]
    if failure!='missing':sheet.append(video)
    if failure=='ambiguous':sheet.append(dict(video))
    if failure=='disabled':video['enabled']='false'
    if failure=='outside_bounds':video['bounds']='[0,2300][200,2400]'
    if failure=='wrong_sheet':sheet[0]['text']='Настройки'
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(side_effect=[menu,sheet]))
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    p._tap=AsyncMock();p._wait_screen=AsyncMock()
    with pytest.raises(VMOSCloudError):await p._select_video_album(screen('Недавние'))
    command.assert_awaited_once_with('PAD','input tap 390 775')
    p._wait_screen.assert_not_awaited()


async def test_video_filter_must_be_confirmed_after_navigation(monkeypatch):
    p=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','expected.profile')
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=[node(PKG+':id/context_menu_item',desc='Видео')]))
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    p._tap=AsyncMock();p._wait_screen=AsyncMock(return_value=screen('Фото'))
    with pytest.raises(VMOSCloudError,match='не переключил'):await p._select_video_album(screen('Недавние'))
