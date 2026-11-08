import { useEffect, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { AlertTriangle, Ban, Check, CheckCircle2, Clock, Hourglass, Info, Loader2, PackageCheck, Wifi, WifiOff, XCircle } from 'lucide-react'
import { Broc, type Pose } from './art'

export function Button({ variant = 'primary', size = 'm', loading, block, children, className = '', ...rest }:
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'danger' | 'ghost' | 'sunny'; size?: 's' | 'm' | 'l'; loading?: boolean; block?: boolean }) {
  return (
    <button className={`btn btn-${variant} btn-${size} ${block ? 'btn-block' : ''} ${className}`} disabled={loading || rest.disabled} aria-busy={loading || undefined} {...rest}>
      {loading && <Loader2 size={20} className="spin" aria-hidden="true" />}
      {children}
    </button>
  )
}

export type Status = 'waiting' | 'stored' | 'late' | 'overdue' | 'collected' | 'banned' | 'online' | 'offline' | 'degraded'
  | 'pending' | 'used' | 'expired' | 'revoked' | 'open' | 'acked' | 'active' | 'cancelled'
const CHIPS: Record<Status, [string, string, typeof Check]> = {
  waiting: ['Waiting for drop', 'info', Hourglass],
  stored: ['Stored', 'ok', PackageCheck],
  late: ['Late', 'late', Clock],
  overdue: ['Overdue', 'bad', AlertTriangle],
  collected: ['Collected', '', CheckCircle2],
  banned: ['Banned', 'ban', Ban],
  online: ['Online', 'ok', Wifi],
  offline: ['Down', 'bad', WifiOff],
  degraded: ['Degraded', 'late', AlertTriangle],
  pending: ['Pending', 'info', Hourglass],
  used: ['Used', 'ok', Check],
  expired: ['Expired', '', Clock],
  revoked: ['Revoked', 'bad', XCircle],
  open: ['Open', 'bad', AlertTriangle],
  acked: ['Acknowledged', '', Check],
  active: ['Active', 'ok', Check],
  cancelled: ['Cancelled', '', XCircle],
}
export function Chip({ status, label }: { status: Status; label?: string }) {
  const [text, tone, Icon] = CHIPS[status]
  return <span className={`chip chip-${tone}`}>{status === 'active' ? <span className="dot" aria-hidden="true" /> : <Icon size={16} strokeWidth={2.5} aria-hidden="true" />}{label ?? text}</span>
}

export function Banner({ tone = 'info', children }: { tone?: 'info' | 'warn' | 'danger' | 'ban'; children: ReactNode }) {
  const Icon = tone === 'ban' ? Ban : tone === 'info' ? Info : AlertTriangle
  return <div className={`banner ${tone}`} role={tone === 'danger' ? 'alert' : 'status'}><Icon size={22} aria-hidden="true" /><div>{children}</div></div>
}

/** One real input under three boxes: paste, autofill and screen readers all just work. */
export function CodeInput({ value, onChange, shake, label = 'Delivery code' }: { value: string; onChange: (v: string) => void; shake?: boolean; label?: string }) {
  return (
    <div className={`code-input ${shake ? 'shake' : ''}`}>
      <input aria-label={label} inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]*" maxLength={3} autoFocus
        value={value} onChange={e => onChange(e.target.value.replace(/\D/g, '').slice(0, 3))} />
      {[0, 1, 2].map(i => (
        <div key={i} aria-hidden="true" className={`code-box ${value[i] ? 'filled' : ''} ${i === value.length ? 'current' : ''}`}>{value[i]}</div>
      ))}
    </div>
  )
}

export function Dots({ total, now }: { total: number; now: number }) {
  return (
    <ol className="steps" aria-label={`Step ${now + 1} of ${total}`}>
      {Array.from({ length: total }, (_, i) => <li key={i} className={i < now ? 'done' : i === now ? 'now' : ''} />)}
    </ol>
  )
}

export function Stepper({ steps, now }: { steps: string[]; now: number }) {
  return (
    <ol className="stepper">
      {steps.map((s, i) => <li key={s} className={i < now ? 'done' : i === now ? 'now' : ''} aria-current={i === now ? 'step' : undefined}>{s}</li>)}
    </ol>
  )
}

export function Dialog({ open, onClose, children, actions, label }: { open: boolean; onClose: () => void; children: ReactNode; actions: ReactNode; label: string }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) d.showModal()
    if (!open && d.open) d.close()
  }, [open])
  return (
    <dialog ref={ref} className="sheet" aria-label={label} onClose={onClose} onClick={e => e.target === ref.current && onClose()}>
      <div className="sheet-body">{children}</div>
      <div className="sheet-actions">{actions}</div>
    </dialog>
  )
}

export function Empty({ pose = 'shrug', title, children, action }: { pose?: Pose; title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="state">
      <Broc pose={pose} size={180} />
      <h2>{title}</h2>
      {children && <p className="muted">{children}</p>}
      {action}
    </div>
  )
}

/* Toasts: fire-and-forget through a window event, no context plumbing. */
export const toast = (text: string, bad = false) => window.dispatchEvent(new CustomEvent('toast', { detail: { text, bad } }))
export function Toaster() {
  const [items, setItems] = useState<{ id: number; text: string; bad: boolean }[]>([])
  useEffect(() => {
    const on = (e: Event) => {
      const id = Date.now() + Math.random()
      setItems(x => [...x, { id, ...(e as CustomEvent).detail }])
      setTimeout(() => setItems(x => x.filter(t => t.id !== id)), 3200)
    }
    window.addEventListener('toast', on)
    return () => window.removeEventListener('toast', on)
  }, [])
  return (
    <div className="toaster" role="status" aria-live="polite">
      {items.map(t => <div key={t.id} className={`toast ${t.bad ? 'bad' : ''}`}>{t.bad ? <XCircle size={20} /> : <CheckCircle2 size={20} />}{t.text}</div>)}
    </div>
  )
}

export const wait = (ms: number) => new Promise(r => setTimeout(r, ms))
