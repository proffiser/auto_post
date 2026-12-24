"""Exercise the real uniquizer screen, preview approval and batch rendering."""

import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1] / "storage" / "youtube-pilot"
project_id = json.loads((root / "download-smoke-report.json").read_text())["projectId"]
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    login = json.loads((root / "pilot-login.json").read_text())
    assert context.request.post("http://127.0.0.1:5173/api/auth/login", data=login).status == 200
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"http://127.0.0.1:5173/unique/{project_id}")
    page.get_by_role("heading", name="Настройки обработки", exact=True).wait_for()
    page.get_by_label("Скорость видео", exact=True).fill("1.1")
    page.get_by_label("Приближение", exact=True).fill("1.05")
    page.get_by_label("Яркость", exact=True).fill("0.02")
    page.get_by_label("Отразить по горизонтали", exact=True).check()
    page.get_by_role("button", name="Создать превью", exact=True).click()
    page.wait_for_timeout(1500)
    base = f"http://127.0.0.1:5173/api/studio/projects/{project_id}"

    def outputs():
        result = context.request.get(base + "/outputs")
        assert result.status == 200
        return result.json()

    for _ in range(180):
        rows = outputs()
        preview = max((row for row in rows if row["kind"] == "preview"), key=lambda row: row["id"])
        if preview["status"] == "ready" and preview["metadataJson"].get("uniquization", {}).get("mirror"):
            break
        assert preview["status"] != "failed", preview.get("errorMessage")
        time.sleep(1)
    else:
        raise TimeoutError("unique preview did not finish")
    assert preview["metadataJson"]["uniquization"]["speed"] == 1.1
    project = context.request.get(base).json()
    expected = project["settingsJson"]["blocks"][0]["durationMax"] / 1.1
    assert abs(preview["durationMs"] / 1000 - expected) < 0.15
    print("PASS: visible controls produced a transformed preview with correct duration", flush=True)
    page.locator("button:enabled").filter(has_text="Одобрить превью").first.click()
    page.get_by_label("Количество вариантов", exact=True).fill("2")
    before = {row["id"] for row in outputs()}
    page.get_by_role("button", name="Создать варианты", exact=True).click()
    for _ in range(180):
        result = [row for row in outputs() if row["id"] not in before and row["kind"] == "final"]
        if len(result) == 2 and all(row["status"] == "ready" for row in result):
            break
        assert not any(row["status"] == "failed" for row in result), result
        time.sleep(1)
    else:
        raise TimeoutError("unique batch did not finish")
    assert all(row["metadataJson"]["uniquization"]["mirror"] for row in result)
    page.screenshot(path=str(root / "uniquizer-desktop.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(300)
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    assert not errors, errors
    (root / "unique-smoke-report.json").write_text(json.dumps({"projectId": project_id,
        "previewId": preview["id"], "outputIds": [row["id"] for row in result],
        "transform": preview["metadataJson"]["uniquization"], "durationMs": preview["durationMs"]}, indent=2))
    print("PASS: approved preview, two final variants, desktop and mobile UI", flush=True)
    browser.close()
