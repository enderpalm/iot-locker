import { useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Copy, Plus, ScanFace, ShieldCheck, Trash2, X } from 'lucide-react'
import { Broc, Locker, Peek, Win } from '../art'
import { Banner, Button, Chip, Dialog, Dots, Empty, Stepper, toast, wait, type Status } from '../ui'
import { APPS, me, notifications, orders } from '../mock'

/* ---------- Orders ---------- */
const FILTERS: (Status | 'all')[] = ['all', 'waiting', 'stored', 'late', 'overdue', 'collected', 'cancelled']
export function Orders() {
  const [f, setF] = useState<Status | 'all'>('all')
  const [all, setAll] = useState(orders)
  const [cancel, setCancel] = useState<typeof orders[number] | null>(null)
  const [busy, setBusy] = useState(false)
  const list = all.filter(o => f === 'all' || o.status === f)
  async function confirmCancel() {
    if (!cancel) return
    setBusy(true); await wait(600); setBusy(false)
    const at = new Date().toTimeString().slice(0, 5)
    setAll(a => a.map(o => o.id === cancel.id ? { ...o, status: 'cancelled', code: undefined, time: `Cancelled at ${at}` } : o)); setCancel(null)
    toast(`Order ${cancel.id} cancelled. Code ${cancel.code} no longer opens a door.`)
  }
  return (
    <div className="wrap page stack">
      <div className="spread"><h1 style={{ margin: 0 }}>Your orders</h1><Link to="/orders/new" className="btn"><Plus size={20} />New order</Link></div>
      <div className="tabs" role="group" aria-label="Filter by status">
        {FILTERS.map(s => <button key={s} aria-pressed={f === s} onClick={() => setF(s)}>{s === 'all' ? 'All' : s[0].toUpperCase() + s.slice(1)}</button>)}
      </div>
      {list.length === 0 ? <Empty pose="phone" title="No orders here">Nothing to tax.</Empty> : (
        <div className="grid grid-2">
          {list.map(o => (
            <article key={o.id} className="card">
              <div className="spread"><Chip status={o.status} /><span className="small muted">{o.id}</span></div>
              <h3 style={{ marginTop: 14 }}>{o.app}{o.note && <span className="muted" style={{ fontWeight: 600 }}> · {o.note}</span>}</h3>
              <div className="spread">
                <span className="muted">{o.time}</span>
                {o.bay ? <b>Compartment {o.bay}</b> : o.code ? <span>Code <b style={{ fontSize: '1.3rem', fontWeight: 900, color: 'var(--fire)', letterSpacing: '.05em' }}>{o.code}</b></span> : null}
              </div>
              {o.status === 'late' && <div style={{ marginTop: 14 }}><Banner tone="warn">Waiting 9 h. It turns overdue at 24 h.</Banner></div>}
              {o.status === 'waiting' && <div style={{ marginTop: 10 }}><Button variant="ghost" size="s" onClick={() => setCancel(o)}><X size={18} />Cancel order</Button></div>}
            </article>
          ))}
        </div>
      )}
      <Dialog open={!!cancel} onClose={() => setCancel(null)} label="Cancel order"
        actions={<><Button variant="secondary" onClick={() => setCancel(null)}>Keep order</Button><Button variant="danger" loading={busy} onClick={confirmCancel}>Cancel order</Button></>}>
        <h2 style={{ fontSize: '1.5rem' }}>Cancel {cancel?.app} order?</h2>
        <p className="muted" style={{ margin: 0 }}>Code {cancel?.code} stops working right away. If the courier still turns up, the locker won't open for them.</p>
      </Dialog>
    </div>
  )
}

export function NewOrder() {
  const banned = useSearchParams()[0].has('banned')
  const [app, setApp] = useState('Grab')
  const [other, setOther] = useState('')
  const appName = app === 'Other' ? other.trim() : app
  const [busy, setBusy] = useState(false)
  const [code, setCode] = useState<string | null>(null)

  async function create(e: FormEvent) {
    e.preventDefault(); setBusy(true); await wait(800); setBusy(false); setCode('482')
  }
  if (code) return (
    <div className="wrap page narrow stack" style={{ textAlign: 'center' }}>
      <Broc pose="plate" size={150} className="wobble" style={{ margin: '0 auto' }} />
      <h1 style={{ fontSize: '2.2rem' }}>Your code is ready</h1>
      <div className="card card-sunny code-card"><div className="label">{appName} order code</div><div className="bignum">{code}</div></div>
      <Button size="l" variant="secondary" block onClick={() => navigator.clipboard?.writeText(code).then(() => toast('Code copied. Paste it in the rider note.'))}><Copy size={20} />Copy code</Button>
      <p className="muted">Paste it in {appName}'s note to the rider. The courier types it at the locker and one door opens.</p>
      <Link to="/orders">Back to my orders</Link>
    </div>
  )
  return (
    <form className="wrap page narrow stack" onSubmit={create}>
      <h1 style={{ fontSize: '2.4rem' }}>New order</h1>
      {banned && <div className="ban-block">
        <Broc pose="bouncer" size={104} />
        <Banner tone="ban"><b>Locker access paused until 18:00.</b> Reason: 3 overdue parcels this month. You can still collect waiting parcels.</Banner>
      </div>}
      <fieldset disabled={banned} style={{ border: 0, padding: 0, margin: 0 }} className="stack">
        <div className="field">
          <span className="label" id="app-l">Delivery app</span>
          <div className="app-pick" role="radiogroup" aria-labelledby="app-l">
            {APPS.map(a => <label key={a}><input type="radio" name="app" value={a} checked={app === a} onChange={() => setApp(a)} /><span>{a}</span></label>)}
          </div>
        </div>
        {app === 'Other' && <label className="field"><span>Please specify the app</span><input className="input" name="other-app" required maxLength={30} pattern=".*\S.*" placeholder="Foodpanda" autoFocus value={other} onChange={e => setOther(e.target.value)} /></label>}
        <label className="field"><span>Note to self <span className="muted">(optional)</span></span><input className="input" placeholder="Lunch, extra chilli" maxLength={60} /><span className="hint">Couriers see this note, never your name.</span></label>
        <Button size="l" block type="submit" loading={busy}>Get my code</Button>
      </fieldset>
    </form>
  )
}

/* ---------- Pickup link ---------- */
export function Pickup() {
  const [stage, setStage] = useState<'ready' | 'pending' | 'open' | 'done'>('ready')
  async function open() {
    setStage('pending'); await wait(1200); setStage('open')
    // ponytail: fake "collected" event; real one comes from SSE when the weight drops and the door shuts.
    await wait(4000); setStage('done')
  }
  return (
    <div className="wrap page narrow" style={{ textAlign: 'center' }}>
      {stage === 'done' ? <div className="state">
        <Win />
        <h1>Collected.</h1><p className="muted">Nobody taxed it. This link is now used up.</p>
      </div> : <>
        <h1 style={{ fontSize: 'clamp(2rem, 8vw, 3rem)' }}>{stage === 'open' ? 'Door unlocked' : 'Your parcel is in'}</h1>
        <p className="muted" aria-live="polite">{stage === 'open' ? 'Take your parcel and close the door.' : 'Grab order · stored today at 12:31'}</p>
        <div style={{ margin: '28px 0' }}>
          <Peek size={140}><Locker doors={[stage === 'open' ? 'in' : 'closed', 'closed']} parcels={[true, false]} highlight={1} /></Peek>
        </div>
        <div className="bottom-action">
          <Button size="l" block onClick={open} loading={stage === 'pending'} disabled={stage === 'open'}>{stage === 'open' ? 'Waiting for the door to close…' : 'Open compartment 1'}</Button>
        </div>
        <p className="small muted">This link works once, from the inside of the locker.</p>
      </>}
    </div>
  )
}

/* ---------- Notifications ---------- */
export function Notifications() {
  const [items, setItems] = useState(notifications)
  return (
    <div className="wrap page stack narrow" style={{ maxWidth: 760 }}>
      <div className="spread"><h1 style={{ margin: 0 }}>Notifications</h1>
        <Button variant="secondary" size="s" onClick={() => { setItems(x => x.map(n => ({ ...n, unread: false }))); toast('All caught up') }}>Mark all read</Button></div>
      <ul className="list card" style={{ padding: 0, overflow: 'hidden' }}>
        {items.map(n => (
          <li key={n.id} style={{ padding: '18px 20px', boxShadow: n.unread ? 'inset 4px 0 0 var(--fire)' : undefined }}>
            <div className="spread" style={{ alignItems: 'flex-start' }}>
              <div style={{ flex: 1, minWidth: 220 }}>
                <b>{n.unread && <span className="sr-only">Unread: </span>}{n.title}</b>
                <p className="muted" style={{ margin: '4px 0 0' }}>{n.body}</p>
              </div>
              <span className="small muted">{n.time}</span>
            </div>
            {n.link && <Link to={n.link} className="btn btn-s" style={{ marginTop: 12 }}>{n.kind === 'stored' ? 'Open pickup link' : 'View order'}</Link>}
          </li>
        ))}
      </ul>
    </div>
  )
}

/* ---------- Settings ---------- */
export function Settings() {
  const [discord, setDiscord] = useState(true)
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [name, setName] = useState({ first: me.first, last: me.last })
  const [saving, setSaving] = useState(false)
  async function saveName(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const f = new FormData(e.currentTarget)
    setSaving(true); await wait(500); setSaving(false)
    setName({ first: String(f.get('first')).trim(), last: String(f.get('last')).trim() })
    toast('Name saved')
  }
  async function del() { setBusy(true); await wait(800); setBusy(false); setConfirm(false); toast('Collect your parcel first. You have 1 waiting.', true) }
  return (
    <div className="wrap page stack narrow" style={{ maxWidth: 760 }}>
      <h1>Settings</h1>
      <section className="card row">
        <span className="avatar" style={{ width: 56, height: 56, background: 'var(--sky)', fontSize: '1.3rem', borderRadius: 16 }}>{name.first[0]}</span>
        <div><b style={{ fontSize: '1.15rem' }}>{name.first} {name.last}</b><div className="muted">{me.handle} on Discord · <span style={{ textTransform: 'capitalize' }}>{me.role}</span></div></div>
      </section>
      <form className="card stack" onSubmit={saveName}>
        <h2 style={{ fontSize: '1.4rem' }}>Your name</h2>
        <NameFields first={name.first} last={name.last} />
        <div><Button type="submit" variant="secondary" loading={saving}>Save name</Button></div>
      </form>
      <section className="card stack">
        <h2 style={{ fontSize: '1.4rem' }}>Notifications</h2>
        <label className="toggle"><span><b>Discord messages</b><br /><span className="muted small">In-app notifications always stay on.</span></span>
          <input type="checkbox" checked={discord} onChange={e => setDiscord(e.target.checked)} /><span className="track" /></label>
      </section>
      <section className="card stack">
        <div className="spread"><h2 style={{ fontSize: '1.4rem', margin: 0 }}>Face data</h2><Chip status="stored" label="Enrolled 3 Nov" /></div>
        <p className="muted" style={{ margin: 0 }}><ShieldCheck size={18} style={{ verticalAlign: -3 }} /> We keep face embeddings only, never photos.</p>
        <div className="row"><Button variant="secondary"><ScanFace size={20} />Re-enrol with my phone</Button><Button variant="ghost" onClick={() => toast('Face data deleted')}>Delete face data</Button></div>
      </section>
      <section className="card card-danger stack">
        <h2 style={{ fontSize: '1.4rem' }}>Delete account</h2>
        <p className="muted" style={{ margin: 0 }}>Removes your account, orders and face data for good.</p>
        <div><Button variant="danger" onClick={() => setConfirm(true)}><Trash2 size={20} />Delete my account</Button></div>
      </section>
      <Dialog open={confirm} onClose={() => setConfirm(false)} label="Delete account"
        actions={<><Button variant="secondary" onClick={() => setConfirm(false)}>Cancel</Button><Button variant="danger" loading={busy} onClick={del}>Delete account</Button></>}>
        <h2 style={{ fontSize: '1.5rem' }}>Delete your account?</h2>
        <p className="muted" style={{ margin: 0 }}>This deletes your account, order history and face data. It cannot be undone.</p>
      </Dialog>
    </div>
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

/* ---------- Invite ---------- */
const HINTS = ['Look straight ahead', 'Turn a little left', 'Turn a little right', 'Chin up a bit', 'Big smile, last one']
export function Invite() {
  const [step, setStep] = useState(0)
  const [agree, setAgree] = useState(false)
  const [shots, setShots] = useState(0)
  const [busy, setBusy] = useState(false)
  async function go(next: number) { setBusy(true); await wait(700); setBusy(false); setStep(next) }
  return (
    <div className="wrap page narrow">
      <Stepper steps={['Discord', 'Consent', 'Face', 'Done']} now={step} />
      {step === 0 && <form className="card stack" onSubmit={e => { e.preventDefault(); go(1) }}>
        <Broc pose="hello" size={150} style={{ margin: '0 auto' }} />
        <h1 style={{ fontSize: '2rem', textAlign: 'center' }}>You're invited to the Vault</h1>
        <p className="muted" style={{ textAlign: 'center' }}>Tell us your name, then link your Discord so we can tell you when a parcel lands.</p>
        <NameFields />
        <Button size="l" block type="submit" loading={busy}>Continue with Discord</Button>
      </form>}
      {step === 1 && <div className="card stack">
        <h1 style={{ fontSize: '2rem' }}>Before we scan your face</h1>
        <ul style={{ paddingLeft: 20, margin: 0 }} className="stack">
          <li>We store <b>face embeddings only</b>, a list of numbers. No photos are kept.</li>
          <li>At pickup, one camera frame of a matched face is sent to our cloud liveness service to check it is a real person. It is not stored.</li>
          <li>You can delete your face data or your account anytime in Settings.</li>
        </ul>
        <label className="check"><input type="checkbox" checked={agree} onChange={e => setAgree(e.target.checked)} />I agree to face recognition for parcel pickup.</label>
        <Button size="l" block disabled={!agree} loading={busy} onClick={() => go(2)}>I agree, continue</Button>
        <Button variant="ghost" block onClick={() => setStep(3)}>I'll do this later with the front desk</Button>
      </div>}
      {step === 2 && <div className="stack" style={{ textAlign: 'center' }}>
        <h1 style={{ fontSize: '2rem' }}>Photo {Math.min(shots + 1, 5)} of 5</h1>
        <div className="camera" aria-label="Camera preview with a face guide"><span className="hint-pill">{HINTS[Math.min(shots, 4)]}</span></div>
        <Dots total={5} now={shots} />
        <div className="bottom-action stack">
          <Button size="l" block loading={busy} onClick={async () => { if (shots >= 4) return go(3); setShots(s => s + 1) }}>{shots >= 4 ? 'Take last photo' : 'Take photo'}</Button>
          <Button variant="ghost" block disabled={shots === 0} onClick={() => setShots(s => s - 1)}>Retake last one</Button>
        </div>
      </div>}
      {step === 3 && <div className="state">
        <Win />
        <h1>You're in!</h1>
        <p className="muted">{shots >= 4 ? 'Your face is enrolled. Next parcel, just look at the camera.' : 'Account ready. Visit the front desk to enrol your face at the locker.'}</p>
        <Link to="/orders/new" className="btn btn-l">Create my first order</Link>
      </div>}
    </div>
  )
}
