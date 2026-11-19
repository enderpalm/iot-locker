# Anti-Fanum Tax Vault (whole project)

A 2-slot, two-door smart parcel locker: ESP32 node → Pi gateway → MQTT broker → backend → website. Read `README.md` for the architecture and `protocol.md` for every message. Each part also has its own `CLAUDE.md` in its folder. Read that one before working in the folder: its rules add to these.

## Layout
- One branch per part, with one folder per part: `Backend/`, `Frontend/`, `Gateway/`, and later `Node/` for the ESP32. `main` holds only the root docs (`README.md`, `protocol.md`, this file).
- Work in your part's branch and folder. Don't edit another part's folder from your branch. Ask its owner, or note it in `protocol.md` §8 "Open points".
- Root docs change on `main` first, then get merged into each part's branch.

## The contract
- `protocol.md` is the only spec for messages between the ESP32, the Pi and the backend: topics, JSON fields, serial frames, timings and error handling. `docs/mqtt-topics.md` no longer exists; if you see it referenced, it means `protocol.md`.
- To change a message:
  - update `protocol.md`, including its changelog line;
  - update both the sending and the receiving side in the same change, or open an issue for the other side;
  - add a line to `Backend/mosquitto/acl` if it's a new topic, and restart Mosquitto;
  - bump `proto` if the serial frame layout changed.
- Never weaken the safety rules: every unlock goes through the bridge's `interlock_ok()` and the ESP32's own interlock. Anything unknown or late means the door stays locked.
- Privacy: only face embeddings are stored, never photos. Nothing connects in to the locker; devices connect out.

## How we write code
- Keep it small: the fewest files and lines that work. Use stdlib and existing dependencies first. No new frameworks, layers or abstractions without asking.
- Python uses **uv** (`uv sync`, `uv run ...`). No pip or venv by hand.
- Mark every stub or deliberate shortcut with a `ponytail:` comment that names what's missing.
- Pure logic gets a test in the part's `tests/`. Run the part's tests before you commit.
- Tuning values (thresholds, timeouts, pins) come from settings or env, never constants hidden in the code.
- One purpose per commit, in the imperative mood. Keep the part's README "To be done" list current.

## Docs
- Each fact lives in one place, and other files link to it. Topic tables go in `protocol.md`, setup steps in the part's setup file.
- Write for a teammate who is new to the project: short sentences, real commands, no filler.
