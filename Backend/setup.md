# Running the backend on AWS Lightsail

One small Ubuntu VM runs everything: the database, the API, and Caddy (HTTPS). Later it can also run the MQTT broker and bridge for the real locker. This guide covers setting it up, keeping it running, updating it, and what to do when it isn't needed.

Commands marked **[VM]** run in the VM's terminal (Lightsail → your instance → **Connect using SSH**). Run them from `~/iot-locker/Backend` unless it says otherwise.

## Contents
1. [Before you start](#1-before-you-start)
2. [Create the VM](#2-create-the-vm)
3. [Install the software](#3-install-the-software)
4. [Configure and start](#4-configure-and-start)
5. [Check that it works](#5-check-that-it-works)
6. [Day-to-day](#6-day-to-day)
7. [Updating](#7-updating)
8. [Backups and snapshots](#8-backups-and-snapshots)
9. [Pausing, stopping and cost](#9-pausing-stopping-and-cost)
10. [When something goes wrong](#10-when-something-goes-wrong)
11. [Moving from mock mode to the real locker](#11-moving-from-mock-mode-to-the-real-locker)

## 1. Before you start

- An AWS account with Lightsail available, and about $12 a month of credit for the 2 GB plan.
- A GitHub account that can read the private repo `enderpalm/iot-locker`.
- **Mock mode with `MOCK_SEED=1`:** anyone who finds the address can sign in as any demo user, including the superadmin. That is fine for fake data. Without `MOCK_SEED` (the setup this guide ends with) people sign in with Discord, but the locker is still simulated: don't rely on it for real parcels.

## 2. Create the VM

1. Lightsail console → **Create instance**.
2. **Region:** the closest to you. **Platform:** Linux/Unix. **Blueprint:** *OS only* → **Ubuntu 24.04 LTS**.
3. **Network type:** **dual-stack**. Do not pick IPv6-only: GitHub can't be reached over IPv6.
4. **Plan type:** General purpose → **2 GB RAM** (about $12/month). 4 GB is not needed for this stack.
5. Name it `vault` and create it.
6. **Static IP:** Lightsail → **Networking → Create static IP**, attach it to `vault`, name it `vault-ip`. Write down the IP. Without it, the address changes on every stop and start.
7. **Firewall:** instance → **Networking** → **IPv4 Firewall**. Keep SSH (22) and HTTP (80). Add **HTTPS (443)**. HTTP and HTTPS must stay open to any address; if you get "At least one source IP address…", untick *Restrict to IP address* on that rule. For the real locker, also add **Custom TCP 8883** (MQTT over TLS).
8. **Billing alert:** AWS Billing → **Budgets** → create a budget (for example $10). Lightsail bills even while an instance is stopped.

## 3. Install the software

Open **Connect using SSH**, then:

```sh
# Swap: a safety net so the Docker build can't run out of memory on 2 GB
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# Docker and the GitHub CLI
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
sudo apt-get install -y gh
exit
```

Click **Connect using SSH** again (so the Docker group applies), then check `docker run --rm hello-world`.

Get the code. The repo is private, and the VM has no browser, so log in with a one-time code:

```sh
gh auth login          # GitHub.com → HTTPS → Login with a web browser
```

It prints a code and says it failed to open a browser; ignore that. On your laptop open https://github.com/login/device, enter the code, and approve. Then:

```sh
gh repo clone enderpalm/iot-locker -- -b Backend --single-branch
cd iot-locker/Backend
ls        # should list docker-compose.yml, Caddyfile and .env.example
```

## 4. Configure and start

```sh
IP=$(curl -s https://checkip.amazonaws.com | tr . -)
cp .env.example .env
sed -i "s|^JWT_SECRET=.*|JWT_SECRET=$(openssl rand -hex 32)|; \
        s|^DB_PASSWORD=.*|DB_PASSWORD=$(openssl rand -hex 16)|; \
        s|^DOMAIN=.*|DOMAIN=$IP.sslip.io|; \
        s|^API_URL=.*|API_URL=https://$IP.sslip.io|" .env
sed -i '/^MOCK_SEED=/d' .env      # no demo users: people sign in with Discord (see below)
grep -E "MOCK_MODE|MOCK_SEED|DOMAIN|API_URL|FRONTEND_URL" .env
```

`DOMAIN` and `API_URL` should show your IP with dashes, for example `203-0-113-7.sslip.io` (that name always points at `203.0.113.7`, so you need no domain of your own). `MOCK_MODE=1` is already set. The command above also removes `MOCK_SEED=1` (from the example), so no demo users or no-Discord login are created and real people sign in with Discord. That means you must set `SUPERADMIN_DISCORD_ID` (below), or nobody can sign in as an admin. Already started with demo data? Remove `MOCK_SEED` from `.env`, then reset the database as in section 6.

Other settings in `.env`:

| Setting | When |
|---|---|
| `FRONTEND_URL` | Once the website has an address. Exact, no trailing slash. CORS and the Discord redirect depend on it. |
| `DISCORD_*`, `SUPERADMIN_DISCORD_ID` | For real Discord sign-in. Add `https://<DOMAIN>/api/auth/discord/callback` to the Discord app's redirects. |
| `DISCORD_LOG_CHANNEL_ID`, `DISCORD_ALERT_CHANNEL_ID` | For the bot's channel posts. Test them with the Health page's "Test Discord" button. |

`.env` is gitignored. Never commit it or paste it anywhere. `DB_PASSWORD` is only used when the database is first created; changing it later does not change the existing database's password.

Start everything:

```sh
docker compose --profile cloud up -d --build
docker compose ps
```

The first run takes a few minutes. `db`, `api` and `caddy` should be `running`.

## 5. Check that it works

```sh
curl https://$IP.sslip.io/api/health/mode      # {"mock":true}
```

If `$IP` is empty (new terminal), run the first line of section 4 again. The first request can take up to a minute while Caddy gets its certificate. Then test a reboot, since the containers should come back on their own:

```sh
sudo reboot            # reconnect after a minute
docker compose ps
```

## 6. Day-to-day

```sh
docker compose --profile cloud ps                       # what is running
docker compose logs -f --tail 100 api                   # follow the API log (Ctrl+C to leave)
docker compose logs --tail 100 caddy                    # certificate and proxy problems
docker compose --profile cloud restart api              # restart one service
docker compose --profile cloud up -d --force-recreate api   # after editing .env
df -h /                                                 # disk space
free -h                                                 # memory
```

Containers have `restart: unless-stopped` and Docker starts at boot, so a reboot or crash recovers by itself. Ubuntu installs security updates automatically; reboot now and then (`sudo reboot`) to apply kernel updates.

Optional, to stop Docker logs growing without limit:

```sh
echo '{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"3"}}' | sudo tee /etc/docker/daemon.json
sudo systemctl restart docker
cd ~/iot-locker/Backend && docker compose --profile cloud up -d
```

### Reset the demo data

Mock mode seeds fresh demo data into an empty database, so deleting only the database volume resets it and keeps Caddy's certificate (Let's Encrypt limits how often it will re-issue):

```sh
docker compose --profile cloud down
docker volume ls | grep pgdata               # usually backend_pgdata
docker volume rm backend_pgdata
docker compose --profile cloud up -d
```

`docker compose down -v` also works, but deletes the certificate too.

## 7. Updating

```sh
cd ~/iot-locker/Backend
git pull
docker compose --profile cloud up -d --build
docker image prune -f                        # frees disk used by old images
curl https://$IP.sslip.io/api/health/mode
```

Database changes: `schema.sql` only runs when the database is first created. If an update changes the schema, the README or commit message will say how to migrate; on a mock-mode demo the simplest answer is the reset above.

**Roll back** a bad update:

```sh
git log --oneline -5                         # find the last good commit
git checkout <commit>
docker compose --profile cloud up -d --build
# later, to go back to following the branch:  git checkout Backend && git pull
```

## 8. Backups and snapshots

- **Snapshot (whole VM):** Lightsail → instance → **Snapshots → Create snapshot**. Do this before risky changes. You can also turn on **automatic snapshots** there (daily, a few kept). Snapshots are billed per GB per month, so delete old ones.
- **Database dump** (matters once real data exists; in mock mode the data is fake):
  ```sh
  docker compose exec -T db pg_dump -U vault vault > ~/backup-$(date +%F).sql
  ```
  Restore into an empty database with `docker compose exec -T db psql -U vault vault < backup.sql`. Copy dumps off the VM (`scp`), because they are lost if the VM is.
- **Restore a snapshot:** Snapshots → the snapshot → **Create new instance**, attach the static IP, and the containers start on their own.

## 9. Pausing, stopping and cost

**Stopping an instance does not stop the charge.** Lightsail bills a stopped instance at the same rate. Stopping the containers saves nothing either. Only deleting the instance does.

Prices change, so check the Lightsail pricing page. As a guide: the 2 GB plan is $12/month, so $100 of credit lasts about 8 months running all the time. A static IP is free while attached to an instance and has a small hourly charge when it isn't. Snapshots cost a few cents per GB per month.

| Situation | What to do | Saves |
|---|---|---|
| Developing, testing, demoing, or the Pi and ESP32 need the broker | **Leave it running.** | – |
| Idle for a few days | Leave it running. The savings are too small to be worth the risk. | – |
| Idle for weeks or months | Snapshot, then delete the instance. Keep the static IP (unattached, a small charge) so the address and certificate domain stay the same. | Most of the $12 |
| The project is finished | Delete the instance, the snapshots and the static IP. | Everything |

**Recommendation: keep it running all the time until the project is stable and demoed.** The monthly cost is predictable and fits inside your credit, and the real locker needs the broker online to work. Pausing only becomes worthwhile for long idle stretches, and pausing means a snapshot and a delete. Putting the instance back takes a few minutes.

**Pause (snapshot and delete):**
1. Instance → **Snapshots → Create snapshot**, and wait until it's available.
2. Detach the static IP only if you want to delete it; otherwise leave it as it is.
3. Delete the instance.

**Resume:** Snapshots → **Create new instance**, same plan, then **attach the same static IP** to it. The containers start by themselves, and because the IP is the same, `DOMAIN`, the certificate, `FRONTEND_URL` and the Discord redirect all keep working.

**If you lost the static IP,** you get a new IP and therefore a new `*.sslip.io` name. Then update `DOMAIN` and `API_URL` in `.env` (rerun the `sed` lines in section 4 with the new IP), run `up -d --force-recreate`, add the new redirect in the Discord developer portal, change `FRONTEND_URL` and the website's API address if needed, and expect a new certificate to be issued.

## 10. When something goes wrong

| Symptom | Check |
|---|---|
| Browser says the site isn't secure, or `curl` can't connect | `docker compose logs caddy`. Usually ports 80 or 443 aren't open in the Lightsail firewall. |
| Let's Encrypt refuses the certificate (rate limit) | `sslip.io` is shared by many people. Use a free domain from the GitHub Student pack (or DuckDNS), and put it in `DOMAIN` and `API_URL`. |
| 502 Bad Gateway | The API isn't up: `docker compose logs --tail 100 api`. |
| Sign-in or other requests from the website fail (CORS) | `FRONTEND_URL` in `.env` must exactly match the website's address, then `up -d --force-recreate api`. |
| Build killed, "out of memory" | `free -h` should show swap. Run the build again. |
| `permission denied` running docker | You didn't reconnect after the install step. |
| Can't SSH | Check the instance is running and port 22 is open. The browser **Connect using SSH** button always works from the console. |
| Disk full | `df -h`, `docker system df`, `docker image prune -af`, and the log rotation in section 6. |
| Everything is broken | Restore the last snapshot (section 8). |

## 11. Moving from mock mode to the real locker

1. Delete `MOCK_MODE` from `.env`. Fill in the Discord values and `SUPERADMIN_DISCORD_ID`. Set strong `MQTT_PASSWORD` and `MQTT_BRIDGE_PASSWORD`.
2. Broker certificate: put `fullchain.pem` and `privkey.pem` for `DOMAIN` into `mosquitto/certs/` (gitignored). Let's Encrypt certificates last 90 days, so plan a renewal and restart `mosquitto` after each one.
3. Broker passwords for `api`, `bridge`, `node` and `gateway`: see "Real locker" in the README for the `mosquitto_passwd` command.
4. Open port **8883** in the Lightsail firewall.
5. `docker compose --profile cloud --profile real up -d --build`.
6. Point the ESP32 node and the Pi gateway at `<DOMAIN>:8883`, each with its own broker user.
7. The database then holds real data: turn on automatic snapshots and start taking dumps (section 8).

The remaining open items are in the README's "To be done" list.
