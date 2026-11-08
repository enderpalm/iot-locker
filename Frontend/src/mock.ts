// Mock data so every screen renders without the backend. Swap for API calls later.
import type { Status } from './ui'

export const APPS = ['Grab', 'LINE MAN', 'Lalamove', 'Shopee', 'Lazada', 'Flash', 'Kerry', 'Other']

export const orders: { id: string; app: string; note: string; status: Status; code?: string; bay?: number; time: string }[] = [
  { id: 'A-1042', app: 'Grab', note: 'Lunch, extra chilli', status: 'stored', bay: 1, code: '482', time: 'Arrived at 12:18' },
  { id: 'A-1039', app: 'Shopee', note: 'Phone case', status: 'waiting', code: '317', time: 'Created at 10:15' },
  { id: 'A-1031', app: 'Lazada', note: '', status: 'late', bay: 2, time: 'Arrived at 03:40' },
  { id: 'A-1020', app: 'Kerry', note: 'Documents', status: 'collected', time: 'Collected yesterday at 17:42' },
  { id: 'A-1017', app: 'LINE MAN', note: 'Bubble tea', status: 'cancelled', time: 'Cancelled yesterday at 15:05' },
]

export const notifications = [
  { id: 1, unread: true, kind: 'stored', title: 'Your Grab order is in compartment 1', body: 'Walk up to the inside of the locker or use your one-time link.', time: '12 min ago', link: '/pickup/demo' },
  { id: 2, unread: true, kind: 'late', title: 'Reminder: Lazada parcel waiting 9 h', body: 'It turns overdue after 24 h.', time: '1 h ago', link: '/orders' },
  { id: 3, unread: false, kind: 'warning', title: 'Warning from an admin', body: 'Please collect parcels the same day.', time: 'Mon 10:20' },
  { id: 4, unread: false, kind: 'collected', title: 'Kerry parcel collected', body: 'Picked up by face at 17:42.', time: 'Yesterday' },
]

export type Role = 'superadmin' | 'admin' | 'recipient'
export const users: { id: number; name: string; role: Role; banned?: string; face: boolean; waiting: number; late: number; overdue: number; warnings: number; colour: string }[] = [
  { id: 1, name: 'Ploy S.', role: 'superadmin', face: true, waiting: 0, late: 0, overdue: 0, warnings: 0, colour: '#F0BE55' },
  { id: 2, name: 'Nat K.', role: 'admin', face: true, waiting: 1, late: 1, overdue: 0, warnings: 0, colour: '#3E95D1' },
  { id: 3, name: 'Beam T.', role: 'recipient', face: true, waiting: 1, late: 4, overdue: 2, warnings: 1, colour: '#62B043' },
  { id: 4, name: 'Mild P.', role: 'recipient', face: false, waiting: 0, late: 0, overdue: 0, warnings: 0, colour: '#E8834F' },
  { id: 5, name: 'Tong W.', role: 'recipient', banned: 'until 18:00', face: true, waiting: 1, late: 6, overdue: 3, warnings: 3, colour: '#C9C1B5' },
]

/** Who is signed in for the demo: the superadmin, so every admin action shows. */
export const me = { ...users[0], first: 'Ploy', last: 'Suwan', handle: '@ploys' }

export const overdue = [
  { id: 'A-0988', user: 'Tong W.', app: 'Lazada', bay: 2, hours: 31 },
  { id: 'A-0991', user: 'Beam T.', app: 'Shopee', bay: 1, hours: 26 },
]

export const alerts: { id: number; type: string; detail: string; time: string; status: Status }[] = [
  { id: 1, type: 'Door left open', detail: 'Compartment 2, inside door open for 3 min', time: '14:02', status: 'open' },
  { id: 2, type: 'Bad codes', detail: '3 wrong codes from the courier page, locked out until 14:35', time: '13:50', status: 'open' },
  { id: 3, type: 'Face failures', detail: '3 failed face matches at the inside door', time: '11:18', status: 'acked' },
  { id: 4, type: 'No weight', detail: 'Compartment 1 closed with no parcel detected', time: 'Mon 09:41', status: 'acked' },
]

export const invites: { id: string; created: string; by: string; status: Status; left?: string }[] = [
  { id: 'inv_7Kq2', created: 'Today 09:12', by: 'Nat K.', status: 'pending', left: '20 h left' },
  { id: 'inv_3Pz8', created: 'Mon 15:40', by: 'Ploy S.', status: 'used' },
  { id: 'inv_9Ab1', created: 'Sat 11:05', by: 'Nat K.', status: 'expired' },
  { id: 'inv_2Xy6', created: 'Fri 10:22', by: 'Nat K.', status: 'revoked' },
]

export type Level = 'ok' | 'warn' | 'bad'
export type Sensor = [name: string, reading: string, level: Level]

/** Shared parts that every card depends on, shown as one strip above the cards. */
export const healthStrip: Sensor[] = [
  ['Sensor node', 'Online, fw 0.1.0', 'ok'],
  ['Frame IMU', 'Tilt 0.8°, still', 'ok'],
  ['MQTT broker', '4 clients', 'ok'],
  ['Bridge', 'Forwarding', 'ok'],
]

/** One card per part of the system, one row per sensor or actuator (mqtt-topics: node/telemetry, gateway/*). */
export const health: { id: string; name: string; status: Status; seen: string; sensors: Sensor[]; guide?: string[] }[] = [
  { id: 'c1', name: 'Compartment 1', status: 'online', seen: 'now', sensors: [
    ['Load cell', '842 g, stable', 'ok'],
    ['Outside door reed switch', 'Closed', 'ok'],
    ['Inside door reed switch', 'Closed', 'ok'],
    ['Outside latch servo', 'Locked', 'ok'],
    ['Inside latch servo', 'Locked', 'ok'],
  ] },
  { id: 'c2', name: 'Compartment 2', status: 'degraded', seen: 'now', sensors: [
    ['Load cell', '1,204 g, stable', 'ok'],
    ['Outside door reed switch', 'Closed', 'ok'],
    ['Inside door reed switch', 'Open for 3 min', 'warn'],
    ['Outside latch servo', 'Locked', 'ok'],
    ['Inside latch servo', 'Unlocked, door open', 'warn'],
  ], guide: [
    'If someone is at the locker, ask them to close the inside door of compartment 2.',
    'If the door is shut but still reads open, check the magnet sits a few millimetres from the reed switch.',
    'Check the reed switch wires at the sensor node.',
    'Press Recheck. The latch relocks by itself once the door reads closed.',
  ] },
  { id: 'gateway', name: 'Gateway (Pi)', status: 'degraded', seen: '20 s ago', sensors: [
    ['Gateway service', 'Running', 'ok'],
    ['PIR (presence)', 'Nobody there', 'ok'],
    ['Light sensor', '120 lux', 'ok'],
    ['Face LED', 'Off', 'ok'],
    ['Camera', 'Dropping frames', 'warn'],
  ], guide: ['Check the camera ribbon cable at both ends.', 'Check that the camera is detected on the Pi.', 'Restart the gateway service.', 'Press Recheck.'] },
  { id: 'liveness', name: 'Liveness check', status: 'online', seen: '1 min ago', sensors: [
    ['Cloud service', 'Reachable', 'ok'],
    ['Average reply', '420 ms', 'ok'],
    ['Last result', 'Pass, 11:18', 'ok'],
  ] },
  { id: 'discord', name: 'Discord bot', status: 'online', seen: 'now', sensors: [
    ['Bot', 'Connected, 1 server', 'ok'],
    ['Last message', '12 min ago', 'ok'],
  ] },
  { id: 'db', name: 'Database', status: 'online', seen: 'now', sensors: [
    ['Postgres', 'Up', 'ok'],
    ['Disk', '38% used', 'ok'],
    ['Last write', 'now', 'ok'],
  ] },
]
