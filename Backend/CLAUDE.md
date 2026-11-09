# Backend (branch `Backend`)

FastAPI API + bridge (the locker state machine) + PostgreSQL/TimescaleDB + Mosquitto config, deployed together on a cloud VM with Docker. Specs live outside this repo in the project's `docs/` folder (`1-backend-requirements.md`, `mqtt-topics.md`, `schema.sql`). Read the relevant spec before changing behaviour.

## Commands (run from this folder)
- DB: `docker compose up -d db`. Reset the seed with `docker compose down -v && docker compose up -d db`.
- API in mock mode: `uv run --env-file .env uvicorn app.main:app --port 9000`. Port 9000 because this Windows machine reserves 7994–8893.
- Unit tests: `uv run pytest`.
- End to end: `uv run python tests/smoke_mock.py http://localhost:9000`. It needs a **fresh seed**, `MOCK_SEED=1` (as in `.env.example`) and the running mock API. It locks the caller's IP out of courier codes for 15 min on purpose (reset the DB to clear it).
- Cloud: `--profile cloud` adds Caddy (HTTPS for `DOMAIN`, ports 80/443). Mock-mode demo: `docker compose --profile cloud up -d`.
- Real stack: add `--profile real` (broker + bridge). Needs `mosquitto/passwd` and `mosquitto/certs/` (both gitignored).
- Dashboard: Grafana is in its own `--profile dashboard`, served by Caddy at `https://<DOMAIN>/grafana/`. It refuses to start without `GRAFANA_ADMIN_PASSWORD`, and the `grafana_ro` role needs a one-time `ALTER ROLE ... LOGIN PASSWORD` (README, "Dashboard").
  - `grafana/dashboards/vault.json` and `grafana/provisioning/` are provisioned read-only. Edit the JSON, not the UI.
  - `grafana/demo-data.sql` fills the panels for a demo database only. Never run it once the real locker is connected.

## Architecture rules
- The API never commands hardware. It publishes `locker/web/request`; only the bridge (`app/bridge.py`) publishes `locker/node/cmd` and `locker/gateway/*` commands, and owns compartment state.
- Outcomes flow back as `locker/event/*`. `app/main.py:relay` maps them to SSE channels (`user:<id>`, `drop:<order>`, `pickup:<order>`, `admin`). In-app notifications go through `pg_notify`.
- Every unlock goes through `bridge._unlock()`, which refuses unless `interlock_ok()` passes. The check needs both doors of the compartment closed and the other latch locked; with no telemetry, there's no unlock. Don't add an unlock path around it.
- Face pickup (`on_face` → `_inside_unlock`):
  - Unlock only on match + liveness `pass`, and only the user's oldest stored parcel, one inside door per person.
  - Ignore a duplicate `attempt_id`.
  - Every error for a face job goes out as `locker/gateway/feedback` `denied` (inside `_flow`), never as a `locker/event/flow` error. That error would end the order's open link-pickup page.
- Raw SQL with asyncpg (`app/db.py` helpers). No ORM. `schema.sql` here is a **copy** of `docs/schema.sql`: change both.
- Errors are always `ApiError(status, code, message, **extra)` → `{"error": {code, message, ...}}`. The frontend branches on `code`.
- Phone enrollment: photos stay in API memory behind a one-time `/api/gateway/enroll/{token}` link that the Pi pulls. Never write photos to disk, the DB or MQTT.
- Face consent: `consent_at` is set only when photos are actually sent.

## Mock mode
Everything mock lives in `app/mock/` and is loaded only by the `if settings.MOCK_MODE` block at the end of `app/main.py`. Nothing else may import it. It must stay deletable in one step. The fake node/gateway speak the real MQTT payloads, so the real bridge runs unchanged. When you add a flow, add its scenario to `app/mock/hardware.py` and a check to `tests/smoke_mock.py`.

## Gotchas
- aiomqtt doesn't run on the Windows Proactor loop. Real (non-mock) mode only runs on Linux/Docker.
- Settings come from `os.environ` (`app/settings.py`); `uv run --env-file .env` loads them. Tuning knobs (`TTL_S`, `PRESENT_G`, …) are for real hardware, so keep them configurable.
- `rate_limit` and the enrollment photo store are in-memory: one API process only.
- Mosquitto reads `mosquitto/acl` only at startup. After changing a topic, restart `mosquitto` together with the bridge, and update the Pi in the same window, or messages are dropped silently.

## Style
Smallest change that works: stdlib and existing deps first, no new abstractions. Mark a deliberate shortcut with a `ponytail:` comment naming its limit. Non-trivial logic gets one runnable check: pure functions go in `tests/test_bridge.py`. Bridge handlers go in `tests/test_face_pickup.py`, whose rig fakes `db` and `bus` and runs handlers with `asyncio.run`, with no Docker needed. Flows go in the smoke test. Commit one purpose per commit, and keep the README's "To be done" list current.
