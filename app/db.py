import json

import asyncpg

from app import settings

pool: asyncpg.Pool | None = None


async def _init(conn):
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def connect():
    global pool
    pool = await asyncpg.create_pool(settings.DATABASE_URL, init=_init, min_size=1, max_size=10)


async def close():
    if pool:
        await pool.close()


async def fetch(sql, *args):
    return [dict(r) for r in await pool.fetch(sql, *args)]


async def fetchrow(sql, *args):
    r = await pool.fetchrow(sql, *args)
    return dict(r) if r else None


async def fetchval(sql, *args):
    return await pool.fetchval(sql, *args)


async def execute(sql, *args):
    return await pool.execute(sql, *args)
