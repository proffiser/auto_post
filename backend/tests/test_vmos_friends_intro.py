from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone, PhoneSubmissionIncomplete
from app.services.vmos_screen import PhoneScreen, ScreenLine


def frame():
    return PhoneScreen((ScreenLine('Посмотрите публикации друзей', 100, 1500, 900, 1650),
                        ScreenLine('Рекомендовать ваш аккаунт другим', 90, 2000, 990, 2100)))


def native():
    return [{'text': 'Посмотрите публикации друзей'},
            {'text': 'Рекомендовать ваш аккаунт другим'},
            {'class': 'android.widget.Button', 'text': 'OK', 'enabled': 'true',
             'clickable': 'true', 'bounds': '[80,2250][1000,2370]'}]


@pytest.mark.parametrize('mode', ['valid', 'wrong_copy', 'unsubmitted', 'changed', 'ambiguous', 'unchanged'])
async def test_friends_intro_is_informational_bound_and_dismissed_only_once(monkeypatch, mode):
    phone = TikTokPhone(SimpleNamespace(), 'PAD', 'wanted', android_user_id=14)
    phone.phone_review_proof.update(submit_intent=True, publish_tap_acknowledged=True)
    rows = native()
    if mode == 'unsubmitted': phone.phone_review_proof['submit_intent'] = False
    if mode == 'changed': rows[0]['text'] = 'Other confirmation'
    if mode == 'ambiguous': rows.append(dict(rows[-1]))
    if mode == 'unchanged': phone.phone_review_proof['friends_intro_dismissed'] = True
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes', AsyncMock(return_value=rows))
    phone._foreground = AsyncMock(side_effect=VMOSCloudError('wrong copy') if mode == 'wrong_copy' else None)
    phone.profile._native_tap = AsyncMock()
    if mode in {'changed', 'ambiguous', 'unchanged'}:
        with pytest.raises(PhoneSubmissionIncomplete): await phone._dismiss_friends_feed_intro(frame())
    elif mode == 'wrong_copy':
        with pytest.raises(VMOSCloudError): await phone._dismiss_friends_feed_intro(frame())
    else:
        assert await phone._dismiss_friends_feed_intro(frame()) is (mode == 'valid')
    assert phone.profile._native_tap.await_count == (1 if mode == 'valid' else 0)


async def test_friends_intro_closes_before_normal_feed_acceptance(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=object()), 'PAD', 'wanted', android_user_id=14)
    phone.phone_review_proof.update(submit_intent=True, publish_tap_acknowledged=True)
    feed = PhoneScreen((ScreenLine('Рекомендации', 500, 200, 900, 260),
                        ScreenLine('Главная', 30, 2300, 200, 2370),
                        ScreenLine('Профиль', 850, 2300, 1050, 2370)))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[frame(), feed]))
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes', AsyncMock(return_value=native()))
    phone._foreground = AsyncMock()
    phone.profile._native_tap = AsyncMock()
    phone.profile.dismiss_optional_data_prompt = AsyncMock(return_value=False)
    await phone._complete_publish_confirmations()
    phone.profile._native_tap.assert_awaited_once()
    assert phone.phone_review_proof['friends_intro_dismissed'] is True
    assert not phone.phone_review_proof.get('submit_completed')
