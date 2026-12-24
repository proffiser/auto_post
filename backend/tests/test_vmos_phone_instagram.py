"""Instagram phone actions must verify the selected account before acting."""

from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_instagram import (InstagramAccountMissing,
                                               InstagramPhone,
                                               InstagramPublishUncertain,InstagramSecurityChallenge)
from app.services.vmos_screen import PhoneScreen, ScreenLine


def screen(*rows: tuple[str, int, int]) -> PhoneScreen:
    return PhoneScreen(tuple(ScreenLine(text, x, y - 20, x + 120, y + 20)
                             for text, x, y in rows))


@pytest.mark.asyncio
@pytest.mark.parametrize('user,known_panel',[(17,True),(12,True),(17,False)])
async def test_edits_install_offer_is_closed_only_in_its_bound_copy(monkeypatch,user,known_panel):
    client=SimpleNamespace(phone_command=AsyncMock(return_value=f'mCurrentFocus=Window{{x u{user} com.instagram.android/com.instagram.modal.ModalActivity}}'))
    phone=InstagramPhone(client,'PAD','account',android_user_id=17)
    offer=screen(('Сделайте свои',250,1620),('помощью Edits',250,1780),('приложении для создания',50,2150))
    editor=screen(('Редактировать видео',100,2150),('Субтитры',650,1800))
    nodes=[{'text':'Сделайте свои видео лучше с помощью Edits'},
           {'content-desc':'Закрыть панель','clickable':'true'}] if known_panel else []
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    phone._back=AsyncMock();phone._screen=AsyncMock(return_value=editor)
    if user==17 and known_panel:
        assert await phone._dismiss_edits_promotion(offer) is editor
        phone._back.assert_awaited_once()
    else:
        with pytest.raises(VMOSCloudError):await phone._dismiss_edits_promotion(offer)
        phone._back.assert_not_awaited()


def inline_preview(monkeypatch, *, badge=True, blue=True):
    from io import BytesIO
    from PIL import Image, ImageDraw
    image = Image.new('RGB', (1080, 2400), 'black')
    if blue:
        ImageDraw.Draw(image).ellipse((920, 30, 1030, 145), fill=(20, 130, 240))
    data = BytesIO(); image.save(data, format='PNG')
    monkeypatch.setattr(PhoneScreen, 'region_text', lambda *_a, **_kw: 'Try Edits' if badge else '')
    return PhoneScreen((), image=data.getvalue())


@pytest.mark.parametrize('badge,blue,expected', [(True,True,True),(False,True,False),(True,False,False)])
def test_inline_preview_requires_badge_and_undimmed_next(monkeypatch, badge, blue, expected):
    assert InstagramPhone._inline_reel_preview(inline_preview(monkeypatch,badge=badge,blue=blue)) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize('user', [12, 11])
async def test_inline_preview_advances_once_only_in_bound_copy(monkeypatch, user):
    client=SimpleNamespace(phone_command=AsyncMock(return_value=f'mCurrentFocus=Window{{x u{user} com.instagram.android/com.instagram.modal.ModalActivity}}'))
    phone=InstagramPhone(client,'PAD','account',android_user_id=12)
    preview=inline_preview(monkeypatch)
    caption=screen(('Новое видео Reels',200,130),('Добавьте подпись',100,1130))
    phone._screen=AsyncMock(side_effect=[preview,preview,caption])
    phone._tap=AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    if user==12:
        assert await phone._finish_reel_preparation() is caption
        phone._tap.assert_awaited_once_with(974,90)
    else:
        with pytest.raises(VMOSCloudError,match='другой копии'):
            await phone._finish_reel_preparation()
        phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_share_readiness_waits_before_first_tap_without_repeating_submit(monkeypatch):
    phone=InstagramPhone(object(),'PAD','account')
    form=screen(('Новое видео Reels',200,130))
    feed=screen(('Reels',200,130))
    phone._screen=AsyncMock(side_effect=[form,feed])
    phone._reel_share_button=AsyncMock(side_effect=[VMOSCloudError('not ready'),(800,2080)])
    phone._tap=AsyncMock()
    phone.on_publish_progress=AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    await phone._submit_reel(form)
    phone._tap.assert_awaited_once_with(800,2080)
    assert phone.phone_review_proof['submit_completed'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('user,app,allowed',[(12,'Instagram',True),(11,'Instagram',False),(12,'TikTok',False)])
async def test_required_permissions_check_app_and_android_user(monkeypatch,user,app,allowed):
    client=SimpleNamespace(phone_command=AsyncMock(return_value=f'mCurrentFocus=Window{{x u{user} com.android.permissioncontroller/.GrantPermissionsActivity}}'))
    phone=InstagramPhone(client,'PAD','account',android_user_id=12)
    prompt=screen((f'Разрешить {app} снимать фото и видео?',100,1000),('ПРИ ИСПОЛЬЗОВАНИИ ПРИЛОЖЕНИЯ',100,1400))
    ready=screen(('account',200,130))
    phone._tap=AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_instagram.read_screen',AsyncMock(return_value=ready))
    if app!='Instagram':
        assert await phone._allow_reel_permissions(prompt) is prompt
        phone._tap.assert_not_awaited()
    elif allowed:
        assert await phone._allow_reel_permissions(prompt) is ready
        phone._tap.assert_awaited_once()
    else:
        with pytest.raises(VMOSCloudError,match='другой копии'):
            await phone._allow_reel_permissions(prompt)
        phone._tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('known_hint', [True, False])
async def test_preview_hint_requires_exact_message_and_bound_app(monkeypatch, known_hint):
    client=SimpleNamespace(phone_command=AsyncMock(return_value='mCurrentFocus=Window{x u12 com.instagram.android/com.instagram.modal.ModalActivity}'))
    phone=InstagramPhone(client,'PAD','account',android_user_id=12)
    nodes=[{'text':'Проведите по экрану вверх или вниз, чтобы установить размер для режима предпросмотра.' if known_hint else 'Другая подсказка'},
           {'text':'Понятно','bounds':'[462,1437][619,1484]','enabled':'true'}]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    before=screen(('Подсказка',100,1000));after=screen(('Edits',300,90))
    phone._screen=AsyncMock(return_value=after)
    assert await phone._dismiss_preview_size_notice(before) is (after if known_hint else before)
    commands=[call.args[1] for call in client.phone_command.await_args_list]
    assert sum(command.startswith('input tap') for command in commands)==int(known_hint)


@pytest.mark.asyncio
async def test_native_share_container_and_text_are_one_button(monkeypatch):
    client=SimpleNamespace(phone_command=AsyncMock())
    phone=InstagramPhone(client,'PAD','account')
    nodes=[{'resource-id':'com.instagram.android:id/share_button','content-desc':'Поделиться',
            'bounds':'[563,2025][1035,2149]','clickable':'true','enabled':'true'},
           {'text':'Поделиться','bounds':'[688,2060][909,2113]','clickable':'false','enabled':'true'}]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    monkeypatch.setattr(phone,'_blue_button_visible',lambda *_:True)
    frame=screen(('Новое видео Reels',200,130))
    assert await phone._reel_share_button(frame)==(799,2087)


@pytest.mark.parametrize('component,expected',[
    ('u11 com.instagram.android/com.instagram.challenge.activity.ChallengeActivity',InstagramSecurityChallenge),
    ('u11 com.instagram.android/com.instagram.android.activity.MainTabActivity',None),
    ('u10 com.instagram.android/com.instagram.challenge.activity.ChallengeActivity',InstagramAccountMissing),
])
async def test_human_verification_requires_exact_bound_challenge_activity(monkeypatch,component,expected):
    client=SimpleNamespace(phone_command=AsyncMock(return_value=f'mCurrentFocus=Window{{x {component}}}'))
    phone=InstagramPhone(client,'PAD','account',android_user_id=11)
    prompt=screen(('Чтобы использовать свой профиль, подтвердите, что',100,900),('вы — человек',100,1000))
    monkeypatch.setattr('app.services.vmos_phone_instagram.read_screen',AsyncMock(return_value=prompt))
    if expected:
        with pytest.raises(expected):await phone._screen()
    else:
        assert await phone._screen() is prompt


@pytest.mark.parametrize('component,expected', [
    ('u11 com.instagram.android/com.instagram.challenge.activity.ChallengeActivity', InstagramSecurityChallenge),
    ('u10 com.instagram.android/com.instagram.challenge.activity.ChallengeActivity', InstagramAccountMissing),
    ('u11 com.instagram.android/com.instagram.android.activity.MainTabActivity', None),
])
async def test_phone_number_challenge_is_reported_without_entering_number(monkeypatch,component,expected):
    client=SimpleNamespace(phone_command=AsyncMock(return_value=f'mCurrentFocus=Window{{x {component}}}'))
    phone=InstagramPhone(client,'PAD','account',android_user_id=11)
    prompt=screen(('Введите свой номер мобильного телефона',100,400),
                  ('Подтвердите этот номер с помощью кода в SMS или WhatsApp',100,650))
    monkeypatch.setattr('app.services.vmos_phone_instagram.read_screen',AsyncMock(return_value=prompt))
    if expected:
        with pytest.raises(expected):await phone._screen()
    else:assert await phone._screen() is prompt
    assert all(call.args[1].startswith('dumpsys window') for call in client.phone_command.call_args_list)


@pytest.mark.parametrize('message',[
    'Проверьте уведомления на другом устройстве',
    'Попытка входа отклонена на другом устройстве',
])
@pytest.mark.parametrize('component,expected',[
    ('u13 com.instagram.android/com.instagram.modal.ModalActivity',InstagramSecurityChallenge),
    ('u12 com.instagram.android/com.instagram.modal.ModalActivity',InstagramAccountMissing),
    ('u13 com.instagram.android/com.instagram.android.activity.MainTabActivity',None),
    ('u13 other.app/com.instagram.modal.ModalActivity',None),
    ('null',None),
])
async def test_login_approval_allows_only_exact_copy_auth_modal(monkeypatch,message,component,expected):
    client=SimpleNamespace(phone_command=AsyncMock(return_value=f'mCurrentFocus=Window{{x {component}}}'))
    phone=InstagramPhone(client,'PAD','account',android_user_id=13)
    prompt=screen((message,100,350))
    monkeypatch.setattr('app.services.vmos_phone_instagram.read_screen',AsyncMock(return_value=prompt))
    if expected:
        with pytest.raises(expected) as error:await phone._screen()
        if expected is InstagramSecurityChallenge:assert 'вход в аккаунт не подтверждён' in str(error.value)
    else:assert await phone._screen() is prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("native_handle", ["long.account.expected", "different.account"])
async def test_truncated_header_uses_exact_native_owner_and_never_switches_clone(monkeypatch, native_handle):
    class Client:
        async def phone_command(self, _pad, _command):
            raise AssertionError("Native query is mocked")
    phone = InstagramPhone(Client(), "PAD", "long.account.expected", android_user_id=10)
    monkeypatch.setattr(phone, "_open_app", AsyncMock())
    monkeypatch.setattr(phone, "_tap", AsyncMock())
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=screen(
        ("long.account... v G", 310, 130), ("Edit profile", 60, 850),
    )))
    monkeypatch.setattr(phone, "_nodes", AsyncMock(return_value=[{
        "resource-id": "com.instagram.android:id/action_bar_title",
        "text": native_handle, "class": "android.widget.TextView",
        "enabled": "true", "bounds": "[315,68][734,226]",
    }]))
    if native_handle == "long.account.expected":
        await phone.verify_account()
    else:
        with pytest.raises(InstagramAccountMissing):
            await phone.verify_account()
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_profile_requires_exact_handle(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    monkeypatch.setattr(phone, "_open_app", AsyncMock())
    monkeypatch.setattr(phone, "_tap", AsyncMock())
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=screen(
        ("other.account v G", 310, 130), ("Редактировать про...", 60, 850),
    )))

    with pytest.raises(InstagramAccountMissing):
        await phone.verify_account()
    # The only allowed tap opens the switcher; no editor or Share tap occurs.
    assert phone._tap.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('title', ['Ваш Аккаунт Meta', 'Ваш Аккаунт Мета'])
async def test_meta_ready_notice_is_closed_before_owner_profile_navigation(monkeypatch, title):
    phone = InstagramPhone(object(), "PAD", "right.account", android_user_id=10)
    notice = screen((title, 100, 900), ("готов", 400, 1050),
                    ("В этом аккаунте только ваш профиль Instagram.", 100, 2050))
    owner = screen(("right.account", 310, 130), ("Edit profile", 60, 850))
    monkeypatch.setattr(phone, "_open_app", AsyncMock())
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=[notice, owner]))
    back = AsyncMock()
    monkeypatch.setattr(phone, "_back", back)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    await phone.verify_account()
    back.assert_awaited_once()
    tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_meta_notice_handler_does_not_dismiss_account_verification(monkeypatch):
    phone = InstagramPhone(object(), "PAD", "right.account")
    challenge = screen(("Подтвердите аккаунт Meta", 100, 900),
                       ("Введите код подтверждения", 100, 1100))
    back = AsyncMock()
    monkeypatch.setattr(phone, "_back", back)
    assert await phone._dismiss_meta_ready_notice(challenge) is challenge
    back.assert_not_awaited()


@pytest.mark.parametrize('after_profile_tap',[False,True])
async def test_late_meta_ready_notice_is_dismissed_after_loading(monkeypatch,after_profile_tap):
    phone=InstagramPhone(object(),'PAD','right.account',android_user_id=11)
    loading=screen(('Загрузка',400,1200))
    notice=screen(('Ваш Аккаунт Meta',100,900),('готов',400,1050),
                  ('В этом аккаунте только ваш профиль Instagram.',100,2050))
    owner=screen(('right.account',310,130),('Edit profile',60,850))
    monkeypatch.setattr(phone,'_open_app',AsyncMock())
    monkeypatch.setattr(phone,'_screen',AsyncMock(side_effect=[loading]*(5 if after_profile_tap else 1)+[notice,owner]))
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    back=AsyncMock();tap=AsyncMock()
    monkeypatch.setattr(phone,'_back',back);monkeypatch.setattr(phone,'_tap',tap)
    await phone.verify_account()
    back.assert_awaited_once()
    assert tap.await_count==(1 if after_profile_tap else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["right.account v G", "right.account- G"])
@pytest.mark.parametrize("edit_label", ["Редактировать про...", "Pega ктировать про..."])
@pytest.mark.parametrize("edit_y", [850, 1102])
async def test_owner_profile_accepts_handle_with_ocr_chevron(monkeypatch, header: str,
                                                              edit_label: str, edit_y: int) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    monkeypatch.setattr(phone, "_open_app", AsyncMock())
    monkeypatch.setattr(phone, "_tap", AsyncMock())
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=screen(
        (header, 310, 130), (edit_label, 60, edit_y),
    )))

    await phone.verify_account()
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_accessibility_search_returns_matching_instagram_edit_text() -> None:
    class Vmos:
        async def phone_command(self, _pad, script):
            assert "grep -m 3" in script
            return ('<node text="new name" class="android.widget.EditText" '
                    'package="com.instagram.android" bounds="[40,280][900,460]" />')

    phone = InstagramPhone(Vmos(), "PAD", "right.account")
    assert (await phone._nodes("android.widget.EditText"))[0]["text"] == "new name"


def test_instagram_nested_bio_input_uses_inner_field() -> None:
    outer = {"class": "android.widget.EditText", "bounds": "[45,281][1035,640]", "text": ""}
    inner = {"class": "android.widget.EditText", "bounds": "[90,359][990,640]", "text": "bio"}
    assert InstagramPhone._text_input([outer, inner]) is inner
    with pytest.raises(VMOSCloudError, match="несколько текстовых полей"):
        InstagramPhone._text_input([inner, {**inner, "bounds": "[40,700][900,900]"}])


@pytest.mark.asyncio
async def test_open_editor_returns_from_bio_form(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    bio_form = screen(("Bio", 200, 130))
    editor = screen(("Edit profile", 200, 130), ("right.account", 200, 900))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=[bio_form, editor]))
    back = AsyncMock()
    monkeypatch.setattr(phone, "_back", back)
    monkeypatch.setattr(phone, "verify_account", AsyncMock())

    assert await phone.open_editor() is editor
    back.assert_awaited_once()
    phone.verify_account.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('edit_y', [850, 1102])
async def test_open_editor_uses_verified_profile_button_below_professional_dashboard(monkeypatch, edit_y):
    phone = InstagramPhone(object(), "PAD", "right.account")
    owner = screen(("right.account", 310, 130), ("Редактировать про...", 60, edit_y))
    editor = screen(("Редактировать профиль", 200, 130), ("right.account", 200, 900))
    monkeypatch.setattr(phone, '_screen', AsyncMock(side_effect=[owner, owner, editor]))
    monkeypatch.setattr(phone, 'verify_account', AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone, '_tap', tap)
    assert await phone.open_editor() is editor
    phone.verify_account.assert_awaited_once()
    tap.assert_awaited_once_with(120, edit_y)


@pytest.mark.asyncio
@pytest.mark.parametrize('actual_name', ['Sample nickname', 'Другое имя'])
async def test_nickname_confirmation_requires_exact_requested_name(monkeypatch, actual_name):
    client = SimpleNamespace(phone_command=AsyncMock())
    phone = InstagramPhone(client, "PAD", "right.account")
    dialog = screen(("Вы уверены, что хотите", 300, 950))
    nodes = [
        {'resource-id': 'com.instagram.android:id/igds_alert_dialog_headline',
         'text': f'Вы уверены, что хотите изменить свое имя на {actual_name}?'},
        {'resource-id': 'com.instagram.android:id/igds_alert_dialog_primary_button',
         'text': 'Изменить имя', 'enabled': 'true', 'clickable': 'true',
         'bounds': '[217,1307][863,1444]'},
    ]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes', AsyncMock(return_value=nodes))
    monkeypatch.setattr(phone, '_screen', AsyncMock(return_value=screen(('Edit profile', 200, 130))))
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep', AsyncMock())
    if actual_name == 'Sample nickname':
        await phone._confirm_nickname_change(dialog, 'Sample nickname')
        client.phone_command.assert_awaited_once_with('PAD', 'input tap 540 1375')
    else:
        with pytest.raises(VMOSCloudError, match='другого имени'):
            await phone._confirm_nickname_change(dialog, 'Sample nickname')
        client.phone_command.assert_not_awaited()


@pytest.mark.asyncio
async def test_already_saved_name_is_not_submitted_again(monkeypatch):
    phone = InstagramPhone(object(), 'PAD', 'right.account')
    editor = screen(('Edit profile', 200, 130), ('Имя', 100, 650), ('Sample nickname', 100, 710))
    monkeypatch.setattr(phone, 'open_editor', AsyncMock(return_value=editor))
    tap = AsyncMock()
    monkeypatch.setattr(phone, '_tap', tap)
    await phone._edit_text('nickname', 'Sample nickname')
    tap.assert_not_awaited()


@pytest.mark.parametrize('eventually_ready',[False,True])
async def test_username_save_button_must_be_enabled_before_submission(monkeypatch,eventually_ready):
    client=SimpleNamespace(phone_command=AsyncMock(),phone_input_text=AsyncMock())
    phone=InstagramPhone(client,'PAD','old.account')
    editor=screen(('Edit profile',200,130),('Имя пользователя',100,900),('old.account',100,950))
    form=screen(('Имя пользователя',200,130))
    monkeypatch.setattr(phone,'open_editor',AsyncMock(return_value=editor))
    monkeypatch.setattr(phone,'_screen',AsyncMock(side_effect=[form,form]))
    input_node={'class':'android.widget.EditText','bounds':'[90,359][990,441]','text':'new.account'}
    disabled={'resource-id':'com.instagram.android:id/action_bar_button_action','class':'android.widget.Button','enabled':'false'}
    checks=[[disabled],[{**disabled,'enabled':'true'}]] if eventually_ready else [[disabled]]*3
    monkeypatch.setattr(phone,'_nodes',AsyncMock(side_effect=[[{**input_node,'text':'old.account'}],[input_node],*checks]))
    monkeypatch.setattr(phone,'_blue_check_visible',lambda _:True)
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    taps=AsyncMock(side_effect=[None,None,RuntimeError('save submitted once')] if eventually_ready else None)
    monkeypatch.setattr(phone,'_tap',taps)
    if eventually_ready:
        with pytest.raises(RuntimeError,match='save submitted once'):await phone._edit_text('username','new.account')
    else:
        with pytest.raises(VMOSCloudError,match='не активировал'):await phone._edit_text('username','new.account')
    assert taps.await_count==(3 if eventually_ready else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize('stored', ['Полное описание из нескольких строк', 'Старое описание'])
@pytest.mark.parametrize('keyboard_open', [False, True])
async def test_saved_multiline_bio_is_verified_by_reopening_without_a_second_save(monkeypatch, stored, keyboard_open):
    client = SimpleNamespace(phone_command=AsyncMock(), phone_input_text=AsyncMock())
    phone = InstagramPhone(client, 'PAD', 'right.account')
    editor = screen(('Редактировать профиль', 200, 130), ('Биография', 100, 1200), ('Полное описание…', 100, 1260))
    form = screen(('Биография', 200, 130))
    monkeypatch.setattr(phone, '_screen', AsyncMock(side_effect=[form, form, editor] if keyboard_open else [form, editor]))
    monkeypatch.setattr(phone, '_nodes', AsyncMock(return_value=[{'class':'android.widget.EditText','text':stored}]))
    tap = AsyncMock();back = AsyncMock()
    monkeypatch.setattr(phone, '_tap', tap);monkeypatch.setattr(phone, '_back', back)
    exact = await phone._verify_saved_text(editor, ('Биография',), 'Полное описание из нескольких строк')
    assert exact is (stored == 'Полное описание из нескольких строк')
    tap.assert_awaited_once_with(350, 1250)
    assert back.await_count == (2 if keyboard_open else 1)
    client.phone_input_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_bio_waits_for_editor_row_to_load_before_tapping(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    loading = screen(("Edit profile", 200, 130), ("right.account", 200, 900))
    loaded = screen(("Edit profile", 200, 130),
                    ("right.account", 200, 900), ("Bio", 100, 1270))
    monkeypatch.setattr(phone, "open_editor", AsyncMock(return_value=loading))
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=loaded))
    pause = AsyncMock()
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", pause)
    tap = AsyncMock(side_effect=RuntimeError("row tapped"))
    monkeypatch.setattr(phone, "_tap", tap)

    with pytest.raises(RuntimeError, match="row tapped"):
        await phone._edit_text("bio", "new bio")
    pause.assert_awaited_once_with(1)
    tap.assert_awaited_once_with(350, 1320)


@pytest.mark.asyncio
async def test_reel_refuses_wrong_gallery_file_before_any_tap(monkeypatch) -> None:
    class Vmos:
        async def phone_video_matches(self, *_args):
            return False

    phone = InstagramPhone(Vmos(), "PAD", "right.account",
                           expected_video_size=123,
                           expected_video_sha256="a" * 64)
    monkeypatch.setattr(phone, "_tap", AsyncMock())
    with pytest.raises(VMOSCloudError, match="не совпало"):
        await phone.prepare_reel("autopost-12-3.mp4")
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("newest_is_expected", [True, False])
async def test_reel_checks_newest_file_when_media_provider_is_unavailable(
    newest_is_expected: bool,
) -> None:
    filename = "autopost-366-123.mp4"

    class Vmos:
        async def phone_video_matches(self, *_args):
            return True

        async def phone_command(self, _pad, script):
            if script.startswith("content query"):
                return "Error while accessing provider:media\nandroid.os.DeadObjectException"
            assert "ls -t" in script
            return (f"/sdcard/DCIM/{filename}\n" if newest_is_expected
                    else "/sdcard/DCIM/autopost-365-456.mp4\n")

    phone = InstagramPhone(Vmos(), "PAD", "right.account",
                           expected_video_size=123,
                           expected_video_sha256="a" * 64)
    if newest_is_expected:
        await phone._latest_video_is_expected(filename)
    else:
        with pytest.raises(VMOSCloudError, match="не первый"):
            await phone._latest_video_is_expected(filename)


@pytest.mark.asyncio
async def test_reel_starts_new_video_when_instagram_offers_existing_draft(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    profile = screen(("right.account", 280, 135))
    create = screen(("Создать", 100, 1200), ("Видео Reels", 100, 1400))
    draft_prompt = screen(("черновика?", 300, 1350),
                          ("Начать новое видео", 300, 1950))
    gallery = screen(("Новое видео Reels", 250, 130), ("Видео", 100, 380))
    loading = screen(("Loading", 200, 500))
    editor = screen(("Субтитры", 250, 1800),
                    ("Редактировать видео", 250, 2150))
    caption = screen(("Новое видео Reels", 250, 130), ("Добавьте подпись", 100, 1130))
    monkeypatch.setattr(phone, "_latest_video_is_expected", AsyncMock())
    monkeypatch.setattr(phone, "verify_account", AsyncMock())
    monkeypatch.setattr(phone, "_owner_profile", lambda *_args: True)
    monkeypatch.setattr(phone, "_profile_handle", lambda *_args: "right.account")
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=[
        profile, profile, create, loading, draft_prompt, draft_prompt, gallery, loading, editor, loading, caption,
    ]))
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    assert await phone.prepare_reel("autopost-366-123.mp4") is caption
    assert any(call.args == (360, 1950) for call in tap.await_args_list)
    assert sum(call.args == (360, 1950) for call in tap.await_args_list) == 1
    assert tap.await_args_list[-2].args == (450, 620)
    assert tap.await_args_list[-1].args == (920, 2180)


@pytest.mark.asyncio
async def test_share_timeout_is_uncertain_and_never_retried(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    form = screen(("Новое видео Reels", 200, 130),
                  ("Добавьте подпись и хэштеги", 40, 1130))
    final = screen(("O Reels", 100, 490),
                   ("Ваше видео Reels будет общедоступным", 230, 670),
                   ("Поделиться", 430, 2020))
    monkeypatch.setattr(phone, "prepare_reel", AsyncMock(return_value=form))
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=final))
    monkeypatch.setattr(phone, "_blue_button_visible", lambda *_args: True)
    monkeypatch.setattr(phone,"_reel_share_button",AsyncMock(return_value=(800,2080)))
    taps = AsyncMock(side_effect=[None, VMOSCloudError("timeout")])
    monkeypatch.setattr(phone, "_tap", taps)
    with pytest.raises(InstagramPublishUncertain):
        await phone.publish(filename="autopost-12-3.mp4", caption="")
    assert taps.await_count == 2


@pytest.mark.asyncio
async def test_direct_share_without_confirmation_does_not_retry(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    form = screen(("Новое видео Reels", 200, 130),
                  ("Добавьте подпись и хэштеги", 40, 1130))
    feed = screen(("Reels", 200, 130), ("Друзья", 500, 130))
    monkeypatch.setattr(phone, "prepare_reel", AsyncMock(return_value=form))
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=feed))
    monkeypatch.setattr(phone, "_blue_button_visible", lambda *_args: True)
    monkeypatch.setattr(phone,"_reel_share_button",AsyncMock(return_value=(800,2080)))
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    assert await phone.publish(filename="autopost-12-3.mp4", caption="") is None
    tap.assert_awaited_once_with(800, 2080)


@pytest.mark.asyncio
async def test_delayed_reels_notice_is_confirmed_once(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    form = screen(("Новое видео Reels", 200, 130),
                  ("Добавьте подпись и хэштеги", 40, 1130))
    loading = screen(("Загрузка", 200, 1200))
    notice = screen(("О Reels", 100, 490),
                    ("Ваше видео Reels будет общедоступным", 230, 670),
                    ("Поделиться", 430, 2020))
    monkeypatch.setattr(phone, "prepare_reel", AsyncMock(return_value=form))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=[loading, notice, screen(("Reels",200,130))]))
    monkeypatch.setattr(phone, "_blue_button_visible", lambda *_args: True)
    monkeypatch.setattr(phone,"_reel_share_button",AsyncMock(return_value=(800,2080)))
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    assert await phone.publish(filename="autopost-12-3.mp4", caption="") is None
    assert [call.args for call in tap.await_args_list] == [(800, 2080), (490, 2020)]


@pytest.mark.asyncio
async def test_first_share_tap_timeout_is_uncertain(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    form = screen(("Новое видео Reels", 200, 130),
                  ("Добавьте подпись и хэштеги", 40, 1130))
    monkeypatch.setattr(phone, "prepare_reel", AsyncMock(return_value=form))
    monkeypatch.setattr(phone, "_blue_button_visible", lambda *_args: True)
    monkeypatch.setattr(phone,"_reel_share_button",AsyncMock(return_value=(800,2080)))
    monkeypatch.setattr(phone, "_tap", AsyncMock(side_effect=VMOSCloudError("timeout")))

    with pytest.raises(InstagramPublishUncertain):
        await phone.publish(filename="autopost-12-3.mp4", caption="")


@pytest.mark.asyncio
async def test_unchanged_caption_form_after_share_is_not_tapped_twice(monkeypatch) -> None:
    phone = InstagramPhone(object(), "PAD", "right.account")
    form = screen(("Новое видео Reels", 200, 130),
                  ("Добавьте подпись и хэштеги", 40, 1130),
                  ("Поделиться", 430, 2020))
    monkeypatch.setattr(phone, "prepare_reel", AsyncMock(return_value=form))
    monkeypatch.setattr(phone, "_screen", AsyncMock(return_value=form))
    monkeypatch.setattr(phone, "_blue_button_visible", lambda *_args: True)
    monkeypatch.setattr(phone,"_reel_share_button",AsyncMock(return_value=(800,2080)))
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", AsyncMock())
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    with pytest.raises(InstagramPublishUncertain):
        await phone.publish(filename="autopost-12-3.mp4", caption="")
    tap.assert_awaited_once_with(800, 2080)


@pytest.mark.asyncio
async def test_caption_verification_waits_for_ocr_before_confirming(monkeypatch) -> None:
    caption = "Еще больше интересного ищи в шапке профиля"

    class Vmos:
        phone_input_text = AsyncMock()

    phone = InstagramPhone(Vmos(), "PAD", "right.account")
    form = screen(("Новое видео Reels", 200, 130), ("Добавьте подпись", 40, 1130))
    focused = screen(("OK", 900, 130))
    pending = screen(("OK", 900, 130), ("Еще больше интересного", 40, 250))
    complete = screen(("OK", 900, 130), (caption, 40, 250))
    monkeypatch.setattr(phone, "prepare_reel", AsyncMock(return_value=form))
    monkeypatch.setattr(phone, "_screen", AsyncMock(side_effect=[focused, pending, complete]))
    monkeypatch.setattr("app.services.vmos_phone_instagram.asyncio.sleep", AsyncMock())
    taps = AsyncMock(side_effect=[None, RuntimeError("caption confirmed")])
    monkeypatch.setattr(phone, "_tap", taps)

    with pytest.raises(RuntimeError, match="caption confirmed"):
        await phone.publish(filename="autopost-12-3.mp4", caption=caption)
    assert phone._screen.await_count == 3
    assert taps.await_args_list[-1].args == (995, 135)


@pytest.mark.parametrize('text,expected',[('line one\n#games #news',True),('wrong line\n#games #news',False)])
async def test_native_caption_checks_entire_text_not_only_matching_tail(monkeypatch,text,expected):
    phone=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','account')
    nodes=[{'class':'android.widget.EditText','text':text}]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    assert await phone._native_caption_matches('line one #games #news') is expected


async def test_instagram_submit_intent_is_saved_before_touch(monkeypatch):
    phone=InstagramPhone(object(),'PAD','account')
    form=screen(('Новое видео Reels',200,130),('Поделиться',430,2020))
    monkeypatch.setattr(phone,'_blue_button_visible',lambda *_:True)
    monkeypatch.setattr(phone,"_reel_share_button",AsyncMock(return_value=(800,2080)))
    events=[]
    async def progress(phase,proof):events.append(phase)
    async def tap(*args):
        events.append('tap')
        raise VMOSCloudError('unknown touch result')
    phone.on_publish_progress=progress
    monkeypatch.setattr(phone,'_tap',tap)
    with pytest.raises(InstagramPublishUncertain):await phone._submit_reel(form)
    assert events==['submit_intent','tap']
    assert phone.phone_review_proof['submit_intent'] is True
    assert not phone.phone_review_proof.get('submit_completed')


@pytest.mark.parametrize('header,completed',[
    ('Reels',True),('Reels» Друзья ODD',True),('Новое видео Reels',False),
])
async def test_instagram_submit_accepts_grouped_feed_header_only(monkeypatch,header,completed):
    phone=InstagramPhone(object(),'PAD','account')
    form=screen(('Новое видео Reels',200,130))
    final=screen((header,350,130))
    phone._reel_share_button=AsyncMock(return_value=(800,2080))
    phone._tap=AsyncMock()
    async def wait(ready,attempts=4):
        assert bool(ready(final)) is completed
        return final
    phone._wait_screen=wait
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep',AsyncMock())
    if completed:
        assert await phone._submit_reel(form) is None
        assert phone.phone_review_proof['submit_completed'] is True
    else:
        with pytest.raises(InstagramPublishUncertain):await phone._submit_reel(form)
        assert not phone.phone_review_proof.get('submit_completed')
    phone._tap.assert_awaited_once_with(800,2080)


async def test_full_caption_can_be_verified_from_accessible_view(monkeypatch):
    phone=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','account')
    nodes=[{'class':'android.view.View','text':'full caption\n#GTA #гта6 #игры'}]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    assert await phone._native_caption_matches('full caption #GTA #гта6 #игры') is True


async def test_reel_share_uses_observed_native_button_not_fixed_coordinates(monkeypatch):
    phone=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','account')
    frame=screen(('Новое видео Reels',200,130))
    nodes=[{'class':'android.widget.Button','text':'Поделиться','enabled':'true',
            'bounds':'[560,2080][1040,2220]'}]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    monkeypatch.setattr(phone,'_blue_button_visible',lambda *_:True)
    assert await phone._reel_share_button(frame)==(800,2150)


@pytest.mark.parametrize('post_author',['right.account','viewed.creator'])
async def test_verify_returns_from_post_view_then_checks_logged_in_profile(monkeypatch,post_author):
    phone=InstagramPhone(SimpleNamespace(phone_command=AsyncMock()),'PAD','right.account')
    viewer=screen(('Публикации',200,130))
    profile=screen(('right.account',250,130),('Редактировать профиль',50,1000))
    nodes=[{'resource-id':phone.package_name+':id/row_feed_photo_profile_name','text':post_author},
           {'resource-id':phone.package_name+':id/action_bar_button_back','enabled':'true'}]
    monkeypatch.setattr(phone,'_open_app',AsyncMock())
    monkeypatch.setattr(phone,'_screen',AsyncMock(side_effect=[viewer,profile]))
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    back=AsyncMock();tap=AsyncMock()
    monkeypatch.setattr(phone,'_back',back);monkeypatch.setattr(phone,'_tap',tap)
    await phone.verify_account()
    back.assert_awaited_once();tap.assert_not_awaited()


@pytest.mark.parametrize('from_feed',[False,True])
async def test_verify_scrolls_expected_profile_grid_then_requires_edit_control(monkeypatch,from_feed):
    vmos=SimpleNamespace(phone_command=AsyncMock())
    phone=InstagramPhone(vmos,'PAD','right.account')
    scrolled=screen(('right.account',250,130))
    top=screen(('right.account',250,130),('Редактировать профиль',50,1000))
    feed=screen(('Reels» Друзья',250,130))
    phone._open_app=AsyncMock();phone._screen=AsyncMock(side_effect=([feed]*5 if from_feed else [])+[scrolled,top]);phone._tap=AsyncMock()
    # This fixture describes OCR navigation only. A feed has no native profile
    # title; the dedicated native identity tests cover complete/ellipsized titles.
    monkeypatch.setattr(phone,'_native_profile_handle',AsyncMock(return_value=None))
    await phone.verify_account()
    vmos.phone_command.assert_awaited_once_with('PAD','input swipe 540 550 540 1900 400')
    if from_feed:phone._tap.assert_awaited_once_with(970,2200)
    else:phone._tap.assert_not_awaited()


async def test_share_waits_for_late_feed_without_repeating_submission(monkeypatch):
    phone = InstagramPhone(object(), 'PAD', 'account')
    form = screen(('Новое видео Reels', 200, 130))
    loading = screen(('Загрузка', 200, 1200))
    feed = screen(('Reels:', 60, 130))
    phone._screen = AsyncMock(side_effect=[loading] * 7 + [feed])
    phone._reel_share_button = AsyncMock(return_value=(800, 2080))
    phone._tap = AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep', AsyncMock())
    assert await phone._submit_reel(form) is None
    phone._tap.assert_awaited_once_with(800, 2080)
    assert phone._screen.await_count == 8
    assert phone.phone_review_proof['submit_completed'] is True


async def test_share_response_timeout_preserves_uncertainty_without_resubmitting(monkeypatch):
    phone = InstagramPhone(object(), 'PAD', 'account')
    form = screen(('Новое видео Reels', 200, 130))
    phone._reel_share_button = AsyncMock(return_value=(800, 2080))
    phone._tap = AsyncMock()
    phone._wait_screen = AsyncMock(side_effect=TimeoutError())
    with pytest.raises(InstagramPublishUncertain):
        await phone._submit_reel(form)
    phone._tap.assert_awaited_once_with(800, 2080)
    assert phone.phone_review_proof['submit_intent'] is True
    assert phone.phone_review_proof['publish_tap_acknowledged'] is True
    assert not phone.phone_review_proof.get('submit_completed')
