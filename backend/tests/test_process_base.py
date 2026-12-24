"""Базовый рендер (этап 0): загрузил → нормализовалось → скачал.

Здесь, как и в `test_composer.py`, ffmpeg запускается по-настоящему: весь
смысл проверок — в том, сколько именно проходов кодирования сделал конвейер,
а на подменённом композере этого не увидеть. Автоматическая фикстура
`fake_compose` из conftest подменяет только `compose_video`, базовый маршрут
идёт мимо неё.

Нумерация проверок — из ТЗ этапа 0.
"""

import hashlib
import subprocess
from pathlib import Path

import pytest

from app.db.models import ProcessMode, VideoStatus
from app.services import ffmpeg as ff
from app.services.composer import process_base
from app.services.storage import PROCESSED_BUCKET, RAW_BUCKET, storage

pytestmark = [
    pytest.mark.real_ffmpeg,
    pytest.mark.skipif(not ff.ffmpeg_available(), reason="ffmpeg не установлен"),
]

SOURCE_SECONDS = 6


def _make_video(path: Path, size: str = "640x360", fps: int = 30) -> Path:
    """Сгенерировать исходник lavfi — то, что загрузил бы пользователь."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ff.ffmpeg_bin(),
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={SOURCE_SECONDS}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={SOURCE_SECONDS}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", "-y", str(path),
        ],
        capture_output=True,
        check=True,
        timeout=180,
    )
    return path


@pytest.fixture(autouse=True)
def clean_storage():
    """Хранилище одно на весь прогон, а схема БД пересоздаётся под каждый тест.

    Без чистки файлы от соседних тестов копились бы в тех же бакетах, и
    проверки «результат ровно один» / «временных файлов не осталось» меряли
    бы чужой мусор.
    """
    import shutil as sh

    for bucket in (RAW_BUCKET, PROCESSED_BUCKET):
        sh.rmtree(storage.path(bucket), ignore_errors=True)
    yield


@pytest.fixture(scope="module")
def wide_source(tmp_path_factory) -> Path:
    """Горизонтальный 16:9 — заведомо не проходит проверку под Reels."""
    return _make_video(tmp_path_factory.mktemp("base") / "wide.mp4")


@pytest.fixture(scope="module")
def valid_source(tmp_path_factory, wide_source) -> Path:
    """Эталон, уже соответствующий IG.

    Готового такого файла в репозитории нет, поэтому делаем его тем же
    `fix_for_instagram`, которым конвейер чинит кривые ролики: что этот
    проход выдаёт, то `validate_for_instagram` и должен принимать.
    """
    import asyncio

    target = tmp_path_factory.mktemp("base-valid") / "valid.mp4"
    asyncio.run(ff.fix_for_instagram(wide_source, target))
    return target


def probe_json(path: Path) -> dict:
    raw = subprocess.run(
        [
            ff.ffmpeg_bin("ffprobe"),
            "-v", "error",
            "-show_entries",
            "stream=codec_name,codec_type,width,height,pix_fmt",
            "-of", "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    import json

    streams = json.loads(raw)["streams"]
    video = next(s for s in streams if s["codec_type"] == "video")
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    return {"video": video, "audio": audio}


def has_faststart(path: Path) -> bool:
    """moov раньше mdat — значит ролик начинает играть без полной загрузки."""
    head = path.read_bytes()
    moov = head.find(b"moov")
    mdat = head.find(b"mdat")
    return moov != -1 and (mdat == -1 or moov < mdat)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def upload(auth_client, path: Path) -> int:
    response = await auth_client.post(
        "/videos/upload",
        files={"file": (path.name, path.read_bytes(), "video/mp4")},
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def run_base(auth_client, video_id: int) -> dict:
    """Запустить базовую обработку и дождаться, пока задача отработает."""
    from app.services import tasks

    response = await auth_client.post(f"/videos/{video_id}/process", json={"mode": "base"})
    assert response.status_code == 200, response.text
    started = response.json()

    await tasks.wait_idle(timeout=300)

    status = await auth_client.get(f"/videos/{video_id}/status")
    assert status.status_code == 200, status.text
    return {"started": started, "final": status.json()}


# --- П1: загрузка -----------------------------------------------------------


async def test_p1_upload_lands_in_raw_and_database(auth_client, wide_source):
    """П1. Файл лёг в raw-бакет, в базе строка uploaded, вернулся id."""
    response = await auth_client.post(
        "/videos/upload",
        files={"file": (wide_source.name, wide_source.read_bytes(), "video/mp4")},
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"]

    status = await auth_client.get(f"/videos/{body['id']}/status")
    assert status.json()["status"] == VideoStatus.uploaded.value

    raw_files = list((storage.path(RAW_BUCKET)).rglob("*.mp4"))
    assert any(f.stat().st_size == wide_source.stat().st_size for f in raw_files)


# --- П2: валидный файл не перекодируется ------------------------------------


async def test_p2_valid_file_is_not_reencoded(auth_client, valid_source, monkeypatch):
    """П2. Эталон проходит validate — перекода нет вообще, байты те же.

    Формулировка из правки к ТЗ: проверяем не «fix не вызван», а что нового
    прохода кодирования не случилось. Ловим и то и другое: счётчиком вызовов
    `fix_for_instagram` и сравнением хэшей входа и выхода.
    """
    calls: list[Path] = []
    original = ff.fix_for_instagram

    async def spy(source, target, timeout=600):
        calls.append(Path(source))
        return await original(source, target, timeout=timeout)

    monkeypatch.setattr(ff, "fix_for_instagram", spy)

    # Эталон и правда валиден — иначе проверка ниже ничего не значит.
    assert ff.validate_for_instagram(await ff.probe(valid_source)) == []

    video_id = await upload(auth_client, valid_source)
    result = await run_base(auth_client, video_id)

    assert result["final"]["status"] == VideoStatus.ready.value
    assert calls == [], f"fix_for_instagram звался: {calls}"

    processed = storage.path(result["final"]["processedPath"])
    assert digest(processed) == digest(valid_source), "файл перекодирован, хэш разошёлся"


# --- П3: кривой файл нормализуется ------------------------------------------


async def test_p3_wide_file_is_normalized(auth_client, wide_source):
    """П3. 16:9 → 1080x1920 h264 yuv420p aac +faststart, статус ready."""
    video_id = await upload(auth_client, wide_source)
    result = await run_base(auth_client, video_id)

    assert result["final"]["status"] == VideoStatus.ready.value

    processed = storage.path(result["final"]["processedPath"])
    info = probe_json(processed)

    assert (info["video"]["width"], info["video"]["height"]) == (1080, 1920)
    assert info["video"]["codec_name"] == "h264"
    assert info["video"]["pix_fmt"] == "yuv420p"
    assert info["audio"].get("codec_name") == "aac"
    assert has_faststart(processed), "moov не в начале файла"

    # И итог проходит ту же проверку, которой конвейер меряет готовность.
    assert ff.validate_for_instagram(await ff.probe(processed)) == []


# --- П4: статусная машина ---------------------------------------------------


async def test_p4_status_machine_reaches_ready(auth_client, wide_source):
    """П4а. uploaded → processing → ready."""
    video_id = await upload(auth_client, wide_source)

    before = await auth_client.get(f"/videos/{video_id}/status")
    assert before.json()["status"] == VideoStatus.uploaded.value

    result = await run_base(auth_client, video_id)

    assert result["started"]["status"] == VideoStatus.processing.value
    assert result["final"]["status"] == VideoStatus.ready.value
    assert result["final"]["progress"] == 100


async def test_p4_broken_file_becomes_error_not_a_crash(auth_client, tmp_path):
    """П4б. Битый вход → status=error с внятным текстом, сервер жив."""
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00\x01\x02 not a video at all")

    video_id = await upload(auth_client, broken)
    result = await run_base(auth_client, video_id)

    assert result["final"]["status"] == VideoStatus.error.value
    assert result["final"]["errorMessage"]

    # Сервер продолжает отвечать — падения обработчика не было.
    alive = await auth_client.get(f"/videos/{video_id}/status")
    assert alive.status_code == 200


async def test_p4_api_role_leaves_a_claim_the_worker_picks_up(
    auth_client, wide_source, monkeypatch
):
    """П4в. В боевом compose статусы доходят до воркера, а не теряются.

    До этой правки ручка только звала `restart` и ничего не писала в базу.
    В роли `app` фоновых задач нет, `restart` там пустышка, а подобрать
    работу может лишь `scan_pending_videos` — он ищет строки по
    `status=processing` и `progress=0`. Без записи заявки кнопка «Обработать»
    в docker-compose молча не делала ничего, и на dev-конфигурации (ROLE=all)
    это не всплывало.

    Заодно проверяется, ради чего режим лежит в строке: воркер перезапускает
    задачу по одному `video_id`, и параметр режима до него бы не доехал.
    """
    from app.core.config import settings
    from app.services import tasks
    from app.services.video_processing import scan_pending_videos

    monkeypatch.setattr(settings, "role", "api")

    video_id = await upload(auth_client, wide_source)
    response = await auth_client.post(f"/videos/{video_id}/process", json={"mode": "base"})
    assert response.status_code == 200, response.text
    await tasks.wait_idle(timeout=5)

    left = (await auth_client.get(f"/videos/{video_id}/status")).json()
    assert left["status"] == VideoStatus.processing.value
    assert left["progress"] == 0, "заявка не помечена свободной — воркер её не увидит"
    assert left["processMode"] == ProcessMode.base.value

    monkeypatch.setattr(settings, "role", "all")
    assert await scan_pending_videos() == 1, "воркер не увидел заявку"
    await tasks.wait_idle(timeout=300)

    done = (await auth_client.get(f"/videos/{video_id}/status")).json()
    assert done["status"] == VideoStatus.ready.value
    assert done["processMode"] == ProcessMode.base.value


# --- П5: скачивание ---------------------------------------------------------


async def test_p5_download_returns_playable_file(auth_client, wide_source, tmp_path):
    """П5. GET /file отдаёт готовый ролик, и он читается как видео."""
    video_id = await upload(auth_client, wide_source)
    await run_base(auth_client, video_id)

    response = await auth_client.get(f"/videos/{video_id}/file?variant=processed")

    assert response.status_code == 200, response.text
    assert response.content

    downloaded = tmp_path / "downloaded.mp4"
    downloaded.write_bytes(response.content)
    info = probe_json(downloaded)
    assert (info["video"]["width"], info["video"]["height"]) == (1080, 1920)


# --- П6: идемпотентность ----------------------------------------------------


async def test_p6_second_run_is_clean(auth_client, wide_source):
    """П6. Повторный /process не плодит записей и не ломает результат."""
    video_id = await upload(auth_client, wide_source)
    first = await run_base(auth_client, video_id)

    second = await run_base(auth_client, video_id)

    assert second["final"]["status"] == VideoStatus.ready.value
    assert second["final"]["processedPath"] == first["final"]["processedPath"]

    listing = await auth_client.get("/videos/%d/status" % video_id)
    assert listing.status_code == 200

    processed_files = list(storage.path(PROCESSED_BUCKET).rglob("*.mp4"))
    assert len(processed_files) == 1, f"результатов больше одного: {processed_files}"


# --- П7: чистка -------------------------------------------------------------


async def test_p7_no_temporary_files_are_left(auth_client, wide_source):
    """П7. После успеха остались только исходник и результат."""
    video_id = await upload(auth_client, wide_source)
    await run_base(auth_client, video_id)

    root = storage.path("")
    workdirs = [p for p in root.rglob(".work_*") if p.is_dir()]
    assert workdirs == [], f"рабочие папки не убраны: {workdirs}"

    assert list(storage.path(RAW_BUCKET).rglob("*.mp4"))
    assert list(storage.path(PROCESSED_BUCKET).rglob("*.mp4"))


async def test_p7_workdir_is_removed_after_failure(tmp_path, wide_source):
    """П7б. Рабочая папка убирается и когда обработка упала."""
    workdir = tmp_path / ".work_fail"
    missing = tmp_path / "нет-такого.mp4"

    with pytest.raises(Exception):
        await process_base(
            source_path=missing,
            target_path=tmp_path / "out.mp4",
            workdir=workdir,
        )

    assert not workdir.exists()


# --- П8: регрессия полного маршрута -----------------------------------------


async def test_p8_full_mode_still_goes_through_compose_video(auth_client, wide_source, monkeypatch):
    """П8. Полный монтаж остался на `compose_video`, база его не перехватила."""
    from app.services import video_processing

    called: list[str] = []
    composed = video_processing.compose_video

    async def watch_compose(**kwargs):
        called.append("compose")
        return await composed(**kwargs)

    async def watch_base(**kwargs):
        called.append("base")
        raise AssertionError("полный режим ушёл в базовый маршрут")

    monkeypatch.setattr(video_processing, "compose_video", watch_compose)
    monkeypatch.setattr(video_processing, "process_base", watch_base)

    video_id = await upload(auth_client, wide_source)
    response = await auth_client.post(f"/videos/{video_id}/process", json={"mode": "full"})
    assert response.status_code == 200, response.text

    from app.services import tasks

    await tasks.wait_idle(timeout=300)

    status = await auth_client.get(f"/videos/{video_id}/status")
    assert status.json()["status"] == VideoStatus.ready.value
    assert called == ["compose"]


async def test_p8_default_mode_stays_full(auth_client, wide_source):
    """П8б. Запрос без тела — прежнее поведение, полный монтаж.

    Это и защищает три существующие точки входа: они режим не передают.
    """
    video_id = await upload(auth_client, wide_source)

    response = await auth_client.post(f"/videos/{video_id}/process")

    assert response.status_code == 200, response.text
    assert response.json()["processMode"] == ProcessMode.full.value
