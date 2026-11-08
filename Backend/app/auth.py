import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import RedirectResponse

from app import db, settings


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra):
        self.status, self.code, self.message, self.extra = status, code, message, extra


# ---- tokens ---------------------------------------------------------------
def new_token() -> tuple[str, str]:
    """Random URL token and its sha256 hash (only the hash is stored)."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)


def make_jwt(claims: dict, hours: float = settings.JWT_HOURS) -> str:
    exp = datetime.now(UTC) + timedelta(hours=hours)
    return jwt.encode({**claims, "exp": exp}, settings.JWT_SECRET, algorithm="HS256")


def read_jwt(token: str, kind: str) -> dict:
    try:
        claims = jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise ApiError(401, "unauthorized", "Please sign in again.")
    if claims.get("kind") != kind:
        raise ApiError(401, "unauthorized", "Please sign in again.")
    return claims


def user_jwt(user_id: int) -> str:
    return make_jwt({"kind": "user", "sub": str(user_id)})


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise ApiError(401, "unauthorized", "Please sign in.")
    return authorization[7:]


async def current_user(authorization: str | None = Header(None), access_token: str | None = Query(None)) -> dict:
    # ?access_token= exists only because the browser EventSource cannot send headers (SSE endpoints).
    claims = read_jwt(access_token if access_token and not authorization else _bearer(authorization), "user")
    # Role and status come from the DB on every call, never from the token.
    u = await db.fetchrow("SELECT * FROM users WHERE id = $1 AND deleted_at IS NULL", int(claims["sub"]))
    if not u:
        raise ApiError(401, "unauthorized", "Please sign in again.")
    return u


async def pending_signup(authorization: str | None = Header(None)) -> dict:
    """A Discord identity that has logged in but has no account yet (invite flow)."""
    return read_jwt(_bearer(authorization), "pending")


def require(*roles):
    async def dep(u: dict = Depends(current_user)):
        if u["role"] not in roles:
            raise ApiError(403, "forbidden", "You are not allowed to do that.")
        return u
    return dep


def is_banned(u: dict) -> bool:
    return u["status"] == "banned" and (u["banned_until"] is None or u["banned_until"] > datetime.now(UTC))


# ---- rate limiting --------------------------------------------------------
_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(key: str, limit: int, per_s: int):
    # ponytail: in-memory, per-process. Good enough for one API container on the Pi.
    now, q = time.monotonic(), _hits[key]
    while q and q[0] < now - per_s:
        q.popleft()
    if len(q) >= limit:
        raise ApiError(429, "rate_limited", "Too many tries. Wait a minute and try again.")
    q.append(now)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "0.0.0.0"  # uvicorn --proxy-headers fills this


# ---- Discord OAuth --------------------------------------------------------
router = APIRouter(prefix="/api/auth")
DISCORD = "https://discord.com/api"
REDIRECT = f"{settings.API_URL}/api/auth/discord/callback"


@router.get("/discord/login")
async def discord_login(request: Request, invite: str | None = None):
    rate_limit(f"login:{client_ip(request)}", 20, 60)
    state = make_jwt({"kind": "state", "invite": invite, "n": secrets.token_hex(8)}, hours=0.25)
    q = urlencode({"client_id": settings.DISCORD_CLIENT_ID, "redirect_uri": REDIRECT,
                   "response_type": "code", "scope": "identify", "state": state, "prompt": "none"})
    return RedirectResponse(f"https://discord.com/oauth2/authorize?{q}")


@router.get("/discord/callback")
async def discord_callback(request: Request, code: str, state: str):
    rate_limit(f"login:{client_ip(request)}", 20, 60)
    invite = read_jwt(state, "state").get("invite")
    async with httpx.AsyncClient(timeout=10) as http:
        tok = await http.post(f"{DISCORD}/oauth2/token", data={
            "client_id": settings.DISCORD_CLIENT_ID, "client_secret": settings.DISCORD_CLIENT_SECRET,
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT})
        if tok.status_code != 200:
            return RedirectResponse(f"{settings.FRONTEND_URL}/login#error=discord_failed")
        me = (await http.get(f"{DISCORD}/users/@me",
                             headers={"Authorization": f"Bearer {tok.json()['access_token']}"})).json()

    did, name = me["id"], me.get("global_name") or me["username"]
    avatar = f"https://cdn.discordapp.com/avatars/{did}/{me['avatar']}.png" if me.get("avatar") else None
    u = await db.fetchrow("UPDATE users SET display_name = $2, avatar_url = $3 "
                          "WHERE discord_id = $1 AND deleted_at IS NULL RETURNING id", did, name, avatar)
    if not u and settings.SUPERADMIN_DISCORD_ID and did == settings.SUPERADMIN_DISCORD_ID:
        u = await db.fetchrow("INSERT INTO users (discord_id, display_name, avatar_url, role) "
                              "VALUES ($1, $2, $3, 'superadmin') RETURNING id", did, name, avatar)
    if u:
        return RedirectResponse(f"{settings.FRONTEND_URL}/login#token={user_jwt(u['id'])}")
    if invite:
        pending = make_jwt({"kind": "pending", "discord_id": did, "display_name": name, "avatar_url": avatar}, 1)
        return RedirectResponse(f"{settings.FRONTEND_URL}/invite/{invite}#pending={pending}")
    return RedirectResponse(f"{settings.FRONTEND_URL}/login#error=not_invited")
