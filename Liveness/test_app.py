import base64
import cv2
import numpy as np
from fastapi.testclient import TestClient

import app as liveness_app


def _sample_jpg_b64() -> str:
    img = np.random.default_rng(0).integers(0, 255, (256, 256, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode()


def test_liveness_auth_validation_and_ensemble(monkeypatch):
    class FakeEns:
        providers = ["CUDAExecutionProvider"]
        wide = tight = resnet18 = deeppix = fourier = object()
        def score_bgr(self, _bgr):
            return {"wide_2.7x": 0.88, "tight_98": 0.82, "resnet18_celeba": 0.22,
                    "deeppixbis": 0.14, "fourier_celeba": 0.91}

    monkeypatch.setattr(liveness_app, "LIVENESS_TOKEN", "secret-tok")
    monkeypatch.setattr(liveness_app, "FUSION_MODE", "consensus")
    monkeypatch.setattr(liveness_app, "ENSEMBLE", FakeEns())
    client = TestClient(liveness_app.app)

    h = client.get("/health").json()
    assert h["ok"] is True and len(h["models"]) == 5
    assert client.post("/api/gateway/liveness", json={"image": _sample_jpg_b64()}).status_code == 401
    assert client.post("/api/gateway/liveness", headers={"Authorization": "Bearer secret-tok"},
                       json={"image": "not-base64!!!"}).status_code == 422

    r = client.post("/api/gateway/liveness", headers={"Authorization": "Bearer secret-tok"},
                    json={"attempt_id": "a1", "image": _sample_jpg_b64(), "local_score": 0.55})
    assert r.status_code == 200
    body = r.json()
    # consensus (2nd lowest of 5): sorted = [0.14, 0.22, 0.82, 0.88, 0.91] -> 0.22 < 0.5 -> spoof rejected
    assert body["live"] is False and body["score"] == 0.22

    # 1 noisy model dipping while 4/5 agree live -> consensus passes (no single-model false reject)
    class FakeEnsOneDip(FakeEns):
        def score_bgr(self, _bgr):
            return {"wide_2.7x": 0.92, "tight_98": 0.88, "resnet18_celeba": 0.94,
                    "deeppixbis": 0.18, "fourier_celeba": 0.85}
    monkeypatch.setattr(liveness_app, "ENSEMBLE", FakeEnsOneDip())
    r_ok = client.post("/api/gateway/liveness", headers={"Authorization": "Bearer secret-tok"},
                       json={"attempt_id": "a1b", "image": _sample_jpg_b64(), "local_score": 0.60})
    assert r_ok.status_code == 200 and r_ok.json()["live"] is True and r_ok.json()["score"] == 0.85


def test_liveness_fail_secure_ensemble_and_vlm_veto(monkeypatch):
    class FakeEns:
        providers = ["CPUExecutionProvider"]
        wide = tight = resnet18 = deeppix = fourier = object()
        def score_bgr(self, _bgr):
            return {"wide_2.7x": 0.90, "tight_98": 0.85, "resnet18_celeba": 0.88}

    # Case 1: ONNX thinks real, VLM spots phone -> fail-secure min() rejects spoof
    async def vlm_spoof(_img):
        return False, 0.05, "fingers holding phone screen"

    monkeypatch.setattr(liveness_app, "LIVENESS_TOKEN", "")
    monkeypatch.setattr(liveness_app, "ENSEMBLE", FakeEns())
    monkeypatch.setattr(liveness_app, "OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(liveness_app, "_ollama_vlm", vlm_spoof)
    client = TestClient(liveness_app.app)

    r = client.post("/api/gateway/liveness", json={"attempt_id": "a2", "image": _sample_jpg_b64(), "local_score": 0.72})
    assert r.status_code == 200
    body = r.json()
    assert body["live"] is False and body["score"] == 0.05 and body["reason"] == "fingers holding phone screen"

    # Case 2: VLM misses spoof (0.95) while ONNX catches it (0.04) -> fail-secure min() still rejects
    class FakeEnsSpoof(FakeEns):
        def score_bgr(self, _bgr):
            return {"wide_2.7x": 0.04, "tight_98": 0.62}
    async def vlm_miss(_img):
        return True, 0.95, "natural lighting"

    monkeypatch.setattr(liveness_app, "ENSEMBLE", FakeEnsSpoof())
    monkeypatch.setattr(liveness_app, "_ollama_vlm", vlm_miss)
    r2 = client.post("/api/gateway/liveness", json={"attempt_id": "a3", "image": _sample_jpg_b64(), "local_score": 0.55})
    assert r2.status_code == 200 and r2.json()["live"] is False and r2.json()["score"] == 0.04
