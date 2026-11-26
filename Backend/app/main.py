import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app import bus, db, discord_bot, jobs, notify, settings, sse
from app.auth import ApiError
from app.auth import router as auth_router
from app.routes import admin, courier, invite, me, orders

logging.basicConfig(level=logging.INFO)


async def relay(topic: str, m: dict):
    """Bridge events -> SSE channels."""
    kind = topic.split("/")[-1]
    if kind == "flow":
        sse.push(f"{m['flow']}:{m['order_id']}", m["result"], m)
        if m["flow"] in ("takeout", "maint"):
            sse.push("admin", m["flow"], m)
    elif kind == "order" and m.get("user_id"):
        sse.push(f"user:{m['user_id']}", "order_status", m)
        sse.push("admin", "order", m)
    elif kind == "enroll":
        admin.capture_progress(m)
        if m.get("state") == "done" and m.get("stored") and m.get("user_id"):
            # Phone: sending photos is the consent step. Pi camera: the admin confirms consent at the desk.
            await db.execute("UPDATE users SET face_enrolled = true, consent_at = coalesce(consent_at, now()) "
                             "WHERE id = $1", m["user_id"])
        me.enroll_result(m)
        sse.push(f"enroll:{m.get('request_id')}", m.get("state") or "capturing", m)
        if m.get("user_id"):
            sse.push(f"user:{m['user_id']}", "enroll_progress", m)
    elif kind == "compartment":
        sse.push("admin", "compartment", m)
    elif topic.startswith("locker/alert/"):
        sse.push("admin", "alert", m)


@asynccontextmanager
async def lifespan(_app):
    await db.connect()
    mqtt = bus.start("api")
    await bus.subscribe("locker/event/#", relay)
    await bus.subscribe("locker/alert/#", relay)
    listener = await notify.listen()
    tick = asyncio.create_task(jobs.loop())
    bot = asyncio.create_task(discord_bot.run()) if settings.DISCORD_BOT_TOKEN else None
    yield
    tick.cancel()
    if bot:
        bot.cancel()
    if mqtt:
        mqtt.cancel()
    await notify.unlisten(listener)
    await db.close()


app = FastAPI(title="Anti-Fanum Tax Vault API", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[settings.FRONTEND_URL], allow_methods=["*"],
                   allow_headers=["Authorization", "Content-Type"])


def _err(status, code, message, **extra):
    return JSONResponse(jsonable_encoder({"error": {"code": code, "message": message, **extra}}), status_code=status)


@app.exception_handler(ApiError)
async def _api_error(_r: Request, e: ApiError):
    return _err(e.status, e.code, e.message, **e.extra)


@app.exception_handler(bus.BrokerDown)
async def _broker_down(_r, _e):
    return _err(503, "locker_offline", "The locker is offline right now. Try again in a minute.")


@app.exception_handler(RequestValidationError)
async def _invalid(_r, e: RequestValidationError):
    first = e.errors()[0]
    return _err(422, "invalid", f"{'.'.join(map(str, first['loc'][1:]))}: {first['msg']}")


@app.exception_handler(HTTPException)
async def _http(_r, e: HTTPException):
    return _err(e.status_code, "not_found" if e.status_code == 404 else "http_error", str(e.detail))


@app.get("/api/health/mode")
async def mode():
    return {"mock": settings.MOCK_MODE, "demo": settings.MOCK_MODE and settings.MOCK_SEED}


for r in (auth_router, admin.router, me.router, orders.router, courier.router, invite.router):
    app.include_router(r)

if settings.MOCK_MODE:
    from app.mock import install
    install(app)
