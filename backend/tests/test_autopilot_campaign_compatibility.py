"""Equivalent stored campaign defaults must not strand an approved publication."""
import pytest
from sqlalchemy import select,func
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import Post
from app.db.auto_creative_models import CreativeFlow
from app.db.autopilot_models import ContentCampaign,AutoCreativePlacement
from app.schemas.autopilot import CampaignProfile
from app.services.autopilot_config import configuration,state
from app.services.autopilot_actions import publish_placement
from test_autopilot_publishing import publication_fixture


async def test_missing_stored_defaults_do_not_require_reconfirmation_or_duplicate_posts(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow'])
        campaign=await session.get(ContentCampaign,configuration(flow).campaign_id)
        profile=CampaignProfile.model_validate(state(flow)['campaignSnapshot'])
        campaign.settings_json=profile.model_dump(mode='json',by_alias=True,exclude_defaults=True)
        assert campaign.settings_json!=state(flow)['campaignSnapshot']
        placement=await session.get(AutoCreativePlacement,data['placement'])
        await publish_placement(session,flow,placement)
        await publish_placement(session,flow,placement)
        await session.commit()
        assert placement.status=='SCHEDULED'
        assert await session.scalar(select(func.count()).select_from(Post))==1


@pytest.mark.parametrize('change',[{'language':'en'},{'offer':'Different offer'},{'complianceConfirmed':False}])
async def test_changed_campaign_still_blocks_the_shared_publisher(auth_client,monkeypatch,change):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow'])
        campaign=await session.get(ContentCampaign,configuration(flow).campaign_id)
        campaign.settings_json={**campaign.settings_json,**change}
        assert CampaignProfile.model_validate(campaign.settings_json)!=CampaignProfile.model_validate(state(flow)['campaignSnapshot'])
        with pytest.raises(Invalid) as caught:
            await publish_placement(session,flow,await session.get(AutoCreativePlacement,data['placement']))
        assert caught.value.code=='CAMPAIGN_SETTINGS_CHANGED'
        assert await session.scalar(select(func.count()).select_from(Post))==0
