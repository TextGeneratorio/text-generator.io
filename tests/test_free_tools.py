import json
import re

import pytest
from fastapi.testclient import TestClient

import main
from questions import free_tools
from questions.free_tool_landings import LANDINGS

client = TestClient(main.app)
ORIGIN = {"origin": "https://text-generator.io"}


@pytest.fixture(autouse=True)
def _reset():
    free_tools.reset_limits()
    yield
    free_tools.reset_limits()


def _ld_blocks(html):
    return [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]


@pytest.mark.parametrize("slug", list(LANDINGS))
def test_landing_pages_render_seo_and_faq(slug):
    ft = LANDINGS[slug]
    r = client.get(ft["path"], headers={"user-agent": "t"})
    assert r.status_code == 200
    html = r.text
    assert f"<title>{ft['title']}</title>" in html
    assert html.count("<h1") == 1 and ft["h1"] in html
    assert f'<link rel="canonical" href="https://text-generator.io{ft["path"]}">' in html
    if not ft.get("premium"):
        assert "Try it free, no signup" in html and 'href="/subscribe"' in html
    faq = [n for b in _ld_blocks(html) for n in b.get("@graph", []) if n.get("@type") == "FAQPage"]
    assert len(faq) == 1
    for q, a in ft["faq"]:
        assert any(e["name"] == q and e["acceptedAnswer"]["text"] == a for e in faq[0]["mainEntity"])
        assert f"<summary>{q}</summary>" in html.replace("&#39;", "'")
    for other in LANDINGS.values():
        if other is not ft:
            assert f'href="{other["path"]}"' in html
    assert 30 <= len(ft["title"]) <= 60 and 70 <= len(ft["description"]) <= 160


@pytest.mark.parametrize("slug", ["domain-generator", "prompt-optimizer"])
def test_premium_tools_show_free_preview_when_subscription_required(slug, monkeypatch):
    from questions import subscription_utils

    monkeypatch.setattr(main, "USE_POSTGRES", True)
    monkeypatch.setattr(main, "get_current_user", lambda request, db: None)
    monkeypatch.setattr(subscription_utils, "get_subscription_status", lambda user: {"subscription_required": True, "message": "Subscribe"})
    html = client.get(LANDINGS[slug]["path"]).text
    assert "Try it free, no signup" in html and html.count("<h1") == 1
    assert f'href="/login?next=%2Ftools%2F{slug}"' in html


def test_sitemap_lists_free_tools():
    xml = client.get("/sitemap.xml").text
    for ft in LANDINGS.values():
        assert f"<loc>https://text-generator.io{ft['path']}</loc>" in xml


def test_free_api_requires_site_origin_and_rate_limits(monkeypatch):
    calls = []

    def fake_search(description, ideas, excluded, **kw):
        calls.append(kw["count"])
        return {"domains": [{"domain": "bakeflow.com", "status": "available", "why": "short"}]}

    monkeypatch.setattr(free_tools, "run_domain_search", fake_search)
    body = {"description": "preorders for small bakeries"}
    assert client.post("/api/free-tools/domain-ideas", json=body).status_code == 403
    r = client.post("/api/free-tools/domain-ideas", json=body, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["domains"][0]["domain"] == "bakeflow.com" and calls == [8]
    codes = [client.post("/api/free-tools/domain-ideas", json=body, headers=ORIGIN).status_code for _ in range(free_tools.PER_MINUTE)]
    assert codes[-1] == 429
    assert client.post("/api/free-tools/domain-ideas", json=body, headers=ORIGIN).json()["upgrade_url"] == "/subscribe"


def test_free_edit_and_prompt(monkeypatch):
    class R:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    async def fake_text(text, **kw):
        assert "Fix spelling" in kw["system_message"] and kw["max_tokens"] <= 700
        return R(text="Fixed text.")

    async def fake_json(prompt, schema, **kw):
        return R(data={"prompt": "Better prompt", "changes": ["Added audience"]})

    monkeypatch.setattr(free_tools, "query_text_async", fake_text)
    monkeypatch.setattr(free_tools, "query_tool_json_async", fake_json)
    r = client.post("/api/free-tools/edit", json={"text": "this are a sentence.", "action": "grammar"}, headers=ORIGIN)
    assert r.json()["text"] == "Fixed text."
    assert client.post("/api/free-tools/edit", json={"text": "this are a sentence.", "action": "hack"}, headers=ORIGIN).status_code == 400
    r = client.post("/api/free-tools/prompt", json={"prompt": "write a blog post"}, headers=ORIGIN)
    assert r.json() == {"prompt": "Better prompt", "changes": ["Added audience"], "preview": True, "upgrade_url": "/subscribe", "signup_url": "/signup"}


def test_free_caption_validates_type_and_size(monkeypatch):
    monkeypatch.setattr(free_tools, "_caption", lambda img, name, ct: {"caption": "a cat on a sofa", "model": "microsoft/git-base"})
    bad = client.post("/api/free-tools/caption", files={"image_file": ("a.txt", b"hi", "text/plain")}, headers=ORIGIN)
    assert bad.status_code == 400
    big = client.post("/api/free-tools/caption", files={"image_file": ("a.png", b"0" * (free_tools.MAX_IMAGE_BYTES + 1), "image/png")}, headers=ORIGIN)
    assert big.status_code == 413
    ok = client.post("/api/free-tools/caption", files={"image_file": ("a.png", b"\x89PNG", "image/png")}, headers=ORIGIN)
    assert ok.json()["caption"] == "a cat on a sofa"
