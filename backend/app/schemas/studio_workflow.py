"""Versioned Studio facade over existing projects, flows and render records."""
from typing import Literal
from uuid import UUID
from pydantic import ConfigDict, Field, model_validator
from app.schemas.common import CamelModel
from app.schemas.auto_creatives import Generation, Localization, Publishing, BannerPlacement
from app.schemas.creative_search import SearchBrief


class VariantSettings(Generation):
    variation_mode: Literal['AB_TEST', 'BALANCED', 'MAX_DIVERSITY'] = 'BALANCED'
    strategies: list[Literal['REACTION_FIRST', 'RESULT_FIRST', 'QUESTION_HOOK', 'STORY', 'FAST_CUT']] = Field(
        default_factory=lambda: ['REACTION_FIRST', 'RESULT_FIRST', 'QUESTION_HOOK', 'STORY', 'FAST_CUT'], min_length=3, max_length=5)
    similarity_threshold: float = Field(75, ge=40, le=85)


class DesignSettings(CamelModel):
    caption_style: Literal['BOLD', 'MINIMAL', 'KARAOKE', 'HIGHLIGHT', 'MEME', 'NONE'] = 'BOLD'
    cta: str = Field('', max_length=120)
    banner: BannerPlacement | None = None
    localization: Localization = Field(default_factory=Localization)


class ChannelExample(CamelModel):
    item_id: UUID | None = None
    comment: str = Field('', max_length=1000)


class ChannelProfile(CamelModel):
    model_config = ConfigDict(populate_by_name=True, extra='forbid')
    description: str = Field('', max_length=5000)
    audience: str = Field('', max_length=1000)
    exclusions: str = Field('', max_length=3000)
    style_notes: str = Field('', max_length=1500)
    positive_examples: list[ChannelExample] = Field(default_factory=list, max_length=6)
    negative_examples: list[ChannelExample] = Field(default_factory=list, max_length=6)
    source_channel_ids: list[str] = Field(default_factory=list, max_length=20)
    buffer_days: int = Field(2, ge=1, le=7)


class ChannelProfileConfirmation(CamelModel):
    input_hash: str = Field(min_length=64, max_length=64)
    source_rights_confirmed: bool = False


class ChannelActivation(CamelModel):
    mode: Literal['ASSISTED', 'AUTO'] = 'ASSISTED'
    allow_publication: bool = False
    previews_confirmed: bool = False


class WorkflowInput(CamelModel):
    model_config = ConfigDict(populate_by_name=True, extra='forbid')
    name: str = Field('Новый проект', min_length=1, max_length=160)
    source_mode: Literal['SEARCH', 'URL', 'UPLOAD', 'LIBRARY', 'MULTI_SOURCE', 'SMART_CLIPS', 'VARIANTS_ONLY'] = 'UPLOAD'
    source_ids: list[UUID] = Field(default_factory=list, max_length=50)
    candidate_ids: list[UUID] = Field(default_factory=list, max_length=1)
    clip_output_ids: list[int] = Field(default_factory=list,max_length=50)
    source_arrangement: Literal['ALL', 'BEST_SCENES', 'MIX', 'PRIMARY_WITH_INSERTS'] = 'ALL'
    rights_confirmed: bool = False
    search_brief: SearchBrief = Field(default_factory=SearchBrief)
    search_interval_hours: int = Field(6,ge=1,le=168)
    vertical: str = Field('gaming',max_length=80)
    allowed_geos: list[str] = Field(default_factory=list,max_length=30)
    responsible_text: str = Field('',max_length=500)
    forbidden_claims: list[str] = Field(default_factory=list,max_length=50)
    age_restriction: int = Field(18,ge=18,le=25)
    variant_settings: VariantSettings = Field(default_factory=VariantSettings)
    design_settings: DesignSettings = Field(default_factory=DesignSettings)
    publishing_settings: Publishing = Field(default_factory=Publishing)
    platforms: list[Literal['tiktok', 'instagram', 'youtube']] = Field(default_factory=lambda: ['tiktok'], min_length=1)
    account_group_ids: list[str] = Field(default_factory=list, max_length=30)
    geo: list[str] = Field(default_factory=lambda: ['US'], min_length=1, max_length=30)
    language: str = Field('ru', min_length=2, max_length=10)
    campaign_id: str | None = Field(None, max_length=160)
    publish_mode: Literal['CREATE_ONLY', 'SCHEDULE', 'AFTER_APPROVAL'] = 'CREATE_ONLY'
    approval_mode: Literal['MANUAL', 'ASSISTED', 'AUTO'] = 'ASSISTED'
    auto_repeat: bool = False
    channel_profile: ChannelProfile | None = None
    current_step: Literal['SOURCE', 'VARIANTS', 'DESIGN', 'PUBLISHING', 'RESULTS'] = 'SOURCE'

    @model_validator(mode='after')
    def normalize(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError('Укажите название проекта')
        if len(self.source_ids) != len(set(self.source_ids)):
            raise ValueError('Один исходник выбран несколько раз')
        return self


class SourceSelection(CamelModel):
    asset_ids: list[UUID] = Field(min_length=1, max_length=50)
    rights_confirmed: bool = False


class WorkflowCandidateSelection(CamelModel):
    rights_confirmed: bool = False
    retry: bool = False


class BulkDesign(CamelModel):
    item_ids: list[UUID] = Field(min_length=1, max_length=100)
    design: DesignSettings


class WorkflowUrl(CamelModel):
    url: str = Field(min_length=8, max_length=2000)
    rights_confirmed: bool = False


class VariantEditorInput(CamelModel):
    settings: dict = Field(default_factory=dict)


class CaptionDraftInput(CamelModel):
    account_id: UUID
    preview_output_id: int = Field(gt=0)
