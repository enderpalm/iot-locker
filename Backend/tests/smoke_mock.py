"""End-to-end check against a running MOCK_MODE API on a freshly seeded DB.
    docker compose down -v && docker compose up -d db
    uv run --env-file .env uvicorn app.main:app --port 9000
    uv run python tests/smoke_mock.py http://localhost:9000
Not collected by pytest on purpose (needs the server)."""
import json
import secrets
import sys
import time

import httpx

API = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:9000") + "/api"
c = httpx.Client(base_url=API, timeout=10)


def login(role, user=None):
    r = c.post("/mock/login", json={"role": role, "user": user}).raise_for_status().json()
    return {"Authorization": f"Bearer {r.get('token') or r.get('pending')}"}


def events(path, end):
    seen = []
    with c.stream("GET", path, timeout=40) as r:
        assert r.status_code == 200, r.status_code
        ev = None
        for line in r.iter_lines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:") and ev:
                seen.append((ev, json.loads(line[5:])))
                if ev in end:
                    return seen
    return seen


def wait_for(ok, what, seconds=30):
    for _ in range(seconds * 4):
        if ok():
            return
        time.sleep(0.25)
    raise AssertionError(f"timed out waiting for {what}")


def drop(code):
    r = c.post("/drop/lookup", json={"code": code, "session_key": secrets.token_hex(8)})
    assert r.status_code == 200, r.text
    return events(f"/drop/{r.json()['session_id']}/events", {"stored", "timeout", "full", "error"})


assert c.get("/health/mode").json() == {"mock": True, "demo": True}
alice = login("recipient", "alice")
assert c.get("/me", headers=alice).json()["first_name"] == "Alice"

# drop
o = c.post("/orders", json={"delivery_app": "Grab", "note": "front door"}, headers=alice).json()
assert len(o["code"]) == 3, o
seen = drop(o["code"])
print("drop:", [e for e, _ in seen])
assert [e for e, _ in seen][0] == "compartment_assigned" and seen[-1][0] == "stored", seen

# notification with pickup link, then pickup by link
n = c.get("/notifications", headers=alice).json()
stored = next(i for i in n["items"] if i["type"] == "parcel_stored" and i["order_id"] == o["id"])
token = stored["link"].rsplit("/", 1)[1]
info = c.get(f"/pickup/{token}").json()
assert info["order_id"] == o["id"], info
assert c.post(f"/pickup/{token}/unlock").status_code == 202
seen = events(f"/pickup/{token}/events", {"collected", "error"})
print("pickup:", [e for e, _ in seen])
assert seen[-1][0] == "collected", seen
assert c.get(f"/pickup/{token}").status_code == 410
assert c.get(f"/orders/{o['id']}", headers=alice).json()["collected_method"] == "link"

# cancel
o2 = c.post("/orders", json={"delivery_app": "Other app"}, headers=alice).json()
r = c.post(f"/orders/{o2['id']}/cancel", headers=alice).json()
assert r["status"] == "cancelled" and r["code"] is None, r

# banned user cannot order; user with a waiting parcel cannot delete the account
bob = login("recipient", "bob")
r = c.post("/orders", json={"delivery_app": "Grab"}, headers=bob)
assert r.status_code == 403 and r.json()["error"]["code"] == "banned", r.text
carol = login("recipient", "carol")
r = c.delete("/me", headers=carol)
assert r.status_code == 409 and r.json()["error"]["code"] == "parcel_waiting", r.text

# locker full
c.post("/mock/scenario", json={"name": "locker_full"}).raise_for_status()
o3 = c.post("/orders", json={"delivery_app": "Kerry"}, headers=alice).json()
assert drop(o3["code"])[-1][0] == "full"
c.post("/mock/scenario", json={"name": "drop_ok"}).raise_for_status()

# invite
pending = login("pending")
assert c.get("/invite/mock-invite-token").json()["valid"] is True
body = {"first_name": " Dee ", "last_name": "New", "consent": True, "photos": ["aGk="] * 3}
r = c.post("/invite/mock-invite-token/accept", json=body | {"consent": False}, headers=pending)
assert r.status_code == 422 and r.json()["error"]["code"] == "consent_required", r.text   # photos need consent
r = c.post("/invite/mock-invite-token/accept", json=body, headers=pending)
assert r.status_code == 201 and r.json()["user"]["face_enrolled"] and r.json()["user"]["first_name"] == "Dee", r.text
assert c.post("/invite/mock-invite-token/accept", json=body, headers=login("pending")).status_code == 410

# phone face enrollment: the gateway pulls the photos; a face-less set is refused; fetch links are one-time
photos = {"photos": ["aGk="] * 3}
c.post("/mock/scenario", json={"name": "enroll_phone_failed"}).raise_for_status()
r = c.post("/me/face", json=photos, headers=alice)
assert r.status_code == 422 and r.json()["error"]["code"] == "no_face_found", r.text
c.post("/mock/scenario", json={"name": "drop_ok"}).raise_for_status()
assert c.post("/me/face", json=photos, headers=alice).json()["stored"] == 3
assert c.get("/gateway/enroll/not-a-token").status_code == 410

# ---- admin ----
admin, sup = login("admin"), login("superadmin")   # dana (2), sam (1)
assert c.get("/admin/overview", headers=alice).status_code == 403
ov = c.get("/admin/overview", headers=admin).json()
assert ov["counts"]["overdue"] == 1 and len(ov["compartments"]) == 2, ov
assert [o["id"] for o in c.get("/admin/overdue", headers=admin).json()["items"]] == [7]
for rng in ("1h", "6h", "24h", "7d", "30d"):
    d = c.get(f"/admin/dashboard?range={rng}", headers=admin).json()
    assert len(d["compartments"]) == 2 and "weight" in d and "pickup_method" in d, d
    assert "face" in d and "face_stats" in d and "failed_face" not in d, d
assert c.get("/admin/dashboard?range=1y", headers=admin).json()["error"]["code"] == "bad_range"
assert c.get("/admin/dashboard", headers=alice).status_code == 403
dbo = c.get("/admin/db", headers=admin).json()
assert sorted(h["name"] for h in dbo["hypertables"]) == ["events", "face_attempts", "telemetry_doors", "telemetry_env",
                                                         "telemetry_weight"], dbo
assert next(h for h in dbo["hypertables"] if h["name"] == "events")["rows"] > 0, dbo
assert [a["view_name"] for a in dbo["aggregates"]] == ["weight_1min"], dbo
dbt = c.get("/admin/db/face_attempts?range=24h", headers=admin).json()
assert "fps" in dbt["columns"] and dbt["table"] == "face_attempts", dbt
assert c.get("/admin/db/users", headers=admin).status_code == 422
assert c.get("/admin/db/events?range=1y", headers=admin).json()["error"]["code"] == "bad_range"
assert c.get("/admin/db", headers=alice).status_code == 403
assert c.get("/admin/db/events", headers=alice).status_code == 403
users = {u["id"]: u for u in c.get("/admin/users", headers=admin).json()["items"]}
assert users[6]["waiting_parcels"] == 1 and users[6]["overdue_count"] == 1, users[6]

# roles: any admin promotes, only the superadmin demotes, nobody touches the superadmin
assert c.patch("/admin/users/4/role", json={"role": "admin"}, headers=admin).json()["role"] == "admin"
assert c.patch("/admin/users/4/role", json={"role": "recipient"}, headers=admin).status_code == 403
assert c.patch("/admin/users/4/role", json={"role": "recipient"}, headers=sup).json()["role"] == "recipient"
assert c.patch("/admin/users/1/role", json={"role": "admin"}, headers=sup).status_code == 403

# warning, timeout and lift (admins can't act on other admins)
assert c.post("/admin/users/6/warnings", json={"order_id": 7, "reason": "Please collect"}, headers=admin).status_code == 201
assert any(n["type"] == "warning" and n["body"] == "Please collect"
           for n in c.get("/notifications", headers=carol).json()["items"])
assert c.post("/admin/users/5/warnings", json={"order_id": 1, "reason": "x"}, headers=admin).status_code == 422
assert c.post("/admin/users/3/timeout", json={"hours": 2}, headers=admin).status_code == 403
assert c.post("/admin/users/4/timeout", json={"hours": 2, "reason": "test"}, headers=admin).status_code == 201
assert c.post("/orders", json={"delivery_app": "Grab"}, headers=alice).status_code == 403
assert c.delete("/admin/users/4/timeout", headers=admin).status_code == 204
assert c.delete("/admin/users/4/timeout", headers=admin).status_code == 409
o4 = c.post("/orders", json={"delivery_app": "Grab"}, headers=alice)
assert o4.status_code == 201, o4.text

# alerts
opened = c.get("/admin/alerts?open=true", headers=admin).json()["items"]
assert c.post(f"/admin/alerts/{opened[0]['id']}/ack", headers=admin).json()["acked_by"] == 2
assert len(c.get("/admin/alerts?open=true", headers=admin).json()["items"]) == len(opened) - 1
c.post("/mock/scenario", json={"name": "forced_door"}).raise_for_status()   # at least one more open alert
wait_for(lambda: any(a["type"] == "forced_door" and not a["acked_at"]
                     for a in c.get("/admin/alerts?open=true", headers=admin).json()["items"]), "forced_door alert")
assert c.post("/admin/alerts/ack-all", headers=admin).json()["acked"] >= 1
assert c.get("/admin/alerts?open=true", headers=admin).json()["items"] == []

# invites: the link works until revoked
inv = c.post("/admin/invites", headers=admin).json()
raw = inv["link"].rsplit("/", 1)[1]
assert c.get(f"/invite/{raw}").json()["valid"] is True
assert c.delete(f"/admin/invites/{inv['id']}", headers=admin).status_code == 204
assert c.get(f"/invite/{raw}").json()["valid"] is False
assert c.delete(f"/admin/invites/{inv['id']}", headers=admin).status_code == 404

# health
h = {i["name"]: i["status"] for i in c.get("/admin/health", headers=admin).json()["items"]}
assert h["Bridge"] == h["Sensor node"] == h["Gateway"] == h["Camera"] == h["Database"] == "ok", h

# Pi-camera enrollment for bob (not enrolled yet): progress, then done
rid = c.post("/admin/users/5/face/capture", headers=admin).json()["request_id"]
seen = events(f"/admin/users/5/face/capture/{rid}/events?access_token={admin['Authorization'][7:]}",
              {"done", "failed"})
print("capture:", [e for e, _ in seen])
assert seen[-1][0] == "done" and seen[-1][1]["stored"] == 5, seen
assert {u["id"]: u for u in c.get("/admin/users", headers=admin).json()["items"]}[5]["face_enrolled"]
assert c.delete("/admin/users/5/face", headers=admin).status_code == 204

# takeout: only overdue parcels; carol's order 7 leaves the locker, then carol can be deleted
assert c.post("/admin/orders/1/takeout", headers=admin).status_code == 409
assert c.post("/admin/orders/7/takeout", headers=admin).status_code == 202
for _ in range(40):
    if c.get("/admin/orders?user_id=6", headers=admin).json()["items"][0]["status"] == "removed_by_admin":
        break
    time.sleep(0.25)
else:
    raise AssertionError("takeout did not finish")
assert c.delete("/admin/users/2", headers=admin).status_code == 403
assert c.delete("/admin/users/6", headers=admin).status_code == 204
assert 6 not in {u["id"] for u in c.get("/admin/users", headers=admin).json()["items"]}

# time travel: alice's seeded order 1 expires; late/overdue marks are set once
c.post("/mock/advance", json={"hours": 25}).raise_for_status()
assert c.get("/orders/1", headers=alice).json()["status"] == "expired"

# wipe: superadmin only, needs the word, erases everything except the users and leaves a working locker
n_users = len(c.get("/admin/users", headers=admin).json()["items"])
assert c.post("/admin/wipe", json={"confirm": "WIPE"}, headers=admin).status_code == 403
assert c.post("/admin/wipe", json={"confirm": "yes"}, headers=sup).status_code == 422
assert c.post("/admin/wipe", json={"confirm": "WIPE"}, headers=sup).json() == {"ok": True}
assert c.get("/admin/orders", headers=admin).json()["items"] == []
assert c.get("/admin/alerts", headers=admin).json()["items"] == []
assert c.get("/admin/invites", headers=admin).json()["items"] == []
assert [x["state"] for x in c.get("/admin/overview", headers=admin).json()["compartments"]] == ["free", "free"]
after = c.get("/admin/users", headers=admin).json()["items"]
assert len(after) == n_users and all(u["status"] == "active" and u["warning_count"] == 0 for u in after), after
o5 = c.post("/orders", json={"delivery_app": "Grab"}, headers=alice).json()
assert drop(o5["code"])[-1][0] == "stored"   # the fake scales were emptied too

# face pickup: the mock gateway recognises the owner of the oldest stored parcel
assert c.post("/mock/scenario", json={"name": "pickup_face_ok"}).json() == {"face_attempt": "pass"}
for _ in range(120):   # 30 s
    if c.get(f"/orders/{o5['id']}", headers=alice).json()["status"] == "collected":
        break
    time.sleep(0.25)
else:
    raise AssertionError("face pickup did not finish")
assert c.get(f"/orders/{o5['id']}", headers=alice).json()["collected_method"] == "face"

# empty drop-off: the courier closes the door with nothing inside. The scale settles on empty, so the
# compartment is free again (not a fault) and the same code works for a second try.
c.post("/mock/scenario", json={"name": "drop_no_weight"}).raise_for_status()
o6 = c.post("/orders", json={"delivery_app": "Grab"}, headers=alice).json()
seen = drop(o6["code"])
print("empty drop:", [e for e, _ in seen])
assert seen[-1][0] == "error" and seen[-1][1]["reason"] == "no_parcel", seen
assert [x["state"] for x in c.get("/admin/overview", headers=admin).json()["compartments"]] == ["free", "free"]
c.post("/mock/scenario", json={"name": "drop_ok"}).raise_for_status()
assert drop(o6["code"])[-1][0] == "stored"

# maintenance: unlock the stored parcel's inside door. The mock takes the parcel out, so once the door is
# closed and the scale reads empty, the order goes to the front desk and its owner is told.
m = c.get("/admin/maintenance", headers=admin).json()
door = f"c{next(x for x in m['compartments'] if x['order_id'] == o6['id'])['compartment']}_in"
assert c.post(f"/admin/doors/{door}/unlock", headers=alice).status_code == 403
assert c.post(f"/admin/doors/{door}/unlock", headers=admin).status_code == 202
wait_for(lambda: c.get(f"/orders/{o6['id']}", headers=alice).json()["status"] == "removed_by_admin", "maintenance")
assert any(n["type"] == "takeout" and n["order_id"] == o6["id"]
           for n in c.get("/notifications", headers=alice).json()["items"])
m = c.get("/admin/maintenance", headers=admin).json()
assert m["log"][0]["type"] == "admin.unlock" and m["log"][0]["detail"]["door"] == door, m["log"][:1]
assert {d["door"]: d["locked"] for d in m["doors"]}[door] is True, m["doors"]   # relocked
assert c.post("/admin/compartments/2/free", json={"parcel": False}, headers=admin).status_code == 202
assert c.post("/admin/compartments/3/free", headers=admin).status_code == 422

# courier lockout: last, because it locks this IP
codes = [f"{i:03d}" for i in range(1000) if f"{i:03d}" not in (o3["code"], o4.json()["code"], o5["code"])][:3]
key = secrets.token_hex(8)
rs = [c.post("/drop/lookup", json={"code": x, "session_key": key}) for x in codes]
assert [r.status_code for r in rs] == [400, 400, 423], [r.text for r in rs]
assert rs[1].json()["error"]["attempts_left"] == 1 and "locked_until" in rs[2].json()["error"]
print("smoke: all checks passed")
