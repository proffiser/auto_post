from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('wrong_user', [False, True])
async def test_optional_system_permission_after_send_uses_existing_bound_decline(monkeypatch, wrong_user):
    phone = TikTokPhone(SimpleNamespace(screenshot=object()), 'PAD', 'wanted', android_user_id=17)
    permission = PhoneScreen((ScreenLine('TikTok toegang geven tot je contacten?', 100, 1000, 900, 1100),))
    feed = PhoneScreen((ScreenLine('Рекомендации', 500, 200, 900, 260),
                        ScreenLine('Главная', 30, 2300, 200, 2370),
                        ScreenLine('Профиль', 850, 2300, 1050, 2370)))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[permission, feed]))
    decline = AsyncMock(side_effect=VMOSCloudError('wrong user') if wrong_user else [True, False])
    monkeypatch.setattr('app.services.vmos_android_profiles.dismiss_notification_permission', decline)
    phone.profile.dismiss_optional_data_prompt = AsyncMock(return_value=False)
    phone._tap = AsyncMock()
    if wrong_user:
        with pytest.raises(VMOSCloudError): await phone._complete_publish_confirmations()
    else:
        await phone._complete_publish_confirmations()
        assert phone.phone_review_proof['optional_permissions_declined'] is True
        assert phone.phone_review_proof['publish_phase'] == 'optional_permissions_declined'
    assert decline.await_args_list[0].kwargs == {'android_user_id': 17}
    phone._tap.assert_not_awaited()
