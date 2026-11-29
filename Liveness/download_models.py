"""Download verified anti-spoofing ONNX models into Liveness/models/.
Run: uv run python download_models.py"""
from pathlib import Path
import urllib.request

MODELS = {
    # Wide-context (2.7x, 80x80 BGR [0..255], class 1 = real) — sees phone bezels/fingers around face
    "minifasnet_v2.onnx":
        "https://huggingface.co/garciafido/minifasnet-v2-anti-spoofing-onnx/resolve/main/minifasnet_v2.onnx",
    # Tight-context (1.5x, 128x128 RGB [0..1], class 0 = real) — 98.20% MiniFASNetV2-SE texture classifier
    "best_model_98.onnx":
        "https://github.com/facenox/face-antispoof-onnx/raw/main/models/best/98.20/best_model.onnx",
    # CelebA-Spoof ResNet-18 (1.6x, 128x128 RGB [0..255] NHWC, probs[0] = P(live), EER threshold P(live)>=0.67)
    "spoof_resnet18_s1.6_fp16.onnx":
        "https://huggingface.co/haroonx02/face-antispoofing-resnet18/resolve/main/onnx/spoof_resnet18_s1.6_fp16.onnx",
}


def main():
    dest = Path(__file__).resolve().parent / "models"
    dest.mkdir(exist_ok=True)
    for name, url in MODELS.items():
        target = dest / name
        if target.exists() and target.stat().st_size > 10_000:
            print(f"[ok] {name} ({target.stat().st_size // 1024} KB)")
            continue
        print(f"[download] {name} ...")
        urllib.request.urlretrieve(url, target)
        size = target.stat().st_size
        if size < 10_000:
            target.unlink(missing_ok=True)
            raise RuntimeError(f"downloaded {name} too small ({size} bytes)")
        print(f"[done] {name} ({size // 1024} KB)")


if __name__ == "__main__":
    main()
