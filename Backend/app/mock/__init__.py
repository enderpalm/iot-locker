"""Mock mode. Only main.py touches this package, and only when MOCK_MODE=1.
To remove: delete app/mock/, the `if settings.MOCK_MODE` block in main.py, and MOCK_MODE in .env."""
import asyncio
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app import bridge, bus, db, jobs, settings
from app.auth import ApiError, make_jwt, require, user_jwt
from app.mock import hardware

BANNER = """
############################################################
#  MOCK MODE: fake locker hardware                          #
#  Never run this on the real locker.                       #
############################################################"""


class InProcessBus:
    """Same publish/subscribe contract as MQTT, in one process. A queue keeps message order."""
    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()

    async def publish(self, topic, payload, retain=False):
        self.q.put_nowait((topic, payload))

    async def subscribe(self, pattern):
        pass

    async def run(self):
        while True:
            topic, payload = await self.q.get()
            await bus.dispatch(topic, payload)


router = APIRouter(prefix="/api/mock")   # dev login: only with MOCK_SEED=1
# Scenarios and time travel change the state for everyone, so without the demo seed (real accounts) only a superadmin may use them.
tools = APIRouter(prefix="/api/mock", dependencies=[] if settings.MOCK_SEED else [Depends(require("superadmin"))])


class LoginIn(BaseModel):
    role: Literal["recipient", "admin", "superadmin", "pending"]
    user: Literal["alice", "bob", "carol"] | None = None   # recipients: alice ok, bob banned, carol overdue


@router.post("/login")
async def login(body: LoginIn):
    if body.role == "pending":   # a Discord identity with no account yet, for the invite page
        did = f"mock-new-{secrets.token_hex(3)}"
        return {"pending": make_jwt({"kind": "pending", "discord_id": did, "display_name": "New Person",
                                     "avatar_url": None}, 1)}
    did = {"alice": "mock-r1", "bob": "mock-r2", "carol": "mock-r3"}.get(body.user) if body.role == "recipient" \
        else None
    u = await db.fetchrow("SELECT id, role FROM users WHERE deleted_at IS NULL AND role = $1 "
                          "AND ($2::text IS NULL OR discord_id = $2) ORDER BY id LIMIT 1", body.role, did)
    if not u:
        raise ApiError(404, "not_found", "No seeded user for that role.")
    return {"token": user_jwt(u["id"]), "user_id": u["id"], "role": u["role"]}


class ScenarioIn(BaseModel):
    name: str


@tools.get("/scenarios")
async def scenarios():
    return {"items": hardware.scenario_names(), "current": hardware.SCENARIO}


@tools.post("/scenario")
async def scenario(body: ScenarioIn):
    return await hardware.set_scenario(body.name)


@tools.post("/step")
async def step():
    """Run the minute job now (late/overdue marks, code and ban expiry)."""
    await jobs.run_once()
    return {"ok": True}


class AdvanceIn(BaseModel):
    hours: float


@tools.post("/advance")
async def advance(body: AdvanceIn):
    """Time travel: move every stored timestamp back, then run the minute job."""
    h = body.hours
    await db.execute("""UPDATE orders SET created_at = created_at - make_interval(secs => $1 * 3600),
        code_expires_at = code_expires_at - make_interval(secs => $1 * 3600),
        stored_at = stored_at - make_interval(secs => $1 * 3600),
        late_at = late_at - make_interval(secs => $1 * 3600),
        overdue_at = overdue_at - make_interval(secs => $1 * 3600),
        collected_at = collected_at - make_interval(secs => $1 * 3600),
        cancelled_at = cancelled_at - make_interval(secs => $1 * 3600)""", h)
    await db.execute("UPDATE users SET banned_until = banned_until - make_interval(secs => $1 * 3600)", h)
    await db.execute("UPDATE invites SET created_at = created_at - make_interval(secs => $1 * 3600), "
                     "expires_at = expires_at - make_interval(secs => $1 * 3600)", h)
    await jobs.run_once()
    return {"advanced_hours": h}


async def _seed():
    if not settings.MOCK_SEED or await db.fetchval("SELECT count(*) FROM users"):
        return
    await db.execute((Path(__file__).parent / "seed.sql").read_text(encoding="utf-8"))


def install(app):
    print(BANNER, flush=True)
    bus.backend = InProcessBus()
    if settings.MOCK_SEED:
        app.include_router(router)
    app.include_router(tools)
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with inner(a):
            await _seed()
            tasks = [asyncio.create_task(bus.backend.run())]
            await bridge.attach()
            tasks += await hardware.start()
            yield
            for t in tasks:
                t.cancel()

    app.router.lifespan_context = lifespan
