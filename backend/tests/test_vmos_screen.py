"""OCR fallback must identify the exact phone account and refuse ambiguous UI."""

from io import BytesIO
from types import SimpleNamespace

from PIL import Image
import pytest

from app.services.vmos_cloud import VMOSCloudError
from app.services.vmos_profile_phone import (ProfilePhone, TikTokAccountMismatch,
                                             TikTokUsernameUnavailable)
from app.services.vmos_screen import PhoneScreen, ScreenLine, _recognize


def _phone_screen(*rows: tuple[str, int, int, int, int]) -> PhoneScreen:
    return PhoneScreen(tuple(ScreenLine(*row) for row in rows))


def test_single_public_video_is_opened_inside_its_thumbnail_not_on_top_edge():
    image = Image.new("RGB", (1080, 2400), "white")
    for y in range(1060, 1550):
        for x in range(358):
            image.putpixel((x, y), (20, 30, 70))
    raw = BytesIO()
    image.save(raw, format="PNG")
    screen = PhoneScreen((), raw.getvalue())
    assert 1100 <= screen.public_grid_tile_y(839) < 1500


def test_ocr_groups_words_and_matches_exact_handle(monkeypatch) -> None:
    image = BytesIO()
    Image.new("RGB", (1080, 2400), "white").save(image, format="JPEG")
    tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
           "5\t1\t1\t1\t1\t1\t400\t850\t130\t30\t95\tPartager\n"
           "5\t1\t1\t1\t1\t2\t540\t850\t25\t30\t95\tle\n"
           "5\t1\t1\t1\t1\t3\t570\t850\t100\t30\t95\tprofil\n"
           "5\t1\t2\t1\t1\t1\t300\t550\t350\t40\t95\t@user317140132618\n")
    monkeypatch.setattr("app.services.vmos_screen.subprocess.run",
                        lambda *_args, **_kwargs: SimpleNamespace(
                            returncode=0, stdout=tsv.encode(), stderr=b""))
    result = _recognize(image.getvalue())
    assert result.find("Partager le profil").left == 400
    assert result.find_word("profil").left == 570
    assert result.has_handle("user317140132618")
    assert not result.has_handle("user3171")


def test_ocr_normalizes_native_vmos_screen_for_touch_coordinates(monkeypatch) -> None:
    source = BytesIO()
    Image.new("RGB", (1080, 2340), "white").save(source, format="JPEG")
    seen = {}

    def recognize(_command, *, input, **_kwargs):
        with Image.open(BytesIO(input)) as normalized:
            seen["size"] = normalized.size
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr("app.services.vmos_screen.subprocess.run", recognize)
    result = _recognize(source.getvalue())
    assert seen["size"] == (1080, 2400)
    with Image.open(BytesIO(result.image)) as normalized:
        assert normalized.size == (1080, 2400)


@pytest.mark.parametrize("recognized_word", ['"', '"LIVE', '"Post"'])
def test_literal_ocr_quotes_do_not_swallow_following_screen_labels(monkeypatch, recognized_word):
    from app.services.vmos_phone_tiktok import _visible_submission_feed

    image = BytesIO()
    Image.new("RGB", (1080, 2400), "white").save(image, format="PNG")
    rows = [(recognized_word, 450, 500), ("Friends", 450, 170),
            ("Home", 60, 2290), ("Inbox", 700, 2290), ("Profile", 960, 2290)]
    tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    tsv += "".join(f"5\t1\t{i}\t1\t1\t1\t{x}\t{y}\t90\t35\t95\t{word}\n"
                   for i, (word, x, y) in enumerate(rows, 1))
    monkeypatch.setattr("app.services.vmos_screen.subprocess.run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout=tsv.encode(), stderr=b""))
    result = _recognize(image.getvalue())
    assert result.find_word(recognized_word).text == recognized_word
    assert result.find("Profile").top == 2290
    assert all("\t" not in line.text and "\n" not in line.text for line in result.lines)
    assert _visible_submission_feed(result)


def test_profile_tab_marker_distinguishes_private_tab_from_public_grid() -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    image.paste("black", (382, 1279, 500, 1285))  # private tab underline
    image.paste("black", (80, 1288, 260, 1500))   # first thumbnail, not a tab
    data = BytesIO()
    image.save(data, format="PNG")
    current = PhoneScreen((), data.getvalue())
    assert current.selected_profile_tab(1008) == (1, 1279)

    image.paste("white", (382, 1279, 500, 1285))
    image.paste("black", (112, 1279, 230, 1285))
    data = BytesIO()
    image.save(data, format="PNG")
    assert PhoneScreen((), data.getvalue()).selected_profile_tab(1008) == (0, 1279)


def test_profile_tab_marker_above_dark_samsung_thumbnail() -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    image.paste("black", (120, 1093, 222, 1099))
    image.paste("black", (0, 1100, 300, 1500))
    data = BytesIO()
    image.save(data, format="PNG")
    assert PhoneScreen((), data.getvalue()).selected_profile_tab(859) == (0, 1093)


def test_video_menu_detects_samsung_three_dots() -> None:
    image = Image.new("RGB", (1080, 2400), (112, 112, 112))
    for center in (978, 1000, 1023):
        image.paste("white", (center - 5, 1894, center + 6, 1903))
    data = BytesIO()
    image.save(data, format="PNG")
    assert PhoneScreen((), data.getvalue()).video_menu_y() in range(1894, 1903)


def test_video_menu_detects_compact_owner_post_dots() -> None:
    image = Image.new("RGB", (1080, 2400), "black")
    for center in (965, 990, 1020):
        image.paste("white", (center - 3, 1736, center + 4, 1741))
    data = BytesIO()
    image.save(data, format="PNG")
    assert PhoneScreen((), data.getvalue()).video_menu_y() in range(1736, 1741)


def test_video_menu_does_not_tap_comment_bubble_outline() -> None:
    image = Image.new("RGB", (1080, 2400), "black")
    # The comment bubble can look like three dots to a five-pixel probe.
    for x in (965, 980, 990, 1005, 1020):
        image.paste("white", (x, 1580, x + 2, 1585))
    for x in (970, 995, 1020):
        image.paste("white", (x - 5, 1853, x + 6, 1866))
    data = BytesIO()
    image.save(data, format="PNG")
    assert PhoneScreen((), data.getvalue()).video_menu_y() in range(1853, 1866)


def test_video_menu_uses_lower_share_dots_when_comment_is_stronger() -> None:
    image = Image.new("RGB", (1080, 2400), "black")
    for x in (970, 995, 1020):
        image.paste("white", (x - 5, 1590, x + 6, 1610))
        image.paste("white", (x - 5, 1940, x + 6, 1947))
    data = BytesIO()
    image.save(data, format="PNG")
    assert PhoneScreen((), data.getvalue()).video_menu_y() in range(1940, 1947)


def test_profile_grid_skips_full_width_card() -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    image.paste("black", (112, 677, 230, 683))
    image.paste((60, 60, 60), (200, 850, 600, 940))
    image.paste((80, 20, 20), (0, 1020, 359, 1600))
    image.paste((20, 80, 20), (361, 1020, 719, 1600))
    image.paste((20, 20, 80), (721, 1020, 1080, 1600))
    data = BytesIO()
    image.save(data, format="PNG")
    current = PhoneScreen((), data.getvalue())
    assert current.selected_profile_tab(500) == (0, 677)
    assert 1020 <= current.public_grid_tile_y(677) < 1150


def test_profile_grid_finds_white_seams_between_similar_creatives() -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    image.paste("black", (112, 677, 230, 683))
    image.paste((60, 48, 42), (0, 1080, 1080, 1600))
    for x in (359, 360, 719, 720):
        image.paste("white", (x, 1080, x + 1, 1600))
    data = BytesIO()
    image.save(data, format="PNG")
    current = PhoneScreen((), data.getvalue())
    assert current.selected_profile_tab(500) == (0, 677)
    assert 1080 <= current.public_grid_tile_y(677) < 1200


def test_share_copy_icon_follows_reordered_link_label() -> None:
    image = Image.new("RGB", (1080, 2400), "white")
    image.paste((50, 119, 255), (400, 1900, 500, 2000))
    data = BytesIO()
    image.save(data, format="PNG")
    current = PhoneScreen((), data.getvalue())
    assert current.copy_link_icon(ScreenLine("Ссылка", 400, 2050, 500, 2070)) == (450, 1950)
    assert current.copy_link_icon(ScreenLine("Ссылка", 50, 2050, 150, 2070)) is None


def test_video_menu_detects_white_dots_on_bright_blue_video() -> None:
    image = Image.new("RGB", (1080, 2400), (70, 180, 250))
    for center in (978, 1000, 1023):
        image.paste((240, 250, 255), (center - 5, 1938, center + 6, 1949))
    data = BytesIO()
    image.save(data, format="PNG")
    assert PhoneScreen((), data.getvalue()).video_menu_y() in range(1938, 1949)


def test_video_menu_ignores_album_art_bright_fragments_below_actual_dots() -> None:
    image = Image.new('RGB', (1080, 2400), (100, 70, 45))
    for x in (978, 1000, 1023):
        image.paste((250, 250, 250), (x-5, 1938, x+6, 1949))
        # Photo/album artwork can create a lower row of bright-looking runs.
        image.paste((245, 210, 190), (x-5, 2040, x+6, 2060))
        image.paste((245, 245, 245), (x-5, 2080, x+6, 2110))
    data = BytesIO()
    image.save(data, format='PNG')
    assert PhoneScreen((), data.getvalue()).video_menu_y() in range(1938, 1949)


@pytest.mark.asyncio
async def test_visual_editor_refuses_wrong_account_before_tap(monkeypatch) -> None:
    screen = _phone_screen(
        ("@other_account", 350, 550, 700, 600),
        ("Partager le profil", 400, 850, 680, 890),
    )

    class FakePhone:
        async def phone_tap(self, *_args):
            pytest.fail("The wrong account must never be touched")

    editor = ProfilePhone(FakePhone(), "PAD")
    monkeypatch.setattr(editor, "_screen", lambda: _async_value(screen))
    with pytest.raises(TikTokAccountMismatch):
        await editor._open_editor_visual("wanted_account")


@pytest.mark.asyncio
async def test_visual_editor_uses_share_button_anchor(monkeypatch) -> None:
    profile = _phone_screen(
        ("@wanted_account", 350, 550, 700, 600),
        ("Partager le profil", 400, 850, 680, 890),
    )
    opened = _phone_screen(
        ("Modifier le profil", 340, 130, 730, 180),
        ("tiktok.com/@wanted_account", 300, 1200, 800, 1250),
    )
    screens = iter((profile, opened))

    class FakePhone:
        def __init__(self):
            self.taps = []

        async def phone_tap(self, _pad, x, y):
            self.taps.append((x, y))

    phone = FakePhone()
    editor = ProfilePhone(phone, "PAD")
    monkeypatch.setattr(editor, "_screen", lambda: _async_value(next(screens)))
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", _no_sleep)
    await editor._open_editor_visual("wanted_account")
    assert phone.taps == [(260, 870)]


@pytest.mark.asyncio
async def test_visual_editor_recovers_hidden_profile_tab_before_verifying_account(monkeypatch) -> None:
    overlay = _phone_screen(("Share to", 400, 1000, 700, 1060))
    feed = _phone_screen(("Profile", 930, 2300, 1040, 2380))
    profile = _phone_screen(
        ("@wanted_account", 350, 550, 700, 600),
        ("Share profile", 400, 850, 680, 890),
    )
    opened = _phone_screen(
        ("Edit profile", 340, 130, 730, 180),
        ("tiktok.com/@wanted_account", 300, 1200, 800, 1250),
    )
    screens = iter((overlay, overlay, feed, profile, opened))

    class FakePhone:
        def __init__(self):
            self.commands = []
            self.taps = []

        async def phone_command(self, _pad, command):
            self.commands.append(command)

        async def phone_tap(self, _pad, x, y):
            self.taps.append((x, y))

    phone = FakePhone()
    editor = ProfilePhone(phone, "PAD")
    monkeypatch.setattr(editor, "_screen", lambda: _async_value(next(screens)))
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", _no_sleep)

    await editor._open_editor_visual("wanted_account")

    assert phone.commands == ["input keyevent 4"]
    assert phone.taps == [(985, 2340), (260, 870)]


@pytest.mark.asyncio
async def test_unavailable_french_username_is_not_saved(monkeypatch) -> None:
    editor_screen = _phone_screen(
        ("Modifier le profil", 340, 130, 730, 180),
        ("Nom d'utilisateur", 50, 1050, 430, 1090),
    )
    field = _phone_screen(("Nom d'utilisateur", 330, 130, 690, 180),)
    rejected = _phone_screen(
        ("tiktok", 50, 370, 180, 410),
        ("Mise à jour du nom d'utilisateur impossible. Essaies-en un autre.",
         50, 520, 1000, 600),
    )
    screens = iter((editor_screen, field, rejected))

    class FakePhone:
        def __init__(self):
            self.taps = []

        async def phone_tap(self, _pad, x, y):
            self.taps.append((x, y))

        async def phone_command(self, _pad, _script):
            return ""

        async def phone_input_text(self, _pad, value):
            assert value == "tiktok"

    phone = FakePhone()
    editor = ProfilePhone(phone, "PAD")
    monkeypatch.setattr(editor, "_screen", lambda: _async_value(next(screens)))
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", _no_sleep)
    with pytest.raises(TikTokUsernameUnavailable):
        await editor._change_visual("Имя пользователя", "tiktok")
    assert phone.taps == [(920, 1070)]


@pytest.mark.asyncio
async def test_russian_profile_editor_saves_username_after_readback(monkeypatch) -> None:
    editor = _phone_screen(
        ("Изменить профиль", 300, 125, 790, 185),
        ("Имя пользователя", 50, 1060, 490, 1120),
    )
    field = _phone_screen(("Имя пользователя", 300, 125, 790, 185))
    filled = PhoneScreen(
        (ScreenLine("new_handle", 50, 365, 320, 415),),
        words=(ScreenLine("Сохранить", 790, 125, 1040, 185),),
    )
    saved = _phone_screen(
        ("Изменить профиль", 300, 125, 790, 185),
        ("tiktok.com/@new_handle", 500, 1220, 970, 1270),
    )
    screens = iter((editor, field, filled, saved))

    class FakePhone:
        def __init__(self):
            self.taps = []

        async def phone_tap(self, _pad, x, y):
            self.taps.append((x, y))

        async def phone_command(self, _pad, _script):
            return ""

        async def phone_input_text(self, _pad, value):
            assert value == "new_handle"

    vmos = FakePhone()
    profile = ProfilePhone(vmos, "PAD")
    monkeypatch.setattr(profile, "_screen", lambda: _async_value(next(screens)))
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", _no_sleep)
    monkeypatch.setattr(PhoneScreen, "red_pixels", lambda *_args: 30)
    await profile._change_visual("Имя пользователя", "new_handle")
    assert vmos.taps == [(920, 1090), (915, 155)]


@pytest.mark.asyncio
async def test_visual_editor_rejects_appended_input(monkeypatch) -> None:
    screens = iter((
        _phone_screen(("Modifier le profil", 340, 130, 730, 180),
                      ("Nom", 50, 900, 150, 940)),
        _phone_screen(("Nom", 330, 130, 690, 180),),
        _phone_screen(("Old New name", 50, 370, 350, 410),),
    ))

    class FakePhone:
        def __init__(self):
            self.taps = []

        async def phone_tap(self, _pad, x, y):
            self.taps.append((x, y))

        async def phone_command(self, _pad, _script):
            return ""

        async def phone_input_text(self, _pad, _value):
            return None

    phone = FakePhone()
    editor = ProfilePhone(phone, "PAD")
    monkeypatch.setattr(editor, "_screen", lambda: _async_value(next(screens)))
    monkeypatch.setattr("app.services.vmos_profile_phone.asyncio.sleep", _no_sleep)
    with pytest.raises(VMOSCloudError, match="не появилось"):
        await editor._change_visual("Имя", "New name")
    assert phone.taps == [(920, 920)]


async def _async_value(value):
    return value


async def _no_sleep(_seconds):
    return None
