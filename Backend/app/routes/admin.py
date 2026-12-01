"""Admin endpoints (backend requirements §5 and §8). Every route needs role admin or superadmin."""
import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import asyncpg
import httpx
from fastapi import APIRouter, Depends, Path
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field, StringConstraints

from app import bus, db, settings, sse
from app.auth import ApiError, hash_token, new_token, require
from app.notify import ack_all_card, channel, mention, notify, send_test
from app.routes.me import delete_face, has_waiting

router = APIRouter(prefix="/api")
Admin = Annotated[dict, Depends(require("admin", "superadmin"))]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]

STALE_S = 30        # no message for this long = down (§8)
CAPTURE_WAIT_S = 90


# ---- pure rules (tested in tests/test_admin.py) ------------------------------
def can_manage(actor: str, target: str) -> bool:
    """Warn, time out, delete: admins act on recipients; the superadmin also on admins; nobody on the superadmin."""
    return target == "recipient" or (actor == "superadmin" and target == "admin")


def can_set_role(actor: str, target: str, new: str) -> bool:
    """Any admin may promote a recipient; only the superadmin may demote. The superadmin role never moves."""
    if target == "superadmin" or new not in ("recipient", "admin"):
        return False
    return actor == "superadmin" or (target == "recipient" and new == "admin")


def health_status(online: bool, last_seen: datetime | None, now: datetime, stale_s: int | None = STALE_S) -> str:
    if not online or last_seen is None:
        return "down"
    if stale_s is not None and now - last_seen > timedelta(seconds=stale_s):
        return "down"
    return "ok"


_captures: dict[str, dict] = {}   # request_id -> latest enroll progress, for a browser that connects late


def capture_progress(m: dict):
    """Called by main.relay for locker/event/enroll."""
    _captures[m.get("request_id")] = m
    while len(_captures) > 50:
        _captures.pop(next(iter(_captures)))


# ---- helpers -------------------------------------------------------------------
async def _audit(type: str, actor: dict, order_id: int | None = None, compartment: int | None = None, **detail):
    await db.execute("INSERT INTO events (type, order_id, compartment, actor_id, detail) VALUES ($1, $2, $3, $4, $5)",
                     type, order_id, compartment, actor["id"], detail)


async def _target(user_id: int, actor: dict) -> dict:
    u = await db.fetchrow("SELECT * FROM users WHERE id = $1 AND deleted_at IS NULL", user_id)
    if not u:
        raise ApiError(404, "not_found", "No such user.")
    if not can_manage(actor["role"], u["role"]):
        raise ApiError(403, "forbidden", "You can't do that to this account.")
    return u


async def _request(type: str, **fields) -> str:
    rid = str(uuid.uuid4())
    await bus.publish("locker/web/request", {"request_id": rid, "type": type, **fields})
    return rid


ORDER_COLS = """o.id, o.user_id, u.first_name, u.last_name, o.delivery_app, o.note, o.status, o.compartment,
    o.created_at, o.stored_at, o.late_at, o.overdue_at, o.collected_at, o.cancelled_at, o.collected_method,
    o.removed_by, extract(epoch FROM now() - o.stored_at) / 3600 AS hours_waiting"""


async def _orders(status: str | None, user_id: int | None, older_than_h: float | None, overdue: bool, limit: int):
    return await db.fetch(
        f"SELECT {ORDER_COLS} FROM orders o JOIN users u ON u.id = o.user_id "
        "WHERE ($1::text IS NULL OR o.status = $1) AND ($2::bigint IS NULL OR o.user_id = $2) "
        "AND ($3::float8 IS NULL OR o.created_at < now() - $3 * interval '1 hour') "
        "AND (NOT $4 OR (o.status = 'stored' AND o.overdue_at IS NOT NULL)) "
        "ORDER BY o.created_at DESC LIMIT $5", status, user_id, older_than_h, overdue, min(limit, 200))


# ---- overview, orders, takeout ---------------------------------------------------
@router.get("/admin/overview")
async def overview(_a: Admin):
    return {
        "compartments": await db.fetch("SELECT * FROM v_locker_now ORDER BY compartment"),
        "counts": await db.fetchrow(
            "SELECT count(*) FILTER (WHERE status = 'created') AS waiting_for_courier, "
            "count(*) FILTER (WHERE status = 'stored') AS stored, "
            "count(*) FILTER (WHERE status = 'stored' AND late_at IS NOT NULL AND overdue_at IS NULL) AS late, "
            "count(*) FILTER (WHERE status = 'stored' AND overdue_at IS NOT NULL) AS overdue, "
            "(SELECT count(*) FROM alerts WHERE acked_at IS NULL) AS open_alerts FROM orders"),
        "alerts": await db.fetch("SELECT * FROM alerts ORDER BY created_at DESC LIMIT 5"),
    }


# Dashboard range -> (window, time bucket). 7 d and 30 d read the weight_1min continuous aggregate.
RANGES = {"1h": (timedelta(hours=1), timedelta(seconds=30)), "6h": (timedelta(hours=6), timedelta(minutes=5)), "24h": (timedelta(hours=24), timedelta(minutes=15)),
          "7d": (timedelta(days=7), timedelta(hours=1)), "30d": (timedelta(days=30), timedelta(hours=4))}


def parse_range(r: str) -> tuple[timedelta, timedelta, timedelta]:
    """-> (window, bucket, history window). History panels show at least 7 days, as Grafana's timeFrom did."""
    if r not in RANGES:
        raise ApiError(400, "bad_range", "range must be one of " + ", ".join(RANGES))
    span, bucket = RANGES[r]
    return span, bucket, max(span, timedelta(days=7))


# One success rule for every face query: a match with passing liveness.
FACE_OK = "match AND liveness_result = 'pass'"


@router.get("/admin/dashboard")
async def dashboard(_a: Admin, range: str = "24h"):
    """The Grafana panels (grafana/dashboards/vault.json) as one JSON object, raw telemetry bucketed."""
    span, b, hist = parse_range(range)
    weight = ("SELECT time_bucket($2::interval, ts) AS t, compartment, avg(grams) AS grams FROM telemetry_weight "
              "WHERE ts > now() - $1::interval GROUP BY 1, 2 ORDER BY 1") if span <= timedelta(days=1) else \
             ("SELECT time_bucket($2::interval, bucket) AS t, compartment, avg(avg_g) AS grams FROM weight_1min "
              "WHERE bucket > now() - $1::interval GROUP BY 1, 2 ORDER BY 1")
    q = db.fetch
    # History is whole locker-local days, today included, so each daily bar is one calendar day (LOCKER_TZ).
    day0 = await db.fetchval("SELECT date_trunc('day', now(), $1) - $2::interval",
                             settings.LOCKER_TZ, hist - timedelta(days=1))
    tz = settings.LOCKER_TZ
    return {
        "range": range, "since": datetime.now(UTC) - span, "history_since": day0, "history_days": hist.days,
        "bucket_s": int(b.total_seconds()),
        "compartments": await q("SELECT * FROM v_locker_now ORDER BY compartment"),
        "env_now": await db.fetchrow(
            "SELECT (SELECT lux FROM telemetry_env WHERE lux IS NOT NULL ORDER BY ts DESC LIMIT 1) AS lux, "
            "(SELECT present FROM telemetry_env WHERE present IS NOT NULL ORDER BY ts DESC LIMIT 1) AS present, "
            "(SELECT max(ts) FROM telemetry_env WHERE present) AS last_present_at"),
        "weight": await q(weight, span, b),
        # Worst state per bucket (0 open, 1 closed, 2 locked), so a short opening still shows, and the last
        # state, which holds until the next reading (as in Grafana's state timeline).
        "doors": await q("SELECT time_bucket($2::interval, ts) AS t, door, min(s) AS state, last(s, ts) AS last "
                         "FROM (SELECT ts, door, CASE WHEN NOT closed THEN 0 WHEN locked THEN 2 ELSE 1 END AS s "
                         "FROM telemetry_doors WHERE ts > now() - $1::interval) d GROUP BY 1, 2 ORDER BY 1", span, b),
        "env": await q("SELECT time_bucket($2::interval, ts) AS t, avg(lux) AS lux, bool_or(present) AS present "
                       "FROM telemetry_env WHERE ts > now() - $1::interval GROUP BY 1 ORDER BY 1", span, b),
        "alerts": await q("SELECT * FROM alerts ORDER BY created_at DESC LIMIT 10"),
        # The v_*_per_day views group by UTC day (they feed Grafana); these group by the locker's day.
        "parcels_per_day": await q("SELECT date_trunc('day', stored_at, $1) AS day, count(*) AS parcels FROM orders "
                                   "WHERE stored_at >= $2 GROUP BY 1 ORDER BY 1", tz, day0),
        # ponytail: one point per pickup, capped at 1000; aggregate per day if a locker ever does more
        "pickup_wait": await q("SELECT ts, method, wait_minutes FROM v_pickup_wait WHERE ts >= $1 "
                               "ORDER BY 1 DESC LIMIT 1000", day0),
        "pickup_method": await q("SELECT collected_method AS method, count(*)::int AS pickups FROM orders "
                                 "WHERE collected_at >= $1 GROUP BY 1 ORDER BY 1", day0),
        "face": await q(f"SELECT time_bucket($2::interval, ts) AS t, count(*) FILTER (WHERE {FACE_OK})::int AS successful, "
                        f"count(*) FILTER (WHERE NOT ({FACE_OK}))::int AS unsuccessful, avg(fps) AS fps, "
                        "avg(latency_ms) AS latency_ms FROM face_attempts WHERE ts > now() - $1::interval "
                        "GROUP BY 1 ORDER BY 1", span, b),
        "face_stats": await db.fetchrow(
            f"SELECT count(*)::int AS total, (count(*) FILTER (WHERE {FACE_OK}))::int AS successful, avg(fps) AS fps, "
            "avg(latency_ms) AS latency_ms, percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS latency_p95 "
            "FROM face_attempts WHERE ts > now() - $1::interval", span),
        "alerts_by_type": await q("SELECT date_trunc('day', created_at, $1) AS day, type, count(*) AS alerts FROM alerts "
                                  "WHERE created_at >= $2 GROUP BY 1, 2 ORDER BY 1", tz, day0),
    }


# ---- TimescaleDB browser -----------------------------------------------------------
HyperTable = Literal["events", "telemetry_weight", "telemetry_doors", "telemetry_env", "face_attempts"]


@router.get("/admin/db")
async def db_overview(_a: Admin):
    rows = await db.fetch(
        "SELECT h.hypertable_name AS name, h.num_chunks AS chunks, "
        "hypertable_size(format('%I.%I', h.hypertable_schema, h.hypertable_name)::regclass) AS bytes, "
        "(SELECT j.config->>'drop_after' FROM timescaledb_information.jobs j WHERE j.proc_name = 'policy_retention' "
        "AND j.hypertable_schema = h.hypertable_schema AND j.hypertable_name = h.hypertable_name) AS retention "
        "FROM timescaledb_information.hypertables h WHERE h.hypertable_schema = 'public' ORDER BY 1")
    for r in rows:
        # The name is interpolated only after it matches the allow-list above.
        # ponytail: exact count(*); switch to approximate_row_count if tables grow past ~millions
        r.update(await db.fetchrow(f"SELECT max(ts) AS latest, count(*)::int AS rows FROM {r['name']}")
                 if r["name"] in HyperTable.__args__ else {"latest": None, "rows": None})
    return {"hypertables": rows,
            "aggregates": await db.fetch("SELECT view_name, materialized_only FROM "
                                         "timescaledb_information.continuous_aggregates ORDER BY 1")}


@router.get("/admin/db/{table}")
async def db_rows(table: HyperTable, _a: Admin, range: str = "24h", limit: int = 100):
    span, _b, _h = parse_range(range)
    # table is safe to interpolate: the Literal rejects anything but a hypertable name.
    sql = f"SELECT * FROM {table} WHERE ts > now() - $1::interval ORDER BY ts DESC LIMIT $2"
    async with db.pool.acquire() as c:
        st = await c.prepare(sql)   # the prepared statement knows the columns even when no row matches
        rows = await st.fetch(span, max(1, min(limit, 500)))
        return {"table": table, "range": range, "columns": [a.name for a in st.get_attributes()],
                "rows": [dict(r) for r in rows]}


@router.get("/admin/orders")
async def list_orders(_a: Admin, status: str | None = None, user_id: int | None = None,
                      older_than_h: float | None = None, limit: int = 100):
    return {"items": await _orders(status, user_id, older_than_h, False, limit)}


@router.get("/admin/overdue")
async def list_overdue(_a: Admin, user_id: int | None = None, older_than_h: float | None = None, limit: int = 100):
    return {"items": await _orders(None, user_id, older_than_h, True, limit)}


@router.post("/admin/orders/{order_id}/takeout", status_code=202)
async def takeout(order_id: int, a: Admin):
    o = await db.fetchrow("SELECT status, overdue_at FROM orders WHERE id = $1", order_id)
    if not o:
        raise ApiError(404, "not_found", "No such order.")
    if o["status"] != "stored" or o["overdue_at"] is None:
        raise ApiError(409, "not_overdue", "Only overdue parcels still in the locker can be taken out.")
    rid = await _request("admin.takeout", order_id=order_id, admin_id=a["id"])
    await _audit("admin.takeout", a, order_id)
    # Progress arrives on /events/admin as `takeout` events (unlocked, collected, error).
    return {"request_id": rid, "order_id": order_id}


# ---- maintenance -------------------------------------------------------------------
# Results arrive on /events/admin as `maint` events: unlocked, done, timeout, freed, or error + reason.
MAINT_LOG = ["admin.unlock", "admin.free"]


@router.get("/admin/maintenance")
async def maintenance(_a: Admin):
    return {"compartments": await db.fetch("SELECT * FROM v_locker_now ORDER BY compartment"),
            "doors": await db.fetch("SELECT DISTINCT ON (door) door, closed, locked, ts FROM telemetry_doors "
                                    "ORDER BY door, ts DESC"),
            "log": await db.fetch(
                "SELECT e.ts, e.type, e.compartment, e.order_id, e.detail, coalesce(u.first_name, u.display_name) "
                "AS by_name FROM events e LEFT JOIN users u ON u.id = e.actor_id WHERE e.type = ANY($1::text[]) "
                "ORDER BY e.ts DESC LIMIT 30", MAINT_LOG)}


@router.post("/admin/doors/{door}/unlock", status_code=202)
async def maint_unlock(door: Literal["c1_out", "c1_in", "c2_out", "c2_in"], a: Admin):
    """Any door, for maintenance. The bridge still refuses unless the compartment's other door is closed and locked."""
    rid = await _request("admin.unlock", door=door, admin_id=a["id"])
    await _audit("admin.unlock", a, compartment=int(door[1]), door=door)
    return {"request_id": rid}


class FreeIn(BaseModel):
    parcel: bool = False   # a fault only: true = the admin found the unconfirmed drop's parcel and took it out


@router.post("/admin/compartments/{compartment}/free", status_code=202)
async def maint_free(compartment: Annotated[int, Path(ge=1, le=2)], a: Admin, body: FreeIn | None = None):
    """Mark a compartment empty (clears a fault). A stored parcel, or a fault's parcel with parcel=true, becomes
    removed_by_admin; a fault found empty keeps its order open. The owner is told either way."""
    parcel = bool(body and body.parcel)
    order_id = await db.fetchval("SELECT order_id FROM compartments WHERE id = $1", compartment)
    rid = await _request("admin.free", compartment=compartment, admin_id=a["id"], parcel=parcel)
    await _audit("admin.free", a, order_id, compartment, parcel=parcel)
    return {"request_id": rid}


# ---- users -----------------------------------------------------------------------
class RoleIn(BaseModel):
    role: Literal["recipient", "admin"]


class WarningIn(BaseModel):
    order_id: int | None = None
    reason: Reason


class TimeoutIn(BaseModel):
    hours: int = Field(ge=1, le=24 * 30)
    reason: Reason | None = None


@router.get("/admin/users")
async def list_users(_a: Admin):
    return {"items": await db.fetch("SELECT * FROM v_admin_users ORDER BY id")}


@router.patch("/admin/users/{user_id}/role")
async def set_role(user_id: int, body: RoleIn, a: Admin):
    u = await db.fetchrow("SELECT role FROM users WHERE id = $1 AND deleted_at IS NULL", user_id)
    if not u:
        raise ApiError(404, "not_found", "No such user.")
    if not can_set_role(a["role"], u["role"], body.role):
        raise ApiError(403, "forbidden", "Only the superadmin can demote an admin." if u["role"] == "admin"
                       else "You can't change this account's role.")
    await db.execute("UPDATE users SET role = $2 WHERE id = $1", user_id, body.role)
    await _audit("admin.role", a, user_id=user_id, role=body.role)
    return await db.fetchrow("SELECT * FROM v_admin_users WHERE id = $1", user_id)


@router.delete("/admin/users/{user_id}", status_code=204)
async def delete_user(user_id: int, a: Admin):
    await _target(user_id, a)
    if await has_waiting(user_id):
        raise ApiError(409, "parcel_waiting", "This user still has a parcel in the locker.")
    await delete_face(user_id)   # embeddings first: if the locker is offline, nothing is deleted yet
    try:
        await db.execute("SELECT anonymize_user($1)", user_id)
    except asyncpg.RaiseError:   # a parcel was stored between the check and here
        raise ApiError(409, "parcel_waiting", "This user still has a parcel in the locker.")
    await _audit("admin.delete_user", a, user_id=user_id)


@router.post("/admin/users/{user_id}/warnings", status_code=201)
async def warn(user_id: int, body: WarningIn, a: Admin):
    await _target(user_id, a)
    if body.order_id is not None and not await db.fetchval(
            "SELECT 1 FROM orders WHERE id = $1 AND user_id = $2", body.order_id, user_id):
        raise ApiError(422, "invalid", "order_id: not an order of this user")
    w = await db.fetchrow("INSERT INTO warnings (user_id, order_id, reason, created_by) VALUES ($1, $2, $3, $4) "
                          "RETURNING *", user_id, body.order_id, body.reason, a["id"])
    await notify(user_id, "warning", "Warning from the front desk", body.reason, None, body.order_id)
    await _audit("admin.warning", a, body.order_id, user_id=user_id)
    return w


@router.post("/admin/users/{user_id}/timeout", status_code=201)
async def timeout(user_id: int, body: TimeoutIn, a: Admin):
    await _target(user_id, a)
    b = await db.fetchrow("INSERT INTO bans (user_id, ends_at, reason, created_by) "
                          "VALUES ($1, now() + make_interval(hours => $2), $3, $4) RETURNING *",
                          user_id, body.hours, body.reason, a["id"])
    await db.execute("UPDATE users SET status = 'banned', banned_until = $2, ban_reason = $3 WHERE id = $1",
                     user_id, b["ends_at"], body.reason)
    await notify(user_id, "ban_started", f"You are timed out for {body.hours} hours", body.reason)
    await _audit("admin.timeout", a, user_id=user_id, hours=body.hours)
    return b


@router.delete("/admin/users/{user_id}/timeout", status_code=204)
async def lift_timeout(user_id: int, a: Admin):
    u = await _target(user_id, a)
    if u["status"] != "banned":
        raise ApiError(409, "not_banned", "This user is not timed out.")
    await db.execute("UPDATE bans SET lifted_at = now(), lifted_by = $2 "
                     "WHERE user_id = $1 AND lifted_at IS NULL AND ends_at > now()", user_id, a["id"])
    await db.execute("UPDATE users SET status = 'active', banned_until = NULL, ban_reason = NULL WHERE id = $1",
                     user_id)
    await notify(user_id, "ban_lifted", "Your timeout was lifted", "You can create orders again.")
    await _audit("admin.lift_timeout", a, user_id=user_id)


# ---- face ----------------------------------------------------------------------
@router.post("/admin/users/{user_id}/face/capture", status_code=202)
async def face_capture(user_id: int, a: Admin):
    if not await db.fetchval("SELECT 1 FROM users WHERE id = $1 AND deleted_at IS NULL", user_id):
        raise ApiError(404, "not_found", "No such user.")
    rid = await _request("enroll.start", user_id=user_id, source="camera")
    await _audit("admin.face_capture", a, user_id=user_id)
    return {"request_id": rid}


@router.get("/admin/users/{user_id}/face/capture/{request_id}/events", response_class=EventSourceResponse)
async def face_capture_events(user_id: int, request_id: str, _a: Admin):
    """SSE: `capturing` (step n of 5, hint), then `done` or `failed`. Subscribe right after POST capture."""
    last = _captures.get(request_id)
    first = (last.get("state") or "capturing", last) if last else None
    try:
        async with asyncio.timeout(CAPTURE_WAIT_S):
            async for ev in sse.stream(f"enroll:{request_id}", until=lambda e, _d: e in ("done", "failed"),
                                       first=first):
                yield ev
    except TimeoutError:
        yield ServerSentEvent(event="failed", data={"request_id": request_id, "reason": "timeout"})


@router.delete("/admin/users/{user_id}/face", status_code=204)
async def face_delete(user_id: int, a: Admin):
    if user_id != a["id"]:   # your own face is always yours to remove
        await _target(user_id, a)
    await delete_face(user_id)
    await _audit("admin.face_delete", a, user_id=user_id)


# ---- alerts ----------------------------------------------------------------------
@router.get("/admin/alerts")
async def list_alerts(_a: Admin, open: bool = False, limit: int = 100):
    return {"items": await db.fetch("SELECT * FROM alerts WHERE NOT $1 OR acked_at IS NULL "
                                    "ORDER BY created_at DESC LIMIT $2", open, min(limit, 200))}


@router.post("/admin/alerts/{alert_id}/ack")
async def ack_alert(alert_id: int, a: Admin):
    r = await db.fetchrow("UPDATE alerts SET acked_by = $2, acked_at = coalesce(acked_at, now()) "
                          "WHERE id = $1 RETURNING *", alert_id, a["id"])
    if not r:
        raise ApiError(404, "not_found", "No such alert.")
    sse.push("admin", "alert_acked", {"id": alert_id})
    return r


@router.post("/admin/alerts/ack-all")
async def ack_all_alerts(a: Admin):
    ids = [r["id"] for r in await db.fetch("UPDATE alerts SET acked_by = $1, acked_at = now() "
                                           "WHERE acked_at IS NULL RETURNING id", a["id"])]
    if ids:
        sse.push("admin", "alert_acked", {"ids": ids})
        await _audit("admin.ack_all", a, count=len(ids))
        channel("alert", ack_all_card(len(ids), await mention(a["id"])))
    return {"acked": len(ids)}


# ---- invites ---------------------------------------------------------------------
@router.post("/admin/invites", status_code=201)
async def create_invite(a: Admin):
    raw, h = new_token()
    i = await db.fetchrow("INSERT INTO invites (token_hash, created_by) VALUES ($1, $2) RETURNING id, expires_at",
                          h, a["id"])
    return {"id": i["id"], "link": f"{settings.FRONTEND_URL}/invite/{raw}", "expires_at": i["expires_at"]}


@router.get("/admin/invites")
async def list_invites(_a: Admin):
    # The raw token is never stored, so a lost link can't be shown again: revoke it and make a new one.
    return {"items": await db.fetch(
        "SELECT i.id, i.created_by, (SELECT coalesce(first_name, display_name) FROM users u WHERE u.id = i.created_by) "
        "AS created_by_name, i.created_at, i.expires_at, i.used_at, i.used_by, i.revoked_at, "
        "CASE WHEN i.used_at IS NOT NULL THEN 'used' WHEN i.revoked_at IS NOT NULL THEN 'revoked' "
        "WHEN i.expires_at < now() THEN 'expired' ELSE 'open' END AS state "
        "FROM invites i ORDER BY i.created_at DESC LIMIT 100")}


@router.delete("/admin/invites/{invite_id}", status_code=204)
async def revoke_invite(invite_id: int, _a: Admin):
    if not await db.fetchval("UPDATE invites SET revoked_at = now() WHERE id = $1 AND used_at IS NULL "
                             "AND revoked_at IS NULL RETURNING id", invite_id):
        raise ApiError(404, "not_found", "No open invite with that id.")


@router.post("/admin/discord/test")
async def discord_test(_a: Admin):
    """Health page button: {log, alert}: sent | not_configured | failed: <reason>."""
    return await send_test()


class WipeIn(BaseModel):
    confirm: Literal["WIPE"]


@router.post("/admin/wipe")
async def wipe(body: WipeIn, a: Annotated[dict, Depends(require("superadmin"))]):
    """Test cleanup: erase everything except the user accounts. Mock mode only: on a real locker the
    compartments may hold real parcels, and the sensors would no longer match the database."""
    if not settings.MOCK_MODE:
        raise ApiError(403, "wipe_disabled", "Wiping is only available while the locker is simulated.")
    async with db.pool.acquire() as c, c.transaction():
        await c.execute("UPDATE compartments SET state = 'free', order_id = NULL, updated_at = now()")
        for t in ("drop_sessions", "code_attempts", "face_attempts", "notifications", "warnings", "bans", "alerts",
                  "invites", "orders"):
            await c.execute(f"DELETE FROM {t}")
        await c.execute("TRUNCATE events, telemetry_weight, telemetry_doors, telemetry_env")
        await c.execute("UPDATE users SET status = 'active', banned_until = NULL, ban_reason = NULL")
    await _request("admin.wipe", admin_id=a["id"])
    sse.push("admin", "wiped", {})
    return {"ok": True}


# ---- health and live events --------------------------------------------------------
NAMES = {"bridge": "Bridge", "node": "Sensor node", "gateway": "Gateway", "camera": "Camera",
         "liveness_service": "Liveness service"}


def liveness_health(body) -> tuple[str, dict]:
    """Status and card detail from the liveness service's /health body: {"ok", "models": [...], ...}."""
    if not isinstance(body, dict):
        return "down", {"error": "bad_response"}
    detail = {k: ", ".join(map(str, v)) if isinstance(v, list) else v for k, v in body.items()
              if k != "ok" and v is not None}
    return ("ok" if body.get("ok") is True else "down"), detail


async def probe_liveness() -> tuple[str, dict]:
    try:
        async with httpx.AsyncClient(timeout=3) as h:
            return liveness_health((await h.get(settings.LIVENESS_HEALTH_URL)).raise_for_status().json())
    except (httpx.HTTPError, ValueError) as err:
        return "down", {"error": type(err).__name__}


@router.get("/admin/health")
async def health(_a: Admin):
    now = datetime.now(UTC)
    up = getattr(bus.backend, "up", None)   # None = in-process bus (mock mode)
    out = [{"name": "Broker", "status": "ok" if up is None or up.is_set() else "down", "last_seen": None,
            "detail": {}, "guide_id": "broker"}]
    try:
        rows = {r["device"]: r for r in await db.fetch("SELECT * FROM device_status")}
        out.append({"name": "Database", "status": "ok", "last_seen": now, "detail": {}, "guide_id": "database"})
    except Exception as e:
        rows = {}
        out.append({"name": "Database", "status": "down", "last_seen": None, "detail": {"error": str(e)},
                    "guide_id": "database"})
    gw = rows.get("gateway")
    for dev, name in NAMES.items():
        if dev == "liveness_service" and settings.LIVENESS_HEALTH_URL:
            # Hosted service: ask it directly. The Pi's own view (local model, cloud) is on the Gateway card.
            s, detail = await probe_liveness()
            out.append({"name": name, "status": s, "last_seen": now if s == "ok" else None, "detail": detail,
                        "guide_id": dev})
            continue
        r = rows.get(dev) or {"online": False, "last_seen": None, "detail": {}}
        # Only the bridge sends a heartbeat. Node and gateway publish a retained status with a last will,
        # so `online` is their truth; camera and liveness are reported by the gateway.
        s = health_status(r["online"], r["last_seen"], now, STALE_S if dev == "bridge" else None)
        if dev in ("camera", "liveness_service") and s == "ok" and gw and not gw["online"]:
            s = "down"
        out.append({"name": name, "status": s, "last_seen": r["last_seen"], "detail": r["detail"], "guide_id": dev})
    from app import discord_bot   # late import: discord_bot reads this module's endpoints
    bot = "ok" if discord_bot.connected else "degraded"
    out.append({"name": "Discord bot", "status": bot, "last_seen": None, "guide_id": "discord_bot",
                "detail": {} if bot == "ok" else
                {"reason": "not_connected" if settings.DISCORD_BOT_TOKEN else "not_configured"}})
    return {"items": out}


@router.get("/events/admin", response_class=EventSourceResponse)
async def admin_events(_a: Admin):
    """SSE: alert, alert_acked, compartment, order, takeout, maint."""
    async for ev in sse.stream("admin"):
        yield ev
