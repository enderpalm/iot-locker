# Anti-Fanum Tax Vault: backend

This is the server for the smart parcel locker. It runs on a cloud host, together with the MQTT broker. The locker's own devices (the ESP32 node and the Raspberry Pi gateway in the `Gateway` branch) connect out to it, so nothing has to connect in to the locker. It does three jobs:

1. **Web API** for the website. People sign in, create orders, get notifications, and the courier and pickup pages run through it.
2. **Bridge**, the "brain" of the locker. It decides which compartment to use, sends the unlock commands to the hardware, and watches the weight and door sensors to tell when a parcel went in or came out.
3. **Database** (PostgreSQL + TimescaleDB). It stores users, orders, notifications, alerts and sensor history.

You don't need any hardware to work on it. **Mock mode** fakes the locker so the frontend can be built and tested on a laptop.

## How the pieces talk

```
 Website ──HTTP──▶  API  ──MQTT "please unlock"──▶  Bridge  ──MQTT cmd──▶  Locker hardware
    ▲                │                                │  ▲                      │
    └──live updates──┘◀──MQTT "parcel stored" etc.────┘  └──door/weight data────┘
       (SSE)                                          writes to the database
```

- The API never talks to the hardware directly. It asks the bridge, and the bridge is the only thing allowed to send hardware commands.
- When something happens, like a parcel being stored, the bridge publishes an event. The API passes it to the website as a live update (Server-Sent Events).
- The Pi gateway does the face recognition. For phone enrollment the API can't reach the Pi, so the Pi pulls the photos: the API holds them in memory behind a one-time 2-minute link, the bridge sends that link to the gateway over MQTT, and the gateway downloads them, keeps only face embeddings, and reports back. Photos never go over MQTT or touch disk.
- In mock mode the MQTT broker is replaced by an in-memory queue. The real bridge runs inside the API process, talking to a fake locker.

The specs it was built from (the MQTT topics, requirements and schema) live in the project's `docs/` folder, which is outside this repo. `schema.sql` here is a copy of `docs/schema.sql`, so if you change one, change the other.

## Quick start (mock mode, no hardware)

You need [Docker](https://docs.docker.com/get-docker/) and [uv](https://docs.astral.sh/uv/).

```sh
cp .env.example .env                                     # MOCK_MODE=1 and MOCK_SEED=1 (demo users) are already set
docker compose up -d db                                  # starts the database and creates the tables
uv run --env-file .env uvicorn app.main:app --port 9000  # starts the API with the fake locker
```

Check it's up: open http://localhost:9000/api/health/mode. It should return `{"mock": true}`. The interactive API docs are at http://localhost:9000/docs.

Port 9000 is used because Windows sometimes reserves ports 7994–8893. Any free port works, as long as `API_URL` in `.env` matches it.

## Playing with mock mode

The mock adds a few extra endpoints under `/api/mock/`. You can try them from the `/docs` page.

| What you want | Call |
|---|---|
| Sign in without Discord | `POST /api/mock/login` with `{"role": "recipient", "user": "alice"}`. It returns a token; send it as `Authorization: Bearer <token>`. |
| Test different users | `alice` is a normal user, `bob` is banned, and `carol` has an overdue parcel. Roles: `recipient`, `admin`, `superadmin`, and `pending` (a new person on the invite page). |
| Make the locker misbehave | `POST /api/mock/scenario` with `{"name": "..."}`. See the list below. |
| Jump forward in time | `POST /api/mock/advance` with `{"hours": 25}`. Codes expire, and parcels become late or overdue. |
| Run the every-minute job now | `POST /api/mock/step` |
| Ready-made links | Pickup page: `mock-pickup-token`. Invite page: `mock-invite-token`. |

Scenarios:
- **Drop-off:** `drop_ok` (the default), `drop_door_not_opened`, `drop_no_weight`, `locker_full`, `interlock_refused`
- **Pickup:** `pickup_ok`, `pickup_parcel_left`, `pickup_face_ok`, `pickup_liveness_fail`, `pickup_face_fail_x3`
- **Alerts:** `forced_door`, `door_left_open`, `tilt`
- **Devices:** `device_down:node` (also `gateway`, `camera`, `liveness_service`, `bridge`), `devices_up`
- **Face enrollment:** `enroll_phone_failed`, `enroll_pi_failed` (Pi camera, from the admin page), `enroll_pi_ok` to reset

A typical drop-off test:
1. Log in as alice and `POST /api/orders` with `{"delivery_app": "Grab"}`. You get a 3-digit code.
2. As the courier, `POST /api/drop/lookup` with `{"code": "<code>", "session_key": "anything"}`.
3. Open `GET /api/drop/<session_id>/events` and watch `compartment_assigned`, then `door_closed`, then `stored`.
4. Alice's notifications (`GET /api/notifications`) now contain the pickup link.

To start again with fresh data, run `docker compose down -v && docker compose up -d db`.

## Tests

```sh
uv run pytest                                             # unit tests for the bridge's decisions
uv run python tests/smoke_mock.py http://localhost:9000   # full walk-through against a running mock API
```

The smoke test needs a freshly reset database (see above) and the mock API running. Run it last, because it ends by locking your IP out of courier code entry for 15 minutes on purpose.

## Where things are

```
app/
  main.py        app setup, error format, and the relay from bridge events to live updates
  settings.py    every setting and tuning knob, read from .env
  bridge.py      the locker state machine (run on its own with: python -m app.bridge)
  jobs.py        every-minute job: late/overdue marks, code expiry, ending bans
  auth.py        Discord login, JWT tokens, roles, rate limit
  notify.py      in-app notifications, Discord DMs and channel cards
  discord_bot.py Discord gateway: online status, /status and /overdue, alert Acknowledge button
  bus.py         MQTT publish/subscribe
  sse.py         live updates to the browser
  db.py          database connection helpers
  routes/        the HTTP endpoints: me, orders, courier (drop and pickup), invite
  mock/          fake hardware, seed data and /api/mock/*. Only loaded when MOCK_MODE=1.
tests/           bridge unit tests and the mock smoke test
mosquitto/       MQTT broker config, the access rules for each device, sync-cert.sh (broker certificate from Caddy)
schema.sql       database tables, applied when the db container is created
setup.md         step-by-step guide for the Lightsail VM: install, update, backups, cost
mqtt.md          step-by-step guide for the broker and the Pi gateway, with a test for every topic
```

## Settings (`.env`)

`.env.example` lists every setting with a comment. The ones that matter:

- `MOCK_MODE=1` turns on the fake locker. Delete the line on the real locker.
- `MOCK_SEED=1` (only with `MOCK_MODE`) adds demo users and orders and the no-Discord dev login, for local development and the smoke test. **Leave it unset on a deployment that real people sign in to:** accounts then come from Discord (set `SUPERADMIN_DISCORD_ID`), and the `/api/mock/*` tools need a superadmin. The superadmin also gets a "Wipe test data" button on the Health page that erases everything except the users (mock mode only).
- `JWT_SECRET` signs login tokens. Use a long random string in production.
- `FRONTEND_URL` is where the website runs. It's used for CORS and login redirects.
- `API_URL` is this server's public address. Discord sends people back to `API_URL/api/auth/discord/callback`.
- `DISCORD_*` and `SUPERADMIN_DISCORD_ID` come from the Discord developer portal and your own Discord user ID.
- `DISCORD_LOG_CHANNEL_ID` and `DISCORD_ALERT_CHANNEL_ID` are server channels the bot posts to (Developer Mode on, right-click the channel, Copy Channel ID). The bot needs View Channel, Send Messages and Embed Links there. Empty turns a channel off. All messages are cards (embeds).
  - Log: a compartment becoming occupied (parcel delivered) and freed (picked up or taken out by an admin), with how long the parcel was inside, plus a daily summary at `SUMMARY_HOUR` in `LOCKER_TZ`.
  - Alerts: security alerts (forced door, tamper, wrong codes, ...) with an Acknowledge button, and the node, gateway or bridge going offline and coming back. Only a locker admin whose Discord account is linked can acknowledge; others get a private "admins only" reply.
  - With a bot token, the API stays connected to Discord (`app/discord_bot.py`): the bot shows online with a "Watching 1/2 compartments free" status (red while alerts are open), and answers `/status` and `/overdue`. Discord shows these commands only to members with Manage Server; change that in Server Settings > Integrations. Run one API per bot token: two connected APIs both answer every command.
  - Status channels: in the log channel's server the bot keeps a "📊 VAULT STATUS" category with three locked voice channels whose names read "📦 Vault Occupied: 1/2", "🔴 Compartment 1: Occupied" and "🟢 Compartment 2: Available". Voice, because text channel names can't hold spaces or capitals; locked, because @everyone is denied Connect. Needs the bot's Manage Channels permission, and View Channel on the log channel. Discord allows 2 renames per channel per 10 minutes, so a name can lag in a burst. Delete a channel and the bot makes it again. The bot keeps the category at the top of the server: it moves it back if another category is dragged above it (channels outside any category always show above all categories, so move those into one). A missing permission is retried every 30 s, so no restart is needed after fixing it.
  - Test both from the admin Health page ("Test Discord", `POST /api/admin/discord/test`).
  - Messages use order and user numbers only, never names.
- Tuning knobs such as `TTL_S` (seconds a door stays unlocked) and `PRESENT_G` (grams that count as "a parcel is there") can be changed without touching code. Real scales and doors may need them adjusted.

## Deploying to the cloud

**Step-by-step Lightsail guide, with updating, backups, pausing and cost: [setup.md](setup.md).** The summary below is the short version.

Both ways need a Linux VM with Docker (any VPS: 1 vCPU and 1 GB RAM is enough), with ports 80 and 443 open. Caddy (`--profile cloud`) gives the API HTTPS with a free Let's Encrypt certificate. You don't need to buy a domain: `<your-ip-with-dashes>.sslip.io` (for example `203-0-113-7.sslip.io`) points at your VM.

### Mock mode (demo, no hardware)

Anyone who can open the site can sign in as any demo user, **including the superadmin**, and run mock scenarios. The data is fake, so that's fine for a demo; just don't put real people's data in it.

1. Get the code onto the VM. The repo is private, so either:
   - run `gh auth login` on the VM, then `gh repo clone enderpalm/iot-locker -- -b Backend && cd iot-locker/Backend` (a classic token with `repo` scope also works; fine-grained tokens can't reach a repo you're only a collaborator on), or
   - copy it from your laptop: `scp -r Backend/Backend <user>@<vm-ip>:~/locker` (skip `.venv/`), then `cd ~/locker`.
2. `cp .env.example .env`, then set:
   ```
   MOCK_MODE=1
   # no MOCK_SEED: real Discord sign-in on the simulated locker. Needs the Discord values and SUPERADMIN_DISCORD_ID below.
   JWT_SECRET=<64 random chars: openssl rand -hex 32>
   DB_PASSWORD=<random>         # set before the first `up`, the database keeps it
   DOMAIN=203-0-113-7.sslip.io
   API_URL=https://203-0-113-7.sslip.io
   FRONTEND_URL=https://<your-project>.vercel.app   # exact, no trailing slash
   ```
   Discord values are optional in mock mode. With them, real Discord sign-in works next to the demo buttons. Add `https://<DOMAIN>/api/auth/discord/callback` to the app's redirects.
3. `docker compose --profile cloud up -d --build`
4. Check: `curl https://<DOMAIN>/api/health/mode` returns `{"mock":true}`. The first start can take a minute while Caddy gets the certificate (`docker compose logs caddy`).
5. Deploy the frontend (see the `Frontend` branch README) with `VITE_API_URL=https://<DOMAIN>`.

To update: `git pull && docker compose --profile cloud up -d --build`. To reset the demo data: `docker compose down -v` then step 3. `-v` deletes the database volume, and mock mode seeds a fresh one on start. Caddy's certificates are in their own volume, so `-v` also removes those; it's fine now and then, but Let's Encrypt limits how often you can re-issue. To keep them, run `docker compose down`, `docker volume rm backend_pgdata` (check the name with `docker volume ls`), then step 3.

### Real locker

**Step-by-step guide for the broker, the Pi gateway and a test for every MQTT topic: [mqtt.md](mqtt.md).** In short:

1. Do the mock-mode steps above. `API_URL` must be the public HTTPS address, because the gateway downloads enrollment photos from it.
2. Give each broker user (`api`, `bridge`, `node`, `gateway`) its own random password. The `api` and `bridge` passwords go in `.env` (`MQTT_PASSWORD`, `MQTT_BRIDGE_PASSWORD`), the other two on the devices (mqtt.md, step 2.2).
3. Broker certificate: `sudo sh mosquitto/sync-cert.sh` copies Caddy's certificate for `DOMAIN` into `mosquitto/certs/` (gitignored). Run it daily from cron so the broker follows Caddy's renewals (mqtt.md, step 2.3).
4. Open port 8883 (MQTT over TLS). Port 1883 stays inside Docker.
5. Delete `MOCK_MODE` from `.env`, then `docker compose --profile cloud --profile real up -d --build`. This starts the database, API, Caddy, broker and bridge.

The ESP32 node and the Pi gateway connect to `<DOMAIN>:8883`, each with its own broker username and password.

Real mode needs Linux, because the MQTT library doesn't run on Windows' default event loop. On Windows, run it through Docker.

To remove mock mode entirely, delete `app/mock/`, the `if settings.MOCK_MODE` block at the end of `app/main.py`, and `MOCK_MODE` from `.env`.

## Dashboard

Grafana shows live and historical sensor data (load cells, doors, presence, alerts, pickups). It reads only views and time series through the read-only database role `grafana_ro`, so it never sees names.

Grafana has its own profile, `dashboard`, so a routine `--profile cloud` update never starts it with a default password. Without the profile, `/grafana/` just returns 502. Do the steps in this order:

1. Set `GRAFANA_ADMIN_PASSWORD` and `GRAFANA_DB_PASSWORD` in `.env`.
2. Give the database role its password, once: `docker compose exec db psql -U vault -d vault -c "ALTER ROLE grafana_ro LOGIN PASSWORD '<GRAFANA_DB_PASSWORD>'"`
3. `docker compose --profile cloud --profile dashboard up -d grafana caddy`
4. Open `https://<DOMAIN>/grafana/` and log in as `admin` with `GRAFANA_ADMIN_PASSWORD`. The dashboard is "Anti-Fanum Tax Vault" in the folder "Vault".

Grafana refuses to start without `GRAFANA_ADMIN_PASSWORD`. If it was ever started without one, the password is already stored in `grafanadata`: reset it once with `docker compose exec grafana grafana cli admin reset-admin-password <new>`.

The real locker doesn't exist yet, so fill the panels with demo data. Use it only on a demo database, before the real locker is connected. Re-running tops up the demo rows (another copy of the sensor rows each time); it doesn't reset the sensor history.

`docker compose exec -T db psql -U vault -d vault < grafana/demo-data.sql`

## To be done

**Missing features**
- [x] Admin endpoints (`app/routes/admin.py`): overview, orders and overdue, takeout, users (role, warning, timeout, delete), Pi-camera face capture, alerts, invites, health, and `/api/events/admin`.
- [x] Face pickup in the bridge: a match with liveness pass unlocks the user's oldest stored parcel (mock scenarios `pickup_face_ok`, `pickup_liveness_fail`).
- [ ] Pi-camera enrollment: the API, bridge and mock are done (`gateway/enroll/cmd capture`). The real gateway doesn't handle `capture` yet, and the bridge doesn't refuse while the camera is busy with a pickup.
- [ ] Health: Device status changes aren't pushed on `/api/events/admin` yet, so the health page has to re-fetch.
- [ ] Discord channel posts have no queue: a burst past Discord's rate limit loses messages after 3 tries. A stopped bridge is noticed by the API's minute job, so the alert can take up to 90 s.
- [x] Grafana dashboard for live and historical sensor data, with demo data (see Dashboard). It needs checking against the real locker's data.
- [x] `GET /api/admin/dashboard?range=6h|24h|7d|30d` gives the same panels to the website's own dashboard page. Grafana is kept as a backup.
- [ ] The face model and camera on the Pi (see the `Gateway` branch). The gateway's MQTT and enrollment plumbing works, but `embed()` is a stub.

**Deployment**
- [x] Cloud VM: AWS Lightsail, running mock mode with real Discord sign-in behind Caddy's HTTPS ([setup.md](setup.md)).
- [x] Broker certificate renewal: `mosquitto/sync-cert.sh` from a daily cron job copies Caddy's renewed certificate and restarts the broker ([mqtt.md](mqtt.md), step 2.3).
- [ ] Switch the VM to the real locker and connect the Pi gateway ([mqtt.md](mqtt.md), sections 2 to 4).
- [ ] The ESP32 node firmware has to connect with TLS to port 8883 (it used plain 1883 on the LAN before).

Tip: some Windows machines reserve ports 8000 and 8883, so run the API on 9000 locally. A Linux host doesn't have this problem.

**Known limits** (fine for one locker, revisit if it grows)
- [ ] Enrollment photos waiting for the gateway are held in API memory, so this only works with one API process.
- [ ] The rate limiter lives in memory, so it resets on restart and isn't shared between API copies.
- [ ] Live updates don't resend missed events after a reconnect (`Last-Event-ID`). The drop page gets one catch-up event when it connects; other pages should re-fetch on reconnect.
- [ ] The SSE login token is passed as `?access_token=` because browsers can't add headers to `EventSource`. It can end up in access logs.
- [ ] If the bridge restarts in the middle of a drop-off or pickup, that compartment goes back to free or stored. The courier or recipient has to start again.
- [ ] Code was self-reviewed only. Get a second person to review it before the real deployment.
