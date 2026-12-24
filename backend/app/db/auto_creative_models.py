"""Flow-owned links keep shared references, assets and engine jobs reusable."""
import uuid
from datetime import datetime
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base
from app.db.models import JSONType, BigIntFK, utcnow


class CreativeFlow(Base):
    __tablename__ = "creative_flows"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(24), default="DRAFT", index=True)
    settings_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class FlowSource(Base):
    __tablename__ = "creative_flow_sources"
    __table_args__ = (UniqueConstraint("creative_flow_id", "asset_id", name="uq_flow_source_asset"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_flows.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("studio_media_assets.id", ondelete="CASCADE"))
    usage_type: Mapped[str] = mapped_column(String(32), default="UNKNOWN")
    rights_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    evidence: Mapped[str] = mapped_column(Text, default="")
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("creative_candidates.id", ondelete="SET NULL"), nullable=True)
    origin: Mapped[str] = mapped_column(String(30), default="USER_PROVIDED")
    usage_mode: Mapped[str] = mapped_column(String(24), default="DIRECT_SOURCE")
    rights_status: Mapped[str] = mapped_column(String(32), default="UNKNOWN")
    rights_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rights_confirmed_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FlowItem(Base):
    __tablename__ = "creative_flow_items"
    __table_args__ = (UniqueConstraint("creative_flow_id", "dedup_key", name="uq_flow_item_key"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_flows.id", ondelete="CASCADE"), index=True)
    dedup_key: Mapped[str] = mapped_column(String(180))
    kind: Mapped[str] = mapped_column(String(20), default="IDEA")
    stage: Mapped[str] = mapped_column(String(32), default="IDEAS", index=True)
    title: Mapped[str] = mapped_column(String(500), default="")
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("creative_candidates.id", ondelete="SET NULL"), nullable=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("creative_flow_sources.id", ondelete="SET NULL"), nullable=True)
    project_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("studio_projects.id", ondelete="SET NULL"), nullable=True)
    analysis_job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("studio_media_jobs.id", ondelete="SET NULL"), nullable=True)
    variant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("studio_creative_variants.id", ondelete="SET NULL"), nullable=True)
    preview_output_id: Mapped[int | None] = mapped_column(BigIntFK, ForeignKey("studio_outputs.id", ondelete="SET NULL"), nullable=True)
    output_id: Mapped[int | None] = mapped_column(BigIntFK, ForeignKey("studio_outputs.id", ondelete="SET NULL"), nullable=True)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("creative_flow_items.id", ondelete="SET NULL"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    winner_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    data_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    qa_json: Mapped[dict] = mapped_column(JSONType, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class CreativeFlowJob(Base):
    __tablename__ = "creative_flow_jobs"
    __table_args__ = (UniqueConstraint("creative_flow_id", "key", name="uq_flow_job_key"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_flows.id", ondelete="CASCADE"), index=True)
    operation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("creative_flow_items.id", ondelete="SET NULL"), nullable=True)
    key: Mapped[str] = mapped_column(String(180))
    stage: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CreativeDistribution(Base):
    __tablename__ = "creative_flow_distributions"
    __table_args__ = (UniqueConstraint("variant_id", "account_id", name="uq_flow_variant_account"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_flows.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_flow_items.id", ondelete="CASCADE"), index=True)
    variant_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("studio_creative_variants.id", ondelete="CASCADE"))
    account_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("accounts.id", ondelete="CASCADE"))
    post_id: Mapped[int] = mapped_column(BigIntFK, ForeignKey("posts.id", ondelete="CASCADE"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DownloadSourceJob(Base):
    """Durable operation over the shared importer, analyzer and renderer."""
    __tablename__ = "creative_source_download_jobs"
    __table_args__ = (UniqueConstraint("creative_flow_id", "candidate_id", name="uq_source_download_flow_candidate"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_flows.id", ondelete="CASCADE"), index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_candidates.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("creative_flow_items.id", ondelete="CASCADE"))
    import_job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("studio_import_jobs.id", ondelete="SET NULL"), nullable=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("creative_flow_sources.id", ondelete="SET NULL"), nullable=True)
    provider: Mapped[str] = mapped_column(String(32))
    source_url: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(24), default="QUEUED", index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0)
    output_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_size: Mapped[int | None] = mapped_column(BigIntFK, nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    codec: Mapped[str | None] = mapped_column(String(40), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SourceScene(Base):
    """Persist the existing analyzer's catalog; unobserved scores stay null."""
    __tablename__ = "creative_source_scenes"
    __table_args__ = (UniqueConstraint("source_id", "scene_index", name="uq_source_scene_index"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("studio_creative_sources.id", ondelete="CASCADE"), index=True)
    scene_index: Mapped[int] = mapped_column(Integer)
    start_time: Mapped[float] = mapped_column(Float)
    end_time: Mapped[float] = mapped_column(Float)
    duration: Mapped[float] = mapped_column(Float)
    scene_type: Mapped[str] = mapped_column(String(24))
    transcript: Mapped[str] = mapped_column(Text, default="")
    ocr_text: Mapped[str] = mapped_column(Text, default="")
    preview_frame: Mapped[str | None] = mapped_column(Text, nullable=True)
    hook_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    reaction_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    payoff_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    motion_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    emotion_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    metadata_json: Mapped[dict] = mapped_column(JSONType, default=dict)


class CreativeSearchRun(Base):
    __tablename__ = 'creative_flow_search_runs'
    id: Mapped[uuid.UUID] = mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='CASCADE'),index=True)
    status: Mapped[str] = mapped_column(String(24),default='RUNNING')
    brief_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    plan_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    result_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    error_message: Mapped[str | None] = mapped_column(Text,nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)


class VideoSuitabilityAnalysis(Base):
    __tablename__ = 'creative_video_suitability'
    __table_args__ = (UniqueConstraint('creative_flow_id','candidate_id','brief_hash',name='uq_flow_candidate_gate'),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='CASCADE'),index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('creative_candidates.id',ondelete='CASCADE'),index=True)
    import_job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid,ForeignKey('studio_import_jobs.id',ondelete='SET NULL'),nullable=True)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid,ForeignKey('studio_media_assets.id',ondelete='SET NULL'),nullable=True)
    brief_hash: Mapped[str] = mapped_column(String(64))
    brief_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    status: Mapped[str] = mapped_column(String(24),default='QUEUED',index=True)
    attempt: Mapped[int] = mapped_column(Integer,default=0)
    result_json: Mapped[dict] = mapped_column(JSONType,default=dict)
    error_code: Mapped[str | None] = mapped_column(String(80),nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text,nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)


class CandidateFeedback(Base):
    __tablename__ = 'creative_candidate_feedback'
    id: Mapped[uuid.UUID] = mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    creative_flow_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='CASCADE'),index=True)
    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('creative_candidates.id',ondelete='CASCADE'),index=True)
    feedback_type: Mapped[str] = mapped_column(String(32))
    comment: Mapped[str] = mapped_column(Text,default='')
    created_by: Mapped[uuid.UUID] = mapped_column(Uuid,ForeignKey('users.id',ondelete='CASCADE'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),default=utcnow)
