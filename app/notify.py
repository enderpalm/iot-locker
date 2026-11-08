"""In-app notification (always) + Discord DM (if the user allows it). Works from the API and the bridge:
the row insert fires pg_notify, and the API's listener pushes it to the user's SSE stream."""
import asyncio
import json
import logging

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


async def _discord_dm(notification_id, discord_id, title, body, link):
    # A Discord failure never blocks a door action: this runs detached, 3 tries, result recorded on the row.
    text = "\n".join(x for x in (f"**{title}**", body, link) if x)
    headers = {"Authorization": f"Bot {settings.DISCORD_BOT_TOKEN}"}
    err = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(base_url="https://discord.com/api", headers=headers, timeout=10) as h:
                ch = (await h.post("/users/@me/channels", json={"recipient_id": discord_id})).raise_for_status()
                (await h.post(f"/channels/{ch.json()['id']}/messages", json={"content": text})).raise_for_status()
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
