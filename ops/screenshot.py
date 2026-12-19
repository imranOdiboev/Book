"""Capture the provisioned local dashboard as a CI artifact."""

from pathlib import Path

from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chrome")
    context = browser.new_context(
        base_url="http://127.0.0.1:3000",
        viewport={"width": 1536, "height": 1180},
        locale="ru-RU",
    )
    response = context.request.post(
        "/login", data={"user": "admin", "password": "bookshelf-demo"}
    )
    assert response.ok, f"Grafana login failed with HTTP {response.status}"
    page = context.new_page()
    page.goto("/d/bookshelf/library?orgId=1&kiosk&from=now-3m&to=now")
    page.get_by_text("Запросы по репликам", exact=True).first.wait_for()
    page.locator("canvas").first.wait_for()
    # Let the current 5-second scrape reach all panels before capture.
    page.wait_for_timeout(6000)
    Path("reports").mkdir(exist_ok=True)
    page.screenshot(path="reports/grafana.png")
    browser.close()
