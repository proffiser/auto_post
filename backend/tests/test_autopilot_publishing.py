"""The v2 calendar must create a real shared Scheduler post, exactly once."""
from datetime import timedelta
from uuid import UUID
import pytest
from sqlalchemy import select,func
from app.core.config import settings
from app.core.errors import Invalid
from app.db.base import SessionMaker
from app.db.models import Account,Post,Video,StudioOutput,utcnow
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeDistribution
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_config import update_state
from app.services.autopilot_actions import review,publish_placement
from app.services.autopilot_accounts import selected_accounts,readiness
from test_autopilot_actions import reviewed_fixture


async def publication_fixture(client,monkeypatch):
    data=await reviewed_fixture(client,monkeypatch)
    monkeypatch.setattr(settings,'auto_creatives_v2_publishing_enabled',True)
    monkeypatch.setattr(settings,'vmos_only_publishing',False)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);item=await s.get(FlowItem,data['item'])
        await review(s,flow,item,item.preview_output_id,True)
        update_state(flow,trialOnly=False)
        cfg=flow.settings_json['autopilot']['configuration']
        cfg={**cfg,'publishing':{**cfg['publishing'],'autoDescription':False,'caption':'Final approved caption'}}
        update_state(flow,configuration=cfg)
        account=(await selected_accounts(s,flow))[0]
        video=Video(user_id=flow.user_id,name='Final v2 render',status='ready',duration_sec=22)
        s.add(video);await s.flush()
        output=await s.get(StudioOutput,data['preview']);output.video_id=video.id
        item.output_id=output.id;item.stage='READY_TO_PUBLISH'
        placement=AutoCreativePlacement(flow_id=flow.id,item_id=item.id,account_id=account.id,platform='instagram',
            scheduled_at=utcnow()+timedelta(days=2),status='PLANNED',metadata_json={})
        s.add(placement);await s.commit()
        return {**data,'placement':placement.id,'account':account.id}


async def test_v2_approved_placement_creates_one_real_post_through_shared_scheduler(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);placement=await s.get(AutoCreativePlacement,data['placement'])
        await publish_placement(s,flow,placement);await s.commit()
        assert placement.status=='SCHEDULED' and placement.post_id
        post=await s.get(Post,placement.post_id)
        assert post.account_id==data['account'] and post.caption=='Final approved caption'
        assert post.scheduled_time==placement.scheduled_at.replace(tzinfo=None)
        assert await s.scalar(select(func.count()).select_from(CreativeDistribution))==1
        await publish_placement(s,flow,placement);await s.commit()
        assert await s.scalar(select(func.count()).select_from(Post))==1


async def test_network_hold_excludes_account_and_does_not_create_scheduler_post(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);account=await s.get(Account,data['account'])
        account.classification_json={**account.classification_json,'network_hold':{'reason':'DEVICE_PROXY_UNAVAILABLE'}}
        assert not (await readiness(s,flow,account))['ready']
        with pytest.raises(Invalid) as exc:await publish_placement(s,flow,await s.get(AutoCreativePlacement,data['placement']))
        assert exc.value.code=='ACCOUNT_NOT_READY'
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_qa_failure_blocks_v2_scheduler_post(auth_client,monkeypatch):
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as s:
        item=await s.get(FlowItem,data['item']);item.qa_json={**item.qa_json,'status':'FAILED','errors':['Broken video']}
        with pytest.raises(Invalid) as exc:await publish_placement(s,await s.get(CreativeFlow,data['flow']),await s.get(AutoCreativePlacement,data['placement']))
        assert exc.value.code=='QA_FAILED'
        assert await s.scalar(select(func.count()).select_from(Post))==0


async def test_v2_automation_flag_does_not_enable_legacy_auto_or_skip_calibration(auth_client,monkeypatch):
    from app.services.autopilot_service import automatic_blockers
    data=await reviewed_fixture(auth_client,monkeypatch)
    monkeypatch.setattr(settings,'auto_creatives_auto_enabled',False)
    monkeypatch.setattr(settings,'auto_creatives_v2_auto_enabled',True)
    monkeypatch.setattr(settings,'auto_creatives_v2_publishing_enabled',True)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,data['flow']);update_state(flow,trialOnly=False)
        reasons=await automatic_blockers(s,flow)
        assert 'не завершена калибровка' in reasons
        assert 'автопубликация не разрешена на стенде' not in reasons
        assert settings.auto_creatives_auto_enabled is False
