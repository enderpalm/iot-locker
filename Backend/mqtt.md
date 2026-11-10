# MQTT: connecting the Pi gateway (and the ESP32 node behind it) to the backend

Everything you need to make the locker's devices talk to the cloud backend: the broker on the Lightsail VM, the Raspberry Pi, and a check for every topic. It follows on from [setup.md](setup.md), which gets the VM running with HTTPS. The payload reference is `docs/mqtt-topics.md` (outside this repo); this guide covers setup and testing.

Commands marked **[VM]** run on the Lightsail VM in `~/iot-locker/Backend`. Commands marked **[Pi]** run on the Raspberry Pi in `~/iot-locker/Gateway`.

## Contents
1. [How it fits together](#1-how-it-fits-together)
2. [The broker on the VM](#2-the-broker-on-the-vm)
3. [The Pi gateway](#3-the-pi-gateway)
4. [Switching the backend to the real locker](#4-switching-the-backend-to-the-real-locker)
5. [Testing tools](#5-testing-tools)
6. [Every topic, one by one](#6-every-topic-one-by-one)
7. [The ESP32 node (behind the Pi)](#7-the-esp32-node-behind-the-pi)
8. [When something goes wrong](#8-when-something-goes-wrong)

## 1. How it fits together

```
 ESP32 (node) ──I2C──▶ Raspberry Pi (gateway) ──TLS :8883──▶ Mosquitto on VM ◀──┬── api     (user "api")
                                                                                   └── bridge  (user "bridge")
                                                            plain :1883, inside Docker only
```

- The ESP32 never talks MQTT. It talks I2C to the Pi, and the Pi publishes `locker/node/*` for it with the `gateway` user (`node.py` in the Gateway branch).
- The Pi connects **out** to the broker. Nothing connects in to the locker, so no port forwarding is needed at the locker's site.
- Every client has its own broker user, and `mosquitto/acl` says which topics it may publish and read. A message a client isn't allowed to send is dropped silently.
- The broker uses the same certificate Caddy already got for `DOMAIN`, so the Pi trusts it with no extra setup.
- Only the bridge sends commands to hardware. The API asks the bridge (`locker/web/request`), and the bridge reports back (`locker/event/*`).
- Mock mode (`MOCK_MODE=1`) replaces the broker with a queue inside the API. **The Pi can only talk to a backend running in real mode** (section 4). Section 2 lets you test the Pi's connection first, while the website stays in mock mode.

## 2. The broker on the VM

One time only. Run all of it from `~/iot-locker/Backend` **[VM]**.

### 2.1 Open the port
Lightsail → instance → **Networking** → **IPv4 Firewall** → **Add rule**: Custom, TCP, **8883**, any address. Never open 1883: it carries no encryption and stays inside Docker.

### 2.2 Broker users and passwords
This makes a random password for each of the three users. The API and bridge passwords go into `.env`, and the gateway password is printed once for the Pi. The ESP32 has no broker user.

```sh
cd ~/iot-locker/Backend
for u in api bridge gateway; do eval "PW_$u=$(openssl rand -hex 16)"; done
sed -i "s|^MQTT_PASSWORD=.*|MQTT_PASSWORD=$PW_api|; s|^MQTT_BRIDGE_PASSWORD=.*|MQTT_BRIDGE_PASSWORD=$PW_bridge|" .env
[ -f mosquitto/passwd ] || touch mosquitto/passwd
docker run --rm -v "$PWD/mosquitto:/m" eclipse-mosquitto:2.0.20 sh -c "
  mosquitto_passwd -b /m/passwd api $PW_api && mosquitto_passwd -b /m/passwd bridge $PW_bridge &&
  mosquitto_passwd -b /m/passwd gateway $PW_gateway &&
  (mosquitto_passwd -D /m/passwd node 2>/dev/null; true) &&
  chown 1883:1883 /m/passwd && chmod 600 /m/passwd"
echo "gateway: $PW_gateway"
```

Copy the gateway password into your password manager, then `clear` the terminal. If you lose it, run the block again; it replaces all three (and removes the old `node` user, if there is one). Then put the new gateway password on the Pi, and restart the API and bridge (`docker compose --profile cloud --profile real up -d --force-recreate api bridge`).

`mosquitto/passwd` and `mosquitto/certs/` are gitignored, so `git pull` never touches them.

### 2.3 The broker's certificate
`mosquitto/sync-cert.sh` copies Caddy's certificate for `DOMAIN` into `mosquitto/certs/`, and restarts the broker if it changed. Caddy must already have a certificate, so `https://<DOMAIN>/api/health/mode` has to work first.

```sh
sudo sh mosquitto/sync-cert.sh          # prints "broker certificate updated for <DOMAIN>"
```

Caddy renews the certificate about 30 days before it expires (every 60 days or so). The broker doesn't see the renewal by itself, so run the script daily:

```sh
sudo crontab -e
# add this line, then save:
0 4 * * * sh /home/ubuntu/iot-locker/Backend/mosquitto/sync-cert.sh >> /var/log/vault-cert.log 2>&1
```

When nothing changed it prints nothing, so the log stays short.

### 2.4 Start the broker and check it
```sh
docker compose --profile real up -d mosquitto
docker compose logs --tail 20 mosquitto
```
The log should end with `Opening ipv4 listen socket on port 8883` and `mosquitto version 2.0.20 running`. Only the broker is started here: the API keeps running in mock mode, and the bridge isn't started yet. That's enough to test the Pi (section 3), and then switch over (section 4).

## 3. The Pi gateway

The Pi's whole setup (install, `.env`, run on boot, sensor pins, and the Pi side of every topic test) lives in the `Gateway` branch: **`SETUP.md`**, and one script, `bash setup.sh`. The Pi person needs two things from whoever runs the VM: the `DOMAIN` (for `MQTT_HOST`; use the name, not the IP, because the certificate is for the name) and the gateway password from 2.2.

Once it runs, check on the VM: `docker compose logs --tail 5 mosquitto` shows `New client connected ... as gateway (... u'gateway')`.

## 4. Switching the backend to the real locker

The website then talks to the bridge and the real devices instead of the fake locker. **[VM]**

```sh
cd ~/iot-locker/Backend
sed -i '/^MOCK_MODE=/d; /^MOCK_SEED=/d' .env
docker compose --profile cloud --profile real up -d --build --force-recreate api bridge mosquitto caddy
docker compose --profile cloud --profile real ps          # db, api, caddy, mosquitto and bridge: running
docker compose logs --tail 20 bridge
curl https://$(sed -n 's/^DOMAIN=//p' .env)/api/health/mode   # {"mock":false,"demo":false}
```

- Mosquitto reads `mosquitto/acl` only at startup. After the `enrol` → `enroll` rename, restart `mosquitto` together with the bridge (the `up -d --force-recreate` above does), and update the Pi in the same window, otherwise `enroll/cmd` is dropped silently.
- The bridge publishes the retained `locker/gateway/waiting` list when it starts, so the Pi's log shows `waiting owners: [...]` right away.
- From now on, run `git pull && docker compose --profile cloud --profile real up -d --build` to update, instead of the `--profile cloud` command in setup.md.
- Back to mock mode: add `MOCK_MODE=1` to `.env`, run `docker compose --profile real stop bridge`, then run `docker compose --profile cloud up -d --force-recreate api`. The broker can keep running.
- Until the Pi relays a node (a real ESP32 over I2C, or `NODE_I2C_ADDR=fake`), the bridge gets no telemetry, so the courier page says the locker is full, and no one answers unlock commands. You can stand in for the node by hand (section 6.2).

## 5. Testing tools

Paste these into the terminal before testing. They last until you close it.

**[VM]** watch and send as the bridge (it may read everything):
```sh
cd ~/iot-locker/Backend
BP=$(sed -n 's/^MQTT_BRIDGE_PASSWORD=//p' .env)
watch_all() { docker compose exec -T mosquitto mosquitto_sub -h localhost -u bridge -P "$BP" -v -t "${1:-locker/#}"; }
as_bridge() { docker compose exec -T mosquitto mosquitto_pub -h localhost -u bridge -P "$BP" -q 1 "$@"; }
GW_PW=<the gateway password from 2.2>     # only for the node tests in 6.2 (the Pi publishes node/* as "gateway")
as_node()   { docker compose exec -T mosquitto mosquitto_pub -h localhost -u gateway -P "$GW_PW" -q 1 "$@" </dev/null; }
# stand-in node: answers every unlock command at once (the bridge gives the node only 5 s to answer)
auto_ack()  { docker compose exec -T mosquitto mosquitto_sub -h localhost -u gateway -P "$GW_PW" -t locker/node/cmd |
  while read -r m; do
    rid=$(echo "$m" | sed -n 's/.*"request_id": *"\([^"]*\)".*/\1/p'); door=$(echo "$m" | sed -n 's/.*"door": *"\([^"]*\)".*/\1/p')
    as_node -t locker/node/ack -m "{\"request_id\": \"$rid\", \"door\": \"$door\", \"state\": \"unlocked\", \"ok\": true, \"reason\": null}"
    echo "acked $door"
  done; }
```
Run `watch_all` in a second SSH window and leave it open: every message on the broker scrolls past with its topic.

**[Pi]** the gateway's helpers (`gw_watch`, `as_gateway`) come with the Gateway branch: `source tools.sh` there (see its `SETUP.md`). `gw_watch` only shows the three topics the gateway may read, which also proves the access rules work.

**Quick connection test** (works before the bridge runs): run `watch_all` on the VM, then on the Pi:
```sh
as_gateway -t locker/gateway/presence -m '{"present": true}'
```
The VM window prints `locker/gateway/presence {"present": true}`. If it does, the Pi, TLS, the password and the firewall are all fine.

## 6. Every topic, one by one

For each topic: who sends it, who receives it, QoS and retain, what happens, and how to test it. "Bridge on" means the step needs section 4 done. In each test, watch the result with `watch_all` (VM) or `gw_watch` (Pi).

### 6.1 Pi gateway ↔ backend

| Topic | Direction | QoS / retained | State |
|---|---|---|---|
| `locker/gateway/status` | Pi → bridge | 1 / yes, and the last will | works |
| `locker/gateway/waiting` | bridge → Pi | 1 / yes | works |
| `locker/gateway/enroll/cmd` | bridge → Pi | 1 / no | `fetch` and `delete` work; `capture` answers `not_built` |
| `locker/gateway/enroll/progress` | Pi → bridge | 1 / no | works |
| `locker/gateway/face` | Pi → bridge | 1 / no | sent by `attempt()`; needs the camera loop. The bridge logs it, and on match + liveness pass it unlocks the user's oldest stored parcel |
| `locker/gateway/feedback` | bridge → Pi | 1 / no | the Pi logs it |
| `locker/gateway/presence` | Pi → bridge | 0 / no | the bridge stores it; the Pi sends it once `PIR_PIN` is set |
| `locker/gateway/light` | Pi → bridge | 0 / no | the bridge stores it; the Pi sends it once `LIGHT_I2C_ADDR` is set |
| `locker/alert/face_failures`, `liveness_unavailable`, `after_hours_motion` | Pi → bridge | 1 / no | works |

**`locker/gateway/status`.** The Pi sends `{"online": true, "fw", "camera", "liveness_service"}` (retained) when it connects. If the connection drops, the broker sends the last will `{"online": false}` for it. The bridge updates `device_status` (admin Health page) and posts an "online"/"offline" card in the Discord alert channel when the state changes.
Test: restart the gateway (`sudo systemctl restart vault-gateway`). `watch_all` shows `false`, then `true`. Bridge on: the Health page follows, and Discord gets the two cards. Stop it for longer than a few seconds to be sure the last will fires.

**`locker/gateway/waiting`.** The list of parcels waiting for pickup, as `{"waiting": [{"order_id", "user_id", "compartment"}]}`. The bridge replaces it whole every time a parcel is stored or collected. Because it's retained, the Pi gets the current list the moment it connects. The Pi only compares faces against these users, and an empty list lets the camera sleep.
Test (by hand): `as_bridge -r -t locker/gateway/waiting -m '{"waiting": [{"order_id": 1, "user_id": 7, "compartment": 1}]}'`. The Pi log shows `waiting owners: [7]`. With the bridge on, the bridge's own list replaces yours at the next change. To see the real one, store a parcel through the website.

**`locker/gateway/enroll/cmd` and `enroll/progress`.** Face enrollment. When someone signs up with a phone, the API keeps their photos in memory behind a one-time link (2 minutes), and the bridge sends `{"cmd": "fetch", "user_id", "url"}`. The Pi downloads the photos over HTTPS, keeps only the face embeddings, and answers `{"state": "done", "stored": n}` or `{"state": "failed", "reason"}`. The bridge passes the answer on as `locker/event/enroll`, and the API returns it to the browser. `{"cmd": "delete", "user_id"}` removes a person's embeddings (on account delete or face removal).
Test the failure path by hand: `as_bridge -t locker/gateway/enroll/cmd -m '{"request_id": "t1", "cmd": "fetch", "user_id": 999, "url": "https://example.com/nothing"}'`. `watch_all` shows the Pi's `enroll/progress` with `"state": "failed", "reason": "fetch_failed"`.
Test it end to end (bridge on, `FAKE_EMBED=1`): open an invite link, accept, take the photos, and finish. The done step says the face was saved, and the Pi log shows the fetch. Or re-enroll from Settings → Face.

**`locker/gateway/face`.** One message per face attempt: `{"attempt_id", "attempt", "compared", "best_user_id", "score", "match", "liveness": {"result"}, "final"}`. The Pi only sends a frame to the liveness service after a match. The bridge stores every attempt in `face_attempts`. The bridge unlocks the inside door when `match` is true, `liveness.result` is `pass` and `best_user_id` has a stored parcel.
Test (bridge on): `as_gateway -t locker/gateway/face -m '{"attempt_id": "6f1c1b3e-0000-4000-8000-000000000001", "attempt": 1, "compared": 1, "best_user_id": 7, "score": 0.42, "match": false, "liveness": {"result": "skipped"}, "final": false}'`. It appears in `watch_all`, and as a row in the `face_attempts` table. To test an unlock: in mock mode run the `pickup_face_ok` scenario, or send the same command with `"match": true, "liveness": {"result": "pass"}` and the `best_user_id` of a real stored order.

**`locker/gateway/feedback`.** `{"attempt_id", "result": "unlocked"|"denied", "compartment"}`, so the Pi's log shows how the bridge answered a face that passed. Sent for a face that passed: `unlocked` once the node acks, `denied` if the bridge refused (no stored parcel, busy, interlock).
Test: `as_bridge -t locker/gateway/feedback -m '{"attempt_id": "x", "result": "denied"}'`. The Pi log shows `feedback: denied`.

**`locker/gateway/presence` and `light`.** PIR and light sensor readings, `{"present": true}` and `{"lux": 120.5}`. The bridge stores them in `telemetry_env` for the history graphs.
Test: `as_gateway -t locker/gateway/presence -m '{"present": true}'` and `as_gateway -t locker/gateway/light -m '{"lux": 80}'`.

**`locker/alert/face_failures` and `locker/alert/liveness_unavailable`.** Sent by the Pi after 3 failed face attempts (the camera then pauses 30 s), or when the liveness service can't be reached (the unlock is refused, and the person uses the link). The bridge stores the alert and posts a red card with an Acknowledge button in the Discord alert channel. It shows on the admin Alerts page.
Test (bridge on): `as_gateway -t locker/alert/face_failures -m '{"type": "face_failures", "door": null, "detail": "test, ignore"}'`. Acknowledge it in Discord or on the Alerts page afterwards.

**`locker/alert/after_hours_motion`.** Sent by the Pi when the PIR sees someone moving while the light sensor reads dark (below `LUX_DARK`): the office is closed then, so nobody should be at the locker. Once per visit, at most every 5 minutes. Test (bridge on): `as_gateway -t locker/alert/after_hours_motion -m '{"type": "after_hours_motion", "door": null, "detail": "test, ignore"}'`. An existing database must allow the type first (see the `ALTER TABLE` in `docs/TODO.md`), or the alert is dropped with `bad alert` in the bridge log.

### 6.2 ESP32 node (through the Pi) ↔ backend

The Pi publishes these for the ESP32 (`node.py` in the Gateway branch). Without a node, test the bridge by standing in for it with `as_node` (section 5; `GW_PW` is the gateway password from 2.2), or run the Pi with `NODE_I2C_ADDR=fake`.

| Topic | Direction | QoS / retained | What happens |
|---|---|---|---|
| `locker/node/cmd` | bridge → Pi | 1 / no (the Pi subscribes at QoS 0 and drops commands older than 5 s, so no stale unlock is replayed) | `{"request_id", "cmd": "unlock"|"lock", "door": "c1_out", "ttl_s": 60}` |
| `locker/node/ack` | Pi (for the node) → bridge | 1 / no | `{"request_id", "door", "state": "unlocked"|"locked", "ok", "reason"}`; refused: `ok: false`, `reason: "interlock"|"door_open"|"fault"` |
| `locker/node/door` | Pi (for the node) → bridge | 1 / no | `{"door", "closed"}` on every change |
| `locker/node/telemetry` | Pi (for the node) → bridge | 0 / no | about once a second: weights, doors, locks, tilt, shake. Stored for the graphs, and used to decide "parcel in" or "parcel out" |
| `locker/node/status` | Pi (for the node) → bridge | 1 / yes | `{"online": true, "fw"}` while the I2C link answers, `{"online": false}` after 3 failed reads. The bridge also sets it `{"online": false}` when the gateway's last will fires. |
| `locker/alert/<type>` | Pi (for the node) → bridge | 1 / no | `forced_door`, `door_left_open`, `interlock_fault`, `tamper` |

A whole drop-off by hand (bridge on). Open 3 SSH windows on the VM and paste the section 5 tools into each: `watch_all` in the first, `auto_ack` in the second, and the steps below in the third.

1. Tell the bridge the locker is empty and closed. Without a telemetry reading it treats every compartment as unavailable, and the courier page says the locker is full:
   ```sh
   tel() { as_node -t locker/node/telemetry -m "{\"weight_g\": {\"1\": $1, \"2\": 0}, \"doors\": {\"c1_out\": true, \"c1_in\": true, \"c2_out\": true, \"c2_in\": true}, \"locks\": {\"c1_out\": \"locked\", \"c1_in\": \"locked\", \"c2_out\": \"locked\", \"c2_in\": \"locked\"}, \"tilt_deg\": 0, \"shake\": false}"; }
   tel 0
   ```
2. Website: create an order, then enter its code on `/drop`. `watch_all` shows the bridge's `locker/node/cmd` unlock for `c1_out`, the `auto_ack` window prints `acked c1_out`, and the courier page says to use compartment 1.
3. Door opened and closed: `as_node -t locker/node/door -m '{"door": "c1_out", "closed": false}'`, then the same with `"closed": true`.
4. Relocked: `as_node -t locker/node/ack -m '{"request_id": null, "door": "c1_out", "state": "locked", "ok": true, "reason": null}'`.
5. The parcel's weight, steady for 2 seconds: `for i in 1 2 3 4; do tel 850; sleep 1; done`.
6. The courier page shows "Locked in". `watch_all` shows `locker/event/order` `stored` and a new `locker/gateway/waiting` (the Pi logs the new owner), the recipient gets the pickup link, and Discord's log channel gets the card.

The steps have to follow each other within the 60 s unlock window, or the bridge times out the drop-off. Pickup by link works the same way in reverse: the bridge unlocks `c1_in`, then you send the door open and closed, the relock, and `tel 0`.

### 6.3 Inside the backend (API ↔ bridge)

These never leave the VM. Watch them with `watch_all 'locker/event/#'` and `watch_all locker/web/request` while using the website.

| Topic | Direction | What it carries |
|---|---|---|
| `locker/web/request` | API → bridge | What a page asked for: `drop.start`, `drop.abort`, `pickup.unlock`, `admin.takeout`, `enroll.start`, `face.delete`, `alert.bad_codes` |
| `locker/event/flow` | bridge → API | Each step of a drop-off, pickup or takeout (`compartment_assigned`, `door_closed`, `stored`, `unlocked`, `collected`, `timeout`, `full`, `error` + `reason`). The API forwards them to the courier and pickup pages as live updates. |
| `locker/event/compartment` | bridge → API | A compartment's new state: `free`, `unlocked_outside`, `stored`, `open_inside`, `fault` |
| `locker/event/order` | bridge → API | An order's new status: `stored`, `collected`, `removed_by_admin`, ... |
| `locker/event/enroll` | bridge → API | The Pi's enrollment answer, passed on |
| `locker/alert/<type>` | any → bridge, API | Alerts. The bridge stores and posts them; the API pushes them to the admin pages. |

## 7. The ESP32 node (behind the Pi)

The ESP32 has no network connection and no broker user. It talks I2C to the Pi, and the Pi's `node.py` (Gateway branch) turns that into the topics in section 6.2. What the I2C side must provide is in the docstring at the top of `node.py`: `read()`, `unlock(door, ttl_s)`, `lock(door)` and `fw`.

- The ESP32 still enforces the interlock locally and relocks by itself when the door closes or `ttl_s` runs out, so the doors stay safe when the Pi, the broker or the network is down.
- The Pi works out `forced_door`, `door_left_open` (120 s) and `tamper` (`TILT_ALERT_DEG`, or shake) from the ESP32's raw state.

## 8. When something goes wrong

| Symptom | Check |
|---|---|
| Pi: `[SSL: CERTIFICATE_VERIFY_FAILED]` | `MQTT_HOST` must be the `DOMAIN` name, not the IP. The Pi's clock must be right (`timedatectl`). The broker must have the current certificate: run `sudo sh mosquitto/sync-cert.sh` on the VM. |
| Pi: connection refused or timed out | Port 8883 is missing from the Lightsail firewall, or the broker isn't running (`docker compose --profile real ps`). |
| Pi: `Not authorized` / `bad user name or password` | The gateway password doesn't match `mosquitto/passwd`. Run 2.2 again, or check for a stray space in the Pi's `.env`. |
| Connected, but a message never arrives | The access rules dropped it: a client may only publish and read the topics in `mosquitto/acl`. Check the topic spelling against section 6. |
| Pi connects and disconnects every few seconds | Two copies of the gateway are running (same client ID). Stop the one in the terminal. |
| Broker won't start, log says it can't load the certificate | Run `sudo sh mosquitto/sync-cert.sh`. The files in `mosquitto/certs/` must belong to user 1883. |
| Health page says gateway down, but the Pi runs | The bridge isn't running (section 4), so nothing records the Pi's status. Check `docker compose logs --tail 50 bridge`. The status is retained, so the bridge picks it up as soon as it starts. |
| Website says "The locker is offline right now" (`503 locker_offline`) | The API can't reach the broker: `MQTT_PASSWORD` in `.env` doesn't match the `api` user, or the broker is down. `docker compose logs --tail 20 api` shows `mqtt down (...)`. |
| Every unlock ends in `node_unavailable`, and the Pi logs `dropped stale node/cmd` | The Pi's clock is off, so every command looks stale. `timedatectl` on the Pi must show `System clock synchronized: yes`. |
| Courier page always says the locker is full | The bridge has no telemetry from the node (it needs at least one reading), or a compartment isn't `free` (admin page). |
| `git pull` on the VM complains about `mosquitto/` | Only `passwd` and `certs/` belong to user 1883, and both are gitignored. If something else changed owner, run `sudo chown -R ubuntu:ubuntu mosquitto/acl mosquitto/mosquitto.conf mosquitto/sync-cert.sh`. |
