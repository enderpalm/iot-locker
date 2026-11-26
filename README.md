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
    pi_io["Camera (IMX708), VL53L0X ToF / PIR,<br/>BH1750, MPU6050, MAX7219 matrix"]
    pi["Raspberry Pi<br/>gateway"]
    esp_io --- esp
    pi_io --- pi
    esp <-->|"UART<br/>COBS + CRC-16"| pi
  end

  subgraph cloud["Cloud / Proxmox"]
    direction TB
    broker["Mosquitto broker"]
    bridge["Bridge<br/>(locker state machine)"]
    api["API"]
    liveness["Liveness service<br/>(2-scale ONNX + optional VLM)"]
    db[("PostgreSQL /<br/>TimescaleDB")]
    broker <--> bridge
    broker <--> api
    bridge --> db
    api <--> db
  end

  pi <-->|"MQTT over TLS :8883<br/>one client: gateway"| broker
  pi -->|"HTTPS face crop<br/>(uncertain band only)"| liveness
  api <--> web["Website<br/>courier · recipient · admin"]
  db --> grafana["Grafana"]
  bridge --> discord["Discord alerts"]
```

| Part | What it does |
|---|---|
| **ESP32 node** | Runs both slots: moves the latch servos, reads the reed switches and load cells, lights the slot LEDs. It enforces the door interlock by itself, so the doors stay safe even without the Pi or the internet. It has no network connection and only talks to the Pi. |
| **Raspberry Pi gateway** | The only locker device on the internet. Runs face recognition (YuNet + SFace) and 2-scale passive liveness (1.5× + 2.7× MiniFAS + IMX708 focus-distance & VL53L0X close-up guards), reads VL53L0X ToF / PIR, BH1750 light sensor and MPU6050 IMU, drives the animated MAX7219 8×8 LED matrix, and relays ESP32 UART frames over MQTT. |
| **Cloud Liveness (`Liveness/`)** | Standalone Dockerized FastAPI service (`POST /api/gateway/liveness`) running a 2-scale ONNX ensemble (CPU/CUDA) plus optional Ollama VLM fallback when local liveness is uncertain. Never stores images. |
| **Broker (Mosquitto)** | Carries every message between the locker and the backend. Each device has its own login and its own allowed topics. |
| **Bridge** | Owns the locker state: decides when a door may unlock, whether a parcel is in, and when an order is collected. It is the only part that commands the hardware. |
| **API + database** | The website's backend: orders, users, face enrollment, alerts, and the sensor history. |
| **Website** | The courier drop-off page, the recipient pickup and face enrollment pages, and the admin pages. |
| **Grafana, Discord** | Dashboards of the sensor history, and alert cards with an Acknowledge button. |

How they talk to each other, message by message: **[protocol.md](protocol.md)**. Pins and wiring are documented with each part.

## Where things are

| Branch | Folder | Contents |
|---|---|---|
| `main` / `Gateway` | `Gateway/` | The Pi gateway runtime (`gateway.py`, `inference.py`, `node.py`, `hardware.py`, `dev.py`, animated `matrix_frames.json`, TUI, OTA updater). Setup: [`Gateway/README.md`](Gateway/README.md). |
| `main` / `Gateway` | `Liveness/` | Standalone containerized cloud liveness service (`Dockerfile`, `docker-compose.yml`, `app.py`). |
| `Backend` | `Backend/` | API, bridge, database schema, broker config, Grafana. Setup: `README.md`, `setup.md`, `mqtt.md`. |
| `Frontend` | `Frontend/` | The website (React + Vite, deployed on Vercel). |
| `Node` | `Node/` | The ESP32 firmware. |

## Status

- **Working on real Pi 5 + ESP32-S3 hardware & cloud broker:** MQTT over TLS, YuNet + SFace face recognition, 2-scale local MiniFAS + IMX708 focus-distance & VL53L0X close-up guards + `Liveness/` cloud fallback, VL53L0X ToF (`0x29`) / PIR + BH1750 (`0x23`, auto-re-wake) + MPU6050 (`0x68`) tamper detection, animated MAX7219 8×8 LED matrix, live ESP32-S3 COBS + CRC-16 UART link (`/dev/ttyAMA4`, `SERVO 0x85` live angle tuning + NVS persistence, negative weight clamp, empty courier drop reset to `free`), thin SSH TUI (`scripts/tui.py`), and shared-camera MJPEG debug stream (`DEV_CAM_PORT`).
- **Remaining:** finish wiring/calibrating compartment 2 hardware on ESP32-S3, host `Liveness/` on Proxmox GPU instance, and run final accuracy/latency evaluation.
