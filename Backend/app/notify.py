"""In-app notification (always) + Discord DM (if the user allows it). Works from the API and the bridge:
the row insert fires pg_notify, and the API's listener pushes it to the user's SSE stream."""
import asyncio
import json
import logging
from datetime import datetime, timezone

import httpx

from app import db, settings, sse

log = logging.getLogger("notify")
_tasks: set[asyncio.Task] = set()


async def notify(user_id: int, type: str, title: str, body: str | None = None,
                 link: str | None = None, order_id: int | None = None) -> dict:
    n = await db.fetchrow(
        "INSERT INTO notifications (user_id, type, title, body, link, order_id) "
        "VALUES ($1, $2, $3, $4, $5, $6) RETURNING id, user_id, type, title, body, link, order_id, read_at, created_at",
        user_id, type, title, body, link, order_id)
    await db.execute("SELECT pg_notify('notification', $1)", json.dumps(n, default=str))
    u = await db.fetchrow("SELECT discord_id, discord_notifications FROM users WHERE id = $1", user_id)
    if settings.DISCORD_BOT_TOKEN and u and u["discord_id"] and u["discord_notifications"]:
        t = asyncio.create_task(_discord_dm(n["id"], u["discord_id"], title, body, link))
        _tasks.add(t)
        t.add_done_callback(_tasks.discard)
    return n


ALERTS = {"forced_door": "Door forced open", "door_left_open": "Door left open", "interlock_fault": "Interlock fault",
          "tamper": "Tamper detected", "face_failures": "Repeated face failures", "bad_codes": "Repeated wrong codes",
          "no_weight": "Door closed but no parcel weight", "liveness_unavailable": "Liveness service unavailable"}
DEVICES = {"node": "Sensor node", "gateway": "Gateway", "bridge": "Bridge"}


# ---- Discord cards (embeds): pure dicts, tested in tests/test_notify.py. IDs only, never names. ----
RED, GREEN, BLUE, AMBER, BLURPLE = 0xE5484D, 0x30A46C, 0x3B82F6, 0xF5A524, 0x5865F2


def _field(name: str, value) -> dict:
    return {"name": name, "value": str(value), "inline": True}


def alert_card(m: dict) -> dict:
    card = {"title": f"🚨 {ALERTS.get(m.get('type'), m.get('type'))}", "color": RED}
    if m.get("detail"):
        card["description"] = str(m["detail"])
    if m.get("door"):
        card["fields"] = [_field("Door", f"`{m['door']}`")]
    return card


def duration(seconds: float) -> str:
    m = int(seconds // 60)
    return "under a minute" if m < 1 else f"{m} min" if m < 60 else         f"{m // 60} h {m % 60} min" if m < 24 * 60 else f"{m // 1440} d {m // 60 % 24} h"


def stored_card(order_id: int, compartment: int) -> dict:
    return {"title": f"📥 Compartment {compartment} occupied", "description": "Parcel delivered", "color": BLUE,
            "fields": [_field("Order", f"#{order_id}"), _field("Compartment", compartment)]}


def freed_card(order_id: int, compartment: int, seconds: float, by_admin: bool) -> dict:
    return {"title": f"📤 Compartment {compartment} freed",
            "description": "Taken out by an admin" if by_admin else "Picked up", "color": AMBER if by_admin else GREEN,
            "fields": [_field("Order", f"#{order_id}"), _field("Compartment", compartment),
                       _field("Time inside", duration(seconds))]}


def device_card(dev: str, online: bool) -> dict:
    return {"title": f"{'🟢' if online else '🔴'} {DEVICES.get(dev, dev)} {'online' if online else 'offline'}",
            "color": GREEN if online else RED}


def dm_card(title: str, body: str | None, link: str | None) -> dict:
    card = {"title": title[:256], "color": BLURPLE}
    if link:
        card["url"] = link
    if desc := "\n\n".join(x for x in (body, link and f"[Open link]({link})") if x):
        card["description"] = desc
    return card


def channel(kind: str, card: dict):
    """Post to the log or alert channel. Detached and best effort: Discord never blocks a door action.
    ponytail: no queue, a burst past Discord's rate limit loses messages after 3 tries."""
    cid = {"log": settings.DISCORD_LOG_CHANNEL_ID, "alert": settings.DISCORD_ALERT_CHANNEL_ID}[kind]
    if settings.DISCORD_BOT_TOKEN and cid:
        t = asyncio.create_task(_post(cid, card))
        _tasks.add(t)
        t.add_done_callback(_tasks.discard)


async def send_test() -> dict[str, str]:
    """Admin health page button: post to both channels now and report what Discord said."""
    out = {}
    for kind, cid in (("log", settings.DISCORD_LOG_CHANNEL_ID), ("alert", settings.DISCORD_ALERT_CHANNEL_ID)):
        if not (settings.DISCORD_BOT_TOKEN and cid):
            out[kind] = "not_configured"
            continue
        err = await _post(cid, {"title": "✅ Test card", "color": GREEN,
                                "description": f"Sent from the locker admin page: the {kind} channel works."})
        out[kind] = "sent" if err is None else f"failed: {err}"
    return out


def _message(card: dict) -> dict:
    """Discord shows the timestamp in each reader's own time zone."""
    stamp = datetime.now(timezone.utc).isoformat()
    return {"embeds": [{**card, "timestamp": stamp}], "allowed_mentions": {"parse": []}}


async def _post(channel_id: str, card: dict) -> str | None:
    """Returns None when sent, else the last error. Needs the bot's Embed Links permission in the channel."""
    err = "rate limited"
    headers = {"Authorization": f"Bot {settings.DISCORD_BOT_TOKEN}"}
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(base_url="https://discord.com/api", headers=headers, timeout=10) as h:
                r = await h.post(f"/channels/{channel_id}/messages", json=_message(card))
            if r.status_code == 429:
                await asyncio.sleep(float(r.json().get("retry_after", 2)))
                continue
            r.raise_for_status()
            return None
        except httpx.HTTPError as e:
            err = f"{r.status_code} {r.text[:120]}" if isinstance(e, httpx.HTTPStatusError) else str(e)[:120]
            log.warning("discord channel post failed: %s", err)
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code < 500:
                return err   # bad token, missing permission, unknown channel: retrying won't help
            await asyncio.sleep(2 ** attempt)
    return err


async def _discord_dm(notification_id, discord_id, title, body, link):
    # A Discord failure never blocks a door action: this runs detached, 3 tries, result recorded on the row.
    msg = _message(dm_card(title, body, link))
    headers = {"Authorization": f"Bot {settings.DISCORD_BOT_TOKEN}"}
    err = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(base_url="https://discord.com/api", headers=headers, timeout=10) as h:
                ch = (await h.post("/users/@me/channels", json={"recipient_id": discord_id})).raise_for_status()
                (await h.post(f"/channels/{ch.json()['id']}/messages", json=msg)).raise_for_status()
            await db.execute("UPDATE notifications SET discord_sent_at = now(), discord_error = NULL WHERE id = $1",
                             notification_id)
            return
        except Exception as e:
            err = str(e)[:200]
            await asyncio.sleep(2 ** attempt)
    log.warning("discord dm failed: %s", err)
    await db.execute("UPDATE notifications SET discord_error = $2 WHERE id = $1", notification_id, err)


def _on(_c, _pid, _ch, payload):
    n = json.loads(payload)
    sse.push(f"user:{n['user_id']}", "notification", n)


async def listen():
    """API side: forward pg_notify('notification') to SSE. Keeps one dedicated connection."""
    conn = await db.pool.acquire()
    await conn.add_listener("notification", _on)
    return conn


async def unlisten(conn):
    await conn.remove_listener("notification", _on)
    await db.pool.release(conn)
