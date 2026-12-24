"""Scheduler capacity integration. Approved media and account sessions are fixtures.

The common planner/publisher create actual local Post rows. No network
publisher, model call or live account approval is performed by this test.
"""
from copy import deepcopy
from collections import Counter
from datetime import timedelta
from uuid import uuid4
from sqlalchemy import select,func
from app.db.base import SessionMaker
from app.db.models import (Account,MediaAsset,CreativeCandidate,CreativeSource,CreativeVariant,
                           StudioMediaJob,StudioOutput,Video,Post,utcnow,Platform,AccountStatus,
                           StudioAssetType,StudioAssetStatus,StudioOutputStatus,VideoStatus)
from app.db.auto_creative_models import CreativeFlow,FlowSource,FlowItem,CreativeDistribution
from app.db.autopilot_models import AutoCreativePlacement
from app.services.autopilot_config import state,update_state
from app.services.autopilot_orchestrator import reconcile
from app.services.auto_creatives import render_identity
from test_autopilot_publishing import publication_fixture


async def test_common_reconciliation_creates_150_scheduler_posts_and_repeating_it_creates_no_duplicates(auth_client,monkeypatch):
    # Give the five-day capacity scenario five complete publish windows even
    # when the test itself runs after today's first available slots.
    from app.services import autopilot_schedule
    tomorrow=utcnow().replace(hour=8,minute=0,second=0,microsecond=0)+timedelta(days=1)
    monkeypatch.setattr(autopilot_schedule,'utcnow',lambda:tomorrow)
    data=await publication_fixture(auth_client,monkeypatch)
    async with SessionMaker() as session:
        flow=await session.get(CreativeFlow,data['flow']);base=await session.get(FlowItem,data['item'])
        await session.delete(await session.get(AutoCreativePlacement,data['placement']))
        base.stage='SKIPPED';prototype=deepcopy(base.data_json['plan']);review=deepcopy(base.qa_json)
        first=await session.get(Account,data['account']);accounts=[first]
        for n in range(9):
            account=Account(user_id=flow.user_id,platform=Platform.instagram,login=f'capacity-{n}',password_encrypted='fixture',
                            status=AccountStatus.active,session_data={'fixture':True})
            session.add(account);accounts.append(account)
        await session.flush()
        cfg=state(flow)['configuration']
        update_state(flow,configuration={**cfg,'publishing':{**cfg['publishing'],'accountIds':[str(a.id) for a in accounts],
            'postsPerDay':3,'bufferDays':5,'timezone':'UTC','windowStart':'18:00','windowEnd':'23:00',
            'minimumInterval':90,'randomizeMinutes':15}})
        expected={}
        for n in range(150):
            asset=MediaAsset(user_id=flow.user_id,type=StudioAssetType.video,status=StudioAssetStatus.ready,source_path=f'fixtures/source-{n}.mp4',
                filename=f'Source {n}',duration_ms=28000,width=540,height=960,size_bytes=1,mime_type='video/mp4')
            candidate=CreativeCandidate(user_id=flow.user_id,provider='manual',provider_reference_id=str(uuid4()),
                url=f'https://fixture.invalid/{n}.mp4',title=f'Distinct source {n}')
            session.add_all([asset,candidate]);await session.flush()
            source=FlowSource(creative_flow_id=flow.id,asset_id=asset.id,candidate_id=candidate.id,
                usage_type='OWNED',rights_status='OWNED',rights_confirmed=True)
            job=StudioMediaJob(user_id=flow.user_id,project_id=base.project_id,asset_id=asset.id,
                kind='creative_analysis',status='ready',payload_json={})
            session.add_all([source,job]);await session.flush()
            engine_source=CreativeSource(user_id=flow.user_id,asset_id=asset.id,analysis_status='ready',analysis_job_id=job.id)
            session.add(engine_source);await session.flush()
            vid=uuid4();plan={**deepcopy(prototype),'assetId':str(asset.id),'variantId':str(vid),'analysisJobId':str(job.id)}
            for scene in plan.get('sceneSequence',[]):scene['assetId']=str(asset.id)
            job.result_json={'plans':[plan]}
            variant=CreativeVariant(id=vid,user_id=flow.user_id,project_id=base.project_id,source_id=engine_source.id,
                analysis_job_id=job.id,plan_index=0,generation_seed=n,plan_json=plan)
            video=Video(user_id=flow.user_id,name=f'Approved final fixture {n}',status=VideoStatus.ready,duration_sec=28)
            session.add_all([variant,video]);await session.flush()
            output=StudioOutput(project_id=base.project_id,variant_number=n+100,kind='full',status=StudioOutputStatus.ready,
                output_path=f'fixtures/final-{n}.mp4',video_id=video.id,metadata_json={'creative':plan})
            session.add(output);await session.flush()
            item=FlowItem(creative_flow_id=flow.id,kind='VARIANT',stage='READY_TO_PUBLISH',dedup_key='variant:'+str(vid),
                candidate_id=candidate.id,source_id=source.id,project_id=base.project_id,analysis_job_id=job.id,
                variant_id=vid,preview_output_id=output.id,output_id=output.id,approved_at=utcnow(),
                data_json={'plan':plan,'approvalOrigin':'OPERATOR'},
                qa_json={**review,'reviewHash':render_identity(plan),'outputId':output.id},title=f'Fixture {n}')
            session.add(item);await session.flush();expected[item.id]=(vid,video.id)
        await session.commit()
        await reconcile(session,flow,search=False);await session.commit()
        posts=list(await session.scalars(select(Post)));assert len(posts)==150
        assert sorted(Counter(p.account_id for p in posts).values())==[15]*10
        assert all('18:00'<=p.scheduled_time.strftime('%H:%M')<='23:00' for p in posts)
        placements=list(await session.scalars(select(AutoCreativePlacement).where(AutoCreativePlacement.flow_id==flow.id)))
        assert len(placements)==150 and all(p.status=='SCHEDULED' for p in placements)
        by_post={p.id:p for p in posts}
        for placement in placements:
            item=await session.get(FlowItem,placement.item_id)
            assert (item.variant_id,by_post[placement.post_id].video_id)==expected[item.id]
            assert by_post[placement.post_id].account_id==placement.account_id
        assert await session.scalar(select(func.count()).select_from(CreativeDistribution))==150
        await reconcile(session,flow,search=False);await session.commit()
        assert await session.scalar(select(func.count()).select_from(Post))==150
