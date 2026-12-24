"""Live YouTube pilot through HTTP, isolated from production and publishing.

Start tools/youtube_pilot.py first. Reports and temporary login stay in ignored storage.
The reference DNA used for rendering is a labelled test fixture, not an AI claim.
"""

import asyncio
import json
import secrets
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.ffmpeg import ffmpeg_bin

ROOT = Path(__file__).resolve().parents[1] / "storage" / "youtube-pilot"


def require(response: httpx.Response, status: int = 200) -> dict | list:
    if response.status_code != status:
        try:
            code = response.json().get("code", "unknown")
        except ValueError:
            code = "invalid_response"
        raise RuntimeError(f"{response.request.url.path}: HTTP {response.status_code}, {code}")
    return response.json()


async def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    report: dict = {"startedAt": datetime.now(UTC).isoformat(), "checks": []}

    def passed(name: str) -> None:
        report["checks"].append(name)
        print(name, flush=True)

    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000/api", timeout=90) as client:
        require(await client.get("/health"))
        credential_path = ROOT / "pilot-login.json"
        if credential_path.exists():
            login = json.loads(credential_path.read_text(encoding="utf-8"))
            require(await client.post("/auth/login", json=login))
        else:
            login = {"email": f"youtube-pilot-{secrets.token_hex(4)}@example.org",
                     "password": secrets.token_urlsafe(24)}
            require(await client.post("/auth/register", json={**login, "name": "YouTube Pilot"}), 201)
            credential_path.write_text(json.dumps(login), encoding="utf-8")
        passed("authenticated isolated pilot user")
        config = require(await client.get("/studio/mining/config"))
        assert config["enabled"] and config["youtubeConfigured"]
        report["aiConfigured"] = config["aiConfigured"]
        search = {"query": "gaming reaction", "duration": "short", "max_age_hours": 48,
                  "region": "US", "language": "en", "order": "date"}
        rows = require(await client.post("/studio/mining/search", json=search))
        assert rows and all(row["usageType"] == "REFERENCE_ONLY" for row in rows)
        passed(f"live YouTube search: {len(rows)} candidates")
        after_search = require(await client.get("/studio/mining/config"))
        cached = require(await client.post("/studio/mining/search", json=search))
        after_cache = require(await client.get("/studio/mining/config"))
        assert {row["id"] for row in cached} == {row["id"] for row in rows}
        assert after_cache["searchesUsedToday"] == after_search["searchesUsedToday"]
        passed("repeated search cached without another search quota charge")
        reference = next(row for row in rows if row["views"] is not None)
        identifier = reference["id"]
        report["reference"] = {key: reference[key] for key in
                               ("id", "url", "title", "views", "likes", "comments", "publishedAt")}
        duplicate = require(await client.post("/studio/mining/references", json={"url": reference["url"]}))
        assert duplicate["id"] == identifier
        passed("manual URL deduplicated against search result")
        require(await client.patch(f"/studio/mining/candidates/{identifier}", json={"status": "TRACKING"}))
        require(await client.post(f"/studio/mining/candidates/{identifier}/refresh"))
        history = require(await client.get(f"/studio/mining/candidates/{identifier}/metrics"))
        assert history and history[-1]["views"] is not None
        report["metricSnapshots"] = len(history)
        passed("tracking and live metadata refresh persisted actual metric snapshots")
        require(await client.patch(f"/studio/mining/candidates/{identifier}", json={"status": "SAVED"}))
        profiles = require(await client.get("/studio/mining/profiles"))
        profile = next((row for row in profiles if row["name"] == "YouTube pilot US"), None)
        if profile is None:
            profile = require(await client.post("/studio/mining/profiles", json={
                "name": "YouTube pilot US", "keywords": ["gaming reaction"], "region": "US",
                "language": "en", "duration": "short", "max_age_hours": 48, "is_active": False}))
        require(await client.post(f"/studio/mining/profiles/{profile['id']}/scan"), 202)
        for _ in range(100):
            profiles = require(await client.get("/studio/mining/profiles"))
            current = next(row for row in profiles if row["id"] == profile["id"])
            if current["lastScannedAt"] and not current["scanRequestedAt"]:
                assert current["lastError"] is None
                break
            await asyncio.sleep(1)
        else:
            raise TimeoutError("profile scan did not finish")
        passed("profile background scan completed")
        clip = ROOT / "synthetic-owned.mp4"
        subprocess.run([ffmpeg_bin(), "-nostdin", "-f", "lavfi", "-i",
                        "testsrc2=size=320x568:rate=30:duration=55", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-y", str(clip)],
                       check=True, capture_output=True, timeout=60)
        asset = require(await client.post("/studio/assets/upload", files={
            "file": ("synthetic-owned.mp4", clip.read_bytes(), "video/mp4")}), 201)
        project = require(await client.post("/studio/projects", json={
            "name": "YouTube pilot - synthetic owned source", "assetIds": [asset["id"]]}), 201)
        report["projectId"] = project["id"]
        base = f"/studio/projects/{project['id']}/creative"
        request = {"assetId": asset["id"], "count": 5, "minSeconds": 15,
                   "maxSeconds": 25, "referenceId": identifier}
        require(await client.put(f"/studio/mining/candidates/{identifier}/dna", json={
            "hook_type": "QUESTION", "structure": "STORY", "pacing": "MEDIUM", "emotion": "CURIOSITY",
            "confirmed": False, "why_it_works": "SMOKE TEST FIXTURE. Not an analysis of the external video."}))
        blocked = await client.post(base, json=request)
        assert blocked.status_code == 422 and blocked.json()["code"] == "REFERENCE_DNA_NOT_CONFIRMED"
        passed("unconfirmed reference DNA blocked from Factory")
        require(await client.put(f"/studio/mining/candidates/{identifier}/dna", json={
            "hook_type": "QUESTION", "structure": "STORY", "pacing": "MEDIUM", "emotion": "CURIOSITY",
            "confirmed": True, "why_it_works": "SMOKE TEST FIXTURE. Not an analysis of the external video."}))
        job = require(await client.post(base, json=request,
                            headers={"Idempotency-Key": secrets.token_hex(12)}), 202)

        async def wait(path: str) -> dict:
            for _ in range(180):
                result = require(await client.get(path))
                if result["status"] == "ready":
                    return result
                if result["status"] == "failed":
                    raise RuntimeError(f"background job failed at {path}")
                await asyncio.sleep(2)
            raise TimeoutError(path)

        job = await wait(f"/studio/jobs/{job['id']}")
        plans = job["resultJson"]["plans"]
        assert plans and all(plan.get("referenceId") == identifier and plan.get("creativeDnaId") for plan in plans)
        report["variantsCreated"] = len(plans)
        passed("Factory produced durable variants with reference and DNA attribution")
        blocked = await client.post(base + "/render", json={"jobId": job["id"], "indexes": [0]})
        assert blocked.status_code == 409 and blocked.json()["code"] == "CREATIVE_PREVIEW_NOT_APPROVED"
        preview = require(await client.post(base + f"/{job['id']}/plans/0/preview"))
        preview = await wait(f"/studio/outputs/{preview['id']}")
        require(await client.post(f"/studio/outputs/{preview['id']}/approve"))
        passed("preview render and explicit approval gate")
        outputs = require(await client.post(base + "/render", json={"jobId": job["id"], "indexes": [0]},
                                            headers={"Idempotency-Key": secrets.token_hex(12)}))
        final = await wait(f"/studio/outputs/{outputs[0]['id']}")
        download = await client.get(f"/studio/outputs/{final['id']}/file")
        assert download.status_code == 200 and len(download.content) > 1000
        report["outputId"] = final["id"]
        report["outputBytes"] = len(download.content)
        performance = require(await client.get(base + "/performance"))
        assert performance[0]["referenceId"] == identifier and performance[0]["views"] is None
        audit = require(await client.get("/studio/mining/audit", params={"candidate_id": identifier}))
        assert any(event["eventType"] == "variant_created" for event in audit)
        passed("final downloadable; attribution, audit and missing performance preserved")
        report["kpis"] = require(await client.get("/studio/mining/kpis"))
        report["funnel"] = require(await client.get("/studio/mining/funnel"))
        report["finishedAt"] = datetime.now(UTC).isoformat()
        (ROOT / "smoke-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("PASS: report saved under storage/youtube-pilot/smoke-report.json", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
