"""Fresh owner proof before Reel creation must survive an OCR false negative."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import InstagramPhone,InstagramAccountMissing
from app.services.vmos_screen import PhoneScreen,ScreenLine


def nodes(handle='expected.profile',*,own=True,enabled=True,package='com.instagram.android'):
    result=[{'package':package,'resource-id':package+':id/action_bar_title','text':handle,
        'class':'android.widget.TextView','enabled':'true','bounds':'[180,80][820,210]'}]
    if own:result.append({'package':package,'resource-id':package+':id/button_container',
        'text':'','content-desc':'Редактировать профиль','class':'android.view.View','enabled':'true' if enabled else 'false'})
    return result


@pytest.mark.parametrize('case',['wrong_ocr','missing_ocr','missing_owner_ocr'])
async def test_exact_native_owner_recovers_incorrect_ocr(monkeypatch,case):
    p=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','expected.profile',android_user_id=17)
    image=PhoneScreen(())
    monkeypatch.setattr(p,'_owner_profile',lambda _:case!='missing_owner_ocr')
    monkeypatch.setattr(p,'_profile_handle',lambda _:'expected.profiIe' if case=='wrong_ocr' else None)
    native=AsyncMock(return_value=nodes())
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',native)
    await p._require_owner_profile(image)
    native.assert_awaited_once_with(p.vmos,'PAD','com.instagram.android')


@pytest.mark.parametrize('observed',[nodes('different.account'),nodes(own=False),nodes(enabled=False),
    nodes(package='other.package'),nodes()+nodes('other.account',own=False)])
async def test_other_ambiguous_or_not_owner_profiles_never_pass(monkeypatch,observed):
    p=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','expected.profile',android_user_id=17)
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=observed))
    with pytest.raises(VMOSCloudError):await p._require_owner_profile(PhoneScreen(()))


async def test_unknown_screen_is_not_reported_as_account_removed(monkeypatch):
    p=InstagramPhone(object(),'PAD','expected.profile')
    with pytest.raises(VMOSCloudError) as error:await p._require_owner_profile(PhoneScreen(()))
    assert not isinstance(error.value,InstagramAccountMissing)


async def test_edit_profile_words_in_bio_are_not_ownership_proof(monkeypatch):
    p=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','expected.profile')
    observed=nodes();observed[1]['resource-id']='com.instagram.android:id/profile_header_bio_text'
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=observed))
    with pytest.raises(VMOSCloudError):await p._require_owner_profile(PhoneScreen(()))


async def test_prepare_reel_uses_fresh_identity_proof_before_tapping_create(monkeypatch):
    p=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','expected.profile',android_user_id=17)
    monkeypatch.setattr(p,'_latest_video_is_expected',AsyncMock())
    monkeypatch.setattr(p,'verify_account',AsyncMock())
    monkeypatch.setattr(p,'_screen',AsyncMock(return_value=PhoneScreen(())))
    native=AsyncMock(return_value=nodes())
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',native)
    tap=AsyncMock(side_effect=RuntimeError('identity verified, create reached'))
    monkeypatch.setattr(p,'_tap',tap)
    with pytest.raises(RuntimeError,match='identity verified'):await p.prepare_reel('autopost-12-3.mp4')
    tap.assert_awaited_once_with(60,150)


@pytest.mark.parametrize('gallery',['matching','other_video','provider_unavailable'])
async def test_instagram_clone_uses_its_own_media_store(monkeypatch,gallery):
    calls=[]
    name='autopost-12-345.mp4'
    async def command(_pad,script):
        calls.append(script)
        if script.startswith('content query --user 17 '):
            if gallery=='provider_unavailable':return 'android.os.DeadObjectException'
            return f'_display_name={name if gallery=="matching" else "other.mp4"}, _size=123'
        if script.startswith('ls -t /data/media/17/'):
            return f'/data/media/17/DCIM/{name}'
        raise AssertionError('Must query the assigned clone, never the primary user')
    vmos=SimpleNamespace(phone_video_matches=AsyncMock(return_value=True),phone_command=command)
    p=InstagramPhone(vmos,'PAD','expected.profile',android_user_id=17,
        expected_video_size=123,expected_video_sha256='a'*64)
    copy=AsyncMock()
    monkeypatch.setattr('app.services.vmos_video.prepare_clone_video',copy)
    if gallery=='other_video':
        with pytest.raises(VMOSCloudError,match='не первый'):await p._latest_video_is_expected(name)
    else:await p._latest_video_is_expected(name)
    copy.assert_awaited_once_with(vmos,'PAD',name,android_user_id=17,
        package_name='com.instagram.android',expected_sha256='a'*64)


async def test_instagram_does_not_use_gallery_when_clone_transfer_fails(monkeypatch):
    vmos=SimpleNamespace(phone_video_matches=AsyncMock(return_value=True),phone_command=AsyncMock())
    p=InstagramPhone(vmos,'PAD','expected.profile',android_user_id=17,
        expected_video_size=123,expected_video_sha256='a'*64)
    monkeypatch.setattr('app.services.vmos_video.prepare_clone_video',AsyncMock(side_effect=VMOSCloudError('clone checksum mismatch')))
    with pytest.raises(VMOSCloudError,match='checksum'):await p._latest_video_is_expected('autopost-12-345.mp4')
    vmos.phone_command.assert_not_awaited()
