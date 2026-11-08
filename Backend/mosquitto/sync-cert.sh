#!/bin/sh
# Give the MQTT broker the HTTPS certificate Caddy already has for $DOMAIN, and restart the broker when it changed.
# Run as root from anywhere:  sudo sh ~/iot-locker/Backend/mosquitto/sync-cert.sh
# Caddy renews about 30 days before expiry, so a daily cron job keeps the broker in step (mqtt.md, step 2.3).
set -eu
umask 077
cd "$(dirname "$0")/.."
DOMAIN=$(sed -n 's/^DOMAIN=//p' .env)
[ -n "$DOMAIN" ] || { echo "DOMAIN is empty in .env"; exit 1; }
dir=$(docker compose exec -T caddy sh -c "ls -d /data/caddy/certificates/*/$DOMAIN 2>/dev/null | head -1" || true)
[ -n "$dir" ] || { echo "Caddy has no certificate for $DOMAIN yet: open https://$DOMAIN once, then retry"; exit 1; }
mkdir -p mosquitto/certs
docker compose exec -T caddy cat "$dir/$DOMAIN.crt" > mosquitto/certs/new.pem
if cmp -s mosquitto/certs/new.pem mosquitto/certs/fullchain.pem; then
  rm mosquitto/certs/new.pem
  exit 0
fi
docker compose exec -T caddy cat "$dir/$DOMAIN.key" > mosquitto/certs/privkey.pem
mv mosquitto/certs/new.pem mosquitto/certs/fullchain.pem
chown 1883:1883 mosquitto/certs/fullchain.pem mosquitto/certs/privkey.pem   # the broker runs as uid 1883
docker compose --profile real restart mosquitto >/dev/null 2>&1 || true      # not started yet: nothing to restart
echo "broker certificate updated for $DOMAIN"
