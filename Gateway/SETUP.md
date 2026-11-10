# Setting up the Pi gateway

This is the Pi half of the setup. The broker half (the VM's broker users and passwords, the certificate, the firewall port, switching the backend to real mode) is in `mqtt.md` in the `Backend` branch. Whoever runs the VM does that part.

Get two values from them before you start:

- **DOMAIN**: the VM's domain name, for example `203-0-113-7.sslip.io`.
- **The gateway password**: the broker password for the `gateway` user (made in `mqtt.md` step 2.2).

Commands here run on the Pi in `~/iot-locker/Gateway`. The topic and payload spec is `docs/mqtt-topics.md` in the project folder.

## 1. Install

You need Raspberry Pi OS (64-bit) with internet. Use **Trixie** or newer: it has Python 3.13, which the program needs, and the camera and GPIO libraries come from apt for that Python. On Bookworm the MQTT part still works, but the hardware doesn't.

```sh
sudo apt update && sudo apt install -y git gh
gh auth login            # GitHub.com → HTTPS → Login with a web browser (enter the code on your laptop)
gh repo clone enderpalm/iot-locker -- -b Gateway --single-branch
cd ~/iot-locker/Gateway
bash setup.sh
```

`setup.sh` does the rest, and it's safe to run again:

- installs `mosquitto-clients`, `i2c-tools` and the hardware libraries (`gpiozero`, `lgpio`, `smbus2`, `picamera2`) from apt, and turns I2C on;
- installs [uv](https://docs.astral.sh/uv/) if it's missing;
- creates `.env` from `.env.example` if there isn't one, and asks for `MQTT_HOST` and `MQTT_PASSWORD`;
- creates the Python environment and installs the `vault-gateway` systemd service, enables it and (re)starts it.

After a `git pull`, run `bash setup.sh` again, or just `sudo systemctl restart vault-gateway`.

## 2. Settings (`.env`)

Edit with `nano .env`, then `sudo systemctl restart vault-gateway`.

| Setting | Value |
|---|---|
| `MQTT_HOST` | The VM's DOMAIN. Use the name, not the IP: the certificate is for the name. |
| `MQTT_PORT` | `8883` |
| `MQTT_USER` | `gateway` |
| `MQTT_PASSWORD` | The gateway password |
| `MQTT_CAFILE` | Leave it commented out. The Pi already trusts the broker's certificate. |
| `FAKE_EMBED` | `1` until the face model is in, so enrollment and face attempts can be tested |
| `LIVENESS_URL`, `MATCH_THRESHOLD` | Leave them for now (README, "Settings") |
| `PIR_PIN`, `LIGHT_I2C_ADDR`, `CAMERA`, ... | The hardware, section 6. Empty means that part is off. |

## 3. First connection

`setup.sh` already started the service. Follow its log:

```sh
journalctl -u vault-gateway -f        # Ctrl+C to leave
```

You should see `connected to <DOMAIN>:8883`, then `waiting owners: [...]` once the backend's bridge runs. On the VM, `docker compose logs --tail 5 mosquitto` shows `New client connected ... as gateway (... u'gateway')`.

To run it in a terminal instead (for example to see errors right away), stop the service first:

```sh
sudo systemctl stop vault-gateway
uv run --env-file .env python gateway.py      # Ctrl+C to stop
sudo systemctl start vault-gateway
```

Run only one copy. The gateway always connects with the client ID `gateway`, so a second copy kicks the first off, and they keep replacing each other.

Never run a second gateway with the client ID `gateway` (for example a laptop test while the Pi runs): it takes over the persistent session and consumes the Pi's queued commands, including face deletes.

When the gateway stops, the broker publishes its last will, `locker/gateway/status {"online": false}`, and the admin Health page shows the gateway as down (once the bridge runs).

## 4. Run on boot

`setup.sh` installs `/etc/systemd/system/vault-gateway.service`. It starts after the network and the clock are up, and restarts 5 s after any crash. Useful commands:

```sh
sudo systemctl status vault-gateway
sudo systemctl restart vault-gateway
journalctl -u vault-gateway -n 50       # the last 50 log lines
```

## 5. Testing tools

```sh
source tools.sh
```

This defines two commands for the current terminal. Both read `MQTT_HOST` and `MQTT_PASSWORD` from `.env` and connect over TLS, the same way `gateway.py` does:

- `gw_watch`: shows every message the gateway user may read (`locker/gateway/waiting`, `feedback`, `enroll/cmd`), with its topic. It can't show what the gateway publishes: the access rules don't let the gateway read those. That also proves the rules work.
- `as_gateway -t <topic> -m '<json>'`: publishes one message as the gateway.

The VM side has `watch_all`, which shows every message on the broker (`mqtt.md` section 5). For the tests below that check what the Pi sends, ask the VM person to keep `watch_all` open.

**Quick connection test** (works before the bridge runs). Ask the VM person to run `watch_all`, then on the Pi:

```sh
as_gateway -t locker/gateway/presence -m '{"present": true}'
```

The VM window prints `locker/gateway/presence {"present": true}`. If it does, the Pi, TLS, the password and the firewall are all fine. If `gw_watch` starts without an error, TLS and the password are fine too.

## 6. The hardware

Pins and the I2C address aren't decided yet, so they are all empty in `.env.example`. Each part stays off until you set it, and the log says so once at start (`PIR_PIN empty: ...`). Pins are BCM GPIO numbers, not physical pin numbers.

| Setting | Default | What it is |
|---|---|---|
| `PIR_PIN` | empty | PIR sensor output (digital in, active high). Without it the camera never wakes. |
| `PIR_HOLD_S` | `5` | Seconds a person still counts as present after the PIR goes low. Tune it so a person standing still doesn't drop out. |
| `LIGHT_I2C_ADDR` | empty | BH1750 light sensor on I2C bus 1. Usually `0x23`, or `0x5C` if its ADDR pin is high. |
| `LIGHT_EVERY_S` | `5` | How often `locker/gateway/light` is sent |
| `LUX_DARK` | `50` | Below this lux the office counts as closed, so motion raises an alert. Tune it at the locker. |
| `MOTION_CONFIRM_S` | `3` | Seconds the PIR must be active (within `MOTION_WINDOW_S`) before the dark-motion alert. Above your PIR's own hold time, so one glitch doesn't alert. |
| `MOTION_WINDOW_S` | `10` | The window `MOTION_CONFIRM_S` is counted in |
| `MOTION_ALERT_COOLDOWN_S` | `300` | At most one dark-motion alert per visit, and none within this many seconds of the last |
| `CAMERA` | empty | `picamera2` for the Pi Camera Module, `usb` for a webcam (then also `sudo apt install python3-opencv`) |

What it does:

- Sends `locker/gateway/presence {"present": true|false}` each time presence changes, and `locker/gateway/light {"lux"}` every `LIGHT_EVERY_S` seconds (both QoS 0).
- Wakes the camera only when someone is there **and** the waiting list isn't empty. It then passes frames to the face check. The camera sleeps again when the person leaves, after the last attempt of a visit, and during the 30 s pause after 3 failed attempts. After a visit ends, the person has to step away and come back for a new try.
- **After-hours alert:** the office is closed when it's dark. If the light reads below `LUX_DARK` and the PIR has been active for `MOTION_CONFIRM_S` of the last `MOTION_WINDOW_S` seconds, it sends `locker/alert/after_hours_motion` (QoS 1): a Discord card and a row on the admin Alerts page. Once per visit, and not again within `MOTION_ALERT_COOLDOWN_S`. With no light sensor it never fires.

Checks:

```sh
i2cdetect -y 1                                  # the light sensor shows as 23 (or 5c)
uv run --env-file .env python -c 'import hardware; print(hardware.open_light()())'   # lux now
rpicam-hello --list-cameras                     # the Pi Camera Module is found
```

Wave at the PIR and ask the VM person to watch `locker/gateway/presence` in `watch_all`. Cover the light sensor and check `lux` drops in `locker/gateway/light`. To find a good `LUX_DARK`, read the lux at the locker with the office lights on and off. To test the alert, cover the light sensor, wait for the next `light` reading, then keep moving in front of the PIR for a few seconds: `watch_all` shows `locker/alert/after_hours_motion`. If a single wave already alerts, raise `MOTION_CONFIRM_S` above your PIR's hold time.

## 7. Testing each `locker/gateway/*` and `locker/node/*` topic

"Bridge on" means the backend runs in real mode (`mqtt.md` section 4). `as_bridge` and `watch_all` are the VM person's commands.

| Topic | Direction | QoS / retained | State |
|---|---|---|---|
| `locker/gateway/status` | Pi → bridge | 1 / yes, and the last will | works |
| `locker/gateway/waiting` | bridge → Pi | 1 / yes | works |
| `locker/gateway/enroll/cmd` | bridge → Pi | 1 / no | `fetch` and `delete` work; `capture` answers `not_built` |
| `locker/gateway/enroll/progress` | Pi → bridge | 1 / no | works |
| `locker/gateway/face` | Pi → bridge | 1 / no | sent for each frame with a face, once the camera and face model are in; the bridge only logs it so far |
| `locker/gateway/feedback` | bridge → Pi | 1 / no | the Pi only logs it (no LED pattern yet) |
| `locker/gateway/presence` | Pi → bridge | 0 / no | sent once `PIR_PIN` is set |
| `locker/gateway/light` | Pi → bridge | 0 / no | sent once `LIGHT_I2C_ADDR` is set |
| `locker/alert/after_hours_motion` | Pi → bridge | 1 / no | sent for motion in the dark, once `PIR_PIN` and `LIGHT_I2C_ADDR` are set |
| `locker/alert/face_failures`, `liveness_unavailable` | Pi → bridge | 1 / no | works |

**`status`.** Run `sudo systemctl restart vault-gateway`. `watch_all` shows `{"online": false}`, then `{"online": true, ...}`. Stop it for more than a few seconds (`sudo systemctl stop vault-gateway`) to be sure the last will fires. Bridge on: the Health page follows, and Discord gets an offline and an online card.

**`waiting`.** The VM person runs `as_bridge -r -t locker/gateway/waiting -m '{"waiting": [{"order_id": 1, "user_id": 7, "compartment": 1}]}'`. The Pi log shows `waiting owners: [7]`, and `gw_watch` shows the message. With the bridge on, the bridge's own list replaces it at the next change.

**`enroll/cmd` and `enroll/progress`.** Failure path: the VM person runs `as_bridge -t locker/gateway/enroll/cmd -m '{"request_id": "t1", "cmd": "fetch", "user_id": 999, "url": "https://example.com/nothing"}'`. `watch_all` shows the Pi's `enroll/progress` with `"state": "failed", "reason": "fetch_failed"`. End to end (bridge on, `FAKE_EMBED=1`): enroll through an invite link on the website. The done step says the face was saved, and the Pi log shows the fetch.

Offline delete: commands sent while the Pi is offline are delivered when it reconnects. To check it:
1. `sudo systemctl stop vault-gateway`.
2. On the VM, with the `as_bridge` helper from the Backend branch's mqtt.md section 5: `as_bridge -q 1 -t locker/gateway/enroll/cmd -m '{"request_id": "t2", "cmd": "delete", "user_id": 999}'`.
3. `sudo systemctl start vault-gateway`.
4. `journalctl -u vault-gateway` shows that the delete was handled.

**`face`.** `as_gateway -t locker/gateway/face -m '{"attempt_id": "6f1c1b3e-0000-4000-8000-000000000001", "attempt": 1, "compared": 1, "best_user_id": 7, "score": 0.42, "match": false, "liveness": {"result": "skipped"}, "final": false}'`. It shows in `watch_all`, and as a row in `face_attempts` (bridge on).

**`feedback`.** The VM person runs `as_bridge -t locker/gateway/feedback -m '{"attempt_id": "x", "result": "denied"}'`. The Pi log shows `feedback: denied`.

**`presence` and `light`.** `as_gateway -t locker/gateway/presence -m '{"present": true}'` and `as_gateway -t locker/gateway/light -m '{"lux": 80}'`. Both show in `watch_all`. With the sensors wired, the gateway sends them by itself (section 6).

**`locker/node/*` (the ESP32 relay).** Without the ESP32, set `NODE_I2C_ADDR=fake` in `.env` and restart. `watch_all locker/node/#` shows `locker/node/status {"online": true, "fw": "fake"}` and about one `locker/node/telemetry` a second. Bridge on: the Health page shows the node online, and a drop on the website gets a `node/ack` `unlocked` from the Pi. If every unlock ends in `node_unavailable` and the Pi log says `dropped stale node/cmd`, the Pi's clock is off (`timedatectl`).

**Alerts.** `as_gateway -t locker/alert/face_failures -m '{"type": "face_failures", "door": null, "detail": "test, ignore"}'`. Bridge on: Discord gets a red card, and it shows on the admin Alerts page. Acknowledge it afterwards.

## 8. When something goes wrong

| Symptom | Check |
|---|---|
| `[SSL: CERTIFICATE_VERIFY_FAILED]` | `MQTT_HOST` must be the DOMAIN name, not the IP. The Pi's clock must be right (`timedatectl`). If both are fine, ask the VM person to refresh the broker's certificate (`mqtt.md` step 2.3). |
| Connection refused or timed out | Port 8883 isn't open on the VM's firewall, or the broker isn't running. Ask the VM person. |
| `Not authorized` / `bad user name or password` | The gateway password in `.env` is wrong, or has a stray space. Ask the VM person for the current one. |
| Connected, but a message never arrives | The broker's access rules dropped it: the gateway may only publish and read the topics in section 7. Check the spelling (`enroll`, two l's). |
| Connects and disconnects every few seconds | Two copies of the gateway are running (same client ID). Stop the one in the terminal, or the service. |
| Health page says gateway down, but the Pi runs | The bridge isn't running on the VM, so nothing records the Pi's status. The status is retained, so the bridge picks it up as soon as it starts. |
| `ModuleNotFoundError: gpiozero` / `smbus2` / `picamera2` | The Python environment can't see the apt libraries. The Pi needs Python 3.13 (Raspberry Pi OS Trixie). Then run `bash setup.sh` again. |
| `hardware tick failed` in the log, every second | A part is set in `.env` but not wired or not found: check the pin, `i2cdetect -y 1`, or `rpicam-hello --list-cameras`. Empty the setting to turn that part off. |
