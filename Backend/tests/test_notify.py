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


def test_bot_cards_and_presence(monkeypatch):
    from app import settings
    from app.notify import AMBER, GREEN, alert_buttons, overdue_card, presence, status_card, summary_card

    monkeypatch.setattr(settings, "FRONTEND_URL", "http://localhost:5173")
    assert [b["custom_id"] for b in alert_buttons(5)[0]["components"]] == ["ack:5"]   # no link to a local site
    monkeypatch.setattr(settings, "FRONTEND_URL", "https://vault.example")
    assert alert_buttons(5)[0]["components"][1]["url"] == "https://vault.example/admin/alerts"

    counts = {"waiting_for_courier": 1, "stored": 1, "overdue": 0, "open_alerts": 0}
    s = status_card([{"compartment": 1, "state": "free", "order_id": None},
                     {"compartment": 2, "state": "stored", "order_id": 7}],
                    [{"name": "Bridge", "status": "ok"}], counts)
    assert s["color"] == GREEN and s["fields"][1]["value"] == "📦 Holding order #7"
    assert status_card([], [{"name": "Bridge", "status": "ok"}], counts | {"open_alerts": 2})["color"] == AMBER

    assert overdue_card([])["description"] == "Nothing overdue 🎉"
    o = overdue_card([{"id": i, "compartment": 1, "hours_waiting": 30} for i in range(12)])
    assert o["title"] == "⏰ Overdue parcels (12)" and o["description"].endswith("…and 2 more on the admin page")
    assert "**#0** · compartment 1 · waiting 1 d 6 h" in o["description"]

    sm = summary_card({"delivered": 3, "picked_up": 2, "taken_out": 0, "avg_secs": None, "overdue": 1, "alerts": 0})
    assert {"name": "Average time inside", "value": "-", "inline": True} in sm["fields"]

    assert presence(1, 2, 0)["activities"][0]["name"] == "1/2 compartments free"
    p = presence(2, 2, 1)
    assert p["status"] == "dnd" and p["activities"][0]["name"] == "1 open alert"


def test_stat_channel_names():
    from app.notify import stat_names
    assert stat_names([{"compartment": 1, "state": "stored"}, {"compartment": 2, "state": "free"}]) == [
        "📦 Vault Occupied: 1/2", "🔴 Compartment 1: Occupied", "🟢 Compartment 2: Available"]
    assert stat_names([{"compartment": 1, "state": "fault"}, {"compartment": 2, "state": "open_inside"}])[0] == \
        "📦 Vault Occupied: 2/2"


def test_top_order_puts_the_status_category_first():
    from app.discord_bot import top_order
    chans = [{"id": "10", "type": 4, "position": 0}, {"id": "20", "type": 4, "position": 0},
             {"id": "30", "type": 4, "position": 1}, {"id": "5", "type": 0, "position": 0}]
    assert top_order(chans, "10") is None                       # already first (tie broken by id)
    assert top_order(chans, "30") == [{"id": "30", "position": 0}, {"id": "10", "position": 1},
                                      {"id": "20", "position": 2}]


def test_after_hours_motion_has_a_title():
    assert alert_card({"type": "after_hours_motion", "door": None})["title"] == "🚨 Motion after hours"


def test_every_titled_alert_type_is_allowed_by_the_schema():
    import re
    from pathlib import Path
    from app.notify import ALERTS
    sql = Path(__file__).parent.parent.joinpath("schema.sql").read_text(encoding="utf-8")
    check = re.search(r"CREATE TABLE alerts \(.*?CHECK \(type IN \((.*?)\)\)", sql, re.S).group(1)
    allowed = set(re.findall(r"'(\w+)'", check))
    assert set(ALERTS) <= allowed, set(ALERTS) - allowed   # else the bridge's INSERT fails and the alert is lost
