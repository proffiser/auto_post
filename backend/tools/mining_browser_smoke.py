"""Browser check for the isolated local YouTube pilot; credentials never printed."""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1] / "storage" / "youtube-pilot"
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 1000})
    login = json.loads((root / "pilot-login.json").read_text(encoding="utf-8"))
    response = context.request.post("http://127.0.0.1:5173/api/auth/login", data=login)
    assert response.status == 200
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto("http://127.0.0.1:5173/studio/mining")
    page.get_by_role("heading", name="Creative Mining", exact=True).wait_for()
    page.locator("button.card").first.wait_for()
    count = page.locator("button.card").count()
    assert count >= 25
    page.wait_for_function("document.querySelector('button.card img')?.naturalWidth > 0", timeout=30000)
    page.screenshot(path=str(root / "mining-desktop.png"), full_page=True)
    page.get_by_role("button", name="Сохранённые", exact=True).click()
    page.wait_for_timeout(1000)
    page.locator("button.card").first.click()
    page.get_by_role("heading", name="Creative DNA · проверка оператором", exact=True).wait_for()
    page.get_by_role("heading", name="Журнал Creative Mining", exact=True).wait_for()

    def check_drawer_scroll():
        drawer = page.locator('[data-mining-drawer-scroll]')
        original_y = page.evaluate('window.scrollY')
        bounds = drawer.bounding_box()
        page.mouse.move(bounds['x'] + bounds['width'] - 35, bounds['y'] + bounds['height'] - 40)
        for _ in range(6):
            page.mouse.wheel(0, 1500)
            page.wait_for_timeout(150)
        state = drawer.evaluate('(el) => ({top: el.scrollTop, remaining: el.scrollHeight - el.clientHeight - el.scrollTop, lastBottom: el.lastElementChild.getBoundingClientRect().bottom, viewport: window.innerHeight})')
        assert state['top'] > 0 and state['remaining'] < 2, state
        assert state['lastBottom'] <= state['viewport'], state
        assert page.evaluate('window.scrollY') == original_y
        close = page.get_by_role('button', name='Закрыть', exact=True).bounding_box()
        assert close and 0 <= close['y'] < state['viewport']

    check_drawer_scroll()
    page.screenshot(path=str(root / "mining-reference.png"), full_page=True)
    page.get_by_role("button", name="Закрыть", exact=True).click()
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(500)
    page.locator('button.card').first.click()
    page.get_by_role('heading', name='Журнал Creative Mining', exact=True).wait_for()
    check_drawer_scroll()
    page.keyboard.press('Escape')
    assert page.get_by_role('dialog', name='Референс').count() == 0
    assert page.evaluate('document.body.style.overflow') != 'hidden'
    overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
    page.screenshot(path=str(root / "mining-mobile.png"), full_page=True)
    assert not errors, errors
    assert not overflow, "horizontal overflow on mobile"
    print(json.dumps({"browser_ok": True, "candidate_cards": count, "page_errors": len(errors),
                      "mobile_overflow": overflow}))
    browser.close()
