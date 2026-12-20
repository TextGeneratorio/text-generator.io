"""E2E: an anonymous visitor can run the playground on the free tier and gets upsold on limits.

Needs a running site (default http://127.0.0.1:8083, override with TEXTGEN_E2E_URL); skipped
when it is not reachable. The generate API is stubbed with Playwright routes, so no model runs.
Set VISUALBENCH_CHROME to use an already-downloaded chromium binary.
"""
import json
import os

import pytest
import requests

BASE_URL = os.getenv("TEXTGEN_E2E_URL", "http://127.0.0.1:8083").rstrip("/")


def _site_up() -> bool:
    try:
        return requests.get(f"{BASE_URL}/playground", timeout=5).status_code == 200
    except requests.RequestException:
        return False


pytestmark = pytest.mark.skipif(not _site_up(), reason=f"site not running at {BASE_URL}")


@pytest.fixture()
def page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("VISUALBENCH_CHROME") or None)
        ctx = browser.new_context(viewport={"width": 1366, "height": 800})
        pg = ctx.new_page()
        # Anonymous visitor regardless of what the local DB holds.
        pg.route("**/api/current-user", lambda r: r.fulfill(status=401, body='{"detail":"Not authenticated"}',
                                                          content_type="application/json"))
        yield pg
        browser.close()


def _open_playground(page):
    page.goto(f"{BASE_URL}/playground", wait_until="load")
    page.wait_for_function("() => document.querySelector('.CodeMirror') && "
                           "document.querySelector('.CodeMirror').CodeMirror.getValue().length > 0")


def test_anonymous_visitor_can_generate_and_sees_free_preview_note(page):
    seen = {}

    def handle(route):
        seen["headers"] = route.request.headers
        seen["body"] = json.loads(route.request.post_data or "{}")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps([{"generated_text": seen["body"].get("text", "") + " Keeps coffee hot."}]))

    page.route("**/api/v1/generate", handle)
    _open_playground(page)

    play = page.locator("#playground-play")
    assert play.is_enabled(), "play must be usable before signing in"
    play.click()

    page.locator(".playground-free-note").wait_for(timeout=10000)
    assert "Free preview" in page.locator(".playground-free-note").inner_text()
    assert "secret" not in seen["headers"], "anonymous requests must not send an empty secret header"
    assert seen["body"]["text"].startswith("Write a short")
    assert "Keeps coffee hot." in page.evaluate("document.querySelector('.CodeMirror').CodeMirror.getValue()")


def test_free_tier_rate_limit_shows_upgrade_prompt(page):
    page.route("**/api/v1/generate", lambda r: r.fulfill(
        status=429, content_type="application/json", body='{"detail":"Free tier rate limit reached."}'))
    _open_playground(page)
    page.locator("#playground-play").click()
    results = page.locator("#response-results")
    results.get_by_text("Free preview limit reached").wait_for(timeout=10000)
    assert results.locator("#playground-subscribe-button").inner_text().strip() == "See plans"
    assert "429" not in results.inner_text()


def test_paywall_402_shows_subscribe_prompt(page):
    body = {"error": {"code": "subscription_required", "message": "Subscribe to Text Generator to use GPU-backed features.",
                      "subscribe_url": "https://text-generator.io/subscribe"},
            "detail": "Subscribe to Text Generator to use GPU-backed features."}
    page.route("**/api/v1/generate", lambda r: r.fulfill(status=402, content_type="application/json",
                                                         body=json.dumps(body)))
    _open_playground(page)
    page.locator("#playground-play").click()
    results = page.locator("#response-results")
    results.get_by_text("Subscription Required").wait_for(timeout=10000)
    assert "Subscribe to Text Generator" in results.inner_text()
