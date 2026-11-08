# Anti-Fanum Tax Vault: Pi gateway

This program runs on the Raspberry Pi at the locker. It does the face recognition and nothing else:

- It connects **out** to the MQTT broker in the cloud (TLS, port 8883). Nothing ever connects in to the Pi.
- It keeps the list of people who have a parcel waiting, which the backend sends on `locker/gateway/waiting`.
- **Face pickup:** it detects and embeds the face, then compares it **only** with the people who have a parcel waiting. If there's a match, it sends that one frame to the cloud liveness service, then publishes the result on `locker/gateway/face`. The backend's bridge decides whether to unlock.
- **Phone enrolment:** when it gets `locker/gateway/enrol/cmd` `fetch`, it downloads the photos once from the API's one-time link and keeps only the face embeddings (`embeddings.json`, never the photos). It answers on `locker/gateway/enrol/progress`.
- **Face delete:** `enrol/cmd` `delete` removes that person's embeddings.

The full topic and payload list is in the project's `docs/mqtt-topics.md`.

## Run it

**Full setup with the cloud broker (install, `.env`, run on boot, and a test for every topic): `mqtt.md` in the `Backend` branch.** The short version:

You need [uv](https://docs.astral.sh/uv/) on the Pi.

```sh
cp .env.example .env      # fill in MQTT_HOST and MQTT_PASSWORD (the broker's "gateway" user)
uv run --env-file .env python gateway.py
```

It reconnects by itself if the broker or network drops. When it disconnects, the broker publishes `locker/gateway/status {"online": false}`, so the admin health page shows the gateway as down.

To test the MQTT and enrolment plumbing before the face model exists, set `FAKE_EMBED=1`. Every photo then "contains" the same fake face.

It needs Linux, because the MQTT library doesn't run on Windows' default event loop. On Windows, test it in Docker or WSL.

## Tests

```sh
uv run pytest      # the matching rule: only waiting owners, best score wins, threshold
```

## Settings (`.env`)

| Setting | What it is |
|---|---|
| `MQTT_HOST`, `MQTT_PORT` | The broker on the backend's cloud host (port 8883) |
| `MQTT_USER`, `MQTT_PASSWORD` | The broker's `gateway` user |
| `MQTT_CAFILE` | Only for a self-signed broker certificate |
| `LIVENESS_URL` | The cloud liveness service. If it's empty or unreachable, liveness counts as `unavailable` and the unlock is refused. |
| `MATCH_THRESHOLD` | Minimum similarity that counts as a match (0.6 for now). Tune it with the real model. |

## To be done

- [ ] **Face model:** fill in `embed()` in `gateway.py`. It takes one base64 image and returns the embedding of the face in it, or `None` if there's no face.
- [ ] **Camera and PIR loop:** wake the camera when PIR sees someone and parcels are waiting, publish `gateway/presence` and `gateway/light`, and call `Gateway.attempt(frame)` for each frame with a face in it.
- [ ] **Liveness service:** choose one and match its request and response format in `check_liveness()`. It currently assumes `POST {image}` returns `{live, score}`.
- [ ] **LED feedback** on `gateway/feedback`. It's only logged for now.
- [ ] **Enrolment with the Pi camera** (`enrol/cmd` `capture`). It currently answers `failed: not_built`.
- [ ] **Real health checks:** the status message reports camera and liveness as configured, not actually probed.
- [x] **Run on boot:** the systemd service in `mqtt.md` (Backend branch), step 3.3.
