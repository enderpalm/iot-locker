"""Courier drop (no login) and the one-time pickup link."""
import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, StringConstraints

from app import bus, db, settings, sse
from app.auth import ApiError, client_ip, hash_token, rate_limit

router = APIRouter(prefix="/api")


class LookupIn(BaseModel):
    code: Annotated[str, StringConstraints(pattern=r"^[0-9]{3}$")]
    session_key: Annotated[str, StringConstraints(min_length=8, max_length=64)]  # random id the page keeps


async def _request(type: str, **fields):
    await bus.publish("locker/web/request", {"request_id": str(uuid.uuid4()), "type": type, **fields})


async def _failures(ip: str, key: str):
    return await db.fetchrow(
        "SELECT count(*) FILTER (WHERE ip = $1::inet) AS by_ip, count(*) FILTER (WHERE session_key = $2) AS by_key, "
        "max(created_at) AS last FROM code_attempts "
        "WHERE NOT success AND created_at > now() - make_interval(mins => $3) AND (ip = $1::inet OR session_key = $2)",
        ip, key, settings.LOCKOUT_MIN)


def _locked(f) -> ApiError:
    until = f["last"] + timedelta(minutes=settings.LOCKOUT_MIN)
    return ApiError(423, "locked", "Too many wrong codes. Try again later.", locked_until=until)


@router.post("/drop/lookup")
async def lookup(body: LookupIn, request: Request):
    ip = client_ip(request)
    rate_limit(f"lookup:{ip}", 10, 60)
    f = await _failures(ip, body.session_key)
    if max(f["by_ip"], f["by_key"]) >= settings.MAX_BAD_CODES:
        raise _locked(f)
    o = await db.fetchrow("SELECT id, delivery_app, note FROM orders WHERE code = $1 AND status = 'created' "
                          "AND code_expires_at > now()", body.code)
    await db.execute("INSERT INTO code_attempts (session_key, ip, success) VALUES ($1, $2::inet, $3)",
                     body.session_key, ip, o is not None)
    if not o:
        f = await _failures(ip, body.session_key)
        left = settings.MAX_BAD_CODES - max(f["by_ip"], f["by_key"])
        if left <= 0:
            try:
                await _request("alert.bad_codes", detail=f"{settings.MAX_BAD_CODES} wrong codes")
            except bus.BrokerDown:
                pass  # the lockout itself already holds
            raise _locked(f)
        # Same answer whether or not the code exists.
        raise ApiError(400, "wrong_code", "That code did not work.", attempts_left=left)
    sid = await db.fetchval("INSERT INTO drop_sessions (order_id, ip) VALUES ($1, $2::inet) RETURNING id",
                            o["id"], ip)
    await _request("drop.start", order_id=o["id"], session_id=str(sid))
    return {"session_id": str(sid), "delivery_app": o["delivery_app"], "note": o["note"]}


DROP_END = {"stored", "timeout", "full", "error"}


@router.get("/drop/{session_id}/events", response_class=EventSourceResponse)
async def drop_events(session_id: uuid.UUID):
    s = await db.fetchrow("SELECT order_id, status, compartment FROM drop_sessions WHERE id = $1", session_id)
    if not s:
        raise ApiError(404, "not_found", "Session not found.")
    # Catch up first: the bridge may have answered before this stream opened.
    catch_up = {"assigned": "compartment_assigned", "stored": "stored", "timeout": "timeout", "full": "full",
                "aborted": "error"}.get(s["status"])
    if catch_up:
        yield ServerSentEvent(event=catch_up, data={"compartment": s["compartment"], "session_id": str(session_id)})
        if catch_up in DROP_END:
            return
    async for ev in sse.stream(f"drop:{s['order_id']}", until=lambda e, d: e in DROP_END):
        if ev.data.get("session_id") in (None, str(session_id)):
            yield ev


# ---- pickup link ---------------------------------------------------------------
async def _by_token(token: str) -> dict | None:
    # Lookup is by sha256 of the token, so a timing difference reveals nothing about the raw token.
    return await db.fetchrow("SELECT id, status, compartment, stored_at, delivery_app FROM orders "
                             "WHERE pickup_token_hash = $1", hash_token(token))


async def _valid(token: str) -> dict:
    o = await _by_token(token)
    if not o or o["status"] != "stored":
        raise ApiError(410, "link_used", "This pickup link has already been used or has expired.")
    return o


@router.get("/pickup/{token}")
async def pickup_info(token: str, request: Request):
    rate_limit(f"pickup:{client_ip(request)}", 30, 60)
    o = await _valid(token)
    return {"order_id": o["id"], "compartment": o["compartment"], "stored_at": o["stored_at"],
            "delivery_app": o["delivery_app"]}


@router.post("/pickup/{token}/unlock", status_code=202)
async def pickup_unlock(token: str, request: Request):
    rate_limit(f"pickup:{client_ip(request)}", 30, 60)
    o = await _valid(token)
    await _request("pickup.unlock", order_id=o["id"], method="link")
    return {"accepted": True}


@router.get("/pickup/{token}/events", response_class=EventSourceResponse)
async def pickup_events(token: str):
    o = await _by_token(token)
    if not o:
        raise ApiError(410, "link_used", "This pickup link is not valid.")
    if o["status"] != "stored":
        yield ServerSentEvent(event="collected", data={"order_id": o["id"]})
        return
    async for ev in sse.stream(f"pickup:{o['id']}", until=lambda e, d: e in ("collected", "error")):
        yield ev
