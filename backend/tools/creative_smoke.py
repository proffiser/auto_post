"""Staging-only Creative Factory smoke with an isolated synthetic source."""

import asyncio
import os
import secrets
import subprocess
import tempfile
from pathlib import Path

import httpx


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="creative-smoke-") as tmp:
        source = Path(tmp) / "source.mp4"
        subprocess.run(["ffmpeg", "-f", "lavfi", "-i", "color=c=blue:s=320x568:r=30:d=18",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-y", str(source)], check=True, capture_output=True, timeout=40)
        async with httpx.AsyncClient(base_url="http://localhost:8000/api", timeout=45) as client:
            suffix = secrets.token_hex(6)
            registered = await client.post("/auth/register", json={
                "name": "Creative Smoke", "email": f"creative-smoke-{suffix}@example.org",
                "password": secrets.token_urlsafe(24)})
            assert registered.status_code == 201, registered.status_code
            client.headers["Authorization"] = f"Bearer {next(iter(registered.cookies.values()))}"
            uploaded = await client.post("/studio/assets/upload", files={
                "file": ("source.mp4", source.read_bytes(), "video/mp4")})
            assert uploaded.status_code == 201, (uploaded.status_code, uploaded.text)
            asset_id = uploaded.json()["id"]
            created = await client.post("/studio/projects", json={
                "name": "Creative smoke", "assetIds": [asset_id]})
            assert created.status_code == 201, (created.status_code, created.text)
            project_id = created.json()["id"]
            started = await client.post(f"/studio/projects/{project_id}/creative", json={
                "assetId": asset_id, "count": 5, "minSeconds": 15, "maxSeconds": 30},
                headers={"Idempotency-Key": f"creative-smoke-{suffix}"})
            assert started.status_code == 202, (started.status_code, started.text)

            async def ready_job(identifier: str) -> dict:
                for _ in range(120):
                    response = await client.get(f"/studio/jobs/{identifier}")
                    assert response.status_code == 200, response.status_code
                    body = response.json()
                    if body["status"] == "ready":
                        return body
                    if body["status"] == "failed":
                        raise AssertionError(f"Analysis failed: {body['errorMessage']}")
                    await asyncio.sleep(2)
                raise TimeoutError("Creative analysis did not finish")

            async def ready_output(identifier: int) -> dict:
                for _ in range(180):
                    response = await client.get(f"/studio/outputs/{identifier}")
                    assert response.status_code == 200, response.status_code
                    body = response.json()
                    if body["status"] == "ready":
                        return body
                    if body["status"] == "failed":
                        raise AssertionError(f"Render failed: {body['errorMessage']}")
                    await asyncio.sleep(2)
                raise TimeoutError("Creative render did not finish")

            job = await ready_job(started.json()["id"])
            assert job["resultJson"]["plans"]
            print("analysis ready", flush=True)
            if os.getenv("CREATIVE_SMOKE_ANALYSIS_ONLY") == "1":
                assert "visualSignals" in job["resultJson"]["plans"][0]
                print("visual motion/audio signals ready", flush=True)
                return
            preview = await client.post(f"/studio/projects/{project_id}/creative/{job['id']}/plans/0/preview")
            assert preview.status_code == 200, (preview.status_code, preview.text)
            preview_result = await ready_output(preview.json()["id"])
            assert preview_result["videoId"]
            approved = await client.post(f"/studio/outputs/{preview_result['id']}/approve")
            assert approved.status_code == 200, (approved.status_code, approved.text)
            print("preview approved", flush=True)
            rendered = await client.post(f"/studio/projects/{project_id}/creative/render", json={
                "jobId": job["id"], "indexes": [0]},
                headers={"Idempotency-Key": f"creative-render-{suffix}"})
            assert rendered.status_code == 200, (rendered.status_code, rendered.text)
            final = await ready_output(rendered.json()[0]["id"])
            assert final["videoId"] and final["videoId"] != preview_result["videoId"]
            assert (await client.get(f"/studio/outputs/{final['id']}/file")).status_code == 200
            performance = await client.get(f"/studio/projects/{project_id}/creative/performance")
            assert performance.status_code == 200 and performance.json()[0]["views"] is None
            print("final ready; video linked; metrics absence represented as null", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
