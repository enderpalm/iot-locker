# Sequence diagrams: every locker flow (ESP32 behind the Pi)

These diagrams show every flow between the website, the backend, this Pi and the ESP32. The ESP32 talks **I2C to the Pi only**. The Pi is the locker's only MQTT client and publishes `locker/node/*` for the ESP32. Topics and payloads are the ones in the project's `docs/mqtt-topics.md`.

Participants:
- **Browser:** the courier, recipient or admin page.
- **API:** FastAPI on the VM.
- **Bridge:** on the VM. It owns compartment state and is the only one that sends hardware commands.
- **Pi:** the gateway. It runs `gateway.py`, `node.py` and `hardware.py`.
- **ESP32:** the sensor node. It runs the latches, door switches, load cells and IMU, and keeps its own interlock and ttl relock.

Arrows between the API, the Bridge and the Pi are MQTT through Mosquitto on the VM. Arrows between the Pi and the ESP32 are I2C calls (`read()`, `unlock()`, `lock()`). The Browser talks to the API over HTTPS and SSE.

Contents:
1. Startup and steady state
2. Courier drop, success
3. Drop: door never opened (timeout)
4. Drop: door closed but no weight
5. Drop: locker full or no telemetry
6. Unlock refused: bridge interlock, ESP32 interlock, no ack
7. Pickup by link (collected, or parcel left inside)
8. Pickup by face, success
9. Face pickup failures
10. Admin takeout
11. Enrollment from the phone
12. Enrollment from the Pi camera
13. Face delete (including while the Pi is offline)
14. Pi goes offline, comes back, and a stale command is dropped
15. I2C link to the ESP32 fails
16. Alerts the Pi works out from ESP32 state
17. Motion after hours (PIR in the dark)

---

## 1. Startup and steady state

```mermaid
sequenceDiagram
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    B->>P: gateway/waiting (retained) {waiting:[...]}
    Note over P: connects with TLS 8883, persistent session,<br/>last will gateway/status {online:false}
    P->>B: gateway/status {online:true, camera, liveness_service} (retained)
    Note over P: subscribes to gateway/waiting, feedback and enroll/cmd at QoS 1,<br/>and node/cmd at QoS 0 (never queued while offline)
    P->>B: node/status (announce: the current I2C link state)
    loop every 0.2 s
        P->>E: read()
        E-->>P: {weight_g, doors, locks, tilt_deg, shake}
        Note over P: first good read: online unknown → true
        opt online changed, or 30 s since the last status (heals a late bridge "offline")
            P->>B: node/status {online:true, fw} (retained)
        end
        opt a door changed, or a latch relocked by itself
            P->>B: node/door / node/ack {request_id:null, state:locked}
        end
        opt 1 s since the last telemetry
            P->>B: node/telemetry (QoS 0)
            Note over B: S.tel and S.locks updated,<br/>rows written for Grafana
        end
    end
    loop sensors (hardware.py)
        P->>B: gateway/presence (on change), gateway/light {lux} (every 5 s)
    end
```

## 2. Courier drop, success

```mermaid
sequenceDiagram
    actor C as Courier
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    C->>U: enters the 3-digit code
    U->>A: POST /api/drop/lookup {code}
    A->>A: code valid, unused, not expired, not locked out
    A-->>U: {session_id}
    U->>A: GET /api/drop/{session_id}/events (SSE)
    A->>B: web/request {type:drop.start, order_id, session_id}
    B->>B: pick_compartment(): free, doors closed, empty → 1<br/>interlock_ok(c1_out)
    B->>P: node/cmd {request_id, cmd:unlock, door:c1_out, ttl_s:60, ts}
    Note over B: ack watchdog starts (5 s)
    P->>P: cmd_fresh(ts) ✓
    P->>E: unlock(c1_out, 60)
    E->>E: local interlock ✓, latch opens
    E-->>P: {ok:true, state:unlocked}
    P->>B: node/ack {request_id, door:c1_out, state:unlocked, ok:true}
    B->>A: event/compartment {1, unlocked_outside}
    B->>A: event/flow {drop, compartment_assigned, compartment:1}
    A-->>U: SSE "Use compartment 1"
    C->>E: opens the door, puts the parcel in
    P->>E: read() (poll)
    P->>B: node/door {c1_out, closed:false}
    C->>E: closes the door
    E->>E: relocks by itself when the door closes
    P->>E: read() (poll)
    P->>B: node/door {c1_out, closed:true}
    B->>A: event/flow {drop, door_closed}
    P->>B: node/ack {request_id:null, c1_out, state:locked}
    loop telemetry 1 Hz
        P->>B: node/telemetry {weight_g:{"1":850}}
    end
    B->>B: weight ≥ empty+20 g, stable for 2 s, door closed, latch locked
    B->>B: order → stored, new pickup token, Discord + web notice
    B->>A: event/compartment {1, stored}, event/order {stored}
    B->>A: event/flow {drop, stored}
    A-->>U: SSE "Stored, thank you"
    B->>P: gateway/waiting (retained) now includes the owner
```

## 3. Drop: door never opened (timeout)

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    Note over B,E: same as diagram 2, up to node/ack unlocked and "Use compartment 1"
    Note over E: nobody opens the door within ttl_s = 60 s
    E->>E: ttl ran out → relocks
    P->>E: read() (poll)
    E-->>P: locks.c1_out = locked (it was unlocked)
    P->>B: node/ack {request_id:null, c1_out, state:locked}
    B->>B: job.unlocked and not job.opened → timeout
    B->>A: event/compartment {1, free}
    B->>A: event/flow {drop, timeout}
    A-->>U: SSE "Time ran out, enter the code again"
```

## 4. Drop: door closed but no weight

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    Note over B,E: diagram 2 up to door closed and relocked, but nothing was put in
    loop telemetry 1 Hz
        P->>B: node/telemetry {weight_g:{"1":0.3}}
    end
    B->>B: 10 s after the close, still no settled parcel
    B->>A: event/compartment {1, fault} (held, not given to another courier)
    B->>B: alert/no_weight (stored, Discord alert card)
    B->>A: event/flow {drop, error, reason:no_weight}
    A-->>U: SSE error
```

## 5. Drop: locker full or no telemetry

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge

    U->>A: POST /api/drop/lookup {code}
    A->>B: web/request {drop.start}
    alt both compartments stored, fault, or not empty
        B->>B: pick_compartment() → None
    else no node/telemetry yet (Pi or I2C down since the bridge started)
        B->>B: S.tel is None → None (fail-secure)
    end
    B->>A: event/flow {drop, full}
    A-->>U: SSE "Locker is full"
```

## 6. Unlock refused: bridge interlock, ESP32 interlock, no ack

```mermaid
sequenceDiagram
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    A->>B: web/request (drop.start / pickup.unlock / admin.takeout), or a face match
    alt bridge interlock fails (a door open, other latch unlocked, or no telemetry)
        B->>B: interlock_ok() false: no node/cmd is sent
        B->>B: alert/interlock_fault
        B->>A: event/flow {error, reason:interlock}
        Note right of B: a face job gets gateway/feedback {denied} instead
    else ESP32 refuses (its own interlock)
        B->>P: node/cmd {unlock, door}
        P->>E: unlock(door, 60)
        E-->>P: {ok:false, state:locked, reason:interlock}
        P->>B: node/ack {ok:false, reason:interlock}
        P->>B: alert/interlock_fault {door, "node refused unlock"}
        B->>A: event/flow {error, reason:interlock}
    else I2C error during unlock()
        B->>P: node/cmd {unlock, door}
        P->>E: unlock(door, 60)
        E--xP: OSError
        P->>B: node/ack {ok:false, state:locked, reason:fault}
        B->>A: event/flow {error, reason:fault}
    else no answer (Pi offline, or the command was dropped as stale)
        B->>P: node/cmd {unlock, door}
        Note over B: 5 s pass with no node/ack
        B->>A: event/flow {error, reason:node_unavailable}
    end
```

## 7. Pickup by link (collected, or parcel left inside)

```mermaid
sequenceDiagram
    actor R as Recipient
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    R->>U: opens /pickup/{token} (from the notification)
    U->>A: GET /api/pickup/{token}
    U->>A: GET /api/pickup/{token}/events (SSE)
    R->>U: Unlock
    U->>A: POST /api/pickup/{token}/unlock
    A->>B: web/request {pickup.unlock, order_id, method:link}
    B->>B: order stored, compartment and user not busy, interlock_ok(c1_in)
    B->>P: node/cmd {unlock, c1_in, ttl_s:60, ts}
    P->>E: unlock(c1_in, 60)
    E-->>P: {ok:true, state:unlocked}
    P->>B: node/ack {unlocked}
    B->>A: event/compartment {1, open_inside}, event/flow {pickup, unlocked}
    A-->>U: SSE "Compartment 1 is open"
    R->>E: opens the inside door
    P->>B: node/door {c1_in, closed:false}
    R->>E: closes it
    P->>B: node/door {c1_in, closed:true}
    P->>B: node/ack {request_id:null, c1_in, locked}
    loop telemetry
        P->>B: node/telemetry
    end
    alt weight back within 20 g of empty, stable for 2 s
        B->>B: order → collected (method link), token used now
        B->>A: event/compartment {1, free}, event/order {collected}
        B->>A: event/flow {pickup, collected}
        A-->>U: SSE "Collected"
        B->>P: gateway/waiting (retained) without this owner
    else parcel still on the scale
        B->>A: event/compartment {1, stored}
        B->>A: event/flow {pickup, error, reason:parcel_still_inside}
        A-->>U: SSE "Parcel still inside, try again"
    end
```

## 8. Pickup by face, success

```mermaid
sequenceDiagram
    actor R as Recipient
    participant B as Bridge
    participant P as Pi
    participant L as Liveness service
    participant E as ESP32

    Note over P: gateway/waiting is not empty
    R->>P: walks up (PIR)
    P->>B: gateway/presence {present:true}
    P->>P: camera on
    P->>P: embed(frame) → decide() against waiting owners only → match user 7
    P->>L: POST one matched frame (HTTPS)
    L-->>P: {live:true, score}
    P->>B: gateway/face {attempt_id, match:true, best_user_id:7, liveness:{pass}, final:true}
    B->>B: face_unlock_ok, oldest stored parcel of user 7 → c1, interlock_ok(c1_in)
    B->>P: node/cmd {request_id:attempt_id, unlock, c1_in, ts}
    P->>E: unlock(c1_in, 60)
    E-->>P: {ok:true, state:unlocked}
    P->>B: node/ack {unlocked}
    B->>B: compartment open_inside, event/flow {pickup, unlocked}
    B->>P: gateway/feedback {attempt_id, unlocked, compartment:1}
    P->>P: LED "unlocked" pattern (logged only for now)
    Note over R,E: open, take the parcel, close: same as the end of diagram 7<br/>(order collected, method face)
    B->>P: gateway/waiting (retained) updated
    Note over P: other parcels for the same person: a new face check after leaving and coming back
```

## 9. Face pickup failures

```mermaid
sequenceDiagram
    participant B as Bridge
    participant P as Pi
    participant L as Liveness service

    alt no match (score < MATCH_THRESHOLD)
        P->>B: gateway/face {match:false, liveness:{skipped}}
        Note over P,L: no frame leaves the Pi
        B->>B: logs face_attempts, no reply
    else match, liveness fail (photo or screen)
        P->>L: one frame
        L-->>P: {live:false}
        P->>B: gateway/face {match:true, liveness:{fail}}
        B->>B: logs it, no unlock, no reply
    else liveness service unreachable
        P->>L: one frame
        L--xP: timeout / HTTP error
        P->>B: gateway/face {liveness:{unavailable}}
        P->>B: alert/liveness_unavailable
        B->>B: no unlock: the person uses the link
    else match + pass, but the bridge refuses
        P->>B: gateway/face {match:true, liveness:{pass}}
        alt no stored parcel / busy (an inside door already open for this user)
            B->>P: gateway/feedback {denied}
        else interlock, node refusal or ack timeout
            Note over B: see diagram 6
            B->>P: gateway/feedback {denied}
        end
    end
    opt third failed attempt (final:true)
        P->>B: alert/face_failures {"3 failed attempts, use the link"}
        P->>P: camera paused for 30 s, session done until the person leaves
    end
```

## 10. Admin takeout

```mermaid
sequenceDiagram
    actor Ad as Admin
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    Ad->>U: Overdue list → Take out
    U->>A: POST /api/admin/orders/{id}/takeout
    A->>B: web/request {admin.takeout, order_id, admin_id}
    B->>B: order stored and overdue, interlock_ok(cN_in)
    B->>P: node/cmd {unlock, cN_in}
    P->>E: unlock(cN_in, 60)
    E-->>P: {ok:true, state:unlocked}
    P->>B: node/ack {unlocked}
    B->>A: event/flow {takeout, unlocked}
    Note over Ad,E: open, take the parcel, close, relock, weight empty (as in diagram 7)
    B->>B: order → removed_by_admin, collected_method admin
    B->>A: event/order {removed_by_admin}, event/flow {takeout, collected}
    B->>B: owner notified "An admin took your parcel out"
    B->>P: gateway/waiting (retained) updated
```

## 11. Enrollment from the phone

```mermaid
sequenceDiagram
    actor R as Recipient
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi

    R->>U: takes photos on the phone
    U->>A: POST /api/me/face {photos}
    A->>A: keeps the photos in memory behind a one-time token (2 min)
    A->>B: web/request {enroll.start, user_id, source:phone, url}
    B->>P: gateway/enroll/cmd {fetch, user_id, url}
    P->>A: GET /api/gateway/enroll/{token} (HTTPS, once)
    A-->>P: {photos} (then deleted from memory)
    P->>P: embed each photo, delete the photos
    alt faces found
        P->>P: embeddings.json[user_id] = embs
        P->>B: gateway/enroll/progress {done, stored:n}
    else no face / fetch failed / deleted while in flight
        P->>B: gateway/enroll/progress {failed, reason}
    end
    B->>A: event/enroll (same fields)
    A-->>U: result (waits up to 30 s)
```

## 12. Enrollment from the Pi camera

```mermaid
sequenceDiagram
    actor Ad as Admin
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi

    Ad->>U: user → Enroll at the locker
    U->>A: POST /api/admin/users/{id}/face/capture
    U->>A: GET .../face/capture/{request_id}/events (SSE)
    A->>B: web/request {enroll.start, user_id} (no url)
    B->>P: gateway/enroll/cmd {capture, user_id, frames:5}
    alt today (not built on the Pi)
        P->>B: gateway/enroll/progress {failed, reason:not_built}
    else planned
        loop 5 shots
            P->>B: gateway/enroll/progress {capturing, step, of:5, hint}
            B->>A: event/enroll
            A-->>U: SSE hint
        end
        P->>B: gateway/enroll/progress {done, stored:5}
    end
    B->>A: event/enroll
    A-->>U: SSE result
```

## 13. Face delete (including while the Pi is offline)

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant M as Mosquitto
    participant P as Pi

    U->>A: DELETE /api/me/face (or /api/admin/users/{id}/face)
    A->>B: web/request {face.delete, user_id}
    B->>M: gateway/enroll/cmd {delete, user_id} QoS 1
    alt Pi online
        M->>P: delivered
    else Pi offline
        M->>M: queued in the Pi's persistent session (QoS 1)
        Note over P: ... Pi reconnects with clean_session=false
        M->>P: delivered on reconnect
    end
    P->>P: drop embeddings for user_id, deleted_at = now<br/>(a fetch still in flight is discarded)
```

## 14. Pi goes offline, comes back, and a stale command is dropped

```mermaid
sequenceDiagram
    participant A as API
    participant B as Bridge
    participant M as Mosquitto
    participant P as Pi
    participant E as ESP32

    P--xM: power or network lost
    M->>B: gateway/status {online:false} (last will, retained)
    B->>M: node/status {online:false} (retained, the node is only reachable through the Pi)
    M->>B: node/status {online:false}
    B->>B: device_status: gateway and node offline, Discord card
    Note over E: keeps every latch locked, local interlock, ttl relock
    A->>B: web/request {pickup.unlock}
    B->>M: node/cmd {unlock, c1_in, ts} QoS 1
    Note over M: Pi subscribed at QoS 0 → not queued for the offline session
    Note over B: 5 s with no ack
    B->>A: event/flow {error, reason:node_unavailable}
    P->>M: reconnect (persistent session)
    P->>B: gateway/status {online:true} (retained)
    P->>B: node/status {online:true, fw} (announce, retained)
    opt a node/cmd still reaches the Pi late (in flight during the reconnect)
        M->>P: node/cmd {ts: 30 s ago}
        P->>P: cmd_fresh() false → log "dropped stale node/cmd (age 30 s)"
        Note over P,E: no unlock() and no ack
    end
```

## 15. I2C link to the ESP32 fails

```mermaid
sequenceDiagram
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    loop poll 0.2 s
        P->>E: read()
        E--xP: OSError (bus stuck, cable, ESP32 reset)
    end
    Note over P: 3 failed reads in a row
    P->>B: node/status {online:false} (retained)
    B->>B: device_status node offline, Discord card
    Note over B: no new telemetry, so S.tel goes stale
    A->>B: web/request (an unlock)
    B->>P: node/cmd {unlock}
    P->>E: unlock()
    E--xP: OSError
    P->>B: node/ack {ok:false, state:locked, reason:fault}
    B->>A: event/flow {error, reason:fault}
    P->>E: read()
    E-->>P: snapshot
    P->>B: node/status {online:true, fw} (retained)
    P->>B: node/door / node/ack for anything that changed while the link was down
```

## 16. Alerts the Pi works out from ESP32 state

```mermaid
sequenceDiagram
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    loop poll 0.2 s
        P->>E: read()
        E-->>P: snapshot
    end
    alt door went closed → open while its latch reads locked
        P->>B: alert/forced_door {door}
    else door open ≥ 120 s (once per opening)
        P->>B: alert/door_left_open {door}
    else tilt ≥ TILT_ALERT_DEG or shake (when it starts)
        P->>B: alert/tamper {door:null}
    end
    B->>B: alerts table, Discord card with Acknowledge
    Note over B: bad_codes, no_weight and interlock_fault (bridge-side) come from the bridge itself
```

## 17. Motion after hours (PIR in the dark)

```mermaid
sequenceDiagram
    actor X as Someone in the dark office
    participant P as Pi
    participant B as Bridge
    participant A as API
    participant U as Admin page

    loop every 5 s
        P->>P: read the light sensor → lux
        P->>B: gateway/light {lux} (QoS 0)
    end
    X->>P: moves in front of the PIR
    loop every 0.2 s tick
        P->>P: PIR high? add the tick to the last-10-s window
    end
    alt lux < LUX_DARK and PIR high ≥ 3 s of the last 10 s, first time this visit, not within 5 min
        P->>B: alert/after_hours_motion {door:null, "motion for 3 s in the dark (12 lux)"}
        B->>B: alerts table, Discord card with Acknowledge
        B->>A: alert passed on
        A-->>U: Alerts page shows "Motion after hours"
    else light on, a short glitch (< 3 s), already alerted this visit, or no light sensor
        Note over P: no alert
    end
    Note over P: the visit ends once the PIR is quiet for PIR_HOLD_S (5 s)
```
