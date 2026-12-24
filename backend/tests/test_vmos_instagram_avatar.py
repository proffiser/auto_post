from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw, ImageOps

from app.services import vmos_phone_instagram as avatar
from app.services.vmos_avatar_match import ImageMatch
from app.services.vmos_avatar_media import AvatarError
from app.services.vmos_phone_instagram import InstagramAccountMissing
from app.services.vmos_screen import PhoneScreen, ScreenLine


def frame(*labels):
    return PhoneScreen(tuple(ScreenLine(text, x-50, y-20, x+50, y+20) for text,x,y in labels))


def fixture_image():
    image=Image.new('RGB',(320,320),'#132e50');draw=ImageDraw.Draw(image)
    draw.ellipse((30,20,190,180),fill='#f5c84c');draw.rectangle((170,120,295,280),fill='#e34439')
    out=BytesIO();image.save(out,'PNG');return out.getvalue()


def test_saved_avatar_requires_matching_pixels_above_photo_label():
    image=fixture_image();canvas=Image.new('RGB',(1080,2400),'white')
    canvas.paste(Image.open(BytesIO(image)),(380,135))
    out=BytesIO();canvas.save(out,'PNG')
    current=PhoneScreen(frame(('Изменить фото',540,500)).lines,image=out.getvalue())
    assert avatar.saved_avatar_matches(current,image)
    different=BytesIO();ImageOps.mirror(Image.open(BytesIO(image))).save(different,'PNG')
    assert not avatar.saved_avatar_matches(current,different.getvalue())
    assert not avatar.saved_avatar_matches(frame(('Изменить фото',540,500)),image)


def test_preview_requires_chosen_image_pixels():
    image=fixture_image();canvas=Image.new('RGB',(1080,2400),'white')
    canvas.paste(ImageOps.fit(Image.open(BytesIO(image)),(1080,1080)),(0,200))
    out=BytesIO();canvas.save(out,'PNG')
    current=PhoneScreen((),image=out.getvalue())
    assert avatar.preview_matches(current,image)
    different=BytesIO();ImageOps.mirror(Image.open(BytesIO(image))).save(different,'PNG')
    assert not avatar.preview_matches(current,different.getvalue())


@pytest.mark.asyncio
async def test_wrong_account_never_opens_photo_chooser():
    phone=SimpleNamespace(open_editor=AsyncMock(side_effect=InstagramAccountMissing('other account')),
                          _tap=AsyncMock())
    with pytest.raises(InstagramAccountMissing):
        await avatar.change_avatar(phone,b'image',AsyncMock())
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('focus,allowed', [
    ('mCurrentFocus=Window{x u10 com.android.permissioncontroller/.GrantPermissionsActivity}', True),
    ('mCurrentFocus=Window{x u11 com.android.permissioncontroller/.GrantPermissionsActivity}', False),
    ('mCurrentFocus=Window{x u10 com.instagram.android/.MainTabActivity}', False),
])
async def test_instagram_photo_permission_requires_system_dialog_on_bound_clone(focus, allowed):
    prompt=frame(('Разрешить приложению',540,1000),('Instagram доступ к фото и',540,1100),
                 ('видео на устройстве?',540,1200),('РАЗРЕШИТЬ КО ВСЕМ',540,1500))
    gallery=frame(('Недавнее',200,100))
    phone=SimpleNamespace(vmos=SimpleNamespace(phone_command=AsyncMock(return_value=focus)),
        pad_code='PAD',android_user_id=10,_tap=AsyncMock(),_wait_screen=AsyncMock(return_value=gallery))
    if allowed:
        assert await avatar.allow_avatar_gallery(phone,prompt) is gallery
        phone._tap.assert_awaited_once_with(540,1500)
    else:
        with pytest.raises(AvatarError):await avatar.allow_avatar_gallery(phone,prompt)
        phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_instagram_security_prompt_is_not_a_gallery_permission():
    prompt=frame(('Instagram',540,1000),('Подтвердите аккаунт',540,1100),('РАЗРЕШИТЬ КО ВСЕМ',540,1500))
    phone=SimpleNamespace(_tap=AsyncMock())
    assert await avatar.allow_avatar_gallery(phone,prompt) is prompt
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome',['saved','wrong_image','repeat','story','unconfirmed'])
async def test_avatar_save_is_verified_and_never_repeated(monkeypatch,outcome):
    editor=frame(('Редактировать профиль',540,100),('Изменить фото',540,500))
    gallery=frame(('Недавнее',200,100))
    crop=frame(('Обрезать',200,100),('Далее',950,100))
    end=frame(('Редактировать профиль',540,100),('Изменить фото',540,500))
    if outcome=='repeat':end=crop
    if outcome=='story':end=frame(('Поделиться в истории',540,500))
    phone=SimpleNamespace(open_editor=AsyncMock(side_effect=[editor,end]),
        _screen=AsyncMock(side_effect=[frame(('Новое фото профиля',540,1300)),crop,end]),
        _wait_screen=AsyncMock(return_value=gallery),_tap=AsyncMock(),_owner_profile=lambda _:False)
    monkeypatch.setattr(avatar,'saved_avatar_matches',lambda current,_:current is end and outcome=='saved')
    monkeypatch.setattr(avatar,'gallery_match',lambda *_:ImageMatch((0,300,300,600),0))
    monkeypatch.setattr(avatar,'preview_matches',lambda current,_:current is not gallery and outcome!='wrong_image')
    monkeypatch.setattr(avatar.asyncio,'sleep',AsyncMock())
    intent=AsyncMock()
    if outcome=='saved':await avatar.change_avatar(phone,b'image',intent)
    else:
        with pytest.raises(AvatarError):await avatar.change_avatar(phone,b'image',intent)
    assert intent.await_count==(0 if outcome=='wrong_image' else 1)
    assert phone._tap.await_count==(3 if outcome=='wrong_image' else 4)


@pytest.mark.parametrize('done,expected', [(True,True),(False,False)])
def test_avatar_picker_with_album_below_large_preview_requires_done(done,expected):
    labels=[('Недавние',200,1410)]
    if done:labels.append(('Готово',950,150))
    assert avatar.avatar_gallery_ready(frame(*labels)) is expected


async def test_already_matching_picker_preview_avoids_duplicate_thumbnail_selection(monkeypatch):
    editor=frame(('Редактировать профиль',540,100),('Изменить фото',540,500))
    picker=frame(('Недавние',200,1410),('Готово',950,150))
    end=frame(('Редактировать профиль',540,100),('Изменить фото',540,500))
    phone=SimpleNamespace(open_editor=AsyncMock(side_effect=[editor,end]),
        _screen=AsyncMock(side_effect=[frame(('Новое фото профиля',540,1300)),picker,end]),
        _wait_screen=AsyncMock(return_value=picker),_tap=AsyncMock(),_owner_profile=lambda _:False)
    monkeypatch.setattr(avatar,'saved_avatar_matches',lambda current,_:current is end)
    monkeypatch.setattr(avatar,'preview_matches',lambda current,_:current is picker)
    match=AsyncMock();monkeypatch.setattr(avatar,'gallery_match',match)
    monkeypatch.setattr(avatar.asyncio,'sleep',AsyncMock())
    intent=AsyncMock()
    await avatar.change_avatar(phone,b'image',intent)
    match.assert_not_called();intent.assert_awaited_once()
    assert phone._tap.await_count==3


@pytest.mark.parametrize('matching', [True,False])
async def test_saved_photo_uses_native_photo_bounds_beside_avatar_creation_icon(monkeypatch,matching):
    image=fixture_image();canvas=Image.new('RGB',(1080,2400),'white')
    displayed=Image.open(BytesIO(image)) if matching else ImageOps.mirror(Image.open(BytesIO(image)))
    canvas.paste(ImageOps.fit(displayed,(203,208)),(313,286))
    output=BytesIO();canvas.save(output,'PNG')
    current=PhoneScreen(frame(('Изменить фото или аватар',540,580)).lines,image=output.getvalue())
    nodes=[{'resource-id':'com.instagram.android:id/profile_pic_imageview','class':'android.widget.ImageView',
            'enabled':'true','bounds':'[313,279][516,482]'},
           {'resource-id':'com.instagram.android:id/avatar_view','class':'android.widget.Button',
            'enabled':'true','bounds':'[566,279][767,482]'}]
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes',AsyncMock(return_value=nodes))
    phone=SimpleNamespace(vmos=SimpleNamespace(phone_command=AsyncMock(return_value='Physical size: 1080x2340')),
                          pad_code='PAD',package_name='com.instagram.android')
    assert await avatar.saved_avatar_matches_on_phone(phone,current,image) is matching


async def test_avatar_save_waits_through_loading_without_repeating_done(monkeypatch):
    editor=frame(('Редактировать профиль',540,100),('Изменить фото',540,500))
    picker=frame(('Недавние',200,1410),('Готово',950,150))
    loading=frame(('Загрузка',540,1200))
    end=frame(('Редактировать профиль',540,100),('Изменить фото',540,500))
    phone=SimpleNamespace(open_editor=AsyncMock(side_effect=[editor,end]),
        _screen=AsyncMock(side_effect=[frame(('Новое фото профиля',540,1300)),picker,loading,end]),
        _wait_screen=AsyncMock(return_value=picker),_tap=AsyncMock(),_owner_profile=lambda _:False)
    monkeypatch.setattr(avatar,'saved_avatar_matches',lambda current,_:current is end)
    monkeypatch.setattr(avatar,'preview_matches',lambda current,_:current is picker)
    monkeypatch.setattr(avatar.asyncio,'sleep',AsyncMock())
    intent=AsyncMock()
    await avatar.change_avatar(phone,b'image',intent)
    intent.assert_awaited_once();assert phone._tap.await_count==3
