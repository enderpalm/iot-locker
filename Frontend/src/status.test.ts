// Run with `npm test` (Node's built-in runner, no test framework).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ago, appPath, timeLabel, uiStatus, untilLabel, when, type Order, personName, healthChip, compartmentView, alertLabel, inviteChip, kg, hoursLeft, niceMax, daySlots, tickLabel, duration, median, doorRuns, successRate, bytesLabel, cellText, mockPipeline, percentile, faceSplit } from './status.ts'

test('history axis: one slot per day, labels centred on their day, Today kept', () => {
  const day0 = new Date(2026, 10, 20).getTime()
  const week = daySlots(day0, 7, 500)
  assert.deepEqual(week.ticks, [[0.5, '20 Nov'], [1.5, '21 Nov'], [2.5, '22 Nov'], [3.5, '23 Nov'], [4.5, '24 Nov'], [5.5, '25 Nov'], [6.5, 'Today']])
  assert.equal(week.start(6), new Date(2026, 10, 26).getTime())
  assert.equal(week.at(new Date(2026, 10, 23, 12).getTime()), 3.5)   // noon sits mid-slot, under its label
  const month = daySlots(day0, 30, 500)
  assert.equal(month.ticks.length, 8); assert.deepEqual(month.ticks.at(-1), [29.5, 'Today'])
})

test('dashboard helpers', () => {
  assert.deepEqual([niceMax(0), niceMax(0.3), niceMax(1420), niceMax(5), niceMax(6)], [1, 0.5, 2000, 5, 10])
  assert.equal(tickLabel(new Date(2026, 10, 8, 9, 5).getTime(), 6 * 36e5), '09:05')
  assert.equal(tickLabel(new Date(2026, 10, 8, 9, 5).getTime(), 864e5 + 500), '09:05')   // 24 h window, a moment later
  assert.equal(tickLabel(new Date(2026, 10, 3, 9, 5).getTime(), 7 * 864e5), '3 Nov')
  assert.deepEqual([duration(45), duration(250), duration(120), duration(3000)], ['45 m', '4 h 10 m', '2 h', '2 d 2 h'])
  assert.deepEqual([median([]), median([3, 1, 2]), median([4, 1, 3, 2])], [null, 2, 2.5])
  const iso = (m: number) => new Date(m * 6e4).toISOString()
  // 0..10 no data, 10..30 locked (two buckets merge), 30..40 opened (closed again by its end), held closed to 60
  assert.deepEqual(doorRuns([{ t: iso(10), state: 2, last: 2 }, { t: iso(20), state: 2, last: 2 }, { t: iso(30), state: 0, last: 1 }], 6e5, 0, 36e5)
    .map(r => [r.state, r.from / 6e4, r.to / 6e4]), [[null, 0, 10], [2, 10, 30], [0, 30, 40], [1, 40, 60]])
})

const base: Order = {
  id: 1, delivery_app: 'Grab', note: null, code: '482', status: 'created', compartment: null,
  created_at: '2026-11-08T03:00:00Z', code_expires_at: '2026-11-09T03:00:00Z', stored_at: null, late_at: null,
  overdue_at: null, collected_at: null, cancelled_at: null, collected_method: null,
}

test('backend status and marks map to the UI chip', () => {
  assert.equal(uiStatus(base), 'waiting')
  assert.equal(uiStatus({ ...base, status: 'stored' }), 'stored')
  assert.equal(uiStatus({ ...base, status: 'stored', late_at: 'x' }), 'late')
  assert.equal(uiStatus({ ...base, status: 'stored', late_at: 'x', overdue_at: 'y' }), 'overdue')
  assert.equal(uiStatus({ ...base, status: 'removed_by_admin' }), 'collected')
  assert.equal(uiStatus({ ...base, status: 'expired' }), 'expired')
})

test('times read naturally', () => {
  const now = new Date(2026, 10, 8, 15, 0)
  assert.equal(when(new Date(2026, 10, 8, 12, 18).toISOString(), now), 'at 12:18')
  assert.equal(when(new Date(2026, 10, 7, 9, 5).toISOString(), now), 'yesterday at 09:05')
  assert.equal(when(new Date(2026, 10, 3, 9, 5).toISOString(), now), 'on 3 Nov at 09:05')
  assert.equal(ago(new Date(2026, 10, 8, 14, 48).toISOString(), now), '12 min ago')
  assert.equal(ago(new Date(2026, 10, 8, 12, 0).toISOString(), now), '3 h ago')
  const stored = { ...base, status: 'stored', stored_at: new Date(2026, 10, 8, 12, 18).toISOString() }
  assert.equal(timeLabel(stored, now), 'Arrived at 12:18')
  assert.equal(untilLabel(new Date(2026, 10, 8, 17, 30).toISOString(), now), '17:30')
  assert.equal(untilLabel(new Date(2026, 10, 10, 17, 13).toISOString(), now), '10 Nov at 17:13')
})

test('notification links open in-app', () => {
  assert.equal(appPath('http://localhost:5173/pickup/abc'), '/pickup/abc')
  assert.equal(appPath('https://vault.vercel.app/pickup/abc?x=1'), '/pickup/abc?x=1')
  assert.equal(appPath('/orders'), '/orders')
  assert.equal(appPath(null), null)
})

test('admin helpers', () => {
  assert.equal(personName({ id: 4, first_name: 'Dee', last_name: 'New', display_name: 'dee.n' }), 'Dee New')
  assert.equal(personName({ id: 5, first_name: null, last_name: null, display_name: 'bob.b' }), 'bob.b')
  assert.equal(personName({ id: 6, first_name: null, last_name: null, display_name: null }), 'User #6')
  assert.equal(healthChip('ok'), 'online'); assert.equal(healthChip('down'), 'offline'); assert.equal(healthChip('degraded'), 'degraded')
  assert.deepEqual([compartmentView('stored').parcel, compartmentView('open_inside').door, compartmentView('nonsense').label], [true, 'in', 'Fault'])
  assert.equal(alertLabel('forced_door'), 'Door forced open'); assert.equal(alertLabel('new_type'), 'new_type')
  assert.equal(alertLabel('after_hours_motion'), 'Motion after hours')
  assert.equal(inviteChip('open'), 'pending'); assert.equal(inviteChip('used'), 'used')
  assert.equal(kg(842), '0.84 kg'); assert.equal(kg(null), 'no reading'); assert.equal(kg(-3.2), '0.00 kg')
  assert.equal(hoursLeft('2026-11-08T12:00:00Z', Date.parse('2026-11-08T00:30:00Z')), 11); assert.equal(hoursLeft('2026-11-08T00:00:00Z', Date.parse('2026-11-08T05:00:00Z')), 0)
})

test('face success rate rounds and survives no attempts', () => {
  assert.equal(successRate(2, 3), 67); assert.equal(successRate(0, 0), 0); assert.equal(successRate(5, 5), 100)
})

test('simulated pipeline: one stable reading per bucket, inside realistic bounds', () => {
  const b = 30_000, from = 1_764_000_000_000, to = from + 3_600_000
  const a = mockPipeline(from, to, b)
  assert.equal(a.length, 121)
  assert.deepEqual(a, mockPipeline(from, to, b))   // same on every poll
  assert.ok(a.every(p => p.fps >= 3.4 && p.fps <= 4.8 && p.ms >= 480 && p.ms <= 860))
  assert.ok(new Set(a.map(p => p.fps)).size > 5)     // it moves
  assert.equal(percentile([5, 1, 3, 2, 4], 0.95), 5); assert.equal(percentile([1, 2, 3, 4], 0.5), 2); assert.equal(percentile([], 0.95), null)
})

test('face pie: success, no match, liveness fail with average scores', () => {
  const r = (match: boolean, liveness_result: string, score: number | null, liveness_score: number | null) => ({ match, liveness_result, score, liveness_score })
  const [ok, miss, live] = faceSplit([r(true, 'pass', 0.8, 0.9), r(true, 'pass', 0.6, 0.7), r(false, 'skipped', 0.2, null),
    r(true, 'fail', 0.5, 0.1), r(true, 'unavailable', 0.7, null)])
  assert.equal(ok.n, 2); assert.ok(Math.abs(ok.score! - 0.7) < 1e-9); assert.ok(Math.abs(ok.liveness! - 0.8) < 1e-9)
  assert.deepEqual(miss, { n: 1, score: 0.2, liveness: null })
  assert.equal(live.n, 2); assert.ok(Math.abs(live.score! - 0.6) < 1e-9); assert.equal(live.liveness, 0.1)
  assert.deepEqual(faceSplit([]), [0, 1, 2].map(() => ({ n: 0, score: null, liveness: null })))
})

test('database tab: byte sizes and cell text', () => {
  assert.deepEqual([0, 512, 98304, 1536, 5 * 1048576, 3 * 2 ** 30].map(bytesLabel), ['0 B', '512 B', '96 KB', '1.5 KB', '5 MB', '3 GB'])
  const d = new Date(2026, 11, 1, 11, 57, 24)
  assert.equal(cellText(d.toISOString()), '2026-12-01 11:57:24')
  assert.equal(cellText('2026-13-45T99:99:99Z'), '2026-13-45T99:99:99Z')
  assert.equal(cellText(4.800000190734863), '4.8')
  assert.equal(cellText(0.8686302185058594), '0.8686')
  assert.deepEqual([null, true, 3.5, 'abc', { a: 1 }].map(cellText), ['–', 'true', '3.5', 'abc', '{"a":1}'])
})
