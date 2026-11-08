import { useEffect, useState, type MouseEvent } from 'react'
import { Link, NavLink, Outlet } from 'react-router-dom'
import { Activity, AlertTriangle, Clock, Copy, LayoutGrid, Link2, MessageSquare, Package, RefreshCw, ScanFace, Users } from 'lucide-react'
import { api } from '../api'
import { Broc, Locker } from '../art'
import { Banner, Button, Chip, Dialog, Dots, Empty, toast, wait } from '../ui'
import { alerts as ALERTS, health, healthStrip, invites as INVITES, me, overdue, users as USERS, type Level, type Role } from '../mock'

const SIDE: [string, string, typeof Users][] = [
  ['/admin', 'Overview', LayoutGrid], ['/admin/users', 'Users', Users], ['/admin/overdue', 'Overdue', Clock],
  ['/admin/alerts', 'Alerts', AlertTriangle], ['/admin/invites', 'Invites', Link2], ['/admin/health', 'Health', Activity],
]
export function AdminLayout() {
  return (
    <div className="wrap page admin">
      <nav className="side" aria-label="Admin">{SIDE.map(([to, l, I]) => <NavLink key={to} to={to} end><I size={20} />{l}</NavLink>)}</nav>
      <div className="stack" style={{ minWidth: 0 }}>
        <Banner>Preview: the backend's admin endpoints exist, but these pages aren't connected to them yet, so they show sample data. The Discord test on Health is live.</Banner>
        <Outlet />
      </div>
    </div>
  )
}

/* ---------- Overview ---------- */
export function AdminOverview() {
  const bays = [
    { n: 1, chip: <Chip status="stored" />, order: 'A-1042 · Grab', weight: '0.84 kg', doors: 'Outside closed · Inside closed' },
    { n: 2, chip: <Chip status="overdue" />, order: 'A-0988 · Lazada', weight: '1.20 kg', doors: 'Outside closed · Inside open', warn: true },
  ]
  return <>
    <h1 style={{ fontSize: '2.4rem' }}>Locker overview</h1>
    <div className="grid grid-2">
      {bays.map(b => (
        <article key={b.n} className="card row" style={{ alignItems: 'center', flexWrap: 'nowrap', gap: 20 }}>
          <Locker doors={b.n === 1 ? ['closed', 'closed'] : ['closed', 'in']} highlight={b.n as 1 | 2} parcels={[true, true]} size={52} />
          <div className="stack" style={{ minWidth: 0 }}>
            <div className="row"><h3 style={{ margin: 0 }}>Compartment {b.n}</h3>{b.chip}</div>
            <div className="small"><b>{b.order}</b><br />{b.weight}<br /><span className={b.warn ? 'error-text' : 'muted'}>{b.doors}</span></div>
          </div>
        </article>
      ))}
    </div>
    <div className="grid grid-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
      {[['Waiting', 1, ''], ['Late', 1, 'var(--ember)'], ['Overdue', 2, 'var(--danger)'], ['Open alerts', 2, 'var(--danger)']].map(([l, n, c]) => (
        <div key={l} className="card flat stat"><span className="muted small" style={{ fontWeight: 800 }}>{l}</span><b style={{ textDecoration: c ? `underline 6px ${c}` : undefined, textUnderlineOffset: 6 }}>{n}</b></div>
      ))}
    </div>
    <div className="grid grid-2">
      <section className="card flat">
        <div className="spread"><h3 style={{ margin: 0 }}>Latest alerts</h3><Link to="/admin/alerts">See all</Link></div>
        <ul className="list" style={{ marginTop: 8 }}>{ALERTS.slice(0, 3).map(a => <li key={a.id} className="spread" style={{ padding: '12px 0' }}><span><b>{a.type}</b><br /><span className="small muted">{a.time}</span></span><Chip status={a.status} /></li>)}</ul>
      </section>
      <section className="card flat">
        <div className="spread"><h3 style={{ margin: 0 }}>Devices</h3><Link to="/admin/health">Health</Link></div>
        <div className="row" style={{ marginTop: 16 }}>{health.map(h => <Chip key={h.id} status={h.status} label={h.name} />)}</div>
      </section>
    </div>
  </>
}

/* ---------- Users ---------- */
export function AdminUsers() {
  const [enrol, setEnrol] = useState<string | null>(null)
  const [shots, setShots] = useState(0)
  const [ban, setBan] = useState<string | null>(null)
  const [users, setUsers] = useState(USERS)
  const [roleChange, setRoleChange] = useState<{ id: number; name: string; to: Role } | null>(null)
  const canDemote = me.role === 'superadmin'
  // Manage opens a small menu above its button (below it when there is no room above).
  const [manage, setManage] = useState<{ id: number; x: number; y: number; up: boolean } | null>(null)
  const m = users.find(u => u.id === manage?.id)
  const close = () => setManage(null)
  function openManage(id: number, e: MouseEvent<HTMLButtonElement>) {
    if (manage?.id === id) return close()
    const r = e.currentTarget.getBoundingClientRect(), up = r.top > 300
    setManage({ id, x: window.innerWidth - r.right, y: up ? window.innerHeight - r.top + 8 : r.bottom + 8, up })
  }
  useEffect(() => {
    if (!manage) return
    const off = (e: Event) => { if (!(e.target as Element).closest('.menu-pop, .manage-btn')) close() }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') close() }
    document.addEventListener('pointerdown', off); document.addEventListener('keydown', esc)
    window.addEventListener('scroll', close, true); window.addEventListener('resize', close)
    return () => {
      document.removeEventListener('pointerdown', off); document.removeEventListener('keydown', esc)
      window.removeEventListener('scroll', close, true); window.removeEventListener('resize', close)
    }
  }, [manage])
  async function startEnrol(name: string) {
    setEnrol(name); setShots(0)
    // ponytail: fake Pi camera progress; real progress arrives over the admin SSE stream.
    for (let i = 1; i <= 5; i++) { await wait(900); setShots(i) }
  }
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
                <td><div className="row" style={{ flexWrap: 'nowrap' }}><span className="avatar" style={{ background: u.colour }}>{u.name[0]}</span><span><b>{u.name}</b><br /><span className="small muted" style={{ textTransform: 'capitalize' }}>{u.role}</span></span></div></td>
                <td>{u.banned ? <Chip status="banned" label={`Banned ${u.banned}`} /> : <Chip status="active" />}</td>
                <td>{u.face ? 'Yes' : <Button size="s" variant="secondary" onClick={() => startEnrol(u.name)}><ScanFace size={16} />Enrol</Button>}</td>
                <td className="num">{u.waiting}</td>
                <td className="num">{u.late}</td>
                <td className={`num ${u.overdue ? 'hot' : ''}`}>{u.overdue}</td>
                <td className="num">{u.warnings}</td>
                <td>
                  {/* Admins act on recipients only; the superadmin can also warn and demote admins; nobody acts on the superadmin. */}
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
    <Dialog open={!!enrol} onClose={() => setEnrol(null)} label="Enrol face at the locker"
      actions={<Button variant={shots >= 5 ? 'primary' : 'secondary'} onClick={() => setEnrol(null)}>{shots >= 5 ? 'Done' : 'Cancel'}</Button>}>
      <div className="stack" style={{ textAlign: 'center' }}>
        {shots >= 5 ? <Broc pose="celebrate" size={130} className="wobble" style={{ margin: '0 auto' }} /> : <ScanFace size={72} style={{ margin: '0 auto' }} />}
        <h2 style={{ fontSize: '1.5rem' }}>{shots >= 5 ? `${enrol} is enrolled` : `Enrolling ${enrol} at the locker`}</h2>
        <p className="muted" aria-live="polite">{shots >= 5 ? 'Face pickup is ready for them.' : `Ask them to face the inside camera. ${shots} of 5 · ${['Move closer', 'Hold still', 'Turn a little left', 'Turn a little right', 'Almost there'][shots]}`}</p>
        <Dots total={5} now={shots} />
        <p className="small muted">No images are shown or stored in the browser.</p>
      </div>
    </Dialog>
    <Dialog open={!!ban} onClose={() => setBan(null)} label="Ban user"
      actions={<><Button variant="secondary" onClick={() => setBan(null)}>Cancel</Button><Button variant="danger" onClick={() => { toast(`${ban} banned`); setBan(null) }}>Ban user</Button></>}>
      <div className="row" style={{ flexWrap: 'nowrap', gap: 16 }}>
        <Broc pose="bouncer" size={96} />
        <div><h2 style={{ fontSize: '1.5rem' }}>Ban {ban}</h2>
          <p className="muted" style={{ margin: 0 }}>They can still collect waiting parcels but cannot create orders.</p></div>
      </div>
      <div className="stack">
        <label className="field"><span>Hours</span><input className="input" type="number" min={1} defaultValue={24} /></label>
        <label className="field"><span>Reason <span className="muted">(optional)</span></span><input className="input" /></label>
      </div>
    </Dialog>
    {m && manage && <div className="dropdown menu-pop" role="menu" aria-label={`Manage ${m.name}`}
      style={{ position: 'fixed', right: manage.x, [manage.up ? 'bottom' : 'top']: manage.y, transformOrigin: manage.up ? 'bottom right' : 'top right' }}>
      <div className="menu-head"><b>{m.name}</b><span className="small muted" style={{ textTransform: 'capitalize' }}>{m.role}{m.banned && ` · banned ${m.banned}`}</span></div>
      {m.role === 'admin'
        ? <button role="menuitem" autoFocus onClick={() => { close(); setRoleChange({ id: m.id, name: m.name, to: 'recipient' }) }}>Remove admin</button>
        : <button role="menuitem" autoFocus onClick={() => { close(); setRoleChange({ id: m.id, name: m.name, to: 'admin' }) }}>Make admin</button>}
      <button role="menuitem" onClick={() => { close(); toast(`Warning sent to ${m.name}`) }}>Send a warning</button>
      {m.role !== 'admin' && <>
        <button role="menuitem" onClick={() => { close(); m.banned ? toast(`Ban lifted for ${m.name}`) : setBan(m.name) }}>{m.banned ? 'Lift ban' : 'Ban from the locker'}</button>
        <button role="menuitem" className="danger" disabled={m.waiting > 0} title={m.waiting > 0 ? 'A parcel is still waiting for them' : undefined}
          onClick={() => { close(); toast(`${m.name} deleted`) }}>Delete user{m.waiting > 0 && <span className="small muted"> · parcel waiting</span>}</button>
      </>}
    </div>}
    <Dialog open={!!roleChange} onClose={() => setRoleChange(null)} label="Change role"
      actions={<><Button variant="secondary" onClick={() => setRoleChange(null)}>Cancel</Button>
        <Button onClick={() => { const r = roleChange!; setUsers(l => l.map(x => x.id === r.id ? { ...x, role: r.to } : x)); toast(`${r.name} is now ${r.to === 'admin' ? 'an admin' : 'a recipient'}`); setRoleChange(null) }}>
          {roleChange?.to === 'admin' ? 'Make admin' : 'Remove admin'}</Button></>}>
      <h2 style={{ fontSize: '1.5rem' }}>{roleChange?.to === 'admin' ? `Make ${roleChange?.name} an admin?` : `Remove ${roleChange?.name} as admin?`}</h2>
      <p className="muted" style={{ margin: 0 }}>{roleChange?.to === 'admin'
        ? 'Admins can see every order, take out parcels, enrol faces, warn and ban recipients.'
        : 'They keep their account and parcels but lose the admin pages.'}</p>
    </Dialog>
  </>
}

/* ---------- Overdue ---------- */
export function AdminOverdue() {
  const [take, setTake] = useState<(typeof overdue)[number] | null>(null)
  const [stage, setStage] = useState<'ask' | 'busy' | 'done'>('ask')
  async function takeOut() { setStage('busy'); await wait(1400); setStage('done') }
  return <>
    <h1 style={{ fontSize: '2.4rem' }}>Overdue parcels</h1>
    {overdue.length === 0 ? <Empty pose="sip" title="Nothing overdue">Every plate got picked up.</Empty> : overdue.map(o => (
      <article key={o.id} className="card spread">
        <div className="row"><Package size={28} /><div><b>{o.user}</b> · {o.app} · Compartment {o.bay}<div className="small muted">{o.id}</div></div></div>
        <div className="row"><Chip status="overdue" label={`Waiting ${o.hours} h`} />
          <Button size="s" variant="secondary" onClick={() => toast(`Warning sent to ${o.user}`)}>Warn</Button>
          <Button size="s" variant="danger" onClick={() => { setTake(o); setStage('ask') }}>Take out</Button></div>
      </article>
    ))}
    <Dialog open={!!take} onClose={() => setTake(null)} label="Take out parcel"
      actions={stage === 'done' ? <Button onClick={() => setTake(null)}>Done</Button> : <><Button variant="secondary" onClick={() => setTake(null)}>Cancel</Button><Button variant="danger" loading={stage === 'busy'} onClick={takeOut}>Open inside door</Button></>}>
      {take && <div className="stack" style={{ textAlign: 'center' }}>
        <Locker doors={[take.bay === 1 && stage === 'done' ? 'in' : 'closed', take.bay === 2 && stage === 'done' ? 'in' : 'closed']} highlight={take.bay as 1 | 2} parcels={[true, true]} size={80} />
        <h2 style={{ fontSize: '1.5rem' }}>{stage === 'done' ? `Compartment ${take.bay} is open` : `Take out ${take.user}'s parcel?`}</h2>
        <p className="muted">{stage === 'done' ? 'Take the parcel to the front desk and close the door.' : `This opens the inside door of compartment ${take.bay}. It is refused if the outside door is open.`}</p>
      </div>}
    </Dialog>
  </>
}

/* ---------- Health ---------- */
const LEVEL: Record<Level, string> = { ok: '', warn: 'warn', bad: 'bad' }
const DISCORD: Record<string, string> = { sent: 'sent', not_configured: 'not set up' }

export function AdminHealth() {
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  async function testDiscord() {
    setTesting(true)
    try {
      const r = await api<{ log: string; alert: string }>('/admin/discord/test', { method: 'POST' })
      toast(`Discord log channel: ${DISCORD[r.log] ?? r.log}. Alert channel: ${DISCORD[r.alert] ?? r.alert}.`, r.log !== 'sent' || r.alert !== 'sent')
    } catch (e) { toast(e instanceof Error ? e.message : 'Discord test failed', true) } finally { setTesting(false) }
  }
  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Health</h1>
      <span className="row">
        <Button variant="secondary" loading={testing} onClick={testDiscord}><MessageSquare size={18} />Test Discord</Button>
        <Button variant="secondary" loading={busy} onClick={async () => { setBusy(true); await wait(900); setBusy(false); toast('Rechecked all components') }}><RefreshCw size={18} />Recheck</Button>
      </span></div>
    <div className="health-strip" aria-label="Shared parts">
      {healthStrip.map(([n, r, l]) => <Chip key={n} status={l === 'ok' ? 'online' : l === 'warn' ? 'degraded' : 'offline'} label={`${n}: ${r}`} />)}
    </div>
    <div className="grid grid-2" style={{ alignItems: 'start' }}>
      {health.map(h => (
        <section key={h.id} className="card flat" aria-labelledby={`h-${h.id}`}>
          <div className="spread"><span><b id={`h-${h.id}`} style={{ fontSize: '1.15rem' }}>{h.name}</b><br /><span className="small muted">Last seen {h.seen}</span></span><Chip status={h.status} /></div>
          <ul className="sensor-list">
            {h.sensors.map(([n, r, l]) => <li key={n}><span>{n}</span><span><span className={`dot ${LEVEL[l]}`} aria-hidden="true" />{r}{l !== 'ok' && <span className="sr-only"> ({l === 'warn' ? 'needs attention' : 'fault'})</span>}</span></li>)}
          </ul>
          {h.guide && <details className="health-card" open><summary><b>Setup guide</b></summary><ol className="guide">{h.guide.map(s => <li key={s}>{s}</li>)}</ol></details>}
        </section>
      ))}
    </div>
  </>
}

/* ---------- Invites ---------- */
export function AdminInvites() {
  const [link, setLink] = useState<string | null>(null)
  const [list, setList] = useState(INVITES)
  return <>
    <div className="spread"><h1 style={{ fontSize: '2.4rem', margin: 0 }}>Invites</h1>
      <Button onClick={() => setLink('https://vault.example/invite/inv_Qm4t')}><Link2 size={20} />Create invite</Button></div>
    {link && <div className="card card-green stack">
      <b>New invite link · expires in 24 h</b>
      <div className="row"><code className="input" style={{ flex: 1, display: 'flex', alignItems: 'center', overflowX: 'auto', minWidth: 0 }}>{link}</code>
        <Button variant="secondary" onClick={() => navigator.clipboard?.writeText(link).then(() => toast('Invite link copied'))}><Copy size={18} />Copy</Button></div>
    </div>}
    <ul className="list card flat" style={{ padding: '0 20px' }}>
      {list.map(i => (
        <li key={i.id} className="spread" style={{ padding: '16px 0' }}>
          <span><b>{i.id}</b><br /><span className="small muted">{i.created} by {i.by}{i.left && ` · ${i.left}`}</span></span>
          <span className="row"><Chip status={i.status} />{i.status === 'pending' && <Button size="s" variant="ghost" onClick={() => setList(l => l.map(x => x.id === i.id ? { ...x, status: 'revoked', left: undefined } : x))}>Revoke</Button>}</span>
        </li>
      ))}
    </ul>
  </>
}

/* ---------- Alerts ---------- */
export function AdminAlerts() {
  const [all, setAll] = useState(false)
  const [list, setList] = useState(ALERTS)
  const shown = list.filter(a => all || a.status === 'open')
  return <>
    <h1 style={{ fontSize: '2.4rem' }}>Alerts</h1>
    <div className="tabs" role="group" aria-label="Filter alerts"><button aria-pressed={!all} onClick={() => setAll(false)}>Open</button><button aria-pressed={all} onClick={() => setAll(true)}>All</button></div>
    {shown.length === 0 ? <Empty pose="sleeping" title="All quiet">No open alerts. The vault is napping.</Empty> : (
      <ul className="list card flat" style={{ padding: '0 20px' }}>
        {shown.map(a => (
          <li key={a.id} className="spread" style={{ padding: '16px 0' }}>
            <span><b>{a.type}</b> <span className="small muted">· {a.time}</span><br /><span className="muted">{a.detail}</span></span>
            <span className="row"><Chip status={a.status} />{a.status === 'open' && <Button size="s" variant="secondary" onClick={() => setList(l => l.map(x => x.id === a.id ? { ...x, status: 'acked' } : x))}>Acknowledge</Button>}</span>
          </li>
        ))}
      </ul>
    )}
  </>
}
