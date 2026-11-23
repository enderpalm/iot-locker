FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.6 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml ./
RUN uv sync --no-dev

COPY download_models.py app.py ./
RUN uv run python download_models.py

EXPOSE 8090
CMD ["uv", "run", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8090"]
