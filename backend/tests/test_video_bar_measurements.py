"""Dark scene content and blank frames are not encoded letterboxing."""
import io

import pytest
from PIL import Image,ImageDraw

from app.services.video_suitability import image_measurements


def measured(image):
    data=io.BytesIO();image.save(data,format='PNG')
    return image_measurements(data.getvalue())


def test_blank_frame_is_not_measured_as_black_bars():
    value=measured(Image.new('RGB',(320,180),'black'))
    assert value['brightness']==0
    assert value['black_bars_ratio']==0


def test_dark_foreground_with_gradual_horizon_is_scene_content():
    image=Image.new('RGB',(320,180))
    draw=ImageDraw.Draw(image)
    for y in range(120):
        value=max(0,40-y//3)
        draw.line((0,y,319,y),fill=(value,value//2,0))
    draw.ellipse((154,99,166,107),fill='orange')
    assert measured(image)['black_bars_ratio']==0


@pytest.mark.parametrize('box,expected',[
    ((0,18,320,162),.2),
    ((40,0,280,180),.25),
    ((0,0,320,144),.2),
    ((40,18,280,162),.4),
    ((0,72,320,108),.8),
])
def test_encoded_bars_keep_their_actual_area(box,expected):
    image=Image.new('RGB',(320,180),'black')
    image.paste(Image.new('RGB',(box[2]-box[0],box[3]-box[1]),(90,120,160)),box)
    assert measured(image)['black_bars_ratio']==pytest.approx(expected,abs=.015)
