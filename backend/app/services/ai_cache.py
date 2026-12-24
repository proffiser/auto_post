"""Versioned owner-isolated facts, never a cross-strategy publishing approval."""
import asyncio,hashlib
from pathlib import Path
from sqlalchemy import select
from app.core.config import settings
from app.db.base import SessionMaker
from app.db.ai_models import AIAnalysisCache
from app.db.models import utcnow
from app.services.ai_policy import ai_context,digest,scoped_context
from app.services.ai_budget import utc,lock_environment


async def file_checksum(path):
    def read():
        with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
    return await asyncio.to_thread(read)


class AnalysisCache:
    def __init__(self,kind,version,*,owner=None,model_family=None):
        self.kind=kind;self.version=version;self.owner=owner or ai_context.get().user_id
        self.model_family=model_family

    def identity(self,key):
        return digest({'input':key,'version':self.version,'model_family':self.model_family})

    async def get(self,key,*,validate=None):
        if not self.owner or ai_context.get().force_recheck:return None
        async with SessionMaker() as session:
            row=await session.scalar(select(AIAnalysisCache).where(
                AIAnalysisCache.owner_key==settings.ai_environment+':'+str(self.owner),
                AIAnalysisCache.kind==self.kind,AIAnalysisCache.cache_key==self.identity(key),
                AIAnalysisCache.status=='READY'))
            if not row or row.expires_at and utc(row.expires_at)<=utcnow():return None
            try:value=validate(row.value_json) if validate else row.value_json
            except (ValueError,KeyError,TypeError):return None
        from app.services.ai_gateway import record_external_cache_hit
        # OCR, STT and measured-frame reuse is useful, but is not a saved
        # OpenAI request and must not inflate the AI cache-hit rate.
        if self.kind not in {'source_local_facts','source_frames','local_variant_plans'}:
            with scoped_context(user_id=self.owner):
                await record_external_cache_hit(self.kind,ai_context.get(),self.identity(key))
        return value

    async def put(self,key,value,*,ttl_seconds=None):
        if not self.owner:return
        from datetime import timedelta
        async with SessionMaker() as session:
            await lock_environment(session,settings.ai_environment)
            ident=self.identity(key)
            row=await session.scalar(select(AIAnalysisCache).where(
                AIAnalysisCache.owner_key==settings.ai_environment+':'+str(self.owner),
                AIAnalysisCache.kind==self.kind,AIAnalysisCache.cache_key==ident).with_for_update())
            if row is None:
                row=AIAnalysisCache(owner_key=settings.ai_environment+':'+str(self.owner),kind=self.kind,
                    cache_key=ident,version=self.version);session.add(row)
            row.status='READY';row.value_json=value;row.created_at=utcnow()
            row.expires_at=utcnow()+timedelta(seconds=ttl_seconds) if ttl_seconds else None
            await session.commit()
