"""Open the local pilot in a browser that follows the real window dimensions.

Interactive windows must not use Playwright's fixed emulated viewport: on a
scaled Windows display it can extend the page below the visible browser area.
"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1] / "storage" / "youtube-pilot"
with sync_playwright() as p:
    context = p.chromium.launch_persistent_context(
        str(root / "interactive-browser"), headless=False, no_viewport=True,
        args=["--start-maximized"],
    )
    credentials = json.loads((root / "pilot-login.json").read_text(encoding="utf-8"))
    response = context.request.post("http://127.0.0.1:5173/api/auth/login", data=credentials)
    assert response.status == 200
    page = context.pages[0] if context.pages else context.new_page()
    page.goto("http://127.0.0.1:5173/studio/mining")
    if "--check-scroll" in sys.argv:
        page.get_by_role("button", name="Сохранённые", exact=True).click()
        page.locator("button.card").first.click()
        page.get_by_role("heading", name="Журнал Creative Mining", exact=True).wait_for()
        scroll = page.locator("[data-mining-drawer-scroll]")
        box = scroll.bounding_box()
        page.mouse.move(box["x"] + box["width"] - 30, box["y"] + box["height"] - 40)
        for _ in range(6):
            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(150)
        state = scroll.evaluate("""(e) => ({viewport: innerHeight, outer: outerHeight,
            panelBottom: e.getBoundingClientRect().bottom,
            lastBottom: e.lastElementChild.getBoundingClientRect().bottom,
            remaining: e.scrollHeight - e.clientHeight - e.scrollTop})""")
        assert state["remaining"] < 2 and state["lastBottom"] <= state["viewport"], state
        assert state["viewport"] < state["outer"], state
        print(state, flush=True)
        page.screenshot(path=str(root / "native-window-scroll.png"))
    print("Pilot opened with native browser window dimensions", flush=True)
    try:
        page.wait_for_event("close", timeout=0)
    except Exception:
        pass
