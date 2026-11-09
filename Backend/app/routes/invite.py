import asyncpg
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app import db
from app.auth import ApiError, client_ip, hash_token, pending_signup, rate_limit, user_jwt
from app.notify import notify
from app.routes.me import Name, Photo, enroll_photos, profile

router = APIRouter(prefix="/api/invite")
VALID = "used_at IS NULL AND revoked_at IS NULL AND expires_at > now()"


class AcceptIn(BaseModel):
    first_name: Name
    last_name: Name
    consent: bool = False   # face-recognition consent; required only when photos are sent
    photos: list[Photo] = Field(default_factory=list, max_length=5)  # empty = "I'll do this later"


@router.get("/{token}")
async def check(token: str, request: Request):
    rate_limit(f"invite:{client_ip(request)}", 20, 60)
    i = await db.fetchrow(f"SELECT expires_at FROM invites WHERE token_hash = $1 AND {VALID}", hash_token(token))
    return {"valid": bool(i), "expires_at": i["expires_at"] if i else None}


@router.post("/{token}/accept", status_code=201)
async def accept(token: str, body: AcceptIn, request: Request, who=Depends(pending_signup)):
    rate_limit(f"invite:{client_ip(request)}", 5, 60)
    if body.photos and len(body.photos) < 3:
        raise ApiError(422, "invalid", "Send 3 to 5 photos, or none to enroll later.")
    if body.photos and not body.consent:
        raise ApiError(422, "consent_required", "Please agree to face recognition before sending photos.")
    async with db.pool.acquire() as c, c.transaction():
        inv = await c.fetchrow(f"SELECT id, created_by FROM invites WHERE token_hash = $1 AND {VALID} FOR UPDATE",
                               hash_token(token))
        if not inv:
            raise ApiError(410, "invite_invalid", "This invite is used or expired. Ask your admin for a new link.")
        try:
            u = await c.fetchrow(
                "INSERT INTO users (discord_id, display_name, avatar_url, first_name, last_name, consent_at) "
                "VALUES ($1, $2, $3, $4, $5, CASE WHEN $6 THEN now() END) RETURNING *",
                who["discord_id"], who["display_name"], who["avatar_url"], body.first_name, body.last_name, body.consent)
        except asyncpg.UniqueViolationError:
            raise ApiError(409, "already_registered", "This Discord account already has an account. Just sign in.")
        u = dict(u)
        await c.execute("UPDATE invites SET used_at = now(), used_by = $2 WHERE id = $1", inv["id"], u["id"])

    await notify(inv["created_by"], "invite_used", "Your invite was used",
                 f"{body.first_name} {body.last_name} joined.")
    face_error = None
    if body.photos:
        try:
            await enroll_photos(u["id"], body.photos)
            u["face_enrolled"] = True
        except ApiError as e:   # the account exists either way; face can be redone in Settings
            face_error = {"code": e.code, "message": e.message}
    return {"token": user_jwt(u["id"]), "user": profile(u), "face_error": face_error}
