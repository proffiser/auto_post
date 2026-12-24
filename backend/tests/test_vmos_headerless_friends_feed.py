import io

import pytest
from PIL import Image, ImageDraw

from app.services.vmos_phone_tiktok import _visible_submission_feed
from app.services.vmos_screen import PhoneScreen, ScreenLine


@pytest.mark.parametrize('mode', ['friends', 'home', 'dimmed', 'missing_inbox', 'wrong_size', 'invalid_image'])
def test_headerless_feed_requires_undimmed_uniquely_selected_friends_tab(mode):
    lines = tuple(ScreenLine(text, x, 2350, x + 160, 2380)
                  for text, x in [('Главная', 25), ('Друзья', 245),
                                  ('Входящие', 670), ('Профиль', 885)])
    image = Image.new('RGB', (1080, 2340 if mode == 'wrong_size' else 2400), 'black')
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(lines):
        active = index == (0 if mode == 'home' else 1)
        color = 120 if mode == 'dimmed' else 245 if active else 160
        draw.rectangle((line.left, line.top, line.left + 30, line.top + 10), fill=(color,) * 3)
    raw = io.BytesIO()
    image.save(raw, format='PNG')
    if mode == 'missing_inbox':
        lines = tuple(line for index, line in enumerate(lines) if index != 2)
    current = PhoneScreen(lines, b'invalid' if mode == 'invalid_image' else raw.getvalue())
    assert _visible_submission_feed(current) is (mode == 'friends')
