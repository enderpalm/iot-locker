# Anti-Fanum Tax Vault: frontend

The website for the parcel locker: React + Vite + TypeScript, hosted on Vercel as static files at **https://anti-fanum-tax-vault.vercel.app**. It started from the local design prototype (`../UI/`, not pushed) and talks to the backend in the `Backend` branch. The specs are in the project's `docs/` folder: `2-frontend-functional-requirements.md` and `3-frontend-design-plan.md`.

## Run it locally

You need Node 22 and the backend running in mock mode on port 9000 (see the `Backend` branch README).

```sh
npm ci
npm run dev        # http://localhost:5173, /api is forwarded to http://localhost:9000
```

In mock mode a ribbon shows at the top. If the backend has `MOCK_SEED=1`, the sign-in page also has demo buttons (Alice, Bob who is banned, Carol with an overdue parcel, Admin, Superadmin), so you don't need Discord. Without it, accounts are real (Discord sign-in).

Things to try:
- **Create an order:** sign in as Alice and create an order to get a 3-digit code.
- **Drop it off:** open `/drop` in another browser or a private window (the courier has no account) and type the code. The steps update live as the fake locker answers.
- **Pick it up:** Alice's notifications now have the pickup link. Open it and press "Open compartment".
- **Sign up with an invite:** open `/invite/mock-invite-token`. The face step uses your real camera.
- **Make the locker misbehave:** `POST http://localhost:9000/api/mock/scenario` with e.g. `{"name": "locker_full"}`, then do another drop.

## Checks

```sh
npm test           # status, time and link helpers (Node's built-in test runner)
npm run build      # type-check and production build
```

## Where things are

```
src/api.ts            the only file that talks to the backend: fetch, errors, live updates, sign-in token
src/status.ts         pure helpers: backend order -> chip and time text, notification links (tested)
src/camera.tsx        live front-camera capture for face photos (kept in memory only)
src/pages/            public (landing, sign-in, states), courier, recipient, admin
src/ui.tsx, art.tsx   buttons, chips, banners, dialogs; the mascot and locker drawings
```

## Deploy (Vercel)

The live site is https://anti-fanum-tax-vault.vercel.app. It calls the backend on the Lightsail VM, whose address is the `VITE_API_URL` set in Vercel.

Deploy the backend first (Backend branch README, "Deploying to the cloud"), so you know its HTTPS address.

**Option A, Vercel CLI (works without admin rights on the GitHub repo).** From this folder:
```sh
npx vercel login
npx vercel link                                 # create the project; accept the Vite defaults
npx vercel env add VITE_API_URL production      # paste https://<backend DOMAIN>
npx vercel --prod                               # prints the https://<project>.vercel.app address
```
Redeploy with `npx vercel --prod` after each change. `VITE_API_URL` is baked in at build time, so redeploy after changing it too.

**Option B, Git integration (deploys on every push).** It needs the Vercel GitHub app on the repo owner's account, so the owner has to approve it. In Vercel: import `enderpalm/iot-locker`, root directory `Frontend`, production branch `Frontend` (Settings → Git), env `VITE_API_URL`.

Then, on the backend, set `FRONTEND_URL` to the exact Vercel address (`https://anti-fanum-tax-vault.vercel.app`, no trailing slash) and run `docker compose --profile cloud up -d --force-recreate api`. CORS and the Discord sign-in redirect depend on it. Only that one address is allowed, so Vercel preview URLs can't call the API.

Checking a deploy: open the site and sign in with Discord. If sign-in fails or pages show "can't reach the server", the browser console names the cause. A CORS error means `FRONTEND_URL` doesn't match exactly; a request going to `localhost` or the Vercel address itself means `VITE_API_URL` wasn't set before the build (set it, then `npx vercel --prod` again).

`vercel.json` sends every path to `index.html`, so links like `/pickup/<token>` work when opened directly.

## To be done

- [x] React + Vite app, API address from `VITE_API_URL`, mock-mode ribbon.
- [x] Sign-in (Discord redirect `#token=` / `#pending=` / `#error=`, demo buttons in mock mode), the error format, live updates with `?access_token=` and a re-fetch on reconnect.
- [x] Recipient pages: orders (live), new order (ban banner), notifications, settings (name, Discord messages, face, delete account).
- [x] Courier drop with `session_key` and lockout, live drop progress, pickup link, invite with consent and camera.
- [x] **Admin pages** use the real admin endpoints (overview, users, overdue and take-out, alerts, invites, health) and update live. On the simulated locker the superadmin also gets test tools on Health: pick a fake-locker scenario, or wipe all test data except the users.
- [x] **Deployed to Vercel** at https://anti-fanum-tax-vault.vercel.app with the CLI. Redeploy with `npx vercel --prod` after changes.
- [x] Admin dashboard page (`/admin/dashboard`): live sensors and history in the site's style, replacing the Grafana link. Chart text gets small on phones (the full-width charts are drawn 1000 units wide).
- [x] Dashboard has a Face recognition section (attempts, fps, latency, match score, and an outcome pie: successful / no match / liveness fail with average scores), and admin has a Database tab (`/admin/database`) with the TimescaleDB tables and their newest rows.
- [x] Admin Health explains the Discord bot (online status, the permissions it needs, the status channels) next to the "Test Discord" button.
- [ ] **Check the real Discord sign-in end to end** once the backend runs with real Discord credentials. It has only been tested through mock mode.
- [ ] Try the camera on real phones (iOS Safari and Android Chrome). It was tested with Chrome's fake camera.
