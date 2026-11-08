from app.notify import RED, alert_card, device_card, dm_card, duration, freed_card, stored_card


def test_channel_cards_use_ids_only():
    a = alert_card({"type": "forced_door", "door": "c1_out", "detail": "latch locked"})
    assert a["title"] == "🚨 Door forced open" and a["description"] == "latch locked" and a["color"] == RED
    assert a["fields"] == [{"name": "Door", "value": "`c1_out`", "inline": True}]
    assert alert_card({"type": "bad_codes", "door": None}) == {"title": "🚨 Repeated wrong codes", "color": RED}
    s = stored_card(7, 2)
    assert s["title"] == "📥 Compartment 2 occupied" and {"name": "Order", "value": "#7", "inline": True} in s["fields"]
    f = freed_card(7, 2, 3 * 3600 + 12 * 60 + 5, False)
    assert f["description"] == "Picked up" and {"name": "Time inside", "value": "3 h 12 min", "inline": True} in f["fields"]
    assert freed_card(7, 2, 31 * 3600, True)["description"] == "Taken out by an admin"
    assert device_card("node", False) == {"title": "🔴 Sensor node offline", "color": RED}
    assert dm_card("Hi", None, "https://x/pickup/t") == {"title": "Hi", "url": "https://x/pickup/t",
                                                         "description": "[Open link](https://x/pickup/t)", "color": 0x5865F2}


def test_duration():
    assert duration(30) == "under a minute"
    assert duration(45 * 60) == "45 min"
    assert duration(24 * 3600) == "1 d 0 h"


def test_channel_post_retries_after_rate_limit(monkeypatch):
    import asyncio
    import json

    import httpx

    from app import notify, settings

    sent = []

    def discord(req):
        sent.append((req.url.path, req.headers["authorization"], json.loads(req.content)["embeds"][0]["title"]))
        return httpx.Response(429, json={"retry_after": 0}) if len(sent) == 1 else httpx.Response(200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(notify.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(discord), **kw))
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "t")
    monkeypatch.setattr(settings, "DISCORD_ALERT_CHANNEL_ID", "42")

    async def run():
        notify.channel("alert", {"title": "x"})
        await asyncio.gather(*notify._tasks)
    asyncio.run(run())
    assert sent == [("/api/channels/42/messages", "Bot t", "x")] * 2   # 429 once, then sent
