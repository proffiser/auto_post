"""A separate heartbeat proves a live worker/scheduler without buying an external probe."""
import asyncio,os,socket
from app.db.base import SessionMaker
from app.db.models import utcnow
from app.db.resource_models import ResourceWorkerHeartbeat
from app.services.production_operations import enabled


async def heartbeat():
    while True:
        if enabled():
            try:
                from app.services.scheduler import scheduler
                from app.services.tasks import _handlers
                async with SessionMaker() as session:
                    key=socket.gethostname()+':'+str(os.getpid())
                    row=await session.get(ResourceWorkerHeartbeat,key)
                    if row is None:row=ResourceWorkerHeartbeat(worker_key=key);session.add(row)
                    row.last_seen_at=utcnow();row.capabilities_json={'scheduler':bool(scheduler.running),
                        'queue':bool(scheduler.running),'render':bool('studio_generation' in _handlers),
                        'analysis':bool('studio_media' in _handlers),'downloader':bool('studio_import' in _handlers)}
                    await session.commit()
            except Exception:
                from loguru import logger
                logger.exception('Resource worker heartbeat unavailable')
        await asyncio.sleep(15)
