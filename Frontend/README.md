# Frontend

The website goes here (React + Vite, hosted on Vercel). `../UI/` is the local design reference and is not pushed. The specs are in the project's `docs/` folder: `2-frontend-functional-requirements.md` and `3-frontend-design-plan.md`.

Build it against the backend in mock mode (see the `Backend` branch README). It runs at `http://localhost:9000` and needs no hardware.

## To be done

**Set up**
- [ ] Create the React + Vite (TypeScript) app in this folder.
- [ ] Read the API address from `VITE_API_URL` (`http://localhost:9000` locally).
- [ ] Show a "Mock mode" ribbon when `GET /api/health/mode` returns `{"mock": true}`.

**Things the backend expects**
- [ ] **Sign-in:** after Discord login the backend redirects to `/login#token=<jwt>`, `/invite/<invite>#pending=<token>` for a new invited user, or `/login#error=not_invited` / `#error=discord_failed`. Read the part after `#` and send the JWT as `Authorization: Bearer <jwt>`. In mock mode, use `POST /api/mock/login` instead.
- [ ] **Errors** always look like `{"error": {"code", "message", ...}}`. Show `message`; branch on `code`.
- [ ] **Live updates:** `EventSource` can't send headers, so add `?access_token=<jwt>` to `/api/events`. Re-fetch the page's data after a reconnect, because missed events aren't resent.
- [ ] **Face photos:** send 3 to 5 photos as base64 data URLs in JSON (`{"photos": [...]}`), not as a file upload. It can take a few seconds while the Pi processes them. Handle `422 no_face_found` (retake) and `502 gateway_unavailable` (try later). The invite page may also send no photos ("I'll do this later").
- [ ] **Courier page:** create a random `session_key` once and keep it in `sessionStorage`. Send it with every `POST /api/drop/lookup`; it's what the 3-wrong-codes lockout counts.

**Pages**
- [ ] Recipient and courier pages first. Their API is ready in mock mode: sign-in, invite, orders, courier drop, pickup link, notifications, settings and face.
- [ ] Admin pages. The backend admin endpoints aren't built yet.

**Deploy**
- [ ] Deploy to Vercel, then set `FRONTEND_URL` in the backend's `.env` to the Vercel address. CORS and the login redirect depend on it.
