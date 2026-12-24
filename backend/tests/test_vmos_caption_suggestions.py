from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


def nodes():
    return [
        {'class':'android.widget.EditText','text':'Actual caption #gaming','enabled':'true'},
        {'class':'android.widget.Button','text':'Хэштеги','enabled':'true'},
        {'class':'android.widget.Button','text':'Упомянуть','enabled':'true'},
        {'class':'android.widget.Button','text':'','content-desc':'Назад','clickable':'true',
         'enabled':'true','bounds':'[16,63][131,179]'},
    ]


@pytest.mark.parametrize('mode', ['known', 'wrong_copy', 'ambiguous', 'no_caption', 'wrong_bounds'])
async def test_caption_back_requires_specific_editor_and_bound_copy(monkeypatch, mode):
    phone = TikTokPhone(SimpleNamespace(), 'PAD', 'wanted', android_user_id=14,
                        package_name='com.ss.android.ugc.trill')
    rows = nodes()
    if mode == 'ambiguous': rows.append(dict(rows[-1]))
    if mode == 'no_caption': rows[0]['text'] = 'No hashtag'
    if mode == 'wrong_bounds': rows[-1]['bounds'] = '[900,63][1050,179]'
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',
                        AsyncMock(return_value=rows))
    phone._foreground = AsyncMock(side_effect=VMOSCloudError('wrong copy') if mode == 'wrong_copy' else None)
    phone.profile._native_tap = AsyncMock()
    if mode == 'wrong_copy':
        with pytest.raises(VMOSCloudError): await phone._close_caption_suggestions()
    else:
        assert await phone._close_caption_suggestions() is (mode == 'known')
    assert phone.profile._native_tap.await_count == (1 if mode == 'known' else 0)


@pytest.mark.parametrize('unchanged', [False, True])
async def test_hidden_keyboard_suggestions_use_app_back_once_and_preserve_caption(monkeypatch, unchanged):
    client = SimpleNamespace(phone_command=AsyncMock(return_value='mInputShown=false'), screenshot=object())
    phone = TikTokPhone(client, 'PAD', 'wanted', android_user_id=14)
    suggestions = PhoneScreen((ScreenLine('#gaming', 10, 1100, 500, 1150),))
    form = PhoneScreen((ScreenLine('Эту публикацию могут', 100, 1050, 900, 1100),))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',
                        AsyncMock(side_effect=[suggestions, suggestions if unchanged else form]))
    phone._publish_button = AsyncMock(side_effect=VMOSCloudError('hidden by suggestions'))
    phone._close_caption_suggestions = AsyncMock(return_value=True)
    phone.profile.back = AsyncMock()
    if unchanged:
        with pytest.raises(VMOSCloudError, match='повторное нажатие остановлено'):
            await phone._restore_publish_form_after_caption()
    else:
        await phone._restore_publish_form_after_caption()
    phone._close_caption_suggestions.assert_awaited_once()
    phone.profile.back.assert_not_awaited()


async def test_caption_restore_recognizes_returned_video_editor_before_publish_probe(monkeypatch):
    client = SimpleNamespace(phone_command=AsyncMock(return_value='mInputShown=false'), screenshot=object())
    phone = TikTokPhone(client, 'PAD', 'wanted', android_user_id=17)
    editor = PhoneScreen((ScreenLine('обави...узыку', 300, 190, 760, 280),
                          ScreenLine('Далее', 740, 2140, 870, 2200)), image=b'frame')
    form = PhoneScreen((ScreenLine('Эту публикацию могут', 100, 800, 900, 880),))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[editor, form]))
    monkeypatch.setattr(PhoneScreen, 'red_pixels', lambda _self, _box: 10000)
    phone._foreground = AsyncMock()
    phone._publish_button = AsyncMock(side_effect=AssertionError('do not dump a playing editor'))
    phone._tap = AsyncMock()
    phone.profile.back = AsyncMock()
    await phone._restore_publish_form_after_caption()
    phone._foreground.assert_awaited_once()
    phone._tap.assert_awaited_once_with(805, 2170)
    phone.profile.back.assert_not_awaited()
