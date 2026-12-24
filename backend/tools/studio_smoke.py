"""End-to-end Studio smoke against a disposable staging instance.

Run inside the API container: python /tmp/studio_smoke.py. Creates a synthetic
clip and a separate throwaway user; prints statuses only, never credentials.
"""

import asyncio
import secrets
import subprocess
import tempfile
from pathlib import Path

import httpx


async def main() -> None:
    with tempfile.TemporaryDirectory(prefix="studio-smoke-") as tmp:
        clip = Path(tmp) / "clip.mp4"
        subprocess.run([
            "ffmpeg", "-f", "lavfi", "-i", "color=c=blue:s=320x568:r=30:d=4",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-y", str(clip),
        ], check=True, capture_output=True, timeout=30)
        async with httpx.AsyncClient(base_url="http://localhost:8000/api", timeout=30) as client:
            suffix = secrets.token_hex(5)
            registered = await client.post("/auth/register", json={
                "name": "Studio Smoke", "email": f"studio-smoke-{suffix}@example.org",
                "password": secrets.token_urlsafe(24),
            })
            assert registered.status_code == 201, (registered.status_code, registered.text)
            # Stage marks cookies Secure; this internal HTTP call uses the
            # documented Bearer transport while the browser uses HTTPS.
            client.headers["Authorization"] = f"Bearer {next(iter(registered.cookies.values()))}"
            uploaded = await client.post("/studio/assets/upload", files={"file": ("clip.mp4", clip.read_bytes(), "video/mp4")})
            assert uploaded.status_code == 201, (uploaded.status_code, uploaded.text)
            asset_id = uploaded.json()["id"]
            created = await client.post("/studio/projects", json={"name": "Smoke", "assetIds": [asset_id]})
            assert created.status_code == 201, (created.status_code, created.text)
            project_id = created.json()["id"]
            configured = await client.patch(f"/studio/projects/{project_id}", json={"settingsJson": {
                "blocks": [{"type": "video", "name": "Main", "durationMin": 3.2,
                            "durationMax": 3.2, "sourceIds": [asset_id]}], "audio": {}, "overlays": [],
            }})
            assert configured.status_code == 200, (configured.status_code, configured.text)
            preview = await client.post(f"/studio/projects/{project_id}/preview", json={"count": 1})
            assert preview.status_code == 200, (preview.status_code, preview.text)
            preview_id = preview.json()[0]["id"]

            async def await_ready(output_id: int) -> dict:
                for _ in range(90):
                    result = await client.get(f"/studio/outputs/{output_id}")
                    assert result.status_code == 200, (result.status_code, result.text)
                    body = result.json()
                    if body["status"] == "ready":
                        return body
                    if body["status"] == "failed":
                        raise AssertionError(f"Output {output_id} failed: {body['errorMessage']}")
                    await asyncio.sleep(2)
                raise TimeoutError(f"Output {output_id} did not finish")

            preview_result = await await_ready(preview_id)
            assert preview_result["videoId"] and preview_result["thumbnailUrl"]
            assert (await client.get(f"/studio/outputs/{preview_id}/file")).status_code == 200
            assert (await client.post(f"/studio/outputs/{preview_id}/approve")).status_code == 200
            generated = await client.post(f"/studio/projects/{project_id}/generate", json={"count": 1})
            assert generated.status_code == 200, (generated.status_code, generated.text)
            final_result = await await_ready(generated.json()[0]["id"])
            assert final_result["videoId"] and final_result["videoId"] != preview_result["videoId"]
            project_video = await client.get(f"/projects/{final_result['videoId']}")
            assert project_video.status_code == 200, (project_video.status_code, project_video.text)
            print("Studio smoke: preview, approval, batch render and legacy video link passed")


if __name__ == "__main__":
    asyncio.run(main())
