from types import SimpleNamespace
import pytest
from app.db.models import ImportStatus,utcnow
from app.services.autopilot_source_availability import provider_recovered

@pytest.mark.asyncio
async def test_cached_file_does_not_claim_that_provider_access_has_recovered():
    state={'version':2,'youtubeDownloadBlockedAt':utcnow().isoformat(),'youtubeDownloadUnavailableUntil':'2099-01-01T00:00:00+00:00'}
    flow=SimpleNamespace(settings_json={'autopilot':dict(state)})
    imported=SimpleNamespace(provider='youtube',status=ImportStatus.ready,finished_at=utcnow(),
        source_metadata_json={'acquisitionMethod':'EXISTING_OPERATOR_CACHE'})
    await provider_recovered(None,flow,imported)
    assert flow.settings_json['autopilot']==state
