"""Durable production operations and independent resource ledgers."""
import uuid
from datetime import datetime
from sqlalchemy import Boolean,DateTime,ForeignKey,Index,Integer,String,Text,UniqueConstraint,Uuid
from sqlalchemy.orm import Mapped,mapped_column
from app.db.base import Base
from app.db.models import JSONType,utcnow


class AutoCreativeProductionOperation(Base):
    __tablename__='autocreative_production_operations'
    __table_args__=(UniqueConstraint('flow_id','idempotency_key',name='uq_production_operation_intent'),
                   UniqueConstraint('flow_id','active_slot',name='uq_production_operation_active'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    flow_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='CASCADE'),index=True)
    user_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('users.id',ondelete='CASCADE'),index=True)
    campaign_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    idempotency_key:Mapped[str]=mapped_column(String(64))
    deficit_version:Mapped[str]=mapped_column(String(64))
    strategy_version:Mapped[str]=mapped_column(String(64))
    # NULL for released operations: SQL uniqueness permits many historical NULLs.
    active_slot:Mapped[bool|None]=mapped_column(Boolean,nullable=True,default=True)
    goal_ready_creatives:Mapped[int]=mapped_column(Integer)
    goal_pass_sources:Mapped[int]=mapped_column(Integer)
    status:Mapped[str]=mapped_column(String(32),default='CREATED',index=True)
    current_stage:Mapped[str]=mapped_column(String(40),default='BUFFER_CHECK')
    youtube_budget_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    ai_budget_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    processing_budget_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    progress_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    metadata_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    stop_reason:Mapped[str|None]=mapped_column(String(80),nullable=True)
    error_code:Mapped[str|None]=mapped_column(String(80),nullable=True)
    error_message:Mapped[str|None]=mapped_column(Text,nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    started_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    finished_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    expires_at:Mapped[datetime]=mapped_column(DateTime(timezone=True))
    next_action_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)


class OperationResourceBudget(Base):
    __tablename__='autocreative_resource_budgets'
    __table_args__=(UniqueConstraint('operation_id','kind',name='uq_operation_resource_budget'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    operation_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('autocreative_production_operations.id',ondelete='CASCADE'),index=True)
    kind:Mapped[str]=mapped_column(String(20))
    limits_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    used_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)


class ResourceUsageEvent(Base):
    __tablename__='autocreative_resource_usage'
    __table_args__=(UniqueConstraint('operation_id','dedup_key',name='uq_resource_usage_intent'),
                   Index('ix_resource_usage_scope','flow_id','resource_type','started_at'))
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    operation_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,ForeignKey('autocreative_production_operations.id',ondelete='SET NULL'),nullable=True,index=True)
    flow_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='SET NULL'),nullable=True,index=True)
    user_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True,index=True)
    resource_type:Mapped[str]=mapped_column(String(32),index=True)
    environment:Mapped[str]=mapped_column(String(24),default='development',index=True)
    dedup_key:Mapped[str]=mapped_column(String(240))
    provider:Mapped[str|None]=mapped_column(String(40),nullable=True)
    method:Mapped[str|None]=mapped_column(String(80),nullable=True)
    normalized_query:Mapped[str|None]=mapped_column(String(500),nullable=True)
    request_count:Mapped[int]=mapped_column(Integer,default=0)
    quota_units:Mapped[int]=mapped_column(Integer,default=0)
    cache_hit:Mapped[bool]=mapped_column(Boolean,default=False)
    retry:Mapped[bool]=mapped_column(Boolean,default=False)
    retry_reason:Mapped[str|None]=mapped_column(String(80),nullable=True)
    result_count:Mapped[int]=mapped_column(Integer,default=0)
    unique_result_count:Mapped[int]=mapped_column(Integer,default=0)
    reserved_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    measured_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    status:Mapped[str]=mapped_column(String(32),default='RESERVED',index=True)
    error_code:Mapped[str|None]=mapped_column(String(80),nullable=True)
    started_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    finished_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)


# One authoritative provider/processing ledger, not competing HTTP counters.
ProviderUsageEvent=ResourceUsageEvent
ProcessingUsageEvent=ResourceUsageEvent


class OperationQuery(Base):
    __tablename__='autocreative_operation_queries'
    __table_args__=(UniqueConstraint('operation_id','query_hash',name='uq_operation_query'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    operation_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('autocreative_production_operations.id',ondelete='CASCADE'),index=True)
    query_hash:Mapped[str]=mapped_column(String(64))
    normalized_query:Mapped[str]=mapped_column(String(500))
    status:Mapped[str]=mapped_column(String(24),default='RESERVED')
    metadata_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)


class CandidateReserve(Base):
    __tablename__='autocreative_candidate_reserve'
    __table_args__=(UniqueConstraint('flow_id','candidate_id',name='uq_candidate_reserve'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    flow_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='CASCADE'),index=True)
    candidate_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('creative_candidates.id',ondelete='CASCADE'),index=True)
    operation_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,nullable=True)
    status:Mapped[str]=mapped_column(String(24),default='AVAILABLE',index=True)
    semantic_score:Mapped[int|None]=mapped_column(Integer,nullable=True)
    video_gate_status:Mapped[str|None]=mapped_column(String(24),nullable=True)
    source_status:Mapped[str|None]=mapped_column(String(24),nullable=True)
    metadata_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    reserved_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    expires_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    used_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)


class ProviderSearchCache(Base):
    __tablename__='autocreative_provider_search_cache'
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    cache_key:Mapped[str]=mapped_column(String(64),unique=True)
    provider:Mapped[str]=mapped_column(String(32),default='youtube')
    value_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    expires_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),index=True)


class ResourceWorkerHeartbeat(Base):
    __tablename__='autocreative_resource_worker_heartbeats'
    worker_key:Mapped[str]=mapped_column(String(100),primary_key=True)
    capabilities_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    last_seen_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)


class ResourceCircuitBreaker(Base):
    __tablename__='autocreative_resource_circuit_breakers'
    __table_args__=(UniqueConstraint('environment','scope_key',name='uq_resource_circuit_scope'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    environment:Mapped[str]=mapped_column(String(24),index=True)
    scope_key:Mapped[str]=mapped_column(String(240))
    status:Mapped[str]=mapped_column(String(20),default='CLOSED')
    reason:Mapped[str|None]=mapped_column(String(80),nullable=True)
    opened_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
    reset_at:Mapped[datetime|None]=mapped_column(DateTime(timezone=True),nullable=True)
