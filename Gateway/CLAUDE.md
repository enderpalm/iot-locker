# Gateway (branch `Gateway`)

Python program for the Raspberry Pi at the locker. It's an MQTT client that connects **out** to the broker on the backend's cloud host (TLS, port 8883), plus two outgoing HTTPS calls: downloading enrolment photos from the API's one-time link, and sending one matched frame to the liveness service. Nothing connects in to the Pi. The topic and payload spec is `docs/mqtt-topics.md` in the project folder. Don't change a payload without changing the spec and the backend bridge too.

## Commands (run from this folder)
- `uv run pytest`: tests for `decide()`.
- `uv run --env-file .env python gateway.py`: needs Linux (aiomqtt doesn't run on the Windows Proactor loop). On Windows, test in Docker or WSL.
- Without a face model: `FAKE_EMBED=1` makes every photo "contain" the same face, to test the plumbing.
- Against the local backend stack: run it in a container on the `backend_default` Docker network with `MQTT_HOST=mosquitto`, `MQTT_CAFILE` pointing at the broker cert, and `UV_PROJECT_ENVIRONMENT=/tmp/venv`.

## Rules
- Privacy:
  - Only face embeddings are kept (`embeddings.json`, gitignored), never photos.
  - Enrolment photos are deleted once embedded.
  - A frame goes to the liveness service **only after a match**, and only against owners of waiting parcels (`decide()`).
- Fail-secure: if the liveness call fails, the result is `unavailable` and the unlock is refused. The gateway only reports; the backend bridge decides whether to unlock.
- Keep it one file (`gateway.py`) until it genuinely outgrows it. The face model goes in `embed()` (base64 image → embedding or `None`), the camera/PIR loop calls `Gateway.attempt(frame)`, and the liveness service format goes in `check_liveness()`.
- `MATCH_THRESHOLD` and `PAUSE_S` are tuning knobs for the real camera and model. Keep them configurable.

## Style
Smallest change that works. Mark a stub or shortcut with a `ponytail:` comment naming what's missing. Pure logic gets a test in `tests/`. Commit one purpose per commit, and keep the README's "To be done" list current.
