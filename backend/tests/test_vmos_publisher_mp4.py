"""A valid processed MP4 can survive a legacy storage key without a suffix."""

import pytest
from unittest.mock import AsyncMock

from app.services import vmos_video
from app.services.ffmpeg import MediaInfo
from app.services.publisher import PublishError
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import TikTokPhone
from app.services.vmos_publisher import (_completed_video_filename,
                                         _music_rights_confirmed,
                                         _transfer_source,
                                         _verify_phone_before_transfer,
                                         validate_phone_caption)


async def test_vendor_upload_outage_uses_signed_origin_with_file_verification(tmp_path):
    from types import SimpleNamespace
    file = tmp_path / "video.mp4"
    vmos = SimpleNamespace(upload_file=AsyncMock(side_effect=VMOSCloudError("upload timeout")),
                           push_video_url=AsyncMock())
    size = 60 * 1024 * 1024
    await _transfer_source(vmos, "PAD", file, "https://nerra.example/signed",
                           "autopost-1-2.mp4", size, "a" * 64)
    vmos.push_video_url.assert_awaited_once_with("PAD", "https://nerra.example/signed",
        "autopost-1-2.mp4", expected_size=size, expected_sha256="a" * 64)


async def test_unknown_phone_transfer_outcome_is_not_repeated(tmp_path):
    from types import SimpleNamespace
    vmos = SimpleNamespace(upload_file=AsyncMock(return_value="https://vendor.example/file"),
                           push_video_url=AsyncMock(side_effect=VMOSCloudError("phone timeout")))
    with pytest.raises(VMOSCloudError, match="phone timeout"):
        await _transfer_source(vmos, "PAD", tmp_path / "video.mp4", "https://nerra.example/signed",
                               "autopost-1-2.mp4", 60 * 1024 * 1024, "a" * 64)
    vmos.push_video_url.assert_awaited_once()


def test_queue_music_approval_does_not_follow_video_to_another_post():
    from types import SimpleNamespace
    from uuid import uuid4
    account_id, other_account = uuid4(), uuid4()
    video = SimpleNamespace(structure_json={})
    approved = SimpleNamespace(account_id=account_id, stats_json={"music_rights_confirmed": True})
    another = SimpleNamespace(account_id=other_account, stats_json=None)
    assert _music_rights_confirmed(approved, video, account_id)
    assert not _music_rights_confirmed(approved, video, other_account)
    assert not _music_rights_confirmed(another, video, other_account)
    approved.stats_json["music_rights_confirmed"] = "true"
    assert not _music_rights_confirmed(approved, video, account_id)


def test_phone_rejects_sixth_hashtag_before_touching_tiktok() -> None:
    validate_phone_caption("Описание #one #two #three #four #five")
    with pytest.raises(PublishError, match="не более 5 хэштегов"):
        validate_phone_caption("Описание #one #two #three #four #five #six")


def test_explicit_owner_policy_applies_to_future_account_publications():
    from types import SimpleNamespace
    from uuid import uuid4
    account_id, owner_id = uuid4(), uuid4()
    policy = {"confirmed": True, "auto_confirm": True,
              "source": "operator_explicit_instruction", "confirmed_by_user_id": str(owner_id)}
    account = SimpleNamespace(id=account_id, user_id=owner_id,
                              classification_json={"publication_music_rights": policy})
    post = SimpleNamespace(account_id=account_id, stats_json={})
    assert _music_rights_confirmed(post, None, account_id, account=account)
    assert not _music_rights_confirmed(post, None, uuid4(), account=account)
    account.user_id = uuid4()
    assert not _music_rights_confirmed(post, None, account_id, account=account)


@pytest.mark.parametrize("override", [False, "true", None])
def test_publication_override_does_not_inherit_owner_music_default(override):
    from types import SimpleNamespace
    from uuid import uuid4
    account_id, owner_id = uuid4(), uuid4()
    account = SimpleNamespace(id=account_id, user_id=owner_id, classification_json={
        "publication_music_rights": {"confirmed": True, "auto_confirm": True,
            "source": "operator_explicit_instruction", "confirmed_by_user_id": str(owner_id)}})
    post = SimpleNamespace(account_id=account_id, stats_json={"music_rights_confirmed": override})
    assert not _music_rights_confirmed(post, None, account_id, account=account)


@pytest.mark.parametrize("policy", [None, {}, {"confirmed": True},
    {"confirmed": "true", "auto_confirm": True, "source": "operator_explicit_instruction"}])
def test_music_default_requires_explicit_complete_owner_statement(policy):
    from types import SimpleNamespace
    from uuid import uuid4
    account_id, owner_id = uuid4(), uuid4()
    account = SimpleNamespace(id=account_id, user_id=owner_id,
                              classification_json={"publication_music_rights": policy})
    post = SimpleNamespace(account_id=account_id, stats_json={})
    assert not _music_rights_confirmed(post, None, account_id, account=account)


def test_reuse_only_complete_video_for_same_post() -> None:
    rows = (
        "Row: 0 _id=68, _display_name=autopost-259-123.mp4, _size=86661405\n"
        "Row: 1 _id=67, _display_name=autopost-258-456.mp4, _size=86661405\n"
    )
    assert _completed_video_filename(rows, 259, 86661405) == "autopost-259-123.mp4"
    assert _completed_video_filename(rows, 259, 86661406) is None
    assert _completed_video_filename(rows, 260, 86661405) is None
    assert _completed_video_filename(rows.splitlines()[1] + "\n" + rows.splitlines()[0],
                                     259, 86661405) is None


@pytest.mark.asyncio
async def test_pretransfer_check_retries_unreadable_tiktok_profile(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD", "wanted")
    verify = AsyncMock(side_effect=[VMOSCloudError("Не удалось распознать нужный профиль TikTok"), False])
    back = AsyncMock()
    monkeypatch.setattr(phone, "verify_account", verify)
    monkeypatch.setattr(phone.profile, "back", back)
    monkeypatch.setattr("app.services.vmos_publisher.asyncio.sleep", AsyncMock())

    await _verify_phone_before_transfer(phone)
    assert verify.await_count == 2
    back.assert_awaited_once()


@pytest.mark.asyncio
async def test_pretransfer_check_does_not_retry_other_identity_errors(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD", "wanted")
    monkeypatch.setattr(phone, "verify_account", AsyncMock(
        side_effect=VMOSCloudError("Нужный TikTok-аккаунт не найден на телефоне")))
    back = AsyncMock()
    monkeypatch.setattr(phone.profile, "back", back)

    with pytest.raises(VMOSCloudError, match="не найден"):
        await _verify_phone_before_transfer(phone)
    back.assert_not_awaited()


@pytest.mark.parametrize('user,package', [(15, 'com.android.mxLauncher3'),
                                       (14, 'com.android.mxLauncher3'),
                                       (15, 'com.other.app')])
async def test_pretransfer_reopens_copy_after_verified_saa_exit_to_launcher(monkeypatch, user, package):
    from types import SimpleNamespace
    focus = f'topResumedActivity=ActivityRecord{{x u{user} {package}/com.android.launcher3.Launcher}}'
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock(return_value=focus)),
                        'PAD', 'wanted', android_user_id=15)
    phone._allow_publish_permissions = AsyncMock()
    phone.verify_account = AsyncMock(side_effect=[VMOSCloudError('На телефоне не открыт TikTok'), False])
    phone.profile.back = AsyncMock()
    monkeypatch.setattr('app.services.vmos_publisher.asyncio.sleep', AsyncMock())
    if user == 15 and package == 'com.android.mxLauncher3':
        await _verify_phone_before_transfer(phone)
        assert phone.verify_account.await_count == 2
    else:
        with pytest.raises(VMOSCloudError): await _verify_phone_before_transfer(phone)
        assert phone.verify_account.await_count == 1
    phone.profile.back.assert_not_awaited()


async def test_extensionless_mp4_is_accepted_by_phone_guard(tmp_path, monkeypatch):
    path = tmp_path / "legacy_mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 24)

    async def probe(_path):
        return MediaInfo(video_codec="h264", container="mov,mp4,m4a,3gp,3g2,mj2")

    monkeypatch.setattr(vmos_video.ff, "probe", probe)
    assert await vmos_video.is_mp4_video(path)

    path.write_bytes(b"\x00\x00\x00\x18ftypqt  " + b"0" * 24)
    assert not await vmos_video.is_mp4_video(path)

