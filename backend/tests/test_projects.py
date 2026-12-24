"""Загрузка, проекты и фоновый монтаж (ТЗ 1.2, 1.3 /videos, /projects)."""

import asyncio
import shutil

import pytest

from app.db.base import SessionMaker
from app.db.models import StudioOutput, StudioOutputStatus, StudioProject, Video
from app.services import tasks, video_processing
from app.services.storage import storage

VIDEO_BYTES = b"\x00\x00\x00\x18ftypmp42" + b"0" * 2048


async def upload(client, filename="reel.mp4"):
    return await client.post(
        "/videos/upload",
        files={"file": (filename, VIDEO_BYTES, "video/mp4")},
    )


async def create_project(client, name="Факт дня", template_id=None, **extra):
    if template_id is None:
        template_id = (await client.get("/templates")).json()[0]["id"]
    uploaded = (await upload(client)).json()
    payload = {
        "name": name,
        "description": "Ролик про факты",
        "templateId": template_id,
        "accountId": None,
        "sourceFileName": uploaded["fileName"],
        "sourceSizeMb": uploaded["sizeMb"],
        "durationSec": 45,
        **extra,
    }
    return await client.post("/projects", json=payload)


async def test_system_templates_seeded(auth_client):
    templates = (await auth_client.get("/templates")).json()

    assert [t["name"] for t in templates] == [
        "Классический факт-ролик",
        "Топ-5",
        "История за 60 секунд",
        # Заведён 25.09.2026 под готовые нарезки: монтажа им не нужно, нужна
        # только подпись. До него массовая загрузка создавала проекты без
        # шаблона, и все 42 публикации ушли на площадку без описания.
        "Нарезка: только подпись",
        "Без шаблона",
    ]
    assert templates[0]["scenesCount"] == 4
    assert templates[0]["durationSec"] == 45


async def test_upload_stores_file(auth_client):
    response = await upload(auth_client)

    assert response.status_code == 201
    body = response.json()
    assert body["fileName"] == "reel.mp4"
    assert body["sizeMb"] > 0

    status = (await auth_client.get(f"/videos/{body['id']}/status")).json()
    assert status["status"] == "uploaded"


async def test_upload_rejects_unsupported_format(auth_client):
    response = await auth_client.post(
        "/videos/upload", files={"file": ("notes.txt", b"hello", "text/plain")}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "UNSUPPORTED_FORMAT"


async def test_create_project_builds_scenes_from_template(auth_client):
    response = await create_project(auth_client)

    assert response.status_code == 201
    project = response.json()
    assert project["status"] == "processing"
    assert len(project["scenes"]) == 4
    assert project["scenes"][0]["title"] == "Интро"
    assert project["scenes"][-1]["endSec"] == 45
    assert project["audio"]["musicTag"] == "energetic"
    assert project["hashtags"] == ["факты", "интересное", "reels"]


async def test_create_project_without_upload_is_rejected(auth_client):
    response = await auth_client.post(
        "/projects",
        json={"name": "Пустой", "sourceFileName": "нет-такого.mp4", "durationSec": 10},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "UPLOAD_NOT_FOUND"


async def test_background_processing_marks_ready(auth_client):
    project_id = (await create_project(auth_client)).json()["id"]

    await tasks.wait_idle(timeout=10)

    project = (await auth_client.get(f"/projects/{project_id}")).json()
    assert project["status"] == "ready"
    assert project["progress"] is None

    status = (await auth_client.get(f"/videos/{project_id}/status")).json()
    assert status["processedPath"]
    assert storage.exists(status["processedPath"])


async def test_processing_reports_error_when_file_lost(auth_client):
    """Удалённый исходник не запускает заведомо неудачный повтор монтажа."""
    project_id = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=10)

    async with SessionMaker() as session:
        video = await session.get(Video, int(project_id))
        source_key = video.source_path
    storage.delete(source_key)

    response = await auth_client.post(f"/projects/{project_id}/process")
    assert response.status_code == 409
    assert response.json()["code"] == "SOURCE_FILE_REMOVED"

    project = (await auth_client.get(f"/projects/{project_id}")).json()
    assert project["status"] == "ready"
    assert project["sourceAvailable"] is False


async def test_editor_patch_persists(auth_client):
    project_id = (await create_project(auth_client)).json()["id"]

    patched = await auth_client.patch(
        f"/projects/{project_id}",
        json={
            "name": "Переименованный",
            "caption": "Новая подпись",
            "hashtags": ["тест"],
            "audio": {
                "musicTag": "calm",
                "musicVolume": 0.5,
                "voiceoverEnabled": True,
                "voiceoverText": "Привет",
                "voiceId": "ru_female_1",
                "subtitlesEnabled": False,
                "subtitlesStyle": "Мелкие",
            },
            "scenes": [
                {
                    "id": "s1",
                    "title": "Одна сцена",
                    "startSec": 0,
                    "endSec": 45,
                    "type": "text_only",
                    "text": "Текст",
                    "position": "top",
                    "style": "Стиль 2",
                    "animation": "zoom",
                }
            ],
        },
    )

    assert patched.status_code == 200
    reloaded = (await auth_client.get(f"/projects/{project_id}")).json()
    assert reloaded["name"] == "Переименованный"
    assert reloaded["caption"] == "Новая подпись"
    assert reloaded["audio"]["voiceoverText"] == "Привет"
    assert len(reloaded["scenes"]) == 1
    assert reloaded["scenes"][0]["animation"] == "zoom"


async def test_duplicate_copies_file_and_settings(auth_client):
    original_id = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=10)

    copy = (await auth_client.post(f"/projects/{original_id}/duplicate")).json()

    assert copy["name"] == "Факт дня (копия)"
    assert copy["status"] == "draft"
    assert copy["id"] != original_id
    assert len(copy["scenes"]) == 4

    # Удаление копии не должно уносить файл оригинала.
    assert (await auth_client.delete(f"/projects/{copy['id']}")).status_code == 204
    status = (await auth_client.get(f"/videos/{original_id}/status")).json()
    assert storage.exists(status["processedPath"])


async def test_studio_video_can_be_deleted_from_projects(auth_client):
    video_id = int((await upload(auth_client)).json()["id"])

    async with SessionMaker() as session:
        video = await session.get(Video, video_id)
        output_key = video.source_path
        studio_project = StudioProject(user_id=video.user_id, name="Пакет", output_count=1, ready_count=1)
        session.add(studio_project)
        await session.flush()
        output = StudioOutput(project_id=studio_project.id, video_id=video.id,
                              variant_number=1, output_path=output_key,
                              status=StudioOutputStatus.ready)
        session.add(output)
        await session.commit()
        output_id = output.id
        studio_project_id = studio_project.id

    response = await auth_client.delete(f"/projects/{video_id}")
    assert response.status_code == 204
    assert (await auth_client.get(f"/projects/{video_id}")).status_code == 404
    assert not storage.exists(output_key)
    async with SessionMaker() as session:
        assert await session.get(StudioOutput, output_id) is None
        project = await session.get(StudioProject, studio_project_id)
        assert project.output_count == project.ready_count == 0


async def test_list_filters(auth_client):
    await create_project(auth_client, name="Первый")
    await create_project(auth_client, name="Второй")
    await tasks.wait_idle(timeout=10)

    everything = (await auth_client.get("/projects")).json()
    assert everything["total"] == 2

    by_search = (await auth_client.get("/projects", params={"search": "Втор"})).json()
    assert [p["name"] for p in by_search["items"]] == ["Второй"]

    ready = (await auth_client.get("/projects", params={"status": "ready"})).json()
    assert ready["total"] == 2


@pytest.mark.parametrize("path", ["/projects/999999", "/videos/999999/status"])
async def test_missing_project_returns_404(auth_client, path):
    response = await auth_client.get(path)

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


AUDIO = {
    "musicTag": "calm",
    "musicVolume": 0.2,
    "voiceoverEnabled": True,
    "voiceoverText": "Текст озвучки",
    "voiceId": "ru_female_1",
    "subtitlesEnabled": True,
    "subtitlesStyle": "Плашка снизу",
}


async def test_audio_settings_from_wizard_reach_the_montage(auth_client, monkeypatch):
    """Мастер выбирает музыку и озвучку до старта сборки — они не должны
    потеряться по дороге."""
    seen: list[dict] = []

    async def compose(*, source_path, structure, target_path, workdir, progress=None, variables=None):
        seen.append(structure.get("audio", {}))
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path, target_path)
        return target_path

    monkeypatch.setattr(video_processing, "compose_video", compose)

    # Режим задан явно: проверяется полный монтаж, а по умолчанию ролик
    # идёт базовым маршрутом и до `compose_video` не доходит.
    response = await create_project(auth_client, audio=AUDIO, processMode="full")
    await tasks.wait_idle(timeout=10)

    assert response.json()["audio"]["voiceoverText"] == "Текст озвучки"
    assert seen[0]["musicTag"] == "calm"
    assert seen[0]["voiceoverEnabled"] is True


async def test_reprocess_uses_fresh_settings(auth_client, monkeypatch):
    """Перезапуск монтажа снимает текущий прогон.

    Без этого идемпотентность съедала бы осознанный повтор, и пользователь
    получал бы ролик, собранный по настройкам до правок.
    """
    seen: list[str] = []

    async def slow_compose(*, source_path, structure, target_path, workdir, progress=None, variables=None):
        seen.append(structure.get("audio", {}).get("voiceoverText", ""))
        await asyncio.sleep(0.4)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path, target_path)
        return target_path

    monkeypatch.setattr(video_processing, "compose_video", slow_compose)

    project_id = (await create_project(auth_client, processMode="full")).json()["id"]
    await auth_client.patch(
        f"/projects/{project_id}",
        json={"audio": {**AUDIO, "voiceoverText": "Новая озвучка"}},
    )
    await auth_client.post(f"/projects/{project_id}/process")
    await tasks.wait_idle(timeout=10)

    assert seen[-1] == "Новая озвучка"
    assert (await auth_client.get(f"/projects/{project_id}")).json()["status"] == "ready"


async def test_video_url_appears_only_when_montage_is_done(auth_client):
    project_id = (await create_project(auth_client)).json()["id"]

    assert (await auth_client.get(f"/projects/{project_id}")).json()["videoUrl"] is None

    await tasks.wait_idle(timeout=10)
    project = (await auth_client.get(f"/projects/{project_id}")).json()
    assert project["videoUrl"] == f"/api/videos/{project_id}/file"

    file_response = await auth_client.get(f"/videos/{project_id}/file")
    assert file_response.status_code == 200
    assert file_response.headers["content-type"] == "video/mp4"


async def test_file_of_another_user_is_hidden(auth_client, client):
    project_id = (await create_project(auth_client)).json()["id"]
    await tasks.wait_idle(timeout=10)
    await client.post("/auth/logout")
    await client.post(
        "/auth/register",
        json={"name": "Чужой", "email": "other@example.com", "password": "secret123"},
    )

    assert (await client.get(f"/videos/{project_id}/file")).status_code == 404


# ── Подпись из шаблона доезжает до публикации ───────────────────────────────


async def test_bulk_project_with_a_template_gets_a_caption(auth_client):
    """Проект, созданный с шаблоном, получает подпись и хештеги.

    25.09.2026: массовая загрузка создавала проекты вовсе без шаблона —
    `templateId: null` был зашит в форму, — и подпись публикации собиралась из
    пустоты. Так ушли все 42 публикации. У роликов того же аккаунта,
    выложенных вручную с подписью и хештегами, просмотров было от 26 до 3424 —
    у наших ноль.
    """
    шаблоны = (await auth_client.get("/templates")).json()
    нарезки = next(t for t in шаблоны if t["name"].startswith("Нарезка"))

    assert нарезки["captionTemplate"] == "{{project_name}}", (
        "шаблон нарезок обязан давать подпись — ради неё он и заведён"
    )

    ответ = await create_project(
        auth_client,
        name="УМГ 3 сезон 1 серия 3 часть",
        template_id=нарезки["id"],
        processMode="base",
    )
    assert ответ.status_code == 201, ответ.text
    assert ответ.json()["caption"] == "{{project_name}}", (
        "подпись шаблона должна лечь в проект как есть: переменные "
        "подставляются позже, когда известен аккаунт"
    )


async def test_template_out_exposes_caption_and_tags(auth_client):
    """Карточка шаблона отдаёт подпись и хештеги.

    Без них интерфейс не может показать, что уйдёт в описание, — а при
    массовой загрузке шаблон выбирают ровно ради этого.
    """
    шаблоны = (await auth_client.get("/templates")).json()

    assert шаблоны, "системные шаблоны должны быть засеяны"
    for t in шаблоны:
        assert "captionTemplate" in t and "hashtags" in t
        assert isinstance(t["hashtags"], list)
