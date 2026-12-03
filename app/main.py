import logging
from pathlib import Path

import socketio
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.https_links import HttpsLinkRewriteMiddleware

# Must run before any other app module logs anything: nothing else in this
# codebase calls logging.basicConfig, so without this the root logger stays
# at Python's default WARNING level and every logger.info(...) call across
# the whole app — including diagnostic logging added to debug production
# issues — is silently dropped, never reaching stdout/the log aggregator.
logging.basicConfig(
    level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

from app.core.openapi import OPENAPI_TAGS, configure_openapi, register_docs_routes
from app.db.database import Base, engine
from app.api.v1.router import api_router
from app.exceptions.custom_exception import CustomException
from app.realtime.server import SOCKETIO_PATH, sio
from app.services.attachment_storage import ensure_upload_directory

import app.realtime.events  # noqa: F401, E402 — register Socket.IO handlers

logger = logging.getLogger(__name__)

_API_DESCRIPTION = """
Classifieds Marketplace Platform REST API.

## Authentication

Protected endpoints require:
`Authorization: Bearer <tokens.access_token>`

**Invigorate auth (primary)**
1. Login: `POST https://admin.apis.invigor8.app/api/v1/auth/login`
2. Use `tokens.access_token` from response
3. Paste in Swagger **Authorize** button

| | |
|---|---|
| Issuer | `https://auth.invigor8.app/realms/invigorate-healthcare` |
| Audience | `invigorate-api` |
| Algorithm | RS256 |
| User ID | JWT `sub` claim |

Full details: **Authentication** → `GET /api/v1/auth/integration`

**Local testing only:** `GET /api/v1/auth/dev-token` (requires `ENABLE_DEV_TOKEN=true`)

Server `.env` required:
```
KEYCLOAK_ISSUER=https://auth.invigor8.app/realms/invigorate-healthcare
KEYCLOAK_AUDIENCE=invigorate-api
```

## Quick reference

| Area | Key endpoints |
|------|----------------|
| Provider inbox | `GET /api/v1/conversations/provider` |
| Presence | `GET /api/v1/presence/online` + `other_participant_user_id` on provider list |
| Badge count | `GET /api/v1/notifications/unread-count` |
| Mark read | `PATCH /api/v1/conversations/{id}/read` |
| Real-time chat | Socket.IO — see **Socket.IO** tag |
| Trainings | `GET/POST /api/v1/trainings` — see **Trainings** tag |
| Programs | `GET/POST /api/v1/programs` — see **Programs** tag |

## Notification channels

| UI setting | API | Provider |
|------------|-----|----------|
| Email Notifications | `email_enabled` | SMTP |
| Push/App Notifications | `push_enabled` + `POST /devices/register` | **Firebase FCM** |
| SMS/Text Notifications | `sms_enabled` + `sms_phone_number` | **Bravo SMS** |
| In-app badge | `in_app_enabled` | Platform |

See **Chat Notifications** → `GET /notifications/channels` for full reference.

## Test users

| User | ID | Use for |
|------|----|---------|
| Provider | `550e8400-e29b-41d4-a716-446655440020` | Provider web / `/admin/messages` |
| Customer | `550e8400-e29b-41d4-a716-446655440030` | Customer chat UI |
| Admin | `550e8400-e29b-41d4-a716-446655440000` | Admin dashboards |

Seed sample data: `python scripts/seed_chat.py`
"""

app = FastAPI(
    title="Classifieds Marketplace Platform API",
    version="1.0.0",
    description=_API_DESCRIPTION,
    openapi_tags=OPENAPI_TAGS,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

configure_openapi(app)
register_docs_routes(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mobile blocks cleartext media: Training API responses never carry an http:// link.
app.add_middleware(HttpsLinkRewriteMiddleware)


_notification_debug_logger = logging.getLogger("notification_debug")


@app.middleware("http")
async def notification_debug_status_middleware(request: Request, call_next):
    """TEMPORARY diagnostic: records the literal outbound HTTP status code for
    every /notifications* and /users/*/notifications request, so a silent
    frontend failure can't be mistaken for a backend one. Remove once the
    notification delivery investigation is closed."""
    response = await call_next(request)
    path = request.url.path
    if "notification" in path:
        _notification_debug_logger.info(
            "[NOTIF_DEBUG] HTTP %s %s -> status=%s",
            request.method, path, response.status_code,
        )
    return response


from app.exceptions import problem as _problem  # noqa: E402

_problem.install(app)


@app.exception_handler(CustomException)
def custom_exception_handler(request, exc: CustomException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.exception_handler(Exception)
def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(
        "Unhandled error on %s %s",
        request.method,
        request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


@app.on_event("startup")
async def startup():
    # Sync REST routes and background jobs emit Socket.IO events through this loop.
    import asyncio
    from app.realtime.loop_bridge import set_main_loop

    set_main_loop(asyncio.get_running_loop())
    from app.services import platform_settings

    platform_settings.load_at_startup()          # base currency and rate provider saved by a Super Admin (else the server settings)
    from app.realtime.room_sync import start_listener

    start_listener()          # applies group room joins / leaves published by other processes (no-op without SOCKETIO_REDIS_URL)
    from app.utils.public_urls import canonical_https_origin

    if settings.force_https_media_urls and canonical_https_origin() is None:
        logger.warning(
            "HTTPS-only media is on but no https hostname is configured: set PUBLIC_MEDIA_BASE_URL (or "
            "PUBLIC_API_BASE_URL) to e.g. https://chat.wisdomtooth.tech. Until then links on a bare-IP "
            "http:// host cannot be rewritten and stay as stored."
        )
    redis_url = settings.SOCKETIO_REDIS_URL.strip()
    if settings.WEB_CONCURRENCY > 1:
        logger.info(
            "Multi-worker mode: WEB_CONCURRENCY=%s redis=%s",
            settings.WEB_CONCURRENCY,
            redis_url or "MISSING",
        )
    logger.info("Socket.IO mounted at %s (socket_app entrypoint)", SOCKETIO_PATH)
    upload_dir = ensure_upload_directory()
    logger.info("Chat attachment storage directory: %s", upload_dir)
    if settings.is_production and not Path(settings.UPLOAD_DIR).is_absolute():
        logger.warning(
            "UPLOAD_DIR is relative (%s). In production, set UPLOAD_DIR=/app/uploads "
            "and mount a persistent volume (e.g. -v /data/uploads:/app/uploads).",
            settings.UPLOAD_DIR,
        )
    if not settings.is_production and settings.AUTO_CREATE_TABLES:
        try:
            Base.metadata.create_all(bind=engine)
            logger.info("Database connected and tables verified.")
        except OperationalError:
            logger.warning(
                "Database not reachable — start PostgreSQL with: docker compose up -d db"
            )
    from app.services.training_notifications import start_reminder_scheduler

    start_reminder_scheduler()

    from app.services.service_booking_notifications import start_scheduler as start_service_booking_jobs

    start_service_booking_jobs()

    from app.services.meeting_service import start_scheduler as start_meeting_jobs

    start_meeting_jobs()

    from app.services.event_discussion_jobs import start_scheduler as start_discussion_jobs

    start_discussion_jobs()

    from app.services.payment_jobs import start_scheduler as start_payment_jobs

    start_payment_jobs()

    from app.services.group_data_export import start_scheduler as start_group_exports

    start_group_exports()


@app.on_event("shutdown")
async def shutdown():
    from app.realtime.room_sync import stop_listener

    await stop_listener()


app.include_router(api_router, prefix="/api/v1")


socket_app = socketio.ASGIApp(
    sio,
    other_asgi_app=app,
    socketio_path=SOCKETIO_PATH,
)


@app.get("/health")
def health():
    return {"status": "ok"}
