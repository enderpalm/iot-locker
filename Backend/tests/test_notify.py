from app.notify import admin_text, alert_text, device_text, order_text


def test_channel_texts_use_ids_only():
    assert alert_text({"type": "forced_door", "door": "c1_out", "detail": "latch locked"}) == \
        "🚨 **Door forced open** at `c1_out`: latch locked"
    assert alert_text({"type": "bad_codes", "door": None}) == "🚨 **Repeated wrong codes**"
    assert order_text({"order_id": 7, "status": "removed_by_admin", "user_id": 6, "compartment": 2}) == \
        "📦 Order #7 removed by admin (user #6, compartment 2)"
    assert admin_text("admin.timeout", 2, None, user_id=4, hours=2) == "🛠️ Admin #2: timeout, user #4, hours 2"
    assert admin_text("admin.takeout", 2, 7) == "🛠️ Admin #2: takeout, order #7"
    assert device_text("node", False) == "🔴 Sensor node offline"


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
