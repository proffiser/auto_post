"""Database-level rolling capacity checks; media and account sessions are fixtures."""
from datetime import UTC,datetime,timedelta
from uuid import uuid4
from sqlalchemy import select
from app.db.base import SessionMaker
from app.db.models import Account,CreativeCandidate,CreativeVariant,Post,Video,Platform
from app.db.auto_creative_models import CreativeFlow,FlowItem,CreativeDistribution
from app.services.autopilot_config import configuration,update_state
from app.services.autopilot_schedule import reserve
from app.services.autopilot_views import buffer_state
from test_autopilot_actions import reviewed_fixture


async def test_real_reservations_fill_150_slots_and_next_day_requests_only_missing_30(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch)
    now=datetime(2026,12,7,9,tzinfo=UTC)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);base=await session.get(FlowItem,data['item'])
        prototype=await session.get(CreativeVariant,base.variant_id)
        first=await session.scalar(select(Account).where(Account.user_id==flow.user_id))
        accounts=[first]
        for n in range(9):
            account=Account(user_id=flow.user_id,platform=Platform.instagram,login=f'rolling-fixture-{n}',
                password_encrypted='fixture',status='active',session_data={'fixture':True})
            session.add(account);accounts.append(account)
        await session.flush()
        cfg=configuration(flow).model_dump(mode='json',by_alias=True)
        cfg['publishing'].update(accountIds=[str(a.id) for a in accounts],postsPerDay=3,bufferDays=5,
            timezone='UTC',windowStart='18:00',windowEnd='23:00',minimumInterval=90,randomizeMinutes=15)
        update_state(flow,configuration=cfg)
        async def make_items(count):
            result=[]
            for n in range(count):
                candidate=CreativeCandidate(user_id=flow.user_id,provider='manual',provider_reference_id=str(uuid4()),
                    url='https://example.test/fixture.mp4',title='Distinct source fixture')
                session.add(candidate);await session.flush()
                variant=CreativeVariant(user_id=flow.user_id,project_id=prototype.project_id,source_id=prototype.source_id,
                    analysis_job_id=prototype.analysis_job_id,plan_index=1000+len(all_items)+n,generation_seed=n,plan_json={})
                session.add(variant);await session.flush()
                item=FlowItem(creative_flow_id=flow.id,kind='VARIANT',stage='READY_TO_PUBLISH',
                    dedup_key='variant:'+str(variant.id),candidate_id=candidate.id,variant_id=variant.id,
                    source_id=base.source_id,project_id=base.project_id,output_id=data['preview'],approved_at=now,
                    qa_json={'status':'PASSED','errors':[],'warnings':[]},data_json={'plan':{'language':'ru'}},title='Fixture')
                session.add(item);result.append(item)
            await session.flush();return result
        all_items=[];all_items.extend(await make_items(150))
        planned=await reserve(session,flow,accounts,all_items,now=now)
        assert len(planned)==150
        assert not await reserve(session,flow,accounts,all_items,now=now),'Reconciliation must be idempotent'
        video=Video(user_id=flow.user_id,name='Scheduler fixture',status='ready',duration_sec=22)
        session.add(video);await session.flush()
        by_item={i.id:i for i in all_items}
        for p in planned:
            post=Post(account_id=p.account_id,video_id=video.id,status='scheduled',scheduled_time=p.scheduled_at,caption='Fixture')
            session.add(post);await session.flush();p.post_id=post.id;p.status='SCHEDULED';by_item[p.item_id].stage='SCHEDULED'
        await session.flush()
        current=await buffer_state(session,flow,accounts,all_items,now=now)
        assert (current['requiredCount'],current['scheduledCount'],current['missingCount'],current['discoveryNeeded'])==(150,150,0,0)
        tomorrow=now+timedelta(days=1)
        for p in planned:
            if p.scheduled_at<tomorrow:
                p.status='PUBLISHED';by_item[p.item_id].stage='PUBLISHED'
                post=await session.get(Post,p.post_id);post.status='published';post.actual_time=p.scheduled_at
        await session.flush()
        next_day=await buffer_state(session,flow,accounts,all_items,now=tomorrow)
        assert (next_day['scheduledCount'],next_day['missingCount'],next_day['discoveryNeeded'])==(120,30,30)
        new=await make_items(30);all_items.extend(new)
        replenished=await reserve(session,flow,accounts,all_items,now=tomorrow)
        assert len(replenished)==30 and all(p.scheduled_at.date()==now.date()+timedelta(days=5) for p in replenished)
        assert len({(p.account_id,p.item_id) for p in planned+replenished})==180
        assert not await reserve(session,flow,accounts,all_items,now=tomorrow)


async def test_batched_history_still_blocks_a_used_variant_only_for_its_account(auth_client,monkeypatch):
    data=await reviewed_fixture(auth_client,monkeypatch)
    now=datetime(2026,12,7,9,tzinfo=UTC)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);item=await session.get(FlowItem,data['item'])
        first=await session.scalar(select(Account).where(Account.user_id==flow.user_id))
        second=Account(user_id=flow.user_id,platform=Platform.instagram,login='other-history-fixture',
            password_encrypted='fixture',status='active',session_data={'fixture':True})
        session.add(second);await session.flush()
        video=Video(user_id=flow.user_id,name='Prior published fixture',status='ready',duration_sec=22)
        session.add(video);await session.flush()
        from app.db.models import PostStatus
        post=Post(account_id=first.id,video_id=video.id,status=PostStatus.published,scheduled_time=now-timedelta(days=3),
            actual_time=now-timedelta(days=3),caption='Fixture')
        session.add(post);await session.flush()
        session.add(CreativeDistribution(creative_flow_id=flow.id,item_id=item.id,variant_id=item.variant_id,
            account_id=first.id,post_id=post.id));await session.flush()
        item.stage='READY_TO_PUBLISH';item.approved_at=now;item.output_id=data['preview']
        planned=await reserve(session,flow,[first,second],[item],now=now)
        assert len(planned)==1 and planned[0].account_id==second.id
