import uuid
from typing import Annotated

import httpx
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


async def enrol_photos(user_id: int, photos: list[str]) -> int:
    """Forward photos to the gateway's internal endpoint. Held in memory for this call only."""
    try:
        async with httpx.AsyncClient(timeout=30) as h:
            r = await h.post(f"{settings.GATEWAY_URL}/enrol", json={"user_id": user_id, "photos": photos})
            r.raise_for_status()
            stored = r.json().get("stored", 0)
    except httpx.HTTPError:
        raise ApiError(502, "gateway_unavailable", "Face setup is not reachable right now. Try again later.")
    if not stored:
        raise ApiError(422, "no_face_found", "We could not find a face in those photos. Please retake them.")
    await db.execute("UPDATE users SET face_enrolled = true WHERE id = $1", user_id)
    try:
        await bus.publish("locker/web/request", {"request_id": str(uuid.uuid4()), "type": "enrol.start",
                                                 "user_id": user_id, "source": "phone"})
    except bus.BrokerDown:
        pass  # the log line is nice to have; enrolment already succeeded
    return stored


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
