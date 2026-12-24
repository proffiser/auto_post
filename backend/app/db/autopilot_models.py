"""Additional metadata, exceptions and placements over the existing flow/Scheduler."""
import uuid
from datetime import datetime
from sqlalchemy import Boolean,DateTime,ForeignKey,Integer,String,Text,UniqueConstraint,Uuid
from sqlalchemy.orm import Mapped,mapped_column
from app.db.base import Base
from app.db.models import JSONType,BigIntFK,utcnow


class ContentCampaign(Base):
    __tablename__='content_campaigns'
    __table_args__=(UniqueConstraint('user_id','name_key',name='uq_content_campaign_owner_key'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    user_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('users.id',ondelete='CASCADE'),index=True)
    name:Mapped[str]=mapped_column(String(160))
    name_key:Mapped[str]=mapped_column(String(160))
    settings_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    imported_from:Mapped[str|None]=mapped_column(String(160),nullable=True)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)


class AutoCreativeException(Base):
    __tablename__='autocreative_exceptions'
    __table_args__=(UniqueConstraint('flow_id','dedup_key',name='uq_autocreative_exception_key'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    flow_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='CASCADE'),index=True)
    item_id:Mapped[uuid.UUID|None]=mapped_column(Uuid,ForeignKey('creative_flow_items.id',ondelete='SET NULL'),nullable=True,index=True)
    dedup_key:Mapped[str]=mapped_column(String(240))
    category:Mapped[str]=mapped_column(String(32))
    error_code:Mapped[str]=mapped_column(String(80))
    user_message:Mapped[str]=mapped_column(Text)
    recommended_action:Mapped[str]=mapped_column(String(500))
    retry_allowed:Mapped[bool]=mapped_column(Boolean,default=False)
    severity:Mapped[str]=mapped_column(String(16),default='WARNING')
    status:Mapped[str]=mapped_column(String(20),default='OPEN',index=True)
    metadata_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)


class AutoCreativePlacement(Base):
    """A durable content reservation; execution is always an existing Scheduler Post."""
    __tablename__='autocreative_placements'
    __table_args__=(UniqueConstraint('item_id','account_id',name='uq_autocreative_placement_item_account'),)
    id:Mapped[uuid.UUID]=mapped_column(Uuid,primary_key=True,default=uuid.uuid4)
    flow_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('creative_flows.id',ondelete='CASCADE'),index=True)
    item_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('creative_flow_items.id',ondelete='CASCADE'),index=True)
    account_id:Mapped[uuid.UUID]=mapped_column(Uuid,ForeignKey('accounts.id',ondelete='CASCADE'),index=True)
    post_id:Mapped[int|None]=mapped_column(BigIntFK,ForeignKey('posts.id',ondelete='SET NULL'),nullable=True,unique=True)
    platform:Mapped[str]=mapped_column(String(24))
    scheduled_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),index=True)
    status:Mapped[str]=mapped_column(String(24),default='PLANNED',index=True)
    version:Mapped[int]=mapped_column(Integer,default=1)
    metadata_json:Mapped[dict]=mapped_column(JSONType,default=dict)
    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow)
    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=utcnow,onupdate=utcnow)
