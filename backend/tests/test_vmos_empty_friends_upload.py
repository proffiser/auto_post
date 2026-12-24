from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image, ImageDraw

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import (PhoneSubmissionIncomplete, TikTokPhone,
                                          _empty_friends_submission_feed, _visible_submission_feed)
from app.services.vmos_screen import PhoneScreen, ScreenLine


def empty_friends(mode='valid'):
    lines = [ScreenLine('Друзья', 400, 100, 700, 200),
             ScreenLine('Найдите друзей, чтобы', 40, 800, 1030, 900),
             ScreenLine('Пригласить друзей', 200, 1350, 900, 1450),
             ScreenLine('Главная', 20, 2320, 210, 2380),
             ScreenLine('Профиль', 880, 2320, 1070, 2380)]
    if mode == 'no_body':lines.pop(1)
    if mode == 'missing_profile':lines.pop()
    image = Image.new('RGB', (1080, 2340 if mode == 'wrong_size' else 2400), 'black')
    ImageDraw.Draw(image).rectangle((150, 1050, 920, 1190), fill=(130,)*3 if mode == 'dimmed' else 'white')
    raw = BytesIO();image.save(raw, format='PNG')
    return PhoneScreen(tuple(lines), b'bad-image' if mode == 'invalid_image' else raw.getvalue())


@pytest.mark.parametrize('mode', ['valid', 'dimmed', 'no_body', 'missing_profile', 'wrong_size', 'invalid_image'])
def test_empty_friends_is_narrow_and_rejects_dimmed_or_partial_screens(mode):
    assert _empty_friends_submission_feed(empty_friends(mode)) is (mode == 'valid')


@pytest.mark.parametrize('mode', ['valid', 'dimmed', 'wrong_text', 'no_context'])
def test_missing_inbox_recovery_keeps_selected_footer_and_context_checks(monkeypatch, mode):
    image = Image.new('RGB', (1080, 2400), 'black')
    ImageDraw.Draw(image).rectangle((260, 2320, 400, 2380), fill=(130,)*3 if mode == 'dimmed' else 'white')
    raw = BytesIO();image.save(raw, format='PNG')
    frame = PhoneScreen((ScreenLine('Друзья',400,110,700,200),
                         ScreenLine('Главная',20,2320,210,2380),
                         ScreenLine('Друзья',260,2320,400,2380),
                         ScreenLine('Профиль',880,2320,1070,2380)), raw.getvalue())
    monkeypatch.setattr(PhoneScreen, 'region_text', lambda *_args, **_kw: 'other' if mode == 'wrong_text' else 'Входящие')
    assert _visible_submission_feed(frame, recover_inbox=mode != 'no_context') is (mode == 'valid')


def uploading_phone(monkeypatch, counter):
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock(), phone_command=AsyncMock()), 'PAD', 'owner', android_user_id=13)
    phone.phone_review_proof.update(submit_intent=True, publish_tap_acknowledged=True)
    read = AsyncMock(return_value=empty_friends())
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', read)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    monkeypatch.setattr(PhoneScreen, 'region_text', Mock(side_effect=counter))
    phone._foreground = AsyncMock();phone._tap = AsyncMock();phone.profile.back = AsyncMock()
    phone.profile.dismiss_optional_data_prompt = AsyncMock(return_value=False)
    return phone, read


@pytest.mark.parametrize('progress', [['(10%)', '(84%)'], ['%']])
async def test_active_upload_is_observed_until_two_clear_frames(monkeypatch, progress):
    phone, read = uploading_phone(monkeypatch, progress+['', ''])
    await phone._complete_publish_confirmations()
    assert read.await_count == len(progress)+2
    assert phone.phone_review_proof['upload_completed'] is True
    assert phone.phone_review_proof['upload_in_progress'] is False
    phone._tap.assert_not_awaited();phone.profile.back.assert_not_awaited()
    assert not phone.phone_review_proof.get('submit_completed')  # Caller still owns that checkpoint and link verification.


async def test_observed_upload_can_exceed_old_twelve_read_budget(monkeypatch):
    phone, read = uploading_phone(monkeypatch, ['84%']*14+['', ''])
    await phone._complete_publish_confirmations()
    assert read.await_count == 16 and phone.phone_review_proof['upload_completed']
    phone._tap.assert_not_awaited()


async def test_stalled_upload_has_deadline_and_never_resubmits(monkeypatch):
    phone, read = uploading_phone(monkeypatch, ['84%'])
    monkeypatch.setattr('app.services.vmos_phone_tiktok.monotonic', Mock(side_effect=[0, 601]))
    with pytest.raises(PhoneSubmissionIncomplete, match='продолжает загрузку'):
        await phone._complete_publish_confirmations()
    assert read.await_count == 1 and not phone.phone_review_proof.get('upload_completed')
    phone._tap.assert_not_awaited();phone.profile.back.assert_not_awaited()


@pytest.mark.parametrize('failure', ['wrong_copy', 'no_ack'])
async def test_empty_feed_never_overrides_copy_or_submit_context(monkeypatch, failure):
    phone, _ = uploading_phone(monkeypatch, ['84%'])
    if failure == 'wrong_copy':phone._foreground.side_effect = VMOSCloudError('wrong copy')
    else:phone.phone_review_proof.pop('publish_tap_acknowledged')
    with pytest.raises(VMOSCloudError):await phone._complete_publish_confirmations()
    assert not phone.phone_review_proof.get('upload_completed')
    phone._tap.assert_not_awaited()


def post_notice(mode='valid'):
    lines = [ScreenLine('первых реакциях на', 100, 1500, 1000, 1600),
             ScreenLine('свою новую публикацию', 100, 1650, 1000, 1750),
             ScreenLine('Получать уведомления', 100, 2100, 1000, 2300),
             ScreenLine('X', 900, 1430, 950, 1470)]
    if mode == 'unknown':lines.pop(0)
    if mode == 'double_close':lines.append(ScreenLine('X', 870, 1430, 900, 1470))
    image = Image.new('RGB', (1080, 2400), 'white')
    if mode != 'no_button':ImageDraw.Draw(image).rectangle((100, 2100, 1000, 2300), fill=(245, 40, 82))
    raw = BytesIO();image.save(raw, format='PNG');return PhoneScreen(tuple(lines), raw.getvalue())


@pytest.mark.parametrize('mode', ['valid', 'wrong_copy', 'bad_size', 'no_button', 'double_close', 'unknown'])
async def test_post_notification_decline_is_once_and_bound_to_known_modal(monkeypatch, mode):
    client = SimpleNamespace(phone_command=AsyncMock(return_value='Physical size: 720x1600' if mode == 'bad_size' else 'Physical size: 1080x2340'))
    phone = TikTokPhone(client, 'PAD', 'owner', android_user_id=13)
    phone._foreground = AsyncMock(side_effect=VMOSCloudError('wrong copy') if mode == 'wrong_copy' else None)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    frame = post_notice(mode)
    if mode == 'valid':
        assert await phone._dismiss_notification_intro(frame)
        assert client.phone_command.await_args.args == ('PAD', 'input tap 925 1414')
        with pytest.raises(VMOSCloudError):await phone._dismiss_notification_intro(frame)
    elif mode == 'unknown':assert not await phone._dismiss_notification_intro(frame)
    else:
        with pytest.raises(VMOSCloudError):await phone._dismiss_notification_intro(frame)
    inputs = [c for c in client.phone_command.await_args_list if c.args[1].startswith('input tap')]
    assert len(inputs) == (1 if mode == 'valid' else 0)


@pytest.mark.parametrize('mode', ['valid', 'no_native_close', 'double_native_close', 'outside_modal', 'disabled'])
async def test_wrapped_post_notice_uses_exact_native_close_when_ocr_misses_x(monkeypatch, mode):
    frame = post_notice()
    frame = PhoneScreen((ScreenLine('узнавайте о первых',100,1500,1000,1580),
                         ScreenLine('реакциях на свою',100,1610,1000,1690),
                         ScreenLine('новую публикацию',100,1720,1000,1800),
                         frame.lines[2]), frame.image)
    client = SimpleNamespace(phone_command=AsyncMock())
    phone = TikTokPhone(client, 'PAD', 'owner', android_user_id=12)
    phone._foreground = AsyncMock();phone.profile._native_tap = AsyncMock()
    target = {'resource-id':phone.package_name+':id/e_w', 'clickable':'true', 'enabled':'true', 'bounds':'[888,1229][1035,1376]'}
    if mode == 'outside_modal':target['bounds']='[888,200][1035,300]'
    if mode == 'disabled':target['enabled']='false'
    nodes=[] if mode == 'no_native_close' else [target,target] if mode == 'double_native_close' else [target]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes', AsyncMock(return_value=nodes))
    if mode == 'valid':
        assert await phone._dismiss_notification_intro(frame)
        phone.profile._native_tap.assert_awaited_once_with(target)
        with pytest.raises(VMOSCloudError):await phone._dismiss_notification_intro(frame)
    else:
        with pytest.raises(VMOSCloudError):await phone._dismiss_notification_intro(frame)
        phone.profile._native_tap.assert_not_awaited()


@pytest.mark.parametrize('mode', ['valid_ru', 'valid_en', 'valid_play_icon', 'wrong_footer', 'missing_owner', 'wrong_copy', 'no_menu'])
async def test_own_video_footer_ocr_recovery_requires_verified_grid_and_copy(monkeypatch, mode):
    from datetime import datetime,UTC
    class MenuReached(Exception):pass
    phone=TikTokPhone(SimpleNamespace(screenshot=AsyncMock(),phone_command=AsyncMock()),'PAD','owner',android_user_id=13)
    phone.phone_review_proof.update(owner_handle_verified=mode!='missing_owner',public_grid_verified=True)
    phone._foreground=AsyncMock(side_effect=VMOSCloudError('wrong copy') if mode=='wrong_copy' else None)
    phone._tap=AsyncMock(side_effect=MenuReached());phone.profile.back=AsyncMock()
    frame=PhoneScreen((),b'frame')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(return_value=frame))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep',AsyncMock())
    monkeypatch.setattr(PhoneScreen,'video_menu_y',lambda _self:None if mode=='no_menu' else 1800)
    def regional(_screen,box,**_kw):
        if mode=='valid_en':return 'Views: 1.2K'
        if mode=='wrong_footer':return 'other views here'
        if mode=='valid_play_icon' and box[0]<100:return 'D просмотры: 0'
        return 'Просмотры: 0'
    monkeypatch.setattr(PhoneScreen,'region_text',regional)
    if mode.startswith('valid'):
        with pytest.raises(MenuReached):await phone._share_url(datetime.now(UTC),selected_video=True)
        assert phone._tap.await_args.args==(990,1800)
    elif mode=='wrong_copy':
        with pytest.raises(VMOSCloudError):await phone._share_url(datetime.now(UTC),selected_video=True)
        phone._tap.assert_not_awaited()
    else:
        assert await phone._share_url(datetime.now(UTC),selected_video=True) is None
        phone._tap.assert_not_awaited()
