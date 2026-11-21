#!/usr/bin/env bash
# Pi setup for the gateway. Run from this folder: bash setup.sh   Safe to run again (after a git pull, too).
set -euo pipefail
cd "$(dirname "$0")"

# mosquitto-clients for tools.sh; the rest are the hardware libraries (apt-only on the Pi, so the venv sees them)
sudo apt-get update
sudo apt-get install -y mosquitto-clients i2c-tools python3-gpiozero python3-lgpio python3-smbus2 python3-spidev python3-serial python3-picamera2
if command -v raspi-config >/dev/null; then
  sudo raspi-config nonint do_i2c 0        # I2C on, for BH1750 light sensor & MPU6050 IMU
  sudo raspi-config nonint do_spi 0        # SPI on, for MAX7219 LED matrix
  sudo raspi-config nonint do_serial_cons 1 || true  # disable serial login shell on UART
  sudo raspi-config nonint do_serial_hw 0   || true  # enable UART hardware port
fi
sudo usermod -aG dialout,i2c,spi,gpio,video "$USER" || true

export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
UV=$(command -v uv)

if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  read -rp "MQTT_HOST (the VM's DOMAIN name, not its IP): " host
  read -rsp "MQTT_PASSWORD (the broker's gateway password): " pw; echo
  sed -i "s|^MQTT_HOST=.*|MQTT_HOST=$host|; s|^MQTT_PASSWORD=.*|MQTT_PASSWORD=$pw|" .env
fi

# The venv uses the system Python with its apt packages (gpiozero, picamera2, smbus2, spidev).
grep -qs 'include-system-site-packages = true' .venv/pyvenv.cfg 2>/dev/null || {
  rm -rf .venv
  "$UV" venv --system-site-packages --python /usr/bin/python3
}
"$UV" sync --no-dev
"$UV" run python scripts/download_models.py

sudo tee /etc/systemd/system/vault-gateway.service >/dev/null <<UNIT
[Unit]
Description=Anti-Fanum Tax Vault Pi gateway
After=network-online.target time-sync.target
Wants=network-online.target

[Service]
Type=notify
NotifyAccess=main
User=$USER
WorkingDirectory=$PWD
ExecStart=$UV run --env-file .env python gateway.py
Restart=always
RestartSec=3
WatchdogSec=30

[Install]
WantedBy=multi-user.target
UNIT

# Optional auto-updater timer (pulls tagged releases or Gateway branch updates and restarts cleanly)
sudo tee /etc/systemd/system/vault-gateway-update.service >/dev/null <<UPD
[Unit]
Description=Check and apply tagged updates for Anti-Fanum Tax Vault Pi gateway
After=network-online.target

[Service]
Type=oneshot
User=$USER
WorkingDirectory=$PWD
ExecStart=/bin/bash $PWD/deploy-pull.sh
UPD

sudo tee /etc/systemd/system/vault-gateway-update.timer >/dev/null <<TMR
[Unit]
Description=Periodic OTA update check for Anti-Fanum Tax Vault Pi gateway

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
TMR

sudo systemctl daemon-reload
sudo systemctl enable vault-gateway vault-gateway-update.timer
sudo systemctl start vault-gateway-update.timer
sudo systemctl restart vault-gateway
echo "vault-gateway and vault-gateway-update.timer are running."
echo "Follow logs: journalctl -u vault-gateway -f"
echo "Run interactive hardware/AI bench TUI: uv run --env-file .env python scripts/tui.py"
