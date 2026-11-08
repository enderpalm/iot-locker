"""Minute job: late/overdue marks (each set once), code expiry, ban expiry."""
import asyncio
import logging

from app import db, settings, sse
from app.notify import notify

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


async def loop():
    while True:
        try:
            await run_once()
        except Exception:
            log.exception("minute job failed")
        await asyncio.sleep(60)
