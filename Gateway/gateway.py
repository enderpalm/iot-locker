"""Pi gateway: MQTT client, face recognition, two-stage liveness, and enrollment (../protocol.md §2).
Run: uv run --env-file .env python gateway.py"""
import asyncio, base64, json, logging, math, os, socket, ssl, time, uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
import httpx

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
LIVENESS_URL, LIVENESS_TOKEN = e("LIVENESS_URL", ""), e("LIVENESS_TOKEN", "")
LIVENESS_TIMEOUT_S = float(e("LIVENESS_TIMEOUT_S", "3.0"))
LIVE_PASS, LIVE_FAIL, SPOOF_REAL = float(e("LIVE_PASS", "0.8")), float(e("LIVE_FAIL", "0.3")), float(e("SPOOF_REAL", "0.5"))
LIVE_FRAMES = max(1, int(e("LIVE_FRAMES", "3")))
MATCH_THRESHOLD = float(e("MATCH_THRESHOLD", "0.363"))
BRIGHT_MIN, SHARP_MIN = float(e("BRIGHT_MIN", "30")), float(e("SHARP_MIN", "25"))
MAX_ATTEMPTS, PAUSE_S = int(e("MAX_ATTEMPTS", "3")), float(e("PAUSE_S", "30"))
EMBEDDINGS_FILE, MODELS_DIR = Path(e("EMBEDDINGS_FILE", "embeddings.json")), Path(e("MODELS_DIR", "models"))
MODEL_TAG, FW_VERSION = e("MODEL_TAG", "yunet-2023mar+sface-2021dec+minifas-1"), e("GATEWAY_FW", "0.2.0")
FAKE_EMBED, FAKE_LIVE_SCORE = e("FAKE_EMBED") == "1", float(e("FAKE_LIVE_SCORE", "0.95"))
CONTROL_SOCK = e("CONTROL_SOCK", "/tmp/vault-gateway.sock")
MATRIX_CYCLE = ("face", "slot_1", "slot_2", "check", "cross", "clear")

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


# ---- pure decisions (tested in tests/test_decide.py) ------------------------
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
            if (s := cosine(emb, k)) > score:
                best, score = uid, s
    return best, round(score, 4), best is not None and score >= threshold, compared


def liveness_band(local_score: float | None, live_pass: float = LIVE_PASS, live_fail: float = LIVE_FAIL) -> str:
    """Classify local P(real) into 'pass', 'fail', 'uncertain', or 'unavailable' (protocol.md §2.6)."""
    if local_score is None or math.isnan(local_score):
        return "unavailable"
    return "pass" if local_score >= live_pass else ("fail" if local_score < live_fail else "uncertain")


# ---- face models & two-stage liveness (YuNet + SFace + MiniFAS + cloud) -----
class _Models:
    loaded, detector, recognizer, antispoof = False, None, None, None


_M = _Models()


def load_face_models(folder: Path | None = None) -> bool:
    folder = MODELS_DIR if folder is None else folder
    if _M.loaded:
        return _M.detector is not None and _M.recognizer is not None
    _M.loaded = True
    try:
        import cv2
        y, s = folder / "face_detection_yunet_2023mar.onnx", folder / "face_recognition_sface_2021dec.onnx"
        if y.exists() and y.stat().st_size > 10_000 and s.exists() and s.stat().st_size > 10_000:
            _M.detector = cv2.FaceDetectorYN.create(str(y), "", (320, 320), 0.65, 0.3, 5000)
            _M.recognizer = cv2.FaceRecognizerSF.create(str(s), "")
    except Exception:
        log.warning("OpenCV YuNet/SFace models not loaded")
    try:
        import onnxruntime as ort
        if (f := folder / "best_model.onnx").exists() and f.stat().st_size > 10_000:
            _M.antispoof = ort.InferenceSession(str(f), providers=["CPUExecutionProvider"])
    except Exception:
        log.warning("MiniFAS ONNX model not loaded")
    return _M.detector is not None and _M.recognizer is not None


def _analyze_frame(image_b64: str) -> tuple[list[float] | None, float | None, str | None, str | None]:
    """Run detect -> quality -> embed -> local liveness -> 256x256 crop. Returns (emb, live_score, crop_b64, hint)."""
    if FAKE_EMBED:
        return [1.0, 0.0, 0.0], FAKE_LIVE_SCORE, image_b64, None
    load_face_models()
    if _M.detector is None or _M.recognizer is None:
        raise NotImplementedError("wire the face model into embed() or put ONNX models in models/")
    import cv2, numpy as np
    bgr = cv2.imdecode(np.frombuffer(base64.b64decode(image_b64), dtype=np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        return None, None, None, "look at the camera"
    h, w = bgr.shape[:2]
    _M.detector.setInputSize((w, h))
    _, faces = _M.detector.detect(bgr)
    if faces is None or len(faces) == 0:
        return None, None, None, "look at the camera"
    face = max(faces, key=lambda f: f[2] * f[3])
    x, y, fw, fh = [int(v) for v in face[:4]]
    if fw < 80 or fh < 80:
        return None, None, None, "move closer"
    roi = bgr[max(0, y):min(h, y + fh), max(0, x):min(w, x + fw)]
    if roi.size == 0:
        return None, None, None, "look at the camera"
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    luma, sharp = float(gray.mean()), float(cv2.Laplacian(gray, cv2.CV_64F).var())
    if luma < BRIGHT_MIN:
        log.info("face rejected: too dark (box=%dx%d luma=%.1f<%.0f sharp=%.1f)", fw, fh, luma, BRIGHT_MIN, sharp)
        return None, None, None, "too dark"
    if sharp < SHARP_MIN:
        log.info("face rejected: hold still (box=%dx%d luma=%.1f sharp=%.1f<%.0f)", fw, fh, luma, sharp, SHARP_MIN)
        return None, None, None, "hold still"

    feat = _M.recognizer.feature(_M.recognizer.alignCrop(bgr, face)).flatten()
    norm = float(np.linalg.norm(feat))
    emb = (feat / norm if norm > 0 else feat).tolist()

    def _square_crop(scale: float):
        sz = max(1, int(max(fw, fh) * scale))
        x0, y0 = int(x + fw / 2.0 - sz / 2.0), int(y + fh / 2.0 - sz / 2.0)
        sub = bgr[max(0, y0):min(h, y0 + sz), max(0, x0):min(w, x0 + sz)]
        return cv2.copyMakeBorder(
            sub, max(0, -y0), max(0, (y0 + sz) - h), max(0, -x0), max(0, (x0 + sz) - w),
            cv2.BORDER_REFLECT_101,
        )

    crop = _square_crop(1.5)                # exact 1.5x crop MiniFAS was trained on
    cloud_crop = _square_crop(2.5)          # wider 2.5x crop so cloud VLM sees phone bezels/fingers/glare
    ok_jpg, buf = cv2.imencode(".jpg", cv2.resize(cloud_crop, (256, 256), interpolation=cv2.INTER_AREA), [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    crop_b64 = base64.b64encode(buf.tobytes()).decode() if ok_jpg else image_b64

    live_score = None
    if _M.antispoof is not None:
        interp = cv2.INTER_LANCZOS4 if 128 > crop.shape[0] else cv2.INTER_AREA
        rgb = cv2.cvtColor(cv2.resize(crop, (128, 128), interpolation=interp), cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        logits = _M.antispoof.run(None, {_M.antispoof.get_inputs()[0].name: np.transpose(rgb, (2, 0, 1))[None, ...]})[0][0]
        ex = np.exp(logits - np.max(logits))
        live_score = round(float((ex / np.sum(ex))[0]), 4)
    return emb, live_score, crop_b64, None


def embed(image_b64: str) -> list[float] | None:
    return _analyze_frame(image_b64)[0]


def local_liveness(frame_b64: str) -> float | None:
    if FAKE_EMBED:
        return FAKE_LIVE_SCORE
    try:
        return _analyze_frame(frame_b64)[1]
    except NotImplementedError:
        return None


async def cloud_liveness(crop_b64: str, attempt_id: str | None = None, local_score: float | None = None) -> dict:
    """POST LIVENESS_URL with the 256x256 face crop only (protocol.md §2.5.2)."""
    if not LIVENESS_URL:
        return {"result": "unavailable"}
    t, headers = time.monotonic(), ({"Authorization": f"Bearer {LIVENESS_TOKEN}"} if LIVENESS_TOKEN else {})
    body = {k: v for k, v in (("image", crop_b64), ("attempt_id", attempt_id), ("local_score", local_score)) if v is not None}
    try:
        async with httpx.AsyncClient(timeout=LIVENESS_TIMEOUT_S) as h:
            r = (await h.post(LIVENESS_URL, json=body, headers=headers)).raise_for_status().json()
    except (httpx.HTTPError, ValueError):
        return {"result": "unavailable"}
    if "live" not in r and "score" not in r:
        return {"result": "unavailable"}
    return {"result": "pass" if r.get("live") else "fail", "stage": "cloud", "score": r.get("score"),
            "local_score": local_score, "latency_ms": int((time.monotonic() - t) * 1000)}


async def check_liveness(frame_b64: str, *, local_score: float | None = None, attempt_id: str | None = None) -> dict:
    """Two-stage liveness (protocol.md §2.6): local MiniFAS band first, cloud fallback if uncertain."""
    t0 = time.monotonic()
    if local_score is None and _M.antispoof is not None:
        local_score = await asyncio.to_thread(local_liveness, frame_b64)
    if local_score is not None:
        band = liveness_band(local_score)
        if band in ("pass", "fail") or (band == "uncertain" and not LIVENESS_URL):
            res = "fail" if band == "uncertain" else band
            s = round(local_score, 4)
            return {"result": res, "stage": "local", "score": s, "local_score": s,
                    "latency_ms": int((time.monotonic() - t0) * 1000)}
    out = await cloud_liveness(frame_b64, attempt_id=attempt_id, local_score=local_score)
    if "latency_ms" in out:
        out["latency_ms"] = int((time.monotonic() - t0) * 1000)
    return out


# ---- atomic persistence with model version tag (protocol.md §2.6) -----------
def load_known(path: Path | None = None, model_tag: str | None = None) -> dict[int, list[list[float]]]:
    path, model_tag = path or EMBEDDINGS_FILE, model_tag or MODEL_TAG
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if isinstance(raw, dict) and "users" in raw:
        if raw.get("model") and raw["model"] != model_tag:
            log.warning("model tag changed (%s -> %s); dropping old embeddings", raw["model"], model_tag)
            return {}
        raw = raw.get("users") or {}
    return {int(k): v for k, v in raw.items()}


def save_known(known: dict[int, list[list[float]]], path: Path | None = None, model_tag: str | None = None):
    path, model_tag = path or EMBEDDINGS_FILE, model_tag or MODEL_TAG
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"model": model_tag, "users": {str(k): v for k, v in known.items()}}))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


class Gateway:
    def __init__(self):
        self.client, self.node, self.matrix, self.cam = None, None, None, None
        self.cam_lock = asyncio.Lock()
        self.waiting: set[int] = set()
        self.known = load_known()
        self.deleted_at: dict[int, float] = {}
        self.attempt_no, self.paused_until = 0, 0.0
        self.present, self.lux, self.lux_dark = False, None, 50.0
        self.capturing, self.camera_ok = False, FAKE_EMBED
        self.last_ai: dict = {"status": "idle", "latency_ms": 0}
        self._recent_logs: deque[str] = deque(maxlen=150)
        self._ctrl_clients: set[asyncio.StreamWriter] = set()
        self._matrix_idx, self._loop = 0, None

    def save(self):
        save_known(self.known)

    def _broadcast(self, obj: dict):
        if not self._ctrl_clients:
            return
        raw = (json.dumps(obj) + "\n").encode()
        dead = []
        for w in list(self._ctrl_clients):
            try:
                w.write(raw)
            except Exception:
                dead.append(w)
        for w in dead:
            self._ctrl_clients.discard(w)

    def emit_log(self, msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self._recent_logs.append(line)
        if self._loop and self._ctrl_clients:
            self._loop.call_soon_threadsafe(self._broadcast, {"type": "log", "line": line})

    async def pub(self, topic: str, payload: dict, retain=False, qos=1):
        payload.setdefault("ts", datetime.now(UTC).isoformat())
        if not topic.endswith("/telemetry") and not topic.endswith("/light"):
            self.emit_log(f"MQTT TX -> {topic}: {payload}")
        await self.client.publish(topic, json.dumps(payload), qos=qos, retain=retain)

    async def on_message(self, topic: str, m: dict):
        self.emit_log(f"MQTT RX <- {topic}: {m}")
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
                    self.matrix.show(f"slot_{comp}" if comp in (1, 2) else "check", hold_s=5.0)
                if self.node and comp in (1, 2):
                    await self.node.led(comp - 1, 3, hold_s=5)
            elif res == "denied" and self.matrix:
                self.matrix.show("cross", hold_s=3.0)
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
                if self.node and getattr(self.node, "imu", None):
                    await asyncio.to_thread(self.node.imu.calibrate)
                await self.progress(m, "done", stored=0)

    async def progress(self, m: dict, state: str, stored=None, reason=None, **extra):
        p = {"request_id": m["request_id"], "user_id": m.get("user_id"), "state": state,
             "stored": stored, "reason": reason, **extra}
        if state == "done":
            p.setdefault("model", MODEL_TAG)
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
            if v := await asyncio.to_thread(embed, p):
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
        from hardware import CAMERA, open_camera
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
                        self.emit_log(f"Camera capture failed ({type(err).__name__}: {err}) — check CSI ribbon")
                        break
                return out
            if FAKE_EMBED and not CAMERA:
                return ["fake_frame"] * n
            if not CAMERA:
                return []
            close = None
            try:
                grab, close = await asyncio.wait_for(asyncio.to_thread(open_camera), timeout=timeout_s)
                out = []
                for _ in range(n):
                    if f := await asyncio.wait_for(asyncio.to_thread(grab), timeout=timeout_s):
                        out.append(f)
                self.camera_ok = bool(out)
                return out
            except Exception as err:
                self.camera_ok = False
                self.emit_log(f"Camera capture failed ({type(err).__name__}: {err}) — check CSI ribbon")
                return []
            finally:
                if close:
                    try:
                        await asyncio.wait_for(asyncio.to_thread(close), timeout=2.0)
                    except Exception:
                        pass

    async def grab_frame(self, timeout_s: float = 5.0) -> str | None:
        frames = await self.grab_frames(1, timeout_s=timeout_s)
        return frames[0] if frames else None

    async def enroll_capture(self, m: dict, grab_fn=None):
        if self.capturing or self.attempt_no > 0:
            return await self.progress(m, "failed", stored=0, reason="busy")
        from hardware import CAMERA, open_camera
        if grab_fn is None and not CAMERA and not FAKE_EMBED:
            return await self.progress(m, "failed", stored=0, reason="not_built")
        started, uid, target, close_fn = time.monotonic(), m["user_id"], max(1, min(10, int(m.get("frames", 5)))), None
        self.capturing = True
        try:
            if grab_fn is None:
                if FAKE_EMBED and not CAMERA:
                    grab_fn = lambda: "fake_frame"
                else:
                    async with self.cam_lock:
                        if self.cam is not None:
                            grab_fn = self.cam[0]
                        else:
                            grab_fn, close_fn = await asyncio.to_thread(open_camera)
                            self.cam = (grab_fn, close_fn)
            embs: list[list[float]] = []
            for _ in range(target * 4):
                if len(embs) >= target:
                    break
                if self.deleted_at.get(uid, 0.0) > started:
                    return await self.progress(m, "failed", stored=0, reason="deleted")
                frame = await asyncio.to_thread(grab_fn)
                try:
                    v, lscore, _crop, hint = await asyncio.to_thread(_analyze_frame, frame) if frame else (None, None, None, "look at the camera")
                except NotImplementedError:
                    return await self.progress(m, "failed", stored=0, reason="not_built")
                if not v or (lscore is not None and lscore < SPOOF_REAL):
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
        try:
            emb, live_score, crop_b64, hint = await asyncio.to_thread(_analyze_frame, frame_b64)
        except NotImplementedError:
            emb, live_score, crop_b64, hint = await asyncio.to_thread(embed, frame_b64), None, frame_b64, None
        if emb is None:
            self.last_ai = {"status": f"rejected ({hint})", "latency_ms": int((time.monotonic() - t0) * 1000)}
            return
        self.attempt_no += 1
        attempt_id = str(uuid.uuid4())
        best, score, match, compared = decide(emb, self.waiting, self.known, MATCH_THRESHOLD)
        frame_scores = [live_score] if live_score is not None else []
        if match and live_score is not None and LIVE_FRAMES > 1:
            more = list(extra_frames) if extra_frames is not None else (
                await self.grab_frames(LIVE_FRAMES - 1) if self.cam is not None else []
            )
            for ef in more[:LIVE_FRAMES - 1]:
                try:
                    _, s2, _, _ = await asyncio.to_thread(_analyze_frame, ef)
                except NotImplementedError:
                    s2 = None
                if s2 is not None:
                    frame_scores.append(s2)
            live_score = min(frame_scores)
        liveness = await check_liveness(crop_b64 or frame_b64, local_score=live_score, attempt_id=attempt_id) if match else {"result": "skipped"}
        if len(frame_scores) > 1 and isinstance(liveness, dict):
            liveness["frame_scores"] = frame_scores
        ok = match and liveness["result"] == "pass"
        final = ok or self.attempt_no >= MAX_ATTEMPTS
        self.last_ai = {
            "status": "MATCH" if ok else ("SPOOF/UNCERTAIN" if match else "NO MATCH"),
            "best_user_id": best, "score": score, "live": live_score,
            "band": liveness.get("result", liveness_band(live_score)),
            "latency_ms": int((time.monotonic() - t0) * 1000),
        }
        await self.pub(f"{T}/face", {"attempt_id": attempt_id, "attempt": self.attempt_no, "compared": compared,
                                     "best_user_id": best, "score": score, "match": match, "liveness": liveness,
                                     "final": final})
        if liveness["result"] == "unavailable":
            await self.pub("locker/alert/liveness_unavailable",
                           {"type": "liveness_unavailable", "door": None, "detail": "liveness service unreachable"})
        if final and not ok:
            await self.pub("locker/alert/face_failures",
                           {"type": "face_failures", "door": None, "detail": f"{MAX_ATTEMPTS} failed attempts, use the link"})
            self.paused_until = time.monotonic() + PAUSE_S
        if final:
            self.attempt_no = 0
        return final

    def snapshot(self) -> dict:
        import hardware, node
        link = self.node.link if self.node else None
        sim = getattr(link, "sim", None) if link else None
        snap = self.node.prev if self.node else None
        return {
            "mqtt_connected": self.client is not None,
            "mqtt_host": MQTT_HOST,
            "pir_pin": hardware.PIR_PIN,
            "present": self.present,
            "lux": round(self.lux, 1) if self.lux is not None else None,
            "lux_dark": self.lux_dark,
            "tilt_deg": snap.get("tilt_deg") if snap else None,
            "shake": bool(snap.get("shake")) if snap else False,
            "tilt_alert_deg": node.TILT_ALERT_DEG,
            "waiting": sorted(self.waiting),
            "enrolled": sorted(self.known.keys()),
            "camera": hardware.CAMERA,
            "last_ai": self.last_ai,
            "uart_dev": getattr(getattr(link, "port", None), "name", "none") if link else "none",
            "fw": getattr(link, "fw", "?") if link else "?",
            "has_sim": sim is not None,
            "raw_weights": list(sim.weights) if sim else None,
            "tare_g": list(sim.tare_g) if sim else None,
            "node": snap,
            "matrix_icon": self.matrix.current if self.matrix else "clear",
        }

    async def control(self, m: dict) -> dict:
        import node
        cmd = m.get("cmd")
        link = self.node.link if self.node else None
        sim = getattr(link, "sim", None) if link else None
        if cmd == "reed":
            if not sim:
                self.emit_log("Reed toggle requires virtual ESP32 (NODE_SERIAL_PORT=sim)")
                return {"ok": False, "error": "no_sim"}
            idx = int(m["idx"])
            new_closed = not sim.doors[idx]
            sim.set_door(idx, new_closed)
            self.emit_log(f"ESP32 Reed [{node.DOORS[idx]}] -> {'CLOSED' if new_closed else 'OPEN'}")
            return {"ok": True, "door": node.DOORS[idx], "closed": new_closed}
        if cmd == "weight":
            if not sim:
                self.emit_log("Weight simulation requires virtual ESP32")
                return {"ok": False, "error": "no_sim"}
            slot, delta = int(m["slot"]), int(m["delta"])
            sim.set_weight(slot, max(0, sim.weights[slot] + delta))
            self.emit_log(f"Slot {slot+1} raw={sim.weights[slot]}g tare={sim.tare_g[slot]}g -> net={sim.net_weight(slot)}g")
            return {"ok": True, "net": sim.net_weight(slot)}
        if cmd == "tare":
            if not sim:
                self.emit_log("Tare simulation requires virtual ESP32")
                return {"ok": False, "error": "no_sim"}
            slot, delta = int(m["slot"]), int(m["delta"])
            sim.set_tare(slot, sim.tare_g[slot] + delta)
            self.emit_log(f"Slot {slot+1} tare={sim.tare_g[slot]}g (raw={sim.weights[slot]}g -> net={sim.net_weight(slot)}g)")
            return {"ok": True, "tare": sim.tare_g[slot], "net": sim.net_weight(slot)}
        if cmd == "uart_tare":
            if not link or not hasattr(link, "tare"):
                return {"ok": False, "error": "no_link"}
            async with self.node.lock:
                r0 = await asyncio.to_thread(link.tare, 0)
                r1 = await asyncio.to_thread(link.tare, 1)
            self.emit_log(f"UART TARE -> slot1={r0}, slot2={r1}")
            return {"ok": bool(r0 and r1)}
        if cmd == "lock_toggle":
            if not link:
                return {"ok": False, "error": "no_link"}
            door = node.DOORS[int(m["idx"])]
            cur_lock = (self.node.prev or {}).get("locks", {}).get(door, "locked")
            async with self.node.lock:
                res = await asyncio.to_thread(link.unlock, door, 60) if cur_lock == "locked" else await asyncio.to_thread(link.lock, door)
            self.emit_log(f"UART CMD ({door}): {res}")
            return {"ok": bool(res.get("ok")), "result": res}
        if cmd == "calib_imu":
            if not self.node or not self.node.imu:
                self.emit_log("MPU6050 off")
                return {"ok": False, "error": "no_imu"}
            g = await asyncio.to_thread(self.node.imu.calibrate)
            self.emit_log(f"IMU calibrated: {g}")
            return {"ok": True, "baseline": list(g)}
        if cmd == "matrix":
            if not self.matrix:
                from hardware import MatrixDisplay
                self.matrix = MatrixDisplay(lambda _b: None)
            icon = MATRIX_CYCLE[self._matrix_idx % len(MATRIX_CYCLE)]
            self._matrix_idx += 1
            self.matrix.show(icon, hold_s=5.0)
            self.emit_log(f"MAX7219 -> '{icon}'")
            return {"ok": True, "icon": icon}
        if cmd in ("face", "enroll"):
            t0 = time.monotonic()
            want_live = (cmd == "face" and self.waiting and self.client and time.monotonic() >= self.paused_until and not self.capturing)
            frames = await self.grab_frames(LIVE_FRAMES if want_live else 1)
            if not frames:
                self.emit_log("Camera unavailable or returned empty frame")
                return {"ok": False, "error": "no_frame"}
            frame = frames[0]
            if want_live:
                await self.attempt(frame, extra_frames=frames[1:])
                self.emit_log(f"AI Face (live MQTT): {self.last_ai}")
                return {"ok": True, "ai": self.last_ai}
            emb, live_score, _crop, hint = await asyncio.to_thread(_analyze_frame, frame)
            dt_ms = int((time.monotonic() - t0) * 1000)
            if emb is None:
                self.last_ai = {"status": f"rejected ({hint})", "latency_ms": dt_ms}
                self.emit_log(f"AI Face: {hint} ({dt_ms} ms)")
                if self.matrix:
                    self.matrix.show("cross", hold_s=1.5)
                return {"ok": False, "ai": self.last_ai}
            if cmd == "enroll":
                uid = int(m.get("uid", 1))
                self.known.setdefault(uid, []).append(emb)
                self.known[uid] = self.known[uid][-5:]
                self.save()
                self.last_ai = {"status": f"ENROLLED user {uid} ({len(self.known[uid])}x)", "live": live_score, "latency_ms": dt_ms}
                self.emit_log(f"AI Enrolled user {uid} (samples={len(self.known[uid])}, live={live_score}, {dt_ms} ms)")
                if self.matrix:
                    self.matrix.show("check", hold_s=2.0)
                return {"ok": True, "ai": self.last_ai}
            waiting = self.waiting or set(self.known.keys()) or {1}
            best, score, match, _ = decide(emb, waiting, self.known, MATCH_THRESHOLD)
            band = liveness_band(live_score)
            self.last_ai = {
                "status": "MATCH" if (match and band == "pass") else ("SPOOF/UNCERTAIN" if match else "NO MATCH"),
                "best_user_id": best, "score": score, "live": live_score, "band": band, "latency_ms": dt_ms,
            }
            self.emit_log(f"AI Face (local): best=u{best} cos={score:.3f} match={match} live={live_score} ({band}) [{dt_ms} ms]")
            if self.matrix:
                self.matrix.show("slot_1" if (match and band == "pass") else "cross", hold_s=2.0)
            return {"ok": True, "ai": self.last_ai}
        return {"ok": False, "error": f"unknown cmd {cmd!r}"}

    async def serve_control(self, sock_path: str | Path | None = None, ready: asyncio.Event | None = None):
        """Local Unix-socket NDJSON server so scripts/tui.py attaches to the live gateway daemon."""
        path = Path(CONTROL_SOCK if sock_path is None else sock_path)
        if not str(path):
            return
        self._loop = asyncio.get_running_loop()
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

        async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            self._ctrl_clients.add(writer)
            try:
                for line in list(self._recent_logs):
                    writer.write((json.dumps({"type": "log", "line": line}) + "\n").encode())
                writer.write((json.dumps({"type": "state", "data": self.snapshot()}) + "\n").encode())
                await writer.drain()
                while raw := await reader.readline():
                    try:
                        res = await asyncio.wait_for(self.control(json.loads(raw)), timeout=10.0)
                        writer.write((json.dumps({"type": "reply", "data": res}) + "\n").encode())
                        writer.write((json.dumps({"type": "state", "data": self.snapshot()}) + "\n").encode())
                        await writer.drain()
                    except Exception as err:
                        self.emit_log(f"[err] control command failed: {type(err).__name__}: {err}")
                        writer.write((json.dumps({"type": "state", "data": self.snapshot()}) + "\n").encode())
                        await writer.drain()
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                self._ctrl_clients.discard(writer)
                writer.close()

        server = await asyncio.start_unix_server(handle, path=str(path))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        if ready:
            ready.set()
        log.info("control socket listening on %s", path)
        try:
            async with server:
                while True:
                    await asyncio.sleep(0.25)
                    if self._ctrl_clients:
                        self._broadcast({"type": "state", "data": self.snapshot()})
        finally:
            path.unlink(missing_ok=True)

    def health_status(self) -> dict:
        from hardware import CAMERA
        load_face_models()
        local_ok = FAKE_EMBED or (_M.antispoof is not None) or bool(LIVENESS_URL)
        return {"online": True, "fw": FW_VERSION,
                "camera": "ok" if (FAKE_EMBED or self.camera_ok or bool(CAMERA)) else "down",
                "liveness_service": "ok" if local_ok else "down",
                "liveness_cloud": "ok" if LIVENESS_URL else "off", "model": MODEL_TAG}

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


class _LogBridge(logging.Handler):
    def __init__(self, gw: Gateway):
        super().__init__()
        self.gw = gw

    def emit(self, record):
        self.gw.emit_log(f"{record.name}: {record.getMessage()}")


async def watchdog_loop():
    while True:
        sd_notify("WATCHDOG=1")
        await asyncio.sleep(10)


async def main():
    from hardware import sense_loop
    from node import Node, open_imu, open_node
    gw = Gateway()
    gw._loop = asyncio.get_running_loop()
    logging.getLogger().addHandler(_LogBridge(gw))
    jobs = [gw.run(), sense_loop(gw), watchdog_loop()]
    if CONTROL_SOCK:
        jobs.append(gw.serve_control())
    if link := open_node():
        gw.node = Node(link, imu=open_imu())
        jobs.append(gw.node.loop(gw))
    await asyncio.gather(*jobs)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
