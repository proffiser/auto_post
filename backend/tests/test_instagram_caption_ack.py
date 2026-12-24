from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from app.services.vmos_phone_instagram import InstagramPhone
from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_screen import PhoneScreen,ScreenLine

def screen(*rows):return PhoneScreen(tuple(ScreenLine(t,200,y-20,800,y+20) for t,y in rows))

@pytest.mark.parametrize('lost_ack,readback,allowed',[
    (True,[True],True),(True,[False,True],True),(True,[None,None,None],False),
    (True,[False,False,False],False),(False,[False,True],True),(False,[False,None,None],False),
])
async def test_caption_acknowledgement_is_recovered_only_with_exact_readback(monkeypatch,lost_ack,readback,allowed):
    v=SimpleNamespace(phone_input_text=AsyncMock(side_effect=VMOSCloudError('synthetic acknowledgement lost') if lost_ack else None))
    p=InstagramPhone(v,'fixture','fixture.handle',android_user_id=12)
    form=screen(('Новое видео Reels',150),('Добавьте подпись',1100));focused=screen(('OK',135))
    monkeypatch.setattr(p,'prepare_reel',AsyncMock(return_value=form))
    monkeypatch.setattr(p,'_screen',AsyncMock(side_effect=[focused,form]))
    monkeypatch.setattr(p,'_tap',AsyncMock());monkeypatch.setattr(p,'_native_caption_matches',AsyncMock(side_effect=readback))
    submit=AsyncMock(return_value=None);monkeypatch.setattr(p,'_submit_reel',submit)
    if allowed:
        await p.publish(filename='autopost-1-2.mp4',caption='Grounded fixture caption')
        submit.assert_awaited_once();assert p.phone_review_proof['caption_verified']
    else:
        with pytest.raises(VMOSCloudError):await p.publish(filename='autopost-1-2.mp4',caption='Grounded fixture caption')
        submit.assert_not_awaited()
    v.phone_input_text.assert_awaited_once()
