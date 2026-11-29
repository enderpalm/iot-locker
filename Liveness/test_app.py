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
        providers = ["CPUExecutionProvider"]
        wide, tight = object(), object()
        def score_bgr(self, _bgr):
            return {"wide_2.7x": 0.88, "tight_98": 0.22}

    monkeypatch.setattr(liveness_app, "LIVENESS_TOKEN", "secret-tok")
    monkeypatch.setattr(liveness_app, "ENSEMBLE", FakeEns())
    client = TestClient(liveness_app.app)

    assert client.get("/health").json()["ok"] is True
    assert client.post("/api/gateway/liveness", json={"image": _sample_jpg_b64()}).status_code == 401
    assert client.post("/api/gateway/liveness", headers={"Authorization": "Bearer secret-tok"},
                       json={"image": "not-base64!!!"}).status_code == 422

    r = client.post("/api/gateway/liveness", headers={"Authorization": "Bearer secret-tok"},
                    json={"attempt_id": "a1", "image": _sample_jpg_b64(), "local_score": 0.55})
    assert r.status_code == 200
    body = r.json()
    # min(0.88, 0.22) = 0.22 < 0.5 -> spoof rejected
    assert body["live"] is False and body["score"] == 0.22 and body["model"] == "wide_2.7x+tight_98"


def test_liveness_vlm_tiebreaker_and_keep_alive(monkeypatch):
    class FakeEns:
        providers = ["CPUExecutionProvider"]
        wide, tight = object(), object()
        def score_bgr(self, _bgr):
            return {"wide_2.7x": 0.42, "tight_98": 0.85}

    seen = {}
    async def fake_vlm(_img):
        seen["called"] = True
        return True, 0.94, "real person in dim room"

    monkeypatch.setattr(liveness_app, "LIVENESS_TOKEN", "")
    monkeypatch.setattr(liveness_app, "ENSEMBLE", FakeEns())
    monkeypatch.setattr(liveness_app, "OLLAMA_URL", "http://127.0.0.1:11434")
    monkeypatch.setattr(liveness_app, "_ollama_vlm", fake_vlm)
    client = TestClient(liveness_app.app)

    r = client.post("/api/gateway/liveness", json={"attempt_id": "a2", "image": _sample_jpg_b64(), "local_score": 0.42})
    assert r.status_code == 200 and seen["called"]
    body = r.json()
    assert body["live"] is True and body["score"] == 0.94 and body["scores"]["vlm"] == 0.94
    assert body["reason"] == "real person in dim room"
