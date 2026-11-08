/// <reference types="vite/client" />
// The only place that talks to the backend. Empty VITE_API_URL = same origin (the Vite dev proxy forwards /api).
import { useEffect, useState } from 'react'

export const API = (import.meta.env.VITE_API_URL ?? '').replace(/\/+$/, '')   // a trailing slash would make `//api/...`
const KEY = 'vault-token'

export function getToken(): string | null {
  try { return localStorage.getItem(KEY) } catch { return null }
}
export function setToken(t: string | null) {
  try { if (t) localStorage.setItem(KEY, t); else localStorage.removeItem(KEY) } catch { /* private mode: signed in for this tab only */ }
  meCache = undefined
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public extra: Record<string, any> = {}) { super(message) }
}

/** JSON in, JSON out. Errors come back as {"error": {code, message, ...extra}}. `token` overrides the stored one. */
export async function api<T = any>(path: string, opts: { method?: string; body?: unknown; token?: string } = {}): Promise<T> {
  const token = opts.token ?? getToken()
  const headers: Record<string, string> = {}
  if (opts.body !== undefined) headers['Content-Type'] = 'application/json'
  if (token) headers.Authorization = `Bearer ${token}`
  let r: Response
  try {
    r = await fetch(`${API}/api${path}`, {
      method: opts.method ?? (opts.body === undefined ? 'GET' : 'POST'), headers,
      body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
    })
  } catch {
    throw new ApiError(0, 'network', 'Cannot reach the vault right now. Check your connection.')
  }
  if (r.status === 204) return undefined as T
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    const { code = 'http_error', message = 'Something went wrong. Try again.', ...extra } = data.error ?? {}
    if (r.status === 401 && !opts.token) setToken(null)
    throw new ApiError(r.status, code, message, extra)
  }
  return data
}

/** Live updates. EventSource can't send headers, so the token rides in the query string.
 * Returns close(). Call it on a final event too, or the browser reconnects to a finished stream. */
export function events(path: string, on: Record<string, (data: any) => void>, onReconnect?: () => void) {
  const t = getToken()
  const es = new EventSource(`${API}/api${path}${t ? `${path.includes('?') ? '&' : '?'}access_token=${encodeURIComponent(t)}` : ''}`)
  let opened = false
  es.onopen = () => { if (opened) onReconnect?.(); opened = true }   // missed events aren't resent: re-fetch
  for (const [ev, fn] of Object.entries(on)) es.addEventListener(ev, e => {
    const data = (e as MessageEvent).data
    if (data !== undefined) fn(JSON.parse(data))   // the browser's own 'error' (connection hiccup) has no data
  })
  return () => es.close()
}

export type Me = {
  id: number; display_name: string; avatar_url: string | null; first_name: string; last_name: string
  role: 'recipient' | 'admin' | 'superadmin'; banned: boolean; banned_until: string | null; ban_reason: string | null
  face_enrolled: boolean; discord_notifications: boolean; consent_at: string | null
}

let meCache: Promise<Me> | undefined
export function loadMe(force = false): Promise<Me> {
  if (!getToken()) return Promise.reject(new ApiError(401, 'unauthorized', 'Please sign in.'))
  if (!meCache || force) meCache = api<Me>('/me').catch(e => { meCache = undefined; throw e })
  return meCache
}
export function useMe() {
  const [me, setMe] = useState<Me | null>(null)
  const [err, setErr] = useState<ApiError | null>(null)
  useEffect(() => { loadMe().then(setMe, setErr) }, [])
  return { me, err, reload: () => loadMe(true).then(setMe) }
}

/** mock = the locker is simulated; demo = also demo users and the no-Discord dev login (backend MOCK_SEED=1). */
type Mode = { mock: boolean; demo: boolean }
let modeCache: Promise<Mode> | undefined
export function useMode(): Mode {
  const [mode, setMode] = useState<Mode>({ mock: false, demo: false })
  useEffect(() => {
    modeCache ??= api<Mode>('/health/mode').catch(() => ({ mock: false, demo: false }))
    modeCache.then(setMode)
  }, [])
  return mode
}
export const useMock = () => useMode().mock

/** `#key=value` pairs the backend's login redirects put in the URL. Clear them once read, so tokens don't linger. */
export const readHash = (): Record<string, string> => Object.fromEntries(new URLSearchParams(location.hash.slice(1)))
export function clearHash() {
  if (location.hash) history.replaceState(history.state, '', location.pathname + location.search)
}
