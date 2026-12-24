"""Product contract for v2; internal search/renderer settings are deliberately absent."""
from datetime import time
from enum import StrEnum
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator
from app.schemas.auto_creatives import BannerPlacement, StrictModel,Localization


class ContentType(StrEnum):
    NARRATIVE='NARRATIVE'
    SPORTS_ACTION='SPORTS_ACTION'
    REACTION_GAMEPLAY='REACTION_GAMEPLAY'
    LIFESTYLE_AESTHETIC='LIFESTYLE_AESTHETIC'
    MUSIC_PERFORMANCE='MUSIC_PERFORMANCE'
    SATISFYING_LOOP='SATISFYING_LOOP'
    COMPILATION='COMPILATION'
    TALKING_HEAD='TALKING_HEAD'
    PODCAST='PODCAST'
    UGC='UGC'
    UNKNOWN='UNKNOWN'


class CacheRecoveryRequest(StrictModel):
    reuse_existing_analysis:Literal[True]=True
    allow_paid_ai_calls:Literal[False]=False
    initial_preview_count:Literal[1]=1
    fallback_strategy:Literal['AUTO','SPORTS_ACTION','EVENT_WINDOW','VISUAL_FLOW','FIXED_WINDOW']='AUTO'


class Example(StrictModel):
    url: str | None=Field(None,max_length=500)
    asset_id: UUID | None=None
    item_id: UUID | None=None
    comment: str=Field('',max_length=1200)

    @model_validator(mode='after')
    def content(self):
        if not (self.url or self.asset_id or self.item_id or self.comment.strip()):
            raise ValueError('Добавьте пример или пояснение')
        if sum(bool(v) for v in (self.url,self.asset_id,self.item_id))>1:
            raise ValueError('Для примера выберите одну ссылку или один файл')
        return self


class SourceChannelInput(StrictModel):
    values:list[str]=Field(min_length=1,max_length=20)


class ContentStrategy(StrictModel):
    topic_description: str=Field(min_length=3,max_length=5000)
    negative_description: str=Field('',max_length=3000)
    content_types: list[Literal['REACTION','GAMEPLAY','SATISFYING','CHALLENGE','LIFESTYLE','STORY','UGC','MEME','MUSIC','PODCAST','CARS','LUXURY','OTHER']]=Field(default_factory=list,max_length=13)
    positive_examples: list[Example]=Field(default_factory=list,max_length=10)
    negative_examples: list[Example]=Field(default_factory=list,max_length=10)
    source_language: str=Field('any',min_length=2,max_length=12)
    source_policy: Literal['EXPLICIT_SOURCES','OPEN_LICENSES']='EXPLICIT_SOURCES'
    freshness_hours: int | None=Field(168,ge=1,le=87600)
    min_views: int=Field(0,ge=0,le=1_000_000_000_000,strict=True)
    quality_mode: Literal['ECONOMY','BALANCED','MAXIMUM']='BALANCED'
    source_channel_ids: list[str]=Field(default_factory=list,max_length=100)
    source_asset_ids: list[UUID]=Field(default_factory=list,max_length=100)
    source_rights_confirmed: bool=False

    @model_validator(mode='after')
    def channels(self):
        import re
        if any(not re.fullmatch(r'UC[A-Za-z0-9_-]{22}',v) for v in self.source_channel_ids):
            raise ValueError('Выберите действительные YouTube-каналы источников')
        self.content_types=list(dict.fromkeys(self.content_types))
        self.source_channel_ids=list(dict.fromkeys(self.source_channel_ids))
        self.source_asset_ids=list(dict.fromkeys(self.source_asset_ids))
        self.topic_description=self.topic_description.strip()
        if len(self.topic_description)<3:raise ValueError('Опишите нужный контент')
        return self


class DesignProfile(StrictModel):
    caption_style: Literal['NONE','BOLD','MINIMAL','KARAOKE','HIGHLIGHT','MEME']='NONE'
    banner: BannerPlacement | None=None
    cta: str=Field('',max_length=120)
    hook_text: bool=False
    recap_text: bool=False
    allow_replay: bool=False
    preview_height: Literal[960,1280]=960
    preserve_original_audio: bool=True
    normalize_audio: bool=True
    music_asset_id: UUID | None=None
    music_rights_confirmed: bool=False
    music_volume: float=Field(.25,ge=0,le=1,allow_inf_nan=False)
    localization: Localization | None=None


class CampaignProfile(StrictModel):
    name: str=Field(min_length=1,max_length=160)
    offer: str=Field('',max_length=2000)
    description: str=Field('',max_length=3000)
    geo: list[str]=Field(default_factory=list,max_length=30)
    language: str=Field('ru',min_length=2,max_length=12)
    platforms: list[Literal['tiktok','instagram','youtube']]=Field(default_factory=lambda:['instagram'],min_length=1,max_length=3)
    account_group_ids: list[str]=Field(default_factory=list,max_length=30)
    saved_view_ids: list[UUID]=Field(default_factory=list,max_length=30)
    allowed_ctas: list[str]=Field(default_factory=list,max_length=30)
    approved_urls: list[str]=Field(default_factory=list,max_length=30)
    responsible_text: str=Field('',max_length=500)
    forbidden_claims: list[str]=Field(default_factory=list,max_length=50)
    compliance_confirmed: bool=False
    design: DesignProfile=Field(default_factory=DesignProfile)

    @model_validator(mode='after')
    def valid(self):
        self.name=self.name.strip()
        if not self.name:raise ValueError('Введите название кампании')
        self.platforms=list(dict.fromkeys(self.platforms))
        self.geo=list(dict.fromkeys(v.upper().strip() for v in self.geo))
        if any(not len(v)==2 or not v.isalpha() for v in self.geo):raise ValueError('Проверьте GEO кампании')
        return self


class PublishSettings(StrictModel):
    mode: Literal['PUBLISH','PREVIEW_ONLY']='PUBLISH'
    preview_count: int=Field(3,ge=1,le=10)
    platforms: list[Literal['tiktok','instagram','youtube']]=Field(default_factory=lambda:['instagram'],min_length=1,max_length=3)
    account_ids: list[UUID]=Field(default_factory=list,max_length=1000)
    account_group_ids: list[str]=Field(default_factory=list,max_length=50)
    saved_view_ids: list[UUID]=Field(default_factory=list,max_length=50)
    posts_per_day: int=Field(3,ge=1,le=20)
    window_start: str=Field('18:00',pattern=r'^\d{2}:\d{2}$')
    window_end: str=Field('23:00',pattern=r'^\d{2}:\d{2}$')
    minimum_interval: int=Field(90,ge=60,le=1440)
    randomize_minutes: int=Field(15,ge=0,le=60)
    buffer_days: Literal[3,5,7]=5
    timezone: str=Field('Europe/Moscow',max_length=80)
    auto_description: bool=True
    caption_language: Literal['ru','en','es','uk','de','fr','pt','it','tr','ar'] | None=None
    caption_mode: Literal['DESCRIPTION','COMMENT']='DESCRIPTION'
    include_source_credit: bool=True
    caption: str=Field('',max_length=2200)
    hashtags: list[str]=Field(default_factory=list,max_length=30)

    @model_validator(mode='after')
    def valid(self):
        if self.mode=='PREVIEW_ONLY':
            self.account_ids=[];self.account_group_ids=[];self.saved_view_ids=[]
            return self
        try:
            a,b=time.fromisoformat(self.window_start),time.fromisoformat(self.window_end)
            ZoneInfo(self.timezone)
        except (ValueError,ZoneInfoNotFoundError):raise ValueError('Проверьте время и часовой пояс') from None
        window=(b.hour*60+b.minute)-(a.hour*60+a.minute)
        if window<=0:raise ValueError('Конец окна должен быть позже начала')
        if window<(self.posts_per_day-1)*self.minimum_interval+2*self.randomize_minutes:
            raise ValueError('Выбранное число публикаций не помещается в окно с указанным интервалом и разбросом')
        self.account_ids=list(dict.fromkeys(self.account_ids))
        self.platforms=list(dict.fromkeys(self.platforms))
        return self


class WinnerRule(StrictModel):
    metric: Literal['views','completion_rate','ctr','ftd']='views'
    age_hours: Literal[6,24,48]=24
    minimum_baseline: int=Field(5,ge=5,le=100)
    threshold: float | None=Field(None,ge=0,allow_inf_nan=False)
    outlier_multiplier: float=Field(3,ge=2,le=20,allow_inf_nan=False)


class OptimizationSettings(StrictModel):
    quality_mode: Literal['ECONOMY','BALANCED','MAX_QUALITY']='BALANCED'
    source_reserve_factor: float=Field(1.25,ge=1,le=3,allow_inf_nan=False)
    daily_ai_budget_usd: float=Field(5,ge=0,le=10000,allow_inf_nan=False)
    max_ai_cost_per_source_usd: float=Field(1,ge=0,le=1000,allow_inf_nan=False)
    stop_when_buffer_full: Literal[True]=True
    use_candidate_reserve: bool=True
    batch_background_analysis: bool=False
    semantic_top_k: int=Field(15,ge=1,le=30)
    full_video_threshold: float=Field(70,ge=70,le=100)
    winner_mutation_budget_usd: float=Field(0,ge=0,le=10000,allow_inf_nan=False)


class AutopilotInput(StrictModel):
    version: Literal[2]=2
    name: str=Field(min_length=1,max_length=160)
    campaign_id: UUID | None=None
    strategy: ContentStrategy
    publishing: PublishSettings=Field(default_factory=PublishSettings)
    design: DesignProfile | None=None
    variants_per_idea: int=Field(3,ge=1,le=20)
    min_seconds: float=Field(15,ge=10,le=60)
    max_seconds: float=Field(30,ge=15,le=60)
    approval_mode: Literal['CALIBRATION','WARNINGS_ONLY','AUTO']='CALIBRATION'
    after_calibration: Literal['WARNINGS_ONLY','AUTO']='WARNINGS_ONLY'
    calibration_target: int=Field(10,ge=1,le=100)
    winner_rules: dict[Literal['tiktok','instagram','youtube'],WinnerRule]=Field(default_factory=dict)
    optimization: OptimizationSettings | None=None

    @model_validator(mode='after')
    def valid(self):
        if self.campaign_id is None and self.publishing.mode!='PREVIEW_ONLY':raise ValueError('Выберите кампанию')
        self.name=self.name.strip()
        if not self.name:raise ValueError('Введите название автопилота')
        if self.max_seconds-self.min_seconds<2:raise ValueError('Максимальная длительность должна превышать минимальную хотя бы на две секунды')
        return self


class StrategyConfirmation(StrictModel):
    input_hash: str=Field(min_length=64,max_length=64)


class AutopilotReview(StrictModel):
    preview_output_id: int
    content_confirmed: bool


class PreviewBatchRequest(StrictModel):
    count: int=Field(5,ge=1,le=10,strict=True)


class CalendarChange(StrictModel):
    placement_id: UUID
    scheduled_at: str | None=None
    account_id: UUID | None=None
    replacement_item_id: UUID | None=None
    paused: bool | None=None
    version: int=Field(1,ge=1)


class BulkAutopilotAction(StrictModel):
    item_ids: list[UUID]=Field(min_length=1,max_length=100)
    action: Literal['approve','reject','skip','regenerate','schedule','auto-fix','style']
    preview_output_ids: dict[str,int]=Field(default_factory=dict)
    design: DesignProfile | None=None
    content_confirmed: bool=False
    reason: Literal['SUITABLE','NOT_SUITABLE','WRONG_TOPIC','WRONG_FORMAT','WEAK_HOOK','NO_PAYOFF','LOW_QUALITY','WATERMARK','BANNER','TOO_MUCH_TEXT','BAD_EDIT','BAD_AUDIO'] | None=None
    comment: str=Field('',max_length=1200)


class AutopilotFeedback(StrictModel):
    reason: Literal['SUITABLE','NOT_SUITABLE','WRONG_TOPIC','WRONG_FORMAT','WEAK_HOOK','NO_PAYOFF','LOW_QUALITY','WATERMARK','BANNER','TOO_MUCH_TEXT','BAD_EDIT','BAD_AUDIO']
    comment: str=Field('',max_length=1200)
