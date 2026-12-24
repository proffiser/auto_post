"""Графические оверлеи базового маршрута (этап 2): логотип, водяной знак, баннер.

Проверки по сути визуальные, поэтому кадр разбирается по пикселям — тем же
способом, что в `test_text_overlays.py`, только в цвете: логотип здесь красный,
баннер синий, фон тёмно-серый, и «лого в правом верхнем углу» становится
утверждением, которое гоняется в CI.

Отдельно проверяется то, ради чего цвет и понадобился: альфа-канал. Что
прозрачный фон PNG остался прозрачным, по яркости не увидеть — нужно сравнить
цвет вокруг логотипа с цветом кадра там, где логотипа нет.

Нумерация проверок — из ТЗ этапа 2.
"""

import subprocess
from pathlib import Path

import numpy as np
import pytest

from app.services import ffmpeg as ff
from app.services import image_overlays as iov
from app.services import text_overlays as tov
from app.services.composer import NOISE_FILTER, ComposeError, process_base
from app.services.ffmpeg import IG_HEIGHT, IG_WIDTH
from app.services.image_overlays import Asset, MissingAsset
from app.services.storage import OVERLAY_BUCKET, storage
from app.services.text_overlays import MARGIN_BOTTOM, MARGIN_TOP, MARGIN_X

pytestmark = [
    pytest.mark.real_ffmpeg,
    pytest.mark.skipif(not ff.ffmpeg_available(), reason="ffmpeg не установлен"),
]

DURATION = 8
# Фон роликов — тёмно-серый 0x2E3440, то есть RGB (46, 52, 64).
BACKGROUND = (46, 52, 64)
LOGO_RADIUS = 150
LOGO_SIZE = 400
BANNER_SIZE = (900, 200)


# --- исходники --------------------------------------------------------------


def _make_source(path: Path, size: str = f"{IG_WIDTH}x{IG_HEIGHT}") -> Path:
    """Ролик уже в формате Reels: тёмная заливка со звуком."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"color=c=0x2E3440:size={size}:rate=30:duration={DURATION}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={DURATION}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-y", str(path),
        ],
        capture_output=True, check=True, timeout=180,
    )
    return path


def _make_logo(path: Path) -> Path:
    """Логотип на прозрачном фоне: красный круг, вокруг него alpha=0.

    Круг, а не квадрат, специально: у квадрата на весь холст прозрачных
    пикселей нет вовсе, и проверять на нём сохранность альфы было бы нечего.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    half = LOGO_SIZE // 2
    subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"color=c=black:s={LOGO_SIZE}x{LOGO_SIZE},format=rgba",
            "-vf",
            f"geq=r='255':g='40':b='40':"
            f"a='if(lt((X-{half})*(X-{half})+(Y-{half})*(Y-{half}),"
            f"{LOGO_RADIUS}*{LOGO_RADIUS}),255,0)'",
            "-frames:v", "1", "-y", str(path),
        ],
        capture_output=True, check=True, timeout=120,
    )
    return path


def _make_banner(path: Path) -> Path:
    """Непрозрачный баннер: синяя плашка с белой надписью, jpeg."""
    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = BANNER_SIZE
    font = tov.find_font()
    draw = (
        f",drawtext=fontfile='{ff.escape_path(font)}':text='SALE':fontcolor=white:"
        f"fontsize=96:x=(w-text_w)/2:y=(h-text_h)/2"
        if font
        else ""
    )
    subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"color=c=0x2266EE:s={width}x{height}",
            "-vf", f"format=rgb24{draw}",
            "-frames:v", "1", "-q:v", "2", "-y", str(path),
        ],
        capture_output=True, check=True, timeout=120,
    )
    return path


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> Path:
    return _make_source(tmp_path_factory.mktemp("iov") / "source.mp4")


@pytest.fixture(scope="module")
def wide_source(tmp_path_factory) -> Path:
    """Горизонтальный 16:9 — картинке должна предшествовать нормализация."""
    return _make_source(tmp_path_factory.mktemp("iov-wide") / "wide.mp4", size="640x360")


@pytest.fixture(scope="module")
def silent_source(tmp_path_factory) -> Path:
    """Ролик без звуковой дорожки — на нём проверяется `-map 0:a?`."""
    path = tmp_path_factory.mktemp("iov-silent") / "silent.mp4"
    subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i",
            f"color=c=0x2E3440:size={IG_WIDTH}x{IG_HEIGHT}:rate=30:duration={DURATION}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-an", "-y", str(path),
        ],
        capture_output=True, check=True, timeout=180,
    )
    return path


@pytest.fixture(scope="module")
def logo(tmp_path_factory) -> Path:
    return _make_logo(tmp_path_factory.mktemp("iov-logo") / "logo.png")


@pytest.fixture(scope="module")
def banner(tmp_path_factory) -> Path:
    return _make_banner(tmp_path_factory.mktemp("iov-banner") / "banner.jpg")


@pytest.fixture
def assets(logo, banner) -> dict[str, Asset]:
    """Разобранные ассеты — то, что задача монтажа приносит из базы."""
    return {
        "logo": Asset(path=logo, width=LOGO_SIZE, height=LOGO_SIZE),
        "banner": Asset(path=banner, width=BANNER_SIZE[0], height=BANNER_SIZE[1]),
    }


# --- разбор кадра -----------------------------------------------------------


def rgb(video: Path, at: float) -> np.ndarray:
    """Кадр в момент `at` как матрица 1920×1080×3."""
    raw = subprocess.run(
        [
            ff.ffmpeg_bin(), "-ss", f"{at}", "-i", str(video),
            "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
        ],
        capture_output=True, check=True, timeout=120,
    ).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(IG_HEIGHT, IG_WIDTH, 3)


def red(frame: np.ndarray) -> np.ndarray:
    """Маска логотипа: красное поверх серого фона."""
    return (frame[:, :, 0] > 150) & (frame[:, :, 1] < 120)


def blue(frame: np.ndarray) -> np.ndarray:
    """Маска баннера: синее поверх серого фона."""
    return (frame[:, :, 2] > 150) & (frame[:, :, 0] < 120)


def bbox(mask: np.ndarray) -> tuple[int, int, int, int]:
    """Границы маски: (верх, низ, лево, право), включительно."""
    rows = np.where(mask.any(axis=1))[0]
    cols = np.where(mask.any(axis=0))[0]
    assert rows.size and cols.size, "маска пустая — картинки в кадре нет"
    return int(rows[0]), int(rows[-1]), int(cols[0]), int(cols[-1])


def cell(mask: np.ndarray, row: int, col: int) -> np.ndarray:
    """Одна из девяти клеток кадра — по ним проверяются зоны."""
    h, w = IG_HEIGHT // 3, IG_WIDTH // 3
    return mask[row * h : (row + 1) * h, col * w : (col + 1) * w]


def near_background(pixel: np.ndarray, tolerance: int = 14) -> bool:
    """Пиксель — это фон ролика, а не подложка картинки.

    С допуском: кадр прошёл через yuv420p и h264, и точного 0x2E3440 после
    этого не бывает.
    """
    return all(abs(int(pixel[i]) - BACKGROUND[i]) <= tolerance for i in range(3))


async def render(
    source: Path, structure: dict, assets: dict, tmp_path: Path, name: str = "out"
) -> Path:
    target = tmp_path / f"{name}.mp4"
    await process_base(
        source_path=source,
        target_path=target,
        workdir=tmp_path / f"work_{name}",
        structure=structure,
        assets=assets,
    )
    return target


def image(asset_id: str = "logo", zone: str = "top-right", **extra) -> dict:
    return {
        "type": "image", "assetId": asset_id, "zone": zone,
        "startSec": 0, "endSec": DURATION,
        **extra,
    }


def png_bytes(logo: Path) -> bytes:
    return logo.read_bytes()


async def wait_status(client, project_id: str, expected: str, timeout: float = 90) -> dict:
    """Дождаться нужного статуса проекта, опрашивая ручку.

    Не `tasks.wait_idle`: провалившаяся задача уходит на повторы с паузами
    30с/2м/10м (`tasks.RETRY_DELAYS`), и ожидание её завершения растянуло бы
    тест на минуты ради результата, который известен уже после первой попытки.
    """
    import asyncio
    import time

    body: dict = {}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = (await client.get(f"/videos/{project_id}/status")).json()
        if body["status"] == expected:
            return body
        await asyncio.sleep(0.2)
    raise AssertionError(f"статус остался {body.get('status')}, ждали {expected}")


# --- П1: загрузка ассета ----------------------------------------------------


async def test_p1_upload_lands_in_bucket_and_database(auth_client, logo):
    """П1. PNG уехал в overlay-assets, в базе появилась запись, вернулся id."""
    response = await auth_client.post(
        "/overlay-assets", files={"file": ("logo.png", png_bytes(logo), "image/png")}
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"], "asset_id не вернулся"
    # Размер исходника прочитан — на нём держится предупреждение об апскейле.
    assert (body["width"], body["height"]) == (LOGO_SIZE, LOGO_SIZE)
    assert body["fileName"] == "logo.png"
    assert body["projectId"] is None, "без project_id ассет должен быть общим"

    stored = list(storage.path(OVERLAY_BUCKET).rglob("*.png"))
    assert stored, "файл не попал в бакет overlay-assets"
    assert any(f.read_bytes() == logo.read_bytes() for f in stored)

    listed = await auth_client.get("/overlay-assets")
    assert [a["id"] for a in listed.json()] == [body["id"]]


async def test_p1_asset_binds_to_project(auth_client, logo):
    """П1б. С `project_id` ассет привязан к проекту, без него — общий."""
    upload = await auth_client.post(
        "/videos/upload", files={"file": ("v.mp4", b"\x00" * 32, "video/mp4")}
    )
    project_id = upload.json()["id"]

    bound = await auth_client.post(
        "/overlay-assets",
        files={"file": ("logo.png", png_bytes(logo), "image/png")},
        data={"projectId": project_id},
    )
    assert bound.status_code == 201, bound.text
    assert bound.json()["projectId"] == project_id

    common = await auth_client.post(
        "/overlay-assets", files={"file": ("mark.png", png_bytes(logo), "image/png")}
    )
    assert common.json()["projectId"] is None

    # Проект видит и свой ассет, и общий — логотип не надо грузить заново.
    for_project = await auth_client.get(f"/overlay-assets?projectId={project_id}")
    assert {a["id"] for a in for_project.json()} == {
        bound.json()["id"], common.json()["id"]
    }


async def test_p1_foreign_project_is_not_found(auth_client, client, logo):
    """П1в. Чужой проект в `project_id` — 404, а не тихая привязка."""
    upload = await auth_client.post(
        "/videos/upload", files={"file": ("v.mp4", b"\x00" * 32, "video/mp4")}
    )
    project_id = upload.json()["id"]

    await client.post("/auth/logout")
    await client.post(
        "/auth/register",
        json={"name": "Другой", "email": "other@example.com", "password": "secret123"},
    )

    response = await client.post(
        "/overlay-assets",
        files={"file": ("logo.png", png_bytes(logo), "image/png")},
        data={"projectId": project_id},
    )
    assert response.status_code == 404, response.text


async def test_p1_asset_reaches_the_frame_through_the_task(auth_client, source, logo):
    """П1г. Сквозной путь: загрузил ассет → сослался в проекте → лого в кадре.

    Здесь проверяется единственное звено, которого не видят остальные тесты:
    `video_processing._collect_assets` — разбор `asset_id` в путь по базе.
    Всё остальное ниже гоняется на уже разобранных ассетах.
    """
    upload = await auth_client.post(
        "/videos/upload", files={"file": ("clip.mp4", source.read_bytes(), "video/mp4")}
    )
    assert upload.status_code == 201, upload.text
    project_id = upload.json()["id"]

    asset = await auth_client.post(
        "/overlay-assets",
        files={"file": ("logo.png", png_bytes(logo), "image/png")},
        data={"projectId": project_id},
    )
    asset_id = asset.json()["id"]

    patched = await auth_client.patch(
        f"/projects/{project_id}",
        json={
            "overlays": [
                {"type": "image", "assetId": asset_id, "zone": "top-right",
                 "sizePct": 20, "startSec": 0, "endSec": DURATION}
            ]
        },
    )
    assert patched.status_code == 200, patched.text

    started = await auth_client.post(f"/videos/{project_id}/process", json={"mode": "base"})
    assert started.status_code == 200, started.text
    final = await wait_status(auth_client, project_id, "ready")

    processed = storage.path(final["processedPath"])
    mask = red(rgb(processed, 4))
    assert cell(mask, 0, 2).any(), "логотипа нет в кадре — asset_id не доехал до рендера"


async def test_p1_foreign_asset_does_not_reach_the_frame(auth_client, client, source, logo):
    """П1д. Чужой `asset_id` в структуре — монтаж встаёт, а не рисует чужое лого."""
    stranger = await client.post(
        "/auth/register",
        json={"name": "Чужой", "email": "stranger@example.com", "password": "secret123"},
    )
    assert stranger.status_code == 201
    foreign = await client.post(
        "/overlay-assets", files={"file": ("logo.png", png_bytes(logo), "image/png")}
    )
    foreign_id = foreign.json()["id"]

    await client.post("/auth/logout")
    await client.post(
        "/auth/register",
        json={"name": "Хозяин", "email": "owner@example.com", "password": "secret123"},
    )
    upload = await client.post(
        "/videos/upload", files={"file": ("clip.mp4", source.read_bytes(), "video/mp4")}
    )
    project_id = upload.json()["id"]

    await client.patch(
        f"/projects/{project_id}",
        json={
            "overlays": [
                {"type": "image", "assetId": foreign_id, "zone": "center",
                 "startSec": 0, "endSec": DURATION}
            ]
        },
    )
    await client.post(f"/videos/{project_id}/process", json={"mode": "base"})
    final = await wait_status(client, project_id, "error")

    assert foreign_id in final["errorMessage"]


# --- П2: PNG с прозрачностью ------------------------------------------------


async def test_p2_alpha_is_preserved(source, assets, tmp_path):
    """П2. Вокруг логотипа — видео, а не чёрная подложка.

    Логотип круглый, холст квадратный: если бы альфа терялась, углы холста
    залились бы цветом фона PNG (чёрным) и отличались бы от кадра.
    """
    structure = {"overlays": [image(zone="top-right", sizePct=20)]}
    frame = rgb(await render(source, structure, assets, tmp_path), 4)

    top, bottom, left, right = bbox(red(frame))
    assert bottom > top and right > left

    # Холст лого — квадрат со стороной, равной диаметру круга; его углы лежат
    # ровно на радиус наружу от границ круга.
    radius = (right - left) // 2
    corners = [
        frame[max(top - radius + 4, 0), max(left - radius + 4, 0)],
        frame[max(top - radius + 4, 0), min(right + radius - 4, IG_WIDTH - 1)],
        frame[min(bottom + radius - 4, IG_HEIGHT - 1), max(left - radius + 4, 0)],
    ]
    for pixel in corners:
        assert near_background(pixel), (
            f"в углу холста логотипа {pixel} вместо фона {BACKGROUND} — "
            f"альфа потерялась, под лого встала подложка"
        )

    # Сам логотип при этом на месте и красный.
    center = frame[(top + bottom) // 2, (left + right) // 2]
    assert center[0] > 150 and center[1] < 120, f"центр логотипа {center} — не красный"


# --- П3: JPG-баннер ---------------------------------------------------------


async def test_p3_opaque_jpeg_banner_sits_at_the_bottom(source, assets, tmp_path):
    """П3. Непрозрачный баннер лёг снизу сплошной плашкой."""
    structure = {
        "overlays": [image("banner", zone="bottom-center", sizePct=70)]
    }
    frame = rgb(await render(source, structure, assets, tmp_path), 4)

    mask = blue(frame)
    top, bottom, left, right = bbox(mask)

    width = right - left + 1
    assert abs(width - round(IG_WIDTH * 0.70)) <= 4, f"ширина баннера {width}"
    # Плашка непрозрачная: внутри неё фона не видно вовсе — кроме букв.
    inside = mask[top + 4 : bottom - 4, left + 4 : right - 4]
    assert inside.mean() > 0.75, "баннер просвечивает — jpeg должен быть непрозрачным"
    assert bottom <= IG_HEIGHT - MARGIN_BOTTOM, "баннер ушёл под интерфейс площадки"


async def test_custom_banner_rect_matches_preview_percentages(source, assets, tmp_path):
    """Ручные X/Y/ширина/высота должны попасть в те же доли кадра после рендера."""
    structure = {"overlays": [image("banner", xPct=25, yPct=35, widthPct=40,
                                     heightPct=12, startSec=0, endSec=DURATION)]}
    frame = rgb(await render(source, structure, assets, tmp_path, "custom-rect"), 4)
    top, bottom, left, right = bbox(blue(frame))
    assert abs(left - IG_WIDTH * 0.25) <= 4
    assert abs(top - IG_HEIGHT * 0.35) <= 4
    assert abs((right - left + 1) - IG_WIDTH * 0.40) <= 5
    assert abs((bottom - top + 1) - IG_HEIGHT * 0.12) <= 5


# --- П4: девять зон ---------------------------------------------------------


async def test_p4_every_zone_gets_its_own_cell(source, assets, tmp_path):
    """П4. Девять картинок — девять клеток кадра, каждая занята."""
    structure = {
        "overlays": [image(zone=zone, sizePct=12) for zone in tov.ZONES]
    }
    mask = red(rgb(await render(source, structure, assets, tmp_path), 4))

    empty = [
        zone
        for zone, (row, col) in zip(tov.ZONES, [(r, c) for r in range(3) for c in range(3)])
        if not cell(mask, row, col).any()
    ]
    assert empty == [], f"зоны без картинки: {empty}"


async def test_p4_safe_margins_are_respected(source, assets, tmp_path):
    """П4б. Ни одна картинка не прилипает к краю и не уходит под интерфейс."""
    structure = {
        "overlays": [image(zone=zone, sizePct=12) for zone in tov.ZONES]
    }
    mask = red(rgb(await render(source, structure, assets, tmp_path), 4))

    assert not mask[:, :MARGIN_X].any(), "картинка залезла в левое поле"
    assert not mask[:, IG_WIDTH - MARGIN_X :].any(), "картинка залезла в правое поле"
    assert not mask[:MARGIN_TOP].any(), "картинка выше верхнего поля"
    assert not mask[IG_HEIGHT - MARGIN_BOTTOM :].any(), "картинка под интерфейсом площадки"


async def test_p4_nothing_is_cropped_at_the_edges(source, assets, tmp_path):
    """П4в. Угловая картинка видна целиком: круг остался кругом.

    Обрезка краем кадра сплющила бы маску по одной из осей — сравниваем
    ширину и высоту.
    """
    structure = {"overlays": [image(zone="bottom-right", sizePct=15)]}
    mask = red(rgb(await render(source, structure, assets, tmp_path), 4))

    top, bottom, left, right = bbox(mask)
    assert abs((right - left) - (bottom - top)) <= 4, "круг обрезан краем кадра"


# --- П5: размер в процентах -------------------------------------------------


@pytest.mark.parametrize("size_pct", [10, 20, 40])
async def test_p5_size_pct_scales_from_frame_width(source, assets, tmp_path, size_pct):
    """П5. Ширина картинки — заданный процент ширины кадра, пропорции целы."""
    structure = {"overlays": [image(zone="center", sizePct=size_pct)]}
    mask = red(rgb(await render(source, structure, assets, tmp_path, f"s{size_pct}"), 4))

    top, bottom, left, right = bbox(mask)
    width = right - left + 1
    height = bottom - top + 1

    # Круг занимает 3/4 стороны холста (радиус 150 из 200), холст — size_pct
    # ширины кадра.
    expected = IG_WIDTH * size_pct / 100 * (2 * LOGO_RADIUS / LOGO_SIZE)
    assert abs(width - expected) <= max(6, expected * 0.05), (
        f"ширина {width} при size_pct={size_pct}, ожидалось ≈{expected:.0f}"
    )
    assert abs(width - height) <= max(4, width * 0.04), (
        f"картинку сплющило: {width}×{height}"
    )


async def test_p5_growth_is_monotonic(source, assets, tmp_path):
    """П5б. 10 → 20 → 40 процентов: площадь растёт, а не прыгает."""
    areas = []
    for size_pct in (10, 20, 40):
        structure = {"overlays": [image(zone="center", sizePct=size_pct)]}
        video = await render(source, structure, assets, tmp_path, f"grow{size_pct}")
        areas.append(int(red(rgb(video, 4)).sum()))

    assert areas[0] < areas[1] < areas[2], f"размер не растёт: {areas}"


# --- П6: прозрачность -------------------------------------------------------


async def test_p6_opacity_changes_visibly(source, assets, tmp_path):
    """П6. 1.0 → 0.5 → 0.2: логотип всё ближе к фону, но не исчезает."""
    reds = []
    for opacity in (1.0, 0.5, 0.2):
        structure = {
            "overlays": [image(zone="center", sizePct=30, opacity=opacity)]
        }
        video = await render(source, structure, assets, tmp_path, f"op{opacity}")
        frame = rgb(video, 4)
        reds.append(float(frame[IG_HEIGHT // 2, IG_WIDTH // 2, 0]))

    assert reds[0] > reds[1] > reds[2], f"прозрачность не действует: {reds}"
    assert reds[2] > BACKGROUND[0], "на 0.2 логотип пропал совсем"


async def test_p6_opacity_keeps_transparent_areas_transparent(source, assets, tmp_path):
    """П6б. Полупрозрачный водяной знак не обзаводится подложкой.

    `colorchannelmixer` умножает существующую альфу, а не заменяет её —
    прозрачный фон логотипа обязан остаться прозрачным и на 50%.
    """
    structure = {"overlays": [image(zone="center", sizePct=30, opacity=0.5)]}
    frame = rgb(await render(source, structure, assets, tmp_path), 4)

    top, bottom, left, right = bbox((frame[:, :, 0] > 100) & (frame[:, :, 1] < 120))
    radius = (right - left) // 2
    corner = frame[max(top - radius + 6, 0), max(left - radius + 6, 0)]
    assert near_background(corner), f"угол холста {corner} — появилась подложка"


# --- П7: тайминг ------------------------------------------------------------


async def test_p7_image_shows_only_inside_its_window(source, assets, tmp_path):
    """П7. start=2, end=5: на 1-й секунде пусто, на 3-й баннер, на 6-й пусто."""
    structure = {
        "overlays": [image("banner", zone="bottom-center", startSec=2, endSec=5)]
    }
    video = await render(source, structure, assets, tmp_path)

    assert not blue(rgb(video, 1)).any(), "баннер появился раньше времени"
    assert blue(rgb(video, 3)).sum() > 1000, "баннера нет внутри окна показа"
    assert not blue(rgb(video, 6)).any(), "баннер остался после окна"


# --- П8: баннер во всю ширину -----------------------------------------------


async def test_p8_full_width_banner_spans_the_frame(source, assets, tmp_path):
    """П8. `full_width` растягивает баннер от края до края, низ — по полю."""
    structure = {
        "overlays": [image("banner", zone="bottom-center", fullWidth=True)]
    }
    frame = rgb(await render(source, structure, assets, tmp_path), 4)

    top, bottom, left, right = bbox(blue(frame))
    assert left <= 1 and right >= IG_WIDTH - 2, (
        f"баннер занял {left}..{right} вместо всей ширины"
    )
    # Прижат к низу с тем же безопасным полем, что и надписи.
    assert abs(bottom - (IG_HEIGHT - MARGIN_BOTTOM)) <= 4, (
        f"низ баннера на {bottom}, ожидалось {IG_HEIGHT - MARGIN_BOTTOM}"
    )


async def test_p8_full_width_ignores_the_column_of_the_zone(assets, tmp_path):
    """П8б. При `full_width` колонка зоны не действует — растягивать некуда."""
    for zone in ("bottom-left", "bottom-center", "bottom-right"):
        overlays = iov.from_structure(
            {"overlays": [image("banner", zone=zone, fullWidth=True)]}
        )
        _, parts, _ = iov.build_graph(
            iov.plan(overlays, assets, duration=DURATION),
            base_label="0:v", first_input=1, duration=DURATION,
        )
        assert "overlay=x=0:" in parts[1], f"зона {zone} сместила баннер по горизонтали"


# --- П9: качество и один проход --------------------------------------------


async def test_p9_valid_file_gets_exactly_one_pass_without_noise(
    source, assets, tmp_path, monkeypatch
):
    """П9. Один прогон ffmpeg, без микрошума и без лишней нормализации."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    structure = {"overlays": [image(zone="bottom-right", sizePct=18)]}
    video = await render(source, structure, assets, tmp_path)

    assert len(commands) == 1, f"проходов кодирования {len(commands)}, а не один"
    joined = " ".join(commands[0])
    assert NOISE_FILTER not in joined, "в базовый маршрут просочился микрошум"
    assert "noise=" not in joined
    assert "scale=1080:1920" not in joined, "валидный файл незачем нормализовать заново"
    assert "overlay=" in joined, "картинка не дошла до фильтра"

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"
    assert ff.validate_for_instagram(info) == []

    streams = subprocess.run(
        [
            ff.ffmpeg_bin("ffprobe"), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", str(video),
        ],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout.strip()
    assert streams == "yuv420p"

    head = video.read_bytes()
    assert head.find(b"moov") < head.find(b"mdat"), "moov не в начале файла"


async def test_p9_invalid_file_normalizes_in_the_same_pass(
    wide_source, assets, tmp_path, monkeypatch
):
    """П9б. Кривой вход — по-прежнему один проход: нормализация и картинка вместе."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    structure = {"overlays": [image(zone="center", sizePct=25)]}
    video = await render(wide_source, structure, assets, tmp_path, "wide")

    assert len(commands) == 1
    joined = " ".join(commands[0])
    assert f"scale={IG_WIDTH}:{IG_HEIGHT}" in joined, "нормализация не попала в проход"
    assert "overlay=" in joined
    assert NOISE_FILTER not in joined

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)


# --- П10: совмещение с текстом ---------------------------------------------


async def test_p10_text_and_image_share_one_pass(source, assets, tmp_path, monkeypatch):
    """П10. Плашка и логотип в одном списке: оба в кадре, проход один."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    structure = {
        "overlays": [
            image(zone="top-right", sizePct=18),
            {
                "type": "corner", "text": "Проверка Ёё", "zone": "bottom-left",
                "startSec": 0, "endSec": DURATION,
                "stylePreset": "Плашка тёмная", "fontSize": 48,
            },
        ]
    }
    video = await render(source, structure, assets, tmp_path)
    frame = rgb(video, 4)

    assert len(commands) == 1, f"проходов {len(commands)}, а не один"
    joined = " ".join(commands[0])
    assert "overlay=" in joined and "drawtext=" in joined

    # Логотип — в своей четверти, надпись — в своей, и они не наложились.
    logo_mask = red(frame)
    assert cell(logo_mask, 0, 2).any(), "логотипа нет в правом верхнем углу"
    white = (frame[:, :, 0] > 180) & (frame[:, :, 1] > 180) & (frame[:, :, 2] > 180)
    assert cell(white, 2, 0).any(), "надписи нет в левом нижнем углу"
    assert not (logo_mask & white).any(), "картинка и текст наложились друг на друга"


async def test_p10_text_is_drawn_over_the_image(source, assets, tmp_path):
    """П10б. Текст поверх картинки, а не под ней.

    Надпись кладётся в ту же зону, что и баннер: если бы порядок слоёв был
    обратным, белых пикселей внутри плашки не осталось бы.
    """
    structure = {
        "overlays": [
            image("banner", zone="bottom-center", sizePct=90),
            {
                "type": "corner", "text": "ПОВЕРХ", "zone": "bottom-center",
                "startSec": 0, "endSec": DURATION, "stylePreset": "Минимал белый",
            },
        ]
    }
    frame = rgb(await render(source, structure, assets, tmp_path), 4)

    top, bottom, left, right = bbox(blue(frame))
    inside = frame[top:bottom, left:right]
    white = (inside[:, :, 0] > 180) & (inside[:, :, 1] > 180) & (inside[:, :, 2] > 180)
    assert white.sum() > 300, "надпись ушла под баннер"


# --- П11: регрессия ---------------------------------------------------------


async def test_p11_base_without_overlays_is_untouched(source, tmp_path, monkeypatch):
    """П11. Этап 0 цел: валидный файл без оверлеев не перекодируется."""
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    target = await render(source, {}, {}, tmp_path, "untouched")

    assert commands == [], "появился перекод там, где его не было"
    assert target.read_bytes() == source.read_bytes()


async def test_p11_text_only_route_is_unchanged(source, tmp_path, monkeypatch):
    """П11б. Этап 1 цел: без картинок надпись по-прежнему один проход.

    Заодно закрепляется, что переезд с `-vf` на `-filter_complex` не привёл
    к появлению второго прохода и не потерял звук.
    """
    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    structure = {
        "overlays": [
            {"type": "corner", "text": "Только текст", "zone": "center",
             "startSec": 0, "endSec": DURATION}
        ]
    }
    video = await render(source, structure, {}, tmp_path, "textonly")

    assert len(commands) == 1
    joined = " ".join(commands[0])
    assert "drawtext=" in joined and "overlay=" not in joined
    assert NOISE_FILTER not in joined

    info = await ff.probe(video)
    assert info.audio_codec == "aac", "звук потерялся при переходе на filter_complex"
    assert ff.validate_for_instagram(info) == []


async def test_p11_full_route_still_carries_its_noise(source, tmp_path, monkeypatch):
    """П11в. Полный монтаж не тронут и по-прежнему кладёт микрошум."""
    from app.services.composer import compose_video

    commands: list[list[str]] = []
    original = ff.run

    async def spy(cmd, timeout=300, what="ffmpeg"):
        commands.append(cmd)
        return await original(cmd, timeout=timeout, what=what)

    monkeypatch.setattr(ff, "run", spy)

    target = tmp_path / "full.mp4"
    await compose_video(
        source_path=source, structure={}, target_path=target,
        workdir=tmp_path / "work_full", variables={},
    )

    joined = " ".join(" ".join(cmd) for cmd in commands)
    assert NOISE_FILTER in joined, "полный маршрут потерял микрошум"
    assert "overlay=x=" not in joined, "картинки просочились в полный монтаж"

    info = await ff.probe(target)
    assert ff.validate_for_instagram(info) == []


async def test_p11_video_upload_still_works(auth_client):
    """П11г. Загрузка видео пережила переезд на общий ограничитель размера."""
    response = await auth_client.post(
        "/videos/upload", files={"file": ("clip.mp4", b"\x01" * 4096, "video/mp4")}
    )
    assert response.status_code == 201, response.text
    assert response.json()["sizeMb"] == round(4096 / (1024 * 1024), 3)

    rejected = await auth_client.post(
        "/videos/upload", files={"file": ("notes.txt", b"hello", "text/plain")}
    )
    assert rejected.status_code == 422
    assert rejected.json()["code"] == "UNSUPPORTED_FORMAT"


# --- П12: граничные случаи --------------------------------------------------


async def test_p12_broken_file_is_rejected_with_a_message(auth_client):
    """П12а. Не-картинка с расширением .png — внятная ошибка, не падение."""
    response = await auth_client.post(
        "/overlay-assets",
        files={"file": ("fake.png", b"\x00\x01\x02 not an image at all", "image/png")},
    )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "UNSUPPORTED_FORMAT"
    assert "картинк" in response.json()["detail"].lower()
    # Отвергнутый файл не должен остаться лежать в бакете.
    assert not list(storage.path(OVERLAY_BUCKET).rglob("fake*"))


async def test_p12_unsupported_extension_is_rejected(auth_client, logo):
    """П12б. GIF и прочее мимо белого списка — отказ до записи на диск."""
    response = await auth_client.post(
        "/overlay-assets", files={"file": ("logo.gif", png_bytes(logo), "image/gif")}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "UNSUPPORTED_FORMAT"


async def test_p12_oversized_file_is_rejected(auth_client, monkeypatch):
    """П12в. Файл сверх лимита обрывается на записи, а не после неё."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "max_asset_mb", 1)
    response = await auth_client.post(
        "/overlay-assets",
        files={"file": ("big.png", b"\x89PNG" + b"\x00" * (2 * 1024 * 1024), "image/png")},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "FILE_TOO_LARGE"
    assert not list(storage.path(OVERLAY_BUCKET).rglob("*big*"))


async def test_p12_missing_asset_stops_with_a_message(source, tmp_path):
    """П12г. `asset_id` в никуда — понятная ошибка монтажа, а не падение."""
    structure = {"overlays": [image("нет-такого", zone="center")]}

    # На своём уровне разбор говорит `MissingAsset`…
    with pytest.raises(MissingAsset):
        iov.plan(iov.from_structure(structure), {}, duration=DURATION)

    # …а наружу монтаж отдаёт свою ошибку, ту же, что видит карточка проекта.
    with pytest.raises(ComposeError) as excinfo:
        await render(source, structure, {}, tmp_path, "missing")

    assert "нет-такого" in str(excinfo.value)


async def test_p12_asset_pointing_at_a_deleted_file_stops(source, tmp_path, logo):
    """П12д. Запись есть, файла нет — та же внятная остановка."""
    ghost = {"logo": Asset(path=tmp_path / "ушёл.png", width=100, height=100)}
    structure = {"overlays": [image(zone="center")]}

    with pytest.raises(ComposeError):
        await render(source, structure, ghost, tmp_path, "ghost")


async def test_p12_oversized_percent_is_clipped_by_the_frame(source, assets, tmp_path):
    """П12е. `size_pct=200` не роняет проход — картинка обрезается кадром."""
    structure = {"overlays": [image(zone="center", sizePct=200)]}
    video = await render(source, structure, assets, tmp_path, "huge")

    frame = rgb(video, 4)
    mask = red(frame)
    # Круг вдвое шире кадра: в центре сплошная заливка, края кадра он занял.
    assert mask[IG_HEIGHT // 2, 0] and mask[IG_HEIGHT // 2, IG_WIDTH - 1]
    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT), "кадр не поехал"


async def test_p12_opacity_out_of_range_is_clamped():
    """П12ж. Прозрачность вне 0..1 клампится, а не роняет разбор."""
    overlays = iov.from_structure(
        {
            "overlays": [
                image(zone="center", opacity=1.7),
                image(zone="center", opacity=-0.4),
                image(zone="center", opacity="ерунда"),
            ]
        }
    )
    assert [o.opacity for o in overlays] == [1.0, 0.0, iov.DEFAULT_OPACITY]


async def test_p12_window_beyond_the_clip_is_clamped(source, assets, tmp_path):
    """П12з. `end_sec` за концом ролика обрезается по длине."""
    structure = {"overlays": [image("banner", zone="bottom-center", startSec=6, endSec=999)]}

    video = await render(source, structure, assets, tmp_path, "beyond")
    assert blue(rgb(video, 7)).any(), "баннер должен быть виден до конца ролика"

    resolved = iov.plan(iov.from_structure(structure), assets, duration=DURATION)
    assert resolved[0][0].end == DURATION


async def test_p12_window_entirely_past_the_clip_is_dropped(assets):
    """П12и. Картинка, целиком выпавшая за ролик, просто не рисуется."""
    overlays = iov.from_structure(
        {"overlays": [image(zone="center", startSec=50, endSec=60)]}
    )
    assert iov.plan(overlays, assets, duration=DURATION) == []


async def test_p12_garbage_entries_do_not_break_parsing(assets):
    """П12к. Мусор в списке, пустой `asset_id` и битые числа переживаются."""
    overlays = iov.from_structure(
        {
            "overlays": [
                "не словарь",
                {"type": "image"},
                {"type": "image", "assetId": "   "},
                image(zone="нет-такой-зоны", sizePct="много"),
            ]
        }
    )

    assert len(overlays) == 1
    assert overlays[0].zone == iov.DEFAULT_ZONE
    assert overlays[0].size_pct == iov.DEFAULT_SIZE_PCT


async def test_p12_source_without_audio_still_renders(silent_source, assets, tmp_path):
    """П12л. У ролика нет звука — проход не падает на отображении дорожки.

    С `-filter_complex` ffmpeg перестаёт выбирать потоки сам, и жёсткое
    `-map 0:a` на немом файле оборвало бы монтаж. Отсюда `?` в отображении.
    """
    structure = {"overlays": [image(zone="center", sizePct=20)]}
    video = await render(silent_source, structure, assets, tmp_path, "silent")

    info = await ff.probe(video)
    assert (info.width, info.height) == (IG_WIDTH, IG_HEIGHT)
    assert not info.has_audio, "звук взялся из ниоткуда"
    assert red(rgb(video, 4)).any(), "картинки нет в кадре"


# --- разбор структуры и предупреждения --------------------------------------


async def test_structure_accepts_both_spellings():
    """camelCase от фронтенда и snake_case из ТЗ читаются одинаково."""
    camel = iov.from_structure(
        {"overlays": [{"type": "image", "assetId": "a", "sizePct": 30, "startSec": 1,
                       "endSec": 4, "fullWidth": True, "fadeIn": True}]}
    )[0]
    snake = iov.from_structure(
        {"overlays": [{"type": "image", "asset_id": "a", "size_pct": 30, "start_sec": 1,
                       "end_sec": 4, "full_width": True, "fade_in": True}]}
    )[0]

    assert camel == snake


async def test_text_and_image_parsers_do_not_overlap():
    """Один список, два разбора: каждый берёт своё и не трогает чужое."""
    structure = {
        "overlays": [
            image(zone="center"),
            {"type": "corner", "text": "Надпись", "zone": "top-left",
             "startSec": 0, "endSec": 3},
        ]
    }

    assert [o.asset_id for o in iov.from_structure(structure)] == ["logo"]
    assert [o.text for o in tov.from_structure(structure)] == ["Надпись"]


async def test_upscale_beyond_the_threshold_is_logged(assets, caplog, logo):
    """Апскейл больше чем вдвое попадает в лог предупреждением.

    Не запрет: что класть, решает пользователь, но замыленный логотип должен
    объясняться строкой в журнале, а не догадками.
    """
    from loguru import logger

    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m), level="WARNING")
    try:
        small = {"logo": Asset(path=logo, width=100, height=100)}
        # 20% от 1080 — это 216px из исходных 100px, то есть ×2.16.
        iov.plan(iov.from_structure({"overlays": [image(sizePct=20)]}), small, DURATION)
    finally:
        logger.remove(sink)

    assert any("замылится" in m for m in messages), messages


async def test_upscale_within_the_threshold_is_quiet(assets):
    """А умеренный масштаб журнал не засоряет."""
    from loguru import logger

    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m), level="WARNING")
    try:
        iov.plan(iov.from_structure({"overlays": [image(sizePct=20)]}), assets, DURATION)
    finally:
        logger.remove(sink)

    assert messages == []
