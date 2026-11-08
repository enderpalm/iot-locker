from typing import Annotated

import asyncpg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints

from app import db
from app.auth import ApiError, current_user, is_banned

router = APIRouter(prefix="/api/orders")


class OrderIn(BaseModel):
    delivery_app: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None


COLS = ("id, delivery_app, note, code, status, compartment, created_at, code_expires_at, stored_at, late_at, "
        "overdue_at, collected_at, cancelled_at, collected_method")

# Random free code among the 1000; the orders_active_code unique index settles races.
NEW_ORDER = f"""
INSERT INTO orders (user_id, delivery_app, note, code)
SELECT $1, $2, $3, c FROM (
    SELECT lpad(n::text, 3, '0') AS c FROM generate_series(0, 999) n
    WHERE NOT EXISTS (SELECT 1 FROM orders WHERE status = 'created' AND code = lpad(n::text, 3, '0'))
    ORDER BY random() LIMIT 1) free
RETURNING {COLS}"""


def public(o: dict) -> dict:
    return o | {"code": o["code"] if o["status"] == "created" else None}


def timeline(o: dict) -> list[dict]:
    steps = [("created", o["created_at"]), ("stored", o["stored_at"]), ("late", o["late_at"]),
             ("overdue", o["overdue_at"]), (o["status"], o["collected_at"]), ("cancelled", o["cancelled_at"]),
             ("expired", o["code_expires_at"] if o["status"] == "expired" else None)]
    return [{"status": s, "at": t} for s, t in steps if t]


@router.post("", status_code=201)
async def create(body: OrderIn, u=Depends(current_user)):
    if is_banned(u):
        raise ApiError(403, "banned", u["ban_reason"] or "You are timed out.", banned_until=u["banned_until"])
    for _ in range(3):
        try:
            o = await db.fetchrow(NEW_ORDER, u["id"], body.delivery_app, body.note or None)
        except asyncpg.UniqueViolationError:
            continue
        if not o:
            raise ApiError(409, "codes_exhausted", "All codes are in use right now. Try again a bit later.")
        return public(o)
    raise ApiError(409, "codes_busy", "Please try again.")


@router.get("")
async def list_orders(u=Depends(current_user)):
    return [public(o) for o in await db.fetch(
        f"SELECT {COLS} FROM orders WHERE user_id = $1 ORDER BY created_at DESC", u["id"])]


async def own(order_id: int, user_id: int) -> dict:
    o = await db.fetchrow(f"SELECT {COLS} FROM orders WHERE id = $1 AND user_id = $2", order_id, user_id)
    if not o:
        raise ApiError(404, "not_found", "Order not found.")
    return o


@router.get("/{order_id}")
async def get_order(order_id: int, u=Depends(current_user)):
    o = await own(order_id, u["id"])
    return public(o) | {"timeline": timeline(o)}


@router.post("/{order_id}/cancel")
async def cancel(order_id: int, u=Depends(current_user)):
    await own(order_id, u["id"])
    if await db.fetchval("SELECT 1 FROM drop_sessions WHERE order_id = $1 AND status = 'assigned'", order_id):
        raise ApiError(409, "drop_in_progress", "A courier is dropping this parcel right now.")
    o = await db.fetchrow(f"UPDATE orders SET status = 'cancelled', cancelled_at = now() "
                          f"WHERE id = $1 AND status = 'created' RETURNING {COLS}", order_id)
    if not o:
        raise ApiError(409, "not_cancellable", "Only orders that have not arrived yet can be cancelled.")
    return public(o)
