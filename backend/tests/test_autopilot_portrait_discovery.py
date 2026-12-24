from uuid import uuid4
from unittest.mock import AsyncMock
import json
import pytest
from app.core.config import settings
from app.schemas.creative_search import SearchBrief,SearchQueryPlan
from app.services import creative_search


@pytest.mark.parametrize('aware,vertical,expected',[(True,True,True),(True,False,False),(False,True,False)])
async def test_vertical_autopilot_search_requests_native_format_without_changing_legacy_search(monkeypatch,aware,vertical,expected):
    monkeypatch.setattr(settings,'creative_text_api_key','fixture')
    answer=SearchQueryPlan(queries=[{'kind':kind,'query':query} for kind,query in [
        ('DIRECT','winter city walk'),('FORMAT','vertical winter footage'),('FORMAT','winter walk shorts'),
        ('EMOTION','cozy winter atmosphere'),('RELATED','snowy evening street vertical video')]])
    model=AsyncMock(return_value=answer);monkeypatch.setattr(creative_search,'ask_model',model)
    brief=SearchBrief(topic_description='Winter city walks and quiet everyday life',genre_aware=aware,vertical_crop_required=vertical)
    actual=await creative_search.SearchQueryPlanner().plan(brief,owner=uuid4(),flow_id=uuid4())
    assert actual is answer
    payload=json.loads(model.call_args.args[2][0]['text'])
    assert payload['brief']['topic_description']==brief.topic_description
    instructions=model.call_args.args[3]
    assert ('native-vertical' in instructions)==expected
    assert 'Positive examples and feedback' in instructions
