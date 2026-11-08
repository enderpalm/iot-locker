import { useEffect, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { Broc, Locker, Peek, Win } from '../art'
import { Banner, Button, CodeInput, Dots, wait } from '../ui'

// Demo: 482 is the valid code. Everything else is wrong.
export function Drop() {
  const nav = useNavigate()
  const [code, setCode] = useState('')
  const [left, setLeft] = useState(3)
  const [busy, setBusy] = useState(false)
  const [shake, setShake] = useState(false)
  const [match, setMatch] = useState<string | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (code.length < 3) return
    setBusy(true); await wait(700); setBusy(false)
    if (code === '482') {
      setMatch('Grab · "Lunch, extra chilli"')
      await wait(1400); nav('/drop/s1')
      return
    }
    if (left <= 1) return nav('/state/locked-out')
    setLeft(l => l - 1); setCode(''); setShake(true); setTimeout(() => setShake(false), 450)
  }

  return (
    <form className="wrap page narrow" onSubmit={submit} style={{ textAlign: 'center' }}>
      <div style={{ marginBottom: 12 }}><Peek size={104}><Locker doors={['closed', 'closed']} size={52} /></Peek></div>
      <h1 style={{ fontSize: 'clamp(2rem, 8vw, 3rem)' }}>Pop in your code.</h1>
      <p className="muted" style={{ fontSize: '1.15rem' }}>We'll do the rest. It's the 3 digits in the order note.</p>
      <div style={{ margin: '32px 0 20px' }}><CodeInput value={code} onChange={setCode} shake={shake} /></div>
      <div aria-live="polite" style={{ minHeight: 56 }}>
        {match ? <Banner>Found it: {match}. Opening a door…</Banner>
          : left < 3 && <Banner tone="danger">Nope, try again. {left} {left === 1 ? 'try' : 'tries'} left.</Banner>}
      </div>
      <div className="bottom-action">
        <Button size="l" block type="submit" loading={busy || !!match} disabled={code.length < 3}>Open a door</Button>
      </div>
      <p className="small muted">Demo code: 482</p>
    </form>
  )
}

const STEPS = ['Finding a compartment', 'Use compartment', 'Close the door', 'Done, thank you!']

export function DropProgress() {
  const [step, setStep] = useState(0)
  // ponytail: timers fake the SSE stream; swap for the /drop/:id event source.
  useEffect(() => {
    const t = [setTimeout(() => setStep(1), 1500), setTimeout(() => setStep(2), 6500), setTimeout(() => setStep(3), 9500)]
    return () => t.forEach(clearTimeout)
  }, [])
  const door = step === 1 || step === 2 ? 'out' : 'closed'

  return (
    <div className="wrap page narrow" style={{ textAlign: 'center' }}>
      <Dots total={4} now={step} />
      <div aria-live="polite" style={{ marginTop: 24 }}>
        {step === 0 && <div className="state"><Broc pose="think" size={150} /><h1>{STEPS[0]}…</h1><p className="muted">Hang tight, a second or two.</p></div>}
        {(step === 1 || step === 2) && <>
          <div className="card card-sunny code-card">
            <div className="label">{step === 1 ? 'Put the parcel in' : 'Now close'}</div>
            <div className="bignum">1</div>
            <h1 style={{ fontSize: '2rem', margin: 0 }}>{step === 1 ? 'Compartment 1' : 'Close the door'}</h1>
          </div>
          <div style={{ margin: '32px 0 8px' }}><Locker doors={[door, 'closed']} highlight={1} parcels={[step === 2, false]} /></div>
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
