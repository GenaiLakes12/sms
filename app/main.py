"""FastAPI application: `uvicorn app.main:app`."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError

from app.config import get_settings, setup_logging
from app.db import get_engine
from app.mongo import get_event_log, get_mongo_client
from app.routes import health, messages, webhooks

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()  # fails fast on missing/invalid configuration
    setup_logging(settings.log_level)
    try:
        get_event_log().ensure_indexes()
    except PyMongoError:
        log.warning("MongoDB is not reachable; indexes will be created on a later start")
    log.info("API started (sms=%s, whatsapp=%s)", settings.sms_provider, settings.whatsapp_provider)
    yield
    get_engine().dispose()
    get_mongo_client().close()
    get_mongo_client.cache_clear()  # a closed MongoClient cannot be reused


app = FastAPI(
    title="AWS Message Service",
    version="1.0.0",
    description="Send SMS and WhatsApp messages through AWS End User Messaging. "
    "Click **Authorize** and enter your API key to try the endpoints.",
    lifespan=lifespan,
)
app.include_router(health.router)
app.include_router(messages.router)
app.include_router(webhooks.router)

# Small web page for sending messages: /ui/ (static files; it calls the API with the key the user enters).
STATIC_DIR = Path(__file__).parent / "static"
UI_SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@app.middleware("http")
async def add_ui_security_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    response = await call_next(request)
    if request.url.path == "/ui" or request.url.path.startswith("/ui/"):
        response.headers.update(UI_SECURITY_HEADERS)
    return response


@app.get("/", include_in_schema=False)
def index() -> RedirectResponse:
    return RedirectResponse(url="/ui/")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> RedirectResponse:
    # Browsers ask for /favicon.ico on their own; point them at the page's icon.
    return RedirectResponse(url="/ui/favicon.svg")


app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
