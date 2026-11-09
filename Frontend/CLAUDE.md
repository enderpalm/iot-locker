# Frontend (branch `Frontend`)

React 18 + Vite + TypeScript, deployed to Vercel as static files. It started from the local design prototype (`../../UI/`, not pushed). Specs: `docs/2-frontend-functional-requirements.md` and `docs/3-frontend-design-plan.md` in the project folder.

## Commands (run from this folder)
- `npm ci`, then `npm run dev` → http://localhost:5173. `/api` is proxied to the backend on `http://localhost:9000` (start it in mock mode first; see the Backend branch).
- `npm test`: Node's built-in runner on `src/status.test.ts`. No test framework.
- `npm run build`: `tsc` + `vite build`. It must stay clean.
- Deploy: `npx vercel --prod`. `VITE_API_URL` (the backend's `https://<DOMAIN>`) is baked in at build time, so a changed backend address needs a redeploy.
- `/admin/dashboard` draws the Grafana panels as inline SVG from `GET /api/admin/dashboard?range=`. Its "Open Grafana" button (`${API}/grafana/`, new tab) is the emergency backup.

## Rules
- `src/api.ts` is the only file that calls the backend: `api()` for JSON (throws `ApiError` with `status`, `code`, `message`, `extra`), `events()` for SSE, `useMe()`, `useMode()` (`mock`, `demo`). Don't call `fetch` or `EventSource` elsewhere.
- Pure logic (status mapping, time text, links) goes in `src/status.ts` with a test. That file must not use `import.meta` or React, so Node can run it.
- Backend contract:
  - Errors are `{"error": {code, message}}`: show `message`, branch on `code`.
  - SSE needs `?access_token=` (`events()` adds it).
  - Close a stream on its final event, or the browser reconnects to a finished stream.
  - The backend sends an SSE event named `error`; `events()` ignores the browser's own data-less `error`.
  - Face photos are base64 JPEG data URLs in JSON, 3–5 of them, never uploaded as files.
- Keep the prototype's look: reuse `ui.tsx` (Button, Chip, Banner, Dialog, Empty, toast) and `art.tsx` (Broc, Locker). Don't add a UI library.
- There is no sample data in the app. Admin pages read `/api/admin/*` and refresh on the `/api/events/admin` stream. Demo sign-in buttons show only when the backend reports `demo: true`.
- The two layout `<Shell>` routes in `App.tsx` have different `key`s on purpose. Without them, signing in loops back to `/login`.

## Testing in a browser
For a full walkthrough, drive local Chrome with `playwright-core` against a fresh backend seed (an invite and the lockout are single-use). Chrome's fake camera (`--use-fake-device-for-media-stream`) disappears once the first tab that used it closes, so test the camera in its own browser.

## Style
Smallest change that works; no new dependencies for what a few lines can do. Accessibility basics (labels, focus, `aria-live` for status) are not optional. Commit one purpose per commit, and keep the README's "To be done" list current.
