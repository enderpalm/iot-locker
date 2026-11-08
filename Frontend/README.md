# Anti-Fanum Tax Vault: frontend

The website for the parcel locker: React + Vite + TypeScript, hosted on Vercel as static files. It started from the local design prototype (`../UI/`, not pushed) and talks to the backend in the `Backend` branch. The specs are in the project's `docs/` folder: `2-frontend-functional-requirements.md` and `3-frontend-design-plan.md`.

## Run it locally

You need Node 22 and the backend running in mock mode on port 9000 (see the `Backend` branch README).

```sh
npm ci
npm run dev        # http://localhost:5173, /api is forwarded to http://localhost:9000
```

In mock mode a ribbon shows at the top, and the sign-in page has demo buttons (Alice, Bob who is banned, Carol with an overdue parcel, Admin, Superadmin), so you don't need Discord.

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
src/mock.ts           sample data for the admin pages only (see To be done)
```

## Deploy (Vercel)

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

Then, on the backend, set `FRONTEND_URL` to the exact Vercel address (no trailing slash) and run `docker compose --profile cloud up -d` again. CORS and the Discord sign-in redirect depend on it. Only that one address is allowed, so Vercel preview URLs can't call the API.

`vercel.json` sends every path to `index.html`, so links like `/pickup/<token>` work when opened directly.

## To be done

- [x] React + Vite app, API address from `VITE_API_URL`, mock-mode ribbon.
- [x] Sign-in (Discord redirect `#token=` / `#pending=` / `#error=`, demo buttons in mock mode), the error format, live updates with `?access_token=` and a re-fetch on reconnect.
- [x] Recipient pages: orders (live), new order (ban banner), notifications, settings (name, Discord messages, face, delete account).
- [x] Courier drop with `session_key` and lockout, live drop progress, pickup link, invite with consent and camera.
- [ ] **Admin pages:** they still show sample data with a "Preview" banner. The backend's admin endpoints exist now; connect the pages to them. The "Test Discord" button on Health is already live.
- [ ] **Deploy to Vercel** and set `FRONTEND_URL` on the backend.
- [ ] **Check the real Discord sign-in end to end** once the backend runs with real Discord credentials. It has only been tested through mock mode.
- [ ] Try the camera on real phones (iOS Safari and Android Chrome). It was tested with Chrome's fake camera.
