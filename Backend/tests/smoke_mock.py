"""End-to-end check against a running MOCK_MODE API on a freshly seeded DB.
    docker compose down -v && docker compose up -d db
    uv run --env-file .env uvicorn app.main:app --port 9000
    uv run python tests/smoke_mock.py http://localhost:9000
Not collected by pytest on purpose (needs the server)."""
import json
import secrets
import sys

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


def drop(code):
    r = c.post("/drop/lookup", json={"code": code, "session_key": secrets.token_hex(8)})
    assert r.status_code == 200, r.text
    return events(f"/drop/{r.json()['session_id']}/events", {"stored", "timeout", "full", "error"})


assert c.get("/health/mode").json() == {"mock": True}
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

# phone face enrolment: the gateway pulls the photos; a face-less set is refused; fetch links are one-time
photos = {"photos": ["aGk="] * 3}
c.post("/mock/scenario", json={"name": "enrol_phone_failed"}).raise_for_status()
r = c.post("/me/face", json=photos, headers=alice)
assert r.status_code == 422 and r.json()["error"]["code"] == "no_face_found", r.text
c.post("/mock/scenario", json={"name": "drop_ok"}).raise_for_status()
assert c.post("/me/face", json=photos, headers=alice).json()["stored"] == 3
assert c.get("/gateway/enrol/not-a-token").status_code == 410

# time travel: alice's seeded order 1 expires; late/overdue marks are set once
c.post("/mock/advance", json={"hours": 25}).raise_for_status()
assert c.get("/orders/1", headers=alice).json()["status"] == "expired"

# courier lockout: last, because it locks this IP
codes = [f"{i:03d}" for i in range(1000) if f"{i:03d}" not in (o3["code"],)][:3]
key = secrets.token_hex(8)
rs = [c.post("/drop/lookup", json={"code": x, "session_key": key}) for x in codes]
assert [r.status_code for r in rs] == [400, 400, 423], [r.text for r in rs]
assert rs[1].json()["error"]["attempts_left"] == 1 and "locked_until" in rs[2].json()["error"]
alerts = c.post("/mock/login", json={"role": "admin"})  # just proves admin seed works
assert alerts.status_code == 200
print("smoke: all checks passed")
