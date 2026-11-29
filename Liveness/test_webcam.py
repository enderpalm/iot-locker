# /// script
# requires-python = ">=3.11"
# dependencies = ["opencv-python", "httpx"]
# ///
"""Interactive webcam tester for the cloud Liveness service (protocol.md §2.5.2).
Run: uv run Liveness/test_webcam.py --url http://<VM_IP>:9000/api/gateway/liveness --token <TOKEN>
Keys: SPACE = test frame, a = toggle auto mode, q/ESC = quit."""
import argparse, base64, os, time, uuid
from pathlib import Path

import cv2, httpx

YUNET_DEFAULT = Path(__file__).resolve().parents[1] / "Gateway/models/face_detection_yunet_2023mar.onnx"


def load_yunet():
    if YUNET_DEFAULT.exists() and YUNET_DEFAULT.stat().st_size > 10_000:
        return cv2.FaceDetectorYN.create(str(YUNET_DEFAULT), "", (320, 320), 0.65, 0.3, 5000)
    return None


def crop_256(bgr, detector=None):
    """Match Pi's 2.5x reflect-padded 256x256 face crop (falls back to center square if YuNet missing)."""
    h, w = bgr.shape[:2]
    box = None
    if detector is not None:
        detector.setInputSize((w, h))
        _, faces = detector.detect(bgr)
        if faces is not None and len(faces):
            x, y, fw, fh = (int(v) for v in max(faces, key=lambda f: f[2] * f[3])[:4])
            box = (x, y, fw, fh)
            sz = max(1, int(max(fw, fh) * 2.5))
            x0, y0 = int(x + fw / 2.0 - sz / 2.0), int(y + fh / 2.0 - sz / 2.0)
            sub = bgr[max(0, y0):min(h, y0 + sz), max(0, x0):min(w, x0 + sz)]
            sq = cv2.copyMakeBorder(sub, max(0, -y0), max(0, y0 + sz - h), max(0, -x0), max(0, x0 + sz - w),
                                    cv2.BORDER_REFLECT_101)
            return cv2.resize(sq, (256, 256), interpolation=cv2.INTER_AREA), box
    sz = min(h, w)
    y0, x0 = (h - sz) // 2, (w - sz) // 2
    return cv2.resize(bgr[y0:y0 + sz, x0:x0 + sz], (256, 256), interpolation=cv2.INTER_AREA), None


def probe(client: httpx.Client, url: str, token: str, crop) -> dict:
    ok, buf = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    assert ok, "JPEG encode failed"
    b64 = base64.b64encode(buf.tobytes()).decode()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = {"attempt_id": str(uuid.uuid4()), "image": b64, "local_score": 0.5}
    t0 = time.perf_counter()
    try:
        r = client.post(url, json=body, headers=headers)
        rtt_ms = int((time.perf_counter() - t0) * 1000)
        r.raise_for_status()
        return {"ok": True, "rtt_ms": rtt_ms, **r.json()}
    except Exception as err:
        return {"ok": False, "rtt_ms": int((time.perf_counter() - t0) * 1000), "error": str(err)}


def main():
    p = argparse.ArgumentParser(description="Webcam tester for cloud Liveness service")
    p.add_argument("--url", default=os.environ.get("LIVENESS_URL", "http://127.0.0.1:9000/api/gateway/liveness"))
    p.add_argument("--token", default=os.environ.get("LIVENESS_TOKEN", ""))
    p.add_argument("--cam", type=int, default=0, help="OpenCV camera index (default 0)")
    p.add_argument("--timeout", type=float, default=10.0)
    p.add_argument("--once", action="store_true", help="Capture 1 frame headlessly, print result, and exit")
    args = p.parse_args()

    cap = cv2.VideoCapture(args.cam)
    if not cap.isOpened():
        raise SystemExit(f"Cannot open camera {args.cam}")
    det = load_yunet()
    print(f"[info] target={args.url} | crop={'YuNet 2.5x' if det else 'center square'}")

    with httpx.Client(timeout=args.timeout) as client:
        if args.once:
            for _ in range(5):  # let auto-exposure settle
                ok, frame = cap.read()
            if not ok:
                raise SystemExit("Failed to read camera frame")
            crop, _ = crop_256(frame, det)
            print(probe(client, args.url, args.token, crop))
            cap.release()
            return

        last, auto, next_auto = None, False, 0.0
        print("[keys] SPACE = test now | a = toggle auto (1.5s) | q/ESC = quit")
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            crop, box = crop_256(frame, det)
            disp = frame.copy()
            if box:
                x, y, fw, fh = box
                cv2.rectangle(disp, (x, y), (x + fw, y + fh), (0, 220, 255), 2)
            # Show the exact 256x256 crop sent to cloud in top-right corner
            thumb = cv2.resize(crop, (160, 160))
            disp[10:170, disp.shape[1] - 170:disp.shape[1] - 10] = thumb

            if last:
                if last["ok"]:
                    live = bool(last.get("live"))
                    col = (60, 220, 60) if live else (50, 60, 240)
                    verdict = f"{'LIVE' if live else 'SPOOF'}  score={last.get('score')}  RTT={last['rtt_ms']}ms (srv={last.get('latency_ms')}ms)"
                    detail = f"{last.get('scores')}  {last.get('reason', '')}".strip()
                else:
                    col, verdict, detail = (0, 180, 255), f"ERROR ({last['rtt_ms']}ms)", last["error"][:90]
                cv2.rectangle(disp, (0, 0), (disp.shape[1] - 180, 74), (20, 20, 20), -1)
                cv2.putText(disp, verdict, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.72, col, 2)
                cv2.putText(disp, detail, (12, 58), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (230, 230, 230), 1)

            hint = f"[SPACE] test | [a] auto={'ON' if auto else 'OFF'} | [q] quit"
            cv2.putText(disp, hint, (12, disp.shape[0] - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
            cv2.imshow("Liveness Service Tester", disp)

            key = cv2.waitKey(1) & 0xFF
            now = time.monotonic()
            if key in (ord("q"), 27):
                break
            if key == ord("a"):
                auto = not auto
                next_auto = now
            if key == ord(" ") or (auto and now >= next_auto):
                next_auto = now + 1.5
                last = probe(client, args.url, args.token, crop)
                if last["ok"]:
                    print(f"[{'LIVE ' if last.get('live') else 'SPOOF'}] score={last.get('score')} "
                          f"rtt={last['rtt_ms']}ms srv={last.get('latency_ms')}ms "
                          f"scores={last.get('scores')} reason={last.get('reason', '')!r}")
                else:
                    print(f"[ERR  ] rtt={last['rtt_ms']}ms {last['error']}")

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
