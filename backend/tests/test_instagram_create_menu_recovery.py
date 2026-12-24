from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services.vmos_phone_instagram import InstagramPhone,InstagramAccountMissing
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_screen import PhoneScreen,ScreenLine

def screen(*rows):
    return PhoneScreen(tuple(ScreenLine(t,200,y-20,800,y+20) for t,y in rows))

def menu():return screen(('Создать',950),('Видео Reels',1100),('Публикация',1400),('История',1550))
def owner():return screen(('fixture.handle',150),('Редактировать профиль',950))
def native():
    p='com.instagram.android'
    return [{'package':p,'enabled':'true','resource-id':p+':id/'+resource,'text':text}
            for resource,text in [('bottom_sheet_container',''),('title_text_view','Создать'),
                                  ('label','Видео Reels'),('label','Публикация'),('label','История')]]

def phone(monkeypatch,views,user=12):
    v=SimpleNamespace(phone_command=AsyncMock(return_value=f'mCurrentFocus=Window{{x u{user} com.instagram.android/.activity.MainTabActivity}}'))
    p=InstagramPhone(v,'fixture-pad','fixture.handle',android_user_id=12)
    monkeypatch.setattr(p,'_open_app',AsyncMock());monkeypatch.setattr(p,'_back',AsyncMock())
    monkeypatch.setattr(p,'_tap',AsyncMock());monkeypatch.setattr(p,'_screen',AsyncMock(side_effect=views))
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=native()))
    return p

async def test_empty_creation_menu_closes_then_exact_owner_is_verified(monkeypatch):
    p=phone(monkeypatch,[menu(),owner()]);await p.verify_account()
    p._back.assert_awaited_once();p._tap.assert_not_awaited()

async def test_another_clone_is_never_closed_or_tapped(monkeypatch):
    p=phone(monkeypatch,[menu()],user=13)
    with pytest.raises(InstagramAccountMissing):await p.verify_account()
    p._back.assert_not_awaited();p._tap.assert_not_awaited()

async def test_menu_that_does_not_close_stops_before_navigation(monkeypatch):
    p=phone(monkeypatch,[menu(),menu()])
    with pytest.raises(VMOSCloudError,match='не закрыл меню'):await p.verify_account()
    p._tap.assert_not_awaited()

async def test_composer_is_not_mistaken_for_empty_menu(monkeypatch):
    p=phone(monkeypatch,[])
    composer=screen(('Создать',950),('Поделиться',1600),('Описание ролика',1200))
    assert await p._dismiss_create_menu(composer) is composer
    p._back.assert_not_awaited()


async def test_scrolled_profile_with_ellipsized_username_restores_header_before_verifying(monkeypatch):
    current=screen(('fixture.h...',150))
    p=phone(monkeypatch,[current,owner()]);p._native_profile_handle=AsyncMock(return_value='fixture.handle')
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    await p.verify_account()
    p._native_profile_handle.assert_awaited_once()
    assert any(call.args[1].startswith('input swipe ') for call in p.vmos.phone_command.call_args_list)
    p._tap.assert_not_awaited()


@pytest.mark.parametrize('native_handle',['fixture.handle','someone.else'])
async def test_native_header_alone_never_confirms_profile(monkeypatch,native_handle):
    current=screen(('fixture.h...',150))
    p=phone(monkeypatch,[current]*30);p._native_profile_handle=AsyncMock(return_value=native_handle)
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    with pytest.raises(VMOSCloudError,match='Instagram не показал собственный профиль'):
        await p.verify_account()
    if native_handle=='someone.else':
        assert not any(call.args[1].startswith('input swipe ') for call in p.vmos.phone_command.call_args_list)

async def test_ocr_menu_without_native_confirmation_is_not_closed(monkeypatch):
    p=phone(monkeypatch,[])
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=[]))
    current=menu();assert await p._dismiss_create_menu(current) is current
    p._back.assert_not_awaited()

@pytest.mark.parametrize('title_y,reel_y',[(950,1100),(1200,1400),(800,1000)])
def test_reels_target_tracks_the_actual_chooser_layout(title_y,reel_y):
    target=InstagramPhone._create_reel_menu_target(screen(('Создать',title_y),('Видео Reels',reel_y),('Edits',reel_y+155)))
    assert target and target.center[1]==reel_y

@pytest.mark.parametrize('rows',[(('Видео Reels',1100),),(('Создать',950),),(('Создать',150),('Видео Reels',1100))])
def test_reels_label_without_chooser_is_not_a_target(rows):
    assert InstagramPhone._create_reel_menu_target(screen(*rows)) is None
