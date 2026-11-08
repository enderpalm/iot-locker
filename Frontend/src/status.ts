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
  liveness_unavailable: 'Liveness service unavailable',
}
export const alertLabel = (type: string) => ALERTS[type] ?? type

/** Invite state from the backend -> chip (an open invite is "pending"). */
export const inviteChip = (state: string): Status => state === 'open' ? 'pending' : state as Status

export const kg = (grams: number | null) => grams == null ? 'no reading' : `${(grams / 1000).toFixed(2)} kg`

/** Whole hours left until `t`, for "20 h left". */
export const hoursLeft = (t: string, now = Date.now()) => Math.max(0, Math.floor((Date.parse(t) - now) / 36e5))

/** Notification links are absolute (FRONTEND_URL/pickup/...). Keep only the path so they open in-app. */
export function appPath(link: string | null): string | null {
  if (!link) return null
  try { const u = new URL(link, 'http://local'); return u.pathname + u.search } catch { return null }
}
