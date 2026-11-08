"""Discord gateway: keeps the bot online with a live status line, and answers the /status and /overdue
slash commands and the Acknowledge button on alert cards. Runs in the API process when DISCORD_BOT_TOKEN is set.
Channel posts and DMs don't need this: they go through notify.py over plain HTTPS."""
import asyncio
import json
import logging

import httpx
from websockets.asyncio.client import connect

from app import db, settings, sse
from app.notify import overdue_card, presence, stat_names, status_card

log = logging.getLogger("discord")
GATEWAY = "wss://gateway.discord.gg/?v=10&encoding=json"
connected = False   # shown on the admin health page

# Discord itself hides these from members without Manage Server; change it per server in
# Server Settings > Integrations. Cards show order numbers and compartments only, never names.
COMMANDS = [
    {"name": "status", "description": "Compartments, devices and open alerts", "default_member_permissions": "32",
     "contexts": [0]},
    {"name": "overdue", "description": "Parcels waiting longer than 24 hours", "default_member_permissions": "32",
     "contexts": [0]},
]


async def run():
    """Reconnect forever with backoff. ponytail: a fresh login each time instead of resuming the session;
    events missed during the gap are only presence ticks and button clicks Discord already timed out."""
    global connected
    delay = 1
    while True:
        try:
            await _session()
            delay = 1
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("discord gateway dropped: %s", e)
        connected = False
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


async def _session():
    global connected
    async with connect(GATEWAY, max_size=None) as ws:
        hello = json.loads(await ws.recv())
        state = {"seq": None, "acked": True}
        tasks = [asyncio.create_task(_heartbeat(ws, hello["d"]["heartbeat_interval"] / 1000, state))]
        try:
            await ws.send(json.dumps({"op": 2, "d": {
                "token": settings.DISCORD_BOT_TOKEN, "intents": 0, "presence": await _presence(),
                "properties": {"os": "linux", "browser": "vault", "device": "vault"}}}))
            async for raw in ws:
                m = json.loads(raw)
                state["seq"] = m.get("s") or state["seq"]
                if m["op"] == 11:
                    state["acked"] = True
                elif m["op"] == 1:
                    await ws.send(json.dumps({"op": 1, "d": state["seq"]}))
                elif m["op"] in (7, 9):   # Discord asks us to reconnect
                    return
                elif m["t"] == "READY":
                    connected = True
                    log.info("discord bot online")
                    tasks.append(asyncio.create_task(_register(m["d"]["application"]["id"])))
                    tasks.append(asyncio.create_task(_presence_loop(ws)))
                    tasks.append(asyncio.create_task(_stats_loop()))
                elif m["t"] == "INTERACTION_CREATE":
                    tasks.append(asyncio.create_task(handle(m["d"])))
        finally:
            for t in tasks:
                t.cancel()


async def _heartbeat(ws, every: float, state: dict):
    while True:
        await asyncio.sleep(every)
        if not state["acked"]:   # no answer to the last beat: the connection is dead
            await ws.close()
            return
        state["acked"] = False
        await ws.send(json.dumps({"op": 1, "d": state["seq"]}))


async def _presence() -> dict:
    r = await db.fetchrow("SELECT count(*) FILTER (WHERE state = 'free') AS free, count(*) AS total, "
                          "(SELECT count(*) FROM alerts WHERE acked_at IS NULL) AS open FROM compartments")
    return presence(r["free"], r["total"], r["open"])


async def _presence_loop(ws):
    """Polls instead of hooking every state change: Discord allows few presence updates anyway."""
    last = None
    while True:
        try:
            p = await _presence()
            if p != last:
                await ws.send(json.dumps({"op": 3, "d": p}))
                last = p
        except Exception:
            log.exception("presence update failed")
        await asyncio.sleep(30)


# ---- locked status channels -------------------------------------------------------
STATS_CATEGORY = "📊 VAULT STATUS"
STAT_KEYS = ("Vault Occupied", "Compartment 1", "Compartment 2")   # how existing channels are found again
CONNECT = 1 << 20


def _bot_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url="https://discord.com/api/v10", timeout=10,
                             headers={"Authorization": f"Bot {settings.DISCORD_BOT_TOKEN}"})


async def _stats_loop():
    """Voice channels whose names show the compartments, locked so nobody can join (text channel names can't
    hold spaces or capitals). Made in the server of the log channel; needs the bot's Manage Channels permission.
    Discord allows 2 renames per channel per 10 minutes: a refused rename is simply tried again next round."""
    home = settings.DISCORD_LOG_CHANNEL_ID or settings.DISCORD_ALERT_CHANNEL_ID
    if not home:
        return
    async with _bot_http() as h:
        guild, cat, chans = None, None, None   # chans: [[channel id, name shown now], ...] in STAT_KEYS order
        while True:
            try:
                if not guild:   # retried each round, so granting View Channel later is enough
                    r = await h.get(f"/channels/{home}")
                    if r.status_code in (403, 404):
                        raise RuntimeError(f"can't read the log channel {home} ({r.status_code}): give the bot "
                                           "View Channel there, and check it is in that channel's server")
                    guild = r.raise_for_status().json()["guild_id"]
                names = stat_names(await db.fetch("SELECT compartment, state FROM v_locker_now ORDER BY compartment"))
                if not chans:
                    cat, chans = await _stat_channels(h, guild, names)
                # keep the category the first one in the server, even after someone drags another above it
                if body := top_order((await h.get(f"/guilds/{guild}/channels")).raise_for_status().json(), cat):
                    (await h.patch(f"/guilds/{guild}/channels", json=body)).raise_for_status()
                for ch, name in zip(chans, names):
                    if ch[1] == name:
                        continue
                    r = await h.patch(f"/channels/{ch[0]}", json={"name": name})
                    if r.status_code == 404:   # someone deleted it: find or make the set again next round
                        chans = None
                        break
                    if r.status_code != 429:
                        r.raise_for_status()
                        ch[1] = name
            except Exception as e:
                hint = " (give the bot's role Manage Channels)" if "403" in str(e) else ""
                log.warning("status channels: %s%s", e, hint)
            await asyncio.sleep(30)


def top_order(channels: list[dict], cat_id: str) -> list[dict] | None:
    """Positions that put category cat_id first among the server's categories, or None if it already is.
    Renumbers every category so no two share a position (Discord breaks ties by id, which looks random)."""
    cats = sorted((c for c in channels if c["type"] == 4), key=lambda c: (c["position"], int(c["id"])))
    if not cats or cats[0]["id"] == cat_id:
        return None
    order = [cat_id, *(c["id"] for c in cats if c["id"] != cat_id)]
    return [{"id": i, "position": n} for n, i in enumerate(order)]


async def _stat_channels(h: httpx.AsyncClient, guild: str, names: list[str]) -> tuple[str, list[list[str]]]:
    locked = [{"id": guild, "type": 0, "deny": str(CONNECT)}]   # the guild id is the @everyone role
    existing = (await h.get(f"/guilds/{guild}/channels")).raise_for_status().json()
    cat = next((c for c in existing if c["type"] == 4 and c["name"] == STATS_CATEGORY), None)
    if not cat:
        cat = (await h.post(f"/guilds/{guild}/channels", json={
            "name": STATS_CATEGORY, "type": 4, "position": 0, "permission_overwrites": locked})).raise_for_status().json()
    out = []
    for i, (key, name) in enumerate(zip(STAT_KEYS, names)):
        c = next((c for c in existing if c.get("parent_id") == cat["id"] and key in c["name"]), None)
        if not c:
            c = (await h.post(f"/guilds/{guild}/channels", json={
                "name": name, "type": 2, "parent_id": cat["id"], "position": i,
                "permission_overwrites": locked})).raise_for_status().json()
        out.append([c["id"], c["name"]])
    return cat["id"], out


async def _register(app_id: str):
    """Overwrite the global commands with COMMANDS. Idempotent, so it runs on every login."""
    try:
        async with httpx.AsyncClient(base_url="https://discord.com/api/v10", timeout=10,
                                     headers={"Authorization": f"Bot {settings.DISCORD_BOT_TOKEN}"}) as h:
            (await h.put(f"/applications/{app_id}/commands", json=COMMANDS)).raise_for_status()
    except Exception as e:
        log.warning("slash command registration failed: %s", e)


# ---- interactions ----------------------------------------------------------------
async def handle(d: dict):
    try:
        await _reply(d, await answer(d))
    except Exception:
        log.exception("interaction failed")
        await _reply(d, _private("Something went wrong. Try the admin page."))


async def answer(d: dict) -> dict:
    """The interaction response body for one slash command or button click."""
    from app.routes import admin   # late import: admin imports notify, which this module imports
    if d["type"] == 2:
        name = d["data"]["name"]
        if name == "status":
            o = await admin.overview(None)
            card = status_card(o["compartments"], (await admin.health(None))["items"], o["counts"])
        elif name == "overdue":
            card = overdue_card((await admin.list_overdue(None, limit=50))["items"])
        else:
            return _private("Unknown command.")
        return {"type": 4, "data": {"embeds": [card], "allowed_mentions": {"parse": []}}}

    if d["type"] == 3 and d["data"]["custom_id"].startswith("ack:"):
        alert_id = int(d["data"]["custom_id"][4:])
        who = (d.get("member") or {}).get("user") or d.get("user") or {}
        # Only a locker admin whose Discord account is linked may acknowledge, same as on the admin page.
        admin_id = await db.fetchval("SELECT id FROM users WHERE discord_id = $1 AND role IN ('admin', 'superadmin')",
                                     who.get("id"))
        if not admin_id:
            return _private("Only locker admins can acknowledge alerts. Sign in to the locker site with this "
                            "Discord account first.")
        await db.execute("UPDATE alerts SET acked_by = $2, acked_at = coalesce(acked_at, now()) WHERE id = $1",
                         alert_id, admin_id)
        sse.push("admin", "alert_acked", {"id": alert_id})
        old = d["message"]["embeds"][0]
        card = {k: old[k] for k in ("title", "description", "url", "fields", "timestamp") if k in old}
        card["color"] = 0x8B8D98   # grey = handled
        card["fields"] = [*card.get("fields", []),
                          {"name": "Acknowledged by", "value": f"<@{who['id']}>", "inline": True}]
        links = [b for row in d["message"].get("components", []) for b in row["components"] if b.get("url")]
        return {"type": 7, "data": {"embeds": [card], "allowed_mentions": {"parse": []},
                                    "components": [{"type": 1, "components": links}] if links else []}}
    return _private("This button no longer works.")


def _private(text: str) -> dict:
    return {"type": 4, "data": {"content": text, "flags": 64}}   # 64 = only the clicker sees it


async def _reply(d: dict, body: dict):
    async with httpx.AsyncClient(base_url="https://discord.com/api/v10", timeout=10) as h:
        r = await h.post(f"/interactions/{d['id']}/{d['token']}/callback", json=body)
        if r.status_code >= 400:
            log.warning("interaction reply failed: %s %s", r.status_code, r.text[:200])
