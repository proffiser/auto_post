from typing import Literal
from datetime import datetime
from uuid import UUID
from pydantic import ConfigDict, Field, model_validator
from app.schemas.common import CamelModel
from app.schemas.creative_search import SearchBrief


class StrictModel(CamelModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class Discovery(StrictModel):
    automatic: bool = True
    sources: list[Literal["youtube", "internal", "manual"]] = Field(default_factory=lambda: ["youtube"], max_length=3)
    keywords: list[str] = Field(default_factory=list, max_length=10)
    manual_urls: list[str] = Field(default_factory=list, max_length=20)
    freshness_hours: int = Field(48, ge=1, le=720)
    min_velocity: float = Field(0, ge=0)
    preset: Literal["FRESH", "GROWING", "WINNERS", "BALANCED"] = "BALANCED"
    scan_hours: int = Field(6, ge=1, le=168)
    ideas_per_run: int = Field(3, ge=1, le=10)
    @model_validator(mode="after")
    def queries(self):
        self.keywords=list(dict.fromkeys(k.strip() for k in self.keywords if k.strip()))
        if any(len(k)>100 for k in self.keywords):
            raise ValueError("Поисковый запрос слишком длинный")
        self.manual_urls=list(dict.fromkeys(u.strip() for u in self.manual_urls if u.strip()))
        return self


class Generation(StrictModel):
    semantic_analysis: bool = True
    variants: int = Field(5, ge=1, le=20)
    min_seconds: float = Field(15, ge=10, le=60)
    max_seconds: float = Field(30, ge=10, le=60)
    preset: Literal["SHORT", "UGC", "STORY", "REACTION_FIRST", "RESULT_FIRST", "QUESTION_HOOK", "FAST_CUT", "MAX_DIVERSITY"] = "MAX_DIVERSITY"
    caption_style: Literal["BOLD", "MINIMAL", "KARAOKE", "HIGHLIGHT", "MEME", "NONE"] = "BOLD"
    cta: str = Field("", max_length=120)
    @model_validator(mode="after")
    def durations(self):
        if self.max_seconds - self.min_seconds < 2:
            raise ValueError("Задайте диапазон длительности минимум две секунды")
        return self


class Localization(StrictModel):
    source_language: str = Field("auto", max_length=10)
    target_language: str = Field("ru", min_length=2, max_length=10)
    translate: bool = False
    voiceover: bool = False
    voice_id: str = Field("", max_length=100)
    voice_style: str = Field("natural", max_length=80)
    preserve_ambience: bool = True
    subtitles: bool = True


class Publishing(StrictModel):
    auto_description: bool = False
    caption: str = Field('',max_length=2200)
    hashtags: list[str] = Field(default_factory=list,max_length=30)
    account_ids: list[UUID] = Field(default_factory=list, max_length=200)
    saved_view_id: UUID | None = None
    per_account_daily: int = Field(3, ge=1, le=20)
    window_start: str = Field("10:00", pattern=r"^\d{2}:\d{2}$")
    window_end: str = Field("20:00", pattern=r"^\d{2}:\d{2}$")
    timezone: str = "Europe/Moscow"
    randomize_minutes: int = Field(10, ge=0, le=60)
    auto_schedule: bool = False
    distribution: Literal["spread","copy"] = "spread"
    @model_validator(mode="after")
    def window(self):
        from datetime import time
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            a, b = time.fromisoformat(self.window_start), time.fromisoformat(self.window_end)
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Проверьте время и часовой пояс") from None
        if a >= b:
            raise ValueError("Конец окна должен быть позже начала")
        if (b.hour*60+b.minute)-(a.hour*60+a.minute) <= 2*self.randomize_minutes:
            raise ValueError("Окно слишком узкое для выбранного разброса")
        return self


class FlowInput(StrictModel):
    name: str = Field(min_length=1, max_length=160)
    vertical: str = Field("gaming", min_length=1, max_length=80)
    theme: str = Field("", max_length=120)
    topic_description: str = Field('',max_length=5000)
    content_types: list[str] = Field(default_factory=list,max_length=11)
    negative_description: str = Field('',max_length=3000)
    search_brief: SearchBrief | None = None
    execution_mode: Literal['MANUAL','ASSISTED','AUTO'] = 'ASSISTED'
    geo: list[str] = Field(default_factory=lambda: ["US"], min_length=1, max_length=30)
    language: str = Field("ru", min_length=2, max_length=10)
    platforms: list[Literal["tiktok", "instagram", "youtube"]] = Field(default_factory=lambda: ["tiktok"], min_length=1)
    campaign_id: str | None = Field(None, max_length=160)
    account_group_ids: list[str] = Field(default_factory=list, max_length=30)
    source_policy: list[str] = Field(default_factory=lambda: ["OWNED", "LICENSED", "PARTNER_CONTENT", "STOCK", "PAID_UGC", "AI_GENERATED"])
    discovery_settings: Discovery = Field(default_factory=Discovery)
    generation_settings: Generation = Field(default_factory=Generation)
    localization_settings: Localization = Field(default_factory=Localization)
    banner_settings: dict = Field(default_factory=dict)
    publishing_settings: Publishing = Field(default_factory=Publishing)
    approval_mode: Literal["ALL", "WARNINGS", "AUTO"] = "ALL"
    age_restriction: int = Field(18, ge=18, le=25)
    allowed_geos: list[str] = Field(default_factory=list, max_length=30)
    responsible_text: str = Field("", max_length=500)
    forbidden_claims: list[str] = Field(default_factory=list, max_length=50)
    winner_settings: dict = Field(default_factory=lambda: {"metric": "views_6h_p75", "minimumBaseline": 5})
    @model_validator(mode="after")
    def normalized(self):
        if self.topic_description and self.search_brief is None:
            self.search_brief=SearchBrief(topic_description=self.topic_description,desired_content_types=self.content_types,negative_description=self.negative_description)
        if self.search_brief:
            self.topic_description=self.search_brief.topic_description
            self.content_types=self.search_brief.desired_content_types
            self.negative_description=self.search_brief.negative_description
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("Введите название")
        self.geo = list(dict.fromkeys(x.upper().strip() for x in self.geo))
        if any(len(x) != 2 or not x.isalpha() for x in self.geo):
            raise ValueError("GEO должен содержать двухбуквенный код страны")
        usable = {"OWNED", "LICENSED", "PARTNER_CONTENT", "STOCK", "PAID_UGC", "AI_GENERATED", "USER_CONFIRMED", "CREATIVE_COMMONS_VERIFIED"}
        if not self.source_policy or set(self.source_policy)-usable:
            raise ValueError("Выберите разрешённые типы исходников")
        self.allowed_geos=list(dict.fromkeys(x.strip().upper() for x in self.allowed_geos))
        if self.banner_settings.get("assetId"):
            try: UUID(self.banner_settings["assetId"])
            except (ValueError,TypeError): raise ValueError("Некорректный баннер") from None
            if self.banner_settings.get("mode","LATE_BANNER") not in {"LATE_BANNER","STATIC_BOTTOM","STATIC_TOP","END_CARD","DYNAMIC"}:
                raise ValueError("Неизвестный режим баннера")
            if not isinstance(self.banner_settings.get("startSec",4),(int,float)) or not 0<=self.banner_settings.get("startSec",4)<=60:
                raise ValueError("Проверьте время появления баннера")
        import math
        rule=self.winner_settings
        if rule.get("metric","views_6h_p75") not in {"views_6h_p75","completion_rate","ctr","ftd"}:
            raise ValueError("Неизвестное правило победителя")
        baseline=rule.get("minimumBaseline",5)
        if type(baseline) is not int or not 5<=baseline<=100:
            raise ValueError("Для сравнения нужно от 5 до 100 публикаций")
        if rule.get("metric","views_6h_p75")!="views_6h_p75":
            value=rule.get("threshold")
            if type(value) not in {int,float} or not math.isfinite(value) or value<0:
                raise ValueError("Укажите порог победителя")
        return self


class SourceInput(StrictModel):
    asset_id: UUID
    usage_type: Literal["REFERENCE_ONLY", "OWNED", "LICENSED", "PARTNER_CONTENT", "STOCK", "PAID_UGC", "AI_GENERATED", "UNKNOWN"] = "UNKNOWN"
    rights_confirmed: bool = False
    evidence: str = Field("", max_length=2000)


class ReviewInput(StrictModel):
    content_confirmed: bool = False
    checks: list[str] = Field(default_factory=list, max_length=20)


class IdeaInput(StrictModel):
    url: str = Field(min_length=8, max_length=500)


class MechanicInput(StrictModel):
    strategy: Literal["REACTION_FIRST", "QUESTION_HOOK", "RESULT_FIRST", "STORY", "FAST_CUT"]
    confirmed: bool = False
    why: str = Field("", max_length=2000)


class ItemSettings(StrictModel):
    hook_text: str = Field(max_length=180)
    cta_text: str = Field(max_length=120)
    caption_style: Literal["BOLD","MINIMAL","KARAOKE","HIGHLIGHT","MEME","NONE"]


class PublishingSelection(StrictModel):
    account_ids: list[UUID] = Field(default_factory=list,max_length=200)
    account_group_ids: list[str] = Field(default_factory=list,max_length=30)
    saved_view_id: UUID | None = None


class CandidateCreation(StrictModel):
    creative_flow_id: UUID
    usage_mode: Literal["DIRECT_SOURCE", "REFERENCE_ONLY"] = "DIRECT_SOURCE"
    rights_confirmed: bool = False
    retry: bool = False


class BannerPlacement(StrictModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid", allow_inf_nan=False)
    asset_id: UUID
    rights_confirmed: bool = False
    x_pct: float = Field(15, ge=0, le=100)
    y_pct: float = Field(65, ge=0, le=100)
    width_pct: float = Field(70, ge=5, le=100)
    height_pct: float = Field(10, ge=2, le=100)
    mode: Literal["STATIC_BOTTOM", "STATIC_TOP", "LATE_BANNER", "END_CARD", "DYNAMIC"] = "STATIC_BOTTOM"
    start_sec: float = Field(0, ge=0, le=60)
    end_sec: float | None = Field(None,gt=0,le=300)
    @model_validator(mode="after")
    def bounds(self):
        if self.end_sec is not None and self.end_sec<=self.start_sec:
            raise ValueError('Исчезновение баннера должно быть позже появления')
        if self.x_pct+self.width_pct>100.001 or self.y_pct+self.height_pct>100.001:
            raise ValueError("Баннер должен помещаться в кадре")
        return self


class BatchSelection(StrictModel):
    item_ids: list[UUID] = Field(min_length=1, max_length=100)
    @model_validator(mode="after")
    def unique(self):
        if len(set(self.item_ids)) != len(self.item_ids):
            raise ValueError("Ролик выбран дважды")
        return self


class BatchBannerInput(BatchSelection):
    banner: BannerPlacement | None = None


class SinglePublication(StrictModel):
    account_id: UUID
    scheduled_local: datetime
    timezone: str = Field(min_length=1,max_length=80)
    caption: str = Field('',max_length=10000)


class BatchSubmitInput(BatchSelection):
    preview_output_ids: dict[str, int]
    content_confirmed: bool = False
    checks: list[str] = Field(default_factory=list, max_length=20)
    publishing: PublishingSelection | None = None
    publish: bool = True
    single_publication: SinglePublication | None = None
