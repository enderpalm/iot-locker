# Running the backend on AWS Lightsail (real locker)

One small Ubuntu VM runs everything for the real locker: the database, the API, Caddy (HTTPS), the MQTT broker and the bridge. The Raspberry Pi gateway connects out to the broker on port 8883. This guide goes from an empty AWS account to a working locker, and covers updates, backups and cost. Every block can be pasted as it is.

Commands run in the VM's terminal (Lightsail → your instance → **Connect using SSH**), from `~/iot-locker/Backend` unless it says otherwise.

Already running the old mock-mode VM? Skip to [section 10](#10-switching-an-existing-mock-mode-vm).

## Contents
1. [Before you start](#1-before-you-start)
2. [Create the VM](#2-create-the-vm)
3. [Install the software](#3-install-the-software)
4. [Configure](#4-configure)
5. [Broker users](#5-broker-users)
6. [Start](#6-start)
7. [Check that it works](#7-check-that-it-works)
8. [Day-to-day](#8-day-to-day)
9. [Updating](#9-updating)
10. [Switching an existing mock-mode VM](#10-switching-an-existing-mock-mode-vm)
11. [Backups and snapshots](#11-backups-and-snapshots)
12. [Pausing, stopping and cost](#12-pausing-stopping-and-cost)
13. [When something goes wrong](#13-when-something-goes-wrong)

## 1. Before you start

- An AWS account with Lightsail, and about $12 a month of credit for the 2 GB plan.
- A GitHub account that can read the private repo `enderpalm/iot-locker`.
- The Discord app's client ID, client secret and bot token, your own Discord user ID (it becomes the superadmin), and the IDs of the log and alert channels.
- The website's address (for example `https://<your-project>.vercel.app`).
- Whoever sets up the Pi: they need the `DOMAIN` and the gateway password from section 5.

## 2. Create the VM

1. Lightsail console → **Create instance**.
2. **Region:** the closest to you. **Platform:** Linux/Unix. **Blueprint:** *OS only* → **Ubuntu 24.04 LTS**.
3. **Network type:** **dual-stack**. Don't pick IPv6-only, because GitHub can't be reached over IPv6.
4. **Plan type:** General purpose → **2 GB RAM** (about $12/month).
5. Name it `vault` and create it.
6. **Static IP:** Lightsail → **Networking → Create static IP**, attach it to `vault`, name it `vault-ip`. Without it, the address changes on every stop and start.
7. **Firewall:** instance → **Networking** → **IPv4 Firewall**. Keep SSH (22) and HTTP (80), and add **HTTPS (443)** and **Custom TCP 8883** (MQTT over TLS, for the Pi). All four must be open to any address. If you get "At least one source IP address…", untick *Restrict to IP address* on that rule. Never open 1883.
8. **Billing alert:** AWS Billing → **Budgets** → create a budget (for example $10). Lightsail bills even while an instance is stopped.

## 3. Install the software

Open **Connect using SSH**, then:

```sh
# Swap: a safety net so the Docker build can't run out of memory on 2 GB
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# Docker, its log rotation, and the GitHub CLI
curl -fsSL https://get.docker.com | sudo sh
echo '{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"3"}}' | sudo tee /etc/docker/daemon.json
sudo systemctl restart docker
sudo usermod -aG docker $USER
sudo apt-get install -y gh
exit
```

Click **Connect using SSH** again so the Docker group applies, then check `docker run --rm hello-world`.

Get the code. The repo is private and the VM has no browser, so log in with a one-time code:

```sh
gh auth login          # GitHub.com → HTTPS → Login with a web browser
```

It prints a code and says it failed to open a browser; ignore that. On your laptop, open https://github.com/login/device, enter the code and approve. Then:

```sh
gh repo clone enderpalm/iot-locker -- -b Backend --single-branch
cd ~/iot-locker/Backend
ls        # docker-compose.yml, Caddyfile, .env.example, ...
```

## 4. Configure

```sh
cd ~/iot-locker/Backend
IP=$(curl -s https://checkip.amazonaws.com | tr . -)
cp .env.example .env
sed -i "s|^COMPOSE_PROFILES=.*|COMPOSE_PROFILES=cloud,real|; \
        s|^JWT_SECRET=.*|JWT_SECRET=$(openssl rand -hex 32)|; \
        s|^DB_PASSWORD=.*|DB_PASSWORD=$(openssl rand -hex 16)|; \
        s|^DOMAIN=.*|DOMAIN=$IP.sslip.io|; \
        s|^API_URL=.*|API_URL=https://$IP.sslip.io|; \
        /^MOCK_MODE=/d; /^MOCK_SEED=/d" .env
grep -E "^(COMPOSE_PROFILES|DOMAIN|API_URL|MOCK)" .env
```

You should see `COMPOSE_PROFILES=cloud,real`, and your IP with dashes in `DOMAIN` and `API_URL`, for example `203-0-113-7.sslip.io`. That name always points at `203.0.113.7`, so you don't need a domain of your own. There should be no `MOCK` line. `COMPOSE_PROFILES` makes a plain `docker compose up -d` start the whole real stack, so no command in this guide needs `--profile`.

Fill in the rest with `nano .env` (Ctrl+O, Enter to save, Ctrl+X to leave):

| Setting | Value |
|---|---|
| `FRONTEND_URL` | The website's address, exact, with no trailing slash. CORS and the login redirect depend on it. |
| `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `DISCORD_BOT_TOKEN` | From the Discord developer portal. Add `https://<DOMAIN>/api/auth/discord/callback` to the app's redirects. |
| `SUPERADMIN_DISCORD_ID` | Your Discord user ID. **Required:** without it, nobody can sign in as an admin. |
| `DISCORD_LOG_CHANNEL_ID`, `DISCORD_ALERT_CHANNEL_ID` | The channels the bot posts to. Test them later with the Health page's "Test Discord" button. |
| `LIVENESS_HEALTH_URL` | Leave it out: it defaults to `https://iot.enderpalm.com/health`, the hosted liveness service the Health page checks. Set it empty to show the Pi's own report instead. |
| `TTL_S`, `PRESENT_G`, `STABLE_S`, `STABLE_TOL_G` | Leave them commented out at first. Tune them once the real scales and doors are tested (section 13). |

`.env` is gitignored, so never commit it or paste it anywhere. `DB_PASSWORD` is only used when the database is first created; changing it later doesn't change the existing database's password.

## 5. Broker users

This creates a random password for each broker user. The `api` and `bridge` passwords go into `.env`. The `gateway` password is printed once, for the Pi. The ESP32 talks to the Pi over I2C and has no broker user.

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

Put the gateway password in your password manager, then `clear` the terminal. If you lose it, run the block again. It replaces all three passwords, so then put the new gateway password on the Pi and run `docker compose up -d --force-recreate api bridge`.

`mosquitto/passwd` and `mosquitto/certs/` are gitignored, so `git pull` never touches them.

## 6. Start

The broker uses the certificate Caddy gets for `DOMAIN`, so Caddy starts first:

```sh
cd ~/iot-locker/Backend
D=$(sed -n 's/^DOMAIN=//p' .env)
docker compose up -d --build db api caddy
until curl -sf https://$D/api/health/mode; do echo "waiting for the certificate..."; sleep 5; done; echo
sudo sh mosquitto/sync-cert.sh          # "broker certificate updated for <DOMAIN>"
docker compose up -d                    # adds mosquitto and the bridge
```

The first build takes a few minutes. Caddy renews its certificate about every 60 days, and the broker only sees the renewal through `sync-cert.sh`, so run it daily from root's crontab:

```sh
(sudo crontab -l 2>/dev/null; echo "0 4 * * * sh $HOME/iot-locker/Backend/mosquitto/sync-cert.sh >> /var/log/vault-cert.log 2>&1") | sudo crontab -
sudo crontab -l         # shows the line
```

## 7. Check that it works

```sh
cd ~/iot-locker/Backend
D=$(sed -n 's/^DOMAIN=//p' .env)
curl https://$D/api/health/mode             # {"mock":false,"demo":false}
docker compose ps                           # db, api, caddy, mosquitto, bridge: all "running"
docker compose logs --tail 20 mosquitto     # ends with "mosquitto version 2.0.20 running"
docker compose logs --tail 20 bridge        # no tracebacks
```

Then:

1. Send the Pi person `DOMAIN` (the name, not the IP: the certificate is for the name) and the gateway password. Their steps are in the Gateway branch's `SETUP.md`.
2. Once the Pi runs, `docker compose logs --tail 5 mosquitto` shows `New client connected ... u'gateway'`.
3. Sign in on the website with your Discord account (the superadmin). The admin **Health** page should show Broker, Database, Bridge, Gateway and Sensor node as ok. Camera and liveness depend on the Pi.
4. Test a reboot. The containers come back on their own: `sudo reboot`, reconnect after a minute, then `docker compose ps`.

To test every MQTT topic by hand, see [mqtt.md](mqtt.md), sections 5 and 6.

## 8. Day-to-day

```sh
cd ~/iot-locker/Backend
docker compose ps                                   # what is running
docker compose logs -f --tail 100 api bridge        # follow the API and bridge logs (Ctrl+C to leave)
docker compose logs --tail 100 caddy                # certificate and proxy problems
docker compose logs --tail 50 mosquitto             # who connects to the broker
docker compose restart bridge                       # restart one service
docker compose up -d --force-recreate api bridge    # after editing .env
df -h / && free -h                                  # disk and memory
```

Containers have `restart: unless-stopped` and Docker starts at boot, so a reboot or crash recovers by itself. Ubuntu installs security updates automatically. Reboot now and then (`sudo reboot`) to apply kernel updates.

**On the website:**
- **Maintenance** page: unlock any door, or mark a compartment free. This clears a **Fault**, for example after a drop-off where the scale saw no parcel. Every unlock still needs the compartment's other door closed and locked. Each action is logged on the page and in the Discord log channel.
- **Alerts** page: **Acknowledge all** clears every open alert at once.

## 9. Updating

```sh
cd ~/iot-locker/Backend
git pull
docker compose up -d --build
docker image prune -f                        # frees disk used by old images
curl https://$(sed -n 's/^DOMAIN=//p' .env)/api/health/mode
```

- If an update changes `mosquitto/acl` or a topic name, restart the broker together with the bridge (`docker compose restart mosquitto bridge`), and update the Pi in the same window. Mosquitto reads the ACL only at startup, and a message it doesn't allow is dropped silently.
- `schema.sql` only runs when the database is first created. If an update changes the schema, the commit message says how to migrate. Take a dump first (section 11).

**Roll back** a bad update:

```sh
git log --oneline -5                         # find the last good commit
git checkout <commit>
docker compose up -d --build
# later, to follow the branch again:  git checkout Backend && git pull
```

## 10. Switching an existing mock-mode VM

The VM from the old guide runs mock mode with `--profile cloud`. To switch it to the real locker:

1. Lightsail firewall: add **Custom TCP 8883** (section 2, step 7).
2. Update the code and switch the settings:
   ```sh
   cd ~/iot-locker/Backend
   git pull
   sed -i '/^MOCK_MODE=/d; /^MOCK_SEED=/d' .env
   grep -q '^COMPOSE_PROFILES=' .env && sed -i 's|^COMPOSE_PROFILES=.*|COMPOSE_PROFILES=cloud,real|' .env \
     || echo 'COMPOSE_PROFILES=cloud,real' >> .env
   grep -E "^(COMPOSE_PROFILES|MQTT_PASSWORD|MQTT_BRIDGE_PASSWORD|MOCK)" .env
   ```
3. Broker passwords empty, or no `mosquitto/passwd` yet? Run section 5.
4. Start fresh, so no simulated parcel stays in a compartment that is really empty. This erases the test orders, alerts and history, and accounts too: people sign in with Discord again, and `SUPERADMIN_DISCORD_ID` makes you superadmin again. Caddy's certificate is kept.
   ```sh
   docker compose down
   docker volume rm backend_pgdata              # check the name with: docker volume ls
   ```
   To keep the data instead, skip this, and afterwards use **Maintenance → Mark as free** on every compartment that shows a parcel that isn't there.
5. Start it, with the certificate step and cron job from section 6:
   ```sh
   docker compose up -d --build db api caddy
   D=$(sed -n 's/^DOMAIN=//p' .env)
   until curl -sf https://$D/api/health/mode; do sleep 5; done; echo
   sudo sh mosquitto/sync-cert.sh
   docker compose up -d --build --force-recreate
   (sudo crontab -l 2>/dev/null | grep -v sync-cert; echo "0 4 * * * sh $HOME/iot-locker/Backend/mosquitto/sync-cert.sh >> /var/log/vault-cert.log 2>&1") | sudo crontab -
   ```
6. Check as in section 7. `curl` must now say `{"mock":false,"demo":false}`.

## 11. Backups and snapshots

The database now holds real data, so turn both of these on.

- **Automatic snapshots (whole VM):** Lightsail → instance → **Snapshots** → turn on **automatic snapshots** (daily). Take a manual snapshot before risky changes. Snapshots are billed per GB per month, so delete old manual ones.
- **Nightly database dump**, keeping 14 days:
  ```sh
  mkdir -p ~/backups
  (crontab -l 2>/dev/null; echo "30 3 * * * cd $HOME/iot-locker/Backend && docker compose exec -T db pg_dump -U vault vault | gzip > $HOME/backups/vault-\$(date +\%F).sql.gz && find $HOME/backups -name 'vault-*.sql.gz' -mtime +14 -delete") | crontab -
  crontab -l
  ```
  Copy a dump off the VM now and then from your laptop: `scp ubuntu@<static-ip>:~/backups/vault-<date>.sql.gz .`. A dump on the VM is lost with the VM.
- **Restore a dump** into an empty database:
  ```sh
  docker compose stop api bridge
  gunzip -c ~/backups/vault-<date>.sql.gz | docker compose exec -T db psql -U vault vault
  docker compose start api bridge
  ```
- **Restore a snapshot:** Snapshots → the snapshot → **Create new instance**, then attach the static IP. The containers start on their own.

## 12. Pausing, stopping and cost

**Stopping an instance doesn't stop the charge.** Lightsail bills a stopped instance at the same rate, and stopping the containers saves nothing either. Only deleting the instance stops the charge. The locker also needs the broker online to work at all.

Prices change, so check the Lightsail pricing page. As a guide, the 2 GB plan is $12/month, so $100 of credit lasts about 8 months. A static IP is free while attached and has a small hourly charge when it isn't. Snapshots cost a few cents per GB per month.

| Situation | What to do |
|---|---|
| Testing, demoing, or the locker is in use | **Leave it running.** |
| Idle for weeks or months | Snapshot, then delete the instance. Keep the static IP (unattached, a small charge), so the address and certificate domain stay the same. |
| The project is finished | Delete the instance, the snapshots and the static IP. |

**Resume** after a pause: Snapshots → **Create new instance** with the same plan, then **attach the same static IP**. The containers start by themselves, and `DOMAIN`, the certificate, `FRONTEND_URL`, the Discord redirect and the Pi's `MQTT_HOST` all keep working.

**Lost the static IP?** You get a new IP and so a new `*.sslip.io` name. Rerun the `IP=` line and the `DOMAIN`/`API_URL` parts of the `sed` in section 4, then `docker compose up -d --force-recreate`, and `sudo sh mosquitto/sync-cert.sh` once Caddy has the new certificate. Add the new redirect in the Discord developer portal, and give the Pi the new `MQTT_HOST`.

## 13. When something goes wrong

| Symptom | Check |
|---|---|
| Browser says the site isn't secure, or `curl` can't connect | `docker compose logs caddy`. Usually ports 80 or 443 aren't open in the Lightsail firewall. |
| Let's Encrypt refuses the certificate (rate limit) | `sslip.io` is shared by many people. Use a free domain (GitHub Student pack, DuckDNS) in `DOMAIN` and `API_URL`. |
| 502 Bad Gateway | The API isn't up: `docker compose logs --tail 100 api`. |
| Website requests fail (CORS) | `FRONTEND_URL` must exactly match the website's address, then `docker compose up -d --force-recreate api`. |
| `curl .../api/health/mode` says `"mock":true` | A `MOCK_MODE` line is still in `.env`: `sed -i '/^MOCK_/d' .env && docker compose up -d --force-recreate api`. |
| Broker keeps restarting, log says it can't load the certificate | `sudo sh mosquitto/sync-cert.sh`. The files in `mosquitto/certs/` must belong to user 1883. |
| Website says "The locker is offline right now" | The API can't reach the broker: `MQTT_PASSWORD` doesn't match the `api` user, or the broker is down. `docker compose logs --tail 20 api` shows `mqtt down (...)`. |
| Health page: gateway or sensor node down | The Pi isn't connected: [mqtt.md](mqtt.md) section 8. The bridge must be running: `docker compose logs --tail 50 bridge`. |
| Courier page always says the locker is full | The bridge has no telemetry from the node yet, or no compartment is free. A **Fault** compartment stays out of use until you clear it on **Maintenance**. |
| Courier closed the door without a parcel | Nothing to do: once the scale settles on empty (about 10 s), the compartment is free again and the courier page says "No parcel inside". The code still works. |
| A drop-off ends in Fault ("no weight") | The scale didn't settle within `STABLE_TOL_G` grams, or `empty_weight_g` is off. Watch the load cells on the dashboard, raise `STABLE_TOL_G` (or lower `PRESENT_G`) in `.env`, then `docker compose up -d --force-recreate bridge`. Clear the fault on **Maintenance**: unlock the door, check, and close it. If the scale then sees the parcel, it's stored and the owner gets the link; if it sees empty, the order stays open and the owner is told. Or use **Mark as free** and say whether the parcel was inside. |
| A link pickup says the door could not open | Read `docker compose logs --tail 50 bridge` and the latest alerts. `interlock` means the other door reads open or unlocked. `node_unavailable` means the Pi didn't answer within 5 s. `parcel_still_inside` means the scale still sees weight after the door closed. |
| Build killed, "out of memory" | `free -h` should show swap. Run the build again. |
| `permission denied` running docker | You didn't reconnect after the install step. |
| Disk full | `df -h`, `docker system df`, `docker image prune -af`, and old dumps in `~/backups`. |
| Everything is broken | Restore the last snapshot (section 11). |
