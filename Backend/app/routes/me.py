import asyncio
import secrets
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, Field, StringConstraints

from app import bus, db, settings, sse
from app.auth import ApiError, current_user, is_banned

router = APIRouter(prefix="/api")
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
# Base64 photos in JSON, never multipart: multipart spools big files to disk, and photos must never touch disk.
Photo = Annotated[str, StringConstraints(max_length=8_000_000)]


class NameIn(BaseModel):
    first_name: Name
    last_name: Name


class PhotosIn(BaseModel):
    photos: list[Photo] = Field(min_length=3, max_length=5)


class SettingsIn(BaseModel):
    discord_notifications: bool


def profile(u: dict) -> dict:
    keys = ("id", "discord_id", "display_name", "avatar_url", "first_name", "last_name", "role", "status",
            "banned_until", "ban_reason", "face_enrolled", "discord_notifications", "consent_at", "created_at")
    return {k: u[k] for k in keys} | {"banned": is_banned(u)}


ENROL_WAIT_S = 30    # how long the API waits for the gateway's answer
FETCH_TTL_S = 120    # how long the gateway has to download the photos
_photos: dict[str, tuple[int, list[str], float]] = {}   # fetch token -> (user_id, photos, expires)
_waiting: dict[str, asyncio.Future] = {}                 # request_id -> gateway result


async def enrol_photos(user_id: int, photos: list[str]) -> int:
    """The Pi can't be reached from the cloud, so it pulls: hold the photos in memory, send the gateway a
    one-time URL through the bridge, and wait for its enrol/progress answer. Photos never touch disk or MQTT.
    ponytail: in-memory, one API process (same ceiling as rate_limit). Use a shared store if the API scales out."""
    now = time.monotonic()
    for k in [k for k, v in _photos.items() if v[2] < now]:
        del _photos[k]
    token, rid = secrets.token_urlsafe(32), str(uuid.uuid4())
    _photos[token] = (user_id, photos, now + FETCH_TTL_S)
    fut = _waiting[rid] = asyncio.get_running_loop().create_future()
    try:
        await bus.publish("locker/web/request", {
            "request_id": rid, "type": "enrol.start", "user_id": user_id, "source": "phone",
            "url": f"{settings.API_URL}/api/gateway/enrol/{token}"})
        m = await asyncio.wait_for(fut, ENROL_WAIT_S)
    except (bus.BrokerDown, TimeoutError):
        raise ApiError(502, "gateway_unavailable", "Face setup is not reachable right now. Try again later.")
    finally:
        _waiting.pop(rid, None)
        _photos.pop(token, None)
    stored = m.get("stored") or 0
    if m["state"] == "failed" and m.get("reason") != "no_face_found":
        raise ApiError(502, "gateway_unavailable", "Face setup is not reachable right now. Try again later.")
    if not stored:
        raise ApiError(422, "no_face_found", "We could not find a face in those photos. Please retake them.")
    # Sending photos is the consent step (the page shows the consent text first if it was skipped at sign-up).
    await db.execute("UPDATE users SET face_enrolled = true, consent_at = coalesce(consent_at, now()) WHERE id = $1",
                     user_id)
    return stored


def enrol_result(m: dict):
    """Called by main.relay for locker/event/enrol."""
    f = _waiting.get(m.get("request_id"))
    if f and not f.done() and m.get("state") in ("done", "failed"):
        f.set_result(m)


@router.get("/gateway/enrol/{token}")
async def gateway_fetch(token: str):
    """The gateway downloads the photos once. The random, short-lived, one-time token is the credential."""
    v = _photos.pop(token, None)
    if not v or v[2] < time.monotonic():
        raise ApiError(410, "link_used", "This enrolment link is used or expired.")
    return {"user_id": v[0], "photos": v[1]}


async def delete_face(user_id: int):
    await bus.publish("locker/web/request", {"request_id": str(uuid.uuid4()), "type": "face.delete",
                                             "user_id": user_id})
    await db.execute("UPDATE users SET face_enrolled = false WHERE id = $1", user_id)


# ---- profile ---------------------------------------------------------------
@router.get("/me")
async def get_me(u=Depends(current_user)):
    return profile(u)


@router.patch("/me")
async def patch_me(body: NameIn, u=Depends(current_user)):
    row = await db.fetchrow("UPDATE users SET first_name = $2, last_name = $3 WHERE id = $1 RETURNING *",
                            u["id"], body.first_name, body.last_name)
    return profile(row)


async def has_waiting(user_id: int) -> bool:
    return bool(await db.fetchval("SELECT 1 FROM orders WHERE user_id = $1 AND status = 'stored'", user_id))


@router.delete("/me", status_code=204)
async def delete_me(u=Depends(current_user)):
    if u["role"] == "superadmin":
        raise ApiError(403, "forbidden", "The superadmin account cannot be deleted.")
    if await has_waiting(u["id"]):
        raise ApiError(409, "parcel_waiting", "Collect your parcel first.")
    await delete_face(u["id"])   # embeddings first: if the locker is offline, nothing is deleted yet
    await db.execute("SELECT anonymize_user($1)", u["id"])


# ---- settings and face ------------------------------------------------------
@router.get("/me/settings")
async def get_settings(u=Depends(current_user)):
    return {"discord_notifications": u["discord_notifications"]}


@router.patch("/me/settings")
async def patch_settings(body: SettingsIn, u=Depends(current_user)):
    await db.execute("UPDATE users SET discord_notifications = $2 WHERE id = $1", u["id"],
                     body.discord_notifications)
    return body


@router.get("/me/face")
async def get_face(u=Depends(current_user)):
    return {"enrolled": u["face_enrolled"], "consent_at": u["consent_at"]}


@router.post("/me/face")
async def post_face(body: PhotosIn, u=Depends(current_user)):
    return {"enrolled": True, "stored": await enrol_photos(u["id"], body.photos)}


@router.delete("/me/face", status_code=204)
async def del_face(u=Depends(current_user)):
    await delete_face(u["id"])


# ---- notifications ------------------------------------------------------------
@router.get("/notifications")
async def list_notifications(limit: int = 20, before: int | None = None, u=Depends(current_user)):
    limit = max(1, min(limit, 100))
    items = await db.fetch("SELECT id, type, title, body, link, order_id, read_at, created_at FROM notifications "
                           "WHERE user_id = $1 AND ($2::bigint IS NULL OR id < $2) ORDER BY id DESC LIMIT $3",
                           u["id"], before, limit)
    unread = await db.fetchval("SELECT count(*) FROM notifications WHERE user_id = $1 AND read_at IS NULL", u["id"])
    return {"items": items, "unread_count": unread,
            "next_before": items[-1]["id"] if len(items) == limit else None}


@router.post("/notifications/{nid}/read", status_code=204)
async def read_one(nid: int, u=Depends(current_user)):
    await db.execute("UPDATE notifications SET read_at = coalesce(read_at, now()) WHERE id = $1 AND user_id = $2",
                     nid, u["id"])


@router.post("/notifications/read-all", status_code=204)
async def read_all(u=Depends(current_user)):
    await db.execute("UPDATE notifications SET read_at = now() WHERE user_id = $1 AND read_at IS NULL", u["id"])


@router.get("/events", response_class=EventSourceResponse)
async def my_events(u=Depends(current_user)):
    async for ev in sse.stream(f"user:{u['id']}"):
        yield ev
