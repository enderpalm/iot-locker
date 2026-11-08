"""In-process fan-out to SSE clients. Channels: user:<id>, order:<id>, admin."""
import asyncio
from collections import defaultdict

from fastapi.sse import ServerSentEvent

_subs: dict[str, set[asyncio.Queue]] = defaultdict(set)


def push(channel: str, event: str, data: dict):
    for q in list(_subs.get(channel, ())):
        q.put_nowait((event, data))


async def stream(*channels: str, until=None, first=None):
    """Yield ServerSentEvents from the channels. `until(event, data)` -> True ends the stream.
    `first` = (event, data) to send straight after subscribing, for a client that connected late."""
    q = asyncio.Queue()
    for c in channels:
        _subs[c].add(q)
    try:
        if first:
            yield ServerSentEvent(event=first[0], data=first[1])
            if until and until(*first):
                return
        while True:
            event, data = await q.get()
            yield ServerSentEvent(event=event, data=data)
            if until and until(event, data):
                return
    finally:
        for c in channels:
            _subs[c].discard(q)
