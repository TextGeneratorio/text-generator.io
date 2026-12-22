"""No-signup previews for the four free tool landing pages.

Each preview reuses the backend the paid tool already calls (domain search, the
tool model, the GIT-base caption API) with small inputs, small outputs and
per-IP/global limits. Anything beyond a preview points to /subscribe.
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from typing import Optional

import requests
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from questions import textgen_auth
from questions.domain_search import DomainSearchError, run_domain_search, safety_identifier_for
import logging
from questions.tool_ai import DEFAULT_TOOL_MODEL, ToolAIError, query_text_async, query_tool_json_async

logger = logging.getLogger(__name__)
router = APIRouter()

PER_MINUTE = int(os.getenv("FREE_TOOLS_PER_MINUTE", "4"))
PER_DAY = int(os.getenv("FREE_TOOLS_PER_DAY", "15"))
GLOBAL_PER_DAY = int(os.getenv("FREE_TOOLS_GLOBAL_PER_DAY", "1500"))
CAPTION_URL = os.getenv("FREE_TOOLS_CAPTION_URL", "https://api.text-generator.io/api/v1/image-caption")
MAX_IMAGE_BYTES = 4 * 1024 * 1024
UPGRADE = {"upgrade_url": "/subscribe", "signup_url": "/signup"}

_minute = textgen_auth._RateLimiter()
_day = textgen_auth._RateLimiter()
_global = {"day": "", "n": 0}
_global_lock = threading.Lock()


def _origin_ok(request: Request) -> bool:
    extra = {o.strip().rstrip("/").lower() for o in os.getenv("FREE_TOOLS_EXTRA_ORIGINS", "").split(",") if o.strip()}
    return textgen_auth.request_origin(request.headers) in (textgen_auth.free_origins() | extra)


def _deny(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail, **UPGRADE}, status_code=status)


def check_quota(request: Request) -> Optional[JSONResponse]:
    if not _origin_ok(request):
        return _deny(403, "Free previews run on text-generator.io. Use an API key for programmatic access.")
    ip = textgen_auth.client_ip(request)
    if not _minute.allow(ip, PER_MINUTE, 60.0):
        return _deny(429, "Too many previews in a minute. Wait a moment, or subscribe for unlimited use.")
    if not _day.allow(ip, PER_DAY, 86400.0):
        return _deny(429, f"You've used today's {PER_DAY} free previews. Subscribe to keep going.")
    today = time.strftime("%Y-%m-%d", time.gmtime())
    with _global_lock:
        if _global["day"] != today:
            _global["day"], _global["n"] = today, 0
        if _global["n"] >= GLOBAL_PER_DAY:
            return _deny(429, "Free previews are at today's limit. Subscribe for full access.")
        _global["n"] += 1
    return None


def reset_limits() -> None:
    _minute.reset()
    _day.reset()
    with _global_lock:
        _global["day"], _global["n"] = "", 0


class DomainIdeasRequest(BaseModel):
    description: str = Field(..., max_length=600)


class PromptRequest(BaseModel):
    prompt: str = Field(..., max_length=2000)


EDIT_ACTIONS = {
    "improve": "Rewrite the text so it is clearer and reads well. Keep the meaning, facts and language.",
    "shorten": "Shorten the text to about half its length while keeping every key point.",
    "grammar": "Fix spelling, grammar and punctuation only. Change nothing else.",
    "continue": "Continue the text naturally for two to four sentences in the same voice. Return only the new sentences.",
    "formal": "Rewrite the text in a professional, friendly business tone. Keep the meaning.",
}


class EditRequest(BaseModel):
    text: str = Field(..., max_length=1500)
    action: str = "improve"


@router.post("/api/free-tools/domain-ideas")
async def free_domain_ideas(request: Request, payload: DomainIdeasRequest):
    description = payload.description.strip()
    if len(description) < 8:
        return _deny(400, "Describe your business or product in a few words.")
    if denied := check_quota(request):
        return denied
    try:
        result = await asyncio.to_thread(
            run_domain_search,
            description,
            [],
            [],
            count=8,
            safety_identifier=safety_identifier_for(textgen_auth.client_ip(request)),
        )
    except DomainSearchError as exc:
        logger.warning("free domain preview failed: %s", exc)
        return _deny(502, "Domain ideas are busy. Please try again.")
    domains = [
        {"domain": d.get("domain", ""), "status": d.get("status", "unknown"), "why": d.get("why", "")}
        for d in result.get("domains", [])[:8]
    ]
    return {"domains": domains, "preview": True, **UPGRADE}


@router.post("/api/free-tools/prompt")
async def free_prompt(request: Request, payload: PromptRequest):
    prompt = payload.prompt.strip()
    if len(prompt) < 8:
        return _deny(400, "Paste a prompt of at least a few words.")
    if denied := check_quota(request):
        return denied
    schema = {
        "type": "object",
        "properties": {"prompt": {"type": "string"}, "changes": {"type": "array", "items": {"type": "string"}}},
        "required": ["prompt", "changes"],
    }
    try:
        result = await query_tool_json_async(
            f"Rough prompt:\n{prompt}",
            schema,
            system_message=(
                "You improve prompts for AI models. Keep the user's intent. Add the audience, output format, "
                "constraints and a definition of success where missing. Do not invent facts about the user. "
                "List up to four short changes you made."
            ),
            model=DEFAULT_TOOL_MODEL,
            max_tokens=900,
            temperature=0.4,
        )
    except ToolAIError as exc:
        logger.warning("free prompt preview failed: %s", exc)
        return _deny(502, "The prompt optimizer is busy. Please try again.")
    improved = str(result.data.get("prompt") or "").strip()
    if not improved:
        return _deny(502, "The improved prompt came back empty. Please try again.")
    changes = [str(c).strip() for c in result.data.get("changes") or [] if str(c).strip()][:4]
    return {"prompt": improved, "changes": changes, "preview": True, **UPGRADE}


@router.post("/api/free-tools/edit")
async def free_edit(request: Request, payload: EditRequest):
    text = payload.text.strip()
    instruction = EDIT_ACTIONS.get(payload.action)
    if not instruction:
        return _deny(400, "Choose one of the editing actions.")
    if len(text) < 10:
        return _deny(400, "Paste at least one sentence.")
    if denied := check_quota(request):
        return denied
    try:
        result = await query_text_async(
            text,
            system_message=f"You are a writing assistant. {instruction} Return only the resulting text, no preamble.",
            model=DEFAULT_TOOL_MODEL,
            max_tokens=700,
            temperature=0.5,
        )
    except ToolAIError as exc:
        logger.warning("free edit preview failed: %s", exc)
        return _deny(502, "The editor is busy. Please try again.")
    return {"text": result.text.strip(), "action": payload.action, "preview": True, **UPGRADE}


def _caption(image: bytes, filename: str, content_type: str) -> dict:
    import sellerinfo

    resp = requests.post(
        CAPTION_URL,
        headers={"secret": sellerinfo.TEXT_GENERATOR_SECRET},
        files={"image_file": (filename, image, content_type)},
        data={"fast_mode": "true"},
        timeout=(5, 90),
    )
    resp.raise_for_status()
    return resp.json()


@router.post("/api/free-tools/caption")
async def free_caption(request: Request, image_file: UploadFile = File(...), fast_mode: bool = Form(True)):
    ctype = (image_file.content_type or "").lower()
    if ctype not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
        return _deny(400, "Upload a JPEG, PNG, WebP or GIF image.")
    image = await image_file.read(MAX_IMAGE_BYTES + 1)
    if not image:
        return _deny(400, "The image was empty.")
    if len(image) > MAX_IMAGE_BYTES:
        return _deny(413, "Free previews accept images up to 4 MB.")
    if denied := check_quota(request):
        return denied
    try:
        data = await asyncio.to_thread(_caption, image, (image_file.filename or "image")[:120], ctype)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("free caption preview failed: %s", exc)
        return _deny(502, "Captioning is busy. Please try again in a minute.")
    caption = str(data.get("caption") or "").strip()
    if not caption:
        return _deny(502, "No caption came back. Try another image.")
    return {"caption": caption, "model": data.get("model", "microsoft/git-base"), "preview": True, **UPGRADE}
