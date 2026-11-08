# Anti-Fanum Tax Vault: backend

FastAPI API + bridge (the state machine and the only publisher of hardware commands). Specs: `../docs/`.

## Run with no hardware (mock mode)
```sh
cp .env.example .env                 # MOCK_MODE=1 is already set
docker compose up -d db              # TimescaleDB, applies ../docs/schema.sql on first start
uv run --env-file .env uvicorn app.main:app --port 9000
```
Port 9000 because Windows/Hyper-V reserves 7994-8893 on some machines. Use whatever is free, and keep `API_URL` in `.env` matching it.

Mock gives you:
- `POST /api/mock/login {"role": "recipient"|"admin"|"superadmin"|"pending", "user": "alice"|"bob"|"carol"}` returns a JWT. bob is banned, carol has an overdue parcel, and `pending` is a new Discord identity for the invite page.
- `POST /api/mock/scenario {"name": ...}`: `drop_ok`, `drop_door_not_opened`, `drop_no_weight`, `locker_full`, `interlock_refused`, `pickup_ok`, `pickup_parcel_left`, `pickup_face_fail_x3`, `enrol_phone_failed`, `forced_door`, `door_left_open`, `tilt`, `device_down:<node|gateway|camera|liveness_service|bridge>`, `devices_up`
- `POST /api/mock/advance {"hours": 25}` (time travel), `POST /api/mock/step` (run the minute job now)
- Known links: `/pickup/mock-pickup-token`, `/invite/mock-invite-token`

To reset the seed, run `docker compose down -v && docker compose up -d db`.

## Checks
```sh
uv run pytest                                   # bridge decision logic
uv run python tests/smoke_mock.py http://localhost:9000   # end to end, needs a fresh seed + running mock API
```

## Real locker (on the Pi)
1. Create the broker users once (one password each, matching `.env`):
   `docker run --rm -v ./mosquitto:/m eclipse-mosquitto:2.0.20 sh -c 'for u in api bridge node gateway; do mosquitto_passwd -b /m/passwd $u <password>; done; chown 1883:1883 /m/passwd /m/acl; chmod 600 /m/passwd /m/acl'`
2. Delete `MOCK_MODE` from `.env`, then fill in the Discord, JWT and MQTT values.
3. `docker compose --profile hardware up -d` starts db, api, mosquitto and bridge.

Real mode needs Linux, because aiomqtt does not run on the Windows Proactor loop. On Windows, use Docker.

## Removing mock mode
Delete `app/mock/`, the `if settings.MOCK_MODE` block at the end of `app/main.py`, and `MOCK_MODE` from `.env`.

## Not built yet
Admin endpoints, face pickup and Pi-camera enrolment in the bridge, Grafana, tailscale, and the TLS listener on mosquitto.
