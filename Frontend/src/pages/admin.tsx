import { useCallback, useEffect, useRef, useState, type MouseEvent } from 'react'
import { Link, NavLink, Outlet } from 'react-router-dom'
import { Activity, AlertTriangle, Clock, Copy, Eraser, LayoutGrid, Link2, MessageSquare, Package, RefreshCw, ScanFace, Users } from 'lucide-react'
import { API, api, events, useMe, useMode } from '../api'
import { Broc, Locker, type DoorState } from '../art'
import { Banner, Button, Chip, Dialog, Dots, Empty, toast } from '../ui'
import { ago, alertLabel, compartmentView, healthChip, hoursLeft, inviteChip, kg, personName, untilLabel, type Person } from '../status'

type Role = 'superadmin' | 'admin' | 'recipient'
type Alert = { id: number; type: string; door: string | null; detail: string | null; created_at: string; acked_at: string | null }
type Health = { name: string; status: 'ok' | 'degraded' | 'down'; last_seen: string | null; detail: Record<string, unknown>; guide_id: string }

const COLOURS = ['#F0BE55', '#3E95D1', '#62B043', '#E8834F', '#C9C1B5']
const fail = (e: unknown) => toast(e instanceof Error ? e.message : 'Something went wrong', true)

/** Fetch `path`, and fetch it again when the backend pushes one of the `on` events (or after a reconnect). */
function useLive<T>(path: string, on: string[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const load = useCallback(() => api<T>(path).then(d => { setData(d); setErr(null) }, e => setErr(e.message)), [path])
  useEffect(() => { load(); return events('/events/admin', Object.fromEntries(on.map(k => [k, load])), load) }, [load]) // eslint-disable-line react-hooks/exhaustive-deps
  return { data, err, reload: load }
}
const Loading = ({ err }: { err: string | null }) => err ? <Banner tone="danger">{err}</Banner> : <p className="muted" aria-live="polite">Loading…</p>

const SIDE: [string, string, typeof Users][] = [
  ['/admin', 'Overview', LayoutGrid], ['/admin/users', 'Users', Users], ['/admin/overdue', 'Overdue', Clock],
  ['/admin/alerts', 'Alerts', AlertTriangle], ['/admin/invites', 'Invites', Link2], ['/admin/health', 'Health', Activity],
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
    <div className="spread"><h1 style={{ fontSize: '2.4rem' }}>Locker overview</h1><a href={`${API}/grafana/`} target="_blank" rel="noreferrer">Open dashboard</a></div>
    <div className="grid grid-2">
      {data.compartments.map((c, i) => (
        <article key={c.compartment} className="card row" style={{ alignItems: 'center', flexWrap: 'nowrap', gap: 20 }}>
          <Locker doors={doors} highlight={c.compartment as 1 | 2} parcels={parcels} size={52} />
          <div className="stack" style={{ minWidth: 0 }}>
            <div className="row"><h3 style={{ margin: 0 }}>Compartment {c.compartment}</h3><Chip status={views[i].chip} label={views[i].label} /></div>
            <div className="small"><b>{c.order_id ? `Order #${c.order_id}` : 'Empty'}</b><br />{kg(c.grams)}<br /><span className="muted">Changed {ago(c.updated_at)}</span></div>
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
  node: ['Check the sensor node has power and Wi-Fi.', 'Check its broker login (user node) and that it reaches port 8883.', 'Press the reset button on the ESP32.'],
  gateway: ['Check the Raspberry Pi has power and network.', 'Check the service: systemctl status gateway.', 'Check its broker login and TLS certificate.', 'Restart it: sudo systemctl restart gateway.'],
  camera: ['Check the camera ribbon cable at both ends.', 'Check that the camera is detected on the Pi.', 'Restart the gateway service.', 'Press Recheck.'],
  liveness_service: ['Check the liveness service address in the gateway settings.', 'Check the Pi can reach it.', 'Until it answers, face pickup is refused for safety. The pickup link still works.'],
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
  async function ack(id: number) {
    try { await api(`/admin/alerts/${id}/ack`, { method: 'POST' }); await reload() } catch (e) { fail(e) }
  }
  const shown = (data?.items ?? []).filter(a => all || !a.acked_at)
  return <>
    <h1 style={{ fontSize: '2.4rem' }}>Alerts</h1>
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
