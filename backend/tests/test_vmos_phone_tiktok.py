from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from PIL import Image, ImageDraw

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_phone_tiktok import (PhonePublishUncertain, TikTokLoginRequired,
                                             TikTokPhone, WarmupInterrupted,
                                             _copied_tiktok_link,
                                             _visible_for_you_feed)
from app.services.vmos_profile_phone import Node, TikTokAccountMismatch
from app.services.vmos_screen import PhoneScreen, ScreenLine


def _node(label: str, y: int = 1900) -> Node:
    return Node(label, "", "android.widget.TextView", True, True, (0, y, 100, y + 100))


@pytest.mark.asyncio
@pytest.mark.parametrize("actual", ["expected", "another"])
async def test_setup_profile_uses_native_identity_when_ocr_misreads_handle(
    monkeypatch, actual,
) -> None:
    phone = TikTokPhone(SimpleNamespace(), "PAD", "expected")
    current = _ocr_screen(("Добавить описание", 400, 650), ("@expecled", 400, 340))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=current))
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_owner",
                        AsyncMock(return_value=actual))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)
    if actual == "expected":
        assert await phone._verify_visible_profile(allow_switch=False) is False
    else:
        with pytest.raises(TikTokAccountMismatch):
            await phone._verify_visible_profile(allow_switch=False)
    tap.assert_not_awaited()


def test_french_scrolled_clipboard_link() -> None:
    assert _copied_tiktok_link("Q «.com/ZGdCaQKFy/") == "https://vm.tiktok.com/ZGdCaQKFy/"
    assert _copied_tiktok_link("https://example.com/file.mp4") is None


@pytest.mark.asyncio
async def test_filled_profile_uses_native_owner_when_ocr_misreads_handle(monkeypatch):
    client = SimpleNamespace(phone_command=AsyncMock())
    phone = TikTokPhone(client, "PAD", "clip5t6pd")
    current = PhoneScreen((
        ScreenLine("@clipstépd - Verified business", 48, 350, 630, 395),
        ScreenLine("Saved description", 70, 590, 700, 640),
        ScreenLine("Профиль", 920, 2340, 1050, 2390),
    ))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=current))
    native = AsyncMock(return_value="clip5t6pd")
    monkeypatch.setattr("app.services.vmos_native_identity.read_native_profile_owner", native)
    assert await phone._verify_visible_profile(allow_switch=False) is False
    native.assert_awaited_once()


def _ocr_screen(*items: tuple[str, int, int]) -> PhoneScreen:
    return PhoneScreen(tuple(ScreenLine(value, x - 50, y - 20, x + 50, y + 20)
                             for value, x, y in items))


@pytest.mark.asyncio
async def test_warmup_copies_current_feed_video_without_reading_clipboard(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-1", "account")
    feed = _ocr_screen(("For You", 710, 170), ("Home", 105, 2350),
                       ("Profile", 970, 2350))
    sheet = _ocr_screen(("Share to", 540, 1450), ("Copy link", 125, 2050))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=[feed, sheet, feed]))
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=None))
    taps = AsyncMock()
    monkeypatch.setattr(phone, "_tap", taps)

    assert await phone._copy_current_video_link() is True
    assert [call.args[:2] for call in taps.await_args_list] == [(990, 1915), (125, 2050)]


@pytest.mark.asyncio
async def test_warmup_copies_link_from_russian_share_sheet(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-1", "account")
    feed = _ocr_screen(("Подписки Рекомендации", 620, 155),
                       ("Главная", 108, 2366), ("Профиль", 973, 2368))
    sheet = _ocr_screen(("Отправить", 540, 1179), ("Ссылка", 307, 1756))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=[feed, sheet, feed]))
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=None))
    taps = AsyncMock()
    monkeypatch.setattr(phone, "_tap", taps)

    assert await phone._copy_current_video_link() is True
    assert [call.args[:2] for call in taps.await_args_list] == [(990, 1915), (307, 1756)]


def test_feed_guard_accepts_obscured_for_you_header() -> None:
    current = _ocr_screen(("pehallqwing For nO}", 700, 165),
                          ("Friends", 325, 2350), ("Profile", 970, 2350))
    current = PhoneScreen(current.lines, words=(ScreenLine("For", 700, 145, 770, 185),))
    assert _visible_for_you_feed(current)


def test_feed_guard_accepts_new_russian_recommendations_tab() -> None:
    current = _ocr_screen(("Подписки Рекомендации", 620, 155),
                          ("Главная", 105, 2366), ("Профиль", 973, 2368))
    assert _visible_for_you_feed(current)


@pytest.mark.asyncio
async def test_foreground_accepts_tiktok_musically_package() -> None:
    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=Window{u0 com.zhiliaoapp.musically/com.ss.android.ugc.aweme.splash.SplashActivity}"

    await TikTokPhone(Client(), "PAD-1", "account")._foreground()


@pytest.mark.asyncio
async def test_warmup_does_not_tap_share_slot_outside_feed(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-1", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=_ocr_screen(("Verify identity", 540, 430))))
    taps = AsyncMock()
    monkeypatch.setattr(phone, "_tap", taps)

    assert await phone._copy_current_video_link() is False
    taps.assert_not_awaited()


@pytest.mark.asyncio
async def test_warmup_does_not_copy_photo_post(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-1", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=
                        _ocr_screen(("For You", 710, 170), ("Friends", 325, 2350),
                                    ("Profile", 970, 2350), ("Photo", 520, 1930))))
    taps = AsyncMock()
    monkeypatch.setattr(phone, "_tap", taps)

    assert await phone._copy_current_video_link() is False
    taps.assert_not_awaited()


@pytest.mark.asyncio
async def test_visible_own_profile_does_not_need_vmos_shell(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

        async def phone_command(self, _pad, _script):
            raise AssertionError("The visible profile should avoid VMOS shell")

    phone = TikTokPhone(Client(), "PAD-1", "clip_show1515")
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=
                        _ocr_screen(("@clip_show1515", 490, 656),
                                    ("Share profile", 620, 967))))

    assert await phone.verify_account() is False


@pytest.mark.asyncio
async def test_new_own_profile_setup_prompts_verify_exact_handle(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

        async def phone_command(self, _pad, _script):
            raise AssertionError("The visible own profile should avoid VMOS shell")

    phone = TikTokPhone(Client(), "PAD-1", "user8669057029982")
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=
                        _ocr_screen(("@user8669057029982", 232, 371),
                                    ("+ Добавить описание", 290, 629),
                                    ("Заполните свой профиль", 294, 900))))

    assert await phone.verify_account() is False


@pytest.mark.asyncio
async def test_profile_after_avatar_loads_without_setup_card(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

        async def phone_command(self, _pad, _script):
            raise AssertionError("A visible own profile should avoid VMOS shell")

    phone = TikTokPhone(Client(), "PAD-1", "level.up146")
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[
        PhoneScreen(()),
        _ocr_screen(("@level.up146", 220, 365),
                    ("+ Добавить описание", 290, 625),
                    ("Подписчиков", 330, 500),
                    ("Профиль", 975, 2350)),
    ]))

    assert await phone.verify_account() is False


@pytest.mark.asyncio
async def test_clone_own_profile_add_name_and_bio_verify_exact_handle(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

        async def phone_command(self, _pad, _script):
            raise AssertionError("The visible own profile should avoid VMOS shell")

    phone = TikTokPhone(Client(), "PAD-1", "mefonohi")
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=
                        _ocr_screen(("+ Добавьте имя", 180, 315),
                                    ("@mefonohi · Verified business", 240, 399),
                                    ("+ Добавить описание · Мой аккаунт", 300, 664))))

    assert await phone.verify_account(allow_switch=False) is False


@pytest.mark.asyncio
async def test_visible_feed_opens_profile_and_checks_handle(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

        async def phone_command(self, _pad, _script):
            raise AssertionError("The visible profile should avoid VMOS shell")

    phone = TikTokPhone(Client(), "PAD-1", "clip_show1515")
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[
        _ocr_screen(("Profile", 980, 2350)),
        _ocr_screen(("@clip_show1515", 490, 656), ("Share profile", 620, 967)),
    ]))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    assert await phone.verify_account() is False
    tap.assert_awaited_once()


@pytest.mark.asyncio
async def test_visible_other_profile_never_passes_identity_check(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"
        async def phone_command(self, _pad, _command):
            raise VMOSCloudError("Native UI is temporarily unavailable")

    phone = TikTokPhone(Client(), "PAD-1", "clip_show1515")
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(return_value=
                        _ocr_screen(("@different_user", 490, 656),
                                    ("Share profile", 620, 967))))

    with pytest.raises(TikTokAccountMismatch):
        await phone.verify_account(allow_switch=False)


@pytest.mark.asyncio
async def test_caption_suggestions_return_to_public_publish_form(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    screens = [
        _ocr_screen(("Русский", 590, 2309)),
        _ocr_screen(("#adoption", 155, 2239)),
        _ocr_screen(("Добави...узыку", 540, 236)),
        _ocr_screen(("Эту публикацию могут", 375, 1432)),
    ]
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=screens))
    monkeypatch.setattr(phone.profile, "back", AsyncMock())
    monkeypatch.setattr(phone.profile, "tap", AsyncMock())
    next_button = Node("Далее", "", "android.widget.Button", True, True,
                       (730, 2118, 871, 2178))
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=next_button))

    await phone._restore_publish_form_after_caption()

    assert phone.profile.back.await_count == 2
    phone.profile.tap.assert_awaited_once_with(next_button)


@pytest.mark.parametrize('before,after,rejected',[(0,1,True),(1,2,True),(1,1,False),(None,1,False)])
async def test_new_draft_on_owner_profile_is_not_submission_acceptance(monkeypatch,before,after,rejected):
    from app.services.vmos_phone_tiktok import PhoneSubmissionIncomplete
    phone=TikTokPhone(SimpleNamespace(screenshot=object()),'PAD','account')
    phone.phone_review_proof['draft_count_before']=before
    profile=_ocr_screen(('@account',200,380),('Поделиться профилем',500,850),(f'Черновики: {after}',150,1100))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(return_value=profile))
    phone._tap=AsyncMock()
    if rejected:
        with pytest.raises(PhoneSubmissionIncomplete):await phone._complete_publish_confirmations()
        assert phone.phone_review_proof['draft_saved_only'] is True
        assert not phone.phone_review_proof.get('submit_completed')
    else:
        await phone._complete_publish_confirmations()
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('dismissed', [True, False])
async def test_optional_contacts_prompt_during_upload_never_repeats_publish(monkeypatch, dismissed):
    from app.services.vmos_cloud import VMOSCloudError
    phone = TikTokPhone(SimpleNamespace(screenshot=object()), 'PAD', 'account')
    request = _ocr_screen(
        ('Разрешить TikTok доступ к списку ваших друзей в', 200, 950),
        ('Facebook и почтовому адресу?', 200, 1050),
        ('Не разрешать', 190, 1575), ('OK', 700, 1575),
    )
    owner = _ocr_screen(('@account', 200, 380), ('Поделиться профилем', 500, 850))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',
                        AsyncMock(side_effect=[request, owner]))
    monkeypatch.setattr(phone.profile, '_screen',
                        AsyncMock(return_value=owner if dismissed else request))
    decline = AsyncMock()
    monkeypatch.setattr(phone.profile, '_screen_tap', decline)
    phone._tap = AsyncMock()
    if dismissed:
        await phone._complete_publish_confirmations()
        assert phone.phone_review_proof['optional_data_declined'] is True
    else:
        with pytest.raises(VMOSCloudError, match='не закрыл запрос'):
            await phone._complete_publish_confirmations()
    decline.assert_awaited_once()
    phone._tap.assert_not_awaited()
    assert not phone.phone_review_proof.get('submit_completed')


@pytest.mark.parametrize('notice',[
    "Due to multiple Community Guideline violations, you're temporarily prevented from posting. View details",
    'Публикация временно запрещена из-за нарушений Правил сообщества',
])
async def test_posting_restriction_takes_priority_over_owner_profile_and_drafts(monkeypatch,notice):
    from app.services.vmos_phone_tiktok import PhoneSubmissionIncomplete
    phone=TikTokPhone(SimpleNamespace(screenshot=object()),'PAD','account')
    current=_ocr_screen((notice,50,150),('@account',200,380),('Поделиться профилем',500,850))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(return_value=current))
    phone._tap=AsyncMock()
    with pytest.raises(PhoneSubmissionIncomplete):await phone._complete_publish_confirmations()
    assert phone.phone_review_proof['platform_posting_restricted'] is True
    assert not phone.phone_review_proof.get('submit_completed')
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_caption_hashtags_on_final_form_do_not_navigate_back(monkeypatch):
    phone = TikTokPhone(object(), "PAD-1", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(
        return_value=_ocr_screen(("#games", 150, 1000),
                                 ("Everyone can view this post", 375, 1432))))
    phone.profile.back = AsyncMock()

    await phone._restore_publish_form_after_caption()

    phone.profile.back.assert_not_awaited()


@pytest.mark.asyncio
async def test_caption_restore_observes_final_allowed_transition(monkeypatch):
    phone = TikTokPhone(object(), "PAD-1", "account")
    frames = [_ocr_screen(("English", 590, 2309)) for _ in range(4)]
    frames += [_ocr_screen(("Add sound", 540, 236)),
               _ocr_screen(("Everyone can view this post", 375, 1432))]
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=frames))
    phone.profile.back = AsyncMock()
    phone.profile.tap = AsyncMock()
    next_button = Node("Next", "", "android.widget.Button", True, True, (730, 2118, 871, 2178))
    phone._find_any = AsyncMock(return_value=next_button)

    await phone._restore_publish_form_after_caption()

    assert phone.profile.back.await_count == 4
    phone.profile.tap.assert_awaited_once_with(next_button)


@pytest.mark.asyncio
async def test_english_caption_suggestions_return_to_public_publish_form(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    screens = [
        _ocr_screen(("English", 590, 2309)),
        _ocr_screen(("Add sound", 540, 236)),
        _ocr_screen(("Everyone can view this post", 375, 1432)),
    ]
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=screens))
    monkeypatch.setattr(phone.profile, "back", AsyncMock())
    monkeypatch.setattr(phone.profile, "tap", AsyncMock())
    next_button = Node("Next", "", "android.widget.Button", True, True,
                       (730, 2118, 871, 2178))
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=next_button))

    await phone._restore_publish_form_after_caption()

    phone.profile.back.assert_awaited_once()
    phone.profile.tap.assert_awaited_once_with(next_button)


@pytest.mark.asyncio
async def test_caption_restore_uses_red_next_when_ocr_misses_button(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    editor = PhoneScreen(_ocr_screen(("video preview", 540, 236)).lines, image=b"screenshot")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[
        editor,
        _ocr_screen(("Everyone can view this post", 375, 1432)),
    ]))
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda _self, _box: 10000)
    monkeypatch.setattr(PhoneScreen, "region_text", lambda _self, _box, **kw: "Next")
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=None))
    monkeypatch.setattr(phone, "_tap", AsyncMock())

    await phone._restore_publish_form_after_caption()

    phone._tap.assert_awaited_once_with(790, 2290)


@pytest.mark.asyncio
async def test_caption_restore_recovers_russian_editor_with_truncated_sound_label(monkeypatch):
    phone=TikTokPhone(object(),'PAD','account')
    editor=PhoneScreen(_ocr_screen(('Добав...',540,236),('Автомонтаж',540,2050)).lines,image=b'screenshot')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(side_effect=[
        editor,_ocr_screen(('Эту публикацию могут',400,1432))]))
    monkeypatch.setattr(PhoneScreen,'red_pixels',lambda self,box:10000)
    monkeypatch.setattr(PhoneScreen,'region_text',lambda self,box,**kw:'Далее')
    phone._find_any=AsyncMock(return_value=None);phone._tap=AsyncMock();phone.profile.back=AsyncMock()
    await phone._restore_publish_form_after_caption()
    phone._tap.assert_awaited_once_with(790,2290)
    phone.profile.back.assert_not_awaited()


@pytest.mark.asyncio
async def test_caption_restore_closes_unrecognized_keyboard_once(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(side_effect=[
        _ocr_screen(("keyboard OCR noise", 200, 2000)),
        _ocr_screen(("Everyone can view this post", 375, 1432)),
    ]))
    monkeypatch.setattr(phone.profile, "back", AsyncMock())

    await phone._restore_publish_form_after_caption()

    phone.profile.back.assert_awaited_once()


@pytest.mark.asyncio
async def test_caption_restore_keeps_visible_publish_form_when_ocr_misses_privacy(monkeypatch) -> None:
    phone = TikTokPhone(SimpleNamespace(screenshot=object()), "PAD-1", "account")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", AsyncMock(
        return_value=_ocr_screen(("unrecognized privacy row", 400, 850))))
    monkeypatch.setattr(phone, "_publish_button", AsyncMock(return_value=(799, 2310)))
    monkeypatch.setattr(phone.profile, "back", AsyncMock())

    await phone._restore_publish_form_after_caption()

    phone._publish_button.assert_awaited_once()
    phone.profile.back.assert_not_awaited()


async def test_native_hidden_keyboard_keeps_hashtags_on_publish_form(monkeypatch):
    vmos = SimpleNamespace(screenshot=object(), phone_command=AsyncMock(return_value='mInputShown=false'))
    phone = TikTokPhone(vmos, 'PAD', 'account')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(
        return_value=_ocr_screen(('#games', 150, 1100))))
    phone._publish_button = AsyncMock(return_value=(870, 115))
    phone.profile.back = AsyncMock()
    await phone._restore_publish_form_after_caption()
    phone.profile.back.assert_not_awaited()


async def test_native_visible_keyboard_prevents_early_publish_form_acceptance(monkeypatch):
    vmos = SimpleNamespace(screenshot=object(), phone_command=AsyncMock(
        side_effect=['mInputShown=true', 'mInputShown=false']))
    phone = TikTokPhone(vmos, 'PAD', 'account')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[
        _ocr_screen(('keyboard OCR noise', 150, 2000)),
        _ocr_screen(('#games', 150, 1100))]))
    phone._publish_button = AsyncMock(return_value=(870,115))
    phone.profile.back = AsyncMock()
    await phone._restore_publish_form_after_caption()
    phone.profile.back.assert_awaited_once()


@pytest.mark.asyncio
async def test_top_publish_button_does_not_bypass_keyboard_or_hidden_music_checkbox(monkeypatch):
    phone=TikTokPhone(SimpleNamespace(screenshot=object()),'PAD','account')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(side_effect=[
        _ocr_screen(('Русский',590,2050)),
        _ocr_screen(('#игры',155,1100)),
        _ocr_screen(('Я принимаю права на использование музыки',400,2100)),
    ]))
    phone._publish_button=AsyncMock(return_value=(870,115))
    phone.profile.back=AsyncMock()
    await phone._restore_publish_form_after_caption()
    assert phone.profile.back.await_count==2
    phone._publish_button.assert_awaited_once()


@pytest.mark.asyncio
async def test_public_url_wait_rechecks_without_another_publish_tap(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    url = "https://www.tiktok.com/@account/video/123"
    share = AsyncMock(side_effect=[VMOSCloudError("screen busy"), None, url])
    sleep = AsyncMock()
    monkeypatch.setattr(phone, "_share_url", share)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", sleep)

    assert await phone._wait_for_public_url(datetime.now(UTC), "caption") == url
    assert share.await_count == 3
    assert sleep.await_count == 2


@pytest.mark.asyncio
async def test_native_copied_link_keeps_every_character(monkeypatch) -> None:
    from types import SimpleNamespace
    phone = TikTokPhone(object(), "PAD-1", "account")
    exact = "https://vt.tiktok.com/ZSpnGn3Jt/"
    monkeypatch.setattr(phone.profile, "nodes", AsyncMock(return_value=[
        SimpleNamespace(kind="android.widget.EditText", text=exact)]))
    assert await phone._native_copied_link() == exact


@pytest.mark.asyncio
async def test_current_candidate_does_not_repeat_phone_reads_for_web_failure(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    now = datetime.now(UTC)
    number = str(int(now.timestamp()) << 32)
    phone.candidate_video_url = f"https://www.tiktok.com/@account/video/{number}"
    share = AsyncMock(return_value=None)
    monkeypatch.setattr(phone, "_share_url", share)
    assert await phone._wait_for_public_url(now, "caption") is None
    share.assert_awaited_once()


async def test_link_read_budget_cancels_only_reader_and_drains_remote_command(monkeypatch):
    import asyncio
    phone=TikTokPhone(object(),'PAD','account')
    phone.phone_review_proof={'submit_completed':True}
    cancelled=[]
    async def blocked(*args,**kwargs):
        try:await asyncio.Event().wait()
        finally:cancelled.append(True)
    real_timeout=asyncio.timeout
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.timeout',lambda seconds:real_timeout(.01))
    drain=AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep',drain)
    share=AsyncMock(side_effect=blocked)
    monkeypatch.setattr(phone,'_share_url',share)
    phone._tap=AsyncMock()
    assert await phone._wait_for_public_url(datetime.now(UTC),'caption') is None
    assert cancelled==[True] and share.await_count==1
    assert phone.phone_review_proof['submit_completed'] is True
    assert phone.phone_review_proof['link_read_timed_out'] is True
    drain.assert_awaited_once_with(180)
    phone._tap.assert_not_awaited()


@pytest.mark.parametrize('owner_after_refresh',['account','other'])
async def test_confirmation_refreshes_grid_before_selecting_and_rechecks_owner(monkeypatch,owner_after_refresh):
    from types import SimpleNamespace
    from app.services.vmos_screen import PhoneScreen,ScreenLine
    phone=TikTokPhone(SimpleNamespace(screenshot=AsyncMock(),phone_command=AsyncMock()),'PAD','account')
    phone._native_public_grid_tile=AsyncMock(return_value=None)
    def profile(owner):
        return PhoneScreen((ScreenLine('@'+owner,30,300,400,350),
            ScreenLine('Поделиться профилем',300,750,800,800)))
    read=AsyncMock(side_effect=[profile('account'),profile(owner_after_refresh)])
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',read)
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep',AsyncMock())
    monkeypatch.setattr(PhoneScreen,'selected_profile_tab',lambda *_:(0,950))
    monkeypatch.setattr(PhoneScreen,'public_grid_tile_y',lambda *_:1150)
    class OpenedRefreshedTile(Exception):pass
    tap=AsyncMock(side_effect=OpenedRefreshedTile)
    monkeypatch.setattr(phone,'_tap',tap)
    if owner_after_refresh=='account':
        with pytest.raises(OpenedRefreshedTile):
            await phone._share_url(datetime.now(UTC),refresh_grid=True)
        tap.assert_awaited_once_with(150,1150)
    else:
        assert await phone._share_url(datetime.now(UTC),refresh_grid=True) is None
        tap.assert_not_awaited()
    phone.vmos.phone_command.assert_awaited_once_with('PAD','input swipe 540 650 540 1750 340')


@pytest.mark.asyncio
async def test_ad_tag_completes_disclosure_without_ad_only_mode(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    screens = [
        _ocr_screen(("Включите пометку о", 540, 919), ("#ad", 540, 1213),
                    ("Включить", 540, 1376)),
        _ocr_screen(("Disclosure and ads setting", 540, 156),
                    ("Disclose commercial content", 378, 464),
                    ("Only show as ads", 256, 1394)),
        _ocr_screen(("Disclosure and ads setting", 540, 156),
                    ("Branded content", 251, 970)),
        _ocr_screen(("Disclosure and ads setting", 540, 156),
                    ("Branded content", 251, 970),
                    ("Brand partnership", 276, 1200), ("Save", 540, 2288)),
        _ocr_screen(("Paid partnership", 540, 1140), ("Continue", 751, 1481)),
        _ocr_screen(("Эту публикацию могут", 375, 1432)),
    ]
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=screens))
    taps = []

    async def tap(x, y, pause=1.5):
        taps.append((x, y))

    monkeypatch.setattr(phone, "_tap", tap)
    assert await phone._handle_ad_disclosure("Sponsored clip #DontLieToMe #ad") is True
    assert taps == [(540, 1376), (935, 464), (251, 970),
                    (540, 2288), (751, 1481)]


@pytest.mark.asyncio
async def test_english_multiline_ad_disclosure_prompt(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    screens = [
        _ocr_screen(("Turn on the content", 540, 884),
                    ("disclosure setting", 540, 966),
                    ("remove this hashtag #ad before", 540, 1186),
                    ("Turn on", 540, 1407)),
        _ocr_screen(("Disclosure and ads setting", 540, 156),
                    ("Disclose commercial content", 378, 464),
                    ("Only show as ads", 256, 1394)),
        _ocr_screen(("Disclosure and ads setting", 540, 156),
                    ("Branded content", 251, 970)),
        _ocr_screen(("Disclosure and ads setting", 540, 156),
                    ("Branded content", 251, 970),
                    ("Brand partnership", 276, 1200), ("Save", 540, 2288)),
        _ocr_screen(("Paid partnership", 540, 1140), ("Continue", 751, 1481)),
        _ocr_screen(("Everyone can view this post", 375, 1432)),
    ]
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=screens))
    monkeypatch.setattr(phone, "_tap", AsyncMock())

    assert await phone._handle_ad_disclosure("#DontLieToMe #ad") is True
    assert phone._tap.await_count == 5


@pytest.mark.asyncio
async def test_foreground_rechecks_transient_empty_focus(monkeypatch) -> None:
    class Client:
        def __init__(self, results):
            self.results = iter(results)
            self.calls = 0

        async def phone_command(self, _pad, _script):
            self.calls += 1
            return next(self.results)

    async def no_sleep(_seconds):
        pass

    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", no_sleep)
    client = Client(("", "mCurrentFocus=com.ss.android.ugc.trill/.MainActivity"))
    await TikTokPhone(client, "PAD-1", "account")._foreground()
    assert client.calls == 2

    client = Client(("", "mCurrentFocus=com.android.launcher/.Home", ""))
    with pytest.raises(VMOSCloudError, match="TikTok"):
        await TikTokPhone(client, "PAD-1", "account")._foreground()
    assert client.calls == 3


def test_video_menu_tracks_vertical_position() -> None:
    for expected in (1800, 1960):
        image = Image.new("RGB", (1080, 2400), "black")
        draw = ImageDraw.Draw(image)
        for x in (960, 990, 1020):
            draw.ellipse((x - 7, expected - 7, x + 7, expected + 7), fill="white")
        encoded = BytesIO()
        image.save(encoded, format="PNG")
        assert abs(PhoneScreen((), encoded.getvalue()).video_menu_y() - expected) <= 3


@pytest.mark.asyncio
@pytest.mark.parametrize("viewer_history,clipboard_chip,isolated", [(False, False, False), (False, True, False), (True, False, False), (True, True, False), (False, True, True), (True, True, True)])
async def test_share_url_requires_own_recent_public_video(monkeypatch, viewer_history, clipboard_chip, isolated) -> None:
    video_id = str(int(datetime.now(UTC).timestamp()) << 32 | 123)
    url = f"https://www.tiktok.com/@filmgods1214/video/{video_id}"

    commands = []
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

        async def phone_command(self, _pad, _command):
            commands.append(_command)
            if _command == "wm size":
                return "Physical size: 1080x2340"
            if "mCurrentFocus" in _command:
                return "mCurrentFocus=Window{abc u14 com.zhiliaoapp.musically/MainActivity}"
            return ""

    phone = TikTokPhone(Client(), "PAD-FR", "filmgods1214", android_user_id=14 if isolated else None)
    taps = []

    async def tap(x, y, pause=1.5):
        taps.append((x, y))

    monkeypatch.setattr(phone, "_tap", tap)
    monkeypatch.setattr(PhoneScreen, "video_menu_y", lambda _self: 1800)
    opened = PhoneScreen((ScreenLine("Узнайте, кто смотрел", 30, 2260, 600, 2300),), b"screen") if viewer_history else PhoneScreen((ScreenLine("@filmgods1214", 30, 1200, 330, 1240),))
    screens = iter((
        opened,
        PhoneScreen((ScreenLine("Copier le", 40, 1970, 190, 2020),)),
        PhoneScreen(()),
        PhoneScreen((ScreenLine("Rechercher", 730, 110, 1000, 155),)),
        PhoneScreen((ScreenLine("https://vt.tikt...", 370, 1575, 704, 1625),)) if clipboard_chip else PhoneScreen(()),
    ))

    async def read_screen(_client, _pad):
        return next(screens, PhoneScreen((
            ScreenLine("@filmgods1214", 30, 1200, 330, 1240),
            ScreenLine("Partager le profil", 300, 700, 700, 800),
        )))

    class HttpClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def get(self, _short):
            return httpx.Response(301, headers={"location": url})

    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", read_screen)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.httpx.AsyncClient", HttpClient)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.public_video_detail",
                        lambda *_: (url, "", datetime.now(UTC)))
    monkeypatch.setattr(PhoneScreen, "region_text", lambda *_: "Q .com/ZGdCaQKFy/")
    if clipboard_chip:
        monkeypatch.setattr(phone, "_native_copied_link", AsyncMock(side_effect=[None, "https://vt.tiktok.com/ZGdCaQKFy/"]))
    assert await phone._share_url(datetime.now(UTC) - timedelta(minutes=1), selected_video=viewer_history) == url
    assert taps[0] == (990, 1800)
    if isolated:
        assert 'input keyevent 279' not in commands
    if clipboard_chip:
        if isolated:
            assert "input tap 537 1560" in commands
            assert (537, 1600) not in taps
        else:
            assert (537, 1600) in taps
        monkeypatch.setattr(phone, "_native_copied_link", AsyncMock(return_value="https://vt.tiktok.com/ZGdCaQKFy/"))

    # A copied link to another account cannot confirm this task.
    screens = iter((
        PhoneScreen((ScreenLine("@filmgods1214", 30, 1200, 330, 1240),)),
        PhoneScreen((ScreenLine("Copier le", 40, 1970, 190, 2020),)),
        PhoneScreen(()),
        PhoneScreen((ScreenLine("Rechercher", 730, 110, 1000, 155),)), PhoneScreen(()),
    ))

    class WrongAuthor(HttpClient):
        async def get(self, _short):
            return httpx.Response(301, headers={"location": url.replace("filmgods1214", "other")})

    monkeypatch.setattr("app.services.vmos_phone_tiktok.httpx.AsyncClient", WrongAuthor)
    assert await phone._share_url(datetime.now(UTC) - timedelta(minutes=1)) is None


@pytest.mark.parametrize('native_owner',['q_q_q_qqqqqq','other_account'])
async def test_share_grid_requires_exact_native_owner_when_ocr_loses_underscores(monkeypatch,native_owner):
    phone=TikTokPhone(SimpleNamespace(screenshot=object(),phone_command=AsyncMock()),'PAD','q_q_q_qqqqqq')
    phone._native_public_grid_tile=AsyncMock(return_value=None)
    current=PhoneScreen((ScreenLine('@q_q q_ qqqqqq',20,320,440,390),))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',AsyncMock(return_value=current))
    monkeypatch.setattr(PhoneScreen,'selected_profile_tab',lambda self,y:(0,850))
    monkeypatch.setattr(PhoneScreen,'public_grid_tile_y',lambda self,y:1100)
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_owner',AsyncMock(return_value=native_owner))
    phone.verify_account=AsyncMock(return_value=False)
    class TileOpened(Exception):pass
    phone._tap=AsyncMock(side_effect=TileOpened())
    if native_owner=='q_q_q_qqqqqq':
        with pytest.raises(TileOpened):await phone._share_url(datetime.now(UTC))
        phone._tap.assert_awaited_once_with(150,1100)
        assert phone.phone_review_proof['owner_handle_verified'] is True
    else:
        assert await phone._share_url(datetime.now(UTC)) is None
        phone._tap.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('hide_label', ['Скрыть', 'Hide', 'Masquer'])
async def test_share_url_collapses_owner_recommendations_before_reading_grid(monkeypatch, hide_label):
    phone = TikTokPhone(SimpleNamespace(screenshot=object()), 'PAD', 'wanted')
    expanded = _ocr_screen(('@wanted', 350, 560), ('Share profile', 650, 850),
                           (hide_label, 950, 970))
    collapsed = _ocr_screen(('@wanted', 350, 560), ('Share profile', 650, 850))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen',
                        AsyncMock(side_effect=[expanded, collapsed]))
    monkeypatch.setattr(PhoneScreen, 'selected_profile_tab', lambda *_: None)
    phone._tap = AsyncMock()
    assert await phone._share_url(datetime.now(UTC)) is None
    phone._tap.assert_awaited_once_with(*expanded.find(hide_label).center)


async def test_own_public_grid_video_accepts_viewer_history_footer(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(screenshot=object()), 'PAD', 'wanted')
    profile = _ocr_screen(('@wanted', 350, 560), ('Share profile', 650, 850))
    opened = PhoneScreen((ScreenLine('Узнайте, кто смотрел ваши', 20, 2250, 650, 2300),), b'screen')
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(side_effect=[profile, opened]))
    monkeypatch.setattr(PhoneScreen, 'selected_profile_tab', lambda *_: (0, 1050))
    monkeypatch.setattr(PhoneScreen, 'public_grid_tile_y', lambda *_: 1250)
    monkeypatch.setattr(PhoneScreen, 'video_menu_y', lambda *_: 1800)
    phone._native_public_grid_tile = AsyncMock(return_value=None)
    class MenuOpened(Exception): pass
    phone._tap = AsyncMock(side_effect=[None, MenuOpened()])
    with pytest.raises(MenuOpened): await phone._share_url(datetime.now(UTC))
    assert phone._tap.await_args_list[-1].args == (990, 1800)
    assert phone.phone_review_proof['owner_handle_verified'] is True


@pytest.mark.parametrize('footer', ['Просмотры: 273', 'Узнайте, кто смотрел ваши'])
@pytest.mark.parametrize('user,acknowledged', [(15, True), (14, True), (15, False)])
async def test_owner_video_after_submit_requires_bound_copy_and_durable_tap(monkeypatch, user, acknowledged, footer):
    from app.services.vmos_phone_tiktok import PhoneSubmissionIncomplete
    client = SimpleNamespace(screenshot=object(), phone_command=AsyncMock(return_value=(
        f'topResumedActivity=ActivityRecord{{ u{user} com.ss.android.ugc.trill/'
        'com.ss.android.ugc.aweme.detail.ui.DetailActivity }')))
    phone = TikTokPhone(client, 'PAD', 'wanted', android_user_id=15,
                        package_name='com.ss.android.ugc.trill')
    phone.phone_review_proof.update(submit_intent=True, publish_tap_acknowledged=acknowledged)
    current = _ocr_screen((footer, 250, 2310))
    monkeypatch.setattr('app.services.vmos_phone_tiktok.read_screen', AsyncMock(return_value=current))
    phone.profile.dismiss_optional_data_prompt = AsyncMock(return_value=False)
    phone._tap = AsyncMock()
    monkeypatch.setattr('app.services.vmos_phone_tiktok.asyncio.sleep', AsyncMock())
    if user == 15 and acknowledged:
        await phone._complete_publish_confirmations()
        assert phone.phone_review_proof['own_video_visible'] is True
    else:
        with pytest.raises(PhoneSubmissionIncomplete):
            await phone._complete_publish_confirmations()
        assert not phone.phone_review_proof.get('own_video_visible')
    assert not phone.phone_review_proof.get('submit_completed')
    phone._tap.assert_not_awaited()


@pytest.mark.asyncio
async def test_share_url_opens_public_grid_before_first_tile(monkeypatch) -> None:
    def profile(tab: int) -> PhoneScreen:
        image = Image.new("RGB", (1080, 2400), "white")
        left = 112 if tab == 0 else 382
        image.paste("black", (left, 1279, left + 118, 1285))
        image.paste((80, 20, 20), (0, 1288, 359, 1650))
        image.paste((20, 80, 20), (361, 1288, 719, 1650))
        image.paste((20, 20, 80), (721, 1288, 1080, 1650))
        data = BytesIO()
        image.save(data, format="PNG")
        return PhoneScreen((
            ScreenLine("@wanted", 350, 540, 720, 600),
            ScreenLine("Share profile", 480, 966, 800, 1008),
        ), data.getvalue())

    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD", "wanted")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=[profile(1), profile(0)]))
    taps = []

    class TileOpened(Exception):
        pass

    async def tap(x, y, **_kwargs):
        taps.append((x, y))
        if len(taps) == 2:
            raise TileOpened

    monkeypatch.setattr(phone, "_tap", tap)
    with pytest.raises(TileOpened):
        await phone._share_url(datetime.now(UTC) - timedelta(minutes=1))
    assert taps[0] == (170, 1219)
    # The vertical point may move within the thumbnail as grid detection is
    # refined. The contract is public tab first, then the first video column.
    assert len(taps) == 2 and taps[1][0] == 150
    assert 1288 < taps[1][1] < 1650


@pytest.mark.asyncio
@pytest.mark.parametrize('promo_offset', [0, 230])
async def test_share_url_skips_draft_tile_on_compact_profile(monkeypatch, promo_offset) -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    image.paste("black", (112, 815, 230, 821))
    image.paste((80, 20, 20), (0, 824 + promo_offset, 359, 1300 + promo_offset))
    image.paste((20, 80, 20), (361, 824 + promo_offset, 719, 1300 + promo_offset))
    image.paste((20, 20, 80), (721, 824 + promo_offset, 1080, 1300 + promo_offset))
    data = BytesIO()
    image.save(data, format="PNG")
    profile = PhoneScreen((
        ScreenLine("@level.up146", 35, 340, 310, 390),
        ScreenLine("Подписки", 35, 480, 240, 530),
        ScreenLine("Подписчиков", 300, 480, 550, 530),
        ScreenLine("Профиль", 820, 2310, 1040, 2390),
        ScreenLine("Черновики: 2", 15, 835 + promo_offset, 280, 890 + promo_offset),
    ), data.getvalue())

    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD", "level.up146")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=profile))
    taps = []

    class TileOpened(Exception):
        pass

    async def tap(x, y, **_kwargs):
        taps.append((x, y))
        raise TileOpened

    monkeypatch.setattr(phone, "_tap", tap)
    with pytest.raises(TileOpened):
        await phone._share_url(datetime.now(UTC) - timedelta(minutes=1))
    assert len(taps) == 1 and taps[0][0] == 450
    assert 824 + promo_offset < taps[0][1] < 1300 + promo_offset


@pytest.mark.parametrize('drafts', [False, True])
async def test_native_public_grid_ignores_draft_cover_and_full_width_promo(monkeypatch, drafts):
    def cell(left, top=1033, kind='android.widget.FrameLayout', long_click='true', right=None):
        return {'class':kind,'clickable':'true','enabled':'true','long-clickable':long_click,
                'bounds':f'[{left},{top}][{right or left+358},{top+477}]'}
    public = [cell(361), cell(722), cell(0, 1513)]
    if not drafts:public.append(cell(0))
    nodes = [cell(0, 822, right=1080), cell(0, kind='android.widget.ImageView', long_click='false'), *public]
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock()), 'PAD', 'account', android_user_id=16)
    phone._foreground = AsyncMock()
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes', AsyncMock(return_value=nodes))
    target = await phone._native_public_grid_tile(837)
    assert target['bounds'].startswith('[361,1033]' if drafts else '[0,1033]')
    phone._foreground.assert_awaited_once()


async def test_native_public_grid_refuses_unverified_android_copy(monkeypatch):
    phone = TikTokPhone(SimpleNamespace(phone_command=AsyncMock()), 'PAD', 'account', android_user_id=16)
    node = {'class':'android.widget.FrameLayout','clickable':'true','enabled':'true',
            'long-clickable':'true','bounds':'[361,1033][719,1510]'}
    monkeypatch.setattr('app.services.vmos_native_identity.read_native_profile_nodes', AsyncMock(return_value=[node]))
    phone._foreground = AsyncMock(side_effect=VMOSCloudError('wrong bound copy'))
    with pytest.raises(VMOSCloudError, match='wrong bound copy'):
        await phone._native_public_grid_tile(837)


@pytest.mark.asyncio
async def test_login_screen_stops_phone_actions(monkeypatch) -> None:
    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/account.login.auth.I18nSignUpActivity"

    phone = TikTokPhone(Client(), "PAD-1", "account")
    editor = AsyncMock()
    monkeypatch.setattr(phone.profile, "open_editor", editor)
    with pytest.raises(TikTokLoginRequired, match="повторный вход"):
        await phone.verify_account()
    editor.assert_not_awaited()


@pytest.mark.asyncio
async def test_new_own_profile_without_edit_label_can_open_feed(monkeypatch) -> None:
    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/MainActivity"

    phone = TikTokPhone(Client(), "PAD-1", "newaccount")

    async def nodes(label):
        if label == "Профиль":
            return [Node("", "Профиль", "android.view.View", True, True,
                         (864, 2200, 1080, 2400))]
        if label == "@newaccount":
            return [Node("@newaccount", "", "android.widget.TextView", True, True,
                         (300, 500, 770, 620))]
        if label == "Поделиться профилем":
            return [Node("", "Поделиться профилем", "android.view.View", True, True,
                         (285, 827, 794, 959))]
        if label == "Главная":
            return [Node("", "Главная", "android.view.View", True, True,
                         (0, 2200, 216, 2400))]
        return []

    monkeypatch.setattr(phone.profile, "nodes", nodes)
    tap = AsyncMock()
    back = AsyncMock()
    editor = AsyncMock()
    monkeypatch.setattr(phone.profile, "tap", tap)
    monkeypatch.setattr(phone.profile, "back", back)
    monkeypatch.setattr(phone.profile, "open_editor", editor)

    await phone.open_feed()

    assert tap.await_count == 2
    back.assert_not_awaited()
    editor.assert_not_awaited()


@pytest.mark.asyncio
async def test_english_own_profile_can_open_feed(monkeypatch) -> None:
    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/MainActivity"

    phone = TikTokPhone(Client(), "PAD-1", "newaccount")
    handle_checks = 0

    async def nodes(label):
        nonlocal handle_checks
        if label == "Profile":
            return [Node("", "Profile", "android.view.View", True, True,
                         (864, 2200, 1080, 2400))]
        if label == "@newaccount":
            handle_checks += 1
            if handle_checks == 1:
                return []
            return [Node("@newaccount", "", "android.widget.TextView", True, True,
                         (300, 500, 770, 620))]
        if label == "Share profile":
            return [Node("", "Share profile", "android.view.View", True, True,
                         (285, 827, 794, 959))]
        if label == "Home":
            return [Node("", "Home", "android.view.View", True, True,
                         (0, 2200, 216, 2400))]
        return []

    monkeypatch.setattr(phone.profile, "nodes", nodes)
    tap = AsyncMock()
    editor = AsyncMock()
    monkeypatch.setattr(phone.profile, "tap", tap)
    monkeypatch.setattr(phone.profile, "open_editor", editor)

    await phone.open_feed()

    assert tap.await_count == 2
    assert handle_checks == 2
    editor.assert_not_awaited()


@pytest.mark.asyncio
async def test_french_ocr_home_opens_feed_when_accessibility_is_empty(monkeypatch) -> None:
    taps = []

    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/MainActivity"

        async def phone_tap(self, _pad, x, y):
            taps.append((x, y))

        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-FR", "account")
    monkeypatch.setattr(phone, "verify_account", AsyncMock(return_value=True))
    monkeypatch.setattr(phone.profile, "back", AsyncMock())
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=None))
    before = PhoneScreen((
        ScreenLine("Accueil", 50, 2300, 160, 2380),
        ScreenLine("Profil", 920, 2300, 1030, 2380),
    ))
    after = PhoneScreen((ScreenLine("Pour toi", 440, 150, 640, 220),))
    screenshots = iter((before, after))

    async def read_screen(_client, _pad):
        return next(screenshots)

    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", read_screen)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    await phone.open_feed()
    assert taps == [(105, 2340)]


@pytest.mark.asyncio
async def test_french_own_profile_at_current_layout_opens_feed(monkeypatch) -> None:
    taps = []

    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/MainActivity"

        async def phone_tap(self, _pad, x, y):
            taps.append((x, y))

        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-FR", "filmgods1214")
    profile = PhoneScreen((
        ScreenLine("@filmgods1214", 377, 255, 702, 298),
        ScreenLine("Partager le profil", 405, 559, 686, 593),
        ScreenLine("Accueil", 56, 2339, 159, 2361),
        ScreenLine("Profil", 934, 2338, 1012, 2361),
    ))
    feed = PhoneScreen((ScreenLine("Pour toi", 440, 150, 640, 220),))
    screenshots = iter((profile, profile, profile, feed))

    async def read_screen(_client, _pad):
        return next(screenshots)

    monkeypatch.setattr(phone.profile, "visible_nodes", AsyncMock(return_value=[]))
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock(return_value=False))
    editor = AsyncMock()
    monkeypatch.setattr(phone.profile, "open_editor", editor)
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=None))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", read_screen)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())

    await phone.open_feed()
    assert taps == [(107, 2350)]
    editor.assert_not_awaited()


@pytest.mark.asyncio
async def test_french_publish_controls_use_ocr_and_public_visibility(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-FR", "account")
    monkeypatch.setattr(phone, "_find", AsyncMock(return_value=None))
    next_screen = PhoneScreen((ScreenLine("Suivant", 720, 2150, 880, 2200),))
    public_screen = PhoneScreen((
        ScreenLine("Tout le monde peut voir cette", 110, 1200, 690, 1250),
    ))
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda _self, _box: 2000)
    monkeypatch.setattr(PhoneScreen, "region_text", lambda _self, _box: "Publier")
    screenshots = iter((next_screen, public_screen, public_screen))

    async def read_screen(_client, _pad):
        return next(screenshots)

    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen", read_screen)
    found_next = await phone._find_any("Далее", "Next", "Suivant", min_y=1800)
    assert found_next is not None and found_next.center == (800, 2175)
    found_post = await phone._find_any("Опубликовать", "Post", "Publier", min_y=1800)
    assert found_post is not None and found_post.center == (685, 2265)
    found_public = await phone._find_any("Tout le monde peut voir cette")
    assert found_public is not None


@pytest.mark.asyncio
async def test_preview_next_uses_verified_button_crop_when_full_ocr_misses_it(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD", "account")
    monkeypatch.setattr(phone, "_find", AsyncMock(return_value=None))
    current = PhoneScreen((ScreenLine("Выбрать О", 850, 150, 970, 190),))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=current))
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda _self, _box: 43000)
    monkeypatch.setattr(PhoneScreen, "region_text",
                        lambda _self, _box, **_kwargs: "> Далее")

    button = await phone._find_any("Далее", "Next", "Suivant", min_y=1800)
    assert button is not None and button.center == (705, 2265)


@pytest.mark.asyncio
async def test_public_visibility_accepts_wrapped_russian_label(monkeypatch) -> None:
    class Client:
        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD", "account")
    monkeypatch.setattr(phone, "_find", AsyncMock(return_value=None))
    current = PhoneScreen((
        ScreenLine("Эту публикацию могут просматривать", 120, 1490, 800, 1540),
        ScreenLine("все", 120, 1550, 200, 1600),
    ))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=current))
    visible = await phone._find_any("Эту публикацию могут просматривать все")
    assert visible is not None


@pytest.mark.asyncio
async def test_caption_tail_waits_for_tiktok_suggestions_to_settle(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD", "account")
    first = PhoneScreen((ScreenLine("#gta6", 30, 600, 150, 650),))
    second = PhoneScreen((ScreenLine("#gtaé6leaks", 30, 600, 250, 650),))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=[first, second]))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())

    assert await phone._wait_caption_tail("Текст #gta6leaks") is True


@pytest.mark.asyncio
async def test_switches_to_exact_account_before_action(monkeypatch) -> None:
    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/MainActivity"

    phone = TikTokPhone(Client(), "PAD-1", "wanted")
    selected = False
    taps = []
    after_switch_calls = 0

    async def nodes(label):
        if label == "Профиль":
            return [_node("Профиль")]
        if selected and label == "@wanted":
            return [_node("@wanted", 500)]
        if selected and label == "Поделиться профилем":
            return [Node("", "Поделиться профилем", "android.view.View", True, True,
                         (200, 800, 800, 900))]
        return []

    async def visible_nodes():
        nonlocal after_switch_calls
        if not taps or taps[-1] == "Профиль":
            return [_node("Switch account", 200)]
        after_switch_calls += 1
        if after_switch_calls == 1:
            return []  # TikTok has opened the sheet but not drawn its rows yet.
        return [_node("unrelated", 600), _node("wanted", 800)]

    async def tap(node):
        nonlocal selected
        taps.append(node.text)
        if node.text == "wanted":
            selected = True

    monkeypatch.setattr(phone.profile, "nodes", nodes)
    monkeypatch.setattr(phone.profile, "visible_nodes", visible_nodes)
    monkeypatch.setattr(phone.profile, "open_editor",
                        AsyncMock(side_effect=TikTokAccountMismatch("old")))
    monkeypatch.setattr(phone.profile, "back", AsyncMock())
    monkeypatch.setattr(phone.profile, "tap", tap)
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())

    assert await phone.verify_account() is False
    assert taps == ["Профиль", "Switch account", "wanted", "Профиль"]
    assert after_switch_calls == 2


@pytest.mark.asyncio
async def test_visual_account_mismatch_switches_before_action(monkeypatch) -> None:
    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/MainActivity"

        async def screenshot(self, _pad):
            return b"unused"

    phone = TikTokPhone(Client(), "PAD-1", "wanted")
    monkeypatch.setattr(phone.profile, "dismiss_known_prompt", AsyncMock())
    monkeypatch.setattr(phone.profile, "visible_nodes", AsyncMock(return_value=[]))
    monkeypatch.setattr(phone, "_foreground", AsyncMock())
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=PhoneScreen(())))
    monkeypatch.setattr(phone.profile, "open_editor",
                        AsyncMock(side_effect=TikTokAccountMismatch("old")))
    switch = AsyncMock(return_value=False)
    monkeypatch.setattr(phone, "_switch_account", switch)

    assert await phone.verify_account() is False
    switch.assert_awaited_once_with("old")

    switch.reset_mock()
    with pytest.raises(TikTokAccountMismatch):
        await phone.verify_account(allow_switch=False)
    switch.assert_not_awaited()


@pytest.mark.asyncio
async def test_switch_stops_when_target_is_not_on_phone(monkeypatch) -> None:
    class Client:
        async def phone_command(self, _pad, _script):
            return "mCurrentFocus=com.ss.android.ugc.trill/MainActivity"

    phone = TikTokPhone(Client(), "PAD-1", "wanted")
    monkeypatch.setattr(phone.profile, "nodes", AsyncMock(return_value=[_node("Профиль")]))
    monkeypatch.setattr(phone.profile, "open_editor",
                        AsyncMock(side_effect=TikTokAccountMismatch("old")))
    monkeypatch.setattr(phone.profile, "back", AsyncMock())
    visible = AsyncMock(side_effect=[[], [_node("Switch account", 200)]] +
                        [[_node("another_account", 800)]] * 3)
    monkeypatch.setattr(phone.profile, "visible_nodes", visible)
    tap = AsyncMock()
    monkeypatch.setattr(phone.profile, "tap", tap)
    with pytest.raises(VMOSCloudError, match="не найден на телефоне"):
        await phone.verify_account()
    assert tap.await_count == 2  # Profile tab and switcher; no account chosen.


@pytest.mark.asyncio
async def test_due_post_interrupts_warmup_before_session_counts(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    monkeypatch.setattr(phone, "open_feed", AsyncMock())

    async def due():
        return True

    with pytest.raises(WarmupInterrupted):
        await phone.warmup(video_count=20, duration_seconds=600, stop_if=due)


@pytest.mark.asyncio
async def test_publish_refuses_to_tap_without_public_visibility(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    monkeypatch.setattr(phone, "_verify_video_in_gallery", AsyncMock())
    monkeypatch.setattr(phone, "verify_account", AsyncMock())
    monkeypatch.setattr(phone.profile, "back", AsyncMock())
    monkeypatch.setattr(phone, "_foreground", AsyncMock())
    taps = []

    async def tap(x, y, pause=1.5):
        taps.append((x, y))

    async def find(label, **_kwargs):
        return None if label in {"Эту публикацию могут просматривать все",
                                 "Everyone can view this post",
                                 "Everyone can view this video",
                                 "Tout le monde peut voir cette", "OK"} else _node(label)

    monkeypatch.setattr(phone, "_tap", tap)
    monkeypatch.setattr(phone, "_publish_button", AsyncMock(return_value=(870, 115)))
    monkeypatch.setattr(phone, "_find", find)
    monkeypatch.setattr(phone, "_wait", AsyncMock(return_value=_node("Далее")))
    with pytest.raises(VMOSCloudError, match="публичную видимость"):
        await phone.publish(filename="autopost-4-345.mp4", caption="")
    assert (775, 2290) not in taps


@pytest.mark.asyncio
async def test_android16_camera_opens_verified_gallery_from_bottom_left(monkeypatch) -> None:
    client = SimpleNamespace(screenshot=AsyncMock())
    phone = TikTokPhone(client, "PAD-1", "account")
    camera = _ocr_screen(("ФОТО", 540, 1744), ("ТВОРЧЕСТВО", 847, 2302))
    image = Image.new("RGB", (1080, 2400), "white")
    ImageDraw.Draw(image).rectangle((15, 332, 319, 337), fill="black")
    all_bytes = BytesIO()
    image.save(all_bytes, format="PNG")
    all_gallery = PhoneScreen(_ocr_screen(("Недавнее", 544, 141),
                                           ("Все", 202, 273), ("Видео", 532, 273)).lines, all_bytes.getvalue())
    ImageDraw.Draw(image).rectangle((15, 332, 319, 337), fill="white")
    ImageDraw.Draw(image).rectangle((355, 332, 705, 337), fill="black")
    video_bytes = BytesIO()
    image.save(video_bytes, format="PNG")
    # The first video duration is absent from OCR, as on the actual phone.
    video_gallery = PhoneScreen(_ocr_screen(("Недавнее", 544, 141),
                                             ("Видео", 532, 273)).lines,
                                video_bytes.getvalue())
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=(camera, all_gallery, video_gallery)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    await phone._open_gallery_from_camera()
    assert [call.args for call in tap.await_args_list] == [(90, 2290), (532, 273)]


@pytest.mark.asyncio
async def test_android_camera_without_effects_tray_opens_gallery(monkeypatch) -> None:
    client = SimpleNamespace(screenshot=AsyncMock())
    phone = TikTokPhone(client, "PAD-1", "account")
    camera = _ocr_screen(("ФОТО", 540, 1744), ("KAMEPA", 540, 2302),
                         ("ЭФИР", 770, 2302))
    image = Image.new("RGB", (1080, 2400), "white")
    ImageDraw.Draw(image).rectangle((355, 332, 705, 337), fill="black")
    gallery_bytes = BytesIO()
    image.save(gallery_bytes, format="PNG")
    gallery = PhoneScreen(_ocr_screen(("Недавнее", 544, 141),
                                       ("Видео", 532, 273)).lines,
                          gallery_bytes.getvalue())
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=(camera, gallery)))
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    await phone._open_gallery_from_camera()
    tap.assert_awaited_once_with(90, 2290)


@pytest.mark.asyncio
async def test_profile_check_recovers_from_abandoned_gallery(monkeypatch) -> None:
    client = SimpleNamespace(screenshot=AsyncMock())
    phone = TikTokPhone(client, "PAD-1", "inside.gta20")
    gallery = _ocr_screen(("Недавнее", 540, 140), ("Видео", 540, 270))
    camera = _ocr_screen(("ФОТО", 540, 1744), ("KAMEPA", 540, 2302))
    inbox = _ocr_screen(("Входящие", 440, 120))  # bottom tab missed by OCR
    own = _ocr_screen(("@inside.gta20", 500, 420),
                      ("Поделиться профилем", 500, 760))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(side_effect=(gallery, camera, inbox, own)))
    back = AsyncMock()
    monkeypatch.setattr(phone.profile, "back", back)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    assert await phone._verify_visible_profile(allow_switch=False) is False
    assert back.await_count == 2
    assert [call.args[:2] for call in tap.await_args_list] == [(830, 2300)]


@pytest.mark.asyncio
async def test_preview_skips_second_next_when_publish_form_is_open(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    next_button = _node("Далее", y=2200)
    wait = AsyncMock(return_value=next_button)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_wait_any", wait)
    monkeypatch.setattr(phone, "_tap", tap)
    monkeypatch.setattr(phone, "_publish_button", AsyncMock(return_value=(798, 2295)))

    await phone._advance_to_publish_form()
    wait.assert_awaited_once()
    tap.assert_awaited_once_with(*next_button.center)


@pytest.mark.asyncio
async def test_preview_uses_second_next_when_editor_is_open(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    next_button = _node("Далее", y=2200)
    wait = AsyncMock(return_value=next_button)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_wait_any", wait)
    monkeypatch.setattr(phone, "_tap", tap)
    monkeypatch.setattr(phone, "_publish_button",
                        AsyncMock(side_effect=VMOSCloudError("not on publish form")))

    await phone._advance_to_publish_form()
    assert wait.await_count == 2
    assert tap.await_count == 2


@pytest.mark.asyncio
async def test_caption_field_accepts_form_when_thumbnail_label_is_unreadable(monkeypatch) -> None:
    phone = TikTokPhone(SimpleNamespace(screenshot=AsyncMock()), "PAD-1", "account")
    form = _ocr_screen(("# Хэштеги", 165, 758),
                       ("Эту публикацию могут просматривать все", 350, 1370))
    form = PhoneScreen(form.lines, image=b"screenshot")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=form))
    monkeypatch.setattr(PhoneScreen, "region_text",
                        lambda _self, _box, **_kwargs: "Добавьте описание...\n")
    monkeypatch.setattr(phone.profile, "nodes", AsyncMock(return_value=[]))
    publish_button = AsyncMock(return_value=(798, 2295))
    monkeypatch.setattr(phone, "_publish_button", publish_button)
    tap = AsyncMock()
    monkeypatch.setattr(phone, "_tap", tap)

    await phone._focus_caption_field()
    publish_button.assert_awaited_once()
    tap.assert_awaited_once_with(200, 250)


@pytest.mark.asyncio
async def test_gallery_file_uses_hash_when_android_shell_media_query_fails() -> None:
    client = SimpleNamespace(
        phone_command=AsyncMock(return_value="Error while accessing provider:media\n"
                                                "android.os.DeadObjectException"),
        phone_video_matches=AsyncMock(return_value=True),
    )
    phone = TikTokPhone(client, "PAD-1", "account", expected_video_size=21,
                       expected_video_sha256="a" * 64)
    await phone._verify_video_in_gallery("autopost-12-345.mp4")
    client.phone_video_matches.assert_awaited_once_with(
        "PAD-1", "autopost-12-345.mp4", 21, "a" * 64)


@pytest.mark.asyncio
async def test_error_after_publish_tap_is_uncertain(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    monkeypatch.setattr(phone, "_verify_video_in_gallery", AsyncMock())
    monkeypatch.setattr(phone, "verify_account", AsyncMock())
    monkeypatch.setattr(phone.profile, "back", AsyncMock())
    monkeypatch.setattr(phone.profile, "tap", AsyncMock())
    taps = []

    async def tap(x, y, pause=1.5):
        taps.append((x, y))

    async def find(label, **_kwargs):
        return None if label == "OK" else _node(label)

    monkeypatch.setattr(phone, "_tap", tap)
    monkeypatch.setattr(phone, "_publish_button", AsyncMock(return_value=(870, 115)))
    monkeypatch.setattr(phone, "_find", find)
    monkeypatch.setattr(phone, "_wait", AsyncMock(return_value=_node("Далее")))
    monkeypatch.setattr(phone, "_foreground", AsyncMock())
    monkeypatch.setattr(phone, "_share_url", AsyncMock(side_effect=VMOSCloudError("network")))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    with pytest.raises(PhonePublishUncertain):
        await phone.publish(filename="autopost-4.mp4", caption="")
    assert (870, 115) in taps


@pytest.mark.asyncio
async def test_english_publish_controls_reach_submit(monkeypatch) -> None:
    phone = TikTokPhone(object(), "PAD-1", "account")
    monkeypatch.setattr(phone, "_verify_video_in_gallery", AsyncMock())
    monkeypatch.setattr(phone, "verify_account", AsyncMock(return_value=False))
    monkeypatch.setattr(phone, "_foreground", AsyncMock())
    monkeypatch.setattr(phone, "_share_url", AsyncMock(return_value=None))
    monkeypatch.setattr("app.services.vmos_phone_tiktok.asyncio.sleep", AsyncMock())
    taps = []

    async def tap(x, y, pause=1.5):
        taps.append((x, y))

    async def find(label, **_kwargs):
        if label in {"Next", "Post", "Everyone can view this post"}:
            return _node(label)
        return None

    monkeypatch.setattr(phone, "_tap", tap)
    monkeypatch.setattr(phone, "_publish_button", AsyncMock(return_value=(870, 115)))
    monkeypatch.setattr(phone, "_find", find)
    assert await phone.publish(filename="autopost-4.mp4", caption="") is None
    assert (870, 115) in taps


@pytest.mark.asyncio
async def test_publish_button_uses_verified_top_control(monkeypatch) -> None:
    picture = Image.new("RGB", (1080, 2400), "white")
    ImageDraw.Draw(picture).rectangle((720, 75, 1020, 155), fill=(245, 40, 82))
    encoded = BytesIO()
    picture.save(encoded, format="PNG")
    current = PhoneScreen((), encoded.getvalue())
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=current))
    monkeypatch.setattr(PhoneScreen, "region_text",
                        lambda _self, _box, **_kwargs: "Опубликовать")
    phone = TikTokPhone(object(), "PAD-1", "account")
    assert await phone._publish_button() == (870, 115)

    ImageDraw.Draw(picture).rectangle((720, 75, 1020, 155), fill="white")
    encoded = BytesIO()
    picture.save(encoded, format="PNG")
    monkeypatch.setattr("app.services.vmos_phone_tiktok.read_screen",
                        AsyncMock(return_value=PhoneScreen((), encoded.getvalue())))
    monkeypatch.setattr(phone, "_find_any", AsyncMock(return_value=None))
    with pytest.raises(VMOSCloudError, match="кнопку публикации"):
        await phone._publish_button()
