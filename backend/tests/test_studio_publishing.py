"""Campaign publication rules survive Studio -> Video -> Scheduler."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import select

from app.db.base import SessionMaker
from app.db.models import StudioOutput, StudioOutputStatus, User, Video, VideoStatus
from app.api.routes import studio
from app.services.ffmpeg import MediaInfo
from app.services.studio_publishing import episode_caption, output_structure, publication_rules
from app.services.templating import compose_caption
from tests.test_posts import make_account


def test_required_tags_follow_caption_without_duplicates():
    rules = publication_rules({"publishing": {
        "captionTemplate": "A great moment #DontLieToMe",
        "requiredHashtags": "#DontLieToMe, #ad #AD",
        "minDurationSec": 30,
    }})
    assert rules == {"caption": "A great moment #DontLieToMe", "hashtags": ["DontLieToMe", "ad"], "minDurationSec": 30.0}
    video = SimpleNamespace(name="Clip", structure_json=output_structure({"publishing": {
        "captionTemplate": "A great moment #DontLieToMe",
        "requiredHashtags": "#DontLieToMe #ad",
    }}, 7))
    account = SimpleNamespace(login="clipper")
    assert compose_caption(video, None, account) == "A great moment\n\n#DontLieToMe #ad"
    assert compose_caption(video, "AI caption #ad", account) == "AI caption\n\n#DontLieToMe #ad"
    assert episode_caption("A brief intro. Why did she change her mind? Here is the answer.") == "Why did she change her mind?"


async def test_existing_studio_output_gets_rules_and_scheduler_enforces_duration(auth_client):
    created = await auth_client.post("/studio/projects", json={"name": "Campaign"})
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    account_id = await make_account(auth_client, "campaign_clip")

    async with SessionMaker() as session:
        user = await session.scalar(select(User).where(User.email == "smm@example.com"))
        video = Video(user_id=user.id, name="Clip", duration_sec=29, status=VideoStatus.ready,
                      structure_json={"studioOutputId": 1})
        session.add(video)
        await session.flush()
        output = StudioOutput(project_id=UUID(project_id), video_id=video.id, variant_number=1,
                              kind="final", status=StudioOutputStatus.ready)
        session.add(output)
        await session.commit()
        video_id, output_id = video.id, output.id

    settings = {"publishing": {"captionTemplate": "AI summary", "requiredHashtags": "#DontLieToMe #ad", "minDurationSec": 30}}
    patched = await auth_client.patch(f"/studio/projects/{project_id}", json={"settingsJson": settings})
    assert patched.status_code == 200, patched.text
    async with SessionMaker() as session:
        video = await session.get(Video, video_id)
        assert video.structure_json == {"studioOutputId": output_id, "caption": "AI summary",
                                        "requiredHashtags": ["DontLieToMe", "ad"], "minDurationSec": 30.0}

    request = {"accountIds": [account_id], "videoIds": [video_id],
               "startAt": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
               "mode": "interval", "everyHours": 3, "dryRun": True}
    too_short = await auth_client.post("/posts/schedule/plan", json=request)
    assert too_short.status_code == 422, too_short.text
    assert too_short.json()["code"] == "VIDEO_TOO_SHORT_FOR_CAMPAIGN"
    single = await auth_client.post("/posts/schedule", json={
        "projectId": str(video_id), "accountId": account_id,
        "scheduledTime": request["startAt"], "caption": "AI text"})
    assert single.status_code == 422, single.text
    assert single.json()["code"] == "VIDEO_TOO_SHORT_FOR_CAMPAIGN"

    async with SessionMaker() as session:
        video = await session.get(Video, video_id)
        video.duration_sec = 30
        await session.commit()
    preview = await auth_client.post("/posts/schedule/plan", json=request)
    assert preview.status_code == 200, preview.text
    assert preview.json()["items"][0]["caption"] == "AI summary\n\n#DontLieToMe #ad"
    request["caption"] = "Other AI text #ad"
    preview = await auth_client.post("/posts/schedule/plan", json=request)
    assert preview.status_code == 200, preview.text
    assert preview.json()["items"][0]["caption"] == "Other AI text\n\n#DontLieToMe #ad"

    edited = await auth_client.patch(f"/projects/{video_id}", json={
        "caption": "Unique AI caption #ad", "hashtags": []})
    assert edited.status_code == 200, edited.text
    settings["publishing"]["requiredHashtags"] = "#DontLieToMe #ad #Episode"
    patched = await auth_client.patch(f"/studio/projects/{project_id}", json={"settingsJson": settings})
    assert patched.status_code == 200, patched.text
    request.pop("caption")
    preview = await auth_client.post("/posts/schedule/plan", json=request)
    assert preview.status_code == 200, preview.text
    assert preview.json()["items"][0]["caption"] == "Unique AI caption\n\n#DontLieToMe #ad #Episode"
    listed = await auth_client.get(f"/studio/projects/{project_id}/outputs")
    assert listed.json()[0]["caption"] == "Unique AI caption #ad"
    revised = await auth_client.patch(f"/studio/outputs/{output_id}/caption", json={
        "caption": "Another unique clip caption"})
    assert revised.status_code == 200, revised.text
    assert revised.json()["caption"] == "Another unique clip caption"
    preview = await auth_client.post("/posts/schedule/plan", json=request)
    assert preview.json()["items"][0]["caption"] == "Another unique clip caption\n\n#DontLieToMe #ad #Episode"


async def test_smart_cut_rejects_clips_below_project_minimum(auth_client, monkeypatch):
    async def probe(_path):
        return MediaInfo(duration=50, width=1080, height=1920, fps=30, video_codec="h264")

    monkeypatch.setattr(studio.ff, "probe", probe)
    uploaded = await auth_client.post("/studio/assets/upload", files={
        "file": ("long.mp4", b"video-data", "video/mp4")})
    assert uploaded.status_code == 201, uploaded.text
    asset_id = uploaded.json()["id"]
    created = await auth_client.post("/studio/projects", json={
        "name": "Campaign", "assetIds": [asset_id],
        "settingsJson": {"publishing": {"minDurationSec": 30}}})
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    response = await auth_client.post(f"/studio/projects/{project_id}/smart-cut", json={
        "assetId": asset_id, "minSeconds": 20, "maxSeconds": 45})
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VIDEO_TOO_SHORT_FOR_CAMPAIGN"
