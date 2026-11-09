#!/usr/bin/env bash
# Pi setup for the gateway. Run from this folder: bash setup.sh   Safe to run again (after a git pull, too).
set -euo pipefail
cd "$(dirname "$0")"

# mosquitto-clients for tools.sh; the rest are the hardware libraries (apt-only on the Pi, so the venv sees them)
sudo apt-get update
sudo apt-get install -y mosquitto-clients i2c-tools python3-gpiozero python3-lgpio python3-smbus2 python3-picamera2
if command -v raspi-config >/dev/null; then sudo raspi-config nonint do_i2c 0; fi   # I2C on, for the light sensor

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

# The venv uses the system Python with its apt packages (gpiozero, picamera2, smbus2).
if /usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 13))'; then
  grep -qs 'include-system-site-packages = true' .venv/pyvenv.cfg || { rm -rf .venv; "$UV" venv --system-site-packages --python /usr/bin/python3; }
else
  echo "warning: system Python is older than 3.13 (Bookworm). MQTT works, but the hardware libraries won't load. Use Raspberry Pi OS Trixie."
fi
"$UV" sync

sudo tee /etc/systemd/system/vault-gateway.service >/dev/null <<UNIT
[Unit]
Description=Anti-Fanum Tax Vault Pi gateway
After=network-online.target time-sync.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$PWD
ExecStart=$UV run --env-file .env python gateway.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable vault-gateway
sudo systemctl restart vault-gateway
echo "vault-gateway is running. Follow its log with: journalctl -u vault-gateway -f"
