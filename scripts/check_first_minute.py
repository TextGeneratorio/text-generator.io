"""Check the API teaching fixture with Playwright, never the real API."""
import ast
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

file = Path(__file__).resolve().parents[1] / "static/first-minute-v1.html"
url = "https://text-generator.io/static/first-minute-v1.html"


def check(page, public):
    unexpected = []
    errors = []

    def route(request):
        if request.request.url != url:
            unexpected.append(request.request.url)
            return request.abort()
        if public:
            return request.continue_()
        return request.fulfill(path=file, content_type="text/html")

    page.route("**/*", route)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(8000)
    assert page.goto(url).status == 200
    page.click("#run")
    response = json.loads(page.inner_text("#response"))
    assert response[0]["generated_text"].startswith("As the tide went out,")
    page.select_option("#sample", "list")
    assert page.is_disabled("#copy")
    page.click("#run")
    assert "sunscreen" in page.inner_text("#response")
    page.select_option("#sample", "broken")
    page.click("#run")
    page.click("#repair")
    assert page.is_enabled("#copy")
    for bad in ["{", "null", '{"text":"abc","max_length":0}', '{"text":1}']:
        page.fill("#body", bad)
        page.click("#run")
        assert page.is_disabled("#copy")
    prompt = 'A <b>test</b> with "quotes" & a newline\n'
    page.fill("#body", json.dumps({"text": prompt, "max_length": 1}))
    page.click("#run")
    assert page.locator("#response b").count() == 0
    result = json.loads(page.inner_text("#response"))
    assert result[0]["stop_reason"] == "max_length"
    page.locator("summary").click()
    snippet = ast.parse(page.inner_text("#code"))
    assert json.loads(ast.literal_eval(snippet.body[1].value.args[0])) == result
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors and not unexpected, (errors, unexpected)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-features=MediaRouter,DialMediaRouteProvider"])
        for width in [320, 1440]:
            page = browser.new_page(viewport={"width": width, "height": 900})
            check(page, "--public" in sys.argv)
            page.close()
            print(f"{width}px passed")
        browser.close()
