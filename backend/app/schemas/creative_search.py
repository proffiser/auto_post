"""Flow-scoped search and video checks. Unknown observations never mean PASS."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.schemas.common import CamelModel

ContentType = Literal['REACTION','GAMEPLAY','SPORTS_ACTION','SATISFYING','CHALLENGE','UGC','STORY','MEME','PODCAST','CARS','LUXURY','OTHER','LIFESTYLE','MUSIC']
MediaKind = Literal['GAMEPLAY','LIVE_ACTION','ANIMATION','MIXED','UNKNOWN']
OverlayType = Literal['FOREIGN_WATERMARK','PLATFORM_WATERMARK','CHANNEL_LOGO','AD_BANNER','LOWER_THIRD','PROMO_TEXT','BAKED_CAPTIONS','PLATFORM_UI','SCREEN_RECORDING_UI','APPROVED_LOGO','APPROVED_BANNER','UNKNOWN_OVERLAY']

class SearchBrief(CamelModel):
    model_config=ConfigDict(populate_by_name=True,extra='forbid',allow_inf_nan=False)
    topic_description: str = Field('',max_length=5000)
    desired_content_types: list[ContentType] = Field(default_factory=list,max_length=13)
    genre_aware: bool = False
    desired_emotions: list[str] = Field(default_factory=list,max_length=20)
    desired_actions: list[str] = Field(default_factory=list,max_length=20)
    desired_visual_style: str = Field('',max_length=1000)
    negative_description: str = Field('',max_length=3000)
    keywords: list[str] = Field(default_factory=list,max_length=30)
    negative_keywords: list[str] = Field(default_factory=list,max_length=50)
    positive_examples: list[str] = Field(default_factory=list,max_length=10)
    negative_examples: list[dict] = Field(default_factory=list,max_length=50)
    seed_channels: list[str] = Field(default_factory=list,max_length=20)
    excluded_channels: list[str] = Field(default_factory=list,max_length=100)
    language: str = Field('any',max_length=10)
    freshness_hours: int | None = Field(48,ge=1,le=87600)
    min_duration_seconds: float = Field(0,ge=0,le=3600)
    max_duration_seconds: float | None = Field(60,gt=0,le=3600)
    growth_mode: Literal['BALANCED','FRESH','GROWING','EXAMPLE','CHANNELS','WINNERS'] = 'BALANCED'
    min_velocity: float = Field(0,ge=0)
    min_views: int = Field(0,ge=0)
    hd_only: bool = False
    max_candidates: int = Field(100,ge=5,le=1000)
    max_ai_checks: int = Field(20,ge=1,le=100)
    query_count: int = Field(8,ge=5,le=15)
    relevance_threshold: float = Field(70,ge=0,le=100)
    min_quality_score: float = Field(60,ge=0,le=100)
    overlay_policy: Literal['BLOCK_ALL_FOREIGN','ALLOW_APPROVED_ONLY','ALLOW_IF_CROPPABLE','WARN_ONLY']='ALLOW_APPROVED_ONLY'
    watermark_policy: Literal['BLOCK','CROP','WARN']='BLOCK'
    banner_policy: Literal['BLOCK','CROP','WARN']='BLOCK'
    caption_policy: Literal['BLOCK','WARN','ALLOW_SMALL']='ALLOW_SMALL'
    platform_ui_policy: Literal['BLOCK','WARN']='BLOCK'
    allow_small_logos: bool = False
    allow_black_bars: bool = True
    vertical_crop_required: bool = True
    watermark_presence_threshold: float = Field(.2,ge=0,le=1)
    banner_area_threshold: float = Field(.08,ge=0,le=1)
    banner_duration_threshold: float = Field(.1,ge=0,le=1)
    overlay_allowlist: list[dict] = Field(default_factory=list,max_length=30)
    @model_validator(mode='after')
    def valid(self):
        self.topic_description=self.topic_description.strip()
        for name in ('keywords','negative_keywords','seed_channels','excluded_channels'):
            values=list(dict.fromkeys(v.strip() for v in getattr(self,name) if v.strip()))
            if any(len(v)>150 for v in values):raise ValueError('Слишком длинное поисковое значение')
            setattr(self,name,values)
        if self.max_duration_seconds is not None and self.min_duration_seconds>=self.max_duration_seconds:
            raise ValueError('Максимальная длительность должна быть больше минимальной')
        if self.growth_mode=='EXAMPLE' and not self.positive_examples:raise ValueError('Добавьте пример видео')
        if self.growth_mode=='CHANNELS' and not self.seed_channels:raise ValueError('Выберите хотя бы один канал')
        return self

class PlannedQuery(BaseModel):
    model_config=ConfigDict(extra='forbid')
    query: str = Field(min_length=2,max_length=150)
    kind: Literal['DIRECT','FORMAT','EMOTION','RELATED']

class SearchQueryPlan(BaseModel):
    model_config=ConfigDict(extra='forbid')
    queries: list[PlannedQuery] = Field(min_length=5,max_length=15)
    negative_keywords: list[str] = Field(default_factory=list,max_length=50)
    @model_validator(mode='after')
    def unique(self):
        if len({q.query.strip().casefold() for q in self.queries})!=len(self.queries):raise ValueError('Поисковые запросы повторяются')
        if len({q.kind for q in self.queries})<3:raise ValueError('Нужны разные группы поисковых запросов')
        return self

class CandidateSemanticAnalysis(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    topic_match_score: float = Field(ge=0,le=100)
    format_match_score: float = Field(ge=0,le=100)
    emotion_match_score: float = Field(ge=0,le=100)
    visual_match_score: float = Field(ge=0,le=100)
    short_form_fit_score: float = Field(ge=0,le=100)
    overall_relevance_score: float = Field(ge=0,le=100)
    reasons: list[str] = Field(min_length=1,max_length=10)

class OverlayDetection(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    type: OverlayType
    text: str = Field('',max_length=1000)
    bounding_box: list[float] = Field(min_length=4,max_length=4)
    position: str = Field(max_length=40)
    first_seen_at: float = Field(ge=0)
    last_seen_at: float = Field(ge=0)
    duration_ratio: float = Field(ge=0,le=1)
    frame_presence_ratio: float = Field(ge=0,le=1)
    area_ratio: float = Field(ge=0,le=1)
    confidence: float = Field(ge=0,le=1)
    @model_validator(mode='after')
    def box(self):
        x,y,w,h=self.bounding_box
        if min(x,y,w,h)<0 or w<=0 or h<=0 or x+w>1.001 or y+h>1.001:raise ValueError('Некорректные координаты наложения')
        if self.last_seen_at<self.first_seen_at:raise ValueError('Некорректное время наложения')
        return self

class VideoSuitabilityResult(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    decision: Literal['PASS','WARN','REJECT']
    topic_match_score: float = Field(ge=0,le=100)
    format_match_score: float = Field(ge=0,le=100)
    quality_score: float = Field(ge=0,le=100)
    croppability_score: float = Field(ge=0,le=100)
    content_type: ContentType
    media_kind: MediaKind = 'UNKNOWN'
    language: str = Field(max_length=20)
    summary: str = Field(max_length=3000)
    has_hook: bool
    has_payoff: bool
    has_foreign_watermark: bool
    has_ad_banner: bool
    has_baked_captions: bool
    has_platform_ui: bool
    has_black_bars: bool
    overlays: list[OverlayDetection] = Field(max_length=100)
    reasons: list[str] = Field(min_length=1,max_length=30)
    recommended_action: Literal['NONE','CROP','TRIM','MASK','REPLACE_OVERLAY','MANUAL_REVIEW','REJECT_SOURCE']

class CandidateFeedbackInput(CamelModel):
    creative_flow_id: str
    feedback_type: Literal['SUITABLE','NOT_SUITABLE','WRONG_TOPIC','WRONG_FORMAT','WATERMARK','BANNER','LOW_QUALITY','WEAK_HOOK','NO_PAYOFF','TOO_MUCH_TEXT','BAD_EDIT','BAD_AUDIO']
    comment: str = Field('',max_length=1000)
