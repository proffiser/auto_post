"""Flow integration tests exercise the actual editing and scheduling adapters."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID
import importlib.util

import pytest
from sqlalchemy import select, func
from app.db.base import SessionMaker
from app.db.models import (User, Account, MediaAsset, StudioAssetType, StudioAssetStatus,
    CreativeCandidate, CreativeSource, CreativeVariant, StudioMediaJob, StudioOutput,
    StudioOutputStatus, Video, VideoStatus, Post, PostStatus, Base)
from app.db.auto_creative_models import CreativeFlow, FlowSource, FlowItem, CreativeFlowJob, CreativeDistribution
from app.services import auto_creatives as service
from app.services.creative_diversity import build_diverse_plans, scene_catalog
from app.services.ffmpeg import MediaInfo
from app.core.config import settings
from app.core.crypto import encrypt
from app.api.routes import studio


async def seed(client):
    async with SessionMaker() as s:
        owner=await s.scalar(select(User))
        account=Account(user_id=owner.id,login="synthetic_owner",password_encrypted=encrypt("Synthetic-password"),status="active",platform="tiktok")
        asset=MediaAsset(user_id=owner.id,type=StudioAssetType.video,source_path="test/owned.mp4",
            filename="owned.mp4",mime_type="video/mp4",size_bytes=1024,duration_ms=64000,
            width=1080,height=1920,status=StudioAssetStatus.ready,metadata_json={})
        s.add_all([account,asset]);await s.commit()
        owner_id,aid,asset_id=owner.id,account.id,asset.id
    response=await client.post("/auto-creatives/flows",json={"name":"Test flow",
        "generationSettings":{"semanticAnalysis":False},
        "discoverySettings":{"automatic":False,"sources":["manual"]},
        "publishingSettings":{"accountIds":[str(aid)],"timezone":"UTC","windowStart":"00:01","windowEnd":"23:59","randomizeMinutes":0}})
    assert response.status_code==201,response.text
    return owner_id,aid,asset_id,UUID(response.json()["id"])


async def test_flow_is_persistent_and_cross_owner_access_is_denied(auth_client,client):
    owner,aid,asset_id,fid=await seed(auth_client)
    got=await auth_client.get("/auto-creatives/flows")
    assert got.json()["items"][0]["generationSettings"]["variants"]==5
    assert got.json()["items"][0]["accountCount"]==1
    await client.post("/auth/logout")
    other=await client.post("/auth/register",json={"name":"Other","email":"other@example.com","password":"Secret123!"})
    assert other.status_code==201,other.text
    for endpoint in [f"/auto-creatives/flows/{fid}",f"/auto-creatives/flows/{fid}/sources",f"/auto-creatives/flows/{fid}/items",f"/auto-creatives/flows/{fid}/performance"]:
        assert (await client.get(endpoint)).status_code==404


async def test_reference_cannot_be_laundered_by_selecting_another_source(auth_client):
    owner,aid,asset_id,fid=await seed(auth_client)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        bad=FlowSource(creative_flow_id=fid,asset_id=asset_id,usage_type="REFERENCE_ONLY",rights_confirmed=False)
        s.add(bad);await s.flush()
        linked=SimpleNamespace(source_id=bad.id)
        from app.core.errors import Invalid
        with pytest.raises(Invalid):await service.usable_source(s,flow,linked)
        bad.usage_type="OWNED";bad.rights_confirmed=True
        (await s.get(MediaAsset,asset_id)).metadata_json={"usageType":"REFERENCE_ONLY"}
        await s.commit()
        with pytest.raises(Invalid):await service.usable_source(s,flow,linked)
    invalid=await auth_client.post(f"/auto-creatives/flows/{fid}/sources",json={"assetId":str(asset_id),"usageType":"REFERENCE_ONLY","rightsConfirmed":True})
    assert invalid.status_code==422 and invalid.json()["code"]=="REFERENCE_ONLY"


async def test_auto_mode_does_not_start_before_assisted_acceptance(auth_client):
    _,_,_,fid=await seed(auth_client)
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        flow.settings_json={**flow.settings_json,"approvalMode":"AUTO"}
        await s.commit()
    response=await auth_client.post(f"/auto-creatives/flows/{fid}/start")
    assert response.status_code==422 and response.json()["code"]=="ASSISTED_REQUIRED"


async def test_discovery_runs_without_accounts_and_returns_ideas(auth_client,monkeypatch):
    monkeypatch.setattr(settings,"creative_mining_enabled",True)
    monkeypatch.setattr(settings,"youtube_api_key","synthetic-youtube-key")
    async with SessionMaker() as s:
        owner=await s.scalar(select(User))
        candidate=CreativeCandidate(user_id=owner.id,provider="youtube",provider_reference_id="abcdefghijk",
            url="https://www.youtube.com/watch?v=abcdefghijk",title="Fresh idea",
            views=100000,views_velocity=4000,trend_score=85,usage_type="REFERENCE_ONLY")
        s.add(candidate);await s.commit()
    search=AsyncMock(return_value=[candidate])
    monkeypatch.setattr(service.creative_mining,"search_youtube",search)
    monkeypatch.setattr(service.creative_mining,"queue_reference_analysis",AsyncMock())
    created=await auth_client.post("/auto-creatives/flows",json={"name":"Discovery first","vertical":"gambling",
        "localizationSettings":{"translate":True},
        "discoverySettings":{"automatic":True,"sources":["youtube"],"keywords":["synthetic reaction"]}})
    assert created.status_code==201,created.text
    fid=created.json()["id"]
    assert created.json()["accountCount"]==0
    started=await auth_client.post(f"/auto-creatives/flows/{fid}/start")
    assert started.status_code==200 and started.json()["status"]=="ACTIVE",started.text
    async with SessionMaker() as s:
        job=await s.scalar(select(CreativeFlowJob).where(CreativeFlowJob.creative_flow_id==UUID(fid),
            CreativeFlowJob.stage=="DISCOVERY"))
        jid=job.id
    await service.run_job(str(jid))
    feed=await auth_client.get(f"/auto-creatives/flows/{fid}/items")
    assert feed.status_code==200 and len(feed.json())==1,feed.text
    assert feed.json()[0]["reference"]["views"]==100000
    assert search.await_count==8
    assert len({call.args[2] for call in search.await_args_list})==8
    async with SessionMaker() as s:
        assert (await s.get(CreativeFlowJob,jid)).status=="SUCCEEDED"
        assert await s.scalar(select(func.count()).select_from(Post))==0
        from app.core.errors import Invalid
        with pytest.raises(Invalid):
            service.validate_generation(await s.get(CreativeFlow,UUID(fid)))


async def test_assisted_pipeline_preview_approval_render_schedule_winner_mutation(auth_client,monkeypatch):
    monkeypatch.setattr(settings,"vmos_only_publishing",False)
    monkeypatch.setattr(studio,"enqueue",AsyncMock())
    async def probe(path):
        preview="preview" in str(path)
        return MediaInfo(duration=20,width=360 if preview else 1080,height=640 if preview else 1920,
            video_codec="h264",audio_codec="aac")
    monkeypatch.setattr(service.ff,"probe",probe)
    monkeypatch.setattr(service.ff,"run",AsyncMock(return_value=""))
    owner,aid,asset_id,fid=await seed(auth_client)
    source=await auth_client.post(f"/auto-creatives/flows/{fid}/sources",json={"assetId":str(asset_id),"usageType":"OWNED","rightsConfirmed":True})
    assert source.status_code==200,source.text
    assert (await auth_client.post(f"/auto-creatives/flows/{fid}/start")).status_code==200
    async with SessionMaker() as s:
        candidate=CreativeCandidate(user_id=owner,provider="youtube",provider_reference_id="abcdefghijk",
            url="https://www.youtube.com/watch?v=abcdefghijk",title="Idea",usage_type="REFERENCE_ONLY")
        s.add(candidate);await s.flush()
        idea=await service.attach_idea(s,await s.get(CreativeFlow,fid),candidate)
        await s.commit();iid=idea.id
    create=await auth_client.post(f"/auto-creatives/items/{iid}/create",json={"strategy":"REACTION_FIRST","confirmed":True})
    assert create.status_code==202,create.text
    async with SessionMaker() as s:
        op=await s.scalar(select(CreativeFlowJob).where(CreativeFlowJob.entity_id==iid,CreativeFlowJob.stage=="VARIANT_PLANNING"))
        jid=op.id
    await service.run_job(str(jid))
    async with SessionMaker() as s:
        idea=await s.get(FlowItem,iid)
        assert idea.stage=="CREATING",idea.error_message
        job=await s.get(StudioMediaJob,idea.analysis_job_id)
        source=await s.scalar(select(CreativeSource).where(CreativeSource.asset_id==asset_id))
        plans=build_diverse_plans(scene_catalog([],[],64),[],64,count=5,minimum=15,maximum=30,asset_id=str(asset_id),language="ru")
        for plan in plans:
            plan["campaignRules"]={}
            variant=CreativeVariant(user_id=owner,project_id=idea.project_id,source_id=source.id,
                analysis_job_id=job.id,plan_index=plan["index"],generation_seed=100+plan["index"],plan_json={})
            s.add(variant);await s.flush()
            plan["variantId"]=str(variant.id);variant.plan_json=plan
        job.status="ready";job.result_json={"plans":plans,"duration":64};await s.commit()
        flow=await s.get(CreativeFlow,fid)
        await service.advance_item(s,flow,idea)
        children=list(await s.scalars(select(FlowItem).where(FlowItem.parent_id==iid)))
        assert len(children)==5
        child=children[0];cid=child.id
        await service.advance_item(s,flow,child)
        preview=await s.get(StudioOutput,child.preview_output_id)
        preview.status=StudioOutputStatus.ready;preview.output_path="test/preview.mp4";await s.commit()
        await service.advance_item(s,flow,child)
        assert child.stage=="REVIEW" and child.qa_json["status"]=="WARNINGS",child.qa_json
    missing=await auth_client.post(f"/auto-creatives/items/{cid}/approve",json={"contentConfirmed":True})
    assert missing.status_code==422
    edited=await auth_client.patch(f"/auto-creatives/items/{cid}",json={"hookText":"Посмотрите на эту сцену","ctaText":"Узнать больше","captionStyle":"BOLD"})
    assert edited.status_code==200,edited.text
    async with SessionMaker() as s:
        item=await s.get(FlowItem,cid);flow=await s.get(CreativeFlow,fid)
        assert item.preview_output_id is None and not item.approved_at and not item.qa_json
        await service.advance_item(s,flow,item)
        preview=await s.get(StudioOutput,item.preview_output_id)
        preview.status=StudioOutputStatus.ready;preview.output_path="test/preview-edited.mp4"
        await s.commit();await service.advance_item(s,flow,item)
        assert item.stage=="REVIEW"
    accepted=await auth_client.post(f"/auto-creatives/items/{cid}/approve",json={"contentConfirmed":True,"checks":sorted(service.REVIEW_CHECKS)})
    assert accepted.status_code==200,accepted.text
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid);item=await s.get(FlowItem,cid)
        await service.advance_item(s,flow,item)
        output=await s.get(StudioOutput,item.output_id)
        video=Video(user_id=owner,name="variant",status=VideoStatus.ready,duration_sec=20,
            structure_json={"creativeFlowId":str(fid),"studioOutputId":output.id})
        s.add(video);await s.flush()
        output.video_id=video.id;output.status=StudioOutputStatus.ready;output.output_path="test/final.mp4"
        await s.commit()
        await service.advance_item(s,flow,item)
        assert item.stage=="READY_TO_PUBLISH",item.qa_json
        vid=video.id
        flow.settings_json={**flow.settings_json,"vertical":"gambling","allowedGeos":[],"responsibleText":""}
        await s.commit()
    offer_blocked=await auth_client.post(f"/auto-creatives/items/{cid}/publish")
    assert offer_blocked.status_code==422 and offer_blocked.json()["code"]=="OFFER_RULES_REQUIRED",offer_blocked.text
    generic_offer_blocked=await auth_client.post("/schedule/batch",json={"accountIds":[str(aid)],"videoIds":[vid],
        "startAt":(datetime.now(UTC)+timedelta(days=2)).isoformat(),"everyHours":24,"dryRun":False})
    assert generic_offer_blocked.status_code==422 and generic_offer_blocked.json()["code"]=="OFFER_RULES_REQUIRED",generic_offer_blocked.text
    async with SessionMaker() as s:
        flow=await s.get(CreativeFlow,fid)
        flow.settings_json={**flow.settings_json,"vertical":"gaming"};await s.commit()
    cleared=await auth_client.patch(f"/auto-creatives/flows/{fid}/publishing",json={"accountIds":[]})
    assert cleared.status_code==200 and cleared.json()["status"]=="ACTIVE",cleared.text
    no_account=await auth_client.post(f"/auto-creatives/items/{cid}/publish")
    assert no_account.status_code==422 and no_account.json()["code"]=="NO_ACCOUNTS",no_account.text
    selected=await auth_client.patch(f"/auto-creatives/flows/{fid}/publishing",json={"accountIds":[str(aid)]})
    assert selected.status_code==200 and selected.json()["status"]=="ACTIVE",selected.text
    async with SessionMaker() as s:
        assert (await s.get(FlowItem,cid)).approved_at
        assert await s.scalar(select(func.count()).select_from(Post))==0
    published=await auth_client.post(f"/auto-creatives/items/{cid}/publish")
    assert published.status_code==200 and published.json()["created"]==1,published.text
    again=await auth_client.post(f"/auto-creatives/items/{cid}/publish")
    assert again.status_code==200 and again.json()["created"]==0,again.text
    direct=await auth_client.post("/schedule/batch",json={"accountIds":[str(aid)],"videoIds":[vid],
        "startAt":(datetime.now(UTC)+timedelta(days=2)).isoformat(),"everyHours":24,"dryRun":False})
    assert direct.status_code==409 and direct.json()["code"]=="VARIANT_ALREADY_DISTRIBUTED",direct.text
    async with SessionMaker() as s:
        posts=list(await s.scalars(select(Post).where(Post.video_id==vid)))
        assert len(posts)==1
        post=posts[0];post.status=PostStatus.published;post.actual_time=datetime.now(UTC)
        post.stats_json={"views":1234,"collected_at":datetime.now(UTC).isoformat()}
        await s.commit()
        await service.sync_performance(s,await s.get(CreativeFlow,fid))
        item=await s.get(FlowItem,cid);assert item.stage=="PUBLISHED" and not item.winner_at
    perf=await auth_client.get(f"/auto-creatives/flows/{fid}/performance")
    assert perf.json()["totals"]["views"]==1234
    assert perf.json()["totals"]["revenue"] is None
    assert (await auth_client.post(f"/auto-creatives/items/{cid}/mark-winner")).status_code==200
    mutation=await auth_client.post(f"/auto-creatives/items/{cid}/mutate")
    assert mutation.status_code==202,mutation.text
    async with SessionMaker() as s:
        new=await s.get(FlowItem,UUID(mutation.json()["id"]))
        assert new.parent_id==cid and new.analysis_job_id is None and new.data_json["revision"]==1
        assert await s.scalar(select(func.count()).select_from(CreativeDistribution))==1
        (await s.get(FlowItem,cid)).qa_json={"status":"FAILED","errors":["revoked"]}
        (await s.get(Video,vid)).structure_json={}
        await s.commit()
    blocked=await auth_client.post("/schedule/batch",json={"accountIds":[str(aid)],"videoIds":[vid],
        "startAt":(datetime.now(UTC)+timedelta(days=2)).isoformat(),"everyHours":24,"dryRun":False})
    assert blocked.status_code==422 and blocked.json()["code"]=="AUTO_CREATIVE_NOT_APPROVED",blocked.text
    from app.services.posting import publish_post
    from app.services.tasks import TerminalTaskError
    async with SessionMaker() as s:
        post=await s.scalar(select(Post).where(Post.video_id==vid))
        post.status=PostStatus.scheduled;await s.commit();post_id=post.id
    with pytest.raises(TerminalTaskError):
        await publish_post(post_id)
    async with SessionMaker() as s:
        assert (await s.get(Post,post_id)).status==PostStatus.failed


def test_migration_matches_flow_metadata_and_is_reversible(tmp_path):
    from sqlalchemy import create_engine,MetaData,inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.autogenerate import compare_metadata
    names={"creative_flows","creative_flow_items","creative_flow_sources","creative_flow_jobs","creative_flow_distributions",
        "creative_source_download_jobs","creative_source_scenes","creative_flow_search_runs","creative_video_suitability","creative_candidate_feedback"}
    old=MetaData()
    for table in Base.metadata.sorted_tables:
        # Later additive v2 tables depend on the very flow schema this old
        # migration test removes. They have their own migration test below.
        if table.name not in names|{'content_campaigns','autocreative_exceptions','autocreative_placements'}:table.to_metadata(old)
    engine=create_engine("sqlite:///"+str(tmp_path/"flows.db"));old.create_all(engine)
    spec=importlib.util.spec_from_file_location("flow_migration","app/alembic/versions/0041_auto_creative_flows.py")
    migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
    spec2=importlib.util.spec_from_file_location("source_migration","app/alembic/versions/0042_discovered_creative_sources.py")
    migration2=importlib.util.module_from_spec(spec2);spec2.loader.exec_module(migration2)
    spec3=importlib.util.spec_from_file_location('search_migration','app/alembic/versions/0043_creative_search_video_gate.py')
    migration3=importlib.util.module_from_spec(spec3);spec3.loader.exec_module(migration3)
    with engine.begin() as conn:
        context=MigrationContext.configure(conn,opts={"include_object":lambda obj,name,kind,reflected,other:name in names if kind=="table" else True})
        with Operations.context(context):
            migration.upgrade()
            migration2.upgrade()
            migration3.upgrade()
            assert compare_metadata(context,Base.metadata)==[]
            migration3.downgrade()
            migration2.downgrade()
            migration.downgrade()
            assert not names.intersection(inspect(conn).get_table_names())
    engine.dispose()
