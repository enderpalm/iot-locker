import { useEffect, useState, type FormEvent } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { Broc, Locker, Peek, Win } from '../art'
import { Banner, Button, CodeInput, Dots } from '../ui'
import { ApiError, api, events } from '../api'

/** One random id per browser tab. The backend counts wrong codes per session_key and per IP. */
function sessionKey() {
  try {
    let k = sessionStorage.getItem('drop-key')
    if (!k) sessionStorage.setItem('drop-key', k = crypto.randomUUID())
    return k
  } catch { return crypto.randomUUID() }
}

export function Drop() {
  const nav = useNavigate()
  const [code, setCode] = useState('')
  const [left, setLeft] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [shake, setShake] = useState(false)
  const [match, setMatch] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (code.length < 3) return
    setBusy(true); setProblem(null)
    try {
      const r = await api<{ session_id: string; delivery_app: string; note: string | null }>('/drop/lookup',
        { body: { code, session_key: sessionKey() } })
      setMatch(`${r.delivery_app}${r.note ? ` · "${r.note}"` : ''}`)
      setTimeout(() => nav(`/drop/${r.session_id}`, { state: { app: r.delivery_app } }), 1200)
    } catch (err) {
      const x = err as ApiError
      if (x.status === 423) return nav(`/state/locked-out?until=${encodeURIComponent(x.extra.locked_until ?? '')}`)
      if (x.code === 'wrong_code') {
        setLeft(x.extra.attempts_left); setCode(''); setShake(true); setTimeout(() => setShake(false), 450)
      } else setProblem(x.message)
    } finally { setBusy(false) }
  }

  return (
    <form className="wrap page narrow" onSubmit={submit} style={{ textAlign: 'center' }}>
      <div style={{ marginBottom: 12 }}><Peek size={104}><Locker doors={['closed', 'closed']} size={52} /></Peek></div>
      <h1 style={{ fontSize: 'clamp(2rem, 8vw, 3rem)' }}>Pop in your code.</h1>
      <p className="muted" style={{ fontSize: '1.15rem' }}>We'll do the rest. It's the 3 digits in the order note.</p>
      <div style={{ margin: '32px 0 20px' }}><CodeInput value={code} onChange={setCode} shake={shake} /></div>
      <div aria-live="polite" style={{ minHeight: 56 }}>
        {match ? <Banner>Found it: {match}. Opening a door…</Banner>
          : problem ? <Banner tone="danger">{problem}</Banner>
          : left !== null && <Banner tone="danger">Nope, try again. {left} {left === 1 ? 'try' : 'tries'} left.</Banner>}
      </div>
      <div className="bottom-action">
        <Button size="l" block type="submit" loading={busy || !!match} disabled={code.length < 3}>Open a door</Button>
      </div>
    </form>
  )
}

const STEPS = ['Finding a compartment', 'Use compartment', 'Close the door', 'Done, thank you!']

/** Live from the bridge: compartment_assigned -> door_closed -> stored, or full / timeout / error. */
export function DropProgress() {
  const { id } = useParams()
  const nav = useNavigate()
  const [step, setStep] = useState(0)
  const [bay, setBay] = useState<1 | 2>(1)
  const app = (useLocation().state as { app?: string } | null)?.app

  useEffect(() => {
    const close = events(`/drop/${id}/events`, {
      compartment_assigned: d => { setBay(d.compartment); setStep(1) },
      door_closed: () => setStep(2),
      stored: () => { setStep(3); close() },
      full: () => { close(); nav('/state/locker-full', { replace: true }) },
      timeout: () => { close(); nav('/state/drop-failed', { replace: true }) },
      error: d => { close(); nav(d.reason === 'no_parcel' ? '/state/drop-empty' : '/state/drop-failed', { replace: true }) },
    })
    return close
  }, [id, nav])
  const door = step === 1 || step === 2 ? 'out' : 'closed'
  const doors: ['out' | 'closed', 'out' | 'closed'] = bay === 1 ? [door, 'closed'] : ['closed', door]

  return (
    <div className="wrap page narrow" style={{ textAlign: 'center' }}>
      <Dots total={4} now={step} />
      <div aria-live="polite" style={{ marginTop: 24 }}>
        {step === 0 && <div className="state"><Broc pose="think" size={150} /><h1>{STEPS[0]}…</h1><p className="muted">Hang tight, a second or two.</p></div>}
        {(step === 1 || step === 2) && <>
          <div className="card card-sunny code-card">
            <div className="label">{step === 1 ? `Put the ${app ?? ''} parcel in`.replace('  ', ' ') : 'Now close'}</div>
            <div className="bignum">{bay}</div>
            <h1 style={{ fontSize: '2rem', margin: 0 }}>{step === 1 ? `Compartment ${bay}` : 'Close the door'}</h1>
          </div>
          <div style={{ margin: '32px 0 8px' }}><Locker doors={doors} highlight={bay} parcels={[bay === 1 && step === 2, bay === 2 && step === 2]} /></div>
          <p className="muted">{step === 1 ? 'The orange door is open. Slide the parcel in.' : 'Push the door shut until it clicks.'}</p>
        </>}
        {step === 3 && <div className="state">
          <Win pose="toss" />
          <h1>Locked in.</h1>
          <p className="muted">Don't look back. Thanks, you can go.</p>
        </div>}
      </div>
    </div>
  )
}
