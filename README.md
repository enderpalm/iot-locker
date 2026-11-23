# Anti-Fanum Tax Vault

A 2-slot smart parcel locker, built for the IoT Systems course (2110575). Each slot has two doors:

- **Outside door:** a courier enters a 3-digit code on the website and drops the parcel in.
- **Inside door (in the office):** the recipient picks the parcel up with their face, or with a one-time link sent to them.

The locker weighs every parcel, watches its doors and reports to a cloud backend. The backend runs the website, sends notifications, stores history and shows dashboards.

## Architecture

```mermaid
flowchart LR
  subgraph locker["Locker"]
    direction TB
    esp_io["Servos ×4 (latches)<br/>Reed switches ×4<br/>Load cells ×2<br/>Slot LEDs"]
    esp["ESP32 node<br/>(both slots, interlock)"]
    pi_io["Camera, PIR,<br/>light sensor, IMU,<br/>(LED matrix)"]
    pi["Raspberry Pi<br/>gateway"]
    esp_io --- esp
    pi_io --- pi
    esp <-->|"UART<br/>binary frames"| pi
  end

  subgraph cloud["Cloud VM"]
    direction TB
    broker["Mosquitto broker"]
    bridge["Bridge<br/>(locker state machine)"]
    api["API"]
    db[("PostgreSQL /<br/>TimescaleDB")]
    broker <--> bridge
    broker <--> api
    bridge --> db
    api <--> db
  end

  pi <-->|"MQTT over TLS :8883<br/>one client: gateway"| broker
  api <--> web["Website<br/>courier · recipient · admin"]
  db --> grafana["Grafana"]
  bridge --> discord["Discord alerts"]
```

| Part | What it does |
|---|---|
| **ESP32 node** | Runs both slots: moves the latch servos, reads the reed switches and load cells, lights the slot LEDs. It enforces the door interlock by itself, so the doors stay safe even without the Pi or the internet. It has no network connection and only talks to the Pi. |
| **Raspberry Pi gateway** | The only locker device on the internet. It does face recognition with the camera, reads the PIR, light sensor and IMU, and passes messages between the ESP32 and the cloud. |
| **Broker (Mosquitto)** | Carries every message between the locker and the backend. Each device has its own login and its own allowed topics. |
| **Bridge** | Owns the locker state: decides when a door may unlock, whether a parcel is in, and when an order is collected. It is the only part that commands the hardware. |
| **API + database** | The website's backend: orders, users, face enrollment, alerts, and the sensor history. |
| **Website** | The courier drop-off page, the recipient pickup and face enrollment pages, and the admin pages. |
| **Grafana, Discord** | Dashboards of the sensor history, and alert cards with an Acknowledge button. |

How they talk to each other, message by message: **[protocol.md](protocol.md)**. Pins and wiring are documented with each part.

## Where things are

Each part lives on its own branch, in a folder of the same name. `main` holds only these root docs.

| Branch | Folder | Contents |
|---|---|---|
| `Backend` | `Backend/` | API, bridge, database schema, broker config, Grafana. Setup: `README.md`, `setup.md`, `mqtt.md`. |
| `Frontend` | `Frontend/` | The website (React + Vite, deployed on Vercel) |
| `Gateway` | `Gateway/` | The Pi program (Python, uv). Setup: `SETUP.md`. |
| `Node` (to come) | `Node/` | The ESP32 firmware |

## Status

The backend, the website and the Pi's MQTT side work end to end in mock mode. Still to do: the ESP32 firmware, the Pi's serial link to it, the face model on the Pi, and testing on the real hardware.
