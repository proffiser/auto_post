import io
import numpy as np
from PIL import Image,ImageFilter
import pytest
from app.services.gameplay_render_evidence import VERSION,compare,correct_type,provenance


def encoded(im):
    out=io.BytesIO();im.save(out,format='PNG');return out.getvalue()


def test_actual_contained_foreground_matches_without_using_blurred_background():
    im=Image.fromarray(np.random.default_rng(42).integers(0,255,(720,1280,3),dtype=np.uint8)).filter(ImageFilter.GaussianBlur(8))
    out=Image.new('RGB',(540,960),'black');out.paste(im.resize((540,304)),(0,328))
    assert compare(encoded(im),encoded(out))['matches']
    other=Image.new('RGB',(1280,720),'green')
    assert not compare(encoded(other),encoded(out))['matches']


def proof():return {'version':VERSION,'matched':True,'outputChecksum':'render-sha'}


def rejected():
    return {'checksum':'render-sha','decision':'REJECT','content_type':'SPORTS_ACTION','media_kind':'LIVE_ACTION',
        'rejection_reasons':['Не подходит выбранный тип контента','Вместо игрового процесса в исходнике снято реальное событие'],
        'reasons':['Не подходит выбранный тип контента'],'warning_reasons':[]}


def test_matching_source_only_corrects_type_and_still_requires_review():
    result=correct_type(rejected(),proof())
    assert result['decision']=='WARN' and result['content_type']==result['media_kind']=='GAMEPLAY'
    assert not result['rejection_reasons'] and result['warning_reasons']
    assert result['recommended_action']=='MANUAL_REVIEW'


@pytest.mark.parametrize('error',['В видео обнаружен чужой рекламный баннер','Обнаружена неразрешённая ссылка',
    'Недостаточное качество видео','Постоянный чужой watermark или логотип'])
def test_other_failures_are_never_removed_by_source_identity(error):
    value=rejected();value['rejection_reasons'].append(error)
    result=correct_type(value,proof())
    assert result['decision']=='REJECT' and result['rejection_reasons']==[error]


@pytest.mark.parametrize('changes',[{'matched':False},{'outputChecksum':'other-output'},{'version':'outdated'}])
def test_stale_or_failed_pixel_proof_cannot_change_qa(changes):
    value=rejected();assert correct_type(value,{**proof(),**changes})==value


async def test_unverified_source_never_triggers_frame_capture():
    assert await provenance('missing','missing',{'content_type':'SPORTS_ACTION'}, {},[],owner='owner') is None
