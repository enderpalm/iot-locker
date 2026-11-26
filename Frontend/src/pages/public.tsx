import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { API, ApiError, api, clearHash, getToken, readHash, setToken, useMode } from '../api'
import { untilLabel } from '../status'
import { Boom, Broc, Locker, Logo, Padlock, Parcel, TossPlay, type Pose } from '../art'
import { Banner, Button, Chip, CodeInput, Dots, Empty, toast, type Status } from '../ui'

export function Landing() {
  return (
    <div className="wrap">
      <section className="hero">
        <div>
          <p className="label" style={{ color: 'var(--fire-text)' }}>Office parcel locker</p>
          <h1>Toss it in.<br /><em>Don't look back.</em></h1>
          <p className="lede">A parcel locker nobody can fanum-tax. Couriers drop from outside, you collect from inside with your face.</p>
          <div className="row" style={{ marginTop: 28 }}>
            <Link to="/drop" className="btn btn-l">I'm a courier</Link>
            <Link to="/login" className="btn btn-secondary btn-l">Sign in</Link>
          </div>
        </div>
        <TossPlay auto />
      </section>
      <section className="how" aria-label="How it works">
        <div><h3>Get a 3-digit code</h3><p>Create an order and paste the code in your delivery app's note to the rider.</p></div>
        <div><h3>The courier drops it outside</h3><p>They scan the QR, type the code and one door opens. They never step inside.</p></div>
        <div><h3>You collect it inside</h3><p>Look at the camera and your door opens. No match? Use your one-time link.</p></div>
      </section>
    </div>
  )
}

const LOGIN_ERRORS: Record<string, string> = {
  not_invited: 'This Discord account has no account here yet. Ask your admin for an invite link.',
  discord_failed: 'Discord sign-in did not finish. Please try again.',
}
const DEMO: [string, string, string?][] = [['Alice', 'recipient', 'alice'], ['Bob (banned)', 'recipient', 'bob'],
  ['Carol (overdue)', 'recipient', 'carol'], ['Admin', 'admin'], ['Superadmin', 'superadmin']]

export function Login() {
  const nav = useNavigate()
  const { demo: mock } = useMode()
  const [hash] = useState(readHash)
  const [busy, setBusy] = useState('')
  useEffect(() => {
    clearHash()
    if (hash.token) setToken(hash.token)
    if (getToken()) nav('/orders', { replace: true })
  }, [hash, nav])
  async function demo(role: string, user?: string) {
    setBusy(role + user)
    try {
      setToken((await api('/mock/login', { body: { role, user } })).token)
      nav('/orders')
    } catch (e) { toast((e as ApiError).message, true) } finally { setBusy('') }
  }
  return (
    <div className="wrap page narrow">
      <div className="card stack" style={{ textAlign: 'center' }}>
        <Broc pose="wink" size={150} style={{ margin: '0 auto' }} />
        <h1 style={{ fontSize: '2.2rem' }}>Welcome back</h1>
        {hash.error && <Banner tone="danger">{LOGIN_ERRORS[hash.error] ?? LOGIN_ERRORS.discord_failed}</Banner>}
        <p className="muted">Sign in with the Discord account you registered with. New here? Ask your admin for an invite link.</p>
        <a className="btn btn-l btn-block" href={`${API}/api/auth/discord/login`}>Sign in with Discord</a>
        {mock && <>
          <p className="small muted" style={{ margin: 0 }}>Mock mode: sign in as a demo user.</p>
          <div className="row" style={{ justifyContent: 'center' }}>
            {DEMO.map(([label, role, user]) => <Button key={label} variant="secondary" size="s" loading={busy === role + user} onClick={() => demo(role, user)}>{label}</Button>)}
          </div>
        </>}
      </div>
    </div>
  )
}

const STATES: Record<string, { pose: Pose; title: string; body: string; cta?: [string, string] }> = {
  'locked-out': { pose: 'bouncer', title: 'Too many tries', body: 'The vault is taking a breather for 15 minutes. Check the code in your delivery app, then try again.', cta: ['/drop', 'Back to the code page'] },
  'drop-failed': { pose: 'shrug', title: 'No door opened', body: 'The locker did not respond in time, or the door was not opened. Please type the code again.', cta: ['/drop', 'Try again'] },
  'drop-empty': { pose: 'shrug', title: 'No parcel inside', body: 'The door closed, but the scale felt nothing, so the compartment is free again. Type the code again and put the parcel in before closing.', cta: ['/drop', 'Try again'] },
  'link-expired': { pose: 'shrug', title: 'This link has expired', body: 'Links work once and only for a while. Ask your admin for a new one.', cta: ['/', 'Back home'] },
  'locker-full': { pose: 'hiding', title: 'The locker is full', body: 'Both compartments hold parcels right now. Please leave the parcel at reception or try again later.' },
  'invite-invalid': { pose: 'think', title: 'This invite does not work', body: 'It may be used, expired or revoked. Ask your admin for a new link.' },
}
export function StateScreen() {
  const kind = useParams().kind ?? ''
  const until = useSearchParams()[0].get('until')
  const s = STATES[kind] ?? STATES['link-expired']
  const body = kind === 'locked-out' && until ? `The vault is taking a breather until ${untilLabel(until)}. Check the code in your delivery app, then try again.` : s.body
  return <div className="wrap page"><Empty pose={s.pose} title={s.title} action={s.cta && <Link className="btn" to={s.cta[0]}>{s.cta[1]}</Link>}>{body}</Empty></div>
}

export function NotFound() {
  return <div className="wrap page"><Empty pose="hiding" title="404: nothing on this plate" action={<Link className="btn" to="/">Back home</Link>}>We looked behind every door. This page is not here.</Empty></div>
}

export function StyleGuide() {
  const colours = [['bg', '#FBF8F3'], ['surface', '#FFFFFF'], ['surface-2', '#F3EFE8'], ['line', '#E5DFD5'], ['text', '#24211D'], ['muted', '#6F685F'], ['fire', '#E8834F'], ['fire-text', '#B5531F'], ['ember', '#F0BE55'], ['green', '#62B043'], ['sky', '#3E95D1'], ['danger', '#DE5A4C']]
  const chips: Status[] = ['waiting', 'stored', 'late', 'overdue', 'collected', 'banned', 'active', 'online', 'offline']
  const poses: Pose[] = ['hello', 'plate', 'toss', 'shrug', 'hiding', 'sleeping', 'celebrate', 'bouncer', 'peek', 'think', 'point', 'wink', 'sip', 'phone']
  const [code, setCode] = useState('48')
  return (
    <div className="wrap page stack">
      <div className="row"><Logo size={56} /><h1 style={{ margin: 0 }}>Style guide</h1></div>
      <h2>Colour</h2>
      <div className="grid grid-4" style={{ gridTemplateColumns: 'repeat(auto-fill, minmax(140px, 1fr))' }}>
        {colours.map(([n, h]) => <div key={n} className="swatch"><div style={{ background: h }} /><p><b>--{n}</b><br />{h}</p></div>)}
      </div>
      <h2>Type</h2>
      <div className="card flat stack">
        <div className="bignum">482</div>
        <h1 style={{ margin: 0 }}>Display, Nunito 900</h1>
        <h3>Heading 3, Nunito 800</h3>
        <p>Body, Nunito 16px. Clear first, joke second.</p>
      </div>
      <h2>Buttons</h2>
      <div className="row">
        <Button>Primary</Button><Button variant="secondary">Secondary</Button><Button variant="danger">Delete</Button>
        <Button variant="ghost">Ghost</Button><Button loading>Saving</Button><Button disabled>Disabled</Button>
      </div>
      <div className="row"><Button size="s">Small</Button><Button>Medium</Button><Button size="l">Large</Button></div>
      <h2>Chips</h2>
      <div className="row">{chips.map(c => <Chip key={c} status={c} />)}</div>
      <h2>Inputs</h2>
      <div className="grid grid-2">
        <label className="field"><span>Note to self</span><input className="input" placeholder="Lunch, extra chilli" /></label>
        <label className="field"><span>Ban hours</span><input className="input" type="number" min={1} defaultValue={24} /></label>
      </div>
      <CodeInput value={code} onChange={setCode} />
      <Dots total={5} now={2} />
      <h2>Banners</h2>
      <Banner>Reconnecting to live updates…</Banner>
      <Banner tone="warn">This parcel has been waiting 26 h. Time to grab it.</Banner>
      <Banner tone="ban">Locker access paused until 18:00. You can still collect waiting parcels.</Banner>
      <h2>Mascot: Broc</h2>
      <div className="pose-grid">{poses.map(p => <div key={p} className="card flat" style={{ textAlign: 'center' }}><Broc pose={p} size={140} /><b>{p}</b></div>)}</div>
      <h2>Locker states</h2>
      <div className="row" style={{ gap: 32 }}>
        <Locker doors={['closed', 'closed']} labels={[<Chip status="stored" label="Closed" />, <Chip status="collected" label="Closed" />]} size={96} />
        <Locker doors={['out', 'in']} parcels={[false, true]} labels={[<Chip status="waiting" label="Outside" />, <Chip status="stored" label="Inside" />]} size={96} />
        <Locker doors={['fault', 'closed']} labels={[<Chip status="overdue" label="Fault" />, <span />]} size={96} />
      </div>
      <h2>Small things</h2>
      <div className="row" style={{ gap: 32 }}><Padlock /><Parcel size={110} /><Boom style={{ width: 200 }} /></div>
    </div>
  )
}

/* ---------- Secret: /broc ---------- */
const LINES = ["Didn't even look.", 'Fanum tax? Denied.', 'Cooler than the explosion.', 'Plate? What plate?', 'Aura +1000.', 'Unbothered. Moisturised. Broccoli.']
const read = () => { try { return Number(localStorage.getItem('broc-plates')) || 0 } catch { return 0 } }
export function BrocCorner() {
  const [plates, setPlates] = useState(read)
  function tossed() {
    setPlates(n => { try { localStorage.setItem('broc-plates', String(n + 1)) } catch { /* private mode */ } return n + 1 })
  }
  return (
    <div className="wrap page" style={{ textAlign: 'center' }}>
      <p className="label" style={{ color: 'var(--fire-text)' }}>You found Broc's corner</p>
      <h1>Give Broc a plate.</h1>
      <p className="muted" style={{ fontSize: '1.15rem' }}>He will not look back.</p>
      <TossPlay room onToss={tossed} first="Hand Broc a plate" again="Another plate" />
      <div className="broc-stats" aria-live="polite">
        <div className="stat"><span className="label">Plates tossed</span><b>{plates}</b></div>
        <div className="stat"><span className="label">Aura</span><b>+{(plates * 1000).toLocaleString()}</b></div>
      </div>
      <p style={{ fontWeight: 800, minHeight: 24 }}>{plates > 0 && LINES[(plates - 1) % LINES.length]}</p>
    </div>
  )
}
