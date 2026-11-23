"""Download the ONNX face models into Gateway/models/ (gitignored).
Run: uv run python scripts/download_models.py"""
from pathlib import Path
import urllib.request

MODELS = {
    "face_detection_yunet_2023mar.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
    "best_model.onnx":
        "https://github.com/facenox/face-antispoof-onnx/releases/download/v1.0.0/best_model.onnx",
    "minifasnet_v2.onnx":
        "https://huggingface.co/garciafido/minifasnet-v2-anti-spoofing-onnx/resolve/main/minifasnet_v2.onnx",
}


def main():
    dest = Path(__file__).resolve().parent.parent / "models"
    dest.mkdir(exist_ok=True)
    for name, url in MODELS.items():
        target = dest / name
        if target.exists() and target.stat().st_size > 10_000:
            print(f"[ok] {name} ({target.stat().st_size // 1024} KB)")
            continue
        print(f"[download] {name} from {url} ...")
        urllib.request.urlretrieve(url, target)
        size = target.stat().st_size
        if size < 10_000:
            target.unlink(missing_ok=True)
            raise RuntimeError(f"downloaded {name} is too small ({size} bytes; likely a Git LFS pointer)")
        print(f"[done] {name} ({size // 1024} KB)")


if __name__ == "__main__":
    main()
