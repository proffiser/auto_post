from unittest.mock import AsyncMock

import pytest

from app.services import vmos_publisher as publisher
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_native_identity import NativeScreenReadUnavailable, read_native_profile_nodes
from app.services.vmos_phone_instagram import (
    InstagramPhone, InstagramAccountMissing, InstagramSecurityChallenge, InstagramPublishUncertain,
)


@pytest.mark.parametrize('reply,busy', [('NERRA_UI_BUSY', True), ('NERRA_UI_UNAVAILABLE', False), ('invalid', False)])
async def test_unreadable_hierarchy_is_not_reported_as_tiktok_logout(reply, busy, monkeypatch):
    monkeypatch.setattr('app.services.vmos_native_snapshot.read_busy_nodes', AsyncMock(return_value=None))
    client=type('Client',(),{})()
    client.phone_command=AsyncMock(side_effect=[reply,''])
    with pytest.raises(NativeScreenReadUnavailable) as failure:
        await read_native_profile_nodes(client,'PAD','com.instagram.android')
    assert (failure.value.reason=='busy') is busy
    assert 'TikTok' not in str(failure.value)
    assert 'Проверка аккаунта не завершена' in str(failure.value)
    assert client.phone_command.call_args_list[-1].args[1].endswith('.log')


async def test_busy_read_navigates_once_then_requires_a_full_identity_check():
    phone=InstagramPhone(object(),'PAD','expected',android_user_id=17)
    phone.verify_account=AsyncMock(side_effect=[NativeScreenReadUnavailable('busy'),None])
    phone._recover_busy_native_profile=AsyncMock()
    await publisher._verify_phone_before_transfer(phone)
    assert phone.verify_account.await_count==2
    phone._recover_busy_native_profile.assert_awaited_once()
    assert not phone.phone_review_proof


@pytest.mark.parametrize('second_error',[NativeScreenReadUnavailable('busy'),InstagramAccountMissing('wrong owner')])
async def test_second_failure_stops_without_another_navigation(second_error):
    phone=InstagramPhone(object(),'PAD','expected',android_user_id=17)
    phone.verify_account=AsyncMock(side_effect=[NativeScreenReadUnavailable('busy'),second_error])
    phone._recover_busy_native_profile=AsyncMock()
    with pytest.raises(type(second_error)):
        await publisher._verify_phone_before_transfer(phone)
    assert phone.verify_account.await_count==2
    phone._recover_busy_native_profile.assert_awaited_once()


@pytest.mark.parametrize('failure',[NativeScreenReadUnavailable(),VMOSCloudError('network'),InstagramSecurityChallenge()])
async def test_unknown_screen_or_authentication_failure_never_uses_navigation_recovery(failure):
    phone=InstagramPhone(object(),'PAD','expected',android_user_id=17)
    phone.verify_account=AsyncMock(side_effect=failure)
    phone._recover_busy_native_profile=AsyncMock()
    with pytest.raises(type(failure)):
        await publisher._verify_phone_before_transfer(phone)
    phone._recover_busy_native_profile.assert_not_awaited()


async def test_recovery_targets_only_the_bound_user_and_package(monkeypatch):
    client=type('Client',(),{})()
    client.phone_command=AsyncMock(side_effect=['mCurrentFocus=Window{x u17 com.instagram.android/.activity.MainTabActivity}', 'Status: ok'])
    phone=InstagramPhone(client,'PAD','expected',android_user_id=17)
    phone._screen=AsyncMock()
    phone._app_focused=AsyncMock(return_value=True)
    monkeypatch.setattr('app.services.vmos_phone_instagram._for_you_reels_feed',lambda screen,**kwargs:True)
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    await phone._recover_busy_native_profile()
    commands=[call.args[1] for call in client.phone_command.call_args_list]
    assert commands[-1]=="am start -W --user 17 -a android.intent.action.VIEW -d 'instagram://user?username=expected' -p com.instagram.android"
    assert not phone.phone_review_proof


async def test_wrong_android_copy_cannot_be_navigated(monkeypatch):
    client=type('Client',(),{})();client.phone_command=AsyncMock(return_value='other focus')
    phone=InstagramPhone(client,'PAD','expected',android_user_id=17)
    phone._screen=AsyncMock();phone._app_focused=AsyncMock(return_value=False)
    monkeypatch.setattr('app.services.vmos_phone_instagram._for_you_reels_feed',lambda screen,**kwargs:True)
    with pytest.raises(InstagramAccountMissing):await phone._recover_busy_native_profile()
    assert client.phone_command.await_count==1


@pytest.mark.parametrize('checkpoint',['submit_intent','publish_tap_acknowledged','submit_completed'])
async def test_recovery_never_navigates_after_submission(checkpoint):
    client=type('Client',(),{})();client.phone_command=AsyncMock()
    phone=InstagramPhone(client,'PAD','expected',android_user_id=17)
    phone.phone_review_proof={checkpoint:True};phone._screen=AsyncMock()
    with pytest.raises(InstagramPublishUncertain):await phone._recover_busy_native_profile()
    client.phone_command.assert_not_awaited();phone._screen.assert_not_awaited()


async def test_security_challenge_is_preserved():
    client=type('Client',(),{})();client.phone_command=AsyncMock()
    phone=InstagramPhone(client,'PAD','expected',android_user_id=17)
    phone._screen=AsyncMock(side_effect=InstagramSecurityChallenge())
    with pytest.raises(InstagramSecurityChallenge):await phone._recover_busy_native_profile()
    client.phone_command.assert_not_awaited()


async def test_unknown_screen_or_composer_is_preserved(monkeypatch):
    client=type('Client',(),{})();client.phone_command=AsyncMock()
    phone=InstagramPhone(client,'PAD','expected',android_user_id=17)
    phone._screen=AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_instagram._for_you_reels_feed',lambda screen,**kwargs:False)
    with pytest.raises(VMOSCloudError,match='Текущий экран сохранён'):
        await phone._recover_busy_native_profile()
    client.phone_command.assert_not_awaited()


@pytest.mark.parametrize('activity',['.activity.PostCaptureActivity','.activity.LoginActivity','com.instagram.challenge.activity.ChallengeActivity'])
async def test_busy_recovery_never_navigates_out_of_another_activity(monkeypatch,activity):
    client=type('Client',(),{})()
    client.phone_command=AsyncMock(return_value='mCurrentFocus=Window{x u17 com.instagram.android/'+activity+'}')
    phone=InstagramPhone(client,'PAD','expected',android_user_id=17)
    phone._screen=AsyncMock();phone._app_focused=AsyncMock(return_value=True)
    monkeypatch.setattr('app.services.vmos_phone_instagram._for_you_reels_feed',lambda screen,**kwargs:True)
    with pytest.raises(VMOSCloudError,match='Текущий экран сохранён'):
        await phone._recover_busy_native_profile()
    assert client.phone_command.await_count==1
