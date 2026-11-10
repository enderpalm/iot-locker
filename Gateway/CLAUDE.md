# Gateway (branch `Gateway`)

Python program for the Raspberry Pi at the locker. It's an MQTT client that connects **out** to the broker on the backend's cloud host (TLS, port 8883), plus two outgoing HTTPS calls: downloading enrollment photos from the API's one-time link, and sending one matched frame to the liveness service. Nothing connects in to the Pi. The topic and payload spec is `docs/mqtt-topics.md` in the project folder. Don't change a payload without changing the spec and the backend bridge too.

## Commands (run from this folder)
- `uv run pytest`: tests for `decide()`, the camera-wake and after-hours motion rules in `hardware.py`, and the node relay in `node.py`.
- `uv run --env-file .env python gateway.py`: needs Linux (aiomqtt doesn't run on the Windows Proactor loop). On Windows, test in Docker or WSL.
- Without a face model: `FAKE_EMBED=1` makes every photo "contain" the same face, to test the plumbing.
- Against the local backend stack: run it in a container on the `backend_default` Docker network with `MQTT_HOST=mosquitto`, `MQTT_CAFILE` pointing at the broker cert, and `UV_PROJECT_ENVIRONMENT=/tmp/venv`.

## Rules
- Privacy:
  - Only face embeddings are kept (`embeddings.json`, gitignored), never photos.
  - Enrollment photos are deleted once embedded.
  - A frame goes to the liveness service **only after a match**, and only against owners of waiting parcels (`decide()`).
- Fail-secure: if the liveness call fails, the result is `unavailable` and the unlock is refused. The gateway only reports; the backend bridge decides whether to unlock.
- Three files: `gateway.py` (MQTT, face matching, enrollment), `hardware.py` (PIR, light sensor, camera loop, after-hours motion alert) and `node.py` (relays the ESP32 sensor node, which talks I2C to the Pi only; its docstring is the I2C seam contract). The face model goes in `embed()` (base64 image → embedding or `None`), the camera loop in `hardware.py` calls `Gateway.attempt(frame)`, and the liveness service format goes in `check_liveness()`.
- Hardware settings (pins, I2C address, `CAMERA`) are empty by default, and an empty one turns that part off with one log line. Import hardware libraries inside the `open_*()` functions only, so tests and non-Pi machines work.
- Pi setup lives in `SETUP.md` and `setup.sh` (keep `setup.sh` safe to re-run); `tools.sh` has the test helpers.
- MQTT uses a persistent session (`clean_session=False`, client ID `gateway`), so commands queued while the Pi is offline, such as face deletes, arrive on reconnect.
  - Never run a second client with that ID: it would take over the session and its queued commands.
  - A delete always wins over an enrollment fetch still in flight (`deleted_at` in `enroll_fetch`). Keep that check when touching enrollment.
- `locker/node/cmd` is subscribed at QoS 0 and dropped when its `ts` is more than 5 s off (`node.cmd_fresh`). Never raise it to QoS 1 while the session is persistent: the broker would replay unlocks queued while the Pi was offline.
- `gateway/feedback` from the bridge is `unlocked` or `denied`. It's sent only for attempts where the face passed but the bridge refused or unlocked. It's only logged until the LED patterns exist.
- `MATCH_THRESHOLD`, `PAUSE_S`, `PIR_HOLD_S`, `LUX_DARK` and the `MOTION_*` settings are tuning knobs for the real hardware and model. Keep them configurable.

## Style
Smallest change that works. Mark a stub or shortcut with a `ponytail:` comment naming what's missing. Pure logic gets a test in `tests/`. Commit one purpose per commit, and keep the README's "To be done" list current.
