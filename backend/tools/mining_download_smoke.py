"""Live browser check: found YouTube video -> downloaded source -> Studio project -> render."""

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1] / "storage" / "youtube-pilot"
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    login = json.loads((root / "pilot-login.json").read_text(encoding="utf-8"))
    assert context.request.post("http://127.0.0.1:5173/api/auth/login", data=login).status == 200
    page = context.new_page()
    page.on("pageerror", lambda error: print(f"Browser error: {error}", flush=True))
    fresh = None
    if "--fresh" in sys.argv:
        found = context.request.get("http://127.0.0.1:5173/api/studio/mining/candidates?limit=100").json()
        for candidate in found:
            if candidate["provider"] != "youtube" or not 3 <= (candidate["durationSeconds"] or 0) <= 60:
                continue
            imported = context.request.get(f"http://127.0.0.1:5173/api/studio/mining/candidates/{candidate['id']}/import").json()
            if imported is None:
                fresh = candidate
                context.request.patch(f"http://127.0.0.1:5173/api/studio/mining/candidates/{candidate['id']}", data={"status": "SAVED"})
                break
        assert fresh, "no fresh short candidate available"
    page.goto("http://127.0.0.1:5173/studio/mining")
    page.get_by_role("button", name="Сохранённые", exact=True).click()
    page.locator("button.card").first.wait_for()
    candidates = context.request.get("http://127.0.0.1:5173/api/studio/mining/candidates?feed=saved").json()
    reference = fresh or next(row for row in candidates if row["provider"] == "youtube" and 3 <= (row["durationSeconds"] or 0) <= 90)
    page.locator("button.card").filter(has_text=reference["title"]).first.click()
    button = page.get_by_role("button", name="Скачать в уникализатор", exact=True)
    opened = page.get_by_role("button", name="Открыть в уникализаторе", exact=True)
    page.wait_for_timeout(1000)
    (opened if opened.count() else button).click()
    print("Download action clicked", flush=True)
    page.wait_for_url("**/unique/*", timeout=180000, wait_until="domcontentloaded")
    page.get_by_role("heading", name="Уникализатор", exact=True).wait_for()
    project_id = page.url.split("/unique/")[1].split("?")[0]
    project = context.request.get(f"http://127.0.0.1:5173/api/studio/projects/{project_id}").json()
    assert project["assetIds"]
    asset_id = project["assetIds"][0]
    assert project["settingsJson"]["blocks"][0]["sourceIds"] == [asset_id]
    source = context.request.get(f"http://127.0.0.1:5173/api/studio/assets/{asset_id}").json()
    assert source["metadataJson"]["provider"] == "youtube"
    assert source["metadataJson"]["miningReferenceId"]
    print("PASS: browser downloaded the selected YouTube video and opened its source in Studio", flush=True)
    page.screenshot(path=str(root / "downloaded-source-in-studio.png"), full_page=True)
    preview = context.request.post(f"http://127.0.0.1:5173/api/studio/projects/{project_id}/preview", data={"count": 1})
    assert preview.status == 200, preview.status
    output_id = preview.json()[0]["id"]
    for _ in range(180):
        output = context.request.get(f"http://127.0.0.1:5173/api/studio/outputs/{output_id}").json()
        if output["status"] == "ready":
            break
        assert output["status"] != "failed", output.get("errorMessage")
        time.sleep(1)
    else:
        raise TimeoutError("preview did not finish")
    assert all(span["assetId"] == asset_id for span in output["metadataJson"]["segments"])
    result = context.request.get(f"http://127.0.0.1:5173/api/studio/outputs/{output_id}/file")
    assert result.status == 200 and len(result.body()) > 1000
    (root / "download-smoke-report.json").write_text(json.dumps({
        "projectId": project_id, "assetId": asset_id, "sourceFilename": source["filename"],
        "sourceBytes": source["sizeBytes"], "outputId": output_id, "outputBytes": len(result.body()),
        "referenceId": source["metadataJson"]["miningReferenceId"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS: actual downloaded source rendered into a downloadable preview", flush=True)
    browser.close()
