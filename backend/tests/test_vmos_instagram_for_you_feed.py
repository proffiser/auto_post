from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw

from app.services.vmos_phone_instagram import InstagramPhone, InstagramPublishUncertain, _for_you_reels_feed
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('focus,expected',[
    ('topResumedActivity=ActivityRecord{x u12 com.instagram.android/com.instagram.mainactivity.InstagramMainActivity t1}',True),
    ('topResumedActivity=ActivityRecord{x u12 com.instagram.android/.activity.MainTabActivity t1}',True),
    ('topResumedActivity=ActivityRecord{x u12 com.instagram.android/com.instagram.android.activity.MainTabActivity t1}',True),
    ('topResumedActivity=ActivityRecord{x u0 com.instagram.android/com.instagram.mainactivity.InstagramMainActivity t1}',False),
    ('topResumedActivity=ActivityRecord{x u12 other.app/com.instagram.mainactivity.InstagramMainActivity t1}',False),
    ('topResumedActivity=ActivityRecord{x u12 com.instagram.android/.activity.OtherActivity t1}',False),
    ('topResumedActivity=ActivityRecord{x u12 com.instagram.android/com.instagram.mainactivity.InstagramMainActivityOther t1}',False),
])
def test_main_activity_requires_exact_package_copy_and_observed_activity(focus,expected):
    from app.services.vmos_phone_instagram import _bound_main_activity
    assert _bound_main_activity(focus,'com.instagram.android',12) is expected


def feed(mode='valid'):
    lines = (ScreenLine('Для вас', 230, 120, 480, 190), ScreenLine('Друзья', 550, 120, 810, 190))
    if mode == 'missing_header':
        lines = lines[:1]
    image = Image.new('RGB', (1080, 2340 if mode == 'wrong_size' else 2400), 'black')
    draw = ImageDraw.Draw(image)
    color = (120,) * 3 if mode == 'dimmed' else (245,) * 3
    draw.rectangle((285, 2160, 354, 2219), fill=color)
    draw.rectangle((70, 2160, 89 if mode != 'wrong_tab' else 149, 2219), fill=color)
    raw = BytesIO();image.save(raw, format='PNG')
    return PhoneScreen(lines, b'invalid' if mode == 'invalid_image' else raw.getvalue())


@pytest.mark.parametrize('mode', ['valid', 'dimmed', 'wrong_tab', 'missing_header', 'wrong_size', 'invalid_image'])
def test_new_reels_feed_requires_header_and_undimmed_selected_reels(mode):
    assert _for_you_reels_feed(feed(mode)) is (mode == 'valid')


@pytest.mark.parametrize('mode', ['valid', 'dimmed', 'wrong_tab', 'missing_header', 'wrong_size', 'invalid_image'])
def test_navigation_can_use_footer_without_weakening_submission_confirmation(mode):
    assert _for_you_reels_feed(feed(mode),require_header=False) is (mode in ('valid','missing_header'))


@pytest.mark.parametrize('header,expected',[
    ('Для вас v Друзья',True),('For you Friends',True),
    ('Reels Друзья',True),('Reels Friends',True),
    ('Для вас',False),('Новое видео Reels Поделиться',False),
])
def test_isolated_header_read_recovers_text_missed_over_a_bright_video(monkeypatch,header,expected):
    image=feed().image
    current=PhoneScreen((ScreenLine('17:10',20,10,140,60),),image)
    calls=[]
    def region(self,box,*,languages):
        calls.append((box,languages));return header
    monkeypatch.setattr(PhoneScreen,'region_text',region)
    assert _for_you_reels_feed(current) is expected
    assert calls[0]==((200,100,970,235),'rus+eng')
    assert len(calls)<=3


@pytest.mark.parametrize('first,second,expected',[
    ('Reels”.','',True),('Reel$©',"Reels'v",True),
    ('Фото','Новое видео Reels',False),
])
def test_classic_reels_title_uses_bounded_english_crop(monkeypatch,first,second,expected):
    current=PhoneScreen((),feed().image)
    def region(self,box,*,languages):
        if languages=='rus+eng':return 'background noise'
        return first if box==(250,120,500,205) else second
    monkeypatch.setattr(PhoneScreen,'region_text',region)
    assert _for_you_reels_feed(current) is expected


@pytest.mark.parametrize('mode',['dimmed','wrong_tab','wrong_size','invalid_image'])
def test_header_fallback_cannot_bypass_the_footer_checks(monkeypatch,mode):
    current=PhoneScreen((),feed(mode).image)
    def forbidden(*args,**kwargs):raise AssertionError('Do not inspect a header before validating the footer')
    monkeypatch.setattr(PhoneScreen,'region_text',forbidden)
    assert not _for_you_reels_feed(current)


@pytest.mark.parametrize('mode', ['user0', 'user17', 'new_main_user12', 'wrong_user', 'wrong_package', 'wrong_activity', 'wrong_tab'])
async def test_new_feed_acceptance_checks_copy_and_never_repeats_share(monkeypatch, mode):
    expected = 12 if mode == 'new_main_user12' else 17 if mode == 'user17' else 0
    actual = 14 if mode == 'wrong_user' else expected
    package = 'other.app' if mode == 'wrong_package' else 'com.instagram.android'
    activity = ('com.instagram.mainactivity.InstagramMainActivity' if mode == 'new_main_user12'
                else '.activity.OtherActivity' if mode == 'wrong_activity' else '.activity.MainTabActivity')
    client = SimpleNamespace(phone_command=AsyncMock(return_value=f'topResumedActivity=ActivityRecord{{x u{actual} {package}/{activity} t300}}'))
    phone = InstagramPhone(client, 'PAD', 'expected', android_user_id=expected)
    form = PhoneScreen((ScreenLine('Новое видео Reels', 200, 100, 700, 180),))
    phone._reel_share_button = AsyncMock(return_value=(800, 2080))
    phone._tap = AsyncMock()
    phone._wait_screen = AsyncMock(return_value=feed('wrong_tab' if mode == 'wrong_tab' else 'valid'))
    monkeypatch.setattr('app.services.vmos_phone_instagram.asyncio.sleep', AsyncMock())
    if mode in ('user0', 'user17', 'new_main_user12'):
        assert await phone._submit_reel(form) is None
        assert phone.phone_review_proof['submit_completed'] is True
        assert phone.phone_review_proof['submission_feed_layout'] == 'for_you_friends'
    else:
        with pytest.raises(InstagramPublishUncertain):
            await phone._submit_reel(form)
        assert not phone.phone_review_proof.get('submit_completed')
    phone._tap.assert_awaited_once_with(800, 2080)
