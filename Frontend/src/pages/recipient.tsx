import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Copy, LogOut, Plus, ScanFace, ShieldCheck, Trash2, X } from 'lucide-react'
import { Broc, Locker, Peek, Win } from '../art'
import { Banner, Button, Chip, Dialog, Empty, Stepper, toast, type Status } from '../ui'
import { API, ApiError, api, clearHash, events, readHash, setToken, useMe, useMode, type Me } from '../api'
import { ago, appPath, hoursSince, statusLabel, timeLabel, uiStatus, untilLabel, when, type Order } from '../status'
import { FaceCamera } from '../camera'

const APPS = ['Grab', 'LINE MAN', 'Lalamove', 'Shopee', 'Lazada', 'Flash', 'Kerry', 'Other']

const fail = (e: unknown) => toast((e as ApiError).message, true)

/* ---------- Orders ---------- */
const FILTERS: (Status | 'all')[] = ['all', 'waiting', 'stored', 'late', 'overdue', 'collected', 'cancelled']
export function Orders() {
  const [f, setF] = useState<Status | 'all'>('all')
  const [all, setAll] = useState<Order[] | null>(null)
  const [cancel, setCancel] = useState<Order | null>(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => api<Order[]>('/orders').then(setAll, fail), [])
  useEffect(() => { load(); return events('/events', { order_status: load }, load) }, [load])
  const list = (all ?? []).filter(o => f === 'all' || uiStatus(o) === f)

  async function confirmCancel() {
    if (!cancel) return
    setBusy(true)
    try {
      await api(`/orders/${cancel.id}/cancel`, { method: 'POST' })
      toast(`Order #${cancel.id} cancelled. Code ${cancel.code} no longer opens a door.`)
      setCancel(null); load()
    } catch (e) { fail(e) } finally { setBusy(false) }
  }
  return (
    <div className="wrap page stack">
      <div className="spread"><h1 style={{ margin: 0 }}>Your orders</h1><Link to="/orders/new" className="btn"><Plus size={20} />New order</Link></div>
      <div className="tabs" role="group" aria-label="Filter by status">
        {FILTERS.map(s => <button key={s} aria-pressed={f === s} onClick={() => setF(s)}>{s === 'all' ? 'All' : s[0].toUpperCase() + s.slice(1)}</button>)}
      </div>
      {all === null ? null : list.length === 0 ? <Empty pose="phone" title="No orders here" action={f === 'all' && <Link to="/orders/new" className="btn">Create an order</Link>}>Nothing to tax.</Empty> : (
        <div className="grid grid-2">
          {list.map(o => {
            const s = uiStatus(o)
            return (
              <article key={o.id} className="card">
                <div className="spread"><Chip status={s} label={statusLabel(o)} /><span className="small muted">#{o.id}</span></div>
                <h3 style={{ marginTop: 14 }}>{o.delivery_app}{o.note && <span className="muted" style={{ fontWeight: 600 }}> · {o.note}</span>}</h3>
                <div className="spread">
                  <span className="muted">{timeLabel(o)}</span>
                  {o.status === 'stored' ? <b>Compartment {o.compartment}</b> : o.code ? <span>Code <b style={{ fontSize: '1.3rem', fontWeight: 900, color: 'var(--fire)', letterSpacing: '.05em' }}>{o.code}</b></span> : null}
                </div>
                {(s === 'late' || s === 'overdue') && <div style={{ marginTop: 14 }}><Banner tone="warn">
                  Waiting {hoursSince(o.stored_at!)} h. {s === 'late' ? 'It turns overdue at 24 h.' : 'Please collect it today.'}</Banner></div>}
                {s === 'waiting' && <div style={{ marginTop: 10 }}><Button variant="ghost" size="s" onClick={() => setCancel(o)}><X size={18} />Cancel order</Button></div>}
              </article>
            )
          })}
        </div>
      )}
      <Dialog open={!!cancel} onClose={() => setCancel(null)} label="Cancel order"
        actions={<><Button variant="secondary" onClick={() => setCancel(null)}>Keep order</Button><Button variant="danger" loading={busy} onClick={confirmCancel}>Cancel order</Button></>}>
        <h2 style={{ fontSize: '1.5rem' }}>Cancel {cancel?.delivery_app} order?</h2>
        <p className="muted" style={{ margin: 0 }}>Code {cancel?.code} stops working right away. If the courier still turns up, the locker won't open for them.</p>
      </Dialog>
    </div>
  )
}

export function NewOrder() {
  const { me, reload } = useMe()
  const [app, setApp] = useState('Grab')
  const [other, setOther] = useState('')
  const [note, setNote] = useState('')
  const appName = app === 'Other' ? other.trim() : app
  const [busy, setBusy] = useState(false)
  const [code, setCode] = useState<string | null>(null)

  async function create(e: FormEvent) {
    e.preventDefault(); setBusy(true)
    try {
      const o = await api<Order>('/orders', { body: { delivery_app: appName, note: note.trim() || null } })
      setCode(o.code)
    } catch (err) {
      if ((err as ApiError).code === 'banned') reload()
      fail(err)
    } finally { setBusy(false) }
  }
  if (code) return (
    <div className="wrap page narrow stack" style={{ textAlign: 'center' }}>
      <Broc pose="plate" size={150} className="wobble" style={{ margin: '0 auto' }} />
      <h1 style={{ fontSize: '2.2rem' }}>Your code is ready</h1>
      <div className="card card-sunny code-card"><div className="label">{appName} order code</div><div className="bignum">{code}</div></div>
      <Button size="l" variant="secondary" block onClick={() => navigator.clipboard?.writeText(code).then(() => toast('Code copied. Paste it in the rider note.'))}><Copy size={20} />Copy code</Button>
      <p className="muted">Paste it in {appName}'s note to the rider. The courier types it at the locker and one door opens. The code works for 24 hours.</p>
      <Link to="/orders">Back to my orders</Link>
    </div>
  )
  const banned = !!me?.banned
  return (
    <form className="wrap page narrow stack" onSubmit={create}>
      <h1 style={{ fontSize: '2.4rem' }}>New order</h1>
      {banned && <div className="ban-block">
        <Broc pose="bouncer" size={104} />
        <Banner tone="ban"><b>Locker access paused {me!.banned_until ? `until ${untilLabel(me!.banned_until)}` : 'for now'}.</b>{me!.ban_reason && <> Reason: {me!.ban_reason}.</>} You can still collect waiting parcels.</Banner>
      </div>}
      <fieldset disabled={banned} style={{ border: 0, padding: 0, margin: 0 }} className="stack">
        <div className="field">
          <span className="label" id="app-l">Delivery app</span>
          <div className="app-pick" role="radiogroup" aria-labelledby="app-l">
            {APPS.map(a => <label key={a}><input type="radio" name="app" value={a} checked={app === a} onChange={() => setApp(a)} /><span>{a}</span></label>)}
          </div>
        </div>
        {app === 'Other' && <label className="field"><span>Please specify the app</span><input className="input" name="other-app" required maxLength={30} pattern=".*\S.*" placeholder="Foodpanda" autoFocus value={other} onChange={e => setOther(e.target.value)} /></label>}
        <label className="field"><span>Note to self <span className="muted">(optional)</span></span><input className="input" placeholder="Lunch, extra chilli" maxLength={60} value={note} onChange={e => setNote(e.target.value)} /><span className="hint">Couriers see this note, never your name.</span></label>
        <Button size="l" block type="submit" loading={busy}>Get my code</Button>
      </fieldset>
    </form>
  )
}

/* ---------- Pickup link (no login: the token is the key) ---------- */
type PickupInfo = { order_id: number; compartment: 1 | 2; stored_at: string; delivery_app: string }
const PICKUP_ERRORS: Record<string, string> = {
  busy: 'Another door is open right now. Wait a moment and try again.',
  node_unavailable: 'The locker did not answer. Try again in a moment.',
}
export function Pickup() {
  const { token } = useParams()
  const nav = useNavigate()
  const [info, setInfo] = useState<PickupInfo | null>(null)
  const [stage, setStage] = useState<'ready' | 'pending' | 'open' | 'done'>('ready')
  useEffect(() => { api<PickupInfo>(`/pickup/${token}`).then(setInfo, () => nav('/state/link-expired', { replace: true })) }, [token, nav])
  useEffect(() => {
    if (!info) return
    const close = events(`/pickup/${token}/events`, {
      unlocked: () => setStage('open'),
      collected: () => { setStage('done'); close() },
      error: d => { setStage('ready'); toast(PICKUP_ERRORS[d.reason] ?? 'The locker could not open the door. Try again in a moment.', true) },
    })
    return close
  }, [info, token])
  async function open() {
    setStage('pending')
    try { await api(`/pickup/${token}/unlock`, { method: 'POST' }) } catch (e) { setStage('ready'); fail(e) }
  }
  if (!info) return null
  const bay = info.compartment
  return (
    <div className="wrap page narrow" style={{ textAlign: 'center' }}>
      {stage === 'done' ? <div className="state">
        <Win />
        <h1>Collected.</h1><p className="muted">Nobody taxed it. This link is now used up.</p>
      </div> : <>
        <h1 style={{ fontSize: 'clamp(2rem, 8vw, 3rem)' }}>{stage === 'open' ? 'Door unlocked' : 'Your parcel is in'}</h1>
        <p className="muted" aria-live="polite">{stage === 'open' ? 'Take your parcel and close the door.' : `${info.delivery_app} order · stored ${when(info.stored_at)}`}</p>
        <div style={{ margin: '28px 0' }}>
          <Peek size={140}><Locker doors={bay === 1 ? [stage === 'open' ? 'in' : 'closed', 'closed'] : ['closed', stage === 'open' ? 'in' : 'closed']}
            parcels={[bay === 1, bay === 2]} highlight={bay} /></Peek>
        </div>
        <div className="bottom-action">
          <Button size="l" block onClick={open} loading={stage === 'pending'} disabled={stage === 'open'}>{stage === 'open' ? 'Waiting for the door to close…' : `Open compartment ${bay}`}</Button>
        </div>
        <p className="small muted">This link works once, from the inside of the locker.</p>
      </>}
    </div>
  )
}

/* ---------- Notifications ---------- */
export type Note = { id: number; type: string; title: string; body: string | null; link: string | null; order_id: number | null; read_at: string | null; created_at: string }
export function Notifications() {
  const [items, setItems] = useState<Note[] | null>(null)
  const load = useCallback(() => api<{ items: Note[] }>('/notifications?limit=50').then(r => setItems(r.items), fail), [])
  useEffect(() => { load(); return events('/events', { notification: load }, load) }, [load])
  async function readAll() {
    try { await api('/notifications/read-all', { method: 'POST' }); toast('All caught up'); load() } catch (e) { fail(e) }
  }
  const read = (n: Note) => { if (!n.read_at) api(`/notifications/${n.id}/read`, { method: 'POST' }).catch(() => {}) }
  return (
    <div className="wrap page stack narrow" style={{ maxWidth: 760 }}>
      <div className="spread"><h1 style={{ margin: 0 }}>Notifications</h1>
        <Button variant="secondary" size="s" onClick={readAll}>Mark all read</Button></div>
      {items?.length === 0 && <Empty pose="sleeping" title="All quiet">When a parcel lands, you'll hear it here first.</Empty>}
      {!!items?.length && <ul className="list card" style={{ padding: 0, overflow: 'hidden' }}>
        {items.map(n => {
          const to = appPath(n.link) ?? (n.order_id ? '/orders' : null)
          return (
            <li key={n.id} style={{ padding: '18px 20px', boxShadow: n.read_at ? undefined : 'inset 4px 0 0 var(--fire)' }}>
              <div className="spread" style={{ alignItems: 'flex-start' }}>
                <div style={{ flex: 1, minWidth: 220 }}>
                  <b>{!n.read_at && <span className="sr-only">Unread: </span>}{n.title}</b>
                  {n.body && <p className="muted" style={{ margin: '4px 0 0' }}>{n.body}</p>}
                </div>
                <span className="small muted">{ago(n.created_at)}</span>
              </div>
              {to && <Link to={to} onClick={() => read(n)} className="btn btn-s" style={{ marginTop: 12 }}>{n.type === 'parcel_stored' ? 'Open pickup link' : 'View order'}</Link>}
            </li>
          )
        })}
      </ul>}
    </div>
  )
}

/* ---------- Settings ---------- */
export function Settings() {
  const nav = useNavigate()
  const { me, reload } = useMe()
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [saving, setSaving] = useState(false)
  const [enrolling, setEnrolling] = useState(false)
  const [agree, setAgree] = useState(false)
  if (!me) return null

  async function saveName(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const f = new FormData(e.currentTarget)
    setSaving(true)
    try {
      await api('/me', { method: 'PATCH', body: { first_name: String(f.get('first')), last_name: String(f.get('last')) } })
      await reload(); toast('Name saved')
    } catch (err) { fail(err) } finally { setSaving(false) }
  }
  async function setDiscord(on: boolean) {
    try { await api('/me/settings', { method: 'PATCH', body: { discord_notifications: on } }); await reload() } catch (e) { fail(e) }
  }
  async function enroll(photos: string[]) {
    setBusy(true)
    try {
      const r = await api<{ stored: number }>('/me/face', { body: { photos } })
      toast(`Face enrolled from ${r.stored} photos`); setEnrolling(false); await reload()
    } catch (e) { fail(e); setEnrolling(false) } finally { setBusy(false) }
  }
  async function deleteFace() {
    try { await api('/me/face', { method: 'DELETE' }); toast('Face data deleted'); await reload() } catch (e) { fail(e) }
  }
  async function del() {
    setBusy(true)
    try { await api('/me', { method: 'DELETE' }); setToken(null); nav('/', { replace: true }); toast('Account deleted') }
    catch (e) { fail(e) } finally { setBusy(false); setConfirm(false) }
  }
  return (
    <div className="wrap page stack narrow" style={{ maxWidth: 760 }}>
      <h1>Settings</h1>
      <section className="card row">
        {me.avatar_url ? <img src={me.avatar_url} alt="" width={56} height={56} style={{ borderRadius: 16 }} />
          : <span className="avatar" style={{ width: 56, height: 56, background: 'var(--sky)', fontSize: '1.3rem', borderRadius: 16 }}>{me.first_name[0]}</span>}
        <div><b style={{ fontSize: '1.15rem' }}>{me.first_name} {me.last_name}</b><div className="muted">{me.display_name} on Discord · <span style={{ textTransform: 'capitalize' }}>{me.role}</span></div></div>
      </section>
      <form className="card stack" onSubmit={saveName}>
        <h2 style={{ fontSize: '1.4rem' }}>Your name</h2>
        <NameFields key={me.first_name + me.last_name} first={me.first_name} last={me.last_name} />
        <div><Button type="submit" variant="secondary" loading={saving}>Save name</Button></div>
      </form>
      <section className="card stack">
        <h2 style={{ fontSize: '1.4rem' }}>Notifications</h2>
        <label className="toggle"><span><b>Discord messages</b><br /><span className="muted small">In-app notifications always stay on.</span></span>
          <input type="checkbox" checked={me.discord_notifications} onChange={e => setDiscord(e.target.checked)} /><span className="track" /></label>
      </section>
      <section className="card stack">
        <div className="spread"><h2 style={{ fontSize: '1.4rem', margin: 0 }}>Face data</h2>
          {me.face_enrolled ? <Chip status="stored" label="Enrolled" /> : <Chip status="pending" label="Not set up" />}</div>
        <p className="muted" style={{ margin: 0 }}><ShieldCheck size={18} style={{ verticalAlign: -3 }} /> We keep face embeddings only, never photos.</p>
        {enrolling ? <>
          {!me.consent_at && !agree ? <>
            <ConsentText />
            <label className="check"><input type="checkbox" checked={agree} onChange={e => setAgree(e.target.checked)} />I agree to face recognition for parcel pickup.</label>
          </> : <FaceCamera busy={busy} onDone={enroll} />}
          <Button variant="ghost" onClick={() => setEnrolling(false)} disabled={busy}>Cancel</Button>
        </> : <div className="row">
          <Button variant="secondary" onClick={() => setEnrolling(true)}><ScanFace size={20} />{me.face_enrolled ? 'Re-enroll with my phone' : 'Set up with my phone'}</Button>
          {me.face_enrolled && <Button variant="ghost" onClick={deleteFace}>Delete face data</Button>}
        </div>}
      </section>
      <section className="card spread">
        <div>
          <h2 style={{ fontSize: '1.4rem' }}>Sign out</h2>
          <p className="muted" style={{ margin: 0 }}>Signs you out on this browser only.</p>
        </div>
        <Button variant="secondary" onClick={() => { setToken(null); nav('/login', { replace: true }) }}><LogOut size={20} />Sign out</Button>
      </section>
      <section className="card card-danger stack">
        <h2 style={{ fontSize: '1.4rem' }}>Delete account</h2>
        <p className="muted" style={{ margin: 0 }}>Removes your account and face data for good. Your past orders stay, without your name.</p>
        <div><Button variant="danger" onClick={() => setConfirm(true)}><Trash2 size={20} />Delete my account</Button></div>
      </section>
      <Dialog open={confirm} onClose={() => setConfirm(false)} label="Delete account"
        actions={<><Button variant="secondary" onClick={() => setConfirm(false)}>Cancel</Button><Button variant="danger" loading={busy} onClick={del}>Delete account</Button></>}>
        <h2 style={{ fontSize: '1.5rem' }}>Delete your account?</h2>
        <p className="muted" style={{ margin: 0 }}>This deletes your account and face data. It cannot be undone.</p>
      </Dialog>
    </div>
  )
}

function ConsentText() {
  return (
    <ul style={{ paddingLeft: 20, margin: 0 }} className="stack">
      <li>We store <b>face embeddings only</b>, a list of numbers. No photos are kept.</li>
      <li>At pickup, one camera frame of a matched face is sent to our cloud liveness service to check it is a real person. It is not stored.</li>
      <li>You can delete your face data or your account anytime in Settings.</li>
    </ul>
  )
}

/** First name and surname, used on register and in Settings. Admins see this name; couriers never do. */
function NameFields({ first = '', last = '' }: { first?: string; last?: string }) {
  return (
    <div className="grid grid-2">
      <label className="field"><span>First name</span><input className="input" name="first" autoComplete="given-name" required maxLength={40} pattern=".*\S.*" defaultValue={first} /></label>
      <label className="field"><span>Surname</span><input className="input" name="last" autoComplete="family-name" required maxLength={40} pattern=".*\S.*" defaultValue={last} /></label>
    </div>
  )
}

/* ---------- Invite: name -> Discord -> consent -> face -> done ---------- */
type Name = { first: string; last: string }
const savedName = (): Name | null => { try { return JSON.parse(sessionStorage.getItem('invite-name') ?? 'null') } catch { return null } }
const saveName = (n: Name) => { try { sessionStorage.setItem('invite-name', JSON.stringify(n)) } catch { /* kept in state */ } }

export function Invite() {
  const { token } = useParams()
  const nav = useNavigate()
  const { demo: mock } = useMode()
  const [hash] = useState(readHash)
  const [pending, setPending] = useState<string | null>(hash.pending ?? null)
  const [name, setName] = useState<Name | null>(savedName)
  const [step, setStep] = useState(hash.pending ? 1 : 0)
  const [agree, setAgree] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ me: Me; faceError: string | null; photos: number } | null>(null)

  useEffect(() => {
    clearHash()
    api<{ valid: boolean }>(`/invite/${token}`).then(r => { if (!r.valid) nav('/state/invite-invalid', { replace: true }) }, fail)
  }, [token, nav])

  async function start(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const f = new FormData(e.currentTarget)
    const n = { first: String(f.get('first')).trim(), last: String(f.get('last')).trim() }
    setName(n); saveName(n)
    if (!mock) { location.href = `${API}/api/auth/discord/login?invite=${encodeURIComponent(token!)}`; return }
    setBusy(true)
    try { setPending((await api('/mock/login', { body: { role: 'pending' } })).pending); setStep(1) } catch (err) { fail(err) } finally { setBusy(false) }
  }
  async function accept(photos: string[]) {
    if (!name || !pending) return
    setBusy(true)
    try {
      const r = await api<{ token: string; user: Me; face_error: { message: string } | null }>(`/invite/${token}/accept`, {
        token: pending, body: { first_name: name.first, last_name: name.last, consent: photos.length > 0, photos } })
      setToken(r.token)
      try { sessionStorage.removeItem('invite-name') } catch { /* fine */ }
      setResult({ me: r.user, faceError: r.face_error?.message ?? null, photos: photos.length }); setStep(3)
    } catch (e) {
      const x = e as ApiError
      if (x.status === 410) return nav('/state/invite-invalid', { replace: true })
      fail(e)
      if (x.code === 'already_registered') nav('/login')
    } finally { setBusy(false) }
  }
  const needName = step > 0 && !name
  return (
    <div className="wrap page narrow">
      <Stepper steps={['Discord', 'Consent', 'Face', 'Done']} now={step} />
      {step === 0 && <form className="card stack" onSubmit={start}>
        <Broc pose="hello" size={150} style={{ margin: '0 auto' }} />
        <h1 style={{ fontSize: '2rem', textAlign: 'center' }}>You're invited to the Vault</h1>
        <p className="muted" style={{ textAlign: 'center' }}>Tell us your name, then link your Discord so we can tell you when a parcel lands.</p>
        <NameFields first={name?.first} last={name?.last} />
        <Button size="l" block type="submit" loading={busy}>Continue with Discord</Button>
      </form>}
      {step === 1 && <div className="card stack">
        {needName && <form className="stack" onSubmit={e => {
          e.preventDefault(); const f = new FormData(e.currentTarget)
          const n = { first: String(f.get('first')).trim(), last: String(f.get('last')).trim() }; setName(n); saveName(n)
        }}><h2 style={{ fontSize: '1.4rem' }}>Your name</h2><NameFields /><Button type="submit" variant="secondary">Save name</Button></form>}
        <h1 style={{ fontSize: '2rem' }}>Before we scan your face</h1>
        <ConsentText />
        <label className="check"><input type="checkbox" checked={agree} onChange={e => setAgree(e.target.checked)} />I agree to face recognition for parcel pickup.</label>
        <Button size="l" block disabled={!agree || needName} onClick={() => setStep(2)}>I agree, continue</Button>
        <Button variant="ghost" block disabled={needName} loading={busy} onClick={() => accept([])}>I'll do this later</Button>
      </div>}
      {step === 2 && <>
        <FaceCamera busy={busy} onDone={accept} />
        <Button variant="ghost" block disabled={busy} onClick={() => accept([])}>Skip, I'll do this later</Button>
      </>}
      {step === 3 && result && <div className="state">
        <Win />
        <h1>You're in, {result.me.first_name}!</h1>
        {result.faceError ? <Banner tone="warn">Your account is ready, but face setup didn't work: {result.faceError} You can try again in Settings.</Banner>
          : <p className="muted">{result.photos ? 'Your face is enrolled. Next parcel, just look at the camera.' : 'Account ready. You can set up your face later in Settings.'}</p>}
        <Link to="/orders/new" className="btn btn-l">Create my first order</Link>
      </div>}
    </div>
  )
}
