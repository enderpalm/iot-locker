FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml ./
RUN uv sync --no-dev \
 && uv pip uninstall --python .venv/bin/python onnxruntime \
 && uv pip install --python .venv/bin/python --no-cache \
      "onnxruntime-gpu>=1.21" \
      nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cuda-runtime-cu12 \
      nvidia-cufft-cu12 nvidia-curand-cu12 nvidia-cusolver-cu12 nvidia-cusparse-cu12

COPY download_models.py app.py ./
RUN .venv/bin/python download_models.py

EXPOSE 8090
CMD [".venv/bin/uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8090"]
