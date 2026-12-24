"""Usage, budgets and caches over the existing flow/source/job identities."""
import uuid
from datetime import datetime
from decimal import Decimal
from sqlalchemy import Boolean,DateTime,Index,Integer,Numeric,String,Text,UniqueConstraint,Uuid
from sqlalchemy.orm import Mapped,mapped_column
from app.db.base import Base
from app.db.models import JSONType,utcnow

Money=Numeric(18,9)


class AIUsageEvent(Base):
    __tablename__='ai_usage_events'
    __table_args__=(Index('ix_ai_usage_scope_time','environment','flow_id','started_at'),
                   Index('ix_ai_usage_request_hash','request_hash','started_at'))
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    request_id:Mapped[str]=mapped_column(String(100),unique=True)
    provider_request_id:Mapped[str|None]=mapped_column(String(160),nullable=True)
    previous_request_id:Mapped[str|None]=mapped_column(String(100),nullable=True)
    environment:Mapped[str]=mapped_column(String(24),index=True)
    openai_project_id:Mapped[str]=mapped_column(String(120),default='')
    api_key_id_masked:Mapped[str]=mapped_column(String(40),default='')
    user_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True,index=True)
    flow_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True,index=True)
    operation_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True,index=True)
    campaign_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True,index=True)
    candidate_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    source_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    variant_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    source_checksum:Mapped[str|None]=mapped_column(String(64),nullable=True,index=True)
    operation_type:Mapped[str]=mapped_column(String(64),index=True)
    model:Mapped[str]=mapped_column(String(120),default='')
    execution_mode:Mapped[str]=mapped_column(String(16),default='REALTIME')
    budget_bucket:Mapped[str]=mapped_column(String(24),default='discovery',index=True)
    request_hash:Mapped[str]=mapped_column(String(64))
    input_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    cached_input_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    output_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    audio_input_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    audio_output_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    image_count:Mapped[int]=mapped_column(Integer,default=0)
    image_detail:Mapped[str|None]=mapped_column(String(16),nullable=True)
    frame_count:Mapped[int]=mapped_column(Integer,default=0)
    reserved_cost_usd:Mapped[Decimal]=mapped_column(Money,default=Decimal('0'))
    estimated_cost_usd:Mapped[Decimal|None]=mapped_column(Money,nullable=True)
    cache_hit:Mapped[bool]=mapped_column(Boolean,default=False,index=True)
    retry_reason:Mapped[str|None]=mapped_column(String(64),nullable=True)
    changed_parameters:Mapped[dict]=mapped_column(JSONType,default=dict)
    attempt_number:Mapped[int]=mapped_column(Integer,default=1)
    started_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,index=True)
    finished_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    status:Mapped[str]=mapped_column(String(32),default='RESERVED',index=True)
    error_code:Mapped[str|None]=mapped_column(String(80),nullable=True)


class AIPriceProfile(Base):
    __tablename__='ai_price_profiles'
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    provider:Mapped[str]=mapped_column(String(40),default='openai')
    model:Mapped[str]=mapped_column(String(120),index=True)
    input_price:Mapped[Decimal]=mapped_column(Money)
    cached_input_price:Mapped[Decimal]=mapped_column(Money)
    output_price:Mapped[Decimal]=mapped_column(Money)
    audio_input_price:Mapped[Decimal|None]=mapped_column(Money,nullable=True)
    audio_output_price:Mapped[Decimal|None]=mapped_column(Money,nullable=True)
    batch_multiplier:Mapped[Decimal]=mapped_column(Numeric(8,5),default=Decimal('1'))
    effective_from:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    effective_to:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)


class AIBudgetPolicy(Base):
    __tablename__='ai_budget_policies'
    __table_args__=(UniqueConstraint('environment','scope_key',name='uq_ai_budget_scope'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    environment:Mapped[str]=mapped_column(String(24),index=True)
    scope_key:Mapped[str]=mapped_column(String(240))
    user_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    flow_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    campaign_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    source_checksum:Mapped[str|None]=mapped_column(String(64),nullable=True)
    operation_type:Mapped[str|None]=mapped_column(String(64),nullable=True)
    model:Mapped[str|None]=mapped_column(String(120),nullable=True)
    daily_limit_usd:Mapped[Decimal]=mapped_column(Money)
    daily_limit_requests:Mapped[int]=mapped_column(Integer)
    source_limit_usd:Mapped[Decimal|None]=mapped_column(Money,nullable=True)
    source_limit_requests:Mapped[int|None]=mapped_column(Integer,nullable=True)
    enabled:Mapped[bool]=mapped_column(Boolean,default=True)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)


class AICircuitBreaker(Base):
    __tablename__='ai_circuit_breakers'
    __table_args__=(UniqueConstraint('environment','scope_key',name='uq_ai_circuit_scope'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    environment:Mapped[str]=mapped_column(String(24),index=True)
    scope_key:Mapped[str]=mapped_column(String(240))
    status:Mapped[str]=mapped_column(String(20),default='CLOSED')
    reason:Mapped[str|None]=mapped_column(String(80),nullable=True)
    opened_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    reset_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)


class AIAnalysisCache(Base):
    __tablename__='ai_analysis_cache'
    __table_args__=(UniqueConstraint('owner_key','kind','cache_key',name='uq_ai_cache_key'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    owner_key:Mapped[str]=mapped_column(String(64))
    kind:Mapped[str]=mapped_column(String(64),index=True)
    cache_key:Mapped[str]=mapped_column(String(64))
    version:Mapped[str]=mapped_column(String(120))
    status:Mapped[str]=mapped_column(String(20),default='READY')
    value_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    request_id:Mapped[str|None]=mapped_column(String(100),nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    expires_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)


class AIBatchJob(Base):
    __tablename__='ai_batch_jobs'
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    environment:Mapped[str]=mapped_column(String(24),index=True)
    provider_batch_id:Mapped[str|None]=mapped_column(String(160),nullable=True,unique=True)
    input_file_id:Mapped[str|None]=mapped_column(String(160),nullable=True)
    output_file_id:Mapped[str|None]=mapped_column(String(160),nullable=True)
    status:Mapped[str]=mapped_column(String(32),default='QUEUED',index=True)
    request_ids:Mapped[list]=mapped_column(JSONType,default=list)
    requests_json:Mapped[list]=mapped_column(JSONType,default=list)
    error_code:Mapped[str|None]=mapped_column(String(80),nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)
