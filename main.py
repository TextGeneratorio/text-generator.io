#!/usr/bin/env python
import asyncio
import io
import json
import os
import sys
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Union
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest, urlopen
from urllib.parse import quote_plus, urlencode

def _reload_stale_anyio_modules() -> None:
    """Repair workers forked from a gunicorn master with pre-upgrade AnyIO modules."""
    eventloop = sys.modules.get("anyio._core._eventloop")
    exceptions = sys.modules.get("anyio._core._exceptions")
    if (
        eventloop is not None
        and not hasattr(eventloop, "set_current_async_library")
    ) or (
        exceptions is not None
        and not hasattr(exceptions, "RunFinishedError")
    ):
        for module_name in list(sys.modules):
            if module_name == "anyio" or module_name.startswith("anyio."):
                del sys.modules[module_name]


_reload_stale_anyio_modules()

import boto3
import requests
from fastapi import Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.datastructures import URL
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from questions import blog_fixtures, doc_fixtures, fixtures, openpaths_tools, prompt_fixtures, prompt_search, tool_fixtures
from questions.seo_pages import build_sitemap_xml, router as seo_router
from questions.deep_research import DeepResearchError, run_deep_research
from questions.domain_search import (
    DEFAULT_DOMAIN_IDEAS,
    DEFAULT_DOMAIN_SEARCH_PROMPT,
    DomainSearchError,
    run_domain_search,
    safety_identifier_for,
)
from questions.keyword_explorer import run_keyword_explorer
from questions.logging_config import get_logger
from questions.tool_ai import (
    DEFAULT_TEXT_MODEL,
    DEFAULT_TOOL_MODEL,
    ToolAIError,
    query_text_async,
    query_tool_json_async,
)
from questions.provider_catalog import (
    MODELS,
    PROVIDERS,
    PROVIDERS_BY_SLUG,
    model_to_dict,
    provider_models,
    provider_to_dict,
    resolve_model,
)

# Import database models conditionally
HAS_NDB = False
print("NDB models disabled - using PostgreSQL only")


# Create mock classes to prevent import errors
class User:
    @staticmethod
    def bySecret(secret):
        return None

    @staticmethod
    def byId(uid):
        return None


class Document:
    pass


# Enable PostgreSQL for production use
USE_POSTGRES = True

# Import new PostgreSQL models and auth
try:
    from questions.auth import (
        SESSION_COOKIE_MAX_AGE_SECONDS,
        create_user,
        create_password_reset_token,
        get_current_user,
        get_user_from_session,
        login_or_create_user,
        set_session_for_user,
        validate_and_consume_reset_token,
    )
    from questions.db_models_postgres import DATABASE_URL, create_tables, get_db

    # Test if the functions actually work with a proper database
    USE_POSTGRES = True  # Enable PostgreSQL for production
    try:
        # Test if we can actually get a database session
        test_db = get_db()
        next(test_db)  # This will fail if no database is configured
        print(f"✅ PostgreSQL connection successful: {DATABASE_URL}")
    except Exception as e:
        print(f"❌ PostgreSQL database connection failed: {e}")
        print(f"Database URL: {DATABASE_URL}")
        USE_POSTGRES = False
except ImportError as e:
    USE_POSTGRES = False
    print(f"PostgreSQL modules not available: {e}, using fallback auth")

# Create dummy get_db function if needed
if not USE_POSTGRES:
    SESSION_COOKIE_MAX_AGE_SECONDS = 10 * 365 * 24 * 60 * 60

    def get_db():
        return None


from questions.credits import (
    CREDIT_PACK_UNIT_CENTS as CREDITS_UNIT_CENTS,
    STRIPE_CREDIT_BALANCE_METADATA_KEY as CREDITS_BALANCE_METADATA_KEY,
    appnz_api_key,
    appnz_tts_upstream_url,
    estimate_appnz_tts_credits,
    get_autotopup_settings,
    get_stripe_credit_balance_cents,
    increment_stripe_credit_balance_cents,
    maybe_autotopup,
    payment_method_from_checkout_session,
    set_autotopup_settings,
    set_stripe_credit_balance_cents,
    store_payment_method_id,
)
from questions.models import CreateCheckoutRequest, CreateUserRequest, GenerateParams
from questions.payments.payments import (
    get_or_create_stripe_customer,
    get_self_hosted_subscription_count_for_user,
    get_subscription_item_id_for_user_email,
    get_subscription_item_id_for_user_email_async,
    validate_stripe_customer,
)
from questions import th_analytics
from questions.utils import get_env_var, random_string


def normalize_surrogate_text(value: Any) -> Any:
    """Convert escaped UTF-16 surrogate pairs in fixture data into valid Unicode."""
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, list):
        return [normalize_surrogate_text(item) for item in value]
    if isinstance(value, dict):
        return {key: normalize_surrogate_text(item) for key, item in value.items()}
    return value


def set_session_cookie(response: Response, session_secret: str) -> None:
    response.set_cookie(
        key="session_secret",
        value=session_secret,
        max_age=SESSION_COOKIE_MAX_AGE_SECONDS,
        httponly=True,
        secure=False,  # Set to True in production with HTTPS
        samesite="lax",
        path="/",
    )

# Import gameon utils conditionally
try:
    from questions.gameon_utils import GameOnUtils

    HAS_GAMEON = True
except Exception as e:
    print(f"GameOn utils not available: {e}")
    HAS_GAMEON = False

    class GameOnUtils:
        pass


# Claude is reachable by model id through the provider router (query_text_async);
# no direct Anthropic client is needed here.

# Import needed types and modules

# pip install google-api-python-client google-cloud-storage google-auth-httplib2 google-auth-oauthlib

FACEBOOK_APP_ID = os.environ.get("FACEBOOK_APP_ID", "")
FACEBOOK_APP_SECRET = os.environ.get("FACEBOOK_APP_SECRET", "")

config = {}
config["webapp2_extras.sessions"] = dict(secret_key=os.environ.get("SESSION_SECRET", "change-me-in-env"))

templates = Jinja2Templates(directory=".")

OPENPATHS_API_BASE = os.environ.get("OPENPATHS_API_BASE", "https://openpaths.io/v1")
OPENPATHS_API_KEY = os.environ.get("OPENPATHS_API_KEY", "")
OPENPATHS_ROUTER_MODELS = [
    model.strip()
    for model in os.environ.get("OPENPATHS_ROUTER_MODELS", "deepseek-v4-flash,claude-haiku-5-5").split(",")
    if model.strip()
]


class MarketingWorkflowRequest(BaseModel):
    workflow: str
    target_url: Optional[str] = ""
    competitor_urls: List[str] = Field(default_factory=list)
    business_context: Optional[str] = ""


def call_openpaths_chat(model: str, messages: List[Dict[str, str]], temperature: float = 0.2) -> str:
    """
    Call OpenPaths' OpenAI-compatible endpoint (https://openpaths.io/v1/chat/completions).
    """
    if not OPENPATHS_API_KEY:
        raise HTTPException(status_code=503, detail="OPENPATHS_API_KEY is not configured on the server.")

    endpoint = f"{OPENPATHS_API_BASE.rstrip('/')}/chat/completions"
    payload = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
    ).encode("utf-8")

    req = UrlRequest(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {OPENPATHS_API_KEY}",
        },
        method="POST",
    )

    try:
        with urlopen(req, timeout=40) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except HTTPError as e:
        error_body = e.read().decode("utf-8", errors="ignore")
        logger.error(f"OpenPaths HTTP error ({e.code}): {error_body}")
        raise HTTPException(status_code=502, detail="OpenPaths request failed.")
    except URLError as e:
        logger.error(f"OpenPaths network error: {e}")
        raise HTTPException(status_code=502, detail="Could not reach OpenPaths API.")
    except Exception as e:
        logger.error(f"OpenPaths unexpected error: {e}")
        raise HTTPException(status_code=500, detail="Unexpected OpenPaths error.")

    content = (
        body.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "")
    )
    if not content:
        raise HTTPException(status_code=502, detail="OpenPaths returned an empty response.")
    return content


def is_crawler_user_agent(user_agent: str) -> bool:
    """Return True for crawlers and link preview agents that do not need auth UI hydration."""
    if not user_agent:
        return False

    lowered = user_agent.lower()
    crawler_markers = (
        "ahrefsbot",
        "applebot",
        "baiduspider",
        "bingbot",
        "discordbot",
        "duckduckbot",
        "facebookexternalhit",
        "facebot",
        "googlebot",
        "linkedinbot",
        "meta-externalagent",
        "pinterestbot",
        "semrushbot",
        "slackbot",
        "telegrambot",
        "twitterbot",
        "whatsapp",
        "yandexbot",
        "yandexrenderresourcesbot",
    )
    return any(marker in lowered for marker in crawler_markers)


def get_base_template_vars(request: Request) -> Dict[str, Any]:
    """
    Get base template variables that are common to all templates
    """
    # Detect if user is on Mac for keyboard shortcuts
    is_mac = False
    user_agent = ""
    try:
        user_agent = request.headers.get("user-agent", "")
        if user_agent:
            is_mac = user_agent.lower().find("mac") != -1
    except Exception:
        is_mac = False
        user_agent = ""

    skip_auth_hydration = is_crawler_user_agent(user_agent)

    return {
        "request": request,
        "static_url": GCLOUD_STATIC_BUCKET_URL,
        "is_debug": debug if "debug" in globals() else False,
        "app_name": "Text Generator",
        "gcloud_static_bucket_url": GCLOUD_STATIC_BUCKET_URL,
        "facebook_app_id": FACEBOOK_APP_ID,
        "skip_auth_hydration": skip_auth_hydration,
        "fixtures": json.dumps(
            {
                "is_mac": is_mac,
                "inference_server_url": INFERENCE_SERVER_URL,
                "skip_auth_hydration": skip_auth_hydration,
            }
        ),
    }


from fastapi import FastAPI

GCLOUD_STATIC_BUCKET_URL = "https://text-generatorstatic.text-generator.io/static"
import stripe
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

import sellerinfo

from questions import omniserve_paywall, textgen_auth

app = FastAPI(
    openapi_url="/static/openapi.json",
    docs_url="/swagger-docs",
    redoc_url="/redoc",
    title="Generate Text API",
    description="Generate text, control stopping criteria like max_length/max_sentences",
    # root_path="https://api.text-generator.io",
    version="1",
)
omniserve_paywall.install(app)

# Initialize logger
logger = get_logger(__name__)

MONITORING_RUNTIME_DIR = Path(
    os.getenv(
        "TEXTGEN_MONITORING_RUNTIME_DIR",
        str(Path(__file__).resolve().parent / "monitoring" / "runtime"),
    )
)
FRONTEND_ERROR_LOG_FILE = Path(
    os.getenv("TEXTGEN_FRONTEND_ERROR_LOG", str(MONITORING_RUNTIME_DIR / "frontend-errors.jsonl"))
)
MAX_FRONTEND_ERROR_LOG_BYTES = max(1024, int(os.getenv("TEXTGEN_FRONTEND_ERROR_MAX_BYTES", "131072")))
MAX_REQUEST_LOG_URL_LENGTH = max(128, int(os.getenv("TEXTGEN_REQUEST_LOG_URL_MAX_CHARS", "2048")))
OPENAPI_JSON_PATH = Path("static/openapi.json")
_OPENAPI_SPEC_CACHE: Optional[dict[str, Any]] = None


def format_request_url_for_log(request: Request) -> str:
    url = str(request.url)
    if len(url) <= MAX_REQUEST_LOG_URL_LENGTH:
        return url

    suffix = f"...[truncated {len(url) - MAX_REQUEST_LOG_URL_LENGTH} chars]"
    keep_length = max(1, MAX_REQUEST_LOG_URL_LENGTH - len(suffix))
    return url[:keep_length] + suffix


def load_openapi_spec() -> dict[str, Any]:
    global _OPENAPI_SPEC_CACHE
    try:
        spec = json.loads(OPENAPI_JSON_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        logger.exception("Failed to load static OpenAPI spec from %s", OPENAPI_JSON_PATH)
        if _OPENAPI_SPEC_CACHE is not None:
            return deepcopy(_OPENAPI_SPEC_CACHE)
        return app.openapi()

    _OPENAPI_SPEC_CACHE = spec
    return deepcopy(spec)


# Add logging middleware
@app.middleware("http")
async def log_requests(request: Request, call_next):
    start_time = time.time()
    request_url = format_request_url_for_log(request)
    logger.info(f"Starting request: {request.method} {request_url}")

    # Process the request
    response = await call_next(request)

    # Calculate processing time
    process_time = time.time() - start_time

    # Log the response
    logger.info(
        f"Completed request: {request.method} {request_url} "
        f"- Status: {response.status_code} "
        f"- Time: {process_time:.3f}s"
    )

    return response


def truncate_frontend_log_value(value: Any, max_string_length: int = 12000, depth: int = 0) -> Any:
    if depth > 5:
        return "[truncated-depth]"
    if isinstance(value, str):
        if len(value) <= max_string_length:
            return value
        return value[:max_string_length] + "...[truncated]"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [truncate_frontend_log_value(item, max_string_length, depth + 1) for item in value[:50]]
    if isinstance(value, dict):
        redacted_keys = {"cookie", "authorization", "secret", "password", "token"}
        sanitized = {}
        for key, item in list(value.items())[:80]:
            key_text = str(key)
            if key_text.lower() in redacted_keys:
                sanitized[key_text] = "[redacted]"
            else:
                sanitized[key_text] = truncate_frontend_log_value(item, max_string_length, depth + 1)
        return sanitized
    return truncate_frontend_log_value(str(value), max_string_length, depth + 1)


@app.post("/api/frontend-error")
async def log_frontend_error(request: Request):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_FRONTEND_ERROR_LOG_BYTES:
                raise HTTPException(status_code=413, detail="Frontend log payload too large")
        except ValueError:
            pass

    try:
        body = await request.body()
    except ClientDisconnect:
        logger.info("Frontend error reporter disconnected before request body was read")
        return Response(status_code=204)

    if len(body) > MAX_FRONTEND_ERROR_LOG_BYTES:
        raise HTTPException(status_code=413, detail="Frontend log payload too large")

    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="Invalid frontend log payload")

    record = {
        "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "client_ip": request.headers.get("cf-connecting-ip") or (request.client.host if request.client else None),
        "cf_ray": request.headers.get("cf-ray"),
        "user_agent": request.headers.get("user-agent"),
        "referer": request.headers.get("referer"),
        "payload": truncate_frontend_log_value(payload),
    }

    try:
        FRONTEND_ERROR_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with FRONTEND_ERROR_LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError as exc:
        logger.warning("Dropping frontend error log because the log file is unavailable: %s", exc)
        return JSONResponse({"status": "dropped", "reason": "log_unavailable"}, status_code=202)

    return JSONResponse({"status": "logged"})


@app.on_event("startup")
async def startup_event():
    """Configure logging on startup"""
    logger.info("Starting 20-questions application")
    logger.info(f"USE_POSTGRES: {USE_POSTGRES}")
    logger.info(f"Environment: {os.getenv('ENVIRONMENT', 'development')}")

    ensure_postgres_schema("startup")

    from questions.winback import start_scheduler as start_winback_scheduler

    start_winback_scheduler()


def ensure_postgres_schema(context: str) -> bool:
    if USE_POSTGRES:
        try:
            create_tables()
            logger.info("Ensured PostgreSQL schema exists during %s", context)
            return True
        except Exception:
            logger.exception("Failed to ensure PostgreSQL schema during %s", context)
    return False


def is_missing_database_table_error(exc: Exception) -> bool:
    seen = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if getattr(current, "pgcode", None) == "42P01":
            return True
        message = str(current).lower()
        if ("relation " in message and " does not exist" in message) or "no such table" in message:
            return True
        current = getattr(current, "orig", None) or getattr(current, "__cause__", None)
    return False


@app.on_event("shutdown")
async def shutdown_event():
    """Log shutdown event"""
    logger.info("Shutting down 20-questions application")


# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # In production, specify actual origins
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Import the new router conditionally
try:
    from routes import documents

    HAS_ROUTES = True
except Exception as e:
    print(f"Routes not available: {e}")
    HAS_ROUTES = False

# Include the documents router if available
if HAS_ROUTES:
    app.include_router(documents.router)

# Include the agent router
try:
    from questions.agent.router import router as agent_router

    app.include_router(agent_router)
    print("✅ Agent router loaded (tools, skills, chat, batch, cron, BYOK)")
except Exception as e:
    print(f"⚠️  Agent router not available: {e}")


def user_secret_matches(secret):
    # check if the secret is valid
    if secret is None:
        return False

    # Check in PostgreSQL database if available
    if USE_POSTGRES:
        try:
            from questions.db_models_postgres import SessionLocal
            from questions.db_models_postgres import User as UserPG

            db = SessionLocal()
            try:
                user = UserPG.get_by_secret(db, secret)
                if user:
                    # Import session management from auth module
                    from questions.auth import set_session_for_user

                    set_session_for_user(user)
                    return True
            finally:
                db.close()
        except Exception:
            pass

    # No user found in PostgreSQL
    return False


def request_authorized(request: Request, secret):
    if secret == "hey you, please purchase for real":
        return True

    # User secret validation
    if user_secret_matches(secret):
        return True

    logger.warning(
        f"Unauthorized request attempt: secret={'present' if secret else 'missing'}, headers={request.headers}, url={request.url}"
    )
    return False


def request_authorized_with_subscription_validation(request: Request, secret):
    """
    Enhanced authorization that validates both user authentication and subscription status.
    This should be used for Claude API calls to prevent unauthorized access.
    """
    # First do basic authorization
    if not request_authorized(request, secret):
        return False

    # Validate subscription for all requests (no exceptions)
    try:
        from questions.db_models_postgres import SessionLocal
        from questions.db_models_postgres import User as UserPG
        from questions.subscription_utils import validate_subscription_with_backend_secret_cached

        if secret and secret != "hey you, please purchase for real":
            db = SessionLocal()
            try:
                user = UserPG.get_by_secret(db, secret)
                if user:
                    # Get validation token from headers
                    validation_token = request.headers.get("X-Validation-Token")
                    if not validate_subscription_with_backend_secret_cached(user, validation_token):
                        logger.warning(f"Subscription validation failed for user {user.email}")
                        return False
                    return True
            finally:
                db.close()
    except Exception as e:
        logger.error(f"Error during subscription validation: {e}")
        return False

    return False


@app.middleware("http")
async def redirect_domain(request: Request, call_next):
    # permanent redirect from language-generator.app.nz   to language-generator.io
    if request.url.hostname == "language-generator.app.nz":
        return RedirectResponse("https://text-generator.io" + request.url.path, status_code=301)
    # if request.url.scheme == "http":
    #     url = request.url.with_scheme("https")
    #     return RedirectResponse(url=url)
    return await call_next(request)


app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def static_cache_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") and response.status_code == 200 and "cache-control" not in response.headers:
        # edge caches for a month and is purged by ./deploy.sh; browsers revalidate quickly so URLs need no version strings
        browser_ttl = 2592000 if path.startswith("/static/libs/") or path.endswith(
            (".woff2", ".woff", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico", ".mp3")
        ) else 600
        response.headers["Cache-Control"] = f"public, max-age={browser_ttl}, s-maxage=2592000, stale-while-revalidate=86400"
    return response


# app.add_middleware(HTTPSRedirectMiddleware)


app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/gameon/static", StaticFiles(directory="gameon/static"), name="gameon/static")

debug = (
    os.environ.get("SERVER_SOFTWARE", "").startswith("Development")
    or os.environ.get("IS_DEVELOP", "") == 1
    or Path("models/debug.env").exists()
)

# Configure inference server URL
INFERENCE_SERVER_URL = os.environ.get("INFERENCE_SERVER_URL", "https://api.text-generator.io")
if debug:
    # Default to local inference server in development
    INFERENCE_SERVER_URL = os.environ.get("INFERENCE_SERVER_URL", "http://0.0.0.0:9909")
if debug:
    # stripe_keys = {
    #     "secret_key": sellerinfo.STRIPE_TEST_SECRET,
    #     "publishable_key": sellerinfo.STRIPE_TEST_KEY,
    # }
    stripe_keys = {
        "secret_key": sellerinfo.STRIPE_LIVE_SECRET,
        "publishable_key": sellerinfo.STRIPE_LIVE_KEY,
    }
    GCLOUD_STATIC_BUCKET_URL = "/static"
else:
    stripe_keys = {
        "secret_key": sellerinfo.STRIPE_LIVE_SECRET,
        "publishable_key": sellerinfo.STRIPE_LIVE_KEY,
    }

stripe.api_key = stripe_keys["secret_key"]


@app.get("/")
async def index(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({
        "providers": [provider_to_dict(provider) for provider in PROVIDERS],
        "featured_models": [model_to_dict(model) for model in MODELS if model.auto_profile],
        "provider_count": len(PROVIDERS),
        "model_count": len(MODELS),
    })
    return templates.TemplateResponse(
        "templates/index.jinja2",
        base_vars,
    )


@app.get("/api/providers")
async def api_providers():
    return JSONResponse({
        "providers": [provider_to_dict(provider) for provider in PROVIDERS]
    })


@app.get("/api/models")
async def api_models(provider: Optional[str] = None, tag: Optional[str] = None):
    models = list(MODELS)
    if provider:
        models = [model for model in models if model.provider == provider]
    if tag:
        models = [model for model in models if tag in model.tags]
    return JSONResponse({"models": [model_to_dict(model) for model in models]})


def get_catalog_context(request: Request) -> Dict[str, Any]:
    base_vars = get_base_template_vars(request)
    base_vars.update({
        "providers": [provider_to_dict(item) for item in PROVIDERS],
        "models": [model_to_dict(item) for item in MODELS],
        "provider_count": len(PROVIDERS),
        "model_count": len(MODELS),
    })
    return base_vars


@app.get("/providers")
async def providers_directory(request: Request):
    base_vars = get_catalog_context(request)
    base_vars.update({
        "page_title": "AI Providers - One API for Leading Model Platforms",
        "page_description": "Browse AI providers and their models available through the Text Generator unified OpenAI-compatible router.",
    })
    return templates.TemplateResponse("templates/providers.jinja2", base_vars)


@app.get("/providers/{provider_slug}")
async def provider_detail(request: Request, provider_slug: str):
    provider = PROVIDERS_BY_SLUG.get(provider_slug)
    if provider is None:
        raise HTTPException(status_code=404, detail="Provider not found")
    base_vars = get_catalog_context(request)
    base_vars.update({
        "provider": provider_to_dict(provider),
        "provider_models": [model_to_dict(item) for item in provider_models(provider.slug)],
        "page_title": f"{provider.name} Models - Text Generator",
        "page_description": provider.description,
    })
    return templates.TemplateResponse("templates/provider-detail.jinja2", base_vars)


@app.get("/models")
async def models_directory(request: Request):
    base_vars = get_catalog_context(request)
    base_vars.update({
        "page_title": "AI Model Catalogue - Text Generator",
        "page_description": "Compare chat, coding, reasoning, vision, and auto-routed AI models behind one OpenAI-compatible API.",
    })
    return templates.TemplateResponse("templates/models.jinja2", base_vars)


@app.get("/models/{model_id:path}")
async def model_detail(request: Request, model_id: str):
    model = resolve_model(model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Model not found")
    provider = PROVIDERS_BY_SLUG[model.provider]
    base_vars = get_catalog_context(request)
    base_vars.update({
        "model": model_to_dict(model),
        "provider": provider_to_dict(provider),
        "fallback_models": [
            model_to_dict(item)
            for fallback_id in model.fallback_models
            if (item := resolve_model(fallback_id)) is not None
        ],
        "page_title": f"{model.name} - Text Generator Models",
        "page_description": model.description,
    })
    return templates.TemplateResponse("templates/model-detail.jinja2", base_vars)


@app.get("/tools")
async def tools(request: Request):
    base_vars = get_base_template_vars(request)
    tools_list = list(tool_fixtures.tools_fixtures.values())
    base_vars.update(
        {
            "tools": tools_list,
        }
    )
    return templates.TemplateResponse(
        "templates/tools.jinja2",
        base_vars,
    )


def get_prompt_directory_context(
    request: Request,
    *,
    prompts: Optional[List[Dict[str, Any]]] = None,
    page_title: str = "AI Prompt Database - Search Prompt Templates by Model and Use Case",
    page_description: str = (
        "Search a prompt database of image, text, and video prompts for business, design, "
        "marketing, productivity, and creative work."
    ),
    page_heading: str = "Search prompts by model, modality, or business use case.",
    page_lead: str = (
        "Browse a structured prompt library covering logos, marketing, productivity, video, "
        "photography, games, and creative production."
    ),
    facet_kind: Optional[str] = None,
    facet_slug: Optional[str] = None,
    current_category: Optional[Dict[str, Any]] = None,
    current_model: Optional[Dict[str, Any]] = None,
    current_prompt_type: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    base_vars = get_base_template_vars(request)
    prompt_items = prompts if prompts is not None else prompt_fixtures.get_featured_prompts(limit=18)
    base_vars.update(
        {
            "page_title": page_title,
            "page_description": page_description,
            "page_heading": page_heading,
            "page_lead": page_lead,
            "prompts": prompt_items,
            "prompt_categories": prompt_fixtures.get_categories(),
            "prompt_models": prompt_fixtures.get_models(),
            "popular_models": prompt_fixtures.get_popular_models(limit=8),
            "prompt_types": prompt_fixtures.get_prompt_types(),
            "featured_prompts": prompt_fixtures.get_featured_prompts(limit=8),
            "prompt_stats": prompt_fixtures.get_prompt_stats(),
            "prompt_sitemap_sections": prompt_fixtures.get_sitemap_sections(),
            "facet_kind": facet_kind,
            "facet_slug": facet_slug,
            "current_category": current_category,
            "current_model": current_model,
            "current_prompt_type": current_prompt_type,
        }
    )
    return base_vars


@app.get("/prompts")
async def prompts_directory(request: Request):
    base_vars = get_prompt_directory_context(
        request,
        prompts=prompt_fixtures.get_featured_prompts(limit=18),
    )
    return templates.TemplateResponse(
        "templates/prompts.jinja2",
        base_vars,
    )


@app.get("/prompts/sitemap")
async def prompts_sitemap(request: Request):
    base_vars = get_prompt_directory_context(
        request,
        prompts=prompt_fixtures.get_featured_prompts(limit=12),
        page_title="Prompt Sitemap - Browse AI Prompts by Category, Model, and Type",
        page_description="Browse the prompt sitemap for categories, models, prompt types, and featured prompts.",
        page_heading="Prompt sitemap",
        page_lead="Jump into prompt categories, models, and prompt types from one directory page.",
    )
    base_vars.update({"is_sitemap_view": True})
    return templates.TemplateResponse(
        "templates/prompts.jinja2",
        base_vars,
    )


@app.get("/prompts/category/{category_slug}")
async def prompts_by_category(request: Request, category_slug: str):
    category = prompt_fixtures.get_category_by_slug(category_slug)
    if not category:
        raise HTTPException(status_code=404, detail="Prompt category not found")

    base_vars = get_prompt_directory_context(
        request,
        prompts=prompt_fixtures.get_prompts(category_slug=category_slug),
        page_title=f"{category['name']} - AI Prompt Database",
        page_description=category["description"],
        page_heading=category["name"],
        page_lead=category["description"],
        facet_kind="category",
        facet_slug=category_slug,
        current_category=category,
    )
    return templates.TemplateResponse(
        "templates/prompts.jinja2",
        base_vars,
    )


@app.get("/prompts/model/{model_slug}")
async def prompts_by_model(request: Request, model_slug: str):
    model = prompt_fixtures.get_model_by_slug(model_slug)
    if not model:
        raise HTTPException(status_code=404, detail="Prompt model not found")

    base_vars = get_prompt_directory_context(
        request,
        prompts=prompt_fixtures.get_prompts(model_slug=model_slug),
        page_title=f"{model['name']} prompts - AI Prompt Database",
        page_description=model["description"],
        page_heading=f"{model['name']} prompts",
        page_lead=model["description"],
        facet_kind="model",
        facet_slug=model_slug,
        current_model=model,
    )
    return templates.TemplateResponse(
        "templates/prompts.jinja2",
        base_vars,
    )


@app.get("/prompts/type/{prompt_type_slug}")
async def prompts_by_type(request: Request, prompt_type_slug: str):
    prompt_type = prompt_fixtures.get_prompt_type_by_slug(prompt_type_slug)
    if not prompt_type:
        raise HTTPException(status_code=404, detail="Prompt type not found")

    base_vars = get_prompt_directory_context(
        request,
        prompts=prompt_fixtures.get_prompts(prompt_type_slug=prompt_type_slug),
        page_title=f"{prompt_type['name']} - AI Prompt Database",
        page_description=prompt_type["description"],
        page_heading=prompt_type["name"],
        page_lead=prompt_type["description"],
        facet_kind="type",
        facet_slug=prompt_type_slug,
        current_prompt_type=prompt_type,
    )
    return templates.TemplateResponse(
        "templates/prompts.jinja2",
        base_vars,
    )


@app.get("/api/prompts/search")
async def search_prompt_database(
    request: Request,
    q: str = "",
    limit: int = 18,
    category: Optional[str] = None,
    model: Optional[str] = None,
    prompt_type: Optional[str] = None,
):
    if limit < 1:
        limit = 1
    if limit > 40:
        limit = 40

    results = prompt_search.search_prompts(
        q,
        limit=limit,
        category_slug=category,
        model_slug=model,
        prompt_type_slug=prompt_type,
    )

    result_items = [
        {
            "slug": result["slug"],
            "title": result["title"],
            "summary": result["summary"],
            "url": result["url"],
            "model_name": result["model_name"],
            "model_url": result["model_url"],
            "category_name": result["category_name"],
            "category_url": result["category_url"],
            "modality_name": result["modality_name"],
            "modality_url": result["modality_url"],
            "modality": result["modality"],
            "is_free": result["is_free"],
            "featured": result["featured"],
            "popularity": result["popularity"],
            "tags": result["tags"],
            "score": result.get("score"),
            "model_icon": result["model_icon"],
            "category_icon": result["category_icon"],
        }
        for result in results
    ]

    return JSONResponse(
        {
            "query": q,
            "count": len(result_items),
            "results": result_items,
            "filters": {
                "category": category,
                "model": model,
                "prompt_type": prompt_type,
            },
        }
    )


@app.get("/prompts/{prompt_slug}")
async def prompt_detail_page(request: Request, prompt_slug: str):
    prompt = prompt_fixtures.get_prompt_by_slug(prompt_slug)
    if not prompt:
        raise HTTPException(status_code=404, detail="Prompt not found")

    base_vars = get_base_template_vars(request)
    base_vars.update(
        {
            "page_title": f"{prompt['title']} - AI Prompt Database",
            "page_description": prompt["summary"],
            "prompt": prompt,
            "related_prompts": prompt_fixtures.get_related_prompts(prompt_slug, limit=4),
            "prompt_categories": prompt_fixtures.get_categories(),
            "popular_models": prompt_fixtures.get_popular_models(limit=8),
            "prompt_types": prompt_fixtures.get_prompt_types(),
            "prompt_text_encoded": quote_plus(prompt["prompt"]),
        }
    )
    return templates.TemplateResponse(
        "templates/prompt-detail.jinja2",
        base_vars,
    )


@app.get("/ai-text-editor")
async def ai_text_editor(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update(
        {
            # No additional variables needed
        }
    )
    return templates.TemplateResponse(
        "templates/ai-text-editor.jinja2",
        base_vars,
    )


@app.get("/tools/{tool_name}")
async def tool_page(request: Request, tool_name: str, db: Session = Depends(get_db)):
    base_vars = get_base_template_vars(request)

    # Define a dictionary of available tools and their details
    tool_info = tool_fixtures.tools_fixtures.get(tool_name)
    if not tool_info:
        raise HTTPException(status_code=404, detail=f"Tool '{tool_name}' not found")
    tool_configured_url = tool_info.get("url", "")
    if isinstance(tool_configured_url, str) and tool_configured_url.startswith(("https://", "http://")):
        return RedirectResponse(url=tool_configured_url, status_code=302)

    # Check if this tool requires subscription access
    subscription_required = bool(tool_info.get("premium", False))
    subscription_status = None

    if subscription_required and USE_POSTGRES:
        try:
            from questions.subscription_utils import get_subscription_status

            user = get_current_user(request, db)
            subscription_status = get_subscription_status(user)

            # If user is not subscribed, show subscription required message
            if subscription_status["subscription_required"]:
                base_vars.update(
                    {
                        "tool_name": tool_info.get("name", tool_name.replace("-", " ").title()),
                        "tool_description": tool_info.get("description", ""),
                        "tool_keywords": tool_info.get("keywords", ""),
                        "tool_url": f"/tools/{tool_name}",
                        "tool_image": tool_info.get("image", ""),
                        "subscription_required": True,
                        "subscription_message": subscription_status["message"],
                        "tooltemplate": f"templates/tools/{tool_name}.jinja2",
                    }
                )
        except Exception as e:
            logger.error(f"Error checking subscription for tool {tool_name}: {e}")
            subscription_status = {
                "subscription_required": True,
                "message": "Please log in and subscribe to access premium features",
            }

    base_vars.update(
        {
            "tool_name": tool_info.get("name", tool_name.replace("-", " ").title()),
            "tool_description": tool_info.get("description", ""),
            "tool_keywords": tool_info.get("keywords", ""),
            "tool_url": f"/tools/{tool_name}",
            "tool_image": tool_info.get("image", ""),
            "tooltemplate": tool_info.get("template", f"templates/tools/{tool_name}.jinja2"),
            "tool_workflow_key": tool_info.get("workflow_key", tool_name),
            "subscription_required": subscription_required
            and subscription_status
            and subscription_status.get("subscription_required", False)
            if subscription_status
            else False,
            "subscription_message": subscription_status.get("message") if subscription_status else None,
        }
    )
    if tool_name == "domain-generator":
        base_vars.update(
            {
                "domain_default_prompt": DEFAULT_DOMAIN_SEARCH_PROMPT,
                "domain_default_ideas": "\n".join(DEFAULT_DOMAIN_IDEAS),
            }
        )

    return templates.TemplateResponse(
        "templates/tool.jinja2",
        base_vars,
    )


class DomainSearchToolRequest(BaseModel):
    description: str
    current_ideas: List[str] = Field(default_factory=list)
    exclude_domains: List[str] = Field(default_factory=list)
    inspiration: str = ""
    batch_size: int = 18


def require_domain_search_access(request: Request, db: Session):
    return require_paid_tool_access(
        request,
        db,
        login_message="Log in to explore domain names.",
        subscription_message="An active subscription is required for domain search.",
    )


def require_paid_tool_access(
    request: Request,
    db: Session,
    *,
    secret: Optional[str] = None,
    login_message: str = "Log in to use this tool.",
    subscription_message: str = "An active subscription is required for this tool.",
):
    if not USE_POSTGRES:
        raise HTTPException(status_code=503, detail="This tool is temporarily unavailable.")
    user = get_current_user(request, db)
    if not user and secret:
        from questions.db_models_postgres import User as PostgresUser

        user = PostgresUser.get_by_secret(db, secret)
    if not user:
        raise HTTPException(status_code=401, detail=login_message)

    from questions.subscription_utils import check_user_subscription

    if not check_user_subscription(user):
        raise HTTPException(status_code=403, detail=subscription_message)
    return user


@app.post("/api/tools/domain-generator/search")
async def domain_generator_search(
    request: Request,
    payload: DomainSearchToolRequest,
    db: Session = Depends(get_db),
):
    user = require_domain_search_access(request, db)
    description = payload.description.strip()
    if not description:
        raise HTTPException(status_code=400, detail="Describe the business or product you want to name.")
    if len(description) > 3000:
        raise HTTPException(status_code=400, detail="Keep the business brief under 3,000 characters.")
    if len(payload.exclude_domains) > 120:
        raise HTTPException(status_code=400, detail="Start a new search after 120 explored domains.")

    client_host = request.client.host if request.client else "anonymous"
    identity = str(getattr(user, "email", "") or getattr(user, "id", "") or client_host)
    try:
        result = await asyncio.to_thread(
            run_domain_search,
            description,
            payload.current_ideas,
            payload.exclude_domains,
            inspiration=payload.inspiration[:300],
            count=max(6, min(payload.batch_size, 24)),
            safety_identifier=safety_identifier_for(identity),
        )
    except DomainSearchError as exc:
        logger.warning("Domain search failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        logger.exception("Domain search failed unexpectedly: %s", exc)
        raise HTTPException(status_code=500, detail="Domain search failed while checking this wave.")
    return JSONResponse(result)


class TextToImageToolRequest(BaseModel):
    prompt: str
    size: str = "1024x1024"


NETWRCK_IMAGE_SIZES = {
    "512x512",
    "768x768",
    "1024x1024",
    "1024x768",
    "768x1024",
    "1344x768",
    "768x1344",
}


def normalize_netwrck_image_url(image_url: str) -> str:
    for scheme in ("https", "http"):
        prefix = f"{scheme}://netwrckstatic/"
        if image_url.startswith(prefix):
            return "https://netwrckstatic.netwrck.com/" + image_url[len(prefix):]
    return image_url


@app.post("/api/tools/text-to-image/generate")
async def text_to_image_tool_generate(
    request: Request,
    payload: TextToImageToolRequest,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Log in to generate images.")

    prompt = payload.prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Describe the image you want to create.")
    if len(prompt) > 2000:
        raise HTTPException(status_code=400, detail="Keep the prompt under 2,000 characters.")
    if payload.size not in NETWRCK_IMAGE_SIZES:
        raise HTTPException(status_code=400, detail="Unsupported image size.")

    width, height = (int(part) for part in payload.size.split("x", 1))
    upstream_url = os.getenv("NETWRCK_IMAGE_SERVER_URL", "https://images2.netwrck.com").rstrip("/")
    params = {
        "prompt": prompt,
        "width": width,
        "height": height,
        "save_path": f"textgenerator/{random_string(20)}.webp",
    }

    try:
        upstream = await asyncio.to_thread(
            requests.get,
            f"{upstream_url}/create_and_upload_image",
            params=params,
            timeout=240,
        )
    except requests.RequestException as exc:
        logger.error("Netwrck image request failed: %s", exc)
        raise HTTPException(status_code=502, detail="The image provider is temporarily unavailable.")

    if not upstream.ok:
        logger.warning("Netwrck image request returned status %s", upstream.status_code)
        raise HTTPException(status_code=502, detail="The image provider could not complete this request.")

    try:
        result = upstream.json()
    except ValueError:
        raise HTTPException(status_code=502, detail="The image provider returned an invalid response.")

    image_url = normalize_netwrck_image_url(str(result.get("path") or result.get("image_url") or ""))
    if not image_url.startswith(("https://", "http://")):
        raise HTTPException(status_code=502, detail="The image provider returned no image URL.")

    return {
        "image_url": image_url,
        "provider": "netwrck",
        "model": "fast-sdxl",
        "size": payload.size,
    }


class TextToSpeechToolRequest(BaseModel):
    model: str = "appnz-tts"
    input: Optional[str] = None
    text: Optional[str] = None
    voice: Optional[str] = "eve"
    language: Optional[str] = "en"
    speed: Optional[float] = 1.0
    response_format: Optional[str] = "mp3"


class AutoTopupRequest(BaseModel):
    enabled: bool = False
    threshold: int = 100
    amount: int = 500


def _consume_user_api_credits(user, quantity: int, db: Session) -> int:
    from questions.subscription_utils import check_user_subscription

    if check_user_subscription(user):
        return get_stripe_credit_balance_cents(user.stripe_id)
    if not user.stripe_id:
        raise HTTPException(status_code=402, detail="Buy API credits at https://text-generator.io/account")
    quantity = max(1, int(quantity))
    current = get_stripe_credit_balance_cents(user.stripe_id)
    if current < quantity:
        raise HTTPException(
            status_code=402,
            detail="Insufficient credits. Top up at https://text-generator.io/text-to-speech or /account",
        )
    new_balance = set_stripe_credit_balance_cents(user.stripe_id, current - quantity)
    try:
        user.free_credits = new_balance
        db.commit()
    except Exception:
        pass
    maybe_autotopup(user.stripe_id)
    return new_balance


@app.get("/api/credits/balance")
async def credits_balance(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Sign in required")
    balance_cents = get_stripe_credit_balance_cents(user.stripe_id) if user.stripe_id else max(0, int(user.free_credits or 0))
    return {
        "success": True,
        "balance": {
            "total": balance_cents,
            "paid": balance_cents,
            "free": 0,
            "plan": 0,
        },
        "credit_balance_cents": balance_cents,
        "autotopup": get_autotopup_settings(user.stripe_id),
        "unit_cents": CREDIT_PACK_UNIT_CENTS,
    }


@app.post("/api/credits/autotopup")
async def credits_autotopup(request: Request, payload: AutoTopupRequest, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Sign in required")
    if not user.stripe_id:
        raise HTTPException(status_code=400, detail="Buy credits once to create a billing profile")
    try:
        autotopup = set_autotopup_settings(
            user.stripe_id,
            enabled=bool(payload.enabled),
            threshold=int(payload.threshold),
            amount=int(payload.amount),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    balance_cents = get_stripe_credit_balance_cents(user.stripe_id)
    return {
        "success": True,
        "balance": {"total": balance_cents, "paid": balance_cents, "free": 0, "plan": 0},
        "autotopup": autotopup,
    }


@app.post("/api/tools/text-to-speech/generate")
async def text_to_speech_tool_generate(
    request: Request,
    payload: TextToSpeechToolRequest,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Log in to generate speech.")

    model = (payload.model or "appnz-tts").strip().lower()
    if model not in {"appnz-tts", "pocket-tts", "fish-speech"}:
        raise HTTPException(status_code=400, detail="Unsupported App.nz speech model.")

    text = (payload.input or payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Write something to speak first.")
    if len(text) > 5000:
        raise HTTPException(status_code=400, detail="Keep the script under 5,000 characters.")

    credits_needed = estimate_appnz_tts_credits(model, text)
    from questions.subscription_utils import check_user_subscription

    if not check_user_subscription(user):
        if not user.stripe_id:
            raise HTTPException(status_code=402, detail="Buy API credits at https://text-generator.io/account")
        current = get_stripe_credit_balance_cents(user.stripe_id)
        if current < credits_needed:
            raise HTTPException(
                status_code=402,
                detail="Insufficient credits. Top up to continue speech generation.",
            )

    api_key = appnz_api_key()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = {
        "model": model,
        "input": text,
        "voice": payload.voice or "eve",
        "language": payload.language or "en",
        "speed": payload.speed or 1.0,
        "response_format": payload.response_format or "mp3",
    }
    try:
        upstream = await asyncio.to_thread(
            requests.post,
            appnz_tts_upstream_url(),
            headers=headers,
            json=body,
            timeout=180,
        )
    except requests.RequestException as exc:
        logger.error("App.nz TTS request failed: %s", exc)
        raise HTTPException(status_code=502, detail="The speech provider is temporarily unavailable.")

    if upstream.status_code == 401:
        raise HTTPException(status_code=503, detail="App.nz speech is not configured on this server.")
    if not upstream.ok:
        detail = "The speech provider could not complete this request."
        try:
            err = upstream.json()
            detail = err.get("detail") or err.get("error") or detail
        except Exception:
            pass
        raise HTTPException(status_code=502, detail=detail)

    balance_after = _consume_user_api_credits(user, credits_needed, db)
    media_type = upstream.headers.get("content-type") or "audio/mpeg"
    return Response(
        content=upstream.content,
        media_type=media_type,
        headers={
            "X-Credits-Charged": str(credits_needed),
            "X-Credit-Balance": str(balance_after),
        },
    )


class OpenPathsImageRequest(BaseModel):
    prompt: str
    model: str = "zimage"
    size: str = "1024x1024"


class OpenPathsVideoRequest(BaseModel):
    prompt: str
    model: str = "wan-3.0-text-to-video"
    seconds: int = 5
    aspect_ratio: str = "16:9"
    image_url: str = ""


class OpenPathsChatMessage(BaseModel):
    role: str
    content: str


class OpenPathsChatRequest(BaseModel):
    tool: str = ""
    model: str = ""
    messages: List[OpenPathsChatMessage] = Field(default_factory=list)
    max_tokens: int = 1500


def _openpaths_charge(user, cents: int, db: Session, *, free_for_subscribers: bool = False) -> int:
    """Charge credit cents for an OpenPaths tool run; returns the balance after."""
    from questions.subscription_utils import check_user_subscription

    if free_for_subscribers and check_user_subscription(user):
        return get_stripe_credit_balance_cents(user.stripe_id) if user.stripe_id else 0
    if not user.stripe_id:
        raise HTTPException(status_code=402, detail="Buy API credits at https://text-generator.io/account")
    current = get_stripe_credit_balance_cents(user.stripe_id)
    if current < cents:
        raise HTTPException(status_code=402, detail=f"Insufficient credits: this run costs {cents}. Top up at /account.")
    new_balance = set_stripe_credit_balance_cents(user.stripe_id, current - cents)
    try:
        user.free_credits = new_balance
        db.commit()
    except Exception:
        pass
    maybe_autotopup(user.stripe_id)
    return new_balance


def _openpaths_refund(user, cents: int, db: Session) -> None:
    if cents <= 0 or not user.stripe_id:
        return
    try:
        set_stripe_credit_balance_cents(user.stripe_id, get_stripe_credit_balance_cents(user.stripe_id) + cents)
    except Exception as exc:
        logger.error("OpenPaths tool refund failed for user %s (%s credits): %s", user.id, cents, exc)


def _openpaths_user(request: Request, db: Session, action: str):
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail=f"Log in to {action}.")
    return user


def _openpaths_call(fn, *args):
    try:
        return fn(*args)
    except openpaths_tools.OpenPathsError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


@app.get("/api/tools/openpaths/models")
async def openpaths_tool_models():
    return openpaths_tools.catalog()


@app.post("/api/tools/openpaths/image")
async def openpaths_image_tool(request: Request, payload: OpenPathsImageRequest, db: Session = Depends(get_db)):
    user = _openpaths_user(request, db, "generate images")
    model = openpaths_tools.image_model(payload.model)
    prompt = payload.prompt.strip()
    if not model:
        raise HTTPException(status_code=400, detail="Unsupported image model.")
    if not prompt or len(prompt) > 2000:
        raise HTTPException(status_code=400, detail="Write a prompt of up to 2,000 characters.")
    if payload.size not in openpaths_tools.IMAGE_SIZES:
        raise HTTPException(status_code=400, detail="Unsupported image size.")
    cents = openpaths_tools.image_credits(model)
    _openpaths_charge(user, cents, db)
    try:
        url = await asyncio.to_thread(_openpaths_call, openpaths_tools.generate_image, model, prompt, payload.size)
    except HTTPException:
        _openpaths_refund(user, cents, db)
        raise
    return {"image_url": url, "model": model.id, "size": payload.size, "credits_charged": cents}


@app.post("/api/tools/openpaths/video")
async def openpaths_video_tool(request: Request, payload: OpenPathsVideoRequest, db: Session = Depends(get_db)):
    user = _openpaths_user(request, db, "generate videos")
    model = openpaths_tools.video_model(payload.model)
    prompt = payload.prompt.strip()
    if not model:
        raise HTTPException(status_code=400, detail="Unsupported video model.")
    if not prompt or len(prompt) > 2000:
        raise HTTPException(status_code=400, detail="Write a prompt of up to 2,000 characters.")
    if not 2 <= payload.seconds <= openpaths_tools.MAX_VIDEO_SECONDS:
        raise HTTPException(status_code=400, detail=f"Choose 2-{openpaths_tools.MAX_VIDEO_SECONDS} seconds.")
    if payload.aspect_ratio not in openpaths_tools.VIDEO_ASPECTS:
        raise HTTPException(status_code=400, detail="Unsupported aspect ratio.")
    image_url = payload.image_url.strip()
    if model.mode == "image" and not image_url.startswith("https://"):
        raise HTTPException(status_code=400, detail="This model needs a public https image URL to animate.")
    cents = openpaths_tools.video_credits(model, payload.seconds)
    balance = _openpaths_charge(user, cents, db)
    try:
        job_id = await asyncio.to_thread(
            _openpaths_call, openpaths_tools.start_video, model, prompt, payload.seconds, payload.aspect_ratio, image_url
        )
    except HTTPException:
        _openpaths_refund(user, cents, db)
        raise
    openpaths_tools.VIDEO_LEDGER.add(job_id, user.id, cents)
    return {"job_id": job_id, "credits_charged": cents, "credit_balance_cents": balance}


@app.get("/api/tools/openpaths/video/{job_id}")
async def openpaths_video_status(request: Request, job_id: str, db: Session = Depends(get_db)):
    user = _openpaths_user(request, db, "check video jobs")
    entry = openpaths_tools.VIDEO_LEDGER.get(job_id)
    if not entry or entry["user"] != user.id:
        raise HTTPException(status_code=404, detail="Video job not found.")
    result = await asyncio.to_thread(_openpaths_call, openpaths_tools.video_job, job_id)
    if result["status"] == "failed" and not entry["refunded"]:
        entry["refunded"] = True
        _openpaths_refund(user, entry["credits"], db)
        result["refunded_credits"] = entry["credits"]
    return result


@app.post("/api/tools/openpaths/chat")
async def openpaths_chat_tool(request: Request, payload: OpenPathsChatRequest, db: Session = Depends(get_db)):
    user = _openpaths_user(request, db, "use this tool")
    preset = openpaths_tools.LLM_TOOLS.get(payload.tool)
    if not preset:
        raise HTTPException(status_code=400, detail="Unknown tool.")
    model = openpaths_tools.chat_model(payload.model or preset["default_model"])
    if not model:
        raise HTTPException(status_code=400, detail="Unsupported model.")
    messages = [{"role": m.role, "content": m.content} for m in payload.messages[-12:] if m.role in ("user", "assistant")]
    chars = sum(len(m["content"]) for m in messages)
    if not messages or messages[-1]["role"] != "user" or not messages[-1]["content"].strip():
        raise HTTPException(status_code=400, detail="Write something first.")
    if chars > 40000:
        raise HTTPException(status_code=400, detail="Keep the input under 40,000 characters.")
    max_tokens = max(100, min(int(payload.max_tokens), 4000))
    free = model.id != "claude-opus-5"
    from questions.subscription_utils import check_user_subscription

    billed = not (free and check_user_subscription(user))
    reserve = openpaths_tools.chat_reserve_credits(model, chars, max_tokens)
    _openpaths_charge(user, reserve, db, free_for_subscribers=free)
    try:
        text, usage = await asyncio.to_thread(
            _openpaths_call, openpaths_tools.chat, model, preset["system"], messages, max_tokens
        )
    except HTTPException:
        if billed:
            _openpaths_refund(user, reserve, db)
        raise
    actual = openpaths_tools.chat_actual_credits(model, usage)
    charged = reserve if billed else 0
    if billed and actual < reserve:
        _openpaths_refund(user, reserve - actual, db)
        charged = actual
    return {"text": text, "model": model.id, "credits_charged": charged}


class DeepResearchMessage(BaseModel):
    role: str
    content: str


class DeepResearchRunRequest(BaseModel):
    messages: List[DeepResearchMessage]
    max_sources: int = 6


@app.post("/api/tools/deep-researcher/run")
async def deep_researcher_run(
    request: Request, payload: DeepResearchRunRequest, db: Session = Depends(get_db)
):
    if not USE_POSTGRES:
        raise HTTPException(status_code=503, detail="Deep Researcher requires PostgreSQL-backed authentication.")

    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Log in to use Deep Researcher.")

    from questions.subscription_utils import check_user_subscription

    if not check_user_subscription(user):
        raise HTTPException(status_code=403, detail="An active subscription is required for Deep Researcher.")

    messages = [message.model_dump() for message in payload.messages if message.content.strip()]
    if not messages:
        raise HTTPException(status_code=400, detail="Provide at least one message.")

    try:
        result = await asyncio.to_thread(
            run_deep_research,
            messages,
            max(2, min(payload.max_sources, 8)),
        )
    except DeepResearchError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.exception("Deep Researcher failed: %s", exc)
        raise HTTPException(status_code=500, detail="Deep Researcher failed while preparing the report.")

    return JSONResponse(result)


class KeywordExplorerRequest(BaseModel):
    topic: str


@app.post("/api/tools/keyword-explorer/run")
async def keyword_explorer_run(request: Request, payload: KeywordExplorerRequest):
    topic = payload.topic.strip()
    if not topic:
        raise HTTPException(status_code=400, detail="Provide a topic.")
    if len(topic) > 200:
        raise HTTPException(status_code=400, detail="Topic too long (max 200 characters).")

    try:
        result = await asyncio.to_thread(run_keyword_explorer, topic)
    except Exception as exc:
        logger.exception("Keyword Explorer failed: %s", exc)
        raise HTTPException(status_code=500, detail="Keyword Explorer encountered an error.")

    return JSONResponse(result)


@app.post("/api/tools/marketing-workflow")
async def run_marketing_workflow(payload: MarketingWorkflowRequest):
    workflow_instructions = {
        "competitor-teardown": (
            "You are a conversion strategist. Produce: positioning summary, competitor strengths/weaknesses, "
            "messaging gaps, and a prioritized 7-day action plan."
        ),
        "seo-content-gap-finder": (
            "You are an SEO strategist. Produce: topic clusters, content gaps vs competitors, "
            "a prioritized publishing roadmap, and suggested briefs."
        ),
        "deep-researcher": (
            "You are a senior research analyst. Produce: key findings, assumptions, risks, "
            "counterarguments, and next-step experiments."
        ),
        "keyword-glossary-explorer": (
            "You are a search growth strategist. Produce: keyword clusters, search intent buckets, "
            "glossary page ideas, and internal link opportunities."
        ),
    }

    workflow_key = payload.workflow.strip().lower()
    if workflow_key not in workflow_instructions:
        raise HTTPException(status_code=400, detail="Unsupported workflow.")

    user_prompt = (
        f"Workflow: {workflow_key}\n\n"
        f"Target URL: {payload.target_url or 'N/A'}\n"
        f"Competitors: {', '.join(payload.competitor_urls) if payload.competitor_urls else 'N/A'}\n\n"
        f"Context:\n{payload.business_context or 'N/A'}\n\n"
        "Return markdown with clear headings and bullet points."
    )

    analyses = []
    for model in OPENPATHS_ROUTER_MODELS:
        model_output = call_openpaths_chat(
            model=model,
            messages=[
                {"role": "system", "content": workflow_instructions[workflow_key]},
                {"role": "user", "content": user_prompt},
            ],
        )
        analyses.append({"model": model, "content": model_output})

    combined_markdown = "\n\n".join(
        [f"## {analysis['model']}\n\n{analysis['content']}" for analysis in analyses]
    )
    return JSONResponse(
        {
            "workflow": workflow_key,
            "analyses": analyses,
            "combined_markdown": combined_markdown,
        }
    )


@app.get("/subscribe")
async def subscribe(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/subscribe.jinja2",
        base_vars,
    )


YOUR_DOMAIN = "https://text-generator.io"
MONTHLY_SUBSCRIPTION_PRICE_ID = "price_0RXdbtDtz2XsjQROW0xgtU8H"
ANNUAL_SUBSCRIPTION_PRICE_ID = "price_0RXdd4Dtz2XsjQRO5hYsdfjx"
SELF_HOSTED_PRICE_ID = "price_0MuAuxDtz2XsjQROz3Hp5Tcx"
SELF_HOSTED_NZD_PRICE_ID = "price_0MuBEoDtz2XsjQROiRewGRFi"
MONTHLY_NZD_PRICE_ID = "price_0LCAb8Dtz2XsjQROnv1GhCL4"
CREDIT_PACK_PRICE_ID = "price_0THs1HDtz2XsjQROy725vbpS"
CREDIT_PACK_UNIT_CENTS = CREDITS_UNIT_CENTS
STRIPE_CREDIT_BALANCE_METADATA_KEY = CREDITS_BALANCE_METADATA_KEY


@app.post("/create-checkout-session")
async def create_checkout_session(
    request: Request, type: str = Form(default=""), quantity: int = Form(default=1), db: Session = Depends(get_db)
):
    quantity = quantity if quantity else 1

    # Get user from cookie-based authentication
    if USE_POSTGRES:
        try:
            user = get_current_user(request, db)
            if not user:
                raise HTTPException(status_code=401, detail="Authentication required")

            stripe_id = user.stripe_id
            if not stripe_id:
                # Handle case where user or stripe_id is not found
                logger.error(f"Stripe ID not found for user: {user.email}")
                return JSONResponse(
                    {"error": "User payment info not found. Please ensure you are logged in."}, status_code=400
                )
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error in create_checkout_session: {e}")
            raise HTTPException(status_code=500, detail="Authentication failed")
    else:
        # Fallback for non-PostgreSQL setup
        raise HTTPException(status_code=501, detail="Checkout not available without PostgreSQL")

    # Define line_item with type hint (basic structure)
    # For metered subscriptions, quantity should not be specified
    success_url = YOUR_DOMAIN + "/playground?sub=1&plan=monthly"
    checkout_mode = "subscription"
    metadata = None

    if type == "annual":
        line_item: Dict[str, Any] = {
            "price": ANNUAL_SUBSCRIPTION_PRICE_ID,
            "quantity": 1,
        }
        success_url = YOUR_DOMAIN + "/playground?sub=1&plan=annual"
    elif type == "self-hosted":
        line_item: Dict[str, Any] = {
            "price": SELF_HOSTED_PRICE_ID,
            "quantity": quantity,  # Only self-hosted subscriptions use quantity
        }
        success_url = YOUR_DOMAIN + "/account?sub=1&plan=self-hosted"
    elif type == "credits":
        line_item = {
            "price": CREDIT_PACK_PRICE_ID,
            "quantity": quantity,
        }
        success_url = YOUR_DOMAIN + "/account?credits=success"
        checkout_mode = "payment"
        metadata = {
            "purchase_type": "credits",
            "credit_unit_cents": str(CREDIT_PACK_UNIT_CENTS),
            "quantity": str(quantity),
        }
    else:
        # Default monthly - metered subscription, no quantity
        line_item: Dict[str, Any] = {
            "price": MONTHLY_SUBSCRIPTION_PRICE_ID,
            "quantity": 1,
        }

    checkout_session_url: Optional[str] = None
    try:
        # Type hint removed for line_items list to satisfy linter
        checkout_items = [line_item]
        checkout_session = stripe.checkout.Session.create(
            customer=stripe_id,  # stripe_id is confirmed not None here
            line_items=checkout_items,  # type: ignore
            mode=checkout_mode,
            metadata=metadata,
            success_url=success_url,
            cancel_url=YOUR_DOMAIN + "/subscribe",
        )
        checkout_session_url = checkout_session.url  # type: ignore
    except Exception as e:
        if "combine currencies" in str(e):
            # Fallback for NZD plans
            line_item_nzd: Dict[str, Any] = {"price": MONTHLY_NZD_PRICE_ID, "quantity": 1}
            if type == "self-hosted":
                line_item_nzd["price"] = SELF_HOSTED_NZD_PRICE_ID
                line_item_nzd["quantity"] = quantity  # Only self-hosted uses quantity
                success_url = YOUR_DOMAIN + "/account?sub=1&plan=self-hosted"

            try:
                # Type hint removed for line_items list to satisfy linter
                checkout_items_nzd = [line_item_nzd]
                checkout_session_nzd = stripe.checkout.Session.create(
                    customer=stripe_id,  # Still checked
                    line_items=checkout_items_nzd,  # type: ignore
                    mode=checkout_mode,
                    metadata=metadata,
                    success_url=success_url,
                    cancel_url=YOUR_DOMAIN + "/subscribe",
                )
                checkout_session_url = checkout_session_nzd.url  # type: ignore
            except Exception as ex:
                logger.error(f"Error creating fallback checkout session: {ex}")
                return Response(str(ex), status_code=500)
        else:
            logger.error(f"Error creating checkout session: {e}")
            return Response(str(e), status_code=500)

    if checkout_session_url:
        return RedirectResponse(checkout_session_url, status_code=303)
    else:
        # Handle case where URL wasn't obtained (e.g., error handled internally but no URL)
        logger.error("Checkout session created but URL is missing")
        return JSONResponse({"error": "Failed to create checkout session URL."}, status_code=500)


@app.post("/create-checkout-session-embedded")
async def create_checkout_session_embedded(
    request: Request, checkoutRequest: CreateCheckoutRequest, db: Session = Depends(get_db)
):
    subscription_type = checkoutRequest.subscription_type or checkoutRequest.type
    referral = checkoutRequest.referral
    quantity = max(1, int(checkoutRequest.quantity or 1))

    # Get user from cookie-based authentication
    if USE_POSTGRES:
        try:
            user = get_current_user(request, db)
            if not user:
                raise HTTPException(status_code=401, detail="Authentication required")

            stripe_id = user.stripe_id
            if not stripe_id:
                # Create Stripe customer for user who doesn't have one
                try:
                    customer = stripe.Customer.create(
                        email=user.email,
                        idempotency_key=user.email,
                    )
                    # Re-query user in current session to avoid detached instance error
                    from questions.db_models_postgres import User
                    db_user = db.query(User).filter(User.id == user.id).first()
                    if db_user:
                        db_user.stripe_id = customer.id
                        db.commit()
                        db.refresh(db_user)
                    stripe_id = customer.id
                    logger.info(f"Created Stripe customer {stripe_id} for user {user.email}")
                except Exception as e:
                    logger.error(f"Failed to create Stripe customer for user {user.email}: {e}")
                    return JSONResponse({"error": "Failed to set up payment info"}, status_code=500)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error in create_checkout_session_embedded: {e}")
            raise HTTPException(status_code=500, detail="Authentication failed")
    else:
        # Fallback for non-PostgreSQL setup
        raise HTTPException(status_code=501, detail="Checkout not available without PostgreSQL")

    metadata = {
        key: value[:80]
        for key, value in {
            "plan": subscription_type or "monthly",
            "surface": checkoutRequest.surface or "",
            "th_cid": checkoutRequest.th_client_id or "",
            "th_sid": checkoutRequest.th_session_id or "",
            "referral": referral or "",
        }.items()
        if value
    }

    checkout_mode = "subscription"
    return_path = normalize_return_path(checkoutRequest.return_url, "/playground")
    success_url = YOUR_DOMAIN + return_path + ("&" if "?" in return_path else "?") + "session_id={CHECKOUT_SESSION_ID}"
    line_item = {
        "price": MONTHLY_SUBSCRIPTION_PRICE_ID,
        "quantity": 1,
    }
    payment_intent_data = None
    if subscription_type and subscription_type == "annual":
        line_item["price"] = ANNUAL_SUBSCRIPTION_PRICE_ID
    elif subscription_type and subscription_type == "credits":
        checkout_mode = "payment"
        credits_return = normalize_return_path(checkoutRequest.return_url, "/account")
        if credits_return == "/account":
            success_url = YOUR_DOMAIN + "/account?credits=success&session_id={CHECKOUT_SESSION_ID}"
        else:
            success_url = (
                YOUR_DOMAIN
                + credits_return
                + ("&" if "?" in credits_return else "?")
                + "credits=success&session_id={CHECKOUT_SESSION_ID}"
            )
        line_item = {
            "price": CREDIT_PACK_PRICE_ID,
            "quantity": quantity,
        }
        metadata = {
            **(metadata or {}),
            "purchase_type": "credits",
            "credit_unit_cents": str(CREDIT_PACK_UNIT_CENTS),
            "quantity": str(quantity),
        }
        payment_intent_data = {"setup_future_usage": "off_session"}

    # Create checkout session with embedded UI mode
    try:
        create_kwargs = {
            "customer": stripe_id,
            "line_items": [line_item],
            "customer_update": {"address": "auto"},
            "metadata": metadata,
            "ui_mode": "embedded",
            "mode": checkout_mode,
            "return_url": success_url,
            "automatic_tax": {"enabled": True},
        }
        if payment_intent_data:
            create_kwargs["payment_intent_data"] = payment_intent_data
        checkout_session = stripe.checkout.Session.create(**create_kwargs)
    except Exception as e:
        logger.error(f"Error creating checkout session: {e}")
        # Fallback without customer linking
        try:
            fallback_kwargs = {
                "line_items": [line_item],
                "metadata": metadata,
                "ui_mode": "embedded",
                "mode": checkout_mode,
                "return_url": success_url,
                "automatic_tax": {"enabled": True},
            }
            if payment_intent_data:
                fallback_kwargs["payment_intent_data"] = payment_intent_data
            checkout_session = stripe.checkout.Session.create(**fallback_kwargs)
        except Exception as fallback_e:
            logger.error(f"Fallback checkout session creation failed: {fallback_e}")
            return JSONResponse({"error": "Failed to create checkout session"}, status_code=500)

    return JSONResponse({"clientSecret": checkout_session.client_secret})


def _claim_stripe_credit_event(
    db: Session,
    event_id: str,
    checkout_session_id: str,
    stripe_id: str,
    credits_cents: int,
) -> bool:
    """Claim a Stripe credit event exactly once across workers/restarts."""
    from questions.db_models_postgres import StripeCreditEvent

    if not USE_POSTGRES:
        raise RuntimeError("Stripe credit webhooks require PostgreSQL idempotency storage")

    try:
        existing = db.query(StripeCreditEvent).filter(StripeCreditEvent.event_id == event_id).first()
        if existing:
            return False
        db.add(
            StripeCreditEvent(
                event_id=event_id,
                checkout_session_id=checkout_session_id,
                stripe_id=stripe_id,
                credits_cents=credits_cents,
            )
        )
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False
    except Exception:
        db.rollback()
        raise


def _release_stripe_credit_event(db: Session, event_id: str) -> None:
    """Allow Stripe to retry if the remote credit mutation failed."""
    from questions.db_models_postgres import StripeCreditEvent

    try:
        db.query(StripeCreditEvent).filter(StripeCreditEvent.event_id == event_id).delete(
            synchronize_session=False
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Failed to release Stripe credit event claim %s", event_id)


@app.post("/webhook")
async def webhook_received(request: Request, db: Session = Depends(get_db)):
    webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    if not webhook_secret:
        logger.critical("Stripe webhook rejected because STRIPE_WEBHOOK_SECRET is not configured")
        raise HTTPException(status_code=503, detail="Stripe webhook is not configured")

    payload = await request.body()
    signature = request.headers.get("stripe-signature")

    try:
        event = stripe.Webhook.construct_event(payload=payload, sig_header=signature, secret=webhook_secret)
    except Exception as exc:
        logger.error("Invalid Stripe webhook payload: %s", exc)
        raise HTTPException(status_code=400, detail="Invalid webhook payload")

    event_id = str(event.get("id") or "")
    event_type = event.get("type")
    data_object = event.get("data", {}).get("object", {})

    if event_type == "checkout.session.completed":
        metadata = data_object.get("metadata", {}) or {}
        if metadata.get("purchase_type") == "credits":
            if not event_id:
                raise HTTPException(status_code=400, detail="Stripe event ID is required")
            if data_object.get("payment_status") != "paid" or data_object.get("status") != "complete":
                logger.warning("Ignoring unpaid/incomplete credit checkout event %s", event_id)
                return JSONResponse({"status": "ignored"})

            stripe_id = str(data_object.get("customer") or "")
            session_id = str(data_object.get("id") or "")
            try:
                quantity = int(metadata.get("quantity", "0"))
                unit_cents = int(metadata.get("credit_unit_cents", "0"))
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Invalid credit purchase metadata")
            if not stripe_id or not session_id or quantity <= 0 or unit_cents != CREDIT_PACK_UNIT_CENTS:
                raise HTTPException(status_code=400, detail="Invalid credit checkout event")

            if USE_POSTGRES:
                from questions.db_models_postgres import User as UserPG

                db_user = db.query(UserPG).filter(UserPG.stripe_id == stripe_id).first()
                if not db_user:
                    logger.warning("Ignoring credit checkout for unmapped Stripe customer %s", stripe_id)
                    return JSONResponse({"status": "ignored"})

            credits_delta_cents = quantity * CREDIT_PACK_UNIT_CENTS
            if not _claim_stripe_credit_event(db, event_id, session_id, stripe_id, credits_delta_cents):
                return JSONResponse({"status": "duplicate"})

            try:
                new_balance = increment_stripe_credit_balance_cents(stripe_id, credits_delta_cents)
            except Exception:
                _release_stripe_credit_event(db, event_id)
                raise HTTPException(status_code=502, detail="Failed to apply Stripe credit purchase")

            store_payment_method_id(stripe_id, payment_method_from_checkout_session(data_object))

            if USE_POSTGRES and stripe_id:
                try:
                    db_user = db.query(UserPG).filter(UserPG.stripe_id == stripe_id).first()
                    if db_user:
                        db_user.free_credits = new_balance
                        db.commit()
                except Exception as exc:
                    logger.warning("Failed to sync purchased credits into local cache for %s: %s", stripe_id, exc)

    elif event_type in ("customer.subscription.updated", "customer.subscription.deleted", "invoice.payment_failed"):
        try:
            from questions.cancel_flow import handle_subscription_event

            handle_subscription_event(db, event_type, data_object)
        except Exception:
            db.rollback()
            logger.exception("Failed to record cancellation from Stripe event %s", event_id)
            raise HTTPException(status_code=500, detail="Failed to record cancellation")

    if event_type == "checkout.session.completed" and data_object.get("status") == "complete":
        _track_checkout_purchase(db, data_object)

    return JSONResponse({"status": "success"})


def _track_checkout_purchase(db: Session, session: Dict[str, Any]) -> None:
    try:
        metadata = session.get("metadata", {}) or {}
        stripe_id = str(session.get("customer") or "")
        user_id = None
        if USE_POSTGRES and stripe_id:
            from questions.db_models_postgres import User as UserPG

            db_user = db.query(UserPG).filter(UserPG.stripe_id == stripe_id).first()
            if db_user:
                user_id = str(db_user.id)
        session_id = str(session.get("id") or "")
        plan = metadata.get("plan") or metadata.get("purchase_type") or session.get("mode") or "unknown"
        th_analytics.send_event_background(
            "purchase",
            event_id=session_id,
            client_id=metadata.get("th_cid") or user_id or stripe_id or session_id,
            user_id=user_id,
            session_id=metadata.get("th_sid") or None,
            props={
                "plan": plan,
                "revenue": round((session.get("amount_total") or 0) / 100, 2),
                "currency": str(session.get("currency") or "usd").upper(),
                "transaction_id": session_id,
                "surface": metadata.get("surface") or "",
            },
        )
    except Exception as exc:
        logger.warning("Failed to track purchase for checkout %s: %s", session.get("id"), exc)


@app.get("/questions-game")
async def questions_game(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates-game/questions-game.jinja2",
        base_vars,
    )


@app.get("/signup")
async def signup(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/signup.jinja2",
        base_vars,
    )


@app.get("/where-is-ai-game")
async def where_is_ai_game(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/where-is-ai-game.jinja2",
        base_vars,
    )


@app.get("/success")
async def success(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/success.jinja2",
        base_vars,
    )


@app.get("/login")
async def login(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "static/templates/login.jinja2",
        base_vars,
    )


@app.get("/forgot-password")
async def forgot_password_page(request: Request):
    base_vars = get_base_template_vars(request)
    return templates.TemplateResponse("static/templates/forgot-password.jinja2", base_vars)


@app.post("/api/forgot-password")
async def api_forgot_password(request: Request, email: str = Form(...), db: Session = Depends(get_db)):
    """Send a password reset email. Always returns success to avoid user enumeration."""
    try:
        from questions.email_utils import send_password_reset_email
        token = create_password_reset_token(email, db)
        if not token:
            logger.warning(f"Password reset requested for unknown email: {email}")
        else:
            base_url = str(request.base_url).rstrip("/")
            reset_link = f"{base_url}/reset-password?token={token}"
            send_password_reset_email(email, reset_link)
            logger.info(f"Password reset email sent to {email}")
    except Exception as e:
        logger.exception(f"Password reset email error for {email}: {e}")
    return JSONResponse({"message": "If that email exists, a reset link has been sent."})


@app.get("/reset-password")
async def reset_password_page(request: Request, token: str = ""):
    base_vars = get_base_template_vars(request)
    base_vars["token"] = token
    return templates.TemplateResponse("static/templates/reset-password.jinja2", base_vars)


@app.post("/api/reset-password")
async def api_reset_password(
    request: Request,
    token: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    """Consume a reset token and set a new password."""
    if not token or not password or len(password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")
    success = validate_and_consume_reset_token(token, password, db)
    if not success:
        raise HTTPException(status_code=400, detail="Invalid or expired reset link.")
    return JSONResponse({"message": "Password updated successfully."})


@app.get("/test-modals")
async def test_modals(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/test_modals.jinja2",
        base_vars,
    )


@app.get("/logout")
async def logout(request: Request):
    # clear session?
    return RedirectResponse("/", status_code=303)


@app.post("/api/create-user")
async def create_user_legacy(create_user_request: CreateUserRequest):
    email = create_user_request.email
    # emailVerified = create_user_request.emailVerified
    uid = create_user_request.uid
    # user = current_user
    # if not user:

    user = User()
    existing_user = User.byId(uid)
    if existing_user:
        user = existing_user
    # get or create
    user.id = uid
    user.email = email
    # user.token = token # Attribute doesn't exist on User model
    # user.photoURL = photoURL # Attribute doesn't exist on User model
    # user.emailVerified = emailVerified
    if not existing_user:  # never change secret
        user.secret = random_string(32)

    User.save(user)
    set_session_for_user(user)

    # get or create user in stripe
    if not user.stripe_id:
        customer = stripe.Customer.create(  # type: ignore
            email=email,
            idempotency_key=uid,
        )
        user.stripe_id = customer.id
        User.save(user)
        set_session_for_user(user)

    # send_signup_email(email, referral_url_key)
    # subscription_item_id = get_subscription_item_id_for_user_email(user.email)
    # user.is_subscribed = subscription_item_id is not None
    return JSONResponse(json.loads(json.dumps(user.to_dict(), cls=GameOnUtils.MyEncoder)))


def set_session_for_user_legacy(user):
    if user is not None:
        # Use the auth module's session management
        from questions.auth import set_session_for_user

        set_session_for_user(user)


def normalize_return_path(return_url: Optional[str], default: str = "/playground") -> str:
    if not return_url:
        return default

    normalized = return_url.strip()
    if not normalized.startswith("/") or normalized.startswith("//"):
        return default

    return normalized


@app.get("/portal")
async def portal_redirect(request: Request, db: Session = Depends(get_db)):
    """redirect to the stripe customer portal"""
    if USE_POSTGRES:
        try:
            user = get_current_user(request, db)
            if not user:
                raise HTTPException(status_code=401, detail="Authentication required")

            if not user.stripe_id:
                raise HTTPException(status_code=400, detail="No Stripe customer ID found")

            session = stripe.billing_portal.Session.create(
                customer=user.stripe_id,
                return_url="https://text-generator.io/playground",
            )
            return RedirectResponse(session.url, status_code=303)  # type: ignore
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error creating portal session: {e}")
            raise HTTPException(status_code=500, detail="Failed to create portal session")
    else:
        # Fallback for non-PostgreSQL setup
        raise HTTPException(status_code=501, detail="Portal not available without PostgreSQL")


@app.post("/api/get-user")
async def get_user(request: Request, db: Session = Depends(get_db)):
    """Get user data using cookie-based authentication"""
    if USE_POSTGRES:
        try:
            user = get_current_user(request, db)
            if not user:
                raise HTTPException(status_code=401, detail="Not authenticated")

            # Check subscription status
            subscription_item_id = get_subscription_item_id_for_user_email(user.email)
            user.is_subscribed = subscription_item_id is not None
            num_self_hosted_instances = get_self_hosted_subscription_count_for_user(user.stripe_id)
            user.num_self_hosted_instances = int(num_self_hosted_instances) or 0

            if not user.is_subscribed:
                # recreate stripe customer if required - remediates users being created in test mode
                customer = None
                if user.stripe_id:
                    try:
                        customer = stripe.Customer.retrieve(user.stripe_id)
                    except Exception:
                        customer = None
                if not customer or not getattr(customer, 'id', None):
                    customer = stripe.Customer.create(  # type: ignore
                        email=user.email,
                        idempotency_key=user.email,
                    )
                    user.stripe_id = customer.id
                    db.commit()
                    db.refresh(user)
                    set_session_for_user(user)

            user_to_dict = user.to_dict()
            credit_balance_cents = get_stripe_credit_balance_cents(user.stripe_id)
            user_to_dict["credit_balance_cents"] = credit_balance_cents
            user_to_dict["free_credits"] = credit_balance_cents
            return JSONResponse(user_to_dict)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error getting user data: {e}")
            raise HTTPException(status_code=500, detail="Failed to get user data")
    else:
        # Fallback for non-PostgreSQL setup
        raise HTTPException(status_code=501, detail="User data not available without PostgreSQL")


# Removed get_stripe_usage function - no longer needed since we don't do metering


@app.post("/api/get-user/stripe-usage")
async def get_user_stripe_usage(request: Request, db: Session = Depends(get_db)):
    """Get user data using cookie-based authentication (no usage tracking since we don't do metering)"""
    if USE_POSTGRES:
        try:
            user = get_current_user(request, db)
            if not user:
                raise HTTPException(status_code=401, detail="Not authenticated")

            # Check subscription status
            subscription_item_id = get_subscription_item_id_for_user_email(user.email)
            user.is_subscribed = subscription_item_id is not None

            if not user.is_subscribed:
                # recreate stripe customer if required - remediates users being created in test mode
                customer = None
                if user.stripe_id:
                    try:
                        customer = stripe.Customer.retrieve(user.stripe_id)
                    except Exception:
                        customer = None
                if not customer or not getattr(customer, 'id', None):
                    customer = stripe.Customer.create(  # type: ignore
                        email=user.email,
                        idempotency_key=user.email,
                    )
                    user.stripe_id = customer.id
                    db.commit()
                    db.refresh(user)
                    set_session_for_user(user)

            user.num_self_hosted_instances = get_self_hosted_subscription_count_for_user(user.stripe_id)

            user_to_dict = user.to_dict()
            credit_balance_cents = get_stripe_credit_balance_cents(user.stripe_id)
            user_to_dict["credit_balance_cents"] = credit_balance_cents
            user_to_dict["free_credits"] = credit_balance_cents
            # No usage tracking anymore - we don't do metering
            return JSONResponse(user_to_dict)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error getting user data: {e}")
            raise HTTPException(status_code=500, detail="Failed to get user data")
    else:
        # Fallback for non-PostgreSQL setup
        raise HTTPException(status_code=501, detail="User data not available without PostgreSQL")


# New PostgreSQL-based authentication endpoints
# Simple in-memory storage for testing (replace with real database in production)
test_users = {}
active_sessions = {}


@app.post("/api/login")
async def api_login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    """Login endpoint with fallback to in-memory storage"""
    logger.info(f"Login attempt for {email}, USE_POSTGRES={USE_POSTGRES}")

    if USE_POSTGRES:
        logger.info("Using PostgreSQL login")
        try:
            try:
                user = login_or_create_user(email, password, db)
            except SQLAlchemyError as e:
                if not is_missing_database_table_error(e) or not ensure_postgres_schema("login retry"):
                    raise
                db.rollback()
                user = login_or_create_user(email, password, db)
            set_session_for_user(user)

            # Ensure user has a valid Stripe customer
            valid_stripe_id = validate_stripe_customer(user.stripe_id, email) if user.stripe_id else None
            if not valid_stripe_id:
                logger.info(f"Creating/updating Stripe customer for user {email}")
                stripe_id = get_or_create_stripe_customer(email, user.id)
                if stripe_id:
                    user.stripe_id = stripe_id
                    db.commit()
                    db.refresh(user)
                else:
                    logger.error(f"Failed to create Stripe customer for user {email}")
            elif valid_stripe_id != user.stripe_id:
                # Update stored customer ID if we found a different valid one
                logger.info(f"Updating Stripe customer ID for user {email} from {user.stripe_id} to {valid_stripe_id}")
                user.stripe_id = valid_stripe_id
                db.commit()
                db.refresh(user)

            # Check subscription status
            subscription_item_id = get_subscription_item_id_for_user_email(user.email)
            user.is_subscribed = subscription_item_id is not None

            # Set session_secret cookie
            response = JSONResponse(user.to_dict())
            set_session_cookie(response, user.secret)
            return response
        except HTTPException:
            raise
        except SQLAlchemyError as e:
            logger.error(f"PostgreSQL login database error: {e}")
            raise HTTPException(status_code=503, detail="Login temporarily unavailable. Please try again.")
        except Exception as e:
            logger.error(f"PostgreSQL login error: {e}")
            raise HTTPException(status_code=401, detail="Invalid email or password")
    else:
        # Fallback to simple in-memory authentication
        logger.info("Using in-memory login")
        if email in test_users and test_users[email]["password"] == password:
            session_secret = random_string(32)
            user_data = {
                "id": test_users[email]["id"],
                "email": email,
                "secret": session_secret,
                "is_subscribed": False,
            }
            active_sessions[session_secret] = user_data
            logger.info(f"Login successful: {user_data}")

            # Set session_secret cookie
            response = JSONResponse(user_data)
            set_session_cookie(response, session_secret)
            return response
        else:
            raise HTTPException(status_code=401, detail="Invalid email or password")


def complete_postgres_signup(email: str, password: str, db: Session, is_ajax: bool):
    # Use login_or_create_user to auto-login existing users
    user = login_or_create_user(email, password, db)
    set_session_for_user(user)

    # Create/update Stripe customer
    stripe_id = get_or_create_stripe_customer(email, user.id)
    if stripe_id:
        user.stripe_id = stripe_id
        db.commit()
        db.refresh(user)
    else:
        logger.error(f"Failed to create Stripe customer for user {email}")

    # For form submissions, redirect to playground
    if not is_ajax:
        response = RedirectResponse(url="/playground", status_code=303)
        set_session_cookie(response, user.secret)
        return response

    # For AJAX requests, return JSON
    response = JSONResponse(user.to_dict())
    set_session_cookie(response, user.secret)
    return response


@app.post("/api/signup")
async def api_signup(
    request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)
):
    """Signup endpoint - creates new user or logs in existing user."""
    logger.info(f"Signup attempt for {email}, USE_POSTGRES={USE_POSTGRES}")

    # Check if this is an AJAX request or form submission
    accept_header = request.headers.get("accept", "")
    is_ajax = "application/json" in accept_header or request.headers.get("x-requested-with") == "XMLHttpRequest"

    if USE_POSTGRES:
        logger.info("Using PostgreSQL signup")
        try:
            return complete_postgres_signup(email, password, db, is_ajax)
        except HTTPException as e:
            # For form submissions with errors, redirect back to signup with error
            if not is_ajax:
                error_msg = e.detail if hasattr(e, 'detail') else "Signup failed"
                response = RedirectResponse(url=f"/signup?error={error_msg}", status_code=303)
                return response
            raise
        except SQLAlchemyError as e:
            if is_missing_database_table_error(e) and ensure_postgres_schema("signup retry"):
                db.rollback()
                try:
                    return complete_postgres_signup(email, password, db, is_ajax)
                except Exception as retry_error:
                    logger.exception(f"PostgreSQL signup retry failed after schema creation: {retry_error}")
            logger.error(f"PostgreSQL signup error: {e}")
            if not is_ajax:
                response = RedirectResponse(url="/signup?error=Signup+failed", status_code=303)
                return response
            raise HTTPException(status_code=500, detail="Signup failed")
        except Exception as e:
            logger.error(f"PostgreSQL signup error: {e}")
            if not is_ajax:
                response = RedirectResponse(url="/signup?error=Signup+failed", status_code=303)
                return response
            raise HTTPException(status_code=500, detail="Signup failed")
    else:
        # Fallback to simple in-memory user creation
        logger.info("Using in-memory signup")
        try:
            if email in test_users:
                raise HTTPException(status_code=409, detail="An account with this email already exists")

            user_id = f"user_{len(test_users) + 1}"
            session_secret = random_string(32)

            test_users[email] = {
                "id": user_id,
                "email": email,
                "password": password,  # In production, this should be hashed!
            }

            user_data = {"id": user_id, "email": email, "secret": session_secret, "is_subscribed": False}

            # Store session for login - skip for now in fallback mode
            # session_dict[session_secret] = user_data

            logger.info(f"User created successfully: {email} (ID: {user_id})")

            # Set session_secret cookie
            response = JSONResponse(user_data)
            set_session_cookie(response, session_secret)
            return response
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"In-memory signup error: {e}")
            raise HTTPException(status_code=500, detail="Signup failed")


@app.post("/api/logout")
async def api_logout(request: Request):
    """Logout endpoint"""
    response = JSONResponse({"message": "Logged out successfully"})
    response.delete_cookie("session_secret", path="/")
    return response


@app.post("/api/delete-account")
async def api_delete_account(request: Request, db: Session = Depends(get_db)):
    """Delete user account - removes user from database and cancels Stripe subscriptions"""
    if not USE_POSTGRES:
        raise HTTPException(status_code=501, detail="Account deletion not available without PostgreSQL")

    try:
        user = get_current_user(request, db)
        if not user:
            raise HTTPException(status_code=401, detail="Not authenticated")

        user_email = user.email
        user_stripe_id = user.stripe_id

        # Cancel any active Stripe subscriptions
        if user_stripe_id:
            try:
                subscriptions = stripe.Subscription.list(customer=user_stripe_id, status="active")
                for sub in subscriptions.data:
                    stripe.Subscription.cancel(sub.id)
                    logger.info(f"Cancelled subscription {sub.id} for user {user_email}")
            except Exception as e:
                logger.warning(f"Error cancelling subscriptions for user {user_email}: {e}")

        # Delete user from database
        db.delete(user)
        db.commit()
        logger.info(f"Deleted user account: {user_email}")

        # Clear session cookie
        response = JSONResponse({"message": "Account deleted successfully"})
        response.delete_cookie("session_secret", path="/")
        return response

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting account: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete account")


@app.get("/api/email/unsubscribe")
async def email_unsubscribe(token: str, db: Session = Depends(get_db)):
    """One-click email unsubscribe via token in drip emails."""
    if not USE_POSTGRES:
        raise HTTPException(status_code=501, detail="Not available")
    user = db.query(User).filter(User.email_unsubscribe_token == token).first()
    if not user:
        raise HTTPException(status_code=404, detail="Invalid unsubscribe token")
    user.email_unsubscribed = True
    db.commit()
    return HTMLResponse(
        "<html><body style='font-family:sans-serif;text-align:center;padding:60px;'>"
        "<h2>You've been unsubscribed</h2>"
        "<p>You won't receive any more marketing emails from Text Generator.</p>"
        "<p><a href='https://text-generator.io'>Back to Text Generator</a></p>"
        "</body></html>"
    )


@app.post("/api/email/unsubscribe")
async def email_unsubscribe_post(request: Request, db: Session = Depends(get_db)):
    """RFC 8058 one-click unsubscribe (POST from email clients like Gmail)."""
    if not USE_POSTGRES:
        raise HTTPException(status_code=501, detail="Not available")
    form = await request.form()
    token = request.query_params.get("token", form.get("token", ""))
    user = db.query(User).filter(User.email_unsubscribe_token == token).first()
    if not user:
        raise HTTPException(status_code=404, detail="Invalid unsubscribe token")
    user.email_unsubscribed = True
    db.commit()
    return JSONResponse({"status": "unsubscribed"})


@app.get("/api/email/resubscribe")
async def email_resubscribe(token: str, db: Session = Depends(get_db)):
    """Re-subscribe to marketing emails."""
    if not USE_POSTGRES:
        raise HTTPException(status_code=501, detail="Not available")
    user = db.query(User).filter(User.email_unsubscribe_token == token).first()
    if not user:
        raise HTTPException(status_code=404, detail="Invalid token")
    user.email_unsubscribed = False
    db.commit()
    return HTMLResponse(
        "<html><body style='font-family:sans-serif;text-align:center;padding:60px;'>"
        "<h2>You're re-subscribed!</h2>"
        "<p>Welcome back. You'll receive product updates from Text Generator.</p>"
        "<p><a href='https://text-generator.io'>Back to Text Generator</a></p>"
        "</body></html>"
    )


@app.post("/api/upload-image")
async def upload_image(request: Request, file: UploadFile = File(...)):
    """Upload image with WebP conversion and upload to S3"""
    try:
        # Check if user is authenticated
        if USE_POSTGRES:
            from questions.auth import get_current_user

            current_user = get_current_user(request, next(get_db()))
            if not current_user:
                raise HTTPException(status_code=401, detail="Authentication required")

        # Validate file type
        if not file.content_type or not file.content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="File must be an image")

        # Read image data
        image_data = await file.read()

        # Convert to WebP with quality 85
        image = Image.open(io.BytesIO(image_data))

        # Convert to RGB if necessary (for WebP compatibility)
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGB")

        # Create WebP image
        webp_buffer = io.BytesIO()
        image.save(webp_buffer, format="WEBP", quality=85, optimize=True)
        webp_data = webp_buffer.getvalue()

        # Generate filename
        import uuid

        filename = f"uploaded_{uuid.uuid4().hex}.webp"

        # Upload to S3 (assuming AWS credentials are configured)
        s3_client = boto3.client("s3")
        bucket_name = "textgeneratorstatic.netwrck.com"

        try:
            s3_client.put_object(
                Bucket=bucket_name, Key=filename, Body=webp_data, ContentType="image/webp", ACL="public-read"
            )

            # Return the URL
            image_url = f"https://{bucket_name}/{filename}"
            return JSONResponse({"success": True, "url": image_url, "filename": filename})

        except Exception as e:
            logger.error(f"Error uploading to S3: {e}")
            raise HTTPException(status_code=500, detail="Failed to upload image")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error processing image upload: {e}")
        raise HTTPException(status_code=500, detail="Failed to process image")


@app.get("/api/current-user")
async def api_current_user(request: Request, db: Session = Depends(get_db)):
    """Get current user information"""
    if USE_POSTGRES:
        try:
            user = get_current_user(request, db)
            if not user:
                raise HTTPException(status_code=401, detail="Not authenticated")

            # Return basic user info immediately, skip Stripe validation to prevent blocking
            # Stripe validation can be done asynchronously in the background if needed
            user_dict = user.to_dict()

            # Only check subscription status if user has a Stripe ID
            if user.stripe_id:
                try:
                    # Add timeout to prevent blocking
                    subscription_item_id = await asyncio.wait_for(
                        get_subscription_item_id_for_user_email_async(user.email), timeout=3.0
                    )
                    user_dict["is_subscribed"] = subscription_item_id is not None or user.is_subscribed
                except asyncio.TimeoutError:
                    logger.warning(f"Subscription check timed out for user {user.email}")
                    user_dict["is_subscribed"] = user.is_subscribed
                except Exception as e:
                    logger.error(f"Error checking subscription for user {user.email}: {e}")
                    user_dict["is_subscribed"] = user.is_subscribed
            else:
                user_dict["is_subscribed"] = user.is_subscribed

            if user.stripe_id:
                credit_balance_cents = await asyncio.to_thread(get_stripe_credit_balance_cents, user.stripe_id)
            else:
                credit_balance_cents = max(0, int(user.free_credits or 0))
            user_dict["credit_balance_cents"] = credit_balance_cents
            user_dict["free_credits"] = credit_balance_cents

            # Set default values for optional fields
            user_dict["num_self_hosted_instances"] = 0

            return JSONResponse(user_dict)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error in current-user endpoint: {e}")
            raise HTTPException(status_code=401, detail="Not authenticated")
    else:
        # Fallback to simple session checking
        session_secret = request.cookies.get("session_secret")
        if session_secret and session_secret in active_sessions:
            return JSONResponse(active_sessions[session_secret])
        else:
            raise HTTPException(status_code=401, detail="Not authenticated")


@app.get("/api/subscription-status")
async def api_subscription_status(request: Request, db: Session = Depends(get_db)):
    """Get current user subscription status"""
    if USE_POSTGRES:
        try:
            user = get_current_user(request, db)
            if not user:
                return JSONResponse({"is_subscribed": False, "authenticated": False})

            # Check subscription status
            subscription_item_id = await get_subscription_item_id_for_user_email_async(user.email)
            is_subscribed = subscription_item_id is not None

            return JSONResponse({"is_subscribed": is_subscribed, "authenticated": True, "user_email": user.email})
        except Exception as e:
            logger.error(f"Error checking subscription status: {str(e)}")
            return JSONResponse({"is_subscribed": False, "authenticated": False, "error": str(e)})
    else:
        # For non-PostgreSQL setup, return default
        return JSONResponse({"is_subscribed": False, "authenticated": False})


@app.get("/api/validation-token")
async def get_validation_token(request: Request, db: Session = Depends(get_db)):
    """Get validation token for enhanced subscription verification."""
    if not USE_POSTGRES:
        return JSONResponse({"error": "PostgreSQL required for validation tokens"}, status_code=500)

    try:
        from questions.subscription_utils import generate_subscription_validation_token

        user = get_current_user(request, db)
        if not user:
            return JSONResponse({"error": "Authentication required"}, status_code=401)

        # Check if user has active subscription (using cache for performance)
        from questions.subscription_utils import get_subscription_item_id_cached

        subscription_item_id = get_subscription_item_id_cached(user.email)
        if not subscription_item_id:
            return JSONResponse({"error": "Active subscription required"}, status_code=403)

        # Generate validation token
        validation_token = generate_subscription_validation_token(user.email, subscription_item_id)

        return JSONResponse(
            {
                "validation_token": validation_token,
                "user_email": user.email,
                "subscription_item_id": subscription_item_id,
            }
        )

    except Exception as e:
        logger.error(f"Error generating validation token: {e}")
        return JSONResponse({"error": "Failed to generate validation token"}, status_code=500)


@app.get("/privacy")
async def privacy(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/privacy.jinja2",
        base_vars,
    )


@app.get("/account")
async def account(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/account.jinja2",
        base_vars,
    )


@app.get("/terms")
async def terms(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/terms.jinja2",
        base_vars,
    )


@app.get("/contact")
async def contact(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/contact.jinja2",
        base_vars,
    )


@app.get("/about")
async def about(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/about.jinja2",
        base_vars,
    )


@app.get("/self-hosting")
async def selfhosting(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/selfhosting.jinja2",
        base_vars,
    )


@app.get("/how-it-works")
async def howitworks(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/howitworks.jinja2",
        base_vars,
    )


@app.get("/playground")
async def playground(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/playground.jinja2",
        base_vars,
    )


@app.get("/sitemap")
async def sitemap(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/sitemap.jinja2",
        base_vars,
    )


@app.get("/docs")
async def docs(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/docs.jinja2",
        base_vars,
    )


@app.get("/voice-chat")
async def voice_chat(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/voice-chat.jinja2",
        base_vars,
    )


@app.get("/text-to-speech")
async def text_to_speech(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/text-to-speech.jinja2",
        base_vars,
    )


@app.get("/speech-to-text")
async def speech_to_text(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/speech-to-text.jinja2",
        base_vars,
    )


@app.get("/use-cases/{usecase}")
async def use_case_route(request: Request, usecase: str):
    use_case_data = normalize_surrogate_text(deepcopy(fixtures.use_cases.get(usecase)))

    if not use_case_data:
        raise HTTPException(status_code=404, detail=f"Use case '{usecase}' not found")

    url_key = urlencode(use_case_data["generate_params"], quote_via=quote_plus)
    input_text = use_case_data["generate_params"]["text"]

    results = use_case_data["results"]
    for result in results:
        if "generated_text" in result and isinstance(result["generated_text"], str):
            if result["generated_text"].startswith(input_text):
                result["generated_text"] = result["generated_text"][len(input_text) :]

    base_vars = get_base_template_vars(request)
    base_vars.update(
        {
            "description": use_case_data["description"],
            "title": use_case_data["title"],
            "results": results,
            "text": input_text,
            "use_case": use_case_data,
            "url_key": url_key,
        }
    )
    return templates.TemplateResponse(
        "templates/use-case.jinja2",
        base_vars,
    )


@app.get("/use-cases")
async def use_cases(request: Request):
    use_cases = deepcopy(fixtures.use_cases).items()

    base_vars = get_base_template_vars(request)
    base_vars.update(
        {
            "use_cases": use_cases,
        }
    )
    return templates.TemplateResponse(
        "templates/use-cases.jinja2",
        base_vars,
    )


@app.get("/blog/{name}")
async def blog_name(request: Request, name: str):
    blog_data = deepcopy(blog_fixtures.blogs.get(name))

    if not blog_data:
        raise HTTPException(status_code=404, detail=f"Blog post '{name}' not found")

    base_vars = get_base_template_vars(request)
    base_vars.update(
        {
            "blog": blog_data,
            "description": blog_data["description"],
            "title": blog_data["title"],
            "keywords": blog_data["keywords"],
            "blogtemplate": "/templates/shared/" + name + ".jinja2",
        }
    )
    return templates.TemplateResponse(
        "templates/blog.jinja2",
        base_vars,
    )


@app.get("/blog")
async def blog(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update(
        {
            "blogs": blog_fixtures.blogs.items(),
        }
    )
    return templates.TemplateResponse(
        "templates/blogs.jinja2",
        base_vars,
    )


@app.get("/docs/{name}")
async def doc_name(request: Request, name: str):
    doc_data = deepcopy(doc_fixtures.docs.get(name))

    if not doc_data:
        raise HTTPException(status_code=404, detail=f"Documentation page '{name}' not found")

    base_vars = get_base_template_vars(request)
    base_vars.update(
        {
            "doc": doc_data,
            "description": doc_data["description"],
            "title": doc_data["title"],
            "keywords": doc_data["keywords"],
            "blogtemplate": "/templates/shared/" + name + ".jinja2",
        }
    )
    return templates.TemplateResponse(
        "templates/doc.jinja2",
        base_vars,
    )


@app.get("/bulk-text-generator")
async def bulk_text_generator(request: Request):
    base_vars = get_base_template_vars(request)
    base_vars.update({})
    return templates.TemplateResponse(
        "templates/bulk.jinja2",
        base_vars,
    )


from questions.share_results import get_share as _get_share
from questions.share_results import router as share_router

app.include_router(seo_router)
app.include_router(share_router)

from questions.cancel_flow import router as cancel_flow_router

app.include_router(cancel_flow_router)

from questions.winback import router as winback_router

app.include_router(winback_router)

from questions.free_tool_landings import LANDINGS as free_tool_landings
from questions.free_tools import router as free_tools_router

app.include_router(free_tools_router)
templates.env.globals["free_tool_landings"] = free_tool_landings


@app.get("/s/{share_id}")
async def shared_result_page(request: Request, share_id: str):
    share = _get_share(share_id)
    if not share:
        raise HTTPException(status_code=404, detail="Shared result not found")
    base_vars = get_base_template_vars(request)
    base_vars.update({"share": share})
    return templates.TemplateResponse("templates/share.jinja2", base_vars)


@app.get("/robots.txt", include_in_schema=False)
async def robots_txt():
    return Response(
        "User-agent: *\nAllow: /\nDisallow: /account\nDisallow: /api/\n\nSitemap: https://text-generator.io/sitemap.xml\n# LLMs: https://text-generator.io/llms.txt\n",
        media_type="text/plain",
    )


@app.get("/sitemap.xml")
async def sitemap_xml(request: Request):
    return Response(
        build_sitemap_xml(),
        media_type="application/xml",
        headers={"Cache-Control": "public, max-age=3600, s-maxage=86400, stale-while-revalidate=86400"},
    )


# Filter out openapi route definition more safely
app.router.routes = [
    route
    for route in app.routes
    if not (isinstance(route, Route) and hasattr(route, "name") and route.name == "openapi")
]


@app.get("/openapi.json")
async def openapi(request: Request):
    return JSONResponse(load_openapi_spec(), headers={"Cache-Control": "public, max-age=3600, s-maxage=86400"})


@app.get("/file{file_path:path}")
async def file(file_path: str, request: Request):
    # redirect to "api." and gradio_tts
    current_url: URL = request.url
    hostname = current_url.hostname
    # Check hostname safely
    if hostname and ("localhost" in hostname or "127." in hostname):
        return RedirectResponse(url="http://localhost:8000/gradio_tts/file" + str(file_path))
    return RedirectResponse(url="https://api.text-generator.io/gradio_tts/file" + str(file_path))


def validate_generate_params(generate_params):
    validate_result = ""
    # Check for empty or whitespace-only text
    if not generate_params.text or generate_params.text.strip() == "":
        validate_result = "Please enter some text"
    # Check for very short text that might cause issues with Claude
    elif len(generate_params.text.strip()) < 2:
        validate_result = "Text is too short. Please provide at least a few characters."
    return validate_result


def strip_images_from_text(text: str) -> str:
    """Strip markdown images from text to save context tokens"""
    import re

    # Remove markdown images ![alt text](url)
    text = re.sub(r"!\[.*?\]\(.*?\)", "", text)
    # Remove HTML img tags
    text = re.sub(r"<img[^>]*>", "", text)
    # Clean up extra whitespace
    text = re.sub(r"\n\s*\n", "\n\n", text)
    text = text.strip()
    return text


@app.get("/tools/text-generator-docs")
async def text_generator_docs_redirect(request: Request):
    # Redirect to the standalone route for backward compatibility
    return RedirectResponse(url="/ai-text-editor", status_code=302)


# --- Moved Claude Generation Routes ---


INFERENCE_GENERATE_URL = os.getenv("INFERENCE_GENERATE_URL", "http://127.0.0.1:8791/api/v1/generate")


def _model_payload(model: BaseModel) -> Dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_none=True)
    return model.dict(exclude_none=True)


def _safe_json(response):
    try:
        return response.json()
    except ValueError:
        return None


def _site_textgen_subscriber(credential: str):
    """'sub'/'paid' for a paying text-generator.io account, False for a known free account, None if unknown."""
    if not USE_POSTGRES:
        raise RuntimeError("postgres unavailable")
    from questions.db_models_postgres import SessionLocal
    from questions.db_models_postgres import User as UserPG
    from questions.subscription_utils import check_user_subscription

    db = SessionLocal()
    try:
        user = UserPG.get_by_secret(db, credential)
    finally:
        db.close()
    if not user:
        return None
    if check_user_subscription(user):
        return "sub"
    if get_stripe_credit_balance_cents(user.stripe_id) >= 1:
        return "paid"
    return False


def _site_paid_check(credential: str):
    # Same verifier (and cache) the omniserve-native gate uses: service keys, text-generator.io
    # subscribers/credit holders, plus netwrck/cutedsl subscribers when their DSNs are configured.
    from questions.inference_server.subscriber_verify import verify_credential

    status = verify_credential(credential, _site_textgen_subscriber).get("status")
    if status == 200:
        return "paid"
    if status == 402:
        return False
    if status == 401:
        return None
    return "error"


@app.post("/api/v1/generate")
async def generate_text_proxy(
    generate_params: GenerateParams,
    request: Request,
    secret: Union[str, None] = Header(default=None),
):
    # This proxy calls omniserve-native over loopback without relay headers, so the gateway
    # treats it as internal and skips its own auth gate: the site has to gate it here.
    decision = await asyncio.to_thread(textgen_auth.gate, request, "site:/api/v1/generate", _site_paid_check)
    textgen_auth.clamp_max_length(generate_params, decision)
    headers = {}
    if secret:
        headers["secret"] = secret

    def call_inference():
        return requests.post(
            INFERENCE_GENERATE_URL,
            json=_model_payload(generate_params),
            headers=headers,
            timeout=(5, 1800),
        )

    try:
        upstream_response = await asyncio.to_thread(call_inference)
    except requests.RequestException as exc:
        logger.error(f"Error proxying generate request to inference server: {exc}")
        return JSONResponse(
            {"detail": "Text generation is temporarily unavailable. Please try again."},
            status_code=503,
        )

    paywall = omniserve_paywall.from_upstream(
        upstream_response.status_code,
        _safe_json(upstream_response),
        upstream_response.headers,
    )
    if paywall:
        return omniserve_paywall.paywall_response(paywall)

    content_type = upstream_response.headers.get("content-type", "application/json")
    return Response(
        content=upstream_response.content,
        status_code=upstream_response.status_code,
        media_type=content_type.split(";", 1)[0],
    )


@app.post("/api/v1/generate-long")
async def generate_long_text(
    generate_params: GenerateParams,
    request: Request = None,
    secret: Union[str, None] = Header(default=None),
):
    """
    Generate longer text through the provider router (defaults to DeepSeek V4 Flash).
    This is optimized for longer, more creative text generation
    """
    validation_result = validate_generate_params(generate_params)
    if validation_result:
        raise HTTPException(status_code=400, detail=validation_result)

    # Authorize the request with enhanced subscription validation
    if request:
        if not request_authorized_with_subscription_validation(request, secret):
            raise HTTPException(
                status_code=401,
                detail="Please subscribe at https://text-generator.io/subscribe first. Active subscription with valid backend validation required.",
            )

    try:
        # Strip images to save context tokens
        prompt = strip_images_from_text(generate_params.text)

        # Set up system message to control generation parameters
        system_message = """
You are a creative text generation assistant. Generate text that continues from the given prompt.

Important instructions:
- Continue the text naturally from where the prompt ends
- Do not repeat the prompt in your response
- Do not add any explanations, notes, or metadata
- Do not use phrases like "Here's a continuation" or "Continuing from the prompt"
- Just generate the continuation text directly
        """

        try:
            generated = await query_text_async(
                prompt,
                system_message=system_message,
                model=DEFAULT_TEXT_MODEL,
                stop_sequences=generate_params.stop_sequences,
            )
        except ToolAIError as exc:
            raise HTTPException(status_code=503, detail=str(exc))

        # Format the response to match the standard API format
        result = [
            {
                "generated_text": prompt + generated.text,
                "finished_reason": "length",
                "model": generated.model,
            }
        ]

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generating long text: {e}")
        raise HTTPException(status_code=500, detail=f"Error generating text: {str(e)}")


@app.post("/api/v1/generate-large", include_in_schema=False)
async def generate_large_text(
    generate_params: GenerateParams,
    request: Request = None,
    secret: Union[str, None] = Header(default=None),
):
    """
    Generate large amounts of text through the provider router.
    Accepts a model parameter naming any catalogue model; defaults to DeepSeek V4 Flash.
    """
    validation_result = validate_generate_params(generate_params)
    if validation_result:
        raise HTTPException(status_code=400, detail=validation_result)

    # Authorize the request with enhanced subscription validation
    if request:
        if not request_authorized_with_subscription_validation(request, secret):
            raise HTTPException(
                status_code=401,
                detail="Please subscribe at https://text-generator.io/subscribe first. Active subscription with valid backend validation required.",
            )

    try:
        # Strip images to save context tokens
        prompt = strip_images_from_text(generate_params.text)

        # Validate that prompt has content after stripping
        if not prompt or len(prompt.strip()) < 2:
            raise HTTPException(
                status_code=400, detail="Text is too short or empty after processing. Please provide more content."
            )

        # Use model from request or default
        model_name = generate_params.model or DEFAULT_TEXT_MODEL

        # Use system message from request if provided, otherwise use default
        if generate_params.system_message:
            system_message = generate_params.system_message
        else:
            system_message = """
You are a creative text generation assistant. Generate text that continues from the given prompt.

Important instructions:
- Continue the text naturally from where the prompt ends
- Do not repeat the prompt in your response
- Do not add any explanations, notes, or metadata
- Do not use phrases like "Here's a continuation" or "Continuing from the prompt"
- Just generate the continuation text directly
        """

        try:
            generated = await query_text_async(
                prompt,
                system_message=system_message,
                model=model_name,
                stop_sequences=generate_params.stop_sequences,
            )
        except ToolAIError as exc:
            raise HTTPException(status_code=503, detail=str(exc))

        # Format the response to match the standard API format
        result = [{"generated_text": prompt + generated.text, "finished_reason": "length", "model": generated.model}]

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error generating large text: {e}")
        raise HTTPException(status_code=500, detail=f"Error generating text: {str(e)}")


class OptimizePromptParams(BaseModel):
    prompt: str = Field(min_length=1, max_length=12000)
    evolve_prompt: str = Field(min_length=1, max_length=4000)
    judge_prompt: str = Field(min_length=1, max_length=4000)
    iterations: int = Field(default=2, ge=1, le=4)


async def evaluate_prompt(prompt: str, judge_prompt: str) -> Dict[str, Any]:
    system_message = (
        "Judge prompt quality clearly and consistently. Score from 0 to 100 and give concise, actionable feedback."
    )
    schema = {
        "type": "object",
        "properties": {
            "score": {"type": "number"},
            "feedback": {"type": "string"},
        },
        "required": ["score", "feedback"],
    }
    query = f"{judge_prompt}\nPrompt:\n{prompt}"
    result = await query_tool_json_async(
        query,
        schema,
        system_message=system_message,
        model=DEFAULT_TOOL_MODEL,
        max_tokens=800,
        temperature=0.2,
    )
    return result.data


async def evolve_prompt(prompt: str, evolve_prompt: str) -> str:
    system_message = "Improve the prompt without changing its intent. Return the complete revised prompt."
    schema = {
        "type": "object",
        "properties": {"prompt": {"type": "string"}},
        "required": ["prompt"],
    }
    query = f"{evolve_prompt}\nCurrent Prompt:\n{prompt}"
    result = await query_tool_json_async(
        query,
        schema,
        system_message=system_message,
        model=DEFAULT_TOOL_MODEL,
        max_tokens=2400,
        temperature=0.5,
    )
    return str(result.data.get("prompt") or prompt).strip()


async def optimize_prompt(params: OptimizePromptParams) -> Dict[str, Any]:
    current_prompt = params.prompt
    evaluations: List[Dict[str, Any]] = []
    current_eval = await evaluate_prompt(current_prompt, params.judge_prompt)
    evaluations.append(
        {
            "prompt": current_prompt,
            "feedback": current_eval.get("feedback", ""),
            "score": current_eval.get("score", 0),
        }
    )
    for _ in range(params.iterations):
        candidate = await evolve_prompt(current_prompt, params.evolve_prompt)
        candidate_eval = await evaluate_prompt(candidate, params.judge_prompt)
        evaluations.append(
            {
                "prompt": candidate,
                "feedback": candidate_eval.get("feedback", ""),
                "score": candidate_eval.get("score", 0),
            }
        )
        if candidate_eval.get("score", 0) > current_eval.get("score", 0):
            current_prompt = candidate
            current_eval = candidate_eval
    return {"final_prompt": current_prompt, "evaluations": evaluations, "model": DEFAULT_TOOL_MODEL}


@app.post("/api/v1/optimize-prompt")
async def optimize_prompt_endpoint(
    params: OptimizePromptParams,
    request: Request,
    db: Session = Depends(get_db),
    secret: Optional[str] = Header(default=None),
):
    """Iteratively improve a prompt with the fast tool model."""
    is_rapid_api_request = "x-rapid-api-key" in request.headers
    if not is_rapid_api_request:
        require_paid_tool_access(
            request,
            db,
            secret=secret,
            login_message="Log in to optimize prompts.",
            subscription_message="An active subscription is required for prompt optimization.",
        )

    try:
        result = await optimize_prompt(params)
        return result
    except ToolAIError as e:
        logger.warning("Prompt optimizer model error: %s", e)
        raise HTTPException(status_code=502, detail="Prompt optimization is busy. Please try again.")
    except Exception as e:
        logger.error(f"Error optimizing prompt: {e}")
        raise HTTPException(status_code=500, detail="Prompt optimization could not finish. Please try again.")


@app.get("/file-upload-get-signed-url-cloudflare")
async def file_upload_get_signed_url_cloudflare(request: Request, contentType: str, fileName: str):
    """Generate an R2 presigned URL for uploading to the new bucket."""
    bucket_name = get_env_var(
        "CLOUDFLARE_BUCKET", fallback_env_var="R2_BUCKET_NAME", default="text-generatorstatic.text-generator.io"
    )
    id = random_string(10)
    object_path = f"static/uploads/{id}-{fileName}"

    # For R2, we need to use the proper endpoint URL
    account_id = get_env_var("R2_ACCOUNT_ID", default="f76d25b8b86cfa5638f43016510d8f77")
    endpoint_url = get_env_var("R2_ENDPOINT", default=f"https://{account_id}.r2.cloudflarestorage.com")

    s3 = boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=get_env_var("CLOUDFLARE_R2_ACCESS_KEY_ID", fallback_env_var="R2_ACCESS_KEY_ID"),
        aws_secret_access_key=get_env_var("CLOUDFLARE_R2_SECRET_ACCESS_KEY", fallback_env_var="R2_SECRET_ACCESS_KEY"),
        region_name=get_env_var("R2_REGION", default="auto"),
    )

    url = s3.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket_name, "Key": object_path, "ContentType": contentType},
        ExpiresIn=3600,
    )
    return {"url": url, "object_path": object_path, "bucket_name": bucket_name}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080)
