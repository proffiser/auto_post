"""The results endpoint reports actual social reactions and preserves absent measurements."""
import pytest
from app.db.base import SessionMaker
from app.db.models import Post,utcnow
from app.db.auto_creative_models import CreativeFlow
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_actions import publish_placement
from test_autopilot_publishing import publication_fixture


@pytest.mark.parametrize('measured,value',[(False,None),(True,0),(True,12)])
async def test_social_reactions_keep_zero_distinct_from_unavailable(auth_client,monkeypatch,measured,value):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);placement=await s.get(AutoCreativePlacement,data['placement'])
        await publish_placement(s,flow,placement)
        post=await s.get(Post,placement.post_id)
        post.status='published';post.actual_time=utcnow()
        post.stats_json={'collected_at':utcnow().isoformat(),'views':100,'likes':value,'comments':value,'shares':value} if measured else {}
        await s.commit()
    response=await auth_client.get(f'/auto-creatives/flows/{data["flow"]}/performance')
    assert response.status_code==200,response.text
    result=response.json();assert result['published']==1 and result['measured']==int(measured)
    for metric in ('likes','comments','shares'):assert result['totals'][metric]==value
    assert result['totals']['saves'] is None
    assert result['totals']['revenue'] is None
