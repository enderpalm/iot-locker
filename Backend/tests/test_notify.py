from app.notify import alert_text, device_text, duration, freed_text, stored_text


def test_channel_texts_use_ids_only():
    assert alert_text({"type": "forced_door", "door": "c1_out", "detail": "latch locked"}) ==         "🚨 **Door forced open** at `c1_out`: latch locked"
    assert alert_text({"type": "bad_codes", "door": None}) == "🚨 **Repeated wrong codes**"
    assert stored_text(7, 2) == "📥 Compartment 2 occupied: order #7 delivered"
    assert freed_text(7, 2, 3 * 3600 + 12 * 60 + 5, False) == "📤 Compartment 2 freed: order #7 picked up after 3 h 12 min"
    assert freed_text(7, 2, 31 * 3600, True).endswith("taken out by an admin after 1 d 7 h")
    assert device_text("node", False) == "🔴 Sensor node offline"


def test_duration():
    assert duration(30) == "under a minute"
    assert duration(45 * 60) == "45 min"
    assert duration(24 * 3600) == "1 d 0 h"


def test_channel_post_retries_after_rate_limit(monkeypatch):
    import asyncio

    import httpx

    from app import notify, settings

    sent = []

    def discord(req):
        sent.append((req.url.path, req.headers["authorization"]))
        return httpx.Response(429, json={"retry_after": 0}) if len(sent) == 1 else httpx.Response(200, json={})

    real = httpx.AsyncClient
    monkeypatch.setattr(notify.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(discord), **kw))
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "t")
    monkeypatch.setattr(settings, "DISCORD_ALERT_CHANNEL_ID", "42")

    async def run():
        notify.channel("alert", "x")
        await asyncio.gather(*notify._tasks)
    asyncio.run(run())
    assert sent == [("/api/channels/42/messages", "Bot t")] * 2   # 429 once, then sent
