# Gateway (branch `Gateway`)

The Raspberry Pi program at the locker. Read the root `CLAUDE.md` first; these rules add to it. Every message it sends or gets is in `../protocol.md`. Don't change a payload without changing that file and the other side too.

It connects **out** to the cloud broker (TLS, 8883) as `gateway`, and later also as `node` for the ESP32's serial link (protocol.md §3–5, not built yet). It makes two outgoing HTTPS calls: one to fetch enrollment photos, one to the liveness service. Nothing connects in to the Pi.

## Commands (run from this folder)
- `uv run pytest`: tests for `decide()`, the enrollment race, and the camera-wake and LED rules.
- `uv run --env-file .env python gateway.py`: Linux only, because aiomqtt doesn't run on the Windows Proactor loop. On Windows, use Docker or WSL.
- `FAKE_EMBED=1`: every photo "contains" the same face, so you can test the plumbing without a model.
- Against the local backend stack: run it in a container on the `backend_default` network with `MQTT_HOST=mosquitto`, `MQTT_CAFILE` set to the broker cert, and `UV_PROJECT_ENVIRONMENT=/tmp/venv`.

## Files
- `gateway.py`: MQTT, face matching and enrollment.
  - The face model goes in `embed()` (base64 image → embedding, or `None` when there's no face).
  - The liveness call goes in `check_liveness()`.
- `hardware.py`: PIR, light sensor, face LED and the camera loop, which calls `Gateway.attempt(frame)`.
- `SETUP.md` + `setup.sh`: Pi setup. `setup.sh` must stay safe to re-run. `tools.sh`: MQTT test helpers.

## Rules
- Privacy:
  - Only embeddings are kept (`embeddings.json`, gitignored). Photos are deleted once they're embedded.
  - A frame goes to liveness only after a match, and only against owners of waiting parcels (`decide()`).
- Fail-secure: if liveness fails or can't be reached, the result is `unavailable` and the unlock is refused. The Pi only reports; the bridge decides.
- Persistent session, client ID `gateway`: commands queued while the Pi is offline (such as face deletes) arrive on reconnect.
  - Never run a second client with that ID.
  - A delete always wins over an in-flight fetch (`deleted_at` in `enroll_fetch`).
- Hardware settings (pins, I2C address, `CAMERA`) are empty by default, and empty means that part is off, with one log line. Import hardware libraries only inside the `open_*()` functions, so tests run on any machine.
- Tuning knobs (`MATCH_THRESHOLD`, `PAUSE_S`, `PIR_HOLD_S`, `LUX_DARK`) stay configurable.
