"""Self-hosted cloud liveness service (../protocol.md §2.5.2).
Runs a 2-scale passive ONNX ensemble (2.7x wide bezel/context + 1.5x tight 98.2% texture) on CPU or CUDA GPU,
with an optional Ollama VLM pass when OLLAMA_URL is configured on a GPU host. Never writes images to disk."""
import asyncio, base64, hmac, json, logging, os, time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import cv2, httpx, numpy as np, onnxruntime as ort
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, StringConstraints

e = os.environ.get
LIVENESS_TOKEN = e("LIVENESS_TOKEN", "")
CLOUD_LIVE_THRESHOLD = float(e("CLOUD_LIVE_THRESHOLD", "0.5"))
FUSION_MODE = e("FUSION_MODE", "consensus").lower()   # consensus (4/5), min (strict), or median (majority)
MODELS_DIR = Path(e("MODELS_DIR", Path(__file__).resolve().parent / "models"))
OLLAMA_URL, OLLAMA_MODEL = e("OLLAMA_URL", "").rstrip("/"), e("OLLAMA_MODEL", "qwen2.5vl:7b")

log = logging.getLogger("liveness")
logging.basicConfig(level=logging.INFO)
_HTTP: httpx.AsyncClient | None = None
_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    global _HTTP
    ens = get_ensemble()  # preload all ONNX sessions & warm CUDA/cuDNN kernels before Request #1
    try:
        ens.score_bgr(np.full((256, 256, 3), 128, dtype=np.uint8))
    except Exception:
        pass
    _HTTP = httpx.AsyncClient(timeout=8.0)
    if OLLAMA_URL:
        try:
            await _HTTP.post(f"{OLLAMA_URL}/api/generate",
                             json={"model": OLLAMA_MODEL, "prompt": "", "keep_alive": -1,
                                   "options": {"num_ctx": 1024}}, timeout=120.0)
            log.info("warmed up ollama model %s (keep_alive=-1, num_ctx=1024)", OLLAMA_MODEL)
        except Exception as err:
            log.warning("ollama warmup failed (%s); will retry on first request", err)
    try:
        yield
    finally:
        await _HTTP.aclose()
        _HTTP = None


app = FastAPI(title="Anti-Fanum Tax Vault — Cloud Liveness", lifespan=_lifespan)

VLM_PROMPT = (
    "Inspect this security camera crop for a face presentation attack (a photo or video shown on a phone/tablet/monitor "
    "or printed on paper instead of a live person standing in front of the camera). "
    "Answer strictly in JSON with these exact booleans:\n"
    '{"screen_or_bezel": bool, "fingers_holding_device_or_photo": bool, "printed_paper_or_flat_photo": bool, '
    '"screen_glare_or_pixels": bool, "real_person_not_on_screen": bool, "reason": "max 6 words"}\n'
    "If ANY phone edge, bezel, screen border, hand/fingers holding a phone or paper, or flat screen reflection is visible, "
    "set the matching cue to true and real_person_not_on_screen to false."
)


def _softmax(logits: np.ndarray) -> np.ndarray:
    ex = np.exp(logits - np.max(logits))
    return ex / np.sum(ex)


def _center_crop(bgr: np.ndarray, frac: float) -> np.ndarray:
    h, w = bgr.shape[:2]
    m_y, m_x = int(h * (1.0 - frac) / 2.0), int(w * (1.0 - frac) / 2.0)
    return bgr[m_y:max(m_y + 1, h - m_y), m_x:max(m_x + 1, w - m_x)]


def fuse_scores(scores: dict[str, float], mode: str = FUSION_MODE) -> float:
    vals = sorted(scores.values())
    if mode == "min" or len(vals) <= 3:
        return round(vals[0], 4)
    if mode == "median":
        return round(vals[len(vals) // 2], 4)
    # consensus: 2nd-lowest score (for 5 models, 4/5 must pass; 1 noisy model won't false-reject, any 2 veto)
    return round(vals[1], 4)


class Ensemble:
    def __init__(self, folder: Path = MODELS_DIR):
        if hasattr(ort, "preload_dlls"):
            try:
                ort.preload_dlls()
            except Exception as err:
                log.debug("ort.preload_dlls skipped: %s", err)
        avail = ort.get_available_providers()
        providers = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in avail] or ["CPUExecutionProvider"]
        self.wide = self._load(folder / "minifasnet_v2.onnx", providers)
        self.tight = self._load(folder / "best_model_98.onnx", providers)
        self.resnet18 = self._load(folder / "spoof_resnet18_s1.6_fp16.onnx", providers)
        self.deeppix = self._load(folder / "deeppixbis.onnx", providers)
        self.fourier = self._load(folder / "fourier_celeba.onnx", providers)
        active = next((s.get_providers() for s in (self.resnet18, self.deeppix, self.wide, self.tight, self.fourier) if s), providers)
        self.providers = active

    @staticmethod
    def _load(path: Path, providers: list[str]):
        if path.exists() and path.stat().st_size > 10_000:
            sess = ort.InferenceSession(str(path), providers=providers)
            log.info("loaded %s (%s)", path.name, sess.get_providers()[0])
            return sess
        log.warning("missing model %s", path)
        return None

    def score_bgr(self, bgr: np.ndarray) -> dict[str, float]:
        out: dict[str, float] = {}
        if self.wide is not None:
            # Minivision Silent-Face 2.7x: 80x80 BGR float32 in [0..255], class 1 = real
            img = cv2.resize(bgr, (80, 80), interpolation=cv2.INTER_AREA).astype(np.float32)
            logits = self.wide.run(None, {self.wide.get_inputs()[0].name: np.transpose(img, (2, 0, 1))[None, ...]})[0][0]
            out["wide_2.7x"] = round(float(_softmax(logits)[1]), 4)
        if self.tight is not None:
            # MiniFASNetV2-SE 98.2%: inner 60% (1.5x / 2.5x) -> 128x128 RGB [0..1], class 0 = real
            inner = _center_crop(bgr, 0.60)
            interp = cv2.INTER_LANCZOS4 if 128 > inner.shape[0] else cv2.INTER_AREA
            rgb = cv2.cvtColor(cv2.resize(inner, (128, 128), interpolation=interp), cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            logits = self.tight.run(None, {self.tight.get_inputs()[0].name: np.transpose(rgb, (2, 0, 1))[None, ...]})[0][0]
            out["tight_98"] = round(float(_softmax(logits)[0]), 4)
        if self.resnet18 is not None:
            # CelebA-Spoof ResNet-18: inner 64% (1.6x / 2.5x) -> 128x128 RGB [0..255] NHWC, probs[0] = P(live)
            inner = _center_crop(bgr, 0.64)
            rgb = cv2.cvtColor(cv2.resize(inner, (128, 128), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB).astype(np.float32)
            probs = self.resnet18.run(None, {self.resnet18.get_inputs()[0].name: rgb[None, ...]})[0][0]
            out["resnet18_celeba"] = round(float(probs[0]), 4)
        if self.deeppix is not None:
            # DeepPixBiS DenseNet-161 OULU-NPU: inner 50% (~1.25x) -> 224x224 RGB ImageNet-norm, mean(14x14 map) = P(live)
            inner = _center_crop(bgr, 0.50)
            rgb = cv2.cvtColor(cv2.resize(inner, (224, 224), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            norm = (rgb - _IMAGENET_MEAN) / _IMAGENET_STD
            pixel_map = self.deeppix.run(None, {self.deeppix.get_inputs()[0].name: np.transpose(norm, (2, 0, 1))[None, ...]})[0]
            out["deeppixbis"] = round(float(np.mean(pixel_map)), 4)
        if self.fourier is not None:
            # Fourier-supervised CelebA-Spoof CNN: inner 60% (1.5x / 2.5x) -> 128x128 RGB [0..1], class 0 = real
            inner = _center_crop(bgr, 0.60)
            rgb = cv2.cvtColor(cv2.resize(inner, (128, 128), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            logits = self.fourier.run(None, {self.fourier.get_inputs()[0].name: np.transpose(rgb, (2, 0, 1))[None, ...]})[0][0]
            out["fourier_celeba"] = round(float(_softmax(logits)[0]), 4)
        return out


ENSEMBLE: Ensemble | None = None


def get_ensemble() -> Ensemble:
    global ENSEMBLE
    if ENSEMBLE is None:
        ENSEMBLE = Ensemble()
    return ENSEMBLE


class LivenessIn(BaseModel):
    attempt_id: str | None = None
    image: Annotated[str, StringConstraints(max_length=2_000_000)]
    local_score: float | None = None


async def _ollama_vlm(image_b64: str) -> tuple[bool, float, str]:
    body = {
        "model": OLLAMA_MODEL, "prompt": VLM_PROMPT, "images": [image_b64],
        "format": "json", "stream": False, "keep_alive": -1,
        "options": {"num_ctx": 1024, "temperature": 0, "num_predict": 80},
    }
    if _HTTP is not None:
        r = (await _HTTP.post(f"{OLLAMA_URL}/api/generate", json=body)).raise_for_status().json()
    else:
        async with httpx.AsyncClient(timeout=8.0) as h:
            r = (await h.post(f"{OLLAMA_URL}/api/generate", json=body)).raise_for_status().json()
    parsed = json.loads(r["response"])
    cue_keys = ("screen_or_bezel", "fingers_holding_device_or_photo",
                "printed_paper_or_flat_photo", "screen_glare_or_pixels")
    spoof_cues = [k for k in cue_keys if bool(parsed.get(k))]
    real_flag = bool(parsed.get("real_person_not_on_screen", parsed.get("live", False)))
    live = (not spoof_cues) and real_flag
    score = 0.05 if spoof_cues else (0.95 if live else 0.25)
    reason = str(parsed.get("reason", ""))[:80]
    if spoof_cues and not reason:
        reason = ",".join(spoof_cues)[:80]
    return live, score, reason


@app.get("/health")
def health():
    ens = get_ensemble()
    loaded = [name for name, sess in (
        ("wide_2.7x", ens.wide), ("tight_98", ens.tight), ("resnet18_celeba", ens.resnet18),
        ("deeppixbis", ens.deeppix), ("fourier_celeba", ens.fourier),
    ) if sess is not None]
    return {"ok": bool(loaded) or bool(OLLAMA_URL), "models": loaded, "fusion": FUSION_MODE,
            "ollama": OLLAMA_MODEL if OLLAMA_URL else None, "providers": ens.providers}


@app.post("/api/gateway/liveness")
async def liveness(body: LivenessIn, authorization: str | None = Header(None)):
    if LIVENESS_TOKEN:
        tok = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
        if not hmac.compare_digest(tok, LIVENESS_TOKEN):
            raise HTTPException(401, "Invalid liveness token")
    try:
        raw = base64.b64decode(body.image, validate=True)
    except Exception:
        raise HTTPException(422, "image: invalid base64")
    if len(raw) < 1000:
        raise HTTPException(422, "image: too small")
    bgr = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise HTTPException(422, "image: invalid jpeg")

    t0 = time.monotonic()
    reason, vlm_res = "", None
    if OLLAMA_URL:
        scores, vlm_out = await asyncio.gather(
            asyncio.to_thread(get_ensemble().score_bgr, bgr),
            _ollama_vlm(body.image),
            return_exceptions=True,
        )
        scores = scores if isinstance(scores, dict) else {}
        if isinstance(vlm_out, Exception):
            log.warning("ollama vlm failed: %s", vlm_out)
            if not scores:
                raise HTTPException(503, "Liveness backend unavailable")
        else:
            vlm_live, vlm_score, reason = vlm_out
            scores["vlm"] = vlm_score
            vlm_res = (vlm_live, vlm_score)
    else:
        scores = await asyncio.to_thread(get_ensemble().score_bgr, bgr)
    if not scores:
        raise HTTPException(503, "No liveness models loaded")

    # Ensemble fusion across all loaded specialized models (and optional VLM veto).
    score = fuse_scores(scores, FUSION_MODE)
    if vlm_res is not None and not vlm_res[0]:
        score = min(score, vlm_res[1])
    live = score >= CLOUD_LIVE_THRESHOLD and (vlm_res is None or vlm_res[0])
    ms = int((time.monotonic() - t0) * 1000)
    model_name = "+".join(scores.keys())
    log.info("liveness attempt=%s local=%s score=%.4f live=%s scores=%s ms=%d",
             body.attempt_id, body.local_score, score, live, scores, ms)
    resp = {"live": live, "score": score, "model": model_name, "scores": scores, "latency_ms": ms}
    if reason:
        resp["reason"] = reason
    return resp
