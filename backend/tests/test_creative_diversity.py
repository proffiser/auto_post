"""Acceptance checks measure actual edit plans, never strategy labels alone."""
from copy import deepcopy
import hashlib
import subprocess
import uuid

import pytest
from app.db.base import SessionMaker
from app.db.models import MediaAsset, StudioAssetType, StudioMediaJob, StudioOutput, StudioOutputStatus
from app.services.creative_diversity import (
    assess_diversity, assert_renderable, build_diverse_plans, pair_similarity, scene_catalog,
)
from app.services.creative_factory import validate_plan
from app.services.ffmpeg import MediaInfo
from app.services import ffmpeg as ff, studio_render, studio_media
from app.services.storage import storage
from app.services.studio_render import _plan


def plans_for(duration=64, mode="MAX_DIVERSITY", minimum=15, maximum=35):
    return build_diverse_plans(scene_catalog([],[],duration),[],duration,count=5,
        minimum=minimum,maximum=maximum,asset_id="source",mode=mode,language="en")


@pytest.mark.parametrize("duration,minimum,maximum",[(64,10,20),(64,15,35),(170,15,45),(18,15,18),(30,20,30)])
def test_generate_five_meets_opening_sequence_duration_acceptance(duration,minimum,maximum):
    plans = plans_for(duration,minimum=minimum,maximum=maximum)
    assert len(plans) == 5
    assert [p["strategy"] for p in plans] == ["REACTION_FIRST","QUESTION_HOOK","RESULT_FIRST","STORY","FAST_CUT"]
    assert len({p["segments"][0]["start"] for p in plans}) >= 4
    assert len({tuple((s["start"],s["end"]) for s in p["segments"]) for p in plans}) >= 3
    assert len({round(p["duration"],1) for p in plans}) >= 3
    assert max(p["duration"] for p in plans)-min(p["duration"] for p in plans) >= 1.5
    assert len({p["hookType"] for p in plans}) >= 3
    assert len({p["hookText"] for p in plans}) == 5
    for p in plans:
        validate_plan(p,duration,minimum,maximum)
        assert_renderable(p,plans)


def test_strategy_labels_and_technical_changes_never_bypass_similarity():
    plans = plans_for()
    duplicate = deepcopy(plans[0])
    duplicate.update(index=1,strategy="RESULT_FIRST",hookText="Different words",renderSettings={"speed":1.02,"mirror":True})
    assess_diversity([plans[0],duplicate])
    assert duplicate["similarityWarning"]
    assert pair_similarity(plans[0],duplicate)["opening_similarity"] == 100
    with pytest.raises(ValueError,match="TOO_SIMILAR"):
        assert_renderable(duplicate,[plans[0],duplicate])


def test_same_opening_rejected_even_when_rest_is_reordered():
    plans=plans_for()
    plans[1]["segments"] = [deepcopy(plans[0]["segments"][0]),deepcopy(plans[0]["segments"][1]),*plans[1]["segments"][2:]]
    assess_diversity(plans)
    assert plans[1]["similarityWarning"]


def test_disabled_layers_and_metadata_labels_are_not_creative_changes():
    first=plans_for()[0]
    second=deepcopy(first)
    second.update(index=1,pacing="SUSPENSE",captionStyle="MEME",bannerStart=10,duration=99)
    second["segments"][0]["start"]+=1
    second["segments"][0]["end"]+=1
    assess_diversity([first,second])
    assert second["diversityErrors"]


def test_ab_only_changes_hook_and_keeps_body_duration_and_offer():
    plans=plans_for(mode="AB_TEST")
    assert len({tuple((s["start"],s["end"],s["role"]) for s in p["segments"][1:]) for p in plans}) == 1
    for key in ("duration","captionStyle","audioStyle","bannerMode","ctaText","pacing"):
        assert len({p[key] for p in plans}) == 1
    for p in plans: assert_renderable(p,plans)
    plans[1]["ctaText"] = "Buy now"
    assess_diversity(plans)
    assert plans[1]["diversityStatus"] == "INVALID"


def test_caption_optout_and_controlled_style_are_honored():
    words=[{"start":i,"end":i+.5,"word":"spoken"} for i in range(64)]
    catalog=scene_catalog([],words,64)
    none=build_diverse_plans(catalog,words,64,count=5,minimum=15,maximum=35,
                             asset_id="source",caption_style="NONE")
    assert all(p["captionStyle"]=="NONE" and not p["subtitles"] for p in none)
    controlled=build_diverse_plans(catalog,words,64,count=5,minimum=15,maximum=35,
                                  asset_id="source",mode="AB_TEST",caption_style="MINIMAL")
    assert all(p["captionStyle"]=="MINIMAL" and p["subtitles"] for p in controlled)


async def test_random_fragment_is_not_overridden_by_saved_zero_trim():
    asset=MediaAsset(id=uuid.uuid4(),type=StudioAssetType.video,duration_ms=64000)
    settings={"blocks":[{"sourceIds":[str(asset.id)],"durationMin":20,"durationMax":20,
                          "trimStart":0,"randomFragment":True,"sceneDetection":False}]}
    starts=[]
    for seed in range(5):
        _,segments=await _plan(None,settings,[asset],seed)
        starts.append(segments[0]["start"])
    assert len(set(starts)) == 5


async def test_api_recomputes_similarity_instead_of_trusting_saved_pass(auth_client,monkeypatch):
    from app.api.routes import studio
    async def probe(_):return MediaInfo(duration=64,width=1080,height=1920,fps=30,video_codec="h264")
    async def enqueue(*args,**kwargs):return True
    monkeypatch.setattr(studio.ff,"probe",probe)
    monkeypatch.setattr(studio,"enqueue",enqueue)
    asset=(await auth_client.post("/studio/assets/upload",files={"file":("source.mp4",b"video","video/mp4")})).json()
    project=(await auth_client.post("/studio/projects",json={"name":"Diversity gate","assetIds":[asset["id"]]})).json()
    pid=project["id"]
    job=(await auth_client.post(f"/studio/projects/{pid}/creative",json={"assetId":asset["id"],"count":5,
        "minSeconds":15,"maxSeconds":35,"variationMode":"MAX_DIVERSITY"})).json()
    plans=plans_for()
    for p in plans:p["assetId"]=asset["id"]
    plans[1]={**deepcopy(plans[0]),"index":1,"strategy":"RESULT_FIRST","similarityWarning":False,"diversityStatus":"PASS"}
    async with SessionMaker() as session:
        row=await session.get(StudioMediaJob,uuid.UUID(job["id"]))
        row.status="ready"
        row.result_json={"duration":64,"plans":plans,"scenes":scene_catalog([],[],64),"sourceWords":[]}
        session.add(StudioOutput(project_id=uuid.UUID(pid),kind="preview",variant_number=1,
            approved=True,status=StudioOutputStatus.ready,metadata_json={"creative":{**plans[1],"analysisJobId":job["id"]}}))
        await session.commit()
    response=await auth_client.post(f"/studio/projects/{pid}/creative/render",json={"jobId":job["id"],"indexes":[1]})
    assert response.status_code==422,response.text
    assert "TOO_SIMILAR" in response.text
    assert (await auth_client.post(f"/studio/projects/{pid}/preview",json={"count":1})).status_code==409
    regenerated=await auth_client.post(f"/studio/projects/{pid}/creative/{job['id']}/plans/1/regenerate")
    assert regenerated.status_code==200,regenerated.text
    new=regenerated.json()["resultJson"]["plans"][1]
    assert new["version"]==2 and not new["similarityWarning"]
    assert new["segments"] != plans[1]["segments"]
    no_approval=await auth_client.post(f"/studio/projects/{pid}/creative/render",json={"jobId":job["id"],"indexes":[1]})
    assert no_approval.status_code==409 and no_approval.json()["code"]=="CREATIVE_PREVIEW_NOT_APPROVED"


@pytest.mark.real_ffmpeg
async def test_five_actual_preview_files_have_different_openings_and_durations(auth_client,monkeypatch,tmp_path):
    from app.api.routes import studio
    async def no_enqueue(*args,**kwargs):return True
    monkeypatch.setattr(studio,"enqueue",no_enqueue)
    source=tmp_path/"event.mp4"
    subprocess.run([ff.ffmpeg_bin(),"-f","lavfi","-i","testsrc2=s=320x568:r=15:d=32",
        "-c:v","libx264","-preset","ultrafast","-pix_fmt","yuv420p","-y",str(source)],
        check=True,capture_output=True,timeout=60)
    uploaded=await auth_client.post("/studio/assets/upload",files={"file":("event.mp4",source.read_bytes(),"video/mp4")})
    assert uploaded.status_code==201,uploaded.text
    asset=uploaded.json()
    project=(await auth_client.post("/studio/projects",json={"name":"Five real edits","assetIds":[asset["id"]]})).json()
    pid=project["id"]
    flow_response=await auth_client.post("/auto-creatives/flows",json={"name":"Real rendered flow",
        "discoverySettings":{"automatic":False,"sources":["manual"]}})
    assert flow_response.status_code==201,flow_response.text
    flow_id=flow_response.json()["id"]
    linked=await auth_client.post(f"/auto-creatives/flows/{flow_id}/sources",
        json={"assetId":asset["id"],"usageType":"OWNED","rightsConfirmed":True})
    assert linked.status_code==200,linked.text
    configured=await auth_client.patch(f"/studio/projects/{pid}",json={"settingsJson":{"creativeFlowId":flow_id}})
    assert configured.status_code==200,configured.text
    created=await auth_client.post(f"/studio/projects/{pid}/creative",json={"assetId":asset["id"],"count":5,
        "minSeconds":15,"maxSeconds":28,"variationMode":"MAX_DIVERSITY","language":"en"})
    assert created.status_code==202,created.text
    jid=created.json()["id"]
    await studio_media.run_media_job(jid)
    job=(await auth_client.get(f"/studio/jobs/{jid}")).json()
    assert job["status"]=="ready",job
    assert len(job["resultJson"]["plans"])==5
    hashes,durations=[],[]
    for index in range(5):
        queued=await auth_client.post(f"/studio/projects/{pid}/creative/{jid}/plans/{index}/preview")
        assert queued.status_code==200,queued.text
        oid=queued.json()["id"]
        await studio_render._render_one(oid)
        result=(await auth_client.get(f"/studio/outputs/{oid}")).json()
        assert result["status"]=="ready",result
        assert result["videoId"] is None  # comparison previews cannot be scheduled
        async with SessionMaker() as session:
            output=await session.get(StudioOutput,oid)
            path=storage.path(output.output_path)
        info=await ff.probe(path)
        assert (info.width,info.height)==(360,640)
        durations.append(round(info.duration,1))
        frame=subprocess.run([ff.ffmpeg_bin(),"-i",str(path),"-frames:v","1","-vf","scale=64:64",
            "-f","rawvideo","-pix_fmt","rgb24","pipe:1"],capture_output=True,check=True,timeout=30).stdout
        hashes.append(hashlib.sha256(frame).hexdigest())
    assert len(set(hashes))>=4
    assert len(set(durations))>=3
    assert max(durations)-min(durations)>5
    # Exercise the same approval and final-render path used by the operator.
    first=(await auth_client.get(f"/studio/projects/{pid}/outputs")).json()[0]
    approved=await auth_client.post(f"/studio/outputs/{first['id']}/approve")
    assert approved.status_code==200,approved.text
    selected_index=first["metadataJson"]["creative"]["index"]
    queued=await auth_client.post(f"/studio/projects/{pid}/creative/render",json={"jobId":jid,"indexes":[selected_index]})
    assert queued.status_code==200,queued.text
    oid=queued.json()[0]["id"]
    await studio_render._render_one(oid)
    final=(await auth_client.get(f"/studio/outputs/{oid}")).json()
    assert final["status"]=="ready" and final["videoId"] is not None,final
    async with SessionMaker() as session:
        row=await session.get(StudioOutput,oid)
        info=await ff.probe(storage.path(row.output_path))
        from app.db.models import Video
        video=await session.get(Video,row.video_id)
        assert video.structure_json["creativeFlowId"]==flow_id
        from app.services.auto_creatives import require_flow_approval
        from app.core.errors import Invalid
        with pytest.raises(Invalid,match="не прошёл проверку"):
            await require_flow_approval(session,video)
    assert (info.width,info.height)==(1080,1920)
