"""Pi gateway: single owner of all MQTT topics (locker/gateway/*, locker/node/*, locker/alert/*),
face pickup & enrollment flows, RPi sensor loop, ESP32 UART loop, and systemd watchdog (../protocol.md §2-5).
Run: uv run --env-file .env python gateway.py"""
import asyncio, contextlib, json, logging, math, os, socket, ssl, statistics, time, uuid
from collections import deque
from datetime import UTC, datetime
import httpx

import hardware, inference, node

try:
    import aiomqtt
    MqttError = aiomqtt.MqttError
except ImportError:  # pragma: no cover
    aiomqtt, MqttError = None, type("MqttError", (Exception,), {})

e = os.environ.get
MQTT_HOST, MQTT_PORT = e("MQTT_HOST", "localhost"), int(e("MQTT_PORT", "8883"))
MQTT_USER, MQTT_PASSWORD = e("MQTT_USER", "gateway"), e("MQTT_PASSWORD", "")
MQTT_TLS = e("MQTT_TLS", "1") == "1"
MQTT_CAFILE, MQTT_CERTFILE, MQTT_KEYFILE = e("MQTT_CAFILE") or None, e("MQTT_CERTFILE") or None, e("MQTT_KEYFILE") or None
MAX_ATTEMPTS, PAUSE_S = int(e("MAX_ATTEMPTS", "3")), float(e("PAUSE_S", "10"))
FW_VERSION = e("GATEWAY_FW", "0.2.0")
CONTROL_SOCK = e("CONTROL_SOCK", "/tmp/vault-gateway.sock")

T = "locker/gateway"
log = logging.getLogger("gateway")


def sd_notify(msg: str = "WATCHDOG=1") -> bool:
    """Send a notification to systemd's NOTIFY_SOCKET if running under Type=notify."""
    if not (addr := os.environ.get("NOTIFY_SOCKET")):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect("\0" + addr[1:] if addr.startswith("@") else addr)
            s.sendall(msg.encode())
        return True
    except OSError:
        return False


async def safe_pub(gw, topic: str, payload: dict, retain: bool = False, qos: int = 1):
    if gw.client is not None:
        try:
            await gw.pub(topic, payload, retain=retain, qos=qos)
        except MqttError:
            pass


# ---- MQTT gateway client & face flows ---------------------------------------
class Gateway:
    def __init__(self):
        self.client, self.node, self.matrix, self.cam, self.fill_led = None, None, None, None, None
        self.cam_lock = asyncio.Lock()
        self.waiting: set[int] = set()
        self.known = inference.load_known()
        self.deleted_at: dict[int, float] = {}
        self.attempt_no, self.paused_until = 0, 0.0
        self.present, self.lux, self.lux_dark, self.fill_on = False, None, hardware.LUX_DARK, False
        self.dist_mm: int | None = None
        self.capturing, self.camera_ok, self.cam_keep_open = False, False, False
        self.last_ai: dict = {"status": "idle", "latency_ms": 0}
        self.fps, self.last_frame_t = None, None

    def set_fill_led(self, on: bool):
        if self.fill_led is None or on == self.fill_on:
            return
        self.fill_led.on() if on else self.fill_led.off()
        self.fill_on = on

    def save(self):
        inference.save_known(self.known)

    async def pub(self, topic: str, payload: dict, retain: bool = False, qos: int = 1):
        payload.setdefault("ts", datetime.now(UTC).isoformat())
        await self.client.publish(topic, json.dumps(payload), qos=qos, retain=retain)

    async def on_message(self, topic: str, m: dict):
        if topic == "locker/node/cmd" and self.node:
            await self.node.on_cmd(self, m)
        elif topic == f"{T}/waiting":
            self.waiting = {w["user_id"] for w in m.get("waiting", [])}
            log.info("waiting owners: %s", sorted(self.waiting))
        elif topic == f"{T}/feedback":
            res, comp = m.get("result"), m.get("compartment")
            log.info("feedback: %s (compartment %s)", res, comp)
            if res == "unlocked":
                if self.matrix:
                    self.matrix.show(f"slot_{comp}" if comp in (1, 2) else "unlocked", hold_s=7.5)
                if self.node and comp in (1, 2):
                    await self.node.led(comp - 1, 3, hold_s=5)
            elif res == "denied" and self.matrix:
                self.matrix.show("denied", hold_s=4.0)
        elif topic == f"{T}/enroll/cmd":
            cmd = m.get("cmd")
            if cmd == "fetch":
                asyncio.create_task(self.enroll_fetch(m))
            elif cmd == "delete":
                uid = m["user_id"]
                self.known.pop(uid, None)
                self.deleted_at[uid] = time.monotonic()
                self.save()
                log.info("deleted embeddings for %s", uid)
            elif cmd == "capture":
                asyncio.create_task(self.enroll_capture(m))
            elif cmd == "imu_calibrate":
                if self.node and self.node.imu:
                    await asyncio.to_thread(self.node.imu.calibrate)
                await self.progress(m, "done", stored=0)

    async def progress(self, m: dict, state: str, stored=None, reason=None, **extra):
        p = {"request_id": m["request_id"], "user_id": m.get("user_id"), "state": state,
             "stored": stored, "reason": reason, **extra}
        if state == "done":
            p.setdefault("model", inference.MODEL_TAG)
        await self.pub(f"{T}/enroll/progress", p)

    async def enroll_fetch(self, m: dict):
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=20) as h:
                photos = (await h.get(m["url"])).raise_for_status().json()["photos"]
        except (httpx.HTTPError, ValueError, KeyError):
            return await self.progress(m, "failed", reason="fetch_failed")
        embs = []
        for p in photos:
            if isinstance(p, str) and p.startswith("data:") and "," in p:
                p = p.split(",", 1)[1]
            if v := await asyncio.to_thread(inference.embed, p):
                embs.append(v)
        del photos
        if not embs:
            return await self.progress(m, "failed", stored=0, reason="no_face_found")
        if self.deleted_at.get(m["user_id"], 0.0) > started:
            return await self.progress(m, "failed", stored=0, reason="deleted")
        self.known[m["user_id"]] = embs[:5]
        self.save()
        await self.progress(m, "done", stored=len(self.known[m["user_id"]]))

    async def grab_frames(self, n: int = 1, timeout_s: float = 5.0) -> list[str]:
        n = max(1, n)
        async with self.cam_lock:
            if self.cam is not None:
                out = []
                for _ in range(n):
                    try:
                        if f := await asyncio.wait_for(asyncio.to_thread(self.cam[0]), timeout=timeout_s):
                            out.append(f)
                    except Exception as err:
                        self.camera_ok = False
                        log.warning("camera capture failed (%s: %s) — check CSI ribbon", type(err).__name__, err)
                        break
                return out
            if not hardware.CAMERA:
                return []
            close, temp_fill = None, False
            try:
                if not self.fill_on and self.lux is not None and self.lux < self.lux_dark:
                    self.set_fill_led(True)
                    temp_fill = True
                grab, close = await asyncio.wait_for(asyncio.to_thread(hardware.open_camera), timeout=timeout_s)
                out = [f for _ in range(n) if (f := await asyncio.wait_for(asyncio.to_thread(grab), timeout=timeout_s))]
                self.camera_ok = bool(out)
                return out
            except Exception as err:
                self.camera_ok = False
                log.warning("camera capture failed (%s: %s) — check CSI ribbon", type(err).__name__, err)
                return []
            finally:
                if close:
                    try:
                        await asyncio.wait_for(asyncio.to_thread(close), timeout=2.0)
                    except Exception:
                        pass
                if temp_fill:
                    self.set_fill_led(False)

    async def grab_frame(self, timeout_s: float = 5.0) -> str | None:
        frames = await self.grab_frames(1, timeout_s=timeout_s)
        return frames[0] if frames else None

    async def enroll_capture(self, m: dict, grab_fn=None):
        if self.capturing or self.attempt_no > 0:
            return await self.progress(m, "failed", stored=0, reason="busy")
        if grab_fn is None and not hardware.CAMERA:
            return await self.progress(m, "failed", stored=0, reason="not_built")
        started, uid, target, close_fn = time.monotonic(), m["user_id"], max(1, min(10, int(m.get("frames", 5)))), None
        self.capturing = True
        if self.matrix:
            self.matrix.show("enroll", hold_s=15.0)
        try:
            if grab_fn is None:
                async with self.cam_lock:
                    if self.cam is not None:
                        grab_fn = self.cam[0]
                    else:
                        grab_fn, close_fn = await asyncio.to_thread(hardware.open_camera)
                        self.cam = (grab_fn, close_fn)
            embs: list[list[float]] = []
            for _ in range(target * 4):
                if len(embs) >= target:
                    break
                if self.deleted_at.get(uid, 0.0) > started:
                    return await self.progress(m, "failed", stored=0, reason="deleted")
                frame = await asyncio.to_thread(grab_fn)
                try:
                    v, lscore, _crop, hint = await asyncio.to_thread(inference.analyze, frame) if frame else (None, None, None, "look at the camera")
                except NotImplementedError:
                    return await self.progress(m, "failed", stored=0, reason="not_built")
                if not v or (lscore is not None and lscore < inference.SPOOF_REAL):
                    h = "spoof" if v else (hint or "look at the camera")
                    await self.progress(m, "capturing", step=len(embs) + 1, of=target, hint=h)
                    await asyncio.sleep(0.2)
                    continue
                embs.append(v)
                await self.progress(m, "capturing", step=len(embs), of=target, hint=None)
            if self.deleted_at.get(uid, 0.0) > started:
                return await self.progress(m, "failed", stored=0, reason="deleted")
            if not embs:
                return await self.progress(m, "failed", stored=0, reason="no_face_found")
            self.known[uid] = embs
            self.save()
            await self.progress(m, "done", stored=len(embs))
        finally:
            self.capturing = False
            if close_fn:
                async with self.cam_lock:
                    close_fn()
                    if self.cam and self.cam[1] is close_fn:
                        self.cam = None

    async def attempt(self, frame_b64: str, extra_frames: list[str] | None = None) -> bool | None:
        if not self.waiting or time.monotonic() < self.paused_until or self.capturing:
            return
        t0 = time.monotonic()
        self.fps = inference.frame_fps(self.fps, self.last_frame_t, t0)
        self.last_frame_t = t0
        try:
            emb, live_score, crop_b64, hint = await asyncio.to_thread(inference.analyze, frame_b64)
        except NotImplementedError:
            emb, live_score, crop_b64, hint = await asyncio.to_thread(inference.embed, frame_b64), None, frame_b64, None
        if emb is None:
            self.last_ai = {"status": f"rejected ({hint})", "latency_ms": int((time.monotonic() - t0) * 1000)}
            return
        if hardware.focus_too_close(hardware.LAST_LENS_DIOPTERS):
            d = hardware.LAST_LENS_DIOPTERS
            log.info("face rejected: move back (focus=%.2fD ~%.0fcm > %.1fD)", d, 100.0 / max(d, 0.01), hardware.MAX_LENS_DIOPTERS)
            self.last_ai = {"status": f"rejected (move back: {d:.1f}D)", "latency_ms": int((time.monotonic() - t0) * 1000)}
            return
        if hardware.tof_too_close(self.dist_mm):
            log.info("face rejected: move back (tof=%dmm < %dmm)", self.dist_mm, hardware.TOF_MIN_MM)
            self.last_ai = {"status": f"rejected (move back: {self.dist_mm}mm)", "latency_ms": int((time.monotonic() - t0) * 1000)}
            return
        self.attempt_no += 1
        attempt_id = str(uuid.uuid4())
        best, score, match, compared = inference.decide(emb, self.waiting, self.known, inference.MATCH_THRESHOLD)
        if match and self.matrix:
            self.matrix.show("checking")
        samples = [(live_score, crop_b64)] if live_score is not None else []
        if match and live_score is not None and inference.LIVE_FRAMES > 1:
            more = list(extra_frames) if extra_frames is not None else (
                await self.grab_frames(inference.LIVE_FRAMES - 1) if self.cam is not None else []
            )
            for ef in more[:inference.LIVE_FRAMES - 1]:
                try:
                    _, s2, c2, _ = await asyncio.to_thread(inference.analyze, ef)
                except NotImplementedError:
                    s2, c2 = None, None
                if s2 is not None:
                    samples.append((s2, c2))
            frame_scores = [s for s, _ in samples]
            ranked = sorted(samples, key=lambda x: x[0])
            live_score = round(statistics.median(frame_scores), 4)
            crop_b64 = ranked[len(ranked) // 2][1] or crop_b64
        else:
            frame_scores = [live_score] if live_score is not None else []
        liveness = await inference.check_liveness(crop_b64 or frame_b64, local_score=live_score, attempt_id=attempt_id) if match else {"result": "skipped"}
        if len(frame_scores) > 1 and isinstance(liveness, dict):
            liveness["frame_scores"] = frame_scores
        ok = match and liveness["result"] == "pass"
        final = ok or self.attempt_no >= MAX_ATTEMPTS
        self.last_ai = {
            "status": "MATCH" if ok else ("SPOOF/UNCERTAIN" if match else "NO MATCH"),
            "best_user_id": best, "score": score, "live": live_score,
            "band": liveness.get("result", inference.liveness_band(live_score)),
            "latency_ms": int((time.monotonic() - t0) * 1000),
            "fps": self.fps,
        }
        await self.pub(f"{T}/face", {"attempt_id": attempt_id, "attempt": self.attempt_no, "compared": compared,
                                     "best_user_id": best, "score": score, "match": match, "liveness": liveness,
                                     "final": final, "fps": round(self.fps, 1) if self.fps is not None else None,
                                     "latency_ms": self.last_ai["latency_ms"]})
        if liveness["result"] == "unavailable":
            await self.pub("locker/alert/liveness_unavailable",
                           {"type": "liveness_unavailable", "door": None, "detail": "liveness service unreachable"})
        if final and not ok:
            await self.pub("locker/alert/face_failures",
                           {"type": "face_failures", "door": None, "detail": f"{MAX_ATTEMPTS} failed attempts, use the link"})
            self.paused_until = time.monotonic() + PAUSE_S
            if self.matrix:
                # Play 1.8 s slam-shut lockout intro, then sense_loop drives the live disappearing-lock countdown.
                self.matrix.show("lockout", hold_s=1.8)
        elif not ok and self.matrix:
            self.matrix.show("denied" if match else "nomatch", hold_s=2.5)
        if final:
            self.attempt_no = 0
        return ok

    def health_status(self) -> dict:
        local_ok = inference.antispoof_ready() or inference.cloud_enabled()
        return {"online": True, "fw": FW_VERSION,
                "camera": "ok" if (self.camera_ok or bool(hardware.CAMERA)) else "down",
                "liveness_service": "ok" if local_ok else "down",
                "liveness_cloud": "ok" if inference.cloud_enabled() else "off", "model": inference.MODEL_TAG}

    async def run(self):
        tls = ssl.create_default_context(cafile=MQTT_CAFILE) if MQTT_TLS else None
        if tls and MQTT_CERTFILE and MQTT_KEYFILE:
            tls.load_cert_chain(certfile=MQTT_CERTFILE, keyfile=MQTT_KEYFILE)
        will = aiomqtt.Will(f"{T}/status", json.dumps({"online": False}), qos=1, retain=True)
        sd_notify("READY=1")
        while True:
            try:
                async with aiomqtt.Client(MQTT_HOST, MQTT_PORT, identifier="gateway", username=MQTT_USER,
                                          password=MQTT_PASSWORD or None, will=will, tls_context=tls,
                                          clean_session=False) as c:
                    self.client = c
                    for t in ("waiting", "feedback", "enroll/cmd"):
                        await c.subscribe(f"{T}/{t}", qos=1)
                    if self.node:
                        await c.subscribe("locker/node/cmd", qos=0)
                    await self.pub(f"{T}/status", self.health_status(), retain=True)
                    if self.node:
                        await self.node.announce(self)
                    log.info("connected to %s:%s", MQTT_HOST, MQTT_PORT)
                    async for msg in c.messages:
                        sd_notify("WATCHDOG=1")
                        try:
                            await self.on_message(str(msg.topic), json.loads(msg.payload))
                        except Exception:
                            log.exception("handling %s failed", msg.topic)
            except MqttError as err:
                self.client = None
                log.warning("mqtt down (%s), retrying in 3 s", err)
                await asyncio.sleep(3)


# ---- ESP32 node & RPi sensor MQTT loops -------------------------------------
class Node:
    """Publishes ESP32 UART state + MPU6050 IMU readings to locker/node/* and locker/alert/*."""

    def __init__(self, link, imu=None):
        self.link, self.imu, self.lock = link, imu, asyncio.Lock()
        self.prev, self.online, self.online_reason = None, None, None
        self.fails, self.next_tel, self.next_status = 0, 0.0, 0.0
        self.open_since: dict[str, float] = {}
        self.last_tamper_at, self.last_door_activity = -math.inf, -math.inf
        # ponytail: buffer *_out door events until relock so empty courier closes reset to free (not fault) on unmodified cloud bridge.
        self._drop_hold: dict[str, dict] = {}

    async def announce(self, gw):
        if self.online is not None:
            p = {"online": True, "fw": self.link.fw} if self.online else {"online": False}
            if not self.online and self.online_reason:
                p["reason"] = self.online_reason
            await safe_pub(gw, "locker/node/status", p, retain=True)

    async def _status(self, gw, online: bool, now: float, reason: str | None = None):
        if online != self.online or reason != self.online_reason or now >= self.next_status:
            self.online, self.online_reason, self.next_status = online, reason, now + node.STATUS_EVERY_S
            await self.announce(gw)

    async def led(self, slot: int, pattern: int, hold_s: int = 5):
        if hasattr(self.link, "led"):
            async with self.lock:
                await asyncio.to_thread(self.link.led, slot, pattern, hold_s)

    async def on_cmd(self, gw, m: dict):
        if not node.cmd_fresh(m, datetime.now(UTC)):
            return log.warning("dropped stale node/cmd: %s", m.get("request_id"))
        cmd = m.get("cmd")
        if cmd == "imu_calibrate":
            if self.imu:
                await asyncio.to_thread(self.imu.calibrate)
            return
        if cmd == "tare":
            if (comp := int(m.get("compartment", 0))) in (1, 2) and hasattr(self.link, "tare"):
                async with self.lock:
                    await asyncio.to_thread(self.link.tare, comp - 1)
            return
        if (door := m.get("door")) not in node.DOORS or cmd not in ("unlock", "lock"):
            return log.warning("bad node/cmd %s", m)
        try:
            async with self.lock:
                fn = (self.link.unlock, (door, int(m.get("ttl_s", 60)))) if cmd == "unlock" else (self.link.lock, (door,))
                r = await asyncio.to_thread(fn[0], *fn[1])
        except OSError:
            r = {"ok": False, "state": "locked", "reason": "fault"}
        if r.get("ok"):
            self.last_door_activity = time.monotonic()
            if cmd == "unlock" and door.endswith("_out") and getattr(self.link, "handles_events", False):
                self._drop_hold[door] = {"doors": [], "ack": None, "at": None}
            else:
                self._drop_hold.pop(door, None)
            if (mat := getattr(gw, "matrix", None)) and (s := (1 if door.startswith("c1_") else (2 if door.startswith("c2_") else None))):
                mat.show(f"slot_{s}" if cmd == "unlock" else f"locked_{s}", hold_s=5.0 if cmd == "unlock" else 3.5)
        if self.prev:
            self.prev["locks"][door] = r["state"]
        await safe_pub(gw, "locker/node/ack", {"request_id": m.get("request_id"), "door": door,
                                               "state": r["state"], "ok": r["ok"], "reason": r["reason"]})
        if r["reason"] == "interlock":
            await safe_pub(gw, "locker/alert/interlock_fault",
                           {"type": "interlock_fault", "door": door, "detail": "node refused unlock"})

    async def tick(self, gw, now: float):
        try:
            async with self.lock:
                cur = await asyncio.to_thread(self.link.read)
        except OSError as err:
            self.fails += 1
            if self.fails >= node.NODE_FAIL_READS:
                reason = getattr(self.link, "status_reason", None) or (str(err) if str(err).startswith("proto ") else None)
                await self._status(gw, False, now, reason=reason)
            return
        if self.online is False and hasattr(self.link, "send_sync"):
            try:
                await asyncio.to_thread(self.link.send_sync, False)
            except OSError:
                pass
        self.fails = 0
        await self._status(gw, True, now)

        if self.imu is not None:
            if (imu_r := await asyncio.to_thread(self.imu.sample, now)) is not None:
                cur["tilt_deg"], cur["shake"] = imu_r
            else:
                cur.pop("tilt_deg", None); cur.pop("shake", None)

        handles_ev = getattr(self.link, "handles_events", False)
        events = [self.link.events.popleft() for _ in range(len(self.link.events))] if handles_ev else node.changes(self.prev, cur)
        for kind, p in events:
            door = str(p.get("door") or "")
            if kind == "door":
                self.last_door_activity = now
                if (h := self._drop_hold.get(door)) is not None:
                    h["doors"].append(p)
                    continue
            elif kind == "ack" and p.get("state") == "locked":
                if (mat := getattr(gw, "matrix", None)) and (s := (1 if door.startswith("c1_") else (2 if door.startswith("c2_") else None))):
                    mat.show(f"locked_{s}", hold_s=3.5)
                if (h := self._drop_hold.get(door)) is not None:
                    if h["doors"]:
                        h["ack"], h["at"] = p, now
                        continue
                    self._drop_hold.pop(door, None)
            await safe_pub(gw, f"locker/alert/{p['type']}" if kind == "alert" else f"locker/node/{kind}", p)

        for door, h in list(self._drop_hold.items()):
            if h["ack"] is not None and now - h["at"] >= 1.5:
                self._drop_hold.pop(door, None)
                w = cur.get("weight_g", {}).get("1" if door.startswith("c1_") else "2")
                if w is not None and w >= 20:
                    for dp in h["doors"]:
                        await safe_pub(gw, "locker/node/door", dp)
                else:
                    log.info("empty courier drop on %s (weight=%s g); resetting to free instead of fault", door, w)
                await safe_pub(gw, "locker/node/ack", h["ack"])

        legit_open = any(not cur["doors"].get(d, True) and cur["locks"].get(d) == "unlocked" for d in node.DOORS)
        suppress_shake = legit_open or (now - self.last_door_activity) <= node.DOOR_SLAM_GRACE_S
        dark = getattr(gw, "lux", None) is not None and getattr(gw, "lux", math.inf) < getattr(gw, "lux_dark", 50.0)
        for a in node.alerts(self.prev, cur, self.open_since, now, suppress_shake=suppress_shake, dark=dark,
                             present=bool(getattr(gw, "present", False)), skip_door_alerts=handles_ev):
            if a["type"] == "tamper":
                if now - self.last_tamper_at < node.TAMPER_COOLDOWN_S:
                    continue
                self.last_tamper_at = now
            await safe_pub(gw, f"locker/alert/{a['type']}", a)

        if now >= self.next_tel:
            self.next_tel = now + node.TELEMETRY_EVERY_S
            await safe_pub(gw, "locker/node/telemetry", dict(cur), qos=0)
        self.prev = cur

    async def loop(self, gw):
        while True:
            try:
                await self.tick(gw, time.monotonic())
            except Exception:
                log.exception("node tick failed")
                await asyncio.sleep(1)
            await asyncio.sleep(node.NODE_POLL_S)


async def sense_loop(gw: Gateway):
    """Poll RPi PIR/ToF + BH1750 + MAX7219 + fill-light relay + PiCamera2 and publish presence, light, and alerts."""
    pir, tof, light = hardware.open_pir(), hardware.open_tof(), hardware.open_light()
    if gw.fill_led is None:
        gw.fill_led = hardware.open_fill_led()
    if gw.matrix is None:
        gw.matrix = hardware.open_matrix()
    if not hardware.CAMERA:
        log.info("CAMERA empty: no camera, face pickup off")
    present, high_s, last_seen, session_done = False, 0.0, -math.inf, False
    lux, next_light, light_retry_at, tof_retry_at, prev_dist, cam, cam_retry_at = None, 0.0, 0.0, 0.0, None, None, 0.0
    active, prev, alerted, last_alert = deque(), time.monotonic(), False, -math.inf
    try:
        while True:
            try:
                now = time.monotonic()
                dt, prev = min(now - prev, 1.0), now
                pir_hi = bool(pir and pir.is_active)
                tof_hi, tof_moving = False, False
                if tof and now >= tof_retry_at:
                    try:
                        d = await asyncio.to_thread(tof)
                        gw.dist_mm = d
                        if d is not None:
                            tof_hi = d <= hardware.TOF_PRESENT_MM
                            tof_moving = tof_hi and prev_dist is not None and abs(d - prev_dist) > 60
                            prev_dist = d if tof_hi else None
                        else:
                            prev_dist = None
                    except OSError:
                        log.warning("VL53L0X read failed; retrying in 2 s")
                        tof_retry_at, gw.dist_mm = now + 2.0, None
                if pir_hi or tof_moving:
                    active.append((now, dt))
                while active and active[0][0] <= now - hardware.MOTION_WINDOW_S:
                    active.popleft()
                new_present, high_s, last_seen = hardware.pir_update(pir_hi or tof_hi, dt, present, high_s, last_seen, now)
                if new_present != present:
                    present = new_present
                    gw.present = present
                    session_done, alerted = session_done and present, alerted and present
                    await safe_pub(gw, f"{T}/presence", {"present": present}, qos=0)

                awake = hardware.camera_should_wake(present, gw.waiting, now < gw.paused_until, session_done, gw.capturing) and bool(hardware.CAMERA)
                cam_wanted = awake or (gw.cam_keep_open and bool(hardware.CAMERA))
                # Turn fill light ON before camera opens so AE/AWB warmup sees the lit face; latch ON until sleep.
                gw.set_fill_led(hardware.fill_light_should_be_on(awake, lux, gw.fill_on))
                lock = gw.cam_lock or contextlib.nullcontext()
                if cam_wanted and cam is None and now >= cam_retry_at:
                    try:
                        async with lock:
                            cam, gw.camera_ok = await asyncio.to_thread(hardware.open_camera), True
                            gw.cam = cam
                    except Exception:
                        log.warning("camera open failed; retrying in 5 s (busy or CSI ribbon)")
                        cam, gw.camera_ok, cam_retry_at = None, False, now + 5.0
                elif not cam_wanted and cam:
                    async with lock:
                        cam[1](); cam = gw.cam = None

                if gw.matrix:
                    if not gw.client:
                        gw.matrix.show("offline", now=now)
                    elif gw.capturing:
                        gw.matrix.show("enroll", now=now)
                    elif now < gw.paused_until:
                        gw.matrix.show_countdown(gw.paused_until - now, max(4.0, PAUSE_S - 1.8), now=now)
                    elif awake:
                        gw.matrix.show("looking", now=now)
                    elif present and not gw.waiting:
                        gw.matrix.show("empty", now=now)
                    elif present:
                        gw.matrix.show("motion", now=now)
                    else:
                        gw.matrix.show("idle", now=now)

                # Pause ambient lux reads while fill LED is ON so its own light does not skew lux or after-hours alerts.
                if light and not gw.fill_on and now >= max(next_light, light_retry_at):
                    try:
                        lux = await asyncio.to_thread(light)
                        gw.lux, gw.lux_dark, next_light = lux, hardware.LUX_DARK, now + hardware.LIGHT_EVERY_S
                        await safe_pub(gw, f"{T}/light", {"lux": round(lux, 1)}, qos=0)
                    except OSError:
                        log.warning("BH1750 read failed; retrying in 10 s")
                        light_retry_at, lux, gw.lux = now + 10.0, None, None

                if gw.client and hardware.motion_alert_due(active, now, lux, alerted, last_alert):
                    await safe_pub(gw, "locker/alert/after_hours_motion", {
                        "type": "after_hours_motion", "door": None,
                        "detail": f"motion for {hardware.MOTION_CONFIRM_S:g} s in the dark ({lux:.0f} lux)"})
                    alerted, last_alert = True, now

                if awake and cam and gw.client and not gw.capturing:
                    async with lock:
                        frame = await asyncio.to_thread(cam[0]) if cam else None
                    if frame and await gw.attempt(frame):
                        session_done = True
            except Exception:
                log.exception("hardware tick failed")
                await asyncio.sleep(1)
            await asyncio.sleep(hardware.TICK_S)
    finally:
        gw.set_fill_led(False)


async def watchdog_loop():
    while True:
        sd_notify("WATCHDOG=1")
        await asyncio.sleep(10)


async def main():
    gw = Gateway()
    jobs = [gw.run(), sense_loop(gw), watchdog_loop()]
    if CONTROL_SOCK:
        import dev
        jobs.append(dev.serve_control(gw, CONTROL_SOCK))
    if link := node.open_node():
        gw.node = Node(link, imu=hardware.open_imu())
        jobs.append(gw.node.loop(gw))
    await asyncio.gather(*jobs)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
