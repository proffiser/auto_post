"""Studio render jobs. The old composer and the Studio queue share one render slot."""

import asyncio
import random
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from loguru import logger
from sqlalchemy import func, select, update

from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import (
    CreativeVariant, MediaAsset, SceneDetectionResult, StudioAssetStatus, StudioAssetType, StudioOutput,
    StudioOutputStatus, StudioProject, StudioProjectAsset, StudioProjectStatus,
    Video, VideoRecipe, VideoStatus,
)
from app.services import ffmpeg as ff
from app.services import composer
from app.services.composer import ComposeError, Fragment, process_base
from app.services.image_overlays import Asset as ImageAsset
from app.services.storage import storage
from app.services.studio_publishing import episode_caption, output_structure, publication_rules
from app.services.tasks import enqueue, task, выполняется
from app.services.video_processing import montage_slot


def _settings(project: StudioProject, recipe: VideoRecipe | None) -> dict:
    saved = project.settings_json or {}
    if not recipe:
        return saved
    return {
        "blocks": saved.get("blocks", (recipe.structure_json or {}).get("blocks", [])),
        "audio": saved.get("audio", recipe.audio_json or {}),
        "overlays": saved.get("overlays", (recipe.banner_json or {}).get("overlays", [])),
        "output": saved.get("output", recipe.output_json or {}),
        "randomization": saved.get("randomization", recipe.randomization_json or {}),
        **saved,
    }


async def _sources(session, project: StudioProject) -> list[MediaAsset]:
    rows = await session.scalars(
        select(MediaAsset).join(StudioProjectAsset, StudioProjectAsset.asset_id == MediaAsset.id)
        .where(StudioProjectAsset.project_id == project.id).order_by(StudioProjectAsset.position)
    )
    return list(rows)


def _number(raw, default: float) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _pool(block: dict, assets: list[MediaAsset]) -> list[MediaAsset]:
    videos = [asset for asset in assets if asset.type == StudioAssetType.video]
    ids = block.get("sourceIds") or block.get("source_ids") or []
    if ids:
        return [asset for asset in videos if str(asset.id) in ids]
    tag = block.get("sourcePool") or block.get("source_pool")
    return [asset for asset in videos if tag in (asset.tags_json or [])] if tag else videos


def _validate(settings: dict, assets: list[MediaAsset]) -> None:
    from app.services.studio_uniquizer import read_settings
    unique = read_settings(settings)
    rules = publication_rules(settings)
    blocks = settings.get("blocks") or []
    if not isinstance(blocks, list) or not blocks:
        raise Invalid("Добавьте хотя бы один видеоблок", "NO_VIDEO_BLOCK")
    duration = 0.0
    for block in blocks:
        if not isinstance(block, dict) or block.get("type", "video") != "video":
            raise Invalid("Поддерживаются только видеоблоки", "INVALID_BLOCK")
        choices = _pool(block, assets)
        if not choices:
            raise Invalid(f"Для блока «{block.get('name', 'Видео')}» нет исходников", "NO_SOURCE")
        minimum = _number(block.get("durationMin", block.get("duration_min")), 3)
        maximum = _number(block.get("durationMax", block.get("duration_max")), minimum)
        limit=300 if settings.get('sourcePreparation') and settings.get('workflowVersion') else 90
        if minimum < 0.2 or maximum < minimum or maximum > limit:
            raise Invalid("Проверьте длительность блоков", "INVALID_DURATION")
        if not any((asset.duration_ms or 0) / 1000 >= minimum for asset in choices):
            raise Invalid(f"Исходники слишком короткие для блока «{block.get('name', 'Видео')}»", "SOURCE_TOO_SHORT")
        duration += minimum
        if block.get("trimStart") is not None and _number(block.get("trimStart"), 0) < 0:
            raise Invalid("Начало обрезки не может быть отрицательным", "INVALID_TRIM")
    limit=300 if settings.get('sourcePreparation') and settings.get('workflowVersion') else 90
    if duration / unique.speed > limit:
        raise Invalid(f"Суммарная длительность материалов больше {limit} секунд", "INVALID_DURATION")
    if duration / unique.speed < rules["minDurationSec"]:
        raise Invalid(
            f"Минимальная длительность блоков меньше обязательных {rules['minDurationSec']:g} секунд",
            "VIDEO_TOO_SHORT_FOR_CAMPAIGN",
        )
    if settings.get("uniquization") and duration / unique.speed < 3:
        raise Invalid("После изменения скорости ролик будет короче 3 секунд", "INVALID_DURATION")
    if settings.get("uniquization") and sum(_number(block.get("durationMax"), 3) for block in blocks) / unique.speed > 90:
        raise Invalid("После изменения скорости ролик будет длиннее 90 секунд", "INVALID_DURATION")
    asset_ids = {str(a.id) for a in assets}
    for item in settings.get("overlays") or []:
        if item.get("type") == "image":
            chosen = item.get("assetIds") or [item.get("assetId")]
            if not chosen or any(value not in asset_ids for value in chosen):
                raise Invalid("Рекламный баннер отсутствует среди исходников", "BANNER_MISSING")
    audio = settings.get("audio") or {}
    if audio.get("musicAssetId") and audio["musicAssetId"] not in asset_ids:
        raise Invalid("Музыкальный файл отсутствует среди исходников", "AUDIO_MISSING")
    if audio.get("voiceoverEnabled"):
        cached_voice = audio.get("voiceoverAssetId")
        if cached_voice and not any(str(asset.id) == cached_voice and asset.type == StudioAssetType.voiceover
                                    for asset in assets):
            raise Invalid("Сохранённая озвучка не найдена среди исходников", "VOICEOVER_ASSET_MISSING")
        if not cached_voice and not str(audio.get("voiceoverText") or "").strip():
            raise Invalid("Введите текст озвучки на шаге «Аудио» или отключите озвучку", "VOICEOVER_TEXT_REQUIRED")


async def validate_project(session, project: StudioProject) -> None:
    recipe = await session.get(VideoRecipe, project.recipe_id) if project.recipe_id else None
    _validate(_settings(project, recipe), await _sources(session, project))


async def validation_report(session, project: StudioProject) -> dict:
    recipe = await session.get(VideoRecipe, project.recipe_id) if project.recipe_id else None
    settings = _settings(project, recipe)
    assets = await _sources(session, project)
    errors: list[str] = []
    warnings: list[str] = []
    try:
        _validate(settings, assets)
    except Invalid as exc:
        errors.append(exc.detail)
    videos = [asset for asset in assets if asset.type == StudioAssetType.video]
    blocks = settings.get("blocks") or []
    scene_options = 0
    if blocks and all(isinstance(block, dict)
                      and block.get("sceneDetection", block.get("scene_detection", False))
                      and block.get("allowReuse") is not False for block in blocks):
        shortest = min(_number(block.get("durationMin", block.get("duration_min")), 3)
                       for block in blocks if isinstance(block, dict))
        for asset in videos:
            detected = await session.get(SceneDetectionResult, asset.id)
            if detected:
                scene_options += sum(_number(scene.get("duration"), 0) >= shortest + 0.25
                                     for scene in detected.scenes_json)
    if max(len(videos), scene_options) < max(2, len(blocks)):
        warnings.append("Исходников мало — варианты могут повторяться")
    duration = sum(_number(block.get("durationMax", block.get("duration_max")), 3)
                   for block in settings.get("blocks") or [] if isinstance(block, dict))
    audio = settings.get("audio") or {}
    if audio.get("voiceoverEnabled") and len(str(audio.get("voiceoverText") or "").split()) / 2.5 > duration:
        warnings.append("Озвучка может оказаться длиннее ролика")
    music = next((asset for asset in assets if str(asset.id) == audio.get("musicAssetId")), None)
    if music and (music.duration_ms or 0) / 1000 < duration:
        warnings.append("Музыка короче ролика и будет зациклена")
    if audio.get("subtitlesEnabled") and any(item.get("zone", "").startswith("bottom") and not item.get("safeZone", True)
                                              for item in settings.get("overlays") or []):
        warnings.append("Баннер может пересекаться с субтитрами")
    if (settings.get("output") or {}).get("count", 1) > 100:
        warnings.append("Большая партия может выполняться несколько часов")
    return {"errors": errors, "warnings": warnings}


def _choose_scene(asset: MediaAsset, scenes: list[dict], length: float, rng: random.Random,
                  used: set[float], variant_number: int, slot_index: int, project_seed: int) -> float:
    safe = [scene for scene in scenes if _number(scene.get("duration"), 0) >= length + 0.25]
    if safe:
        if variant_number > 0:
            ordered = safe[:]
            random.Random(project_seed ^ ((slot_index + 1) * 0x9E3779B97F4A7C15)).shuffle(ordered)
            offset = (variant_number - 1) % len(ordered)
            ordered = ordered[offset:] + ordered[:offset]
            selected = next((scene for scene in ordered if _number(scene.get("start"), 0) not in used), ordered[0])
        else:
            available = [scene for scene in safe if _number(scene.get("start"), 0) not in used]
            selected = rng.choice(available or safe)
        used.add(_number(selected.get("start"), 0))
        start = _number(selected.get("start"), 0) + 0.12
        end = _number(selected.get("end"), start + length) - length - 0.12
        return rng.uniform(start, max(start, end))
    return rng.uniform(0, max(0, (asset.duration_ms or 0) / 1000 - length))


async def _plan(session, settings: dict, assets: list[MediaAsset], seed: int,
                variant_number: int = 0, project_seed: int = 0) -> tuple[list[tuple[MediaAsset, Fragment]], list[dict]]:
    rng = random.Random(seed)
    plan = []
    metadata = []
    used_assets: set[uuid.UUID] = set()
    used_scenes: dict[uuid.UUID, set[float]] = {}
    for index, block in enumerate(settings["blocks"]):
        minimum = _number(block.get("durationMin", block.get("duration_min")), 3)
        maximum = _number(block.get("durationMax", block.get("duration_max")), minimum)
        choices = [a for a in _pool(block, assets) if (a.duration_ms or 0) / 1000 >= minimum]
        if block.get("allowReuse") is False:
            choices = [a for a in choices if a.id not in used_assets]
        if not choices:
            raise ComposeError("Недостаточно исходников для указанной структуры")
        asset = rng.choice(choices)
        used_assets.add(asset.id)
        length = min(rng.uniform(minimum, maximum), (asset.duration_ms or 0) / 1000)
        if block.get("trimStart") is not None and not block.get("randomFragment", False):
            start = _number(block.get("trimStart"), 0)
        elif block.get("randomFragment", block.get("random_fragment", True)) is False:
            start = 0.0
        else:
            result = await session.get(SceneDetectionResult, asset.id) if block.get("sceneDetection", block.get("scene_detection")) else None
            start = _choose_scene(asset, result.scenes_json if result else [], length, rng,
                                  used_scenes.setdefault(asset.id, set()), variant_number, index, project_seed)
        if start + length > (asset.duration_ms or 0) / 1000 + 0.05:
            raise ComposeError(f"Блок «{block.get('name', 'Видео')}» выходит за пределы исходника")
        fragment = Fragment(index=index, source_start=start, source_end=start + length,
                            path=Path(), dissolve_before=block.get("transition") == "dissolve")
        plan.append((asset, fragment))
        metadata.append({"assetId": str(asset.id), "start": round(start, 3), "duration": round(length, 3)})
    return plan, metadata


def _overlays(settings: dict, assets: list[MediaAsset], duration: float, seed: int, cuts: list[float] | None = None) -> list[dict]:
    rng = random.Random(seed + 1)
    result = []
    known = {str(asset.id): asset for asset in assets}
    for item in settings.get("overlays") or []:
        overlay = dict(item)
        pool = overlay.get("assetIds") or []
        if overlay.get("type") == "image" and pool:
            candidates = [value for value in pool if value in known]
            weights = overlay.get("weights") or {}
            if candidates:
                overlay["assetId"] = rng.choices(candidates, weights=[max(0, _number(weights.get(v), 1)) for v in candidates])[0]
        if overlay.get("type") == "image" and known.get(overlay.get("assetId"), None) is None:
            continue
        if overlay.get("randomizeTime"):
            shift = rng.uniform(-1.5, 1.5)
            overlay["startSec"] = max(0, _number(overlay.get("startSec"), 0) + shift)
            overlay["endSec"] = min(duration, _number(overlay.get("endSec"), duration) + shift)
        if overlay.get("safeZone", True) and overlay.get("zone") in {"bottom", "bottom-center", "bottom-right", "bottom-left"}:
            overlay["zone"] = "top-center"
        if overlay.get("sceneAware"):
            start = _number(overlay.get("startSec"), 0)
            end = _number(overlay.get("endSec"), duration)
            for cut in cuts or []:
                if abs(start - cut) < 0.3:
                    start = min(duration, cut + 0.35)
                if abs(end - cut) < 0.3:
                    end = max(start + 0.2, cut - 0.35)
            overlay["startSec"], overlay["endSec"] = start, min(duration, end)
        result.append(overlay)
    return result


async def _save_progress(output_id: int, value: int) -> None:
    async with SessionMaker() as session:
        await session.execute(update(StudioOutput).where(StudioOutput.id == output_id).values(progress=value))
        await session.commit()


def _stage_progress(output_id: int, start: int, end: int):
    last = start - 1
    async def update_progress(ratio: float):
        nonlocal last
        value = start + round((end - start) * ratio)
        if value > last:
            await _save_progress(output_id, value)
            last = value
    return update_progress


async def _creative_status(session, output: StudioOutput, status: str) -> None:
    creative = (output.metadata_json or {}).get("creative") or {}
    raw_id = creative.get("variantId")
    if not raw_id:
        return
    try:
        variant = await session.get(CreativeVariant, uuid.UUID(raw_id))
    except (ValueError, TypeError):
        return
    if variant and variant.status != "rejected" and ((output.kind == "preview" and variant.preview_output_id == output.id) or
                    (output.kind == "final" and variant.output_id == output.id)):
        variant.status = status


from app.services.resource_processing import render_guard


@render_guard
async def _render_one(output_id: int) -> None:
    async with SessionMaker() as session:
        output = await session.get(StudioOutput, output_id,with_for_update=True)
        if not output or output.status != StudioOutputStatus.queued:
            return
        project = await session.get(StudioProject, output.project_id)
        if (project.settings_json or {}).get("queue_paused"):
            return
        recipe = await session.get(VideoRecipe, project.recipe_id) if project.recipe_id else None
        settings = _settings(project, recipe)
        assets = await _sources(session, project)
        clip = (output.metadata_json or {}).get("smartCut")
        creative = (output.metadata_json or {}).get("creative")
        render_spans=(creative or {}).get('segments',[])
        if creative and creative.get('autopilotVersion')==2:
            from app.services.creative_audio import merge_contiguous_spans
            render_spans=merge_contiguous_spans(render_spans,ignore_crop=creative.get('fitMode','contain')=='contain' and not creative.get('autoReframe'))
        fit_mode = (clip or creative or {}).get("fitMode") if (clip or creative) else (settings.get("output") or {}).get("fitMode")
        if fit_mode not in {"contain", "cover"}:
            fit_mode = "contain"
        if creative:
            from app.services.creative_factory import validate_plan

            asset = next((item for item in assets if str(item.id) == creative.get("assetId")
                          and item.type == StudioAssetType.video), None)
            if asset is None:
                raise ComposeError("Исходник креатива больше не доступен")
            if (project.settings_json or {}).get("creativeFlowId"):
                from app.db.auto_creative_models import CreativeFlow, FlowSource
                from app.services.auto_creatives import usable_source
                flow = await session.get(CreativeFlow, uuid.UUID(project.settings_json["creativeFlowId"]))
                linked = await session.scalar(select(FlowSource).where(
                    FlowSource.creative_flow_id == flow.id, FlowSource.asset_id == asset.id)) if flow else None
                if not flow or flow.user_id != project.user_id or not linked:
                    raise ComposeError("Исходник не разрешён в этом автопотоке")
                from types import SimpleNamespace
                await usable_source(session, flow, SimpleNamespace(source_id=linked.id))
            try:
                validate_plan(creative, (asset.duration_ms or 0) / 1000,
                              max(10, (creative.get("campaignRules") or {}).get("minDurationSec", 15)))
            except (ValueError, KeyError, TypeError) as exc:
                raise ComposeError("Некорректный план креатива") from exc
            plan = []
            segments = []
            for index, span in enumerate(render_spans):
                start, end = float(span["start"]), float(span["end"])
                plan.append((asset, Fragment(index=index, source_start=start, source_end=end,
                                             path=Path(), dissolve_before=False)))
                segments.append({"assetId": str(asset.id), "start": start, "duration": round(end - start, 3)})
            duration = sum(fragment.source_end - fragment.source_start for _, fragment in plan)
            original_overlays = settings.get("overlays") or []
            original_unique = settings.get("uniquization")
            if creative.get('autopilotVersion')==2:original_unique=None
            from app.services.creative_banners import banner_overlays, validate_plan_banner
            await validate_plan_banner(session,project.user_id,creative)
            banners = banner_overlays(creative,original_overlays,duration)
            editor=creative.get('studioEditorSettings') or {}
            overlays = banners+list(editor.get('overlays',[]))
            if creative.get("hookText"):
                overlays.append({"type": "corner", "text": creative["hookText"], "zone": creative.get('hookZone','top-center'),
                                 "startSec": 0, "endSec": creative.get('teaserDuration') or min(3, duration), "safeZone": True})
            if creative.get('teaserDuration') and (creative.get('autopilotVersion')!=2 or creative.get('recapText')):
                at=float(creative['teaserDuration'])
                overlays.append({'type':'corner','text':'Как это было' if creative.get('language','').startswith('ru') else 'How it happened',
                    'zone':'top-center','startSec':at,'endSec':min(duration,at+.9),'safeZone':True})
            if creative.get("ctaText"):
                overlays.append({"type": "lower_third", "text": creative["ctaText"],
                                 "zone": creative.get('ctaZone','bottom-center'), "startSec": max(0, duration - 3),
                                 "endSec": duration, "safeZone": True})
            caption_style = {"MINIMAL": "Крупные белые", "BOLD": "Жёлтые с обводкой",
                             "BOXED": "Плашка снизу"}.get(creative.get("captionStyle"), "Крупные белые")
            settings = {"audio": {**(creative.get("flowAudio") or {}), "subtitlesEnabled": bool(creative.get("subtitles")) and creative.get("captionStyle") != "NONE",
                                  "subtitleSegments": creative.get("subtitleSegments") or [],
                                  "subtitlesStyle": caption_style,**editor.get('audio',{})},
                        "overlays": overlays, **({"uniquization":original_unique} if original_unique else {})}
        elif clip:
            asset = next((item for item in assets if str(item.id) == clip.get("assetId")
                          and item.type == StudioAssetType.video), None)
            start, end = _number(clip.get("start"), -1), _number(clip.get("end"), -1)
            if asset is None or start < 0 or not 10 <= end - start <= 90 or end > (asset.duration_ms or 0) / 1000 + 0.05:
                raise ComposeError("Исходник или границы эпизода больше недоступны")
            fragment = Fragment(index=0, source_start=start, source_end=end, path=Path(), dissolve_before=False)
            plan = [(asset, fragment)]
            segments = [{"assetId": str(asset.id), "start": start, "duration": round(end - start, 3)}]
            settings = {"audio": {"subtitlesEnabled": bool(clip.get("subtitles")),
                                  "subtitleSegments": clip.get("subtitleSegments") or [],
                                  "subtitlesStyle": (settings.get("audio") or {}).get("subtitlesStyle", "Крупные белые")},
                        "overlays": []}
        else:
            _validate(settings, assets)
            plan, segments = await _plan(session, settings, assets, output.generation_seed or 0,
                                         output.variant_number, project.id.int)
        output.status = StudioOutputStatus.processing
        output.progress = 1
        await session.commit()
        user_id, project_id = project.user_id, project.id
        name = project.name

    key = f"studio/outputs/{user_id}/{project_id}/{output_id}.mp4"
    thumbnail_key = f"studio/thumbnails/{user_id}/{project_id}/{output_id}.jpg"
    target = storage.path(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    storage.path("studio/temp").mkdir(parents=True, exist_ok=True)
    try:
        async with montage_slot():
            await _save_progress(output_id, 5)
            with ff.encoding_profile(preview=output.kind == "preview"), tempfile.TemporaryDirectory(prefix=f"studio-{output_id}-", dir=storage.path("studio/temp")) as temp:
                work = Path(temp)
                fragments = []
                for part, (asset, fragment) in enumerate(plan):
                    folder = work / f"part{fragment.index}"
                    folder.mkdir()
                    info = await ff.probe(storage.path(asset.source_path))
                    progress = _stage_progress(output_id, 5 + round(30 * part / len(plan)),
                                               5 + round(30 * (part + 1) / len(plan)))
                    with ff.progress_tracking(progress, fragment.source_end - fragment.source_start):
                        crop_x = (float(render_spans[part].get("cropX",.5))
                                  if creative and creative.get("autoReframe") else float(creative.get("cropX",.5)) if creative else .5)
                        await composer._cut_fragments(storage.path(asset.source_path), [fragment], folder,
                                                      has_audio=info.has_audio, fit_mode=fit_mode,
                                                      crop_x=crop_x,
                                                      full_frame_background=bool(creative and creative.get('fullFrameBackdrop')),
                                                      fade_in=bool(creative and part>0 and render_spans[part].get('transition')=='dissolve'),
                                                      fade_out=bool(creative and part+1<len(render_spans) and render_spans[part+1].get('transition')=='dissolve'),
                                                      audio_volume=0 if creative and creative.get('autopilotVersion')==2 else float(render_spans[part].get('originalAudioVolume',1)) if creative else 1)
                    fragments.append(fragment)
                await _save_progress(output_id, 35)
                merged = (await composer._demuxer_concat(fragments, work)
                          if creative and creative.get("variationMode") and len(fragments) > 1
                          else await composer._concat(fragments, work))
                duration=sum(item.duration for item in fragments)
                rendered_timeline=[{**span,'timelineStart':fragment.offset,'renderDuration':fragment.duration}
                    for span,fragment in zip(render_spans,fragments)] if creative else []
                audio = settings.get("audio") or {}
                cached_voice = audio.get("voiceoverAssetId") if audio.get("voiceoverEnabled") else None
                voice = next((storage.path(a.source_path) for a in assets if str(a.id) == cached_voice
                              and a.type == StudioAssetType.voiceover), None) if cached_voice else None
                if cached_voice and voice is None:
                    raise ComposeError("Сохранённая озвучка не найдена")
                if voice is None:
                    voice = await composer._make_voiceover(audio, work)
                if audio.get("voiceoverEnabled") and voice is None:
                    raise ComposeError("Не удалось создать озвучку")
                if voice is not None and not cached_voice and any([
                    _number(audio.get("speed"), 1) != 1, _number(audio.get("pitch"), 0) != 0,
                    _number(audio.get("volume"), 1) != 1,
                ]):
                    from app.services.studio_media import adjust_voice
                    voice = await adjust_voice(voice, work / "voice-adjusted.mp3", audio)
                if audio.get("subtitlesEnabled") and not audio.get("subtitleSegments") and voice is None and not composer.subtitles_available():
                    raise ComposeError("Для субтитров без озвучки нужен faster-whisper")
                manual_segments = audio.get("subtitleSegments") or []
                if creative and creative.get('autopilotVersion')==2 and audio.get('subtitlesEnabled'):
                    from app.services.creative_audio import project_words
                    if voice is not None:
                        from app.services.subtitles import source_timings
                        language=creative.get('language')
                        timings=await asyncio.to_thread(source_timings,voice,language=None if language in {'auto','any'} else language,allow_latin=True,strict=True)
                    else:timings=project_words(creative.get('sourceWords',[]),creative,rendered_timeline)
                    from app.services.subtitles import build_creative_ass
                    subtitles=build_creative_ass(timings,work/'subtitles.ass',creative.get('captionStyle','BOLD'),
                        hook_end=min(3,duration) if creative.get('hookText') else 0)
                elif audio.get("subtitlesEnabled") and manual_segments:
                    timings = []
                    for segment in manual_segments:
                        words = str(segment.get("text") or "").replace("{", "").replace("}", "").split()
                        start, end = _number(segment.get("start"), 0), _number(segment.get("end"), 0)
                        if end <= start or not words:
                            continue
                        step = (end - start) / len(words)
                        timings.extend({"word": word, "start": start + i * step, "end": start + (i + 1) * step}
                                       for i, word in enumerate(words))
                    if creative and creative.get("variationMode"):
                        from app.services.subtitles import build_creative_ass
                        subtitles = build_creative_ass(timings, work / "subtitles.ass", creative.get("captionStyle","BOLD"),
                            hook_end=min(3,duration) if creative.get("hookText") else 0)
                    else:
                        subtitles = composer.build_ass(timings, work / "subtitles.ass", audio.get("subtitlesStyle"))
                else:
                    subtitles = await composer._make_subtitles(audio, voice, merged, work)
                music_id = audio.get("musicAssetId")
                music = next((storage.path(a.source_path) for a in assets if str(a.id) == music_id and a.type in {StudioAssetType.music, StudioAssetType.audio}), None)
                if music is None:
                    music = composer._find_music(audio.get("musicTag"))
                if creative and creative.get('autopilotVersion')==2:
                    if not music_id:music=None
                    source_asset=next(a for a in assets if str(a.id)==creative['assetId'])
                    source_info=await ff.probe(storage.path(source_asset.source_path))
                    if source_info.has_audio or music_id:
                        from app.services.creative_audio import render_bed
                        background=music if music_id else None
                        if music_id and background is None:raise ComposeError('Выбранная музыка больше недоступна')
                        music=await render_bed(storage.path(source_asset.source_path),creative,rendered_timeline,work,
                            source_has_audio=source_info.has_audio,background=background,voiceover=voice is not None)
                        audio={**audio,'originalVolume':0,'musicVolume':1,'duckedMusicVolume':.12}
                duration = sum(item.duration for item in fragments)
                intermediate = work / "composed.mp4"
                with ff.progress_tracking(_stage_progress(output_id, 40, 75), duration):
                    await composer._render(merged=merged, fragments=fragments, structure={"scenes": []}, variables=None,
                        target=intermediate, workdir=work, voice_path=voice, music_path=music,
                        music_volume=_number(audio.get("musicVolume"), 0.3),
                        ducked_music_volume=_number(audio.get("duckedMusicVolume"), 0.12),
                        subtitles_path=subtitles, duration=duration,
                        **({"original_volume": _number(audio.get("originalVolume"), 0.15)} if "originalVolume" in audio else {}))
                await _save_progress(output_id, 75)
                cuts = [fragment.offset for fragment in fragments[1:]]
                overlays = _overlays(settings, assets, duration, output.generation_seed or 0, cuts)
                image_assets = {str(a.id): ImageAsset(path=storage.path(a.source_path), width=a.width or 0, height=a.height or 0)
                                for a in assets if a.type in {StudioAssetType.image, StudioAssetType.banner, StudioAssetType.logo}}
                with ff.progress_tracking(_stage_progress(output_id, 75, 89), duration):
                    await process_base(intermediate, target, work / "layers", structure={"overlays": overlays}, assets=image_assets)
                from app.services.studio_uniquizer import apply as apply_unique, read_settings as unique_settings
                unique = unique_settings(settings)
                with ff.progress_tracking(_stage_progress(output_id, 90, 94), duration / unique.speed):
                    transformed = await apply_unique(target, work / "unique.mp4", unique)
                if transformed != target:
                    transformed.replace(target)
                media = await ff.probe(target)
                minimum = (creative.get("campaignRules") or publication_rules(project.settings_json))["minDurationSec"] if creative else publication_rules(project.settings_json)["minDurationSec"]
                if media.duration < minimum:
                    raise ComposeError(f"Готовый ролик короче обязательных {minimum:g} секунд")
                if ff.validate_for_instagram(media):
                    raise ComposeError("Готовое видео не прошло проверку формата")
                if creative and creative.get("variationMode") and output.kind == "preview":
                    height=int((creative.get('designProfile') or {}).get('previewHeight',960)) if creative.get('autopilotVersion')==2 else 640
                    if height not in {640,960,1280}:raise ComposeError('Недопустимый размер превью')
                    width=height*9//16
                    preview_file = work / 'preview.mp4'
                    await ff.run([ff.ffmpeg_bin(),"-nostdin","-i",str(target),"-vf",f'scale={width}:{height}',
                                  *ff.ig_video_args(),*(['-crf','18','-preset','fast'] if creative.get('autopilotVersion')==2 else []),
                                  *ff.ig_audio_args(),"-movflags","+faststart","-y",str(preview_file)],
                                 timeout=300,what=f'превью {width}×{height}')
                    preview_file.replace(target)
                    media = await ff.probe(target)
                thumbnail = storage.path(thumbnail_key)
                thumbnail.parent.mkdir(parents=True, exist_ok=True)
                await ff.run([ff.ffmpeg_bin(), "-ss", "0", "-i", str(target), "-frames:v", "1", "-q:v", "3", "-y", str(thumbnail)],
                             timeout=60, what="миниатюра Студии")
                await _save_progress(output_id, 95)
        async with SessionMaker() as session:
            output = await session.get(StudioOutput, output_id)
            project = await session.get(StudioProject, project_id)
            rules = (creative.get("campaignRules") or publication_rules(project.settings_json)) if creative else publication_rules(project.settings_json)
            default_caption = rules["caption"]
            clip_caption = episode_caption(str((clip or creative or {}).get("text") or "")) if (clip or creative) and not default_caption else None
            video = Video(user_id=user_id, name=f"{name} #{output.variant_number}", description=project.description,
                          source_path=key, processed_path=key, source_filename=f"variant-{output.variant_number}.mp4",
                          source_size_mb=media.size_mb, duration_sec=media.duration, status=VideoStatus.ready,
                          progress=100, structure_json=(
                              {"studioOutputId": output.id,
                               "studioProjectId":str(project.id),
                               **({"creativeFlowId": project.settings_json["creativeFlowId"]} if (project.settings_json or {}).get("creativeFlowId") else {}),
                               "creativeVariantId": creative.get("variantId"),
                               "creativeReferenceId": creative.get("referenceId"),
                               "creativeDnaId": creative.get("creativeDnaId"),
                               "caption": rules["caption"] if clip_caption is None else clip_caption,
                               "requiredHashtags": rules["hashtags"],
                               "minDurationSec": rules["minDurationSec"]}
                              if creative else output_structure(project.settings_json, output.id,
                                                               caption_override=clip_caption)))
            # Low-resolution comparisons must never enter the publishable library.
            if output.kind!='source' and not (creative and creative.get("variationMode") and output.kind == "preview"):
                session.add(video)
                await session.flush()
                output.video_id = video.id
            output.output_path = key
            output.thumbnail_path = thumbnail_key
            output.duration_ms = round(media.duration * 1000)
            output.metadata_json = {**(output.metadata_json or {}), "segments": segments,"studioProjectId":str(project.id)}
            if creative and creative.get('autopilotVersion')==2:
                output.metadata_json={**output.metadata_json,'renderTimeline':rendered_timeline,'actualDuration':media.duration}
            if (project.settings_json or {}).get("miningReferenceId"):
                output.metadata_json = {**output.metadata_json, "miningReferenceId": project.settings_json["miningReferenceId"]}
            if settings.get("uniquization"):
                output.metadata_json = {**output.metadata_json, "uniquization": settings["uniquization"]}
            output.status = StudioOutputStatus.ready
            output.progress = 100
            await _creative_status(session, output, "preview_ready" if output.kind == "preview" else "ready")
            project.ready_count += 1
            project.status = StudioProjectStatus.ready if project.ready_count == project.output_count else StudioProjectStatus.processing
            await session.commit()
    except asyncio.CancelledError:
        target.unlink(missing_ok=True)
        storage.delete(thumbnail_key)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        storage.delete(thumbnail_key)
        logger.exception(f"Studio output {output_id}: {exc}")
        async with SessionMaker() as session:
            output = await session.get(StudioOutput, output_id)
            project = await session.get(StudioProject, output.project_id)
            output.status = StudioOutputStatus.failed
            output.progress = 0
            await _creative_status(session, output, "failed")
            output.error_message = str(exc) if isinstance(exc, (ComposeError, Invalid)) else "Ошибка финального рендера"
            project.failed_count += 1
            project.status = StudioProjectStatus.partially_failed if project.ready_count else StudioProjectStatus.failed
            await session.commit()


@task("studio_generation", retry_delays=())
async def studio_generation(output_id: int) -> None:
    try:
        from app.services.ai_policy import scoped_context
        async with SessionMaker() as policy_session:
            policy_output=await policy_session.get(StudioOutput,output_id)
            allow_paid=bool(policy_output and (policy_output.metadata_json or {}).get('allow_paid_ai_calls',True))
        with scoped_context(allow_paid_ai_calls=allow_paid,
                            cache_only_recovery=bool(policy_output and (policy_output.metadata_json or {}).get('creative',{}).get('recoveryFromCache'))):
            await _render_one(output_id)
    except Exception as exc:
        logger.exception(f"Studio output {output_id}: {exc}")
        async with SessionMaker() as session:
            output = await session.get(StudioOutput, output_id)
            if output and output.status in {StudioOutputStatus.queued, StudioOutputStatus.processing}:
                project = await session.get(StudioProject, output.project_id)
                output.status = StudioOutputStatus.failed
                output.error_message = str(exc) if isinstance(exc, (ComposeError, Invalid)) else "Ошибка финального рендера"
                await _creative_status(session, output, "failed")
                project.failed_count += 1
                project.status = StudioProjectStatus.partially_failed if project.ready_count else StudioProjectStatus.failed
                await session.commit()


async def scan_pending_studio() -> int:
    async with SessionMaker() as session:
        ids = list(await session.scalars(select(StudioOutput.id).join(StudioProject)
            .where(StudioOutput.status == StudioOutputStatus.queued, StudioProject.settings_json.is_not(None))
            .order_by(StudioOutput.created_at).limit(20)))
        scene_ids = list(await session.scalars(select(MediaAsset.id).where(
            MediaAsset.metadata_json["sceneDetectionStatus"].as_string() == "processing",
            MediaAsset.type == StudioAssetType.video).limit(20)))
    for output_id in ids:
        if not выполняется("studio_generation", output_id=output_id):
            await enqueue("studio_generation", output_id=output_id)
    for asset_id in scene_ids:
        if not выполняется("studio_scene_detection", asset_id=str(asset_id)):
            await enqueue("studio_scene_detection", asset_id=str(asset_id))
    return len(ids) + len(scene_ids)


async def recover_studio() -> None:
    """Only called at worker startup, before the scanner starts."""
    async with SessionMaker() as session:
        await session.execute(update(StudioOutput).where(StudioOutput.status == StudioOutputStatus.processing)
            .values(status=StudioOutputStatus.queued, progress=0))
        await session.commit()
    cleanup_studio_temp()


def cleanup_studio_temp(max_age_seconds: int = 24 * 3600) -> int:
    root = storage.path("studio/temp")
    if not root.exists():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for folder in root.glob("studio-*"):
        if folder.stat().st_mtime < cutoff:
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
            else:
                folder.unlink(missing_ok=True)
            removed += 1
    return removed


async def detect_scenes(asset_id: uuid.UUID) -> list[dict]:
    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, asset_id)
        if asset is None or asset.type != StudioAssetType.video:
            return []
        source = storage.path(asset.source_path)
        duration = (asset.duration_ms or 0) / 1000
    command = [ff.ffmpeg_bin(), "-i", str(source), "-vf", "select=gt(scene\\,0.3),showinfo", "-an", "-f", "null", "-"]
    completed = await asyncio.to_thread(subprocess.run, command, capture_output=True, text=True, errors="replace", timeout=900)
    if completed.returncode:
        raise ComposeError("Не удалось определить сцены")
    cuts = sorted({float(value) for value in re.findall(r"pts_time:([\d.]+)", completed.stderr) if 0 < float(value) < duration})
    points = [0.0, *cuts, duration]
    scenes = [{"start": round(start, 3), "end": round(end, 3), "duration": round(end-start, 3), "score": None}
              for start, end in zip(points, points[1:]) if end > start]
    async with SessionMaker() as session:
        row = await session.get(SceneDetectionResult, asset_id)
        if row is None:
            row = SceneDetectionResult(asset_id=asset_id, scenes_json=scenes, algorithm="ffmpeg-scene-0.3")
            session.add(row)
        else:
            row.scenes_json = scenes
        await session.commit()
    return scenes


@task("studio_scene_detection", retry_delays=())
async def studio_scene_detection(asset_id: str) -> None:
    identifier = uuid.UUID(asset_id)
    try:
        async with montage_slot():
            await detect_scenes(identifier)
        status = "ready"
    except Exception:
        logger.exception(f"Scene detection failed: {asset_id}")
        status = "error"
    async with SessionMaker() as session:
        asset = await session.get(MediaAsset, identifier)
        if asset:
            asset.metadata_json = {**(asset.metadata_json or {}), "sceneDetectionStatus": status}
            await session.commit()
