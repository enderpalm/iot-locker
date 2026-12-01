"""Face AI & embeddings: YuNet detection, SFace recognition, MiniFAS + cloud liveness, atomic storage (../protocol.md §2.5-2.6).
Pure ML/storage layer (zero MQTT)."""
import asyncio, base64, json, logging, math, os, time
from pathlib import Path
import httpx

e = os.environ.get
LIVENESS_URL, LIVENESS_TOKEN = e("LIVENESS_URL", ""), e("LIVENESS_TOKEN", "")
GEMINI_API_KEY, GEMINI_MODEL = e("GEMINI_API_KEY", ""), e("GEMINI_MODEL", "gemini-2.5-flash")
CLOUD_LIVE_THRESHOLD = float(e("CLOUD_LIVE_THRESHOLD", "0.5"))
LIVENESS_TIMEOUT_S = float(e("LIVENESS_TIMEOUT_S", "5.0"))
LIVE_PASS, LIVE_FAIL, SPOOF_REAL = float(e("LIVE_PASS", "0.8")), float(e("LIVE_FAIL", "0.3")), float(e("SPOOF_REAL", "0.5"))
LIVE_FRAMES = max(1, int(e("LIVE_FRAMES", "3")))
MATCH_THRESHOLD = float(e("MATCH_THRESHOLD", "0.363"))
FPS_RESET_S = float(e("FPS_RESET_S", "2.0"))
BRIGHT_MIN, SHARP_MIN = float(e("BRIGHT_MIN", "30")), float(e("SHARP_MIN", "25"))
EMBEDDINGS_FILE, MODELS_DIR = Path(e("EMBEDDINGS_FILE", "embeddings.json")), Path(e("MODELS_DIR", "models"))
MODEL_TAG = e("MODEL_TAG", "yunet-2023mar+sface-2021dec+minifas-1")

log = logging.getLogger("inference")


# ---- pure decisions (tested in tests/test_decide.py) ------------------------
def cosine(a: list[float], b: list[float]) -> float:
    na, nb = math.hypot(*a), math.hypot(*b)
    return math.sumprod(a, b) / (na * nb) if na and nb else 0.0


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


def frame_fps(fps: float | None, last_t: float | None, now: float) -> float | None:
    """Smoothed frames/s of the face pipeline. None when unknown: first frame, or a gap > FPS_RESET_S."""
    if last_t is None or now <= last_t or now - last_t > FPS_RESET_S:
        return None
    instant = 1 / (now - last_t)
    return instant if fps is None else 0.7 * fps + 0.3 * instant


def liveness_band(local_score: float | None, live_pass: float | None = None, live_fail: float | None = None) -> str:
    """Classify local P(real) into 'pass', 'fail', 'uncertain', or 'unavailable' (protocol.md §2.6)."""
    hi = LIVE_PASS if live_pass is None else live_pass
    lo = LIVE_FAIL if live_fail is None else live_fail
    if local_score is None or math.isnan(local_score):
        return "unavailable"
    return "pass" if local_score >= hi else ("fail" if local_score < lo else "uncertain")


# ---- ONNX models (YuNet + SFace + 2-scale MiniFAS) --------------------------
class _Models:
    loaded, detector, recognizer, antispoof, antispoof_wide = False, None, None, None, None


_M = _Models()


def load_models(folder: Path | None = None) -> bool:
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
        if (fw := folder / "minifasnet_v2.onnx").exists() and fw.stat().st_size > 10_000:
            _M.antispoof_wide = ort.InferenceSession(str(fw), providers=["CPUExecutionProvider"])
    except Exception:
        log.warning("MiniFAS ONNX models not loaded")
    return _M.detector is not None and _M.recognizer is not None


def antispoof_ready() -> bool:
    load_models()
    return _M.antispoof is not None or _M.antispoof_wide is not None


def _square_crop(bgr, x: int, y: int, fw: int, fh: int, scale: float):
    import cv2
    h, w = bgr.shape[:2]
    sz = max(1, int(max(fw, fh) * scale))
    x0, y0 = int(x + fw / 2.0 - sz / 2.0), int(y + fh / 2.0 - sz / 2.0)
    sub = bgr[max(0, y0):min(h, y0 + sz), max(0, x0):min(w, x0 + sz)]
    return cv2.copyMakeBorder(
        sub, max(0, -y0), max(0, (y0 + sz) - h), max(0, -x0), max(0, (x0 + sz) - w), cv2.BORDER_REPLICATE,
    )


def score_local_liveness(bgr, x: int, y: int, fw: int, fh: int) -> tuple[float | None, dict[str, float]]:
    """Run local 2-scale anti-spoof ensemble: 1.5x tight texture + 2.7x wide bezel/context (fail-secure min)."""
    import cv2, numpy as np
    scores: dict[str, float] = {}
    if _M.antispoof is not None:
        crop = _square_crop(bgr, x, y, fw, fh, 1.5)
        interp = cv2.INTER_LANCZOS4 if 128 > crop.shape[0] else cv2.INTER_AREA
        rgb = cv2.cvtColor(cv2.resize(crop, (128, 128), interpolation=interp), cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        logits = _M.antispoof.run(None, {_M.antispoof.get_inputs()[0].name: np.transpose(rgb, (2, 0, 1))[None, ...]})[0][0]
        ex = np.exp(logits - np.max(logits))
        scores["tight"] = round(float((ex / np.sum(ex))[0]), 4)
    if _M.antispoof_wide is not None:
        # Minivision Silent-Face 2.7x: 80x80 BGR float32 [0..255], softmax class 1 = real
        wcrop = _square_crop(bgr, x, y, fw, fh, 2.7)
        img = cv2.resize(wcrop, (80, 80), interpolation=cv2.INTER_AREA).astype(np.float32)
        logits = _M.antispoof_wide.run(None, {_M.antispoof_wide.get_inputs()[0].name: np.transpose(img, (2, 0, 1))[None, ...]})[0][0]
        ex = np.exp(logits - np.max(logits))
        scores["wide"] = round(float((ex / np.sum(ex))[1]), 4)
    return (min(scores.values()) if scores else None), scores


def analyze(image_b64: str) -> tuple[list[float] | None, float | None, str | None, str | None]:
    """Run detect -> quality -> embed -> local liveness -> 2.5x 256px crop. Returns (emb, live_score, crop_b64, hint)."""
    load_models()
    if _M.detector is None or _M.recognizer is None:
        raise NotImplementedError("ONNX models missing in models/ — run scripts/download_models.py")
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
    x, y, fw, fh = (int(v) for v in face[:4])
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

    cloud_crop = _square_crop(bgr, x, y, fw, fh, 2.5)  # wider 2.5x crop so cloud VLM sees phone bezels/fingers/glare
    ok_jpg, buf = cv2.imencode(".jpg", cv2.resize(cloud_crop, (256, 256), interpolation=cv2.INTER_AREA), [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    crop_b64 = base64.b64encode(buf.tobytes()).decode() if ok_jpg else image_b64
    live_score, _ = score_local_liveness(bgr, x, y, fw, fh)
    return emb, live_score, crop_b64, None


def embed(image_b64: str) -> list[float] | None:
    return analyze(image_b64)[0]


GEMINI_PROMPT = (
    "Face anti-spoofing check for a smart parcel locker. Is this a REAL LIVE person physically in front of the camera, "
    "or a SPOOF (phone/tablet/laptop screen — bezels, fingers holding a device, glare, pixel grid, flat perspective — "
    'printed paper photo, or mask)? Reply JSON only: {"live": true|false, "score": 0.0..1.0, "reason": "5-word reason"}.'
)


def cloud_enabled() -> bool:
    return bool(LIVENESS_URL or GEMINI_API_KEY)


_HTTP_CACHE: tuple[tuple[int, type, float], object] | None = None


def _http_client(timeout: float):
    """Reuse one keep-alive AsyncClient per running event loop (avoids per-request TCP/TLS handshakes)."""
    global _HTTP_CACHE
    key = (id(asyncio.get_running_loop()), httpx.AsyncClient, timeout)
    if _HTTP_CACHE is not None and _HTTP_CACHE[0] == key and not getattr(_HTTP_CACHE[1], "is_closed", False):
        return _HTTP_CACHE[1]
    client = httpx.AsyncClient(timeout=timeout)
    _HTTP_CACHE = (key, client)
    return client


async def cloud_liveness(crop_b64: str, attempt_id: str | None = None, local_score: float | None = None) -> dict:
    """POST LIVENESS_URL (protocol.md §2.5.2), or call Gemini directly when GEMINI_API_KEY is set for testing.
    ponytail: direct Gemini from Pi is for testing only; keep API keys on Proxmox/Backend in production."""
    t = time.monotonic()
    if LIVENESS_URL:
        headers = {"Authorization": f"Bearer {LIVENESS_TOKEN}"} if LIVENESS_TOKEN else {}
        body = {k: v for k, v in (("image", crop_b64), ("attempt_id", attempt_id), ("local_score", local_score)) if v is not None}
        try:
            r = (await _http_client(LIVENESS_TIMEOUT_S).post(LIVENESS_URL, json=body, headers=headers)).raise_for_status().json()
        except (httpx.HTTPError, ValueError):
            return {"result": "unavailable"}
        if "live" not in r and "score" not in r:
            return {"result": "unavailable"}
        out = {"result": "pass" if r.get("live") else "fail", "stage": "cloud", "score": r.get("score"),
               "local_score": local_score, "latency_ms": int((time.monotonic() - t) * 1000)}
        if r.get("reason"):
            out["reason"] = str(r["reason"])[:80]
        return out
    if GEMINI_API_KEY:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
        payload = {
            "contents": [{"parts": [
                {"inline_data": {"mime_type": "image/jpeg", "data": crop_b64}},
                {"text": GEMINI_PROMPT},
            ]}],
            "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}},
        }
        try:
            r = (await _http_client(LIVENESS_TIMEOUT_S).post(url, json=payload, headers={"x-goog-api-key": GEMINI_API_KEY})).raise_for_status().json()
            parsed = json.loads(r["candidates"][0]["content"]["parts"][0]["text"])
            score = round(max(0.0, min(1.0, float(parsed.get("score", 1.0 if parsed.get("live") else 0.0)))), 4)
            live = bool(parsed.get("live")) and score >= CLOUD_LIVE_THRESHOLD
            reason = str(parsed.get("reason", ""))[:80]
        except Exception as err:
            log.warning("direct gemini liveness failed: %s", err)
            return {"result": "unavailable"}
        log.info("gemini liveness (%s): live=%s score=%.4f reason=%r", GEMINI_MODEL, live, score, reason)
        return {"result": "pass" if live else "fail", "stage": "cloud", "score": score,
                "local_score": local_score, "reason": reason, "latency_ms": int((time.monotonic() - t) * 1000)}
    return {"result": "unavailable"}


async def check_liveness(frame_b64: str, *, local_score: float | None = None, attempt_id: str | None = None) -> dict:
    """Two-stage liveness (protocol.md §2.6): local MiniFAS band first, cloud fallback if uncertain."""
    t0 = time.monotonic()
    if local_score is None and _M.antispoof is not None:
        try:
            local_score = await asyncio.to_thread(lambda f: analyze(f)[1], frame_b64)
        except NotImplementedError:
            local_score = None
    if local_score is not None:
        band = liveness_band(local_score)
        if band in ("pass", "fail") or (band == "uncertain" and not cloud_enabled()):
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
