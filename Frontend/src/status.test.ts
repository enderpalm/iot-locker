// Run with `npm test` (Node's built-in runner, no test framework).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { ago, appPath, timeLabel, uiStatus, untilLabel, when, type Order, personName, healthChip, compartmentView, alertLabel, inviteChip, kg, hoursLeft } from './status.ts'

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
  assert.equal(inviteChip('open'), 'pending'); assert.equal(inviteChip('used'), 'used')
  assert.equal(kg(842), '0.84 kg'); assert.equal(kg(null), 'no reading')
  assert.equal(hoursLeft('2026-11-08T12:00:00Z', Date.parse('2026-11-08T00:30:00Z')), 11); assert.equal(hoursLeft('2026-11-08T00:00:00Z', Date.parse('2026-11-08T05:00:00Z')), 0)
})
