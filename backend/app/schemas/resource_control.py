"""Operator-facing resource controls; every hard limit is enforced by the backend."""
from enum import StrEnum
from pydantic import Field,model_validator
from app.schemas.common import CamelModel


class ResourceType(StrEnum):
    YOUTUBE_API='YOUTUBE_API'
    OPENAI_TEXT='OPENAI_TEXT'
    OPENAI_VISION='OPENAI_VISION'
    OPENAI_AUDIO='OPENAI_AUDIO'
    SOURCE_DOWNLOAD='SOURCE_DOWNLOAD'
    LOCAL_ANALYSIS='LOCAL_ANALYSIS'
    PREVIEW_RENDER='PREVIEW_RENDER'
    FULL_RENDER='FULL_RENDER'
    SCHEDULER='SCHEDULER'
    PUBLISHER='PUBLISHER'


class OperationStart(CamelModel):
    goal_ready_creatives:int|None=Field(None,ge=1,le=500)
    youtube_limits:dict[str,int]=Field(default_factory=dict)
    ai_limits:dict[str,float]=Field(default_factory=dict)
    processing_limits:dict[str,int]=Field(default_factory=dict)
    idempotency_key:str|None=Field(None,min_length=8,max_length=160)
    @model_validator(mode='after')
    def valid_limits(self):
        from app.services.resource_policy import limits_for
        limits_for(overrides={'YOUTUBE':self.youtube_limits,'AI':self.ai_limits,'PROCESSING':self.processing_limits})
        return self


class OperationResume(CamelModel):
    youtube_limits:dict[str,int]=Field(default_factory=dict)
    ai_limits:dict[str,float]=Field(default_factory=dict)
    processing_limits:dict[str,int]=Field(default_factory=dict)
    @model_validator(mode='after')
    def valid_limits(self):
        from app.services.resource_policy import limits_for
        limits_for(overrides={'YOUTUBE':self.youtube_limits,'AI':self.ai_limits,'PROCESSING':self.processing_limits})
        return self


class SearchPlanRepairRequest(CamelModel):
    reason:str=Field('',max_length=1000)
