// Pure helpers that turn backend data into what the UI shows. No React, no import.meta, so `npm test` runs them in Node.
import type { Status } from './ui'

export type Order = {
  id: number; delivery_app: string; note: string | null; code: string | null; status: string; compartment: number | null
  created_at: string; code_expires_at: string; stored_at: string | null; late_at: string | null; overdue_at: string | null
  collected_at: string | null; cancelled_at: string | null; collected_method: string | null
}

/** Backend status + late/overdue marks -> the UI's chip. */
export function uiStatus(o: Order): Status {
  if (o.status === 'created') return 'waiting'
  if (o.status === 'stored') return o.overdue_at ? 'overdue' : o.late_at ? 'late' : 'stored'
  if (o.status === 'removed_by_admin') return 'collected'
  return o.status as Status   // collected, cancelled, expired
}
export const statusLabel = (o: Order) => o.status === 'removed_by_admin' ? 'Taken out by admin' : undefined

const pad = (n: number) => String(n).padStart(2, '0')
const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString()

/** "at 12:18", "yesterday at 12:18" or "on 3 Nov at 12:18", in local time. */
export function when(t: string, now = new Date()): string {
  const d = new Date(t), hm = `at ${pad(d.getHours())}:${pad(d.getMinutes())}`
  if (sameDay(d, now)) return hm
  if (sameDay(d, new Date(now.getTime() - 864e5))) return `yesterday ${hm}`
  return `on ${d.getDate()} ${d.toLocaleString('en', { month: 'short' })} ${hm}`
}

/** For "until …": "17:13", "yesterday at 17:13", "10 Nov at 17:13". */
export const untilLabel = (t: string, now = new Date()) => when(t, now).replace(/^(on |at )/, '')

/** "12 min ago" for the last hour, "3 h ago" for the last day, otherwise like when(). */
export function ago(t: string, now = new Date()): string {
  const min = Math.floor((now.getTime() - Date.parse(t)) / 6e4)
  if (min < 1) return 'just now'
  if (min < 60) return `${min} min ago`
  if (min < 24 * 60) return `${Math.floor(min / 60)} h ago`
  return when(t, now)
}

export function timeLabel(o: Order, now = new Date()): string {
  if (o.status === 'collected' || o.status === 'removed_by_admin') return `Collected ${when(o.collected_at!, now)}`
  if (o.status === 'cancelled') return `Cancelled ${when(o.cancelled_at!, now)}`
  if (o.status === 'expired') return `Code expired ${when(o.code_expires_at, now)}`
  if (o.status === 'stored') return `Arrived ${when(o.stored_at!, now)}`
  return `Created ${when(o.created_at, now)}`
}

export const hoursSince = (t: string, now = Date.now()) => Math.floor((now - Date.parse(t)) / 36e5)

// ---- admin pages: backend values -> what the page shows ----
export type Person = { id: number; first_name: string | null; last_name: string | null; display_name: string | null }
export const personName = (u: Person) => [u.first_name, u.last_name].filter(Boolean).join(' ') || u.display_name || `User #${u.id}`

/** /admin/health `status` (ok | degraded | down) -> chip. */
export const healthChip = (s: string): Status => s === 'ok' ? 'online' : s === 'degraded' ? 'degraded' : 'offline'

const COMPARTMENT: Record<string, { chip: Status; label: string; door: 'closed' | 'out' | 'in' | 'fault'; parcel: boolean }> = {
  free: { chip: 'online', label: 'Free', door: 'closed', parcel: false },
  unlocked_outside: { chip: 'waiting', label: 'Waiting for a drop', door: 'out', parcel: false },
  stored: { chip: 'stored', label: 'Stored', door: 'closed', parcel: true },
  open_inside: { chip: 'overdue', label: 'Inside door open', door: 'in', parcel: true },
  fault: { chip: 'offline', label: 'Fault', door: 'fault', parcel: true },
}
export const compartmentView = (state: string) => COMPARTMENT[state] ?? COMPARTMENT.fault

const ALERTS: Record<string, string> = {
  forced_door: 'Door forced open', door_left_open: 'Door left open', interlock_fault: 'Door interlock fault', tamper: 'Tamper detected',
  face_failures: 'Repeated face failures', bad_codes: 'Repeated wrong codes', no_weight: 'Door closed with no parcel weight',
  liveness_unavailable: 'Liveness service unavailable', after_hours_motion: 'Motion after hours',
}
export const alertLabel = (type: string) => ALERTS[type] ?? type

/** Invite state from the backend -> chip (an open invite is "pending"). */
export const inviteChip = (state: string): Status => state === 'open' ? 'pending' : state as Status

// A load cell drifts a few grams below its tare: show that as 0, never "-0.00 kg".
export const kg = (grams: number | null) => grams == null ? 'no reading' : `${(Math.max(0, grams) / 1000).toFixed(2)} kg`

/** Whole hours left until `t`, for "20 h left". */
export const hoursLeft = (t: string, now = Date.now()) => Math.max(0, Math.floor((Date.parse(t) - now) / 36e5))

// ---- dashboard charts ----
/** Round an axis top up to 1, 2 or 5 × 10^n, so gridlines land on readable numbers. */
/** Simulated face pipeline readings, one per time bucket. Seeded by the bucket time, so a poll redraws the same line.
 *  FPS stays under the Pi's ~5 cap (one analysis per 0.2 s tick). */
export function mockPipeline(from: number, to: number, bucketMs: number): { t: number; fps: number; ms: number }[] {
  const out: { t: number; fps: number; ms: number }[] = []
  for (let t = Math.ceil(from / bucketMs) * bucketMs; t <= to; t += bucketMs) {
    const r = (k: number) => { const s = Math.sin((t / bucketMs) * 12.9898 + k * 78.233) * 43758.5453; return s - Math.floor(s) }
    out.push({ t, fps: Math.round((3.4 + 1.4 * r(1)) * 10) / 10, ms: Math.round(480 + 380 * r(2)) })
  }
  return out
}

/** The p-th percentile (0..1) by nearest rank, or null for no values. */
export function percentile(xs: number[], p: number): number | null {
  if (!xs.length) return null
  const s = [...xs].sort((a, b) => a - b)
  return s[Math.max(0, Math.ceil(p * s.length) - 1)]
}

export function niceMax(v: number): number {
  if (!(v > 0)) return 1
  const p = 10 ** Math.floor(Math.log10(v))
  return ([1, 2, 5, 10].find(m => m * p >= v) ?? 10) * p
}

/** Axis tick: "14:30" for ranges up to a day, "3 Nov" beyond. */
export const tickLabel = (t: number, spanMs: number) => {
  const d = new Date(t)
  return spanMs < 2 * 864e5 ?`${pad(d.getHours())}:${pad(d.getMinutes())}` : `${d.getDate()} ${d.toLocaleString('en', { month: 'short' })}`
}

/** The history axis: `n` locker days from `day0` (a local midnight), today last. x is in slots (day i spans
 * i..i+1), so a bar or a dot sits over its own day's label. Labels thin out to fit a `w`-wide chart, keeping Today. */
export function daySlots(day0: number, n: number, w: number) {
  const start = (i: number) => { const d = new Date(day0); d.setDate(d.getDate() + i); return d.getTime() }   // DST-safe
  const every = Math.ceil(n / (w >= 1000 ? 15 : 8))
  const ticks: [number, string][] = Array.from({ length: n }, (_, i) => i).filter(i => (n - 1 - i) % every === 0)
    .map(i => [i + .5, i === n - 1 ? 'Today' : `${new Date(start(i)).getDate()} ${new Date(start(i)).toLocaleString('en', { month: 'short' })}`])
  return { start, ticks, at: (t: number) => (t - day0) / 864e5 }   // `at`: a moment -> its position in slots
}

/** 250 -> "4 h 10 m", 45 -> "45 m", 3000 -> "2 d 2 h". */
export function duration(min: number): string {
  const m = Math.round(min)
  if (m < 60) return `${m} m`
  if (m < 24 * 60) return `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} m` : ''}`
  const h = Math.floor(m / 60)
  return `${Math.floor(h / 24)} d${h % 24 ? ` ${h % 24} h` : ''}`
}

export function median(xs: number[]): number | null {
  if (!xs.length) return null
  const s = [...xs].sort((a, b) => a - b), i = s.length >> 1
  return s.length % 2 ? s[i] : (s[i - 1] + s[i]) / 2
}

/** One door's bucketed states -> merged runs across [from, to]. A bucket shows its worst `state`; the gap
 *  after it keeps its `last` state until the next reading. null = no reading yet. */
export function doorRuns(rows: { t: string; state: number; last: number }[], bucketMs: number, from: number, to: number) {
  const runs: { state: number | null; from: number; to: number }[] = []
  const add = (state: number | null, a: number, b: number) => {
    a = Math.max(a, from); b = Math.min(b, to)
    if (b <= a) return
    const last = runs[runs.length - 1]
    if (last && last.state === state && last.to >= a) last.to = b
    else runs.push({ state, from: a, to: b })
  }
  let at = from, held: number | null = null
  for (const r of rows) {
    const t = Date.parse(r.t)
    if (t > at) add(held, at, t)
    add(r.state, t, t + bucketMs)
    at = Math.max(at, t + bucketMs); held = r.last
  }
  add(held, at, to)
  return runs
}

/** Notification links are absolute (FRONTEND_URL/pickup/...). Keep only the path so they open in-app. */
export function appPath(link: string | null): string | null {
  if (!link) return null
  try { const u = new URL(link, 'http://local'); return u.pathname + u.search } catch { return null }
}

/** Whole-number success rate in percent; 0 when there were no attempts. */
export const successRate = (ok: number, total: number) => total ? Math.round(100 * ok / total) : 0

export type FaceRow = { match: boolean; liveness_result: string; score: number | null; liveness_score: number | null }
/** Face attempts split for the pie, in order: success (match + liveness pass), no match, liveness fail.
 *  Each part carries its count and its average match and liveness scores (null when no attempt had one). */
export function faceSplit(rows: FaceRow[]) {
  const avg = (xs: (number | null)[]) => { const v = xs.filter(x => x != null).map(Number); return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null }
  // ponytail: a match whose liveness was 'unavailable' or 'skipped' counts as a liveness fail; split it out if that case matters
  const kind = (r: FaceRow) => !r.match ? 1 : r.liveness_result === 'pass' ? 0 : 2
  return [0, 1, 2].map(k => { const rs = rows.filter(r => kind(r) === k)
    return { n: rs.length, score: avg(rs.map(r => r.score)), liveness: avg(rs.map(r => r.liveness_score)) } })
}

/** "98304" -> "96 KB". */
export function bytesLabel(n: number): string {
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++ }
  return `${i && n < 10 ? n.toFixed(1).replace(/\.0$/, '') : Math.round(n)} ${u[i]}`
}

/** One table cell as text: null "–", timestamps "2026-12-01 11:57:24" (local), objects as compact JSON. */
export function cellText(v: unknown): string {
  if (v == null) return '–'
  if (typeof v === 'object') return JSON.stringify(v)
  if (typeof v === 'string' && /^\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:\d\d)$/.test(v)) {
    const d = new Date(v)
    if (isNaN(d.getTime())) return v
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  }
  if (typeof v === 'number' && !Number.isInteger(v)) return String(+v.toPrecision(4))   // real columns arrive as widened float4
  return String(v)
}
