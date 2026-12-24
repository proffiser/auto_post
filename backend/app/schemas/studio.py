"""Studio foundation API: drafts, reusable assets, and future output records."""

from datetime import datetime
from typing import Any, Literal

from pydantic import AliasChoices, Field, model_validator

from app.db.models import (
    MediaAsset, StudioAssetStatus, StudioAssetType, StudioCreationMode,
    StudioMediaJob, StudioOutput, StudioOutputStatus, StudioProject, StudioProjectStatus, VideoRecipe,
)
from app.schemas.common import CamelModel
from app.schemas.studio_workflow import WorkflowInput


class StudioProjectCreate(CamelModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    creation_mode: StudioCreationMode = StudioCreationMode.single
    asset_ids: list[str] = Field(default_factory=list, max_length=500)
    recipe_id: str | None = None
    settings_json: dict[str, Any] = Field(default_factory=dict)
    workflow: WorkflowInput | None = None


class StudioProjectPatch(CamelModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    creation_mode: StudioCreationMode | None = None
    asset_ids: list[str] | None = Field(default=None, max_length=500)
    recipe_id: str | None = None
    settings_json: dict[str, Any] | None = None


class VideoRecipeInput(CamelModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    structure_json: dict[str, Any] = Field(default_factory=dict)
    audio_json: dict[str, Any] = Field(default_factory=dict)
    subtitle_json: dict[str, Any] = Field(default_factory=dict)
    banner_json: dict[str, Any] = Field(default_factory=dict)
    output_json: dict[str, Any] = Field(default_factory=dict)
    randomization_json: dict[str, Any] = Field(default_factory=dict)


class VideoRecipeOut(VideoRecipeInput):
    id: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, recipe: VideoRecipe) -> "VideoRecipeOut":
        return cls.model_validate({
            "id": str(recipe.id), "name": recipe.name, "description": recipe.description,
            "structure_json": recipe.structure_json or {}, "audio_json": recipe.audio_json or {},
            "subtitle_json": recipe.subtitle_json or {}, "banner_json": recipe.banner_json or {},
            "output_json": recipe.output_json or {}, "randomization_json": recipe.randomization_json or {},
            "created_at": recipe.created_at, "updated_at": recipe.updated_at,
        })


class GenerateRequest(CamelModel):
    count: int = Field(ge=1, le=200)


class OutputSelection(CamelModel):
    output_ids: list[int] = Field(min_length=1, max_length=100)


class VoiceoverRequest(CamelModel):
    text: str = Field(min_length=1, max_length=5000)
    voice_id: str = Field(default="ru_male_1", max_length=50)
    speed: float = Field(default=1.0, ge=0.7, le=1.5)
    pitch: float = Field(default=0.0, ge=-6, le=6)
    volume: float = Field(default=1.0, ge=0, le=2)


class SmartCutRequest(CamelModel):
    asset_id: str
    count: int = Field(default=20, ge=1, le=50)
    min_seconds: float = Field(default=20, ge=10, le=90)
    max_seconds: float = Field(default=45, ge=11, le=90)


class SmartCutClipSelection(CamelModel):
    index: int = Field(ge=0)
    start: float = Field(ge=0)
    end: float = Field(gt=0)


class SmartCutSelection(CamelModel):
    job_id: str
    clips: list[SmartCutClipSelection] = Field(min_length=1, max_length=50)
    subtitles: bool = False
    fit_mode: Literal["contain", "cover"] = "cover"


class CreativeRequest(CamelModel):
    asset_id: str = Field(validation_alias=AliasChoices("assetId", "sourceAssetId"))
    reference_id: str | None = None
    count: int = Field(default=8, ge=1, le=20)
    min_seconds: float = Field(default=15, ge=10, le=60,
                               validation_alias=AliasChoices("minSeconds", "durationMinSec"))
    max_seconds: float = Field(default=45, ge=15, le=60,
                               validation_alias=AliasChoices("maxSeconds", "durationMaxSec"))
    platform: Literal["tiktok", "instagram", "youtube"] = "tiktok"
    language: str = Field(default="auto", min_length=2, max_length=10)
    strategies: list[Literal["REACTION_FIRST", "QUESTION_HOOK", "RESULT_FIRST", "STORY", "FAST_CUT"]] = Field(
        default_factory=lambda: ["REACTION_FIRST", "QUESTION_HOOK", "RESULT_FIRST", "STORY", "FAST_CUT"],
        min_length=1, max_length=5)
    caption_style: Literal["MINIMAL", "BOLD", "BOXED", "KARAOKE", "HIGHLIGHT", "MEME", "NONE"] = "BOLD"
    variation_mode: Literal["AB_TEST", "BALANCED", "MAX_DIVERSITY"] | None = None
    similarity_threshold: float = Field(75, ge=40, le=90)
    planning_revision: int = Field(0, ge=0, le=100)
    semantic_analysis: bool = False

    @model_validator(mode="after")
    def semantic_mode(self):
        if self.semantic_analysis and not self.variation_mode:self.variation_mode="MAX_DIVERSITY"
        return self


class CreativeFactoryRequest(CreativeRequest):
    project_id: str


class CreativeVariantIds(CamelModel):
    variant_ids: list[str] = Field(min_length=1, max_length=20)


class CreativeSegment(CamelModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    role: Literal["HOOK", "SETUP", "ACTION", "REACTION", "TENSION", "PAYOFF", "ENDING", "CTA", "FILLER"] | None = None
    scene_id: int | None = None
    crop_x: float = Field(.5,ge=0,le=1)
    transition: Literal['cut','dissolve'] = 'cut'
    unit_ids: list[int] = Field(default_factory=list,max_length=500)
    scene_ids: list[int] = Field(default_factory=list,max_length=500)
    teaser: bool = False
    original_audio_volume: float = Field(1,ge=0,le=1)


class CreativePatch(CamelModel):
    hook_text: str | None = Field(default=None, max_length=180)
    cta_text: str | None = Field(default=None, max_length=120)
    subtitles: bool | None = None
    fit_mode: Literal["contain", "cover"] | None = None
    crop_x: float | None = Field(default=None, ge=0, le=1)
    auto_reframe: bool | None = None
    rejected: bool | None = None
    banner_mode: Literal["NO_BANNER", "STATIC_BANNER", "STATIC_TOP", "STATIC_BOTTOM", "LATE_BANNER", "END_CARD", "DYNAMIC"] | None = None
    banner_start: float | None = Field(None, ge=0, le=60)
    caption_style: Literal["MINIMAL", "BOLD", "BOXED", "KARAOKE", "HIGHLIGHT", "MEME", "NONE"] | None = None
    segments: list[CreativeSegment] | None = Field(default=None, min_length=1, max_length=16)


class CreativeScenePatch(CamelModel):
    scene_type: Literal["HOOK", "SETUP", "ACTION", "REACTION", "TENSION", "PAYOFF", "ENDING", "CTA", "FILLER"]


class CreativeSelection(CamelModel):
    job_id: str
    indexes: list[int] = Field(min_length=1, max_length=20)


class StudioOutputCaptionPatch(CamelModel):
    caption: str = Field(max_length=4000)


class StudioMediaJobOut(CamelModel):
    id: str
    kind: str
    status: str
    reference_id: str | None = None
    result_json: dict
    error_message: str | None
    file_url: str | None
    created_at: datetime

    @classmethod
    def of(cls, job: StudioMediaJob) -> "StudioMediaJobOut":
        return cls(id=str(job.id), kind=job.kind, status=job.status,
                   reference_id=(job.payload_json or {}).get("referenceId"),
                   result_json=job.result_json or {}, error_message=job.error_message,
                   file_url=f"/api/studio/jobs/{job.id}/file" if job.output_path else None,
                   created_at=job.created_at)


class StudioProjectOut(CamelModel):
    id: str
    name: str
    description: str
    status: StudioProjectStatus
    creation_mode: StudioCreationMode
    recipe_id: str | None
    output_count: int
    ready_count: int
    failed_count: int
    settings_json: dict
    asset_ids: list[str]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, project: StudioProject, asset_ids: list[str]) -> "StudioProjectOut":
        return cls(
            id=str(project.id), name=project.name, description=project.description,
            status=project.status, creation_mode=project.creation_mode,
            recipe_id=str(project.recipe_id) if project.recipe_id else None,
            output_count=project.output_count, ready_count=project.ready_count,
            failed_count=project.failed_count, settings_json=project.settings_json or {},
            asset_ids=asset_ids, created_at=project.created_at,
            updated_at=project.updated_at,
        )


class MediaAssetPatch(CamelModel):
    type: StudioAssetType | None = None
    tags: list[str] | None = Field(default=None, max_length=20)


class MediaAssetOut(CamelModel):
    id: str
    type: StudioAssetType
    filename: str
    mime_type: str
    size_bytes: int
    duration_ms: int | None
    width: int | None
    height: int | None
    fps: float | None
    metadata_json: dict
    tags: list[str]
    status: StudioAssetStatus
    file_url: str
    thumbnail_url: str | None
    used_in_projects: int = 0
    created_at: datetime

    @classmethod
    def of(cls, asset: MediaAsset, used_in_projects: int = 0) -> "MediaAssetOut":
        return cls(
            id=str(asset.id), type=asset.type, filename=asset.filename,
            mime_type=asset.mime_type, size_bytes=asset.size_bytes,
            duration_ms=asset.duration_ms, width=asset.width, height=asset.height,
            fps=asset.fps, metadata_json=asset.metadata_json or {},
            tags=asset.tags_json or [], status=asset.status,
            file_url=f"/api/studio/assets/{asset.id}/file",
            thumbnail_url=f"/api/studio/assets/{asset.id}/thumbnail" if (asset.metadata_json or {}).get("thumbnailPath") else None,
            used_in_projects=used_in_projects,
            created_at=asset.created_at,
        )


class StudioOutputOut(CamelModel):
    id: int
    project_id: str
    video_id: int | None
    variant_number: int
    kind: Literal["preview", "final", "source"]
    output_path: str | None
    thumbnail_path: str | None
    duration_ms: int | None
    status: StudioOutputStatus
    error_message: str | None
    generation_seed: int | None
    metadata_json: dict
    progress: int
    approved: bool
    file_url: str | None
    thumbnail_url: str | None
    caption: str | None = None
    created_at: datetime

    @classmethod
    def of(cls, output: StudioOutput, *, caption: str | None = None) -> "StudioOutputOut":
        return cls(
            id=output.id, project_id=str(output.project_id), video_id=output.video_id,
            variant_number=output.variant_number, kind=output.kind,
            output_path=output.output_path, thumbnail_path=output.thumbnail_path,
            duration_ms=output.duration_ms, status=output.status,
            error_message=output.error_message, generation_seed=output.generation_seed,
            metadata_json=output.metadata_json or {}, progress=output.progress,
            approved=output.approved,
            file_url=f"/api/studio/outputs/{output.id}/file" if output.output_path else None,
            thumbnail_url=f"/api/studio/outputs/{output.id}/thumbnail" if output.thumbnail_path else None,
            caption=caption, created_at=output.created_at,
        )
