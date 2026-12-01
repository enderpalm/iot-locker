import { Fragment, useCallback, useEffect, useRef, useState, type MouseEvent, type PointerEvent as PEvent, type ReactNode } from 'react'
import { Link, NavLink, Outlet } from 'react-router-dom'
import { Activity, AlertTriangle, BarChart3, CheckCheck, Clock, Copy, Database, Eraser, LayoutGrid, Link2, Lock, LockOpen, MessageSquare, Package, RefreshCw, ScanFace, Users, Wrench } from 'lucide-react'
import { API, api, events, useMe, useMode } from '../api'
import { Broc, Locker, type DoorState } from '../art'
import { Banner, Button, Chip, Dialog, Dots, Empty, toast } from '../ui'
import { ago, alertLabel, bytesLabel, cellText, compartmentView, daySlots, doorRuns, duration, healthChip, hoursLeft, inviteChip, kg, median, mockPipeline, niceMax, percentile, personName, successRate, tickLabel, untilLabel, faceSplit, type FaceRow, type Person } from '../status'

type Role = 'superadmin' | 'admin' | 'recipient'
type Alert = { id: number; type: string; door: string | null; detail: string | null; created_at: string; acked_at: string | null }
type Health = { name: string; status: 'ok' | 'degraded' | 'down'; last_seen: string | null; detail: Record<string, unknown>; guide_id: string }

const COLOURS = ['#F0BE55', '#3E95D1', '#62B043', '#E8834F', '#C9C1B5']
const fail = (e: unknown) => toast(e instanceof Error ? e.message : 'Something went wrong', true)

/** Fetch `path`, and fetch it again when the backend pushes one of the `on` events (or after a reconnect). */
function useLive<T>(path: string, on: string[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const seq = useRef(0)   // newest request wins: a slow reply for an old path must not overwrite a newer one
  const load = useCallback(() => { const id = ++seq.current; return api<T>(path).then(d => { if (id === seq.current) { setData(d); setErr(null) } }, e => { if (id === seq.current) setErr(e.message) }) }, [path])
  useEffect(() => { load(); return events('/events/admin', Object.fromEntries(on.map(k => [k, load])), load) }, [load]) // eslint-disable-line react-hooks/exhaustive-deps
  return { data, err, reload: load }
}
const Loading = ({ err }: { err: string | null }) => err ? <Banner tone="danger">{err}</Banner> : <p className="muted" aria-live="polite">Loading…</p>

const SIDE: [string, string, typeof Users][] = [
  ['/admin', 'Overview', LayoutGrid], ['/admin/dashboard', 'Dashboard', BarChart3], ['/admin/database', 'Database', Database], ['/admin/users', 'Users', Users], ['/admin/overdue', 'Overdue', Clock],
  ['/admin/alerts', 'Alerts', AlertTriangle], ['/admin/maintenance', 'Maintenance', Wrench], ['/admin/invites', 'Invites', Link2], ['/admin/health', 'Health', Activity],
]
export function AdminLayout() {
  return (
    <div className="wrap page admin">
      <nav className="side" aria-label="Admin">{SIDE.map(([to, l, I]) => <NavLink key={to} to={to} end><I size={20} />{l}</NavLink>)}</nav>
      <div className="stack" style={{ minWidth: 0 }}><Outlet /></div>
    </div>
  )
}

/* ---------- Warning dialog (Users and Overdue) ---------- */
type WarnTarget = { userId: number; name: string; orderId?: number }
function WarnDialog({ target, onClose }: { target: WarnTarget | null; onClose: () => void }) {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => setReason(target?.orderId ? 'Your parcel is overdue. Please collect it today.' : ''), [target])
  async function send() {
    setBusy(true)
    try {
      await api(`/admin/users/${target!.userId}/warnings`, { body: { reason, order_id: target!.orderId } })
      toast(`Warning sent to ${target!.name}`); onClose()
    } catch (e) { fail(e) } finally { setBusy(false) }
  }
  return (
    <Dialog open={!!target} onClose={onClose} label="Send a warning"
      actions={<><Button variant="secondary" onClick={onClose}>Cancel</Button><Button loading={busy} disabled={!reason.trim()} onClick={send}>Send warning</Button></>}>
      <h2 style={{ fontSize: '1.5rem' }}>Warn {target?.name}</h2>
      <p className="muted" style={{ margin: 0 }}>They get this message as a notification (and on Discord if they allow it).</p>
      <label className="field"><span>Message</span><input className="input" value={reason} maxLength={300} onChange={e => setReason(e.target.value)} /></label>
    </Dialog>
  )
}

/* ---------- Overview ---------- */
type Comp = { compartment: number; state: string; order_id: number | null; updated_at: string; grams: number | null }
type Counts = { stored: number; late: number; overdue: number; open_alerts: number }
export function AdminOverview() {
  const { data, err } = useLive<{ compartments: Comp[]; counts: Counts; alerts: Alert[] }>('/admin/overview', ['compartment', 'order', 'alert', 'alert_acked', 'wiped'])
  const health = useLive<{ items: Health[] }>('/admin/health', ['alert', 'wiped'])
  if (!data) return <Loading err={err} />
  const views = data.compartments.map(c => compartmentView(c.state))
  const doors = [views[0]?.door ?? 'closed', views[1]?.door ?? 'closed'] as [DoorState, DoorState]
  const parcels = [!!views[0]?.parcel, !!views[1]?.parcel] as [boolean, boolean]
  const tiles: [string, number, string][] = [['Waiting', data.counts.stored, ''], ['Late', data.counts.late, 'var(--ember)'],
    ['Overdue', data.counts.overdue, 'var(--danger)'], ['Open alerts', data.counts.open_alerts, 'var(--danger)']]
  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem' }}>Locker overview</h1><Link to="/admin/dashboard">Open dashboard</Link></div>
    <div className="grid grid-2">
      {data.compartments.map((c, i) => (
        <article key={c.compartment} className="card row" style={{ alignItems: 'center', flexWrap: 'nowrap', gap: 20 }}>
          <Locker doors={doors} highlight={c.compartment as 1 | 2} parcels={parcels} size={52} />
          <div className="stack" style={{ minWidth: 0 }}>
            <div className="row"><h3 style={{ margin: 0 }}>Compartment {c.compartment}</h3><Chip status={views[i].chip} label={views[i].label} /></div>
            <div className="small"><b>{c.order_id ? `Order #${c.order_id}` : 'Empty'}</b><br />{kg(c.grams)}<br /><span className="muted">Changed {ago(c.updated_at)}</span>
              {c.state === 'fault' && <><br /><Link to="/admin/maintenance">Resolve in Maintenance</Link></>}</div>
          </div>
        </article>
      ))}
    </div>
    <div className="grid grid-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
      {tiles.map(([l, n, c]) => (
        <div key={l} className="card flat stat"><span className="muted small" style={{ fontWeight: 800 }}>{l}</span><b style={{ textDecoration: c && n ? `underline 6px ${c}` : undefined, textUnderlineOffset: 6 }}>{n}</b></div>
      ))}
    </div>
    <div className="grid grid-2">
      <section className="card flat">
        <div className="spread"><h3 style={{ margin: 0 }}>Latest alerts</h3><Link to="/admin/alerts">See all</Link></div>
        {data.alerts.length === 0 ? <p className="muted">No alerts yet.</p> : <ul className="list" style={{ marginTop: 8 }}>{data.alerts.slice(0, 3).map(a => <li key={a.id} className="spread" style={{ padding: '12px 0' }}><span><b>{alertLabel(a.type)}</b><br /><span className="small muted">{ago(a.created_at)}</span></span><Chip status={a.acked_at ? 'acked' : 'open'} /></li>)}</ul>}
      </section>
      <section className="card flat">
        <div className="spread"><h3 style={{ margin: 0 }}>Devices</h3><Link to="/admin/health">Health</Link></div>
        <div className="row" style={{ marginTop: 16 }}>{health.data?.items.map(h => <Chip key={h.guide_id} status={healthChip(h.status)} label={h.name} />)}</div>
      </section>
    </div>
  </>
}

/* ---------- Users ---------- */
type AUser = Person & { role: Role; status: string; banned_until: string | null; face_enrolled: boolean; waiting_parcels: number; late_count: number; overdue_count: number; warning_count: number }
type Enroll = { u: AUser; step: number; hint: string; state: 'running' | 'done' | 'failed'; reason: string }
const ENROLL_FAIL: Record<string, string> = { no_face_found: 'No face was found. Ask them to face the camera and try again.', timeout: "The locker didn't answer in time." }
const isBanned = (u: AUser) => u.status === 'banned' && (!u.banned_until || Date.parse(u.banned_until) > Date.now())

export function AdminUsers() {
  const { me } = useMe()
  const { data, err, reload } = useLive<{ items: AUser[] }>('/admin/users', ['order', 'wiped'])
  const [busy, setBusy] = useState(false)
  const [enroll, setEnroll] = useState<Enroll | null>(null)
  const stopEnroll = useRef<() => void>()
  const [warn, setWarn] = useState<WarnTarget | null>(null)
  const [ban, setBan] = useState<AUser | null>(null)
  const [hours, setHours] = useState(24)
  const [banReason, setBanReason] = useState('')
  const [del, setDel] = useState<AUser | null>(null)
  const [roleChange, setRoleChange] = useState<{ u: AUser; to: Role } | null>(null)
  // Manage opens a small menu above its button (below it when there is no room above).
  const [manage, setManage] = useState<{ id: number; x: number; y: number; up: boolean } | null>(null)
  const users = data?.items ?? []
  const m = users.find(u => u.id === manage?.id)
  const close = () => setManage(null)
  function openManage(id: number, e: MouseEvent<HTMLButtonElement>) {
    if (manage?.id === id) return close()
    e.currentTarget.scrollIntoView({ block: 'nearest', inline: 'nearest' })   // a narrow table scrolls sideways: measure after that
    const r = e.currentTarget.getBoundingClientRect(), up = r.top > 300
    setManage({ id, x: window.innerWidth - r.right, y: up ? window.innerHeight - r.top + 8 : r.bottom + 8, up })
  }
  useEffect(() => {
    if (!manage) return
    const off = (e: Event) => { if (!(e.target as Element).closest('.menu-pop, .manage-btn')) close() }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    document.addEventListener('pointerdown', off); document.addEventListener('keydown', esc)
    // Armed a moment late: the click that opened the menu can itself scroll, and that must not close it.
    const arm = setTimeout(() => { window.addEventListener('scroll', close, true); window.addEventListener('resize', close) }, 250)
    return () => {
      clearTimeout(arm)
      document.removeEventListener('pointerdown', off); document.removeEventListener('keydown', esc)
      window.removeEventListener('scroll', close, true); window.removeEventListener('resize', close)
    }
  }, [manage])
  useEffect(() => () => stopEnroll.current?.(), [])
  if (!data || !me) return <Loading err={err} />
  const canDemote = me.role === 'superadmin'

  async function run(fn: () => Promise<unknown>, done: string, after?: () => void) {
    setBusy(true)
    // Refresh first, so the list already shows the change when the message appears.
    try { await fn(); await reload(); toast(done); after?.() } catch (e) { fail(e) } finally { setBusy(false) }
  }
  async function startEnroll(u: AUser) {
    setEnroll({ u, step: 0, hint: '', state: 'running', reason: '' })
    try {
      const { request_id } = await api<{ request_id: string }>(`/admin/users/${u.id}/face/capture`, { method: 'POST' })
      // Close on the last event: a finished stream would otherwise be reopened by the browser.
      const finish = (state: 'done' | 'failed', reason = '') => { stopEnroll.current?.(); setEnroll(e => e && { ...e, state, step: state === 'done' ? 5 : e.step, reason }); reload() }
      stopEnroll.current = events(`/admin/users/${u.id}/face/capture/${request_id}/events`, {
        capturing: d => setEnroll(e => e && { ...e, step: d.step ?? e.step, hint: d.hint ?? '' }),
        done: () => finish('done'),
        failed: d => finish('failed', d.reason ?? ''),
      })
    } catch (e) { setEnroll(null); fail(e) }
  }
  const closeEnroll = () => { stopEnroll.current?.(); setEnroll(null) }
  const name = (u: AUser) => personName(u)

  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Users</h1><Link to="/admin/invites" className="btn"><Link2 size={20} />Invite someone</Link></div>
    <div className="table-wrap">
      <table>
        <thead><tr><th>Name</th><th>Status</th><th>Face</th><th>Waiting</th><th>Late</th><th>Overdue</th><th>Warns</th><th><span className="sr-only">Actions</span></th></tr></thead>
        <tbody>
          {users.map(u => {
            const self = u.id === me.id
            return (
              <tr key={u.id}>
                <td><div className="row" style={{ flexWrap: 'nowrap' }}><span className="avatar" style={{ background: COLOURS[u.id % COLOURS.length] }}>{name(u)[0]}</span><span><b>{name(u)}</b><br /><span className="small muted" style={{ textTransform: 'capitalize' }}>{u.role}</span></span></div></td>
                <td>{isBanned(u) ? <><Chip status="banned" label="Timed out" />{u.banned_until && <div className="small muted">until {untilLabel(u.banned_until)}</div>}</> : <Chip status="active" />}</td>
                <td>{u.face_enrolled ? 'Yes' : <Button size="s" variant="secondary" onClick={() => startEnroll(u)}><ScanFace size={16} />Enroll</Button>}</td>
                <td className="num">{u.waiting_parcels}</td>
                <td className="num">{u.late_count}</td>
                <td className={`num ${u.overdue_count ? 'hot' : ''}`}>{u.overdue_count}</td>
                <td className="num">{u.warning_count}</td>
                <td>
                  {/* Admins act on recipients only; the superadmin can also act on admins; nobody acts on the superadmin. */}
                  {self || u.role === 'superadmin' ? <span className="small muted">{self ? 'You' : 'Superadmin'}</span>
                    : u.role === 'admin' && !canDemote ? <span className="small muted">Admin</span>
                    : <Button size="s" variant="secondary" className="manage-btn" aria-haspopup="menu" aria-expanded={manage?.id === u.id} onClick={e => openManage(u.id, e)}>Manage</Button>}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
    <Dialog open={!!enroll} onClose={closeEnroll} label="Enroll face at the locker"
      actions={<Button variant={enroll?.state === 'done' ? 'primary' : 'secondary'} onClick={closeEnroll}>{enroll?.state === 'running' ? 'Cancel' : 'Done'}</Button>}>
      {enroll && <div className="stack" style={{ textAlign: 'center' }}>
        {enroll.state === 'done' ? <Broc pose="celebrate" size={130} className="wobble" style={{ margin: '0 auto' }} /> : <ScanFace size={72} style={{ margin: '0 auto' }} />}
        <h2 style={{ fontSize: '1.5rem' }}>{enroll.state === 'done' ? `${name(enroll.u)} is enrolled` : enroll.state === 'failed' ? 'Enrollment failed' : `Enrolling ${name(enroll.u)} at the locker`}</h2>
        <p className="muted" aria-live="polite">{enroll.state === 'done' ? 'Face pickup is ready for them.'
          : enroll.state === 'failed' ? ENROLL_FAIL[enroll.reason] ?? 'Something went wrong. Try again.'
          : `Ask them to face the inside camera. ${enroll.step} of 5${enroll.hint ? ` · ${enroll.hint}` : ''}`}</p>
        <Dots total={5} now={enroll.step} />
        <p className="small muted">No images are shown or stored in the browser.</p>
      </div>}
    </Dialog>
    <WarnDialog target={warn} onClose={() => setWarn(null)} />
    <Dialog open={!!ban} onClose={() => setBan(null)} label="Time out user"
      actions={<><Button variant="secondary" onClick={() => setBan(null)}>Cancel</Button>
        <Button variant="danger" loading={busy} onClick={() => run(() => api(`/admin/users/${ban!.id}/timeout`, { body: { hours, reason: banReason.trim() || undefined } }), `${name(ban!)} timed out`, () => setBan(null))}>Time out</Button></>}>
      <div className="row" style={{ flexWrap: 'nowrap', gap: 16 }}>
        <Broc pose="bouncer" size={96} />
        <div><h2 style={{ fontSize: '1.5rem' }}>Time out {ban && name(ban)}</h2>
          <p className="muted" style={{ margin: 0 }}>They can still collect waiting parcels but cannot create orders.</p></div>
      </div>
      <div className="stack">
        <label className="field"><span>Hours</span><input className="input" type="number" min={1} max={720} value={hours} onChange={e => setHours(Math.max(1, Number(e.target.value) || 1))} /></label>
        <label className="field"><span>Reason <span className="muted">(optional)</span></span><input className="input" value={banReason} maxLength={300} onChange={e => setBanReason(e.target.value)} /></label>
      </div>
    </Dialog>
    <Dialog open={!!del} onClose={() => setDel(null)} label="Delete user"
      actions={<><Button variant="secondary" onClick={() => setDel(null)}>Cancel</Button>
        <Button variant="danger" loading={busy} onClick={() => run(() => api(`/admin/users/${del!.id}`, { method: 'DELETE' }), `${name(del!)} deleted`, () => setDel(null))}>Delete user</Button></>}>
      <h2 style={{ fontSize: '1.5rem' }}>Delete {del && name(del)}?</h2>
      <p className="muted" style={{ margin: 0 }}>Removes their account and face data for good. Their past orders stay, without their name.</p>
    </Dialog>
    {m && manage && <div className="dropdown menu-pop" role="menu" aria-label={`Manage ${name(m)}`}
      style={{ position: 'fixed', right: manage.x, [manage.up ? 'bottom' : 'top']: manage.y, transformOrigin: manage.up ? 'bottom right' : 'top right' }}>
      <div className="menu-head"><b>{name(m)}</b><span className="small muted" style={{ textTransform: 'capitalize' }}>{m.role}{isBanned(m) && ' · timed out'}</span></div>
      {m.role === 'admin'
        ? <button role="menuitem" autoFocus onClick={() => { close(); setRoleChange({ u: m, to: 'recipient' }) }}>Remove admin</button>
        : <button role="menuitem" autoFocus onClick={() => { close(); setRoleChange({ u: m, to: 'admin' }) }}>Make admin</button>}
      <button role="menuitem" onClick={() => { close(); setWarn({ userId: m.id, name: name(m) }) }}>Send a warning</button>
      {isBanned(m)
        ? <button role="menuitem" onClick={() => { close(); run(() => api(`/admin/users/${m.id}/timeout`, { method: 'DELETE' }), `Timeout lifted for ${name(m)}`) }}>Lift timeout</button>
        : <button role="menuitem" onClick={() => { close(); setHours(24); setBanReason(''); setBan(m) }}>Time out from the locker</button>}
      {m.face_enrolled && <button role="menuitem" onClick={() => { close(); run(() => api(`/admin/users/${m.id}/face`, { method: 'DELETE' }), `Face data removed for ${name(m)}`) }}>Remove face data</button>}
      <button role="menuitem" className="danger" disabled={m.waiting_parcels > 0} title={m.waiting_parcels > 0 ? 'A parcel is still waiting for them' : undefined}
        onClick={() => { close(); setDel(m) }}>Delete user{m.waiting_parcels > 0 && <span className="small muted"> · parcel waiting</span>}</button>
    </div>}
    <Dialog open={!!roleChange} onClose={() => setRoleChange(null)} label="Change role"
      actions={<><Button variant="secondary" onClick={() => setRoleChange(null)}>Cancel</Button>
        <Button loading={busy} onClick={() => { const r = roleChange!; run(() => api(`/admin/users/${r.u.id}/role`, { method: 'PATCH', body: { role: r.to } }), `${name(r.u)} is now ${r.to === 'admin' ? 'an admin' : 'a recipient'}`, () => setRoleChange(null)) }}>
          {roleChange?.to === 'admin' ? 'Make admin' : 'Remove admin'}</Button></>}>
      <h2 style={{ fontSize: '1.5rem' }}>{roleChange?.to === 'admin' ? `Make ${roleChange && name(roleChange.u)} an admin?` : `Remove ${roleChange && name(roleChange.u)} as admin?`}</h2>
      <p className="muted" style={{ margin: 0 }}>{roleChange?.to === 'admin'
        ? 'Admins can see every order, take out parcels, enroll faces, warn and time out recipients.'
        : 'They keep their account and parcels but lose the admin pages.'}</p>
    </Dialog>
  </>
}

/* ---------- Overdue ---------- */
type Overdue = { id: number; user_id: number; first_name: string | null; last_name: string | null; delivery_app: string; compartment: number | null; hours_waiting: number | null }
const who = (o: Overdue) => personName({ id: o.user_id, first_name: o.first_name, last_name: o.last_name, display_name: null })
const TAKEOUT_FAIL: Record<string, string> = {
  interlock: 'The outside door is open. Close it and try again.', busy: 'That compartment is busy. Try again in a moment.',
  order_not_stored: 'That parcel is no longer in the locker.', node_unavailable: 'The locker is not answering.',
}
export function AdminOverdue() {
  const { data, err, reload } = useLive<{ items: Overdue[] }>('/admin/overdue', ['order', 'takeout', 'wiped'])
  const [warn, setWarn] = useState<WarnTarget | null>(null)
  const [take, setTake] = useState<Overdue | null>(null)
  const [stage, setStage] = useState<'ask' | 'busy' | 'done' | 'error'>('ask')
  const [reason, setReason] = useState('')
  // Listen while the dialog is open, so the "unlocked" answer can't arrive before we are connected.
  useEffect(() => {
    if (!take) return
    return events('/events/admin', {
      takeout: d => {
        if (d.order_id !== take.id) return
        if (d.result === 'unlocked') setStage('done')
        if (d.result === 'error') { setReason(d.reason ?? ''); setStage('error') }
      },
    })
  }, [take])
  if (!data) return <Loading err={err} />
  async function takeOut() {
    setStage('busy')
    try { await api(`/admin/orders/${take!.id}/takeout`, { method: 'POST' }) } catch (e) { fail(e); setStage('ask') }
  }
  const bay = take?.compartment === 2 ? 2 : 1
  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Overdue parcels</h1><Button variant="ghost" onClick={() => reload()}><RefreshCw size={18} />Refresh</Button></div>
    {data.items.length === 0 ? <Empty pose="sip" title="Nothing overdue">Every plate got picked up.</Empty> : data.items.map(o => (
      <article key={o.id} className="card spread">
        <div className="row"><Package size={28} /><div><b>{who(o)}</b> · {o.delivery_app} · Compartment {o.compartment ?? '?'}<div className="small muted">Order #{o.id}</div></div></div>
        <div className="row"><Chip status="overdue" label={`Waiting ${Math.floor(o.hours_waiting ?? 0)} h`} />
          <Button size="s" variant="secondary" onClick={() => setWarn({ userId: o.user_id, name: who(o), orderId: o.id })}>Warn</Button>
          <Button size="s" variant="danger" onClick={() => { setTake(o); setStage('ask'); setReason('') }}>Take out</Button></div>
      </article>
    ))}
    <WarnDialog target={warn} onClose={() => setWarn(null)} />
    <Dialog open={!!take} onClose={() => setTake(null)} label="Take out parcel"
      actions={stage === 'done' || stage === 'error' ? <Button onClick={() => setTake(null)}>Done</Button> : <><Button variant="secondary" onClick={() => setTake(null)}>Cancel</Button><Button variant="danger" loading={stage === 'busy'} onClick={takeOut}>Open inside door</Button></>}>
      {take && <div className="stack" style={{ textAlign: 'center' }}>
        <Locker doors={[bay === 1 && stage === 'done' ? 'in' : 'closed', bay === 2 && stage === 'done' ? 'in' : 'closed']} highlight={bay} parcels={[true, true]} size={80} />
        <h2 style={{ fontSize: '1.5rem' }}>{stage === 'done' ? `Compartment ${bay} is open` : stage === 'error' ? 'Could not open it' : `Take out ${who(take)}'s parcel?`}</h2>
        <p className="muted" aria-live="polite">{stage === 'done' ? 'Take the parcel to the front desk and close the door.'
          : stage === 'error' ? TAKEOUT_FAIL[reason] ?? 'Something went wrong. Try again.'
          : `This opens the inside door of compartment ${bay}. It is refused if the outside door is open.`}</p>
      </div>}
    </Dialog>
  </>
}

/* ---------- Health ---------- */
const DISCORD: Record<string, string> = { sent: 'sent', not_configured: 'not set up' }
const GUIDES: Record<string, string[]> = {
  broker: ['Check the broker container: docker compose ps.', 'Read its log: docker compose logs mosquitto.', 'Check that port 8883 is open in the firewall.', 'Restart it: docker compose --profile real restart mosquitto.'],
  database: ['Check the container: docker compose ps db.', 'Check free disk space: df -h.', 'Restart it: docker compose restart db.'],
  bridge: ['Check that it is running: docker compose ps bridge.', 'Read its log: docker compose logs bridge.', 'Restart it: docker compose restart bridge.'],
  node: ['Check the ESP32 has power.', 'Check its I2C wires to the Pi (SDA, SCL, ground).', 'Check the gateway is online: the node is reached only through it.', 'On the Pi, look for I2C read errors: journalctl -u vault-gateway.', 'Press the reset button on the ESP32.'],
  gateway: ['Check the Raspberry Pi has power and network.', 'Check the service: systemctl status vault-gateway.', 'Check its broker login and TLS certificate.', 'Restart it: sudo systemctl restart vault-gateway.'],
  camera: ['Check the camera ribbon cable at both ends.', 'Check that the camera is detected on the Pi.', 'Restart the gateway service.', 'Press Recheck.'],
  liveness_service: ['Open https://iot.enderpalm.com/health: it should say "ok": true.', 'If not, restart the Liveness container on its host (docker compose up -d).', 'Check LIVENESS_URL in the gateway settings points at the same host.', 'Until it answers, face pickup is refused for safety. The pickup link still works.'],
  discord_bot: ['Set DISCORD_BOT_TOKEN in the backend .env and restart the API.', 'Read the API log for "discord gateway dropped": a rejected token means the token was reset in the Developer Portal.', 'Check the API can reach discord.com.', 'Add the bot to your Discord server with the Embed Links permission.', 'Press Test Discord.'],
}

function TestTools() {
  const { mock } = useMode()
  const { me } = useMe()
  const [scenarios, setScenarios] = useState<{ items: string[]; current: string } | null>(null)
  const [pick, setPick] = useState('')
  const [wipe, setWipe] = useState(false)
  const [word, setWord] = useState('')
  const [busy, setBusy] = useState(false)
  const on = mock && me?.role === 'superadmin'
  useEffect(() => { if (on) api<{ items: string[]; current: string }>('/mock/scenarios').then(s => { setScenarios(s); setPick(s.current) }, fail) }, [on])
  if (!on) return null
  async function apply() {
    setBusy(true)
    try { await api('/mock/scenario', { body: { name: pick } }); toast(`Fake locker set to "${pick}"`) } catch (e) { fail(e) } finally { setBusy(false) }
  }
  async function doWipe() {
    setBusy(true)
    try { await api('/admin/wipe', { body: { confirm: 'WIPE' } }); toast('Test data erased. Users were kept.'); setWipe(false); setWord('') } catch (e) { fail(e) } finally { setBusy(false) }
  }
  return <section className="card flat stack" aria-labelledby="tt">
    <h3 id="tt" style={{ margin: 0 }}>Test tools <span className="small muted">· simulated locker only</span></h3>
    <div className="row">
      <label className="field" style={{ flex: 1, minWidth: 220 }}><span>Make the fake locker behave like…</span>
        <select className="input" value={pick} onChange={e => setPick(e.target.value)}>{scenarios?.items.map(s => <option key={s}>{s}</option>)}</select></label>
      <Button variant="secondary" loading={busy} onClick={apply}>Apply</Button>
    </div>
    <div className="spread">
      <span className="small muted">Erases orders, notifications, warnings, timeouts, alerts, invites and history. Keeps every user.</span>
      <Button variant="danger" onClick={() => setWipe(true)}><Eraser size={18} />Wipe test data</Button>
    </div>
    <Dialog open={wipe} onClose={() => setWipe(false)} label="Wipe test data"
      actions={<><Button variant="secondary" onClick={() => setWipe(false)}>Cancel</Button><Button variant="danger" loading={busy} disabled={word !== 'WIPE'} onClick={doWipe}>Erase everything</Button></>}>
      <h2 style={{ fontSize: '1.5rem' }}>Erase all test data?</h2>
      <p className="muted" style={{ margin: 0 }}>This cannot be undone. User accounts, roles and face data stay. Everyone's timeouts are lifted and both compartments are marked empty.</p>
      <label className="field"><span>Type WIPE to confirm</span><input className="input" value={word} autoComplete="off" onChange={e => setWord(e.target.value)} /></label>
    </Dialog>
  </section>
}

export function AdminHealth() {
  const { data, err, reload } = useLive<{ items: Health[] }>('/admin/health', ['alert', 'wiped'])
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  useEffect(() => { const t = setInterval(reload, 10000); return () => clearInterval(t) }, [reload])   // device status changes aren't pushed yet
  async function testDiscord() {
    setTesting(true)
    try {
      const r = await api<{ log: string; alert: string }>('/admin/discord/test', { method: 'POST' })
      toast(`Discord log channel: ${DISCORD[r.log] ?? r.log}. Alert channel: ${DISCORD[r.alert] ?? r.alert}.`, r.log !== 'sent' || r.alert !== 'sent')
    } catch (e) { fail(e) } finally { setTesting(false) }
  }
  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Health</h1>
      <span className="row">
        <Button variant="secondary" loading={testing} onClick={testDiscord}><MessageSquare size={18} />Test Discord</Button>
        <Button variant="secondary" loading={busy} onClick={async () => { setBusy(true); await reload(); setBusy(false); toast('Rechecked all components') }}><RefreshCw size={18} />Recheck</Button>
      </span></div>
    {!data ? <Loading err={err} /> : <div className="grid grid-2" style={{ alignItems: 'start' }}>
      {data.items.map(h => {
        const rows = Object.entries(h.detail ?? {}).filter(([k, v]) => !['ts', 'online'].includes(k) && typeof v !== 'object')
        return (
          <section key={h.guide_id} className="card flat" aria-labelledby={`h-${h.guide_id}`}>
            <div className="spread"><span><b id={`h-${h.guide_id}`} style={{ fontSize: '1.15rem' }}>{h.name}</b><br /><span className="small muted">{h.last_seen ? `Last seen ${ago(h.last_seen)}` : 'No message yet'}</span></span><Chip status={healthChip(h.status)} /></div>
            {rows.length > 0 && <ul className="sensor-list">{rows.map(([k, v]) => <li key={k}><span>{k.replace(/_/g, ' ')}</span><span>{String(v)}</span></li>)}</ul>}
            {h.status !== 'ok' && GUIDES[h.guide_id] && <details className="health-card" open><summary><b>Setup guide</b></summary><ol className="guide">{GUIDES[h.guide_id].map(s => <li key={s}>{s}</li>)}</ol></details>}
          </section>
        )
      })}
    </div>}
    <TestTools />
  </>
}

/* ---------- Invites ---------- */
type Invite = { id: number; created_by_name: string | null; created_at: string; expires_at: string; state: string }
export function AdminInvites() {
  const { data, err, reload } = useLive<{ items: Invite[] }>('/admin/invites', ['wiped'])
  const [link, setLink] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  async function create() {
    setBusy(true)
    try { setLink((await api<{ link: string }>('/admin/invites', { method: 'POST' })).link); await reload() } catch (e) { fail(e) } finally { setBusy(false) }
  }
  async function revoke(id: number) {
    try { await api(`/admin/invites/${id}`, { method: 'DELETE' }); toast('Invite revoked'); await reload() } catch (e) { fail(e) }
  }
  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Invites</h1>
      <Button loading={busy} onClick={create}><Link2 size={20} />Create invite</Button></div>
    {link && <div className="card card-green stack">
      <b>New invite link · expires in 24 h</b>
      <div className="row"><code className="input" style={{ flex: 1, display: 'flex', alignItems: 'center', overflowX: 'auto', minWidth: 0 }}>{link}</code>
        <Button variant="secondary" onClick={() => navigator.clipboard?.writeText(link).then(() => toast('Invite link copied'))}><Copy size={18} />Copy</Button></div>
      <span className="small muted">This is the only time the link is shown. If you lose it, revoke the invite and make a new one.</span>
    </div>}
    {!data ? <Loading err={err} /> : data.items.length === 0 ? <Empty pose="shrug" title="No invites yet">Create one and send the link to the person you want to add.</Empty> : (
      <ul className="list card flat" style={{ padding: '0 20px' }}>
        {data.items.map(i => (
          <li key={i.id} className="spread" style={{ padding: '16px 0' }}>
            <span><b>Invite #{i.id}</b><br /><span className="small muted">{ago(i.created_at)} by {i.created_by_name ?? 'someone'}{i.state === 'open' && ` · ${hoursLeft(i.expires_at)} h left`}</span></span>
            <span className="row"><Chip status={inviteChip(i.state)} />{i.state === 'open' && <Button size="s" variant="ghost" onClick={() => revoke(i.id)}>Revoke</Button>}</span>
          </li>
        ))}
      </ul>
    )}
  </>
}

/* ---------- Alerts ---------- */
export function AdminAlerts() {
  const { data, err, reload } = useLive<{ items: Alert[] }>('/admin/alerts', ['alert', 'alert_acked', 'wiped'])
  const [all, setAll] = useState(false)
  const [busy, setBusy] = useState(false)
  async function ack(id: number) {
    try { await api(`/admin/alerts/${id}/ack`, { method: 'POST' }); await reload() } catch (e) { fail(e) }
  }
  async function ackAll() {
    setBusy(true)
    try { const r = await api<{ acked: number }>('/admin/alerts/ack-all', { method: 'POST' }); toast(`Acknowledged ${r.acked} alert${r.acked === 1 ? '' : 's'}`); await reload() } catch (e) { fail(e) } finally { setBusy(false) }
  }
  const shown = (data?.items ?? []).filter(a => all || !a.acked_at)
  const open = (data?.items ?? []).filter(a => !a.acked_at).length
  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Alerts</h1>
      {open > 0 && <Button variant="secondary" loading={busy} onClick={ackAll}><CheckCheck size={18} />Acknowledge all</Button>}</div>
    <div className="tabs" role="group" aria-label="Filter alerts"><button aria-pressed={!all} onClick={() => setAll(false)}>Open</button><button aria-pressed={all} onClick={() => setAll(true)}>All</button></div>
    {!data ? <Loading err={err} /> : shown.length === 0 ? <Empty pose="sleeping" title="All quiet">No open alerts. The vault is napping.</Empty> : (
      <ul className="list card flat" style={{ padding: '0 20px' }}>
        {shown.map(a => (
          <li key={a.id} className="spread" style={{ padding: '16px 0' }}>
            <span><b>{alertLabel(a.type)}</b> <span className="small muted">· {ago(a.created_at)}</span><br /><span className="muted">{[a.door && `Door ${a.door}`, a.detail].filter(Boolean).join('. ')}</span></span>
            <span className="row"><Chip status={a.acked_at ? 'acked' : 'open'} />{!a.acked_at && <Button size="s" variant="secondary" onClick={() => ack(a.id)}>Acknowledge</Button>}</span>
          </li>
        ))}
      </ul>
    )}
  </>
}

/* ---------- Maintenance ---------- */
type MaintLog = { ts: string; type: string; compartment: number | null; order_id: number | null; detail: { door?: string }; by_name: string | null }
const MAINT_FAIL: Record<string, string> = {
  interlock: "Refused: this compartment's other door is open or unlocked. Close it and try again.",
  busy: 'That compartment is in use right now. Try again in a moment.', node_unavailable: 'The locker is not answering.',
}
const MAINT_ORDER: Record<string, string> = {
  removed: ' The parcel is at the front desk now, and its owner was told.',
  stored: ' The parcel was inside: it is stored now, and its owner got the pickup link.',
  not_delivered: ' It was empty: the order stays open for the courier, and its owner was told.',
}
type Latch = { door: string; closed: boolean; locked: boolean | null; ts: string }
/** "IN" / "OUT" tag with the latch's last known state: green locked, amber unlocked, grey no reading. */
function LatchTag({ side, latch }: { side: 'in' | 'out'; latch?: Latch }) {
  const locked = latch?.locked
  const text = locked == null ? 'no reading' : locked ? 'locked' : latch!.closed ? 'unlocked' : 'unlocked, door open'
  const Icon = locked === false ? LockOpen : Lock
  return <span className={`chip ${locked == null ? '' : locked ? 'chip-ok' : 'chip-late'}`} title={`${side === 'in' ? 'Inside' : 'Outside'} door: ${text}${latch ? `, ${ago(latch.ts)}` : ''}`}>
    {side.toUpperCase()}:<Icon size={15} strokeWidth={2.5} aria-label={text} /></span>
}
const doorName = (id?: string | null) => DOORS.find(d => d[0] === id)?.[1] ?? id ?? 'Door'
export function AdminMaintenance() {
  const { data, err } = useLive<{ compartments: Comp[]; doors: Latch[]; log: MaintLog[] }>('/admin/maintenance', ['compartment', 'maint', 'wiped'])
  const [busy, setBusy] = useState('')
  const [free, setFree] = useState<Comp | null>(null)
  useEffect(() => events('/events/admin', {
    maint: d => {
      const door = doorName(d.door)
      const said: Record<string, string> = { unlocked: `${door} is unlocked. It locks again when you close it.`, done: `${door} is closed and locked again.`,
        timeout: `${door} locked again without being opened.`, freed: `Compartment ${d.compartment} is marked free.` }
      if (d.result === 'error') toast(MAINT_FAIL[d.reason] ?? 'The locker could not do that. Try again.', true)
      else toast((said[d.result] ?? d.result) + (MAINT_ORDER[d.order] ?? ''))
    },
  }), [])
  if (!data) return <Loading err={err} />
  async function send(key: string, path: string, body?: unknown) {
    setBusy(key)
    try { await api(path, { method: 'POST', body }); return true } catch (e) { fail(e); return false } finally { setBusy('') }
  }
  return <>
    <div><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Maintenance</h1>
      <p className="muted" style={{ margin: '6px 0 0' }}>Every unlock still waits for the compartment's other door to be closed and locked. A door locks again when it closes, and the scale then settles the order inside: a parcel taken out goes to the front desk, and a Fault's parcel found inside is stored. Every action is logged and the owner is told.</p></div>
    <div className="grid grid-2">
      {data.compartments.map(c => { const v = compartmentView(c.state); return (
        <article key={c.compartment} className="card stack">
          <div className="spread"><h3 style={{ margin: 0 }}>Compartment {c.compartment}</h3>
            <div className="row" style={{ gap: 6 }}><Chip status={v.chip} label={v.label} />
              {(['in', 'out'] as const).map(s => <LatchTag key={s} side={s} latch={data.doors.find(d => d.door === `c${c.compartment}_${s}`)} />)}</div></div>
          <div className="small">{c.order_id ? `Order #${c.order_id}` : 'Empty'} · {kg(c.grams)} · <span className="muted">changed {ago(c.updated_at)}</span></div>
          <div className="row">
            {(['out', 'in'] as const).map(s => { const d = `c${c.compartment}_${s}`; return (
              <Button key={d} size="s" variant="secondary" loading={busy === d} onClick={() => send(d, `/admin/doors/${d}/unlock`)}><LockOpen size={16} />Unlock {s === 'out' ? 'outside' : 'inside'}</Button>) })}
            <Button size="s" variant="danger" disabled={c.state === 'free'} onClick={() => setFree(c)}><Eraser size={16} />Mark as free</Button>
          </div>
        </article>
      ) })}
    </div>
    <section className="card flat">
      <h3 style={{ margin: 0 }}>Maintenance log</h3>
      {data.log.length === 0 ? <p className="muted">Nothing yet.</p> : <ul className="list" style={{ marginTop: 8 }}>{data.log.map((l, i) => (
        <li key={i} style={{ padding: '12px 0' }}><b>{l.type === 'admin.free' ? `Compartment ${l.compartment} marked free` : `${doorName(l.detail?.door)} unlocked`}</b>
          {l.order_id && <span className="muted"> · order #{l.order_id}</span>}<br /><span className="small muted">{ago(l.ts)} by {l.by_name ?? 'an admin'}</span></li>
      ))}</ul>}
    </section>
    <Dialog open={!!free} onClose={() => setFree(null)} label="Mark compartment as free"
      actions={<><Button variant="secondary" onClick={() => setFree(null)}>Cancel</Button>
        {(free?.state === 'fault' && free.order_id ? [[false, 'It was empty'], [true, 'Parcel was inside']] as const : [[false, 'Mark as free']] as const).map(([parcel, l]) => (
          <Button key={l} variant="danger" loading={busy === `free-${parcel}`} onClick={async () => { if (await send(`free-${parcel}`, `/admin/compartments/${free!.compartment}/free`, { parcel })) setFree(null) }}>{l}</Button>))}</>}>
      <h2 style={{ fontSize: '1.5rem' }}>Mark compartment {free?.compartment} as free?</h2>
      <p className="muted" style={{ margin: 0 }}>Do this only once the compartment is really empty: the next courier can be sent to it.{' '}
        {free?.state === 'stored' ? `Order #${free.order_id} is marked as taken out by an admin, and its owner is told to ask the front desk.`
          : free?.state === 'fault' && free.order_id ? `Order #${free.order_id}'s drop-off was never confirmed. Did you find its parcel inside? If so, it goes to the front desk. If it was empty, the order stays open and the courier can try again with the same code. Its owner is told either way.` : ''}</p>
    </Dialog>
  </>
}

/* ---------- Dashboard (the Grafana panels, drawn as inline SVG) ---------- */
type Dash = {
  since: string; history_since: string; bucket_s: number; compartments: Comp[]; alerts: Alert[]
  env_now: { lux: number | null; present: boolean | null; last_present_at: string | null }
  weight: { t: string; compartment: number; grams: number }[]
  doors: { t: string; door: string; state: number; last: number }[]
  env: { t: string; lux: number | null; present: boolean | null }[]
  parcels_per_day: { day: string; parcels: number }[]
  pickup_wait: { ts: string; method: string; wait_minutes: number }[]
  pickup_method: { method: string; pickups: number }[]
  face: { t: string; successful: number; unsuccessful: number; fps: number | null; latency_ms: number | null }[]
  face_stats: { total: number; successful: number; fps: number | null; latency_ms: number | null; latency_p95: number | null }
  history_days: number
  alerts_by_type: { day: string; type: string; alerts: number }[]
}
const RANGES = [['1h', '1 h'], ['6h', '6 h'], ['24h', '24 h'], ['7d', '7 d'], ['30d', '30 d']]
const COMP_COLOUR = ['var(--fire)', 'var(--sky)']
const METHODS: [string, string, string][] = [['face', 'Face', 'var(--green)'], ['link', 'Link', 'var(--sky)'], ['admin', 'Admin', 'var(--ember)']]
const DOOR_STATES: [string, string][] = [['Open', 'var(--danger)'], ['Closed', 'var(--ember)'], ['Locked', 'var(--green)']]   // index = state
const DOORS = [['c1_out', 'C1 outside'], ['c1_in', 'C1 inside'], ['c2_out', 'C2 outside'], ['c2_in', 'C2 inside']]
const ALERT_COLOUR: Record<string, string> = {
  forced_door: 'var(--danger)', door_left_open: 'var(--ember)', tamper: 'var(--muted)', interlock_fault: 'var(--fire)',
  face_failures: 'var(--sky)', bad_codes: 'var(--sky-deep)', no_weight: 'var(--green)', liveness_unavailable: 'var(--ember-deep)',
  after_hours_motion: 'var(--danger-deep)',
}
const FACE_PARTS: [string, string][] = [['Successful', 'var(--green)'], ['No match', 'var(--danger)'], ['Liveness fail', 'var(--ember)']]   // faceSplit order
const faceScore = (v: number | null) => v == null ? '–' : v.toFixed(2)
const DAY = 864e5
const countMax = (m: number) => Math.max(4, Math.ceil(m / 4) * 4)   // quarters stay whole numbers
const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0)
const Legend = ({ items }: { items: [string, string][] }) => <div className="legend">{items.map(([l, c]) => <span key={l}><i style={{ background: c }} />{l}</span>)}</div>
const path = (pts: [number, number][]) => 'M' + pts.map(p => p.join(',')).join('L')
const when = (t: number) => new Date(t).toLocaleString('en', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
const dayName = (t: number) => new Date(t).toLocaleDateString('en', { weekday: 'short', day: 'numeric', month: 'short' })

/** Hover card: a heading, then one row per series - value first, name after, a short key in the series colour. */
type Tip = { head: string; rows: [value: string, name: string, colour?: string][] }
type Hover = (tip: Tip) => { onPointerMove: (e: PEvent) => void; onPointerDown: (e: PEvent) => void; onPointerLeave: (e: PEvent) => void }

/** Positions one hover card inside itself. A mouse hides it on leave; a tap keeps it until a tap elsewhere. */
function TipHost({ children }: { children: (hover: Hover) => ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  const [t, setT] = useState<(Tip & { x: number; y: number; flip: boolean }) | null>(null)
  useEffect(() => {
    if (!t) return
    const away = (e: Event) => { if (!ref.current?.contains(e.target as Node)) setT(null) }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [t])
  const show = (tip: Tip) => (e: PEvent) => {
    const b = ref.current!.getBoundingClientRect(), x = e.clientX - b.left
    setT({ ...tip, x, y: e.clientY - b.top, flip: x > b.width / 2 })
  }
  const hover: Hover = tip => ({ onPointerMove: show(tip), onPointerDown: show(tip), onPointerLeave: e => { if (e.pointerType === 'mouse') setT(null) } })
  return <div ref={ref} className="tip-host">{children(hover)}
    {t && <div className="chart-tip" role="tooltip" style={{ left: t.x, top: t.y, transform: `translate(${t.flip ? 'calc(-100% - 14px)' : '14px'}, -50%)` }}>
      <div className="chart-tip-head">{t.head}</div>
      {t.rows.map(([v, n, c], i) => <div key={i} className="chart-tip-row"><i style={{ background: c ?? 'transparent' }} /><b>{v}</b><span>{n}</span></div>)}
    </div>}</div>
}

/** Invisible full-height columns, one per time bucket: hovering one highlights it and shows its card. */
function Hits({ ts, bucket, max, x, y, tip, hover }: { ts: number[]; bucket: number; max: number; x: (t: number) => number; y: (v: number) => number; tip: (t: number) => Tip; hover: Hover }) {
  return <>{ts.map(t => { const w = Math.max(3, x(t + bucket) - x(t)); return <rect key={t} className="hit" x={x(t) - w / 2} width={w} y={y(max)} height={y(0) - y(max)} {...hover(tip(t))} /> })}</>
}

/** Axes, gridlines and x ticks (default: quarters of a time range); `children` draws with the scales. */
function Chart({ from, to, max, unit = '', w = 500, h = 170, label, ticks, children }: {
  from: number; to: number; max: number; unit?: string; w?: number; h?: number; label: string; ticks?: [number, string][]
  children: (x: (t: number) => number, y: (v: number) => number, hover: Hover) => ReactNode
}) {
  const L = 44, B = 22, T = 6
  const x = (t: number) => L + (w - L) * (t - from) / (to - from), y = (v: number) => h - B - (h - B - T) * v / max
  const xt: [number, string, string][] = ticks ? ticks.map(([t, l]) => [t, l, 'middle'])
    : [0, 1, 2, 3, 4].map(i => { const t = from + (to - from) * i / 4; return [t, i === 4 ? 'now' : tickLabel(t, to - from), ['start', 'middle', 'middle', 'middle', 'end'][i]] })
  return <TipHost>{hover => (
    <svg className="chart" viewBox={`0 0 ${w} ${h}`} role="img" aria-label={label}>
      {[0, 1, 2, 3, 4].map(i => <g key={i}>
        <line x1={L} x2={w} y1={y(max * i / 4)} y2={y(max * i / 4)} stroke="var(--line)" strokeDasharray={i ? '3 4' : undefined} />
        <text x={0} y={y(max * i / 4) + 4}>{Number((max * i / 4).toPrecision(3))}{unit}</text>
      </g>)}
      {xt.map(([t, l, anchor]) => <text key={t} x={x(t)} y={h - 4} textAnchor={anchor}>{l}</text>)}
      {children(x, y, hover)}
    </svg>)}</TipHost>
}

/** Stacked daily bars. `days` maps a day's start (ms) to its stack, bottom first: [value, colour, name]. */
function DayBars({ day0, n, days, label, w = 500 }: { day0: number; n: number; days: Map<number, [number, string, string][]>; label: string; w?: number }) {
  const max = countMax(Math.max(0, ...[...days.values()].map(s => sum(s.map(([v]) => v)))))
  const { start, ticks } = daySlots(day0, n, w)
  return <Chart from={0} to={n} max={max} label={label} w={w} ticks={ticks}>{(x, y, hover) => [...days].map(([d, stack]) => {
    const i = Math.round((d - day0) / DAY)   // whole days from the first slot, whatever the viewer's time zone
    if (i < 0 || i >= n) return null
    let top = 0
    const bw = x(i + 1) - x(i), total = sum(stack.map(([v]) => v))
    const rows: Tip['rows'] = [...stack].reverse().map(([v, c, name]) => [String(v), name, c])
    return <g key={d} className="bar" {...hover({ head: dayName(start(i)), rows: stack.length > 1 ? [...rows, [String(total), 'Total']] : rows })}>
      <rect className="hit" x={x(i)} width={bw} y={y(max)} height={y(0) - y(max)} />
      {stack.map(([v, c], j) => { top += v; return <rect key={j} x={x(i) + bw * .18} width={bw * .64} y={y(top)} height={y(top - v) - y(top)} rx={2} fill={c} /> })}</g>
  })}</Chart>
}

function byDay<T extends { day: string }>(rows: T[], stack: (r: T) => [number, string, string]) {
  const m = new Map<number, [number, string, string][]>()
  for (const r of rows) { const d = Date.parse(r.day); m.set(d, [...(m.get(d) ?? []), stack(r)]) }
  return m
}

export function AdminDashboard() {
  const [range, setRange] = useState('24h')
  const { data, err, reload } = useLive<Dash>(`/admin/dashboard?range=${range}`, ['compartment', 'order', 'alert', 'alert_acked', 'wiped'])
  // ponytail: the pie reads raw rows from the Database tab's endpoint, which returns at most 500; a backend aggregate if attempts outgrow that
  const faceRows = useLive<{ rows: FaceRow[] }>(`/admin/db/face_attempts?range=${range}&limit=500`, ['order', 'alert', 'wiped'])
  const reloadFace = faceRows.reload
  useEffect(() => { const t = setInterval(() => { reload(); reloadFace() }, 30000); return () => clearInterval(t) }, [reload, reloadFace])   // telemetry is not pushed: poll like Grafana did
  if (!data) return <Loading err={err} />
  const now = Date.now(), from = Date.parse(data.since), hFrom = Date.parse(data.history_since), bucket = data.bucket_s * 1000
  const hDays = data.history_days, slots = daySlots(hFrom, hDays, 500), rangeText = RANGES.find(r => r[0] === range)![1]
  const e = data.env_now
  const waits = data.pickup_wait.map(w => w.wait_minutes), wait = median(waits)
  const parcels = sum(data.parcels_per_day.map(p => p.parcels)), pickups = sum(data.pickup_method.map(p => p.pickups))
  const pct = (m: string) => pickups ? Math.round(100 * (data.pickup_method.find(p => p.method === m)?.pickups ?? 0) / pickups) : 0
  const weightMax = niceMax(Math.max(0, ...data.weight.map(w => w.grams)))
  const lux = data.env.filter(r => r.lux != null), luxMax = niceMax(Math.max(0, ...lux.map(r => r.lux!)))
  const waitMax = countMax(Math.max(0, ...waits) / 60)
  // ponytail: numeric aggregates may arrive as strings; one Number() here, and a gap is simply skipped (the line joins its neighbours)
  const num = (v: number | string | null) => v == null ? null : Number(v)
  const fs = data.face_stats, face = data.face.map(f => ({ ...f, t: Math.max(from, Date.parse(f.t)), at: Date.parse(f.t), fps: num(f.fps), ms: num(f.latency_ms) }))
  const faceMax = countMax(Math.max(0, ...face.map(f => Math.max(f.successful, f.unsuccessful))))
  const fmt = (v: number | string | null, d: number) => v == null ? '–' : Number(v).toFixed(d)
  // ponytail: simulated FPS/latency while no reading in the range carries fps (a Pi older than gateway-v0.5.25); delete once the Pi reports
  const sim = !face.some(f => f.fps != null)
  const pipe = sim ? mockPipeline(from, now, bucket).map(p => ({ ...p, at: p.t })) : face
  const pipeAt = new Map(pipe.map(f => [f.t, f]))   // t is clamped to the chart's left edge: time_bucket floors the first bucket to before `since`
  const ms = pipe.map(f => f.ms).filter((v): v is number => v != null)
  const pipeStats = sim ? { fps: sum(pipe.map(f => f.fps!)) / (pipe.length || 1), latency_ms: ms.length ? sum(ms) / ms.length : null, latency_p95: percentile(ms, 0.95) } : fs
  const simNote = sim ? ' (simulated)' : ''
  const lineChart = (key: 'fps' | 'ms', unit: string, name: string, colour: string, d: number) => {
    const pts = pipe.filter(f => f[key] != null), max = niceMax(Math.max(0, ...pts.map(f => f[key]!)))
    return <Chart from={from} to={now} max={max} unit={unit} h={150}
      label={`${name}${simNote}, last ${rangeText}: ${pts.length ? `between ${fmt(Math.min(...pts.map(f => f[key]!)), d)} and ${fmt(Math.max(...pts.map(f => f[key]!)), d)}${unit}` : 'no readings'}.`}>
      {(x, y, hover) => <>
        {pts.length > 0 && <path d={path(pts.map(f => [x(f.t), y(f[key]!)]))} fill="none" stroke={colour} strokeWidth={3} strokeLinejoin="round" strokeLinecap="round" />}
        {pts.map(f => <circle key={f.t} cx={x(f.t)} cy={y(f[key]!)} r={3} fill={colour} />)}
        <Hits ts={pts.map(f => f.t)} bucket={bucket} max={max} x={x} y={y} hover={hover}
          tip={t => ({ head: when(pipeAt.get(t)!.at), rows: [[`${fmt(pipeAt.get(t)![key], d)}${unit}`, name + simNote, colour]] })} /></>}
    </Chart>
  }
  const alertTypes = [...new Set(data.alerts_by_type.map(a => a.type))]
  const weightAt = new Map<number, Record<number, number>>()
  for (const w of data.weight) { const t = Date.parse(w.t); weightAt.set(t, { ...weightAt.get(t), [w.compartment]: w.grams }) }
  const grams = (g?: number) => g == null ? 'no reading' : `${Math.round(g)} g`
  const envAt = new Map(data.env.map(r => [Date.parse(r.t), r]))
  return <>
    <div className="spread">
      <div><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Locker dashboard</h1><p className="muted" style={{ margin: '6px 0 0' }}>Live sensors and history.</p></div>
      <div className="row">
        <span className={`live ${err ? 'off' : ''}`} aria-live="polite"><i aria-hidden="true" />{err ? 'Not updating' : 'Live'}</span>
        <div className="tabs" role="group" aria-label="Time range">{RANGES.map(([r, l]) => <button key={r} aria-pressed={range === r} onClick={() => setRange(r)}>{l}</button>)}</div>
        {/* Backup view if this page breaks. Grafana has its own login and needs the backend's `dashboard` profile. */}
        <a className="btn btn-secondary btn-s" href={`${API}/grafana/`} target="_blank" rel="noreferrer">Open Grafana<span className="sr-only"> (new tab)</span></a>
      </div>
    </div>
    {err && <Banner tone="danger">{err}</Banner>}

    <div className="sec"><h2>Right now</h2><span className="muted small">updates every 30 s and on every locker event</span></div>
    <div className="grid grid-now">
      {data.compartments.map(c => { const v = compartmentView(c.state); return (
        <div key={c.compartment} className="card"><div className="spread"><span className="label">Compartment {c.compartment}</span><Chip status={v.chip} label={v.label} /></div>
          <div className="big">{kg(c.grams)}</div><div className="small muted" style={{ marginTop: 6 }}>{c.order_id ? `Order #${c.order_id}` : 'Empty'} · changed {ago(c.updated_at)}</div></div>
      ) })}
      {/* The time-of-flight sensor only says whether someone is in front of the locker: a yes/no, no distance. */}
      <div className="card"><span className="label">Presence</span>
        <div className="big" style={{ fontSize: '1.7rem' }}>{e.present == null ? 'no reading' : e.present ? 'Someone there' : 'Nobody there'}</div>
        <div className="small muted" style={{ marginTop: 6 }}>{e.last_present_at ? `Last person ${ago(e.last_present_at)}` : 'Nobody seen yet'}</div></div>
      <div className="card"><span className="label">Light</span>
        <div className="big">{e.lux == null ? 'no reading' : `${Math.round(e.lux)} lx`}</div>
        <div className="small muted" style={{ marginTop: 6 }}>at the locker</div></div>
    </div>
    <div className="grid grid-2">
      <section className="card span-all"><div className="spread"><h3 style={{ margin: 0 }}>Load cells</h3><Legend items={[['Compartment 1', COMP_COLOUR[0]], ['Compartment 2', COMP_COLOUR[1]]]} /></div>
        <Chart from={from} to={now} max={weightMax} unit=" g" w={1000} h={200}
          label={`Load cells, last ${rangeText}${range.endsWith('d') ? ', per-minute averages' : ''}. Now: ${data.compartments.map(c => `compartment ${c.compartment} ${kg(c.grams)}`).join(', ')}.`}>
          {(x, y, hover) => <>{[1, 2].map(n => {
            const pts = data.weight.filter(w => w.compartment === n).map(w => [x(Date.parse(w.t)), y(w.grams)] as [number, number])
            if (!pts.length) return null
            return <g key={n}><path d={`${path(pts)}L${pts[pts.length - 1][0]},${y(0)}L${pts[0][0]},${y(0)}Z`} fill={COMP_COLOUR[n - 1]} opacity={.12} />
              <path d={path(pts)} fill="none" stroke={COMP_COLOUR[n - 1]} strokeWidth={3} strokeLinejoin="round" strokeLinecap="round" /></g>
          })}
            <Hits ts={[...weightAt.keys()]} bucket={bucket} max={weightMax} x={x} y={y} hover={hover}
              tip={t => ({ head: when(t), rows: [1, 2].map(n => [grams(weightAt.get(t)?.[n]), `Compartment ${n}`, COMP_COLOUR[n - 1]] as [string, string, string]) })} /></>}
        </Chart></section>
      <section className="card"><h3 style={{ margin: 0 }}>Door states</h3><Legend items={[...DOOR_STATES].reverse()} />
        <TipHost>{hover => <div className="timeline">
          {DOORS.map(([id, name]) => {
            const rows = data.doors.filter(d => d.door === id), runs = doorRuns(rows, bucket, from, now)
            const opens = runs.filter(r => r.state === 0).length
            return <Fragment key={id}><span>{name}</span>
              <div className="hbar" role="img" aria-label={`${name}: ${rows.length ? `opened ${opens} time${opens === 1 ? '' : 's'}, now ${DOOR_STATES[rows[rows.length - 1].last][0].toLowerCase()}` : 'no data'}`}>
                {runs.map(r => <i key={r.from} style={{ flex: r.to - r.from, background: r.state == null ? 'transparent' : DOOR_STATES[r.state][1] }}
                  {...hover({ head: name, rows: [[r.state == null ? 'No data' : DOOR_STATES[r.state][0], `${tickLabel(r.from, now - from)} – ${tickLabel(r.to, now - from)}`, r.state == null ? undefined : DOOR_STATES[r.state][1]]] })} />)}
              </div></Fragment>
          })}
          <span /><div className="spread small muted"><span>{rangeText} ago</span><span>now</span></div>
        </div>}</TipHost></section>
      <section className="card"><div className="spread"><h3 style={{ margin: 0 }}>Presence and light</h3><Legend items={[['Light', 'var(--ember)'], ['Person there', 'var(--sky)']]} /></div>
        <Chart from={from} to={now} max={luxMax} unit=" lx"
          label={`Light, last ${rangeText}: ${lux.length ? `between ${Math.round(Math.min(...lux.map(r => r.lux!)))} and ${Math.round(Math.max(...lux.map(r => r.lux!)))} lx` : 'no readings'}. Someone was there in ${data.env.filter(r => r.present).length} of ${data.env.length} intervals.`}>
          {(x, y, hover) => <>
            {data.env.filter(r => r.present).map(r => { const t = Date.parse(r.t); return <rect key={r.t} x={x(t)} width={Math.max(2, x(t + bucket) - x(t))} y={y(luxMax)} height={y(0) - y(luxMax)} fill="var(--sky)" opacity={.3} /> })}
            {lux.length > 0 && <path d={path(lux.map(r => [x(Date.parse(r.t)), y(r.lux!)]))} fill="none" stroke="var(--ember)" strokeWidth={3} strokeLinejoin="round" strokeLinecap="round" />}
            <Hits ts={[...envAt.keys()]} bucket={bucket} max={luxMax} x={x} y={y} hover={hover}
              tip={t => { const r = envAt.get(t)!; return { head: when(t), rows: [[r.lux == null ? 'no reading' : `${Math.round(r.lux)} lx`, 'Light', 'var(--ember)'], [r.present ? 'Someone there' : 'Nobody there', 'Presence', 'var(--sky)']] } }} />
          </>}
        </Chart></section>
      <section className="card span-all"><div className="spread"><h3 style={{ margin: 0 }}>Latest alerts</h3><Link to="/admin/alerts">See all</Link></div>
        {data.alerts.length === 0 ? <p className="muted">No alerts yet.</p> : <ul className="list" style={{ marginTop: 8 }}>{data.alerts.map(a => (
          <li key={a.id} className="spread" style={{ padding: '10px 0' }}><span><b>{alertLabel(a.type)}</b> <span className="muted small">· {[a.door && `door ${a.door}`, ago(a.created_at)].filter(Boolean).join(' · ')}</span></span><Chip status={a.acked_at ? 'acked' : 'open'} /></li>
        ))}</ul>}</section>
    </div>

    <div className="sec"><h2>Face recognition</h2><span className="muted small">last {rangeText}</span></div>
    <div className="grid grid-3">
      <div className="card"><span className="label">Attempts</span><div className="big">{fs.total}</div><div className="small muted">{fs.total ? `${successRate(fs.successful, fs.total)}% successful` : 'none yet'}</div></div>
      <div className="card"><span className="label">Pipeline FPS</span><div className="big">{fmt(pipeStats.fps, 1)}</div><div className="small muted">average{simNote}</div></div>
      <div className="card"><span className="label">Latency</span><div className="big">{pipeStats.latency_ms == null ? '–' : `${Math.round(Number(pipeStats.latency_ms))} ms`}</div><div className="small muted">{pipeStats.latency_p95 == null ? 'average' : `p95 ${Math.round(Number(pipeStats.latency_p95))} ms`}{simNote}</div></div>
    </div>
    <div className="grid grid-2">
      <section className="card span-all"><div className="spread"><h3 style={{ margin: 0 }}>Face attempts</h3><Legend items={[['Successful', 'var(--green)'], ['Unsuccessful', 'var(--danger)']]} /></div>
        <Chart from={from} to={now} max={faceMax} w={1000} h={200}
          label={`Face attempts, last ${rangeText}: ${fs.successful} successful, ${fs.total - fs.successful} unsuccessful.`}>
          {(x, y, hover) => face.map(f => { const bw = Math.max(4, x(Math.min(now, f.at + bucket)) - x(f.t)), hw = bw * .4
            return <g key={f.t} className="bar" {...hover({ head: when(f.at), rows: [[String(f.successful), 'Successful', 'var(--green)'], [String(f.unsuccessful), 'Unsuccessful', 'var(--danger)']] })}>
              <rect className="hit" x={x(f.t)} width={bw} y={y(faceMax)} height={y(0) - y(faceMax)} />
              <rect x={x(f.t) + bw * .1} width={hw} y={y(f.successful)} height={y(0) - y(f.successful)} rx={2} fill="var(--green)" />
              <rect x={x(f.t) + bw * .5} width={hw} y={y(f.unsuccessful)} height={y(0) - y(f.unsuccessful)} rx={2} fill="var(--danger)" /></g> })}
        </Chart></section>
      <section className="card span-all"><div className="spread"><h3 style={{ margin: 0 }}>Face attempt outcomes</h3><Legend items={FACE_PARTS} /></div>
        {!faceRows.data ? <Loading err={faceRows.err} /> : (() => {
          const rows = faceRows.data.rows, parts = faceSplit(rows), n = rows.length
          const pct = (k: number) => Math.round(100 * parts[k].n / n)
          if (!n) return <p className="muted">No face attempts in the last {rangeText}.</p>
          let at = 0
          return <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 28, marginTop: 14 }}>
            <TipHost>{hover => <svg viewBox="0 0 100 100" width={180} height={180} role="img"
              aria-label={`Face attempt outcomes, ${n === 500 ? 'latest 500 attempts' : `last ${rangeText}`}: ${FACE_PARTS.map(([l], k) => `${l.toLowerCase()} ${parts[k].n}`).join(', ')}.`}>
              {/* A pie from three dashed circles: radius 25 with a 50-wide stroke fills the disc; pathLength 100 makes the dashes percentages. */}
              <g transform="rotate(-90 50 50)">{FACE_PARTS.map(([l, c], k) => { const p = 100 * parts[k].n / n, off = at; at += p
                return p > 0 && <circle key={l} cx={50} cy={50} r={25} fill="none" stroke={c} strokeWidth={50} pathLength={100} strokeDasharray={`${p} ${100 - p}`} strokeDashoffset={-off}
                  {...hover({ head: l, rows: [[String(parts[k].n), `attempts (${pct(k)}%)`, c], [faceScore(parts[k].score), 'average match score'], [faceScore(parts[k].liveness), 'average liveness score']] })} /> })}</g>
            </svg>}</TipHost>
            <div className="grid grid-3" style={{ flex: 1, minWidth: 240 }}>{FACE_PARTS.map(([l, c], k) => (
              <div key={l}><Legend items={[[l, c]]} /><div className="big" style={{ fontSize: '1.6rem', marginTop: 4 }}>{parts[k].n} <span className="small muted">{pct(k)}%</span></div>
                <div className="small muted">match {faceScore(parts[k].score)} · liveness {faceScore(parts[k].liveness)}</div></div>))}</div>
          </div>
        })()}</section>
      <section className="card"><h3 style={{ margin: 0 }}>Pipeline FPS{simNote}</h3>{lineChart('fps', '', 'FPS', 'var(--sky)', 1)}</section>
      <section className="card"><h3 style={{ margin: 0 }}>Latency{simNote}</h3>{lineChart('ms', ' ms', 'Latency', 'var(--ember)', 0)}</section>
    </div>

    <div className="sec"><h2>History</h2><span className="muted small">last {hDays} days</span></div>
    <div className="grid grid-3">
      <div className="card"><span className="label">Parcels</span><div className="big">{parcels}</div><div className="small muted">about {Math.round(parcels / hDays * 10) / 10} a day</div></div>
      <div className="card"><span className="label">Median wait</span><div className="big">{wait == null ? '–' : duration(wait)}</div><div className="small muted">from stored to picked up</div></div>
      <div className="card"><span className="label">Picked up by face</span><div className="big">{pickups ? `${pct('face')}%` : '–'}</div><div className="small muted">the rest by link or admin</div></div>
    </div>
    <div className="grid grid-2">
      <section className="card"><h3 style={{ margin: 0 }}>Parcels per day</h3>
        <DayBars day0={hFrom} n={hDays} days={byDay(data.parcels_per_day, p => [p.parcels, 'var(--fire)', 'Parcels'])}
          label={`${parcels} parcels stored in the last ${hDays} days, at most ${Math.max(0, ...data.parcels_per_day.map(p => p.parcels))} in one day.`} /></section>
      <section className="card"><div className="spread"><h3 style={{ margin: 0 }}>Pickup wait</h3><Legend items={METHODS.map(([, l, c]) => [l, c])} /></div>
        <Chart from={0} to={hDays} ticks={slots.ticks} max={waitMax} unit=" h" label={`${waits.length} pickups, median wait ${wait == null ? 'none' : duration(wait)}, longest ${waits.length ? duration(Math.max(...waits)) : 'none'}.`}>
          {(x, y, hover) => data.pickup_wait.map((w, i) => { const m = METHODS.find(m => m[0] === w.method), t = Date.parse(w.ts)
            // the transparent stroke widens the hit area to about 24 px around the 9 px dot
            return <circle key={i} cx={x(slots.at(t))} cy={y(w.wait_minutes / 60)} r={4.5} opacity={.85} fill={m?.[2] ?? 'var(--muted)'} stroke="transparent" strokeWidth={15}
              {...hover({ head: when(t), rows: [[duration(w.wait_minutes), `waited, picked up by ${(m?.[1] ?? w.method).toLowerCase()}`, m?.[2]]] })} /> })}
        </Chart></section>
      <section className="card"><h3 style={{ margin: 0 }}>Pickup method</h3>
        {pickups === 0 ? <p className="muted">No pickups yet.</p> : <>
          <TipHost>{hover => <div className="hbar" style={{ height: 28, marginTop: 22, borderRadius: 9 }} aria-hidden="true">{METHODS.map(([m, l, c]) => <i key={m} style={{ flex: pct(m), background: c }}
            {...hover({ head: 'Pickup method', rows: [[`${pct(m)}%`, `${l}, ${data.pickup_method.find(p => p.method === m)?.pickups ?? 0} pickups`, c]] })} />)}</div>}</TipHost>
          <div className="grid grid-3" style={{ marginTop: 18 }}>{METHODS.map(([m, l, c]) => (
            <div key={m}><Legend items={[[l, c]]} /><div className="big" style={{ fontSize: '1.6rem', marginTop: 4 }}>{pct(m)}%</div>
              <div className="small muted">{data.pickup_method.find(p => p.method === m)?.pickups ?? 0} pickups</div></div>))}</div>
        </>}</section>
      <section className="card span-all"><div className="spread"><h3 style={{ margin: 0 }}>Alerts by type</h3><Legend items={alertTypes.map(t => [alertLabel(t), ALERT_COLOUR[t] ?? 'var(--muted)'])} /></div>
        <DayBars w={1000} day0={hFrom} n={hDays} days={byDay(data.alerts_by_type, a => [a.alerts, ALERT_COLOUR[a.type] ?? 'var(--muted)', alertLabel(a.type)])}
          label={alertTypes.length ? `Alerts in the last ${hDays} days: ${alertTypes.map(t => `${alertLabel(t)} ${sum(data.alerts_by_type.filter(a => a.type === t).map(a => a.alerts))}`).join(', ')}.` : `No alerts in the last ${hDays} days.`} /></section>
    </div>
  </>
}

type DbTable = { name: string; chunks: number; bytes: number; rows: number | null; retention: string | null; latest: string | null }
type DbRows = { table: string; range: string; columns: string[]; rows: Record<string, unknown>[] }

export function AdminDatabase() {
  const [range, setRange] = useState('24h'), [table, setTable] = useState('face_attempts')
  const info = useLive<{ hypertables: DbTable[]; aggregates: { view_name: string }[] }>('/admin/db')
  const rows = useLive<DbRows>(`/admin/db/${table}?range=${range}&limit=100`)
  const reloadInfo = info.reload, reloadRows = rows.reload
  useEffect(() => { const t = setInterval(() => { reloadInfo(); reloadRows() }, 30000); return () => clearInterval(t) }, [reloadInfo, reloadRows])   // not pushed: poll
  if (!info.data) return <Loading err={info.err} />
  const r = rows.data
  return <>
    <div className="spread">
      <div><h1 style={{ fontSize: '2.4rem', margin: 0 }}>TimescaleDB</h1><p className="muted" style={{ margin: '6px 0 0' }}>The hypertables behind the dashboard, newest rows first.</p></div>
      <div className="tabs" role="group" aria-label="Time range">{RANGES.map(([k, l]) => <button key={k} aria-pressed={range === k} onClick={() => setRange(k)}>{l}</button>)}</div>
    </div>
    {info.err && <Banner tone="danger">{info.err}</Banner>}
    <div className="grid" role="group" aria-label="Hypertable" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(210px, 1fr))' }}>
      {info.data.hypertables.map(h => <button key={h.name} className="card flat link" aria-pressed={table === h.name} onClick={() => setTable(h.name)}
        style={{ textAlign: 'left', font: 'inherit', cursor: 'pointer', ...(table === h.name ? { borderColor: 'var(--fire)', background: 'var(--fire-soft)' } : {}) }}>
        <b>{h.name}</b>
        <div className="muted">{h.rows?.toLocaleString() ?? '?'} rows · {bytesLabel(h.bytes)} · {h.chunks} chunk{h.chunks === 1 ? '' : 's'}</div>
        <div className="muted">Keeps {h.retention ?? 'forever'} · {h.latest ? `latest ${ago(h.latest)}` : 'no rows yet'}</div>
      </button>)}
    </div>
    {info.data.aggregates.length > 0 && <p className="muted">Continuous aggregates: {info.data.aggregates.map(a => a.view_name).join(', ')}</p>}
    <section className="card flat">
      <h2 style={{ marginTop: 0 }}>{table}</h2>
      {rows.err && <Banner tone="danger">{rows.err}</Banner>}
      {!r || r.table !== table || r.range !== range ? (!rows.err && <p className="muted" aria-live="polite">Loading…</p>) : r.rows.length === 0 ? <p className="muted" aria-live="polite">No rows in the last {RANGES.find(x => x[0] === range)![1]}.</p> :
        <div className="table-wrap" tabIndex={0} role="region" aria-label={`${table} rows`}>
          <table>
            <thead><tr>{r.columns.map(c => <th key={c} scope="col">{c}</th>)}</tr></thead>
            <tbody>{r.rows.map((row, i) => <tr key={i}>{r.columns.map(c => <td key={c}>{cellText(row[c])}</td>)}</tr>)}</tbody>
          </table>
        </div>}
    </section>
  </>
}
