"""Minute job: late/overdue marks (each set once), code expiry, ban expiry."""
import asyncio
import logging

from app import db, settings, sse
from app.notify import channel, device_card, notify, summary_card

_bridge_up: bool | None = None   # last heartbeat state, to post only on a change

log = logging.getLogger("jobs")


async def run_once():
    for col, hours, ntype, title in (
        ("late_at", settings.LATE_H, "late_reminder", "Your parcel has been waiting 12 hours"),
        ("overdue_at", settings.OVERDUE_H, "overdue_notice", "Your parcel is overdue"),
    ):
        rows = await db.fetch(
            f"UPDATE orders SET {col} = now() WHERE status = 'stored' AND {col} IS NULL "
            f"AND stored_at < now() - make_interval(hours => $1) RETURNING id, user_id, compartment",
            hours)
        for o in rows:
            await notify(o["user_id"], ntype, title, f"Compartment {o['compartment']}. Please collect it.",
                         None, o["id"])
            sse.push(f"user:{o['user_id']}", "order_status", {"order_id": o["id"], "status": col[:-3]})

    for o in await db.fetch("UPDATE orders SET status = 'expired' WHERE status = 'created' "
                            "AND code_expires_at < now() RETURNING id, user_id"):
        sse.push(f"user:{o['user_id']}", "order_status", {"order_id": o["id"], "status": "expired"})

    for u in await db.fetch("UPDATE users SET status = 'active', banned_until = NULL, ban_reason = NULL "
                            "WHERE status = 'banned' AND banned_until < now() RETURNING id"):
        await notify(u["id"], "ban_lifted", "Your timeout has ended", "You can create orders again.")


async def check_bridge():
    """The bridge can't report its own death: watch its heartbeat from the API side."""
    global _bridge_up
    up = await db.fetchval("SELECT online AND last_seen > now() - interval '30 seconds' "
                           "FROM device_status WHERE device = 'bridge'")
    if _bridge_up is not None and up is not None and up != _bridge_up:
        channel("alert", device_card("bridge", up))
    _bridge_up = up


_summary_day = None   # ponytail: in memory, so a restart during SUMMARY_HOUR posts that day's summary twice


async def daily_summary():
    """Once a day at SUMMARY_HOUR (LOCKER_TZ, Postgres knows the zones): last 24 hours to the log channel."""
    global _summary_day
    t = await db.fetchrow("SELECT (now() AT TIME ZONE $1)::date AS day, extract(hour FROM now() AT TIME ZONE $1)::int "
                          "AS hour", settings.LOCKER_TZ)
    day, hour = t["day"], t["hour"]
    if hour != settings.SUMMARY_HOUR or day == _summary_day:
        return
    _summary_day = day
    s = await db.fetchrow(
        "SELECT count(*) FILTER (WHERE stored_at > now() - interval '1 day') AS delivered, "
        "count(*) FILTER (WHERE status = 'collected' AND collected_at > now() - interval '1 day') AS picked_up, "
        "count(*) FILTER (WHERE status = 'removed_by_admin' AND collected_at > now() - interval '1 day') AS taken_out, "
        "avg(extract(epoch FROM collected_at - stored_at)) FILTER (WHERE collected_at > now() - interval '1 day') "
        "AS avg_secs, count(*) FILTER (WHERE status = 'stored' AND overdue_at IS NOT NULL) AS overdue, "
        "(SELECT count(*) FROM alerts WHERE created_at > now() - interval '1 day') AS alerts FROM orders")
    channel("log", summary_card(s))


async def loop():
    while True:
        try:
            await run_once()
            await check_bridge()
            await daily_summary()
        except Exception:
            log.exception("minute job failed")
        await asyncio.sleep(60)
