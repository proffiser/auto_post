"""Загрузка без монтажа: дефолтный маршрут, очередь и раздельные файлы.

Три правки от 10.09.2026, у каждой своя причина в проде:

* дефолт обработки — базовый маршрут: пачка загрузок уходила в полный монтаж,
  занимала единственный слот и валилась по таймауту нарезки (07.09, видео
  10-18 на боевом сервере);
* видимая очередь: ждущий слота ролик стоял на нуле процентов и выглядел
  зависшим — отсюда «софт застывает»;
* свой путь результата у каждого проекта: два проекта на общем исходнике
  писали в один файл, и 206-секундный монтаж заменило 85-секундным.
"""

import asyncio

import pytest

from app.db.base import SessionMaker
from app.db.models import ProcessMode, Video, VideoStatus
from app.services import tasks, video_processing
from app.services.storage import processed_key, safe_filename, storage
from tests.test_projects import create_project, upload


# ── Дефолтный маршрут ───────────────────────────────────────────────────────


async def test_default_mode_is_publish_only(auth_client):
    """Мастер ничего не выбрал — ролик идёт базовым маршрутом, не в монтаж."""
    project = (await create_project(auth_client)).json()
    await tasks.wait_idle(timeout=10)

    assert project["processMode"] == ProcessMode.base.value
    статус = (await auth_client.get(f"/videos/{project['id']}/status")).json()
    assert статус["processMode"] == ProcessMode.base.value


async def test_montage_still_available_on_request(auth_client):
    """Монтаж никуда не делся — он включается явно."""
    project = (await create_project(auth_client, processMode="full")).json()
    await tasks.wait_idle(timeout=10)

    assert project["processMode"] == ProcessMode.full.value


async def test_default_mode_does_not_touch_existing_projects(auth_client):
    """Смена дефолта не переписывает выбор, сделанный раньше.

    Проект, созданный с полным монтажом, обязан пересобираться полным же:
    иначе повторный запуск тихо выдал бы другой ролик.
    """
    project_id = (await create_project(auth_client, processMode="full")).json()["id"]
    await tasks.wait_idle(timeout=10)

    # Перезапуск монтажа режима не передаёт — он берётся из строки.
    await auth_client.post(f"/projects/{project_id}/process")
    await tasks.wait_idle(timeout=10)

    статус = (await auth_client.get(f"/videos/{project_id}/status")).json()
    assert статус["processMode"] == ProcessMode.full.value


# ── Очередь ─────────────────────────────────────────────────────────────────


async def test_queue_position_is_shown_while_waiting(auth_client, monkeypatch):
    """Ролик, ждущий слот, показывает место в очереди, а не ноль процентов."""
    отпустить = asyncio.Event()

    async def медленно(*, source_path, target_path, workdir, progress=None, structure=None, assets=None):
        await отпустить.wait()
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(source_path.read_bytes())
        return target_path

    monkeypatch.setattr(video_processing, "process_base", медленно)

    первый = (await create_project(auth_client, name="Первый")).json()["id"]
    второй = (await create_project(auth_client, name="Второй")).json()["id"]
    # Даём задачам дойти до семафора: первая его займёт, вторая встанет.
    await asyncio.sleep(0.3)

    ждёт = (await auth_client.get(f"/projects/{второй}")).json()
    работает = (await auth_client.get(f"/projects/{первый}")).json()

    assert ждёт["queuePosition"] == 1, "второй ролик должен стоять в очереди"
    assert работает["queuePosition"] is None, "занявший слот уже не в очереди"
    assert работает["progress"] >= video_processing.РАБОТА

    отпустить.set()
    await tasks.wait_idle(timeout=10)

    после = (await auth_client.get(f"/projects/{второй}")).json()
    assert после["queuePosition"] is None
    assert после["status"] == "ready"


async def test_queue_position_is_none_for_finished_projects(auth_client):
    """Готовый проект в очереди не стоит."""
    project_id = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=10)

    project = (await auth_client.get(f"/projects/{project_id}")).json()
    assert project["status"] == "ready"
    assert project["queuePosition"] is None


async def test_queue_is_counted_across_the_whole_worker(auth_client, monkeypatch):
    """Очередь общая: место считается по всем ждущим, а не по своим.

    Слот один на воркер, и проект ждёт всех, кто встал раньше. Показать место
    внутри своих проектов значило бы пообещать срок, которого не будет.
    """
    отпустить = asyncio.Event()

    async def медленно(*, source_path, target_path, workdir, progress=None, structure=None, assets=None):
        await отпустить.wait()
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(source_path.read_bytes())
        return target_path

    monkeypatch.setattr(video_processing, "process_base", медленно)

    await create_project(auth_client, name="Занял слот")
    второй = (await create_project(auth_client, name="Второй")).json()["id"]
    третий = (await create_project(auth_client, name="Третий")).json()["id"]
    await asyncio.sleep(0.3)

    assert (await auth_client.get(f"/projects/{второй}")).json()["queuePosition"] == 1
    assert (await auth_client.get(f"/projects/{третий}")).json()["queuePosition"] == 2

    отпустить.set()
    await tasks.wait_idle(timeout=10)


# ── Раздельные файлы ────────────────────────────────────────────────────────


async def test_unicode_mp4_upload_keeps_extension_through_processing(auth_client):
    filename = "Жизнь лунатика с друзьями.mp4"
    assert safe_filename(filename).endswith(".mp4")

    uploaded = (await upload(auth_client, filename)).json()
    project_id = (await create_project(auth_client, name="Кириллица",
                                       sourceFileName=uploaded["fileName"])).json()["id"]
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        video = await session.get(Video, int(project_id))
        assert video.status is VideoStatus.ready
        assert video.source_path.endswith(".mp4")
        assert video.processed_path.endswith(".mp4")
        assert storage.exists(video.processed_path)


def test_processed_key_separates_projects_on_a_shared_source():
    """Общий исходник — разные пути результата."""
    исходник = "raw-videos/u1/abc_reel.mp4"

    assert processed_key(исходник, 15) != processed_key(исходник, 19)
    # Повторный монтаж того же проекта обязан дать прежний путь, иначе в
    # бакете копился бы мусор от каждой пересборки.
    assert processed_key(исходник, 15) == processed_key(исходник, 15)


def test_processed_key_stays_in_its_bucket():
    """Бакет подменяется, а не приписывается: результат не должен уехать в raw."""
    ключ = processed_key("raw-videos/u1/abc_raw-videos.mp4", 7)

    assert ключ.startswith("processed-videos/")
    assert "raw-videos/u1" not in ключ


async def test_copy_keeps_its_own_result_file(auth_client, monkeypatch):
    """Копия проекта монтируется в свой файл, не поверх оригинала.

    Копия делит исходник с оригиналом, когда физически скопировать его не
    вышло, — и раньше делила с ним же путь результата.
    """
    оригинал = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=10)

    копия = (await auth_client.post(f"/projects/{оригинал}/duplicate")).json()["id"]
    # Ставим копии тот же исходник: так выглядит копия файла, которого на
    # диске уже нет (см. `duplicate_project`).
    async with SessionMaker() as session:
        сырой = (await session.get(Video, int(оригинал))).source_path
        строка = await session.get(Video, int(копия))
        строка.source_path = сырой
        await session.commit()

    await auth_client.post(f"/projects/{копия}/process")
    await tasks.wait_idle(timeout=10)

    a = (await auth_client.get(f"/videos/{оригинал}/status")).json()
    b = (await auth_client.get(f"/videos/{копия}/status")).json()

    assert a["processedPath"] != b["processedPath"], "результаты не должны совпадать"
    assert storage.exists(a["processedPath"])
    assert storage.exists(b["processedPath"])


async def test_deleting_a_copy_keeps_the_shared_source(auth_client):
    """Удаление копии не уносит файл, на который ссылается оригинал."""
    оригинал = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=10)
    копия = (await auth_client.post(f"/projects/{оригинал}/duplicate")).json()["id"]

    async with SessionMaker() as session:
        сырой = (await session.get(Video, int(оригинал))).source_path
        строка = await session.get(Video, int(копия))
        строка.source_path = сырой
        await session.commit()

    assert (await auth_client.delete(f"/projects/{копия}")).status_code == 204

    async with SessionMaker() as session:
        остался = await session.get(Video, int(оригинал))
        assert storage.exists(остался.source_path), "исходник оригинала унесло вместе с копией"
