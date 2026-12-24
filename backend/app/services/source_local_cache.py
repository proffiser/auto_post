"""Share measured scene/STT facts for identical files independently of flow/design."""
from app.services.ai_cache import AnalysisCache,file_checksum

VERSION='source-local-v1'


async def cache_for(path,owner,language=None):
    checksum=await file_checksum(path)
    cache=AnalysisCache('source_local_facts',VERSION,owner=owner)
    key={'source_checksum':checksum,'language':language or 'auto'}
    def valid(value):
        if not isinstance(value.get('scenes'),list) or not isinstance(value.get('words'),list) or value.get('checksum')!=checksum:
            raise ValueError('Invalid source facts')
        return value
    return checksum,cache,key,await cache.get(key,validate=valid)
