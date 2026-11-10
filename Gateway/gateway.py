"""Pi gateway: the locker's face-recognition client. It only talks MQTT (TLS, to the broker next to the
backend in the cloud), plus two outgoing HTTPS calls: downloading enrollment photos from the API, and
sending one already-matched frame to the liveness service. Nothing connects in to the Pi.

Topics (docs/mqtt-topics.md):
  publishes  locker/gateway/status (retained, last will), face, enroll/progress, locker/alert/face_failures
             (presence and light come from hardware.py)
  subscribes locker/gateway/waiting (retained), feedback, enroll/cmd
The ESP32 sensor node talks I2C to the Pi only; node.py publishes locker/node/* for it and takes locker/node/cmd.
Run: uv run --env-file .env python gateway.py"""
import asyncio
import json
import logging
import math
import os
import ssl
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import aiomqtt
import httpx

e = os.environ.get
MQTT_HOST = e("MQTT_HOST", "localhost")
MQTT_PORT = int(e("MQTT_PORT", "8883"))
MQTT_USER = e("MQTT_USER", "gateway")
MQTT_PASSWORD = e("MQTT_PASSWORD", "")
MQTT_TLS = e("MQTT_TLS", "1") == "1"
MQTT_CAFILE = e("MQTT_CAFILE") or None        # only for a self-signed broker cert
LIVENESS_URL = e("LIVENESS_URL", "")
MATCH_THRESHOLD = float(e("MATCH_THRESHOLD", "0.6"))   # tune with the real face model
MAX_ATTEMPTS = 3
PAUSE_S = 30
EMBEDDINGS_FILE = Path(e("EMBEDDINGS_FILE", "embeddings.json"))
FAKE_EMBED = e("FAKE_EMBED") == "1"           # test the plumbing without a face model

T = "locker/gateway"
log = logging.getLogger("gateway")


# ---- pure decision (tested in tests/test_decide.py) -------------------------
def cosine(a: list[float], b: list[float]) -> float:
    na, nb = math.hypot(*a), math.hypot(*b)
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def decide(emb: list[float], waiting_ids: set[int], known: dict[int, list[list[float]]],
           threshold: float) -> tuple[int | None, float, bool, int]:
    """Compare only against owners of waiting parcels. Returns (best_user_id, score, match, compared)."""
    best, score, compared = None, 0.0, 0
    for uid in waiting_ids:
        if uid in known:
            compared += 1
        for k in known.get(uid, []):
            s = cosine(emb, k)
            if s > score:
                best, score = uid, s
    return best, round(score, 4), best is not None and score >= threshold, compared


# ---- face model and liveness: the face teammate's part ----------------------
def embed(image_b64: str) -> list[float] | None:
    """Embedding of the one face in the image, or None if no face is found.
    ponytail: face model not wired yet; FAKE_EMBED=1 returns a fixed vector so the MQTT/HTTP plumbing can be tested."""
    if FAKE_EMBED:
        return [1.0, 0.0, 0.0]
    raise NotImplementedError("wire the face model into embed()")


async def check_liveness(frame_b64: str) -> dict:
    """ponytail: the liveness service and its request/response format are still open (mqtt-topics.md §7).
    This assumes POST {image} -> {live: bool, score}. Any HTTP failure counts as `unavailable` (unlock refused)."""
    if not LIVENESS_URL:
        return {"result": "unavailable"}
    t = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=5) as h:
            r = (await h.post(LIVENESS_URL, json={"image": frame_b64})).raise_for_status().json()
    except (httpx.HTTPError, ValueError):
        return {"result": "unavailable"}
    return {"result": "pass" if r.get("live") else "fail", "score": r.get("score"),
            "latency_ms": int((time.monotonic() - t) * 1000)}


# ---- state ------------------------------------------------------------------
def load_known() -> dict[int, list[list[float]]]:
    if not EMBEDDINGS_FILE.exists():
        return {}
    return {int(k): v for k, v in json.loads(EMBEDDINGS_FILE.read_text()).items()}


class Gateway:
    def __init__(self):
        self.client: aiomqtt.Client | None = None
        self.waiting: set[int] = set()
        self.known = load_known()
        self.deleted_at: dict[int, float] = {}   # user_id -> monotonic time of the last delete (not persisted)
        self.attempt_no = 0
        self.paused_until = 0.0
        self.node = None                         # node.Node when NODE_I2C_ADDR is set

    def save(self):
        EMBEDDINGS_FILE.write_text(json.dumps(self.known))

    async def pub(self, topic: str, payload: dict, retain=False, qos=1):
        payload.setdefault("ts", datetime.now(UTC).isoformat())
        await self.client.publish(topic, json.dumps(payload), qos=qos, retain=retain)

    # -- incoming --
    async def on_message(self, topic: str, m: dict):
        if topic == "locker/node/cmd" and self.node:
            await self.node.on_cmd(self, m)
        elif topic == f"{T}/waiting":
            self.waiting = {w["user_id"] for w in m.get("waiting", [])}
            log.info("waiting owners: %s", sorted(self.waiting))   # empty = camera can sleep
        elif topic == f"{T}/feedback":
            log.info("feedback: %s", m.get("result"))   # ponytail: drive the LED pattern here
        elif topic == f"{T}/enroll/cmd":
            if m.get("cmd") == "fetch":
                asyncio.create_task(self.enroll_fetch(m))   # don't block the message loop on HTTP
            elif m.get("cmd") == "delete":
                uid = m["user_id"]
                self.known.pop(uid, None)
                self.deleted_at[uid] = time.monotonic()
                self.save()
                log.info("deleted embeddings for %s", uid)
            elif m.get("cmd") == "capture":   # ponytail: Pi-camera enrollment not built yet
                await self.progress(m, "failed", reason="not_built")

    async def progress(self, m: dict, state: str, stored=None, reason=None):
        await self.pub(f"{T}/enroll/progress", {"request_id": m["request_id"], "user_id": m["user_id"],
                                               "state": state, "stored": stored, "reason": reason})

    async def enroll_fetch(self, m: dict):
        """Download the photos once, keep only embeddings, never the photos."""
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=20) as h:
                photos = (await h.get(m["url"])).raise_for_status().json()["photos"]
        except (httpx.HTTPError, ValueError, KeyError):
            return await self.progress(m, "failed", reason="fetch_failed")
        embs = [v for v in map(embed, photos) if v]
        del photos
        if not embs:
            return await self.progress(m, "failed", stored=0, reason="no_face_found")
        if self.deleted_at.get(m["user_id"], 0.0) > started:   # a later delete wins over this in-flight fetch
            return await self.progress(m, "failed", stored=0, reason="deleted")
        self.known[m["user_id"]] = embs
        self.save()
        await self.progress(m, "done", stored=len(embs))

    # -- face pickup: hardware.sense_loop() calls this per frame; True means the session is over --
    async def attempt(self, frame_b64: str) -> bool | None:
        if not self.waiting or time.monotonic() < self.paused_until:
            return
        emb = embed(frame_b64)
        if emb is None:
            return
        self.attempt_no += 1
        best, score, match, compared = decide(emb, self.waiting, self.known, MATCH_THRESHOLD)
        liveness = await check_liveness(frame_b64) if match else {"result": "skipped"}
        ok = match and liveness["result"] == "pass"
        final = ok or self.attempt_no >= MAX_ATTEMPTS
        await self.pub(f"{T}/face", {"attempt_id": str(uuid.uuid4()), "attempt": self.attempt_no,
                                     "compared": compared, "best_user_id": best, "score": score, "match": match,
                                     "liveness": liveness, "final": final})
        if liveness["result"] == "unavailable":
            await self.pub("locker/alert/liveness_unavailable", {"type": "liveness_unavailable", "door": None,
                                                                 "detail": "liveness service unreachable"})
        if final and not ok:
            await self.pub("locker/alert/face_failures", {"type": "face_failures", "door": None,
                                                          "detail": f"{MAX_ATTEMPTS} failed attempts, use the link"})
            self.paused_until = time.monotonic() + PAUSE_S
        if final:
            self.attempt_no = 0
        return final

    # -- connection --
    async def run(self):
        tls = ssl.create_default_context(cafile=MQTT_CAFILE) if MQTT_TLS else None
        will = aiomqtt.Will(f"{T}/status", json.dumps({"online": False}), qos=1, retain=True)
        while True:
            try:
                # ponytail: persistent session, so the broker queues QoS 1 enroll/cmd while the Pi is offline
                # and delivers it on reconnect. Stale fetch commands also arrive, and fail harmlessly with
                # fetch_failed (their one-time link has expired). If the session is ever lost, upgrade to a
                # retained enrolled-users list.
                async with aiomqtt.Client(MQTT_HOST, MQTT_PORT, identifier="gateway", username=MQTT_USER,
                                          password=MQTT_PASSWORD or None, will=will, tls_context=tls,
                                          clean_session=False) as c:
                    self.client = c
                    for t in ("waiting", "feedback", "enroll/cmd"):
                        await c.subscribe(f"{T}/{t}", qos=1)
                    if self.node:
                        # ponytail: QoS 0 so the persistent session never queues an unlock while the Pi is
                        # offline (a replayed unlock would open a door with nobody there). node.cmd_fresh()
                        # drops anything late that still gets through.
                        await c.subscribe("locker/node/cmd", qos=0)
                    # ponytail: camera/liveness health are reported as configured, not probed
                    await self.pub(f"{T}/status", {"online": True, "fw": "0.1.0",
                                                   "camera": "ok" if FAKE_EMBED else "down",
                                                   "liveness_service": "ok" if LIVENESS_URL else "down"},
                                   retain=True)
                    if self.node:
                        await self.node.announce(self)
                    log.info("connected to %s:%s", MQTT_HOST, MQTT_PORT)
                    async for msg in c.messages:
                        try:
                            await self.on_message(str(msg.topic), json.loads(msg.payload))
                        except Exception:
                            log.exception("handling %s failed", msg.topic)
            except aiomqtt.MqttError as err:
                self.client = None
                log.warning("mqtt down (%s), retrying in 3 s", err)
                await asyncio.sleep(3)


async def main():
    from hardware import sense_loop
    from node import Node, open_node
    gw = Gateway()
    jobs = [gw.run(), sense_loop(gw)]
    if link := open_node():
        gw.node = Node(link)
        jobs.append(gw.node.loop(gw))
    await asyncio.gather(*jobs)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
