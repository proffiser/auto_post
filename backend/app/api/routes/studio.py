"""Первый этап Студии: черновики проектов и переиспользуемая медиатека."""

import asyncio
import uuid
import secrets
import shutil
import tempfile
import zipfile
from pathlib import Path

from fastapi import APIRouter, File, Form, Header, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from sqlalchemy import delete, func, select, update

from app.api.deps import CurrentUser, SessionDep
from app.core.config import settings
from app.core.errors import Conflict, Invalid, NotFound
from app.db.models import (
    Account, MediaAsset, SceneDetectionResult, StudioAssetStatus, StudioAssetType, StudioMediaJob,
    ImportJob, ImportSourceType, ImportStatus, IntegrationUploadReceipt, utcnow,
    StudioOutput, StudioOutputStatus,
    StudioProject, StudioProjectAsset, StudioProjectStatus, Video, VideoRecipe, Post, PostStatus,
    CreativeSource, CreativeVariant, CreativeCandidate, CreativeDNA, PostMetricSnapshot,
)
from app.schemas.common import Paginated
from app.schemas.studio import (
    MediaAssetOut, MediaAssetPatch, StudioOutputOut, StudioProjectCreate,
    StudioProjectOut, StudioProjectPatch, VideoRecipeInput, VideoRecipeOut, GenerateRequest, OutputSelection,
    VoiceoverRequest, StudioMediaJobOut, SmartCutRequest, SmartCutSelection, StudioOutputCaptionPatch,
    CreativeRequest, CreativePatch, CreativeSelection, CreativeFactoryRequest, CreativeVariantIds, CreativeScenePatch,
)
from app.services import ffmpeg as ff
from app.services.storage import TooLarge, new_key, save_limited, storage
from app.services.tasks import enqueue
from app.services.studio_import import analysis_options, create_thumbnail, enqueue_auto_analysis, media_details
from app.services.studio_import_http import ImportDownloadError
from app.services.studio_publishing import output_structure, publication_rules
from app.services.studio_output_deletion import delete_studio_output

router = APIRouter(prefix="/studio", tags=["studio"])

VIDEO_SUFFIXES = {".mp4", ".mov", ".avi", ".webm"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
AUDIO_SUFFIXES = {".mp3", ".wav"}
ASSET_BUCKET = "studio/assets"


def _uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except (ValueError, AttributeError):
        raise NotFound() from None


async def _project(session: SessionDep, user: CurrentUser, raw: str) -> StudioProject:
    project = await session.get(StudioProject, _uuid(raw))
    if project is None or project.user_id != user.id:
        raise NotFound("Проект Студии не найден")
    return project


async def _asset(session: SessionDep, user: CurrentUser, raw: str) -> MediaAsset:
    asset = await session.get(MediaAsset, _uuid(raw))
    if asset is None or asset.user_id != user.id:
        raise NotFound("Файл медиатеки не найден")
    if (asset.metadata_json or {}).get('quarantine'):
        raise Invalid('Видео ещё не допущено к монтажу','VIDEO_GATE_REQUIRED')
    return asset


async def _recipe(session: SessionDep, user: CurrentUser, raw: str) -> VideoRecipe:
    recipe = await session.get(VideoRecipe, _uuid(raw))
    if recipe is None or recipe.user_id != user.id:
        raise NotFound("Шаблон Студии не найден")
    return recipe


async def _output(session: SessionDep, user: CurrentUser, output_id: int) -> StudioOutput:
    row = await session.get(StudioOutput, output_id)
    if row is None:
        raise NotFound("Результат не найден")
    await _project(session, user, str(row.project_id))
    return row


async def _media_job(session: SessionDep, user: CurrentUser, raw: str) -> StudioMediaJob:
    row = await session.get(StudioMediaJob, _uuid(raw))
    if row is None or row.user_id != user.id:
        raise NotFound("Задача Студии не найдена")
    return row


async def _asset_ids(session: SessionDep, project_id: uuid.UUID) -> list[str]:
    rows = await session.scalars(
        select(StudioProjectAsset.asset_id)
        .where(StudioProjectAsset.project_id == project_id)
        .order_by(StudioProjectAsset.position)
    )
    return [str(item) for item in rows]


async def _validated_assets(session: SessionDep, user: CurrentUser, raw_ids: list[str]) -> list[uuid.UUID]:
    ids = [_uuid(raw) for raw in raw_ids]
    if len(set(ids)) != len(ids):
        raise Invalid("Один файл нельзя выбрать дважды", "DUPLICATE_ASSET")
    if ids:
        owned = set(await session.scalars(
            select(MediaAsset.id).where(MediaAsset.user_id == user.id, MediaAsset.id.in_(ids))
        ))
        if owned != set(ids):
            raise NotFound("Один из файлов медиатеки не найден")
        assets=list(await session.scalars(select(MediaAsset).where(MediaAsset.id.in_(ids))))
        if any((a.metadata_json or {}).get('quarantine') for a in assets):
            raise Invalid('Видео ещё не допущено к монтажу','VIDEO_GATE_REQUIRED')
    return ids


async def _replace_assets(session: SessionDep, project_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
    await session.execute(delete(StudioProjectAsset).where(StudioProjectAsset.project_id == project_id))
    session.add_all([
        StudioProjectAsset(project_id=project_id, asset_id=asset_id, position=i)
        for i, asset_id in enumerate(ids)
    ])


@router.get("/projects", response_model=Paginated[StudioProjectOut])
async def list_projects(
    user: CurrentUser, session: SessionDep,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    status_filter: str = Query("all", alias="status"),
    search: str = Query("", max_length=200),
) -> Paginated[StudioProjectOut]:
    if status_filter not in {"all", "draft", "ready"}:
        raise Invalid("Неизвестный фильтр проектов")
    where = [StudioProject.user_id == user.id]
    if status_filter != "all":
        where.append(StudioProject.status == status_filter)
    if search.strip():
        where.append(StudioProject.name.ilike(f"%{search.strip()}%"))
    total = await session.scalar(select(func.count()).select_from(StudioProject).where(*where)) or 0
    projects = list(await session.scalars(
        select(StudioProject).where(*where)
        .order_by(StudioProject.updated_at.desc(), StudioProject.created_at.desc())
        .offset((page - 1) * per_page).limit(per_page)
    ))
    links: dict[uuid.UUID, list[str]] = {p.id: [] for p in projects}
    if links:
        for project_id, asset_id in await session.execute(
            select(StudioProjectAsset.project_id, StudioProjectAsset.asset_id)
            .where(StudioProjectAsset.project_id.in_(links))
            .order_by(StudioProjectAsset.position)
        ):
            links[project_id].append(str(asset_id))
    return Paginated(
        items=[StudioProjectOut.of(p, links[p.id]) for p in projects],
        total=total, page=page, per_page=per_page,
    )


@router.post("/projects", response_model=StudioProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: StudioProjectCreate, user: CurrentUser, session: SessionDep,
) -> StudioProjectOut:
    if payload.workflow is not None:
        from app.services.studio_workflow import save
        project=await save(session,user.id,payload.workflow)
        return StudioProjectOut.of(project,await _asset_ids(session,project.id))
    name = payload.name.strip()
    if not name:
        raise Invalid("Укажите название проекта")
    publication_rules(payload.settings_json)
    ids = await _validated_assets(session, user, payload.asset_ids)
    recipe = await _recipe(session, user, payload.recipe_id) if payload.recipe_id else None
    project = StudioProject(
        user_id=user.id, name=name, description=payload.description.strip(),
        creation_mode=payload.creation_mode, settings_json=payload.settings_json,
        recipe_id=recipe.id if recipe else None,
        status=StudioProjectStatus.configured if payload.settings_json.get("blocks") else StudioProjectStatus.draft,
    )
    session.add(project)
    await session.flush()
    await _replace_assets(session, project.id, ids)
    await session.commit()
    return StudioProjectOut.of(project, [str(i) for i in ids])


@router.get("/projects/{project_id}", response_model=StudioProjectOut)
async def get_project(project_id: str, user: CurrentUser, session: SessionDep) -> StudioProjectOut:
    project = await _project(session, user, project_id)
    return StudioProjectOut.of(project, await _asset_ids(session, project.id))


@router.patch("/projects/{project_id}", response_model=StudioProjectOut)
async def patch_project(
    project_id: str, payload: StudioProjectPatch,
    user: CurrentUser, session: SessionDep,
) -> StudioProjectOut:
    project = await _project(session, user, project_id)
    if payload.name is not None:
        project.name = payload.name.strip()
        if not project.name:
            raise Invalid("Укажите название проекта")
    if payload.description is not None:
        project.description = payload.description.strip()
    if payload.creation_mode is not None:
        project.creation_mode = payload.creation_mode
    if payload.recipe_id is not None:
        next_recipe = (await _recipe(session, user, payload.recipe_id)).id if payload.recipe_id else None
        if next_recipe != project.recipe_id:
            project.recipe_id = next_recipe
            await session.execute(update(StudioOutput).where(StudioOutput.project_id == project.id,
                StudioOutput.kind == "preview").values(approved=False))
    if payload.settings_json is not None:
        next_rules = publication_rules(payload.settings_json)
        previous_rules = publication_rules(project.settings_json)
        publishing_changed = next_rules != previous_rules
        settings_changed = (
            {k: v for k, v in payload.settings_json.items() if k not in {"queue_paused", "publishing"}}
            != {k: v for k, v in (project.settings_json or {}).items() if k not in {"queue_paused", "publishing"}}
        )
        if settings_changed:
            await session.execute(update(StudioOutput).where(StudioOutput.project_id == project.id,
                StudioOutput.kind == "preview").values(approved=False))
        project.settings_json = payload.settings_json
        if publishing_changed:
            ready_outputs = await session.scalars(select(StudioOutput).where(
                StudioOutput.project_id == project.id, StudioOutput.video_id.is_not(None)))
            for output in ready_outputs:
                video = await session.get(Video, output.video_id)
                if video is not None:
                    updated = output_structure(payload.settings_json, output.id)
                    if (video.structure_json or {}).get("caption", "") != previous_rules["caption"]:
                        updated.pop("caption")  # Preserve a caption edited for this particular output.
                    video.structure_json = {
                        **(video.structure_json or {}),
                        **updated,
                    }
        if settings_changed:
            project.status = StudioProjectStatus.configured if payload.settings_json.get("blocks") else StudioProjectStatus.draft
    ids = None
    if payload.asset_ids is not None:
        ids = await _validated_assets(session, user, payload.asset_ids)
        if {str(value) for value in ids} != set(await _asset_ids(session, project.id)):
            await session.execute(update(StudioOutput).where(
                StudioOutput.project_id == project.id,
                StudioOutput.kind == "preview",
            ).values(approved=False))
        await _replace_assets(session, project.id, ids)
    from app.db.models import utcnow
    project.updated_at = utcnow()
    await session.commit()
    return StudioProjectOut.of(
        project, [str(i) for i in ids] if ids is not None else await _asset_ids(session, project.id)
    )


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: str, user: CurrentUser, session: SessionDep) -> Response:
    project = await _project(session, user, project_id)
    if await session.scalar(select(StudioOutput.id).where(StudioOutput.project_id == project.id).limit(1)):
        raise Conflict("Сначала удалите результаты проекта", "PROJECT_HAS_OUTPUTS")
    await session.execute(delete(StudioProjectAsset).where(StudioProjectAsset.project_id == project.id))
    await session.delete(project)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/projects/{project_id}/outputs", response_model=list[StudioOutputOut])
async def list_outputs(project_id: str, user: CurrentUser, session: SessionDep) -> list[StudioOutputOut]:
    project = await _project(session, user, project_id)
    outputs = await session.scalars(
        select(StudioOutput).where(StudioOutput.project_id == project.id)
        .order_by(StudioOutput.variant_number)
    )
    rows = list(outputs)
    video_ids = [row.video_id for row in rows if row.video_id is not None]
    videos = {video.id: video for video in await session.scalars(select(Video).where(
        Video.id.in_(video_ids), Video.user_id == user.id))} if video_ids else {}
    return [StudioOutputOut.of(row, caption=(videos[row.video_id].structure_json or {}).get("caption", "")
                               if row.video_id in videos else None) for row in rows]


@router.get("/projects/{project_id}/validate")
async def validate_studio_project(project_id: str, user: CurrentUser, session: SessionDep) -> dict:
    from app.services.studio_render import validation_report
    return await validation_report(session, await _project(session, user, project_id))


@router.post("/projects/{project_id}/auto-structure")
async def auto_structure(project_id: str, user: CurrentUser, session: SessionDep) -> dict:
    project = await _project(session, user, project_id)
    rows = list(await session.scalars(select(MediaAsset).join(StudioProjectAsset,
        StudioProjectAsset.asset_id == MediaAsset.id).where(
        StudioProjectAsset.project_id == project.id, MediaAsset.type == StudioAssetType.video)))
    if not rows:
        raise Invalid("Сначала добавьте видеоисходники", "NO_SOURCE")
    candidates = []
    for asset in rows:
        detected = await session.get(SceneDetectionResult, asset.id)
        if detected is None or (asset.metadata_json or {}).get("sceneDetectionStatus") == "processing":
            raise Invalid("Дождитесь поиска сцен у всех видеоисходников", "SCENES_NOT_READY")
        for scene in detected.scenes_json:
            if scene.get("duration", 0) >= 2.35:
                candidates.append((asset, scene))
    if not candidates:
        raise Invalid("Не найдено сцен достаточной длины для автонарезки", "SCENES_TOO_SHORT")
    candidates.sort(key=lambda item: item[1]["duration"], reverse=True)
    names = ("Hook", "Main", "Main 2", "CTA")
    blocks = []
    total = 0.0
    for index, (asset, scene) in enumerate(candidates[:4]):
        length = min(float(scene["duration"]) - 0.35, 4 if index == 0 else 7 if index < 3 else 4)
        length = max(2, length)
        blocks.append({"type": "video", "name": names[index], "durationMin": round(length, 1),
                       "durationMax": round(length, 1), "sourceIds": [str(asset.id)],
                       "sceneDetection": True, "randomFragment": True, "transition": "cut"})
        total += length
        if total >= 15:
            break
    return {"blocks": blocks, "duration": round(total, 1)}


@router.get("/projects/{project_id}/smart-cut", response_model=StudioMediaJobOut | None)
async def latest_smart_cut(project_id: str, user: CurrentUser, session: SessionDep) -> StudioMediaJobOut | None:
    project = await _project(session, user, project_id)
    job = await session.scalar(select(StudioMediaJob).where(
        StudioMediaJob.project_id == project.id, StudioMediaJob.user_id == user.id,
        StudioMediaJob.kind == "smart_cut").order_by(StudioMediaJob.created_at.desc()).limit(1))
    return StudioMediaJobOut.of(job) if job else None


@router.post("/projects/{project_id}/smart-cut", response_model=StudioMediaJobOut, status_code=202)
async def start_smart_cut(project_id: str, payload: SmartCutRequest,
                          user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    project = await _project(session, user, project_id)
    required_seconds = publication_rules(project.settings_json)["minDurationSec"]
    if payload.min_seconds < required_seconds:
        raise Invalid(f"Для этого проекта эпизоды должны быть от {required_seconds:g} секунд", "VIDEO_TOO_SHORT_FOR_CAMPAIGN")
    if payload.max_seconds < payload.min_seconds:
        raise Invalid("Максимальная длительность меньше минимальной", "INVALID_DURATION")
    asset = await _asset(session, user, payload.asset_id)
    if asset.type != StudioAssetType.video or asset.status != StudioAssetStatus.ready:
        raise Invalid("Выберите готовый видеоисходник", "INVALID_SOURCE")
    if required_seconds and (asset.duration_ms or 0) / 1000 < required_seconds:
        raise Invalid("Исходник короче обязательной длительности клипа", "SOURCE_TOO_SHORT")
    if not await session.get(StudioProjectAsset, (project.id, asset.id)):
        raise Invalid("Исходник не добавлен в проект", "SOURCE_NOT_IN_PROJECT")
    running = await session.scalar(select(StudioMediaJob).where(
        StudioMediaJob.project_id == project.id, StudioMediaJob.asset_id == asset.id,
        StudioMediaJob.kind == "smart_cut", StudioMediaJob.status.in_(["queued", "processing"])
    ).order_by(StudioMediaJob.created_at.desc()).limit(1))
    if running:
        return StudioMediaJobOut.of(running)
    job = StudioMediaJob(user_id=user.id, project_id=project.id, asset_id=asset.id,
                         kind="smart_cut", status="queued", payload_json=payload.model_dump(by_alias=True), result_json={})
    session.add(job)
    await session.commit()
    await enqueue("studio_media", job_id=str(job.id))
    return StudioMediaJobOut.of(job)


@router.post("/projects/{project_id}/smart-cut/render", response_model=list[StudioOutputOut])
async def render_smart_cuts(project_id: str, payload: SmartCutSelection,
                            user: CurrentUser, session: SessionDep) -> list[StudioOutputOut]:
    project = await _project(session, user, project_id)
    job = await _media_job(session, user, payload.job_id)
    if job.project_id != project.id or job.kind != "smart_cut" or job.status != "ready":
        raise Invalid("Сначала дождитесь предложений нарезки", "SMART_CUT_NOT_READY")
    result = job.result_json or {}
    candidates = {item["index"]: item for item in result.get("clips", [])}
    if len({item.index for item in payload.clips}) != len(payload.clips):
        raise Invalid("Один эпизод выбран несколько раз", "DUPLICATE_CLIP")
    asset = await _asset(session, user, result.get("assetId", ""))
    if not await session.get(StudioProjectAsset, (project.id, asset.id)):
        raise Invalid("Исходник больше не входит в проект", "SOURCE_NOT_IN_PROJECT")
    prepared = []
    for item in payload.clips:
        candidate = candidates.get(item.index)
        if not candidate or abs(item.start - candidate["start"]) > 3.01 or abs(item.end - candidate["end"]) > 3.01:
            raise Invalid("Границы эпизода изменены слишком сильно; запустите анализ заново", "INVALID_CLIP")
        required_seconds = max(10, publication_rules(project.settings_json)["minDurationSec"])
        if not required_seconds <= item.end - item.start <= 90 or item.end > (asset.duration_ms or 0) / 1000 + 0.05:
            raise Invalid(f"Длительность эпизода должна быть от {required_seconds:g} до 90 секунд", "INVALID_DURATION")
        if candidate.get("contextWords"):
            captions = [{"start": round(word["start"] - item.start, 3),
                         "end": round(word["end"] - item.start, 3), "text": word["text"]}
                        for word in candidate["contextWords"]
                        if word["start"] >= item.start and word["end"] <= item.end and word["text"]]
        else:
            shift = candidate["start"] - item.start
            captions = [{"start": max(0, round(segment["start"] + shift, 3)),
                         "end": min(round(item.end - item.start, 3), round(segment["end"] + shift, 3)),
                         "text": segment["text"]} for segment in candidate["sentences"]]
        prepared.append({"assetId": str(asset.id), "candidateIndex": item.index, "start": round(item.start, 3),
                         "end": round(item.end, 3), "text": candidate["text"],
                         "subtitleSegments": [segment for segment in captions if segment["end"] > segment["start"]],
                         "subtitles": payload.subtitles, "fitMode": payload.fit_mode,
                         "analysisJobId": str(job.id)})
    await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
    await session.refresh(project)
    existing = list(await session.scalars(select(StudioOutput).where(StudioOutput.project_id == project.id)))
    used = {(data.get("analysisJobId"), data.get("candidateIndex"))
            for row in existing if (data := (row.metadata_json or {}).get("smartCut"))}
    if any((clip["analysisJobId"], clip["candidateIndex"]) in used for clip in prepared):
        raise Conflict("Один из выбранных эпизодов уже создан. Повторите его через результаты проекта", "CLIP_ALREADY_CREATED")
    last = await session.scalar(select(func.max(StudioOutput.variant_number)).where(StudioOutput.project_id == project.id)) or 0
    rows = [StudioOutput(project_id=project.id, variant_number=last + index + 1,
                         kind="source" if (project.settings_json or {}).get('workflowVersion') else "final",
                         generation_seed=secrets.randbits(63), metadata_json={"smartCut": clip})
            for index, clip in enumerate(prepared)]
    session.add_all(rows)
    project.output_count += len(rows)
    project.status = StudioProjectStatus.processing
    await session.commit()
    for row in rows:
        await enqueue("studio_generation", output_id=row.id)
    return [StudioOutputOut.of(row) for row in rows]


@router.get("/projects/{project_id}/creative", response_model=StudioMediaJobOut | None)
async def latest_creative(project_id: str, user: CurrentUser, session: SessionDep) -> StudioMediaJobOut | None:
    project = await _project(session, user, project_id)
    job = await session.scalar(select(StudioMediaJob).where(
        StudioMediaJob.project_id == project.id, StudioMediaJob.user_id == user.id,
        StudioMediaJob.kind == "creative_analysis").order_by(StudioMediaJob.created_at.desc()).limit(1))
    return StudioMediaJobOut.of(job) if job else None


async def _check_creative_banner(session: SessionDep, project: StudioProject, plans: list[dict]) -> None:
    from app.services.creative_banners import validate_plan_banner
    for plan in plans:
        if "bannerOverlay" in plan:
            asset=await validate_plan_banner(session,project.user_id,plan)
            if asset and not await session.get(StudioProjectAsset,(project.id,asset.id)):
                raise Invalid("Баннер больше не входит в проект", "BANNER_NOT_CONFIGURED")
    plans=[plan for plan in plans if "bannerOverlay" not in plan]
    if not any(plan.get("bannerMode") != "NO_BANNER" for plan in plans):
        return
    from app.services.studio_render import _settings

    recipe = await session.get(VideoRecipe, project.recipe_id) if project.recipe_id else None
    configured = _settings(project, recipe).get("overlays") or []
    image_ids = {str(item.asset_id) for item in await session.scalars(select(StudioProjectAsset).where(
        StudioProjectAsset.project_id == project.id))}
    if not any(item.get("type") == "image" and item.get("assetId") in image_ids for item in configured):
        raise Invalid("Сначала добавьте баннер в оформлении проекта", "BANNER_NOT_CONFIGURED")


@router.post("/projects/{project_id}/creative", response_model=StudioMediaJobOut, status_code=202)
async def start_creative(project_id: str, payload: CreativeRequest,
                         user: CurrentUser, session: SessionDep,
                         idempotency_key: str | None = Header(default=None, min_length=8, max_length=128)) -> StudioMediaJobOut:
    project = await _project(session, user, project_id)
    rule_snapshot = publication_rules(project.settings_json)
    if payload.semantic_analysis and not settings.creative_text_api_key:
        raise Invalid("Подключите модель для смыслового анализа кадров", "SCENE_AI_NOT_CONFIGURED")
    asset = await _asset(session, user, payload.asset_id)
    reference_pattern = None
    reference_strategy = None
    direct_source = {}
    workflow=(project.settings_json or {}).get('workflow')
    if workflow:
        from app.db.auto_creative_models import FlowSource, FlowItem
        from app.services import auto_creatives
        flow=await auto_creatives.own_flow(session,user.id,_uuid(project.settings_json['creativeFlowId']))
        source_link=await session.scalar(select(FlowSource).where(FlowSource.creative_flow_id==flow.id,FlowSource.asset_id==asset.id))
        if not source_link:
            raise Invalid('Исходник не прошёл проверку проекта','VIDEO_GATE_REQUIRED')
        origin=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
            FlowItem.candidate_id==source_link.candidate_id,FlowItem.kind=='IDEA'))
        if not origin or not origin.candidate_id:
            raise Invalid('Сначала проверьте выбранный исходник в настройках проекта','VIDEO_GATE_REQUIRED')
        from app.services.auto_creative_search import require_gate
        if not await require_gate(session,flow,origin):
            raise Invalid('Сначала проверьте содержание исходника','VIDEO_GATE_REQUIRED')
        await auto_creatives.usable_source(session,flow,origin)
        direct_source={'sourceCandidateId':str(source_link.candidate_id),'creativeFlowId':str(flow.id),
            'sourceHasBakedCaptions':bool((origin.data_json.get('videoGate') or {}).get('has_baked_captions'))}
        if not payload.semantic_analysis:
            raise Invalid('Для единой Студии требуется анализ содержания','SEMANTIC_ANALYSIS_REQUIRED')
    flow_source_id = (project.settings_json or {}).get("discoveredSourceId")
    if flow_source_id:
        from app.db.auto_creative_models import FlowSource
        from app.services import auto_creatives
        source_link = await session.get(FlowSource, _uuid(flow_source_id))
        flow = await auto_creatives.own_flow(session, user.id, _uuid(project.settings_json["creativeFlowId"]))
        if not source_link or source_link.creative_flow_id != flow.id or source_link.asset_id != asset.id:
            raise Invalid("Найденное видео не связано с этим проектом", "SOURCE_MISMATCH")
        from types import SimpleNamespace
        await auto_creatives.usable_source(session, flow, SimpleNamespace(source_id=source_link.id, candidate_id=source_link.candidate_id))
        direct_source = {"sourceCandidateId": str(source_link.candidate_id), "creativeFlowId": str(flow.id)}
        from app.db.auto_creative_models import FlowItem
        origin_item=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
            FlowItem.dedup_key=='reference:'+str(source_link.candidate_id)))
        direct_source['sourceHasBakedCaptions']=bool(origin_item and (origin_item.data_json.get('videoGate') or {}).get('has_baked_captions'))
    if (project.settings_json or {}).get('creativeFlowId'):
        from app.services import auto_creatives
        from app.services.autopilot_config import is_autopilot,configuration,state
        flow=await auto_creatives.own_flow(session,user.id,_uuid(project.settings_json['creativeFlowId']))
        if is_autopilot(flow):
            from app.db.auto_creative_models import FlowSource,FlowItem
            from app.services.auto_creative_search import require_gate
            source_link=await session.scalar(select(FlowSource).where(FlowSource.creative_flow_id==flow.id,FlowSource.asset_id==asset.id))
            origin=await session.scalar(select(FlowItem).where(FlowItem.creative_flow_id==flow.id,
                FlowItem.candidate_id==source_link.candidate_id,FlowItem.kind=='IDEA')) if source_link else None
            if not origin:raise Invalid('Исходник не прошёл проверку автопилота','VIDEO_GATE_REQUIRED')
            gate=await require_gate(session,flow,origin)
            await auto_creatives.usable_source(session,flow,origin)
            value=configuration(flow);snapshot=state(flow).get('campaignSnapshot',{})
            from app.schemas.autopilot import CampaignProfile
            design=(value.design or CampaignProfile.model_validate(snapshot).design).model_dump(mode='json',by_alias=True)
            source_candidate=await session.get(CreativeCandidate,origin.candidate_id) if origin.candidate_id else None
            attribution=((source_candidate.metadata_json or {}).get('openLicenseProof') or {}).get('attribution','') if source_candidate else ''
            attribution=attribution or (source_link.metadata_json or {}).get('sourceAttribution','')
            from app.services.autopilot_preferences import search_preferences
            preferences=await search_preferences(session,flow)
            direct_source={**direct_source,'sourceCandidateId':str(origin.candidate_id),'creativeFlowId':str(flow.id),
                'sourceHasBakedCaptions':bool(gate.result_json.get('has_baked_captions')),
                'autopilot':{'version':2,'flowId':str(flow.id),'contentStrategy':value.strategy.model_dump(mode='json',by_alias=True),'sourceAttribution':attribution,
                    'design':design,'sourceGate':gate.result_json,'strategyHash':state(flow).get('confirmedStrategyHash'),
                    'editingFeedback':state(flow).get('editingFeedback',[]),
                    'exampleEvidence':preferences,
                    'previousPlans':[i.data_json['plan'] for i in await session.scalars(select(FlowItem).where(
                        FlowItem.creative_flow_id==flow.id,FlowItem.kind=='VARIANT',FlowItem.source_id==source_link.id))
                        if i.data_json.get('plan') and i.stage not in {'REJECTED','SKIPPED'}]}}
            rule_snapshot={'caption':value.publishing.caption,'hashtags':value.publishing.hashtags,'minDurationSec':value.min_seconds}
    if payload.count<3 and not direct_source.get('autopilot'):
        raise Invalid('Для этого режима требуется минимум три варианта','INVALID_VARIANT_COUNT')
    if payload.reference_id:
        reference = await session.get(CreativeCandidate, _uuid(payload.reference_id))
        if reference is None or reference.user_id != user.id:
            raise NotFound("Референс не найден")
        dna = await session.scalar(select(CreativeDNA).where(CreativeDNA.candidate_id == reference.id))
        if dna is None or not (dna.data_json or {}).get("confirmed"):
            raise Invalid("Сначала подтвердите механику референса", "REFERENCE_DNA_NOT_CONFIRMED")
        reference_pattern = dict(dna.data_json)
        reference_dna_id = str(dna.id)
        supported = {"REACTION_FIRST", "RESULT_FIRST", "STORY", "FAST_CUT", "QUESTION_HOOK"}
        structure = str(reference_pattern.get("structure") or "").upper()
        hook_type = str(reference_pattern.get("hook_type") or "").upper()
        reference_strategy = (structure if structure in supported else
                              "QUESTION_HOOK" if hook_type == "QUESTION" else
                              hook_type if hook_type in supported else None)
        if reference_strategy is None:
            raise Invalid("Эта механика пока не поддерживается Creative Factory", "REFERENCE_STRATEGY_UNSUPPORTED")
        if reference_strategy not in payload.strategies:
            raise Invalid("Добавьте стратегию референса в набор вариантов", "REFERENCE_STRATEGY_NOT_SELECTED")
    if payload.max_seconds < payload.min_seconds or payload.min_seconds < publication_rules(project.settings_json)["minDurationSec"]:
        raise Invalid("Проверьте длительность и правила кампании", "INVALID_DURATION")
    if payload.variation_mode and payload.variation_mode != "AB_TEST" and payload.max_seconds-payload.min_seconds < 2:
        raise Invalid("Для разных длительностей задайте диапазон минимум 2 секунды", "DURATION_DIVERSITY_REQUIRED")
    if payload.variation_mode and len(set(payload.strategies)) < 3:
        raise Invalid("Выберите минимум три стратегии", "HOOK_DIVERSITY_REQUIRED")
    if asset.type != StudioAssetType.video or asset.status != StudioAssetStatus.ready or (asset.duration_ms or 0) < payload.min_seconds * 1000:
        raise Invalid("Выберите готовый видеоисходник нужной длительности", "INVALID_SOURCE")
    if not await session.get(StudioProjectAsset, (project.id, asset.id)):
        raise Invalid("Добавьте исходник в проект", "SOURCE_NOT_IN_PROJECT")
    await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
    if idempotency_key:
        prior_jobs = await session.scalars(select(StudioMediaJob).where(
            StudioMediaJob.project_id == project.id, StudioMediaJob.user_id == user.id,
            StudioMediaJob.kind == "creative_analysis"))
        for prior in prior_jobs:
            if (prior.payload_json or {}).get("idempotencyKey") == idempotency_key:
                expected = {**payload.model_dump(by_alias=True), **direct_source, "campaignRules": rule_snapshot,
                            "idempotencyKey": idempotency_key,
                            **({"referencePattern": prior.payload_json["referencePattern"]}
                               if "referencePattern" in prior.payload_json else {}),
                            **({"creativeDnaId": prior.payload_json["creativeDnaId"]}
                               if "creativeDnaId" in prior.payload_json else {}),
                            **({"referenceStrategy": prior.payload_json["referenceStrategy"]}
                               if "referenceStrategy" in prior.payload_json else {})}
                if prior.payload_json != expected:
                    raise Conflict("Ключ запроса уже использован для других параметров", "IDEMPOTENCY_KEY_REUSED")
                return StudioMediaJobOut.of(prior)
    running_jobs = await session.scalars(select(StudioMediaJob).where(
        StudioMediaJob.project_id == project.id, StudioMediaJob.asset_id == asset.id,
        StudioMediaJob.kind == "creative_analysis", StudioMediaJob.status.in_(["queued", "processing"])
    ).order_by(StudioMediaJob.created_at.desc()))
    for running in running_jobs:
        if ((running.payload_json or {}).get("referenceId") == payload.reference_id
                and (running.payload_json or {}).get("semanticAnalysis",False) == payload.semantic_analysis
                and (running.payload_json or {}).get("variationMode") == payload.variation_mode):
            return StudioMediaJobOut.of(running)
    if payload.variation_mode:
        project.settings_json = {**(project.settings_json or {}), "creativeVariationEnabled": True}
    job = StudioMediaJob(user_id=user.id, project_id=project.id, asset_id=asset.id,
                         kind="creative_analysis", status="queued",
                         payload_json={**payload.model_dump(by_alias=True), **direct_source, "campaignRules": rule_snapshot,
                                       **({"referencePattern": reference_pattern} if reference_pattern else {}),
                                       **({"creativeDnaId": reference_dna_id} if reference_pattern else {}),
                                       **({"referenceStrategy": reference_strategy} if reference_strategy else {}),
                                       **({"idempotencyKey": idempotency_key} if idempotency_key else {})},
                         result_json={})
    session.add(job)
    await session.flush()
    await session.execute(select(MediaAsset.id).where(MediaAsset.id == asset.id).with_for_update())
    source_record = await session.scalar(select(CreativeSource).where(
        CreativeSource.user_id == user.id, CreativeSource.asset_id == asset.id))
    if source_record is None:
        session.add(CreativeSource(user_id=user.id, asset_id=asset.id, category="OTHER",
                                   license_type="USER_PROVIDED", analysis_status="queued",
                                   analysis_job_id=job.id, metadata_json={}))
    else:
        source_record.analysis_status = "queued"
        source_record.analysis_job_id = job.id
    await session.commit()
    await enqueue("studio_media", job_id=str(job.id))
    return StudioMediaJobOut.of(job)


@router.get("/assets/{asset_id}/scenes/{scene_id}/thumbnail")
async def creative_scene_thumbnail(asset_id: str, scene_id: int, user: CurrentUser, session: SessionDep):
    asset = await _asset(session, user, asset_id)
    path = storage.path(f"studio/scenes/{user.id}/{asset.id}/{scene_id}.jpg")
    if scene_id < 1 or not path.is_file():
        raise NotFound("Кадр сцены не найден")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/projects/{project_id}/creative/{job_id}/plans/{index}/regenerate", response_model=StudioMediaJobOut)
async def regenerate_creative_plan(project_id: str, job_id: str, index: int,
                                   user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    from copy import deepcopy
    from app.services.creative_diversity import assess_diversity, build_diverse_plans

    project = await _project(session, user, project_id)
    await session.execute(select(StudioMediaJob.id).where(StudioMediaJob.id == _uuid(job_id)).with_for_update())
    job = await _media_job(session, user, job_id)
    if job.project_id != project.id or job.kind != "creative_analysis" or job.status != "ready":
        raise Invalid("Дождитесь анализа", "CREATIVE_NOT_READY")
    result = dict(job.result_json or {})
    plans = deepcopy(result.get("plans", []))
    if index < 0 or index >= len(plans):
        raise NotFound("Вариант не найден")
    payload = job.payload_json or {}
    if not payload.get("variationMode"):
        raise Invalid("Создайте новые планы в режиме уникализатора", "CREATIVE_REANALYSIS_REQUIRED")
    original = plans[index]
    if payload.get('semanticAnalysis') and not result.get('narrative'):
        raise Invalid('Для сохранения контекста нужен новый анализ истории исходника','CREATIVE_REANALYSIS_REQUIRED')
    revision = int(original.get("planningRevision", 0))+1
    for attempt in range(revision, revision+40):
        candidates = build_diverse_plans(result["scenes"], result.get("sourceWords", []), float(result["duration"]),
            count=int(payload["count"]), minimum=float(payload["minSeconds"]), maximum=float(payload["maxSeconds"]),
            asset_id=str(job.asset_id), mode=payload["variationMode"], language=payload.get("language","auto"),
            platform=payload.get("platform","tiktok"), threshold=payload.get("similarityThreshold",75),
              revision=attempt, strategies=payload.get("strategies"),caption_style=payload.get("captionStyle","BOLD"),
              semantic=payload.get('semanticAnalysis',False),narrative=result.get('narrative'),
              source_has_captions=payload.get('sourceHasBakedCaptions',False))
        replacement = {**candidates[index], "version":int(original.get("version",1))+1,
                       **{key: original[key] for key in ("variantId","campaignRules","analysisVersion","referenceId","creativeDnaId","referencePattern","referenceApplied") if key in original}}
        plans[index] = replacement
        assess_diversity(plans,payload.get("similarityThreshold",75))
        if not replacement["similarityWarning"] and not replacement["diversityErrors"]:
            break
    else:
        raise Conflict("Не удалось получить ещё один достаточно отличный монтаж. Измените диапазон длительности или исключите похожий вариант", "DIVERSITY_EXHAUSTED")
    if payload.get('semanticAnalysis'):
        from app.services.creative_understanding import ground_hooks,flow_ai_scope
        token=flow_ai_scope.set((user.id,payload['creativeFlowId']) if payload.get('creativeFlowId') else None)
        try:await ground_hooks([replacement],result['scenes'],language=payload.get('language','auto'),rules=payload.get('campaignRules') or {})
        finally:flow_ai_scope.reset(token)
        from app.services.creative_diversity import assert_renderable
        assert_renderable(replacement,plans,payload.get('similarityThreshold',75))
    for plan in plans:
        if plan.get("variantId"):
            variant = await session.get(CreativeVariant,_uuid(plan["variantId"]))
            if variant and variant.user_id == user.id:
                variant.plan_json = {k:v for k,v in plan.items() if k != "variantId"}
                if plan["index"] == index:
                    variant.status = "planned"
    result["plans"] = plans
    job.result_json = result
    await session.commit()
    return StudioMediaJobOut.of(job)


@router.patch("/projects/{project_id}/creative/{job_id}/scenes/{scene_id}", response_model=StudioMediaJobOut)
async def patch_creative_scene(project_id: str, job_id: str, scene_id: int, payload: CreativeScenePatch,
                                user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    project = await _project(session,user,project_id)
    await session.execute(select(StudioMediaJob.id).where(StudioMediaJob.id == _uuid(job_id)).with_for_update())
    job = await _media_job(session,user,job_id)
    if job.project_id != project.id or job.kind != "creative_analysis" or job.status != "ready":
        raise Invalid("Дождитесь анализа", "CREATIVE_NOT_READY")
    result = dict(job.result_json or {})
    scenes = [dict(s) for s in result.get("scenes",[])]
    scene = next((s for s in scenes if s.get("scene_id") == scene_id),None)
    if scene is None:
        raise NotFound("Сцена не найдена")
    scene.update(scene_type=payload.scene_type,classificationSource="manual")
    result["scenes"] = scenes
    job.result_json = result
    await session.commit()
    return StudioMediaJobOut.of(job)


@router.patch("/projects/{project_id}/creative/{job_id}/plans/{index}", response_model=StudioMediaJobOut)
async def patch_creative_plan(project_id: str, job_id: str, index: int, payload: CreativePatch,
                              user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    from app.services.creative_factory import _captions, scene_sequence, similarity_warnings, validate_plan

    project = await _project(session, user, project_id)
    job = await _media_job(session, user, job_id)
    if job.project_id != project.id or job.kind != "creative_analysis" or job.status != "ready":
        raise Invalid("План креатива ещё не готов", "CREATIVE_NOT_READY")
    result = dict(job.result_json or {})
    plans = [dict(item) for item in result.get("plans", [])]
    if index < 0 or index >= len(plans):
        raise NotFound("Вариант не найден")
    changes = payload.model_dump(by_alias=True, exclude_unset=True)
    if "segments" in changes:
        changes["segments"] = [dict(item) for item in changes["segments"]]
    plans[index].update(changes)
    if changes:
        plans[index]["version"] = int(plans[index].get("version") or 1) + 1
    if "segments" in changes:
        plans[index]["subtitleSegments"] = _captions(
            {"start": plans[index]["sourceStart"], "sentences": plans[index].get("sourceSentences") or []},
            plans[index]["segments"])
    try:
        validate_plan(plans[index], float(result["duration"]),
                      max(10, ((job.payload_json or {}).get("campaignRules") or {}).get("minDurationSec", 0),
                          float((job.payload_json or {}).get("minSeconds", 15))),
                      float((job.payload_json or {}).get("maxSeconds", 60)))
    except (ValueError, KeyError, TypeError) as exc:
        raise Invalid(str(exc), "INVALID_CREATIVE_PLAN") from exc
    plans[index]["duration"] = round(sum(item["end"] - item["start"] for item in plans[index]["segments"]), 3)
    plans[index]["durationTargetMs"] = round(plans[index]["duration"] * 1000)
    plans[index]["sceneSequence"] = scene_sequence(plans[index]["segments"], plans[index]["assetId"])
    plans[index]["segments"] = [{**span, "role": item["role"]} for span, item in
                                zip(plans[index]["segments"], plans[index]["sceneSequence"])]
    plans[index]["sourceStart"] = min(item["start"] for item in plans[index]["segments"])
    plans[index]["sourceEnd"] = max(item["end"] for item in plans[index]["segments"])
    similarity_warnings(plans)
    for current_plan in plans:
        if not current_plan.get("variantId"):
            continue
        variant = await session.get(CreativeVariant, _uuid(current_plan["variantId"]))
        if variant is None or variant.user_id != user.id or variant.project_id != project.id:
            raise NotFound("Вариант не найден")
        variant.plan_json = {key: value for key, value in current_plan.items() if key != "variantId"}
        if current_plan["index"] == index:
            variant.status = "rejected" if current_plan.get("rejected") else "planned"
    result["plans"] = plans
    job.result_json = result
    await session.commit()
    return StudioMediaJobOut.of(job)


@router.post("/projects/{project_id}/creative/{job_id}/plans/{index}/hooks", response_model=StudioMediaJobOut)
async def generate_creative_hooks(project_id: str, job_id: str, index: int,
                                  user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    from app.services.creative_text import generate_hooks

    project = await _project(session, user, project_id)
    if not settings.creative_text_api_key:
        raise Invalid("Генерация текста не настроена; доступны шаблонные предложения", "TEXT_GENERATION_UNAVAILABLE")
    await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
    job = await _media_job(session, user, job_id)
    if job.project_id != project.id or job.kind != "creative_analysis" or job.status != "ready":
        raise Invalid("План креатива ещё не готов", "CREATIVE_NOT_READY")
    plans = (job.result_json or {}).get("plans") or []
    if index < 0 or index >= len(plans) or plans[index].get("rejected"):
        raise NotFound("Вариант не найден")
    plan = plans[index]
    transcript = " ".join(str(part.get("text") or "") for part in plan.get("sourceSentences") or [])
    if not transcript.strip():
        raise Invalid("Для генерации hook нужна распознанная речь", "TRANSCRIPT_UNAVAILABLE")
    jobs = list(await session.scalars(select(StudioMediaJob).where(
        StudioMediaJob.user_id == user.id, StudioMediaJob.project_id == project.id,
        StudioMediaJob.kind == "creative_analysis")))
    if sum(int((item.payload_json or {}).get("hookCalls", 0)) for item in jobs) >= settings.creative_text_calls_per_project:
        raise Conflict("Лимит генераций hook для проекта исчерпан", "TEXT_GENERATION_LIMIT")
    job.payload_json = {**(job.payload_json or {}), "hookCalls": int((job.payload_json or {}).get("hookCalls", 0)) + 1}
    version = plan.get("version", 1)
    await session.commit()
    try:
        options = await generate_hooks(transcript, language=plan.get("language", "auto"),
                                       rules=plan.get("campaignRules") or {}, count=4, owner=user.id)
    except ValueError as exc:
        raise Invalid(str(exc), "TEXT_GENERATION_FAILED") from exc
    await session.execute(select(StudioMediaJob.id).where(StudioMediaJob.id == job.id).with_for_update())
    await session.refresh(job)
    result = dict(job.result_json or {})
    plans = [dict(item) for item in result.get("plans", [])]
    if index >= len(plans) or plans[index].get("version", 1) != version:
        raise Conflict("План изменился во время генерации; запросите hook ещё раз", "CREATIVE_PLAN_CHANGED")
    plans[index]["hookOptions"] = options
    plans[index]["hookSource"] = "ai"
    result["plans"] = plans
    job.result_json = result
    await session.commit()
    return StudioMediaJobOut.of(job)


@router.post("/projects/{project_id}/creative/{job_id}/plans/{index}/preview", response_model=StudioOutputOut)
async def preview_creative_plan(project_id: str, job_id: str, index: int,
                                user: CurrentUser, session: SessionDep) -> StudioOutputOut:
    from app.services.creative_factory import validate_plan

    project = await _project(session, user, project_id)
    job = await _media_job(session, user, job_id)
    if job.project_id != project.id or job.kind != "creative_analysis" or job.status != "ready":
        raise Invalid("План креатива ещё не готов", "CREATIVE_NOT_READY")
    plans = (job.result_json or {}).get("plans", [])
    if index < 0 or index >= len(plans):
        raise NotFound("Вариант не найден")
    plan = dict(plans[index])
    if plan.get("rejected"):
        raise Conflict("Вариант исключён", "CREATIVE_REJECTED")
    asset = await _asset(session, user, str(job.asset_id))
    try:
        validate_plan(plan, (asset.duration_ms or 0) / 1000,
                      max(10, (plan.get("campaignRules") or {}).get("minDurationSec", 0),float((job.payload_json or {}).get('minSeconds',15))))
    except (ValueError, KeyError, TypeError) as exc:
        raise Invalid(str(exc), "INVALID_CREATIVE_PLAN") from exc
    await _check_creative_banner(session, project, [plan])
    await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
    existing = list(await session.scalars(select(StudioOutput).where(
        StudioOutput.project_id == project.id, StudioOutput.kind == "preview")))
    for row in existing:
        data = (row.metadata_json or {}).get("creative") or {}
        if data.get("analysisJobId") == str(job.id) and data.get("index") == index and data.get("version", 1) == plan.get("version", 1):
            return StudioOutputOut.of(row)
    last = await session.scalar(select(func.max(StudioOutput.variant_number)).where(StudioOutput.project_id == project.id)) or 0
    variant = await session.get(CreativeVariant, _uuid(plan["variantId"])) if plan.get("variantId") else None
    output = StudioOutput(project_id=project.id, variant_number=last + 1, kind="preview",
                          generation_seed=variant.generation_seed if variant else secrets.randbits(63),
                          metadata_json={"creative": {**plan, "analysisJobId": str(job.id)}})
    session.add(output)
    await session.flush()
    if variant:
        variant.preview_output_id = output.id
        variant.status = "previewing"
    project.output_count += 1
    project.status = StudioProjectStatus.processing
    await session.commit()
    await enqueue("studio_generation", output_id=output.id)
    return StudioOutputOut.of(output)


@router.post("/projects/{project_id}/creative/render", response_model=list[StudioOutputOut])
async def render_creatives(project_id: str, payload: CreativeSelection,
                           user: CurrentUser, session: SessionDep,
                           idempotency_key: str | None = Header(default=None, min_length=8, max_length=128)) -> list[StudioOutputOut]:
    from app.services.creative_factory import validate_plan
    from app.services.creative_diversity import assert_renderable

    project = await _project(session, user, project_id)
    job = await _media_job(session, user, payload.job_id)
    if job.project_id != project.id or job.kind != "creative_analysis" or job.status != "ready":
        raise Invalid("Сначала дождитесь анализа креативов", "CREATIVE_NOT_READY")
    if len(set(payload.indexes)) != len(payload.indexes):
        raise Invalid("Вариант выбран дважды", "DUPLICATE_CREATIVE")
    asset = await _asset(session, user, str(job.asset_id))
    if not await session.get(StudioProjectAsset, (project.id, asset.id)):
        raise Invalid("Исходник больше не входит в проект", "SOURCE_NOT_IN_PROJECT")
    plans = (job.result_json or {}).get("plans", [])
    selected = []
    for index in payload.indexes:
        if index < 0 or index >= len(plans):
            raise NotFound("Вариант не найден")
        plan = dict(plans[index])
        if plan.get("rejected"):
            raise Conflict("Вариант исключён", "CREATIVE_REJECTED")
        try:
            assert_renderable(plan, plans, float((job.payload_json or {}).get("similarityThreshold",75)))
            validate_plan(plan, (asset.duration_ms or 0) / 1000,
                          max(10, (plan.get("campaignRules") or {}).get("minDurationSec", 0),float((job.payload_json or {}).get('minSeconds',15))))
        except (ValueError, KeyError, TypeError) as exc:
            raise Invalid(str(exc), "INVALID_CREATIVE_PLAN") from exc
        selected.append(plan)
    await _check_creative_banner(session, project, selected)
    await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
    existing = list(await session.scalars(select(StudioOutput).where(StudioOutput.project_id == project.id)))
    if idempotency_key:
        prior = [row for row in existing if row.kind == "final" and
                 ((row.metadata_json or {}).get("creative") or {}).get("idempotencyKey") == idempotency_key]
        if prior:
            expected = {(str(job.id), item["index"], item.get("version", 1)) for item in selected}
            actual = {(data.get("analysisJobId"), data.get("index"), data.get("version", 1))
                      for row in prior if (data := (row.metadata_json or {}).get("creative") or {})}
            if actual != expected:
                raise Conflict("Ключ запроса уже использован для других вариантов", "IDEMPOTENCY_KEY_REUSED")
            return [StudioOutputOut.of(row) for row in prior]
    used = {(value.get("analysisJobId"), value.get("index"), value.get("version", 1)) for row in existing if row.kind == "final"
            if (value := (row.metadata_json or {}).get("creative"))}
    if any((str(job.id), item["index"], item.get("version", 1)) in used for item in selected):
        raise Conflict("Один из вариантов уже отправлен на рендер", "CREATIVE_ALREADY_RENDERED")
    for plan in selected:
        approved = any(row.kind == "preview" and row.status == StudioOutputStatus.ready and row.approved
                       and (data := (row.metadata_json or {}).get("creative") or {}).get("analysisJobId") == str(job.id)
                       and data.get("index") == plan["index"]
                       and data.get("version", 1) == plan.get("version", 1) for row in existing)
        if not approved:
            raise Conflict(f"Сначала создайте и одобрите превью варианта {plan['index'] + 1}", "CREATIVE_PREVIEW_NOT_APPROVED")
    last = await session.scalar(select(func.max(StudioOutput.variant_number)).where(StudioOutput.project_id == project.id)) or 0
    variants = {str(row.id): row for row in await session.scalars(select(CreativeVariant).where(
        CreativeVariant.analysis_job_id == job.id))}
    rows = [StudioOutput(project_id=project.id, variant_number=last + offset + 1,
                         kind="final", generation_seed=(variants[plan["variantId"]].generation_seed
                                                          if plan.get("variantId") in variants else secrets.randbits(63)),
                         metadata_json={"creative": {**plan, "analysisJobId": str(job.id),
                                                     **({"idempotencyKey": idempotency_key} if idempotency_key else {})}})
            for offset, plan in enumerate(selected)]
    session.add_all(rows)
    await session.flush()
    for output, plan in zip(rows, selected):
        if plan.get("variantId") in variants:
            variant = variants[plan["variantId"]]
            variant.output_id = output.id
            variant.status = "rendering"
    project.output_count += len(rows)
    project.status = StudioProjectStatus.processing
    await session.commit()
    for row in rows:
        await enqueue("studio_generation", output_id=row.id)
    return [StudioOutputOut.of(row) for row in rows]


@router.get("/projects/{project_id}/creative/performance")
async def creative_performance(project_id: str, user: CurrentUser, session: SessionDep) -> list[dict]:
    project = await _project(session, user, project_id)
    outputs = list(await session.scalars(select(StudioOutput).where(
        StudioOutput.project_id == project.id, StudioOutput.kind == "final",
        StudioOutput.video_id.is_not(None))))
    creative_outputs = [row for row in outputs if (row.metadata_json or {}).get("creative")]
    video_ids = [row.video_id for row in creative_outputs]
    posts = list(await session.scalars(select(Post).where(
        Post.video_id.in_(video_ids), Post.status == PostStatus.published))) if video_ids else []
    by_video: dict[int, list[Post]] = {}
    for post in posts:
        by_video.setdefault(post.video_id, []).append(post)
    snapshots = list(await session.scalars(select(PostMetricSnapshot).where(
        PostMetricSnapshot.post_id.in_([post.id for post in posts])))) if posts else []
    snapshots_by_post: dict[int, list[PostMetricSnapshot]] = {}
    for snapshot in snapshots:
        snapshots_by_post.setdefault(snapshot.post_id, []).append(snapshot)

    def window_views(rows: list[Post], minutes: int) -> tuple[int | None, int]:
        values = []
        for post in rows:
            if post.actual_time is None:
                continue
            published = post.actual_time
            if published.tzinfo is None:
                published = published.replace(tzinfo=utcnow().tzinfo)
            candidates = []
            for snapshot in snapshots_by_post.get(post.id, []):
                observed = snapshot.observed_at
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=published.tzinfo)
                age = (observed - published).total_seconds() / 60
                if snapshot.views is not None and minutes * 0.75 <= age <= minutes * 1.25:
                    candidates.append((abs(age - minutes), snapshot.views))
            if candidates:
                values.append(min(candidates)[1])
        return (sum(values) if values else None, len(values))

    result = []
    for output in creative_outputs:
        rows = by_video.get(output.video_id, [])
        measured = [post for post in rows if post.stats_json and post.stats_json.get("collected_at")
                    and any(type(post.stats_json.get(key)) is int and post.stats_json[key] >= 0
                            for key in ("views", "likes", "comments", "shares"))]
        def total(key: str) -> int | None:
            available = [post.stats_json[key] for post in measured
                         if type(post.stats_json.get(key)) is int and post.stats_json[key] >= 0]
            return sum(available) if available else None
        windows = {label: window_views(rows, minutes) for label, minutes in
                   (("10m", 10), ("1h", 60), ("6h", 360), ("24h", 1440), ("48h", 2880))}
        result.append({
            "variantId": output.metadata_json["creative"].get("variantId"),
            "referenceId": output.metadata_json["creative"].get("referenceId"),
            "creativeDnaId": output.metadata_json["creative"].get("creativeDnaId"),
            "planIndex": output.metadata_json["creative"]["index"], "outputId": output.id,
            "videoId": output.video_id, "posts": len(rows), "measuredPosts": len(measured),
            "views": total("views"), "likes": total("likes"),
            "comments": total("comments"), "shares": total("shares"),
            "lastCollectedAt": max((str(post.stats_json.get("collected_at")) for post in measured
                                    if post.stats_json.get("collected_at")), default=None),
            "viewsByWindow": {label: value for label, (value, _) in windows.items()},
            "measuredPostsByWindow": {label: count for label, (_, count) in windows.items()},
        })
    return result


async def _creative_variant(session: SessionDep, user: CurrentUser, raw: str) -> CreativeVariant:
    row = await session.get(CreativeVariant, _uuid(raw))
    if row is None or row.user_id != user.id:
        raise NotFound("Вариант не найден")
    await _project(session, user, str(row.project_id))
    return row


async def _creative_variant_data(session: SessionDep, row: CreativeVariant) -> dict:
    preview = await session.get(StudioOutput, row.preview_output_id) if row.preview_output_id else None
    output = await session.get(StudioOutput, row.output_id) if row.output_id else None
    return {"id": str(row.id), "projectId": str(row.project_id), "status": row.status,
            "plan": {**(row.plan_json or {}), "variantId": str(row.id)},
            "preview": StudioOutputOut.of(preview).model_dump(by_alias=True) if preview else None,
            "output": StudioOutputOut.of(output).model_dump(by_alias=True) if output else None,
            "videoId": output.video_id if output else None}


@router.post("/creative/analyses", status_code=202, response_model=StudioMediaJobOut)
async def create_creative_analysis(payload: CreativeFactoryRequest, user: CurrentUser,
                                   session: SessionDep,
                                   idempotency_key: str | None = Header(default=None, min_length=8, max_length=128)) -> StudioMediaJobOut:
    request = CreativeRequest.model_validate(payload.model_dump(exclude={"project_id"}))
    return await start_creative(payload.project_id, request, user, session, idempotency_key)


@router.get("/creative/analyses/{asset_id}", response_model=StudioMediaJobOut | None)
async def get_creative_analysis(asset_id: str, user: CurrentUser, session: SessionDep,
                                project_id: str | None = Query(default=None)) -> StudioMediaJobOut | None:
    asset = await _asset(session, user, asset_id)
    query = select(StudioMediaJob).where(StudioMediaJob.user_id == user.id,
                                         StudioMediaJob.asset_id == asset.id,
                                         StudioMediaJob.kind == "creative_analysis")
    if project_id:
        project = await _project(session, user, project_id)
        query = query.where(StudioMediaJob.project_id == project.id)
    row = await session.scalar(query.order_by(StudioMediaJob.created_at.desc()).limit(1))
    return StudioMediaJobOut.of(row) if row else None


@router.post("/creative/variants")
async def create_creative_variants(payload: CreativeFactoryRequest, user: CurrentUser,
                                   session: SessionDep) -> dict:
    project = await _project(session, user, payload.project_id)
    asset = await _asset(session, user, payload.asset_id)
    jobs = list(await session.scalars(select(StudioMediaJob).where(
        StudioMediaJob.user_id == user.id, StudioMediaJob.project_id == project.id,
        StudioMediaJob.asset_id == asset.id, StudioMediaJob.kind == "creative_analysis",
        StudioMediaJob.status == "ready").order_by(StudioMediaJob.created_at.desc())))
    expected = payload.model_dump(by_alias=True, exclude={"project_id"})
    job = next((item for item in jobs if all((item.payload_json or {}).get(key) == value
                                             for key, value in expected.items())), None)
    if not job:
        raise Conflict("Сначала выполните анализ исходника с выбранными параметрами", "CREATIVE_ANALYSIS_REQUIRED")
    plans = [item for item in ((job.result_json or {}).get("plans") or []) if not item.get("rejected")]
    return {"analysisJobId": str(job.id), "requestedCount": payload.count,
            "createdCount": len(plans), "plans": plans,
            "warnings": [job.result_json["notice"]] if (job.result_json or {}).get("notice") else []}


@router.get("/creative/variants")
async def list_creative_variants(user: CurrentUser, session: SessionDep,
                                 project_id: str = Query()) -> list[dict]:
    project = await _project(session, user, project_id)
    rows = await session.scalars(select(CreativeVariant).where(
        CreativeVariant.user_id == user.id, CreativeVariant.project_id == project.id,
        CreativeVariant.status != "rejected").order_by(CreativeVariant.created_at.desc()))
    return [await _creative_variant_data(session, row) for row in rows]


@router.post("/creative/variants/render", response_model=list[StudioOutputOut])
async def render_creative_variant_ids(payload: CreativeVariantIds, user: CurrentUser,
                                      session: SessionDep,
                                      idempotency_key: str | None = Header(default=None, min_length=8, max_length=128)) -> list[StudioOutputOut]:
    rows = [await _creative_variant(session, user, raw) for raw in payload.variant_ids]
    if len({row.id for row in rows}) != len(rows):
        raise Invalid("Вариант выбран дважды", "DUPLICATE_CREATIVE")
    if len({row.analysis_job_id for row in rows}) != 1:
        raise Invalid("Выберите варианты из одного анализа", "MIXED_CREATIVE_ANALYSES")
    return await render_creatives(str(rows[0].project_id),
                                  CreativeSelection(job_id=str(rows[0].analysis_job_id),
                                                    indexes=[row.plan_index for row in rows]),
                                  user, session, idempotency_key)


@router.get("/creative/variants/{variant_id}")
async def get_creative_variant(variant_id: str, user: CurrentUser, session: SessionDep) -> dict:
    return await _creative_variant_data(session, await _creative_variant(session, user, variant_id))


@router.patch("/creative/variants/{variant_id}")
async def patch_creative_variant(variant_id: str, payload: CreativePatch,
                                 user: CurrentUser, session: SessionDep) -> dict:
    row = await _creative_variant(session, user, variant_id)
    await patch_creative_plan(str(row.project_id), str(row.analysis_job_id), row.plan_index,
                              payload, user, session)
    await session.refresh(row)
    return await _creative_variant_data(session, row)


@router.post("/creative/variants/{variant_id}/preview", response_model=StudioOutputOut)
async def preview_creative_variant(variant_id: str, user: CurrentUser,
                                   session: SessionDep) -> StudioOutputOut:
    row = await _creative_variant(session, user, variant_id)
    return await preview_creative_plan(str(row.project_id), str(row.analysis_job_id),
                                       row.plan_index, user, session)


@router.delete("/creative/variants/{variant_id}", status_code=204)
async def delete_creative_variant(variant_id: str, user: CurrentUser,
                                  session: SessionDep) -> Response:
    row = await _creative_variant(session, user, variant_id)
    await session.execute(select(StudioProject.id).where(StudioProject.id == row.project_id).with_for_update())
    related = [await session.get(StudioOutput, identifier) for identifier in
               (row.preview_output_id, row.output_id) if identifier]
    related = [item for item in related if item]
    if any(item.status in {StudioOutputStatus.queued, StudioOutputStatus.processing} for item in related):
        raise Conflict("Дождитесь завершения рендера или отмените задачу", "OUTPUT_PROCESSING")
    for output in related:
        if output.video_id and await session.scalar(select(Post.id).where(
            Post.video_id == output.video_id).limit(1)):
            raise Conflict("Вариант уже связан с публикацией", "CREATIVE_PUBLISHED")
    row.preview_output_id = None
    row.output_id = None
    await session.flush()
    for output in related:
        await delete_studio_output(session, output)
    await patch_creative_plan(str(row.project_id), str(row.analysis_job_id), row.plan_index,
                              CreativePatch(rejected=True), user, session)
    return Response(status_code=204)


@router.get("/recipes", response_model=list[VideoRecipeOut])
async def list_recipes(user: CurrentUser, session: SessionDep) -> list[VideoRecipeOut]:
    rows = await session.scalars(select(VideoRecipe).where(VideoRecipe.user_id == user.id).order_by(VideoRecipe.updated_at.desc()))
    return [VideoRecipeOut.of(row) for row in rows]


@router.post("/recipes", response_model=VideoRecipeOut, status_code=201)
async def create_recipe(payload: VideoRecipeInput, user: CurrentUser, session: SessionDep) -> VideoRecipeOut:
    row = VideoRecipe(user_id=user.id, **payload.model_dump())
    session.add(row)
    await session.commit()
    return VideoRecipeOut.of(row)


@router.get("/recipes/{recipe_id}", response_model=VideoRecipeOut)
async def get_recipe(recipe_id: str, user: CurrentUser, session: SessionDep) -> VideoRecipeOut:
    return VideoRecipeOut.of(await _recipe(session, user, recipe_id))


@router.put("/recipes/{recipe_id}", response_model=VideoRecipeOut)
async def put_recipe(recipe_id: str, payload: VideoRecipeInput, user: CurrentUser, session: SessionDep) -> VideoRecipeOut:
    row = await _recipe(session, user, recipe_id)
    for key, value in payload.model_dump().items():
        setattr(row, key, value)
    from app.db.models import utcnow
    row.updated_at = utcnow()
    await session.commit()
    return VideoRecipeOut.of(row)


@router.delete("/recipes/{recipe_id}", status_code=204)
async def delete_recipe(recipe_id: str, user: CurrentUser, session: SessionDep) -> Response:
    row = await _recipe(session, user, recipe_id)
    if await session.scalar(select(StudioProject.id).where(StudioProject.recipe_id == row.id).limit(1)):
        raise Conflict("Шаблон используется проектом", "RECIPE_IN_USE")
    await session.delete(row)
    await session.commit()
    return Response(status_code=204)


async def _queue_outputs(project: StudioProject, count: int, kind: str, session: SessionDep) -> list[StudioOutputOut]:
    from app.services.studio_render import validate_project
    if (project.settings_json or {}).get("creativeVariationEnabled") and not (kind=='source' and (project.settings_json or {}).get('workflowVersion')):
        raise Conflict("Создайте и одобрите отдельные монтажные планы в уникализаторе", "CREATIVE_PLANS_REQUIRED")
    await validate_project(session, project)
    await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
    await session.refresh(project)
    last = await session.scalar(select(func.max(StudioOutput.variant_number)).where(StudioOutput.project_id == project.id)) or 0
    from app.services.studio_uniquizer import signature
    metadata = ({"uniquizationSignature": signature(project.settings_json)}
                if (project.settings_json or {}).get("uniquization") else {})
    rows = [StudioOutput(project_id=project.id, variant_number=last + i + 1,
                         kind=kind, generation_seed=secrets.randbits(63), metadata_json=dict(metadata)) for i in range(count)]
    session.add_all(rows)
    project.output_count += count
    project.status = StudioProjectStatus.processing
    await session.commit()
    for row in rows:
        await enqueue("studio_generation", output_id=row.id)
    return [StudioOutputOut.of(row) for row in rows]


@router.post("/projects/{project_id}/preview", response_model=list[StudioOutputOut])
async def preview_project(project_id: str, payload: GenerateRequest, user: CurrentUser, session: SessionDep) -> list[StudioOutputOut]:
    if payload.count > 3:
        raise Invalid("Не более трёх превью за один запуск")
    return await _queue_outputs(await _project(session, user, project_id), payload.count, "preview", session)


@router.post("/projects/{project_id}/generate", response_model=list[StudioOutputOut])
async def generate_project(project_id: str, payload: GenerateRequest, user: CurrentUser, session: SessionDep) -> list[StudioOutputOut]:
    project = await _project(session, user, project_id)
    approved_query = select(StudioOutput.id).where(
        StudioOutput.project_id == project.id, StudioOutput.kind == "preview",
        StudioOutput.status == StudioOutputStatus.ready, StudioOutput.approved.is_(True),
    )
    if (project.settings_json or {}).get("uniquization"):
        from app.services.studio_uniquizer import signature
        approved_query = approved_query.where(StudioOutput.metadata_json["uniquizationSignature"].as_string() == signature(project.settings_json))
    approved = await session.scalar(approved_query.limit(1))
    if approved is None:
        raise Conflict("Сначала создайте и одобрите превью", "PREVIEW_NOT_APPROVED")
    return await _queue_outputs(project, payload.count, "final", session)


@router.post("/projects/{project_id}/pause")
async def pause_project(project_id: str, user: CurrentUser, session: SessionDep) -> dict:
    project = await _project(session, user, project_id)
    project.settings_json = {**(project.settings_json or {}), "queue_paused": True}
    await session.commit()
    return {"paused": True}


@router.post("/projects/{project_id}/resume")
async def resume_project(project_id: str, user: CurrentUser, session: SessionDep) -> dict:
    project = await _project(session, user, project_id)
    project.settings_json = {**(project.settings_json or {}), "queue_paused": False}
    await session.commit()
    return {"paused": False}


@router.post("/projects/{project_id}/cancel")
async def cancel_project_outputs(project_id: str, user: CurrentUser, session: SessionDep) -> dict:
    project = await _project(session, user, project_id)
    result = await session.execute(update(StudioOutput).where(StudioOutput.project_id == project.id,
        StudioOutput.status == StudioOutputStatus.queued).values(status=StudioOutputStatus.cancelled))
    await session.commit()
    return {"cancelled": result.rowcount}


@router.get("/outputs/{output_id}", response_model=StudioOutputOut)
async def get_output(output_id: int, user: CurrentUser, session: SessionDep) -> StudioOutputOut:
    output = await _output(session, user, output_id)
    video = await session.get(Video, output.video_id) if output.video_id else None
    return StudioOutputOut.of(output, caption=(video.structure_json or {}).get("caption", "") if video else None)


@router.patch("/outputs/{output_id}/caption", response_model=StudioOutputOut)
async def patch_output_caption(output_id: int, payload: StudioOutputCaptionPatch,
                               user: CurrentUser, session: SessionDep) -> StudioOutputOut:
    output = await _output(session, user, output_id)
    if output.status != StudioOutputStatus.ready or not output.video_id:
        raise Invalid("Подпись можно изменить только у готового ролика", "OUTPUT_NOT_READY")
    video = await session.get(Video, output.video_id)
    if video is None or video.user_id != user.id:
        raise NotFound("Ролик не найден")
    video.structure_json = {**(video.structure_json or {}), "caption": payload.caption.strip()}
    await session.commit()
    return StudioOutputOut.of(output, caption=payload.caption.strip())


@router.get("/outputs/{output_id}/file")
async def output_file(output_id: int, user: CurrentUser, session: SessionDep) -> FileResponse:
    row = await _output(session, user, output_id)
    if row.status != StudioOutputStatus.ready or not row.output_path or not storage.exists(row.output_path):
        raise NotFound("Готовый файл не найден")
    return FileResponse(storage.path(row.output_path), media_type="video/mp4", filename=f"variant-{row.variant_number}.mp4", content_disposition_type="inline")


@router.get("/outputs/{output_id}/thumbnail")
async def output_thumbnail(output_id: int, user: CurrentUser, session: SessionDep) -> FileResponse:
    row = await _output(session, user, output_id)
    if not row.thumbnail_path or not storage.exists(row.thumbnail_path):
        raise NotFound("Миниатюра не найдена")
    return FileResponse(storage.path(row.thumbnail_path), media_type="image/jpeg")


@router.post("/outputs/download")
async def download_outputs(payload: OutputSelection, user: CurrentUser, session: SessionDep) -> FileResponse:
    rows = [await _output(session, user, output_id) for output_id in dict.fromkeys(payload.output_ids)]
    if any(row.status != StudioOutputStatus.ready or not row.output_path or not storage.exists(row.output_path) for row in rows):
        raise Conflict("Некоторые ролики ещё не готовы", "OUTPUT_NOT_READY")
    if sum(storage.path(row.output_path).stat().st_size for row in rows) > 2 * 1024**3:
        raise Invalid("Выберите меньше роликов: архив ограничен 2 ГБ", "ARCHIVE_TOO_LARGE")
    folder = storage.path("studio/temp")
    folder.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix="studio-download-", suffix=".zip", dir=folder, delete=False)
    archive_path = Path(handle.name)
    handle.close()
    def write_archive() -> None:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_STORED) as archive:
            for row in rows:
                archive.write(storage.path(row.output_path), arcname=f"variant-{row.id}.mp4")
    try:
        await asyncio.to_thread(write_archive)
    except BaseException:
        archive_path.unlink(missing_ok=True)
        raise
    return FileResponse(archive_path, media_type="application/zip", filename="studio-outputs.zip",
                        background=BackgroundTask(archive_path.unlink, missing_ok=True))


@router.post("/outputs/to-media", response_model=list[MediaAssetOut])
async def outputs_to_media(payload: OutputSelection, user: CurrentUser, session: SessionDep) -> list[MediaAssetOut]:
    rows = [await _output(session, user, output_id) for output_id in dict.fromkeys(payload.output_ids)]
    if any(row.status != StudioOutputStatus.ready or not row.output_path or not storage.exists(row.output_path) for row in rows):
        raise Conflict("Некоторые ролики ещё не готовы", "OUTPUT_NOT_READY")
    created = []
    written = []
    try:
        for row in rows:
            await session.execute(select(StudioOutput.id).where(StudioOutput.id==row.id).with_for_update())
            existing=await session.scalar(select(MediaAsset).where(MediaAsset.user_id==user.id,
                MediaAsset.metadata_json['studioOutputId'].as_integer()==row.id).limit(1))
            if existing and existing.status==StudioAssetStatus.ready and storage.exists(existing.source_path):
                created.append(existing)
                continue
            key = new_key(user.id, f"variant-{row.id}.mp4", prefix=ASSET_BUCKET)
            path = storage.path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.copyfile, storage.path(row.output_path), path)
            media = await ff.probe(path)
            asset = MediaAsset(user_id=user.id, type=StudioAssetType.video, source_path=key,
                filename=f"variant-{row.id}.mp4", mime_type="video/mp4", size_bytes=path.stat().st_size,
                duration_ms=round(media.duration * 1000), width=media.width, height=media.height, fps=media.fps,
                metadata_json={"studioOutputId": row.id}, tags_json=[], status=StudioAssetStatus.ready)
            session.add(asset)
            created.append(asset)
            written.append(asset)
        await session.commit()
    except BaseException:
        await session.rollback()
        for asset in written:
            storage.delete(asset.source_path)
        raise
    return [MediaAssetOut.of(asset) for asset in created]


@router.post("/outputs/{output_id}/approve", response_model=StudioOutputOut)
async def approve_output(output_id: int, user: CurrentUser, session: SessionDep) -> StudioOutputOut:
    row = await _output(session, user, output_id)
    if row.status != StudioOutputStatus.ready:
        raise Conflict("Сначала дождитесь генерации", "OUTPUT_NOT_READY")
    creative = (row.metadata_json or {}).get("creative") or {}
    if creative.get("variationMode") and row.kind == "preview":
        from app.services.creative_diversity import assert_renderable
        job = await _media_job(session,user,creative["analysisJobId"])
        plans = (job.result_json or {}).get("plans",[])
        current = next((p for p in plans if p["index"] == creative["index"]),None)
        if not current or current.get("version",1) != creative.get("version",1):
            raise Conflict("Монтаж изменён. Создайте новое превью", "CREATIVE_PREVIEW_STALE")
        try:
            assert_renderable(current,plans,float((job.payload_json or {}).get("similarityThreshold",75)))
        except ValueError as exc:
            raise Invalid(str(exc),"CREATIVE_DIVERSITY_REQUIRED") from exc
    row.approved = True
    if row.kind == "preview" and creative.get("variantId"):
        variant = await session.get(CreativeVariant, _uuid(creative["variantId"]))
        if variant and variant.user_id == user.id and variant.preview_output_id == row.id:
            variant.status = "approved"
    await session.commit()
    return StudioOutputOut.of(row)


@router.post("/outputs/{output_id}/retry", response_model=StudioOutputOut)
async def retry_output(output_id: int, user: CurrentUser, session: SessionDep) -> StudioOutputOut:
    row = await _output(session, user, output_id)
    if row.status not in {StudioOutputStatus.failed, StudioOutputStatus.cancelled}:
        raise Conflict("Повторить можно только неудачный или отменённый вариант", "OUTPUT_NOT_RETRYABLE")
    project = await session.get(StudioProject, row.project_id)
    from app.services.studio_render import validate_project
    if not (row.metadata_json or {}).get("smartCut") and not (row.metadata_json or {}).get("creative"):
        await validate_project(session, project)
    if row.status == StudioOutputStatus.failed:
        project.failed_count = max(0, project.failed_count - 1)
    project.status = StudioProjectStatus.processing
    row.status, row.progress, row.error_message = StudioOutputStatus.queued, 0, None
    await session.commit()
    await enqueue("studio_generation", output_id=row.id)
    return StudioOutputOut.of(row)


@router.post("/outputs/{output_id}/regenerate", response_model=StudioOutputOut)
async def regenerate_output(output_id: int, user: CurrentUser, session: SessionDep) -> StudioOutputOut:
    row = await _output(session, user, output_id)
    project = await _project(session, user, str(row.project_id))
    if (row.metadata_json or {}).get("smartCut") or (row.metadata_json or {}).get("creative"):
        await session.execute(select(StudioProject.id).where(StudioProject.id == project.id).with_for_update())
        await session.refresh(project)
        last = await session.scalar(select(func.max(StudioOutput.variant_number)).where(StudioOutput.project_id == project.id)) or 0
        clone = StudioOutput(project_id=project.id, variant_number=last + 1, kind="final",
                             generation_seed=secrets.randbits(63), metadata_json=row.metadata_json)
        session.add(clone)
        project.output_count += 1
        project.status = StudioProjectStatus.processing
        await session.commit()
        await enqueue("studio_generation", output_id=clone.id)
        return StudioOutputOut.of(clone)
    return (await _queue_outputs(project, 1, row.kind, session))[0]


@router.post("/projects/{project_id}/retry-failed", response_model=list[StudioOutputOut])
async def retry_failed_outputs(project_id: str, user: CurrentUser, session: SessionDep) -> list[StudioOutputOut]:
    project = await _project(session, user, project_id)
    from app.services.studio_render import validate_project
    rows = list(await session.scalars(select(StudioOutput).where(
        StudioOutput.project_id == project.id, StudioOutput.status == StudioOutputStatus.failed)))
    if any(not (row.metadata_json or {}).get("smartCut") and not (row.metadata_json or {}).get("creative") for row in rows):
        await validate_project(session, project)
    for row in rows:
        row.status, row.progress, row.error_message = StudioOutputStatus.queued, 0, None
    project.failed_count = 0
    if rows:
        project.status = StudioProjectStatus.processing
    await session.commit()
    for row in rows:
        await enqueue("studio_generation", output_id=row.id)
    return [StudioOutputOut.of(row) for row in rows]


@router.delete("/outputs/{output_id}", status_code=204)
async def delete_output(output_id: int, user: CurrentUser, session: SessionDep) -> Response:
    row = await _output(session, user, output_id)
    await delete_studio_output(session, row)
    return Response(status_code=204)


def _family(suffix: str) -> str | None:
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    return None


def _valid_type(family: str, asset_type: StudioAssetType) -> bool:
    return asset_type.value in {
        "video": {"video"},
        "image": {"image", "logo", "banner"},
        "audio": {"audio", "music", "voiceover"},
    }[family]


@router.post("/assets/upload", response_model=MediaAssetOut, status_code=status.HTTP_201_CREATED)
async def upload_asset(
    user: CurrentUser, session: SessionDep, file: UploadFile = File(...),
    asset_type: StudioAssetType | None = Form(None, alias="type"),
    project_id: str | None = Form(None, alias="projectId"),
) -> MediaAssetOut:
    return await create_uploaded_asset(user, session, file, asset_type, project_id)


async def create_uploaded_asset(
    user: CurrentUser, session: SessionDep, file: UploadFile,
    asset_type: StudioAssetType | None = None, project_id: str | None = None,
    *, limit_bytes: int | None = None,
    receipt: IntegrationUploadReceipt | None = None,
) -> MediaAssetOut:
    filename = Path(file.filename or "").name[:255]
    suffix = Path(filename).suffix.lower()
    family = _family(suffix)
    if family is None:
        raise Invalid("Поддерживаются MP4, MOV, AVI, WebM, JPG, PNG, WebP, MP3 и WAV", "UNSUPPORTED_FORMAT")
    chosen_type = asset_type or StudioAssetType(family)
    if not _valid_type(family, chosen_type):
        raise Invalid("Тип файла не соответствует его формату", "INVALID_ASSET_TYPE")
    project = await _project(session, user, project_id) if project_id else None
    options = analysis_options(project)
    linked_project_id = project.id if project else None
    limit = min(settings.max_upload_mb * 1024 * 1024, limit_bytes) if limit_bytes is not None else settings.max_upload_mb * 1024 * 1024
    if limit < 1:
        raise Invalid("Лимит загрузки исчерпан", "UPLOAD_LIMIT_REACHED")
    if file.size and file.size > limit:
        raise Invalid(f"Файл больше допустимого размера ({limit} байт)", "FILE_TOO_LARGE")
    job = ImportJob(user_id=user.id, project_id=linked_project_id,
                    source_type=ImportSourceType.local_upload, original_filename=filename,
                    source_metadata_json={}, status=ImportStatus.uploading,
                    progress=None, bytes_total=file.size, bytes_downloaded=0,
                    started_at=utcnow())
    session.add(job)
    await session.commit()
    key = new_key(user.id, filename, prefix=ASSET_BUCKET)
    try:
        size_bytes = await asyncio.to_thread(save_limited, file.file, key, limit)
        job.status = ImportStatus.validating
        job.bytes_downloaded = size_bytes
        await session.commit()
        details = await media_details(storage.path(key), filename, family)
        if family == "video" and options["scenes"]:
            details["metadata_json"]["sceneDetectionStatus"] = "processing"
        asset = MediaAsset(
            user_id=user.id, type=chosen_type, source_path=key, filename=filename,
            size_bytes=size_bytes, tags_json=[], status=StudioAssetStatus.ready, **details,
        )
        session.add(asset)
        await session.flush()
        if options["thumbnail"]:
            await create_thumbnail(asset)
        if project:
            next_position = await session.scalar(
                select(func.max(StudioProjectAsset.position))
                .where(StudioProjectAsset.project_id == project.id)
            )
            session.add(StudioProjectAsset(
                project_id=project.id, asset_id=asset.id,
                position=(next_position if next_position is not None else -1) + 1,
            ))
            project.updated_at = utcnow()
        job.media_asset_id = asset.id
        job.status = ImportStatus.ready
        job.progress = 100
        job.bytes_total = size_bytes
        job.finished_at = utcnow()
        if receipt is not None:
            receipt.asset_id = asset.id
            receipt.size_bytes = size_bytes
            receipt.status = "ready"
            receipt.finished_at = utcnow()
        await session.commit()
        await enqueue_auto_analysis(asset, options)
        return MediaAssetOut.of(asset, 1 if project else 0)
    except BaseException as exc:
        await session.rollback()
        storage.delete(key)
        failed = await session.get(ImportJob, job.id)
        if failed is not None and failed.status != ImportStatus.ready:
            failed.status = ImportStatus.failed
            failed.error_code = exc.code if isinstance(exc, ImportDownloadError) else "FILE_TOO_LARGE" if isinstance(exc, TooLarge) else "UPLOAD_FAILED"
            failed.error_message = str(exc) if isinstance(exc, ImportDownloadError) else "Файл больше допустимого размера" if isinstance(exc, TooLarge) else "Не удалось загрузить файл"
            failed.finished_at = utcnow()
            await session.commit()
        if isinstance(exc, ImportDownloadError):
            raise Invalid(str(exc), exc.code) from None
        if isinstance(exc, TooLarge):
            raise Invalid(f"Файл больше допустимого размера ({limit} байт)", "FILE_TOO_LARGE") from None
        raise


@router.get("/assets", response_model=list[MediaAssetOut])
async def list_assets(
    user: CurrentUser, session: SessionDep,
    asset_type: StudioAssetType | None = Query(None, alias="type"),
    project_id: str | None = Query(None, alias="projectId"),
    search: str = Query("", max_length=200),
) -> list[MediaAssetOut]:
    query = select(MediaAsset).where(MediaAsset.user_id == user.id)
    if asset_type:
        query = query.where(MediaAsset.type == asset_type)
    if project_id:
        project = await _project(session, user, project_id)
        query = query.join(StudioProjectAsset, StudioProjectAsset.asset_id == MediaAsset.id)
        query = query.where(StudioProjectAsset.project_id == project.id)
    if search.strip():
        query = query.where(MediaAsset.filename.ilike(f"%{search.strip()}%"))
    assets = list(await session.scalars(query.order_by(MediaAsset.created_at.desc())))
    assets=[asset for asset in assets if not (asset.metadata_json or {}).get('quarantine')]
    counts = dict((await session.execute(select(StudioProjectAsset.asset_id, func.count())
                  .where(StudioProjectAsset.asset_id.in_([asset.id for asset in assets]))
                  .group_by(StudioProjectAsset.asset_id))).all()) if assets else {}
    return [MediaAssetOut.of(asset, counts.get(asset.id, 0)) for asset in assets]


@router.get("/assets/{asset_id}", response_model=MediaAssetOut)
async def get_asset(asset_id: str, user: CurrentUser, session: SessionDep) -> MediaAssetOut:
    asset = await _asset(session, user, asset_id)
    count = await session.scalar(select(func.count()).select_from(StudioProjectAsset).where(
        StudioProjectAsset.asset_id == asset.id)) or 0
    return MediaAssetOut.of(asset, count)


@router.patch("/assets/{asset_id}", response_model=MediaAssetOut)
async def patch_asset(
    asset_id: str, payload: MediaAssetPatch, user: CurrentUser, session: SessionDep,
) -> MediaAssetOut:
    asset = await _asset(session, user, asset_id)
    if payload.type is not None:
        family = _family(Path(asset.filename).suffix.lower())
        if not family or not _valid_type(family, payload.type):
            raise Invalid("Тип файла не соответствует его формату", "INVALID_ASSET_TYPE")
        asset.type = payload.type
    if payload.tags is not None:
        tags = [tag.strip() for tag in payload.tags]
        if any(not tag or len(tag) > 40 for tag in tags):
            raise Invalid("Тег должен содержать от 1 до 40 символов")
        if len({tag.casefold() for tag in tags}) != len(tags):
            raise Invalid("Теги не должны повторяться")
        asset.tags_json = tags
    await session.commit()
    count = await session.scalar(select(func.count()).select_from(StudioProjectAsset).where(
        StudioProjectAsset.asset_id == asset.id)) or 0
    return MediaAssetOut.of(asset, count)


@router.get("/assets/{asset_id}/file")
async def asset_file(asset_id: str, user: CurrentUser, session: SessionDep) -> FileResponse:
    asset = await _asset(session, user, asset_id)
    if not storage.exists(asset.source_path):
        raise NotFound("Файл медиатеки отсутствует в хранилище")
    return FileResponse(
        storage.path(asset.source_path), media_type=asset.mime_type,
        filename=asset.filename, content_disposition_type="inline",
    )


@router.get("/assets/{asset_id}/thumbnail")
async def asset_thumbnail(asset_id: str, user: CurrentUser, session: SessionDep) -> FileResponse:
    asset = await _asset(session, user, asset_id)
    key = (asset.metadata_json or {}).get("thumbnailPath")
    if not key or not storage.exists(key):
        raise NotFound("Превью файла ещё не готово")
    return FileResponse(storage.path(key), media_type="image/jpeg")


@router.delete("/assets/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset(asset_id: str, user: CurrentUser, session: SessionDep) -> Response:
    asset = await _asset(session, user, asset_id)
    if await session.scalar(select(Account.id).where(
        Account.user_id == user.id, Account.avatar_asset_id == asset.id,
    ).limit(1)):
        raise Conflict("Изображение используется как аватар аккаунта", "ASSET_IN_USE")
    if await session.scalar(
        select(StudioProjectAsset.project_id)
        .where(StudioProjectAsset.asset_id == asset.id).limit(1)
    ):
        raise Conflict("Сначала уберите файл из проектов", "ASSET_IN_USE")
    key = asset.source_path
    thumbnail = (asset.metadata_json or {}).get("thumbnailPath")
    await session.delete(asset)
    await session.commit()
    storage.delete(key)
    if thumbnail:
        storage.delete(thumbnail)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/assets/{asset_id}/detect-scenes", status_code=202)
async def request_scenes(asset_id: str, user: CurrentUser, session: SessionDep) -> dict:
    asset = await _asset(session, user, asset_id)
    if asset.type != StudioAssetType.video:
        raise Invalid("Определение сцен доступно только для видео")
    asset.metadata_json = {**(asset.metadata_json or {}), "sceneDetectionStatus": "processing"}
    await session.commit()
    await enqueue("studio_scene_detection", asset_id=str(asset.id))
    return {"status": "processing"}


@router.get("/assets/{asset_id}/scenes")
async def get_scenes(asset_id: str, user: CurrentUser, session: SessionDep) -> dict:
    asset = await _asset(session, user, asset_id)
    row = await session.get(SceneDetectionResult, asset.id)
    return {"status": (asset.metadata_json or {}).get("sceneDetectionStatus", "ready" if row else "idle"),
            "scenes": row.scenes_json if row else []}


@router.post("/assets/{asset_id}/transcribe", response_model=StudioMediaJobOut, status_code=202)
async def transcribe_asset(asset_id: str, user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    asset = await _asset(session, user, asset_id)
    if asset.type not in {StudioAssetType.video, StudioAssetType.audio, StudioAssetType.voiceover}:
        raise Invalid("Расшифровка доступна только для видео и аудио")
    job = StudioMediaJob(user_id=user.id, asset_id=asset.id, kind="transcript", status="queued",
                         payload_json={}, result_json={})
    session.add(job)
    await session.commit()
    await enqueue("studio_media", job_id=str(job.id))
    return StudioMediaJobOut.of(job)


@router.post("/projects/{project_id}/voiceover", response_model=StudioMediaJobOut, status_code=202)
async def generate_voiceover(project_id: str, payload: VoiceoverRequest,
                             user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    project = await _project(session, user, project_id)
    job = StudioMediaJob(user_id=user.id, project_id=project.id, kind="voiceover", status="queued",
                         payload_json=payload.model_dump(by_alias=True), result_json={})
    session.add(job)
    await session.commit()
    await enqueue("studio_media", job_id=str(job.id))
    return StudioMediaJobOut.of(job)


@router.get("/jobs/{job_id}", response_model=StudioMediaJobOut)
async def get_media_job(job_id: str, user: CurrentUser, session: SessionDep) -> StudioMediaJobOut:
    return StudioMediaJobOut.of(await _media_job(session, user, job_id))


@router.get("/jobs/{job_id}/file")
async def media_job_file(job_id: str, user: CurrentUser, session: SessionDep) -> FileResponse:
    job = await _media_job(session, user, job_id)
    if job.status != "ready" or not job.output_path or not storage.exists(job.output_path):
        raise NotFound("Аудиофайл не найден")
    return FileResponse(storage.path(job.output_path), media_type="audio/mpeg", content_disposition_type="inline")
