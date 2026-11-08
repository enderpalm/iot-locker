import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'

// Flat shapes, no outlines: a darker copy underneath gives the depth.
const C = {
  green: '#62B043', greenDeep: '#478A2D', greenLight: '#8FCF6E',
  stalk: '#D3EDB8', stalkDeep: '#AFD88E', dark: '#1D1B20', white: '#FFFFFF',
  suit: '#2B2A33', suitDeep: '#1F1E25', shirt: '#FFFFFF', sky: '#3E95D1',
  fire: '#E8834F', fireDeep: '#BF6234', ember: '#F0BE55', core: '#FFF4D6',
  smoke: '#D9D2C7', smokeLight: '#E6E0D6', box: '#D9A06A', boxDeep: '#B57E4B', tape: '#F3DAB4',
}

export type Pose = 'hello' | 'plate' | 'toss' | 'shrug' | 'hiding' | 'sleeping' | 'celebrate' | 'bouncer'
  | 'peek' | 'think' | 'point' | 'wink' | 'sip' | 'phone' | 'mew'

/** A plate of broccoli, centred on (0,0), 100 wide. */
function PlateShape() {
  return <g>
    <ellipse cx="0" cy="4" rx="50" ry="11" fill="#D6CEC3" />
    <ellipse cx="0" cy="0" rx="50" ry="11" fill={C.white} />
    <ellipse cx="0" cy="0" rx="34" ry="6" fill="#F1ECE5" />
    {[[-16, -6, 9], [-2, -11, 11], [13, -6, 9], [5, -2, 7]].map(([x, y, r], i) => <g key={i}>
      <circle cx={x} cy={y + 2} r={r} fill={C.greenDeep} /><circle cx={x} cy={y} r={r} fill={C.green} />
    </g>)}
  </g>
}

export function Plate({ className, style }: { className?: string; style?: CSSProperties }) {
  return <svg viewBox="-56 -26 112 44" className={className} style={style} aria-hidden="true"><PlateShape /></svg>
}

/** Parcel: a cardboard box with a tape smile, 100x80. */
export function ParcelShape({ x = 0, y = 0, scale = 1 }: { x?: number; y?: number; scale?: number }) {
  return (
    <g transform={`translate(${x} ${y}) scale(${scale})`}>
      <rect x="4" y="18" width="92" height="62" rx="10" fill={C.boxDeep} />
      <rect x="4" y="14" width="92" height="58" rx="10" fill={C.box} />
      <rect x="40" y="14" width="20" height="58" fill={C.tape} />
      <path d="M38 50 q12 12 24 0" fill="none" stroke={C.dark} strokeWidth="5" strokeLinecap="round" />
    </g>
  )
}
export function Parcel({ size = 120 }: { size?: number }) {
  return <svg viewBox="0 0 100 84" width={size} aria-hidden="true"><ParcelShape /></svg>
}

const FLORETS: [number, number, number][] = [[60, 72, 36], [100, 52, 44], [142, 72, 36], [70, 104, 32], [130, 104, 32], [100, 98, 40]]

function Sparkle({ x, y, s }: { x: number; y: number; s: number }) {
  return <path d={`M${x} ${y - s} Q${x} ${y} ${x + s} ${y} Q${x} ${y} ${x} ${y + s} Q${x} ${y} ${x - s} ${y} Q${x} ${y} ${x} ${y - s} Z`} fill={C.ember} />
}

/** A suit sleeve with a white cuff and a stalk hand. angle 0 hangs straight down. */
function Arm({ x, angle, className, finger }: { x: number; angle: number; className?: string; finger?: boolean }) {
  return <g transform={`translate(${x} 146) rotate(${angle})`}><g className={className}>
    {finger && <rect x="-2.6" y="38" width="5.2" height="12" rx="2.6" fill={C.stalkDeep} />}
    <circle cx="0" cy="36" r="8.5" fill={C.stalkDeep} />
    <rect x="-8" y="25" width="16" height="7" rx="3" fill={C.shirt} />
    <rect x="-10" y="-8" width="20" height="35" rx="8" fill={C.suit} />
  </g></g>
}

type Look = {
  arms: [number, number] | null; eyes: 'open' | 'closed' | 'shades' | 'wink'
  gx?: number; gy?: number; lids?: boolean; mouth: 'smirk' | 'grin' | 'flat' | 'o' | 'wavy' | 'none' | 'mew'
}
const LOOKS: Record<Pose, Look> = {
  hello: { arms: [18, -138], eyes: 'open', lids: true, mouth: 'smirk' },
  plate: { arms: null, eyes: 'open', gx: -3, lids: true, mouth: 'smirk' },
  toss: { arms: [16, -122], eyes: 'closed', mouth: 'smirk' },
  shrug: { arms: [118, -118], eyes: 'open', gy: -4, mouth: 'flat' },
  hiding: { arms: null, eyes: 'open', gx: 6, lids: true, mouth: 'none' },
  sleeping: { arms: [8, -8], eyes: 'closed', mouth: 'o' },
  celebrate: { arms: [140, -140], eyes: 'open', gy: -4, mouth: 'grin' },
  bouncer: { arms: null, eyes: 'shades', mouth: 'flat' },
  peek: { arms: null, eyes: 'open', gx: -7, gy: 1, lids: true, mouth: 'wavy' },
  think: { arms: [14, -150], eyes: 'open', gx: -5, gy: -5, mouth: 'wavy' },
  point: { arms: [26, -92], eyes: 'open', gx: 6, lids: true, mouth: 'smirk' },
  wink: { arms: [18, -104], eyes: 'wink', mouth: 'grin' },
  sip: { arms: [18, 43], eyes: 'open', gy: 2, lids: true, mouth: 'smirk' },
  phone: { arms: [18, 40], eyes: 'open', gx: 2, gy: 6, mouth: 'flat' },
  mew: { arms: [18, -150], eyes: 'open', gx: 7, gy: -1, lids: true, mouth: 'mew' },
}

/** Broc: a broccoli floret in a sharp suit who does not look at explosions.
 *  He breathes, blinks and waves on his own; reduced motion leaves him still. */
export function Broc({ pose = 'hello', size = 220, aura = false, className = '', style, title }: {
  pose?: Pose; size?: number; aura?: boolean; className?: string; style?: CSSProperties; title?: string
}) {
  const L = LOOKS[pose]
  const gx = L.gx ?? 0, gy = L.gy ?? 0
  const [blink] = useState(() => `${(-Math.random() * 4).toFixed(2)}s`)
  const eye = (cx: number) => <>
    <ellipse cx={cx} cy="100" rx="17" ry="19" fill={C.white} />
    <circle cx={cx + 2 + gx} cy={103 + gy} r="9" fill={C.dark} />
    <circle cx={cx - 1 + gx} cy={99 + gy} r="3.2" fill={C.white} />
    {L.lids && <><path d={`M${cx - 18} 99 a18 19 0 0 1 36 0 Z`} fill={C.green} /><path d={`M${cx - 17} 99 h34`} stroke={C.greenDeep} strokeWidth="4" strokeLinecap="round" /></>}
  </>

  return (
    <svg className={`broc pose-${pose} ${className}`} style={{ '--blink': blink, ...style } as CSSProperties} viewBox="0 0 200 224" width={size}
      role={title ? 'img' : undefined} aria-hidden={title ? undefined : true} aria-label={title}>
      {aura && <g className="aura">
        <g fill={C.ember} opacity=".14">{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y + 4} r={r + 26} />)}<ellipse cx="100" cy="170" rx="70" ry="50" /></g>
        <g fill={C.ember} opacity=".22">{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y + 4} r={r + 12} />)}</g>
        <Sparkle x={14} y={46} s={9} /><Sparkle x={188} y={30} s={7} /><Sparkle x={184} y={150} s={8} />
      </g>}
      <ellipse className="b-shadow" cx="100" cy="214" rx="54" ry="7" fill="#000" opacity=".12" />

      <g className="b-idle">
        {/* shoes, trousers, jacket, shirt, tie */}
        <ellipse cx="86" cy="205" rx="13" ry="7" fill={C.dark} /><ellipse cx="114" cy="205" rx="13" ry="7" fill={C.dark} />
        <path d="M76 180 h48 l2 16 q0 6 -6 6 h-40 q-6 0 -6 -6 Z" fill={C.suitDeep} />
        <path d="M100 186 v14" stroke={C.suit} strokeWidth="3" />
        <path d="M68 136 h64 l4 50 q0 6 -6 6 h-60 q-6 0 -6 -6 Z" fill={C.suit} />
        <path d="M86 136 L100 164 L114 136 Z" fill={C.shirt} />
        <path d="M96 140 h8 l-1 5 h-6 Z M97 145 l-3 14 l6 6 l6 -6 l-3 -14 Z" fill={C.dark} />
        <path d="M84 136 L100 166 L93 170 L74 140 Z M116 136 L100 166 L107 170 L126 140 Z" fill={C.suitDeep} />
        <circle cx="100" cy="176" r="2.6" fill={C.suitDeep} /><circle cx="100" cy="185" r="2.6" fill={C.suitDeep} />

        {/* floret: deep copy below, main on top, flat highlights */}
        <g fill={C.greenDeep}>{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y + 8} r={r} />)}</g>
        {pose === 'mew' && <>{/* mewing: a chiselled jaw under the floret, only the chin shows */}
          <path d="M64 134 L100 168 L136 134 Z" fill={C.greenDeep} /><path d="M64 126 L100 160 L136 126 Z" fill={C.green} /></>}
        <g fill={C.green}>{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y} r={r} />)}</g>
        <g fill={C.greenLight}><circle cx="80" cy="30" r="8" /><circle cx="40" cy="84" r="5" /><circle cx="110" cy="20" r="6" /></g>

        {pose === 'mew' && <path d="M86 146 L100 158 L114 146" fill="none" stroke={C.greenLight} strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />}

        {L.arms && <><Arm x={74} angle={L.arms[0]} /><Arm x={126} angle={L.arms[1]} className={pose === 'hello' ? 'wave' : pose === 'shrug' ? 'shrugging' : undefined} finger={pose === 'point' || pose === 'wink'} /></>}

        {/* eyes */}
        {L.eyes === 'shades' ? <g>
          <rect x="62" y="88" width="36" height="24" rx="9" fill={C.dark} /><rect x="102" y="88" width="36" height="24" rx="9" fill={C.dark} />
          <path d="M96 96 h8" stroke={C.dark} strokeWidth="4" />
          <path className="glint" d="M70 94 l10 0 M110 94 l10 0" stroke="#5A5560" strokeWidth="3" strokeLinecap="round" />
        </g> : L.eyes === 'closed' ? <g fill="none" stroke={C.dark} strokeWidth="6" strokeLinecap="round">
          <path d="M70 102 q13 9 26 0" /><path d="M104 102 q13 9 26 0" />
        </g> : <g className="b-eyes">
          {eye(83)}
          {L.eyes === 'wink' ? <path d="M104 104 q13 -12 26 0" fill="none" stroke={C.dark} strokeWidth="6" strokeLinecap="round" /> : eye(117)}
        </g>}

        {/* mouth */}
        {L.mouth === 'grin' ? <g><path d="M86 124 q14 22 28 0 Z" fill={C.dark} /><path d="M93 132 q7 6 14 0 q-7 -4 -14 0 Z" fill="#F08A7E" /></g>
          : L.mouth === 'flat' ? <path d="M90 128 h20" stroke={C.dark} strokeWidth="5" strokeLinecap="round" />
          : L.mouth === 'o' ? <ellipse cx="100" cy="128" rx="5" ry="6" fill={C.dark} />
          : L.mouth === 'wavy' ? <path d="M88 128 q6 -5 12 0 q6 5 12 0" fill="none" stroke={C.dark} strokeWidth="5" strokeLinecap="round" />
          : L.mouth === 'mew' ? <path d="M93 127 q8 3 15 -2" fill="none" stroke={C.dark} strokeWidth="4.5" strokeLinecap="round" />
          : L.mouth === 'smirk' && <path d="M90 126 q12 9 24 -4" fill="none" stroke={C.dark} strokeWidth="5" strokeLinecap="round" />}

        {pose === 'sleeping' && <g className="zz" fill="#8B847A" fontFamily="Nunito, sans-serif" fontWeight="900">
          <text x="150" y="40" fontSize="26">z</text><text x="170" y="20" fontSize="17">z</text></g>}

        {pose === 'mew' && <g>
          <rect x="-2.8" y="0" width="5.6" height="24" rx="2.8" fill={C.stalkDeep} transform="translate(140 118) rotate(48)" />
          <Sparkle x={136} y={132} s={7} />
        </g>}

        {pose === 'think' && <g className="think-dots" fill="#CFC7BB"><circle cx="24" cy="44" r="4" /><circle cx="14" cy="28" r="6" /><circle cx="22" cy="8" r="8" /></g>}

        {pose === 'plate' && <>
          <Arm x={74} angle={-48} /><Arm x={126} angle={48} />
          <g transform="translate(100 172)"><PlateShape /></g>
        </>}

        {pose === 'sip' && <g>
          <g className="steam" fill="none" stroke="#CFC7BB" strokeWidth="3" strokeLinecap="round"><path d="M94 146 q-4 -6 0 -12" /><path d="M104 144 q4 -6 0 -12" /></g>
          <circle cx="114" cy="163" r="6" fill="none" stroke={C.white} strokeWidth="4" />
          <rect x="88" y="150" width="24" height="26" rx="5" fill={C.white} />
          <rect x="88" y="158" width="24" height="5" fill={C.sky} />
        </g>}

        {pose === 'phone' && <g transform="rotate(-8 103 166)">
          <rect x="91" y="148" width="24" height="36" rx="5" fill={C.dark} />
          <rect className="screen" x="94" y="152" width="18" height="26" rx="2" fill={C.sky} />
        </g>}

        {pose === 'bouncer' && <g>
          {/* upper arms at the sides, forearms folded across the chest, hands tucked */}
          <rect x="60" y="138" width="20" height="32" rx="9" fill={C.suit} /><rect x="120" y="138" width="20" height="32" rx="9" fill={C.suit} />
          <rect x="62" y="152" width="76" height="15" rx="7.5" fill={C.suitDeep} />
          <circle cx="140" cy="159" r="7.5" fill={C.stalkDeep} />
          <rect x="62" y="162" width="76" height="15" rx="7.5" fill={C.suit} />
          <circle cx="60" cy="169" r="7.5" fill={C.stalkDeep} />
        </g>}

        {pose === 'hiding' && <>
          <rect x="18" y="120" width="164" height="94" rx="16" fill="#C9C1B5" />
          <rect x="18" y="114" width="164" height="94" rx="16" fill="#E4DED4" />
          <rect x="152" y="146" width="10" height="30" rx="5" fill="#B3AA9D" />
          <circle cx="62" cy="116" r="9" fill={C.stalkDeep} /><circle cx="138" cy="116" r="9" fill={C.stalkDeep} />
        </>}
      </g>
    </svg>
  )
}

/** Broc hiding behind whatever is passed in (the vault), leaning out to eye it, then ducking back. */
export function Peek({ children, size = 120 }: { children: ReactNode; size?: number }) {
  return (
    <div className="peek" style={{ '--peek': `${size}px` } as CSSProperties}>
      <Broc pose="peek" size={size} className="peek-broc" />
      <div className="peek-front">{children}</div>
      <span className="peek-hand" aria-hidden="true" />
    </div>
  )
}

function star(cx: number, cy: number, r1: number, r2: number, n: number, rot = 0) {
  return Array.from({ length: n * 2 }, (_, i) => {
    const r = i % 2 ? r2 : r1, a = rot + (i * Math.PI) / n
    return `${(cx + r * Math.sin(a)).toFixed(1)},${(cy - r * Math.cos(a)).toFixed(1)}`
  }).join(' ')
}

/** The explosion nobody turns around to look at. */
export function Boom({ className = '', style }: { className?: string; style?: CSSProperties }) {
  const smoke: [number, number, number, string][] = [[70, 150, 50, C.smoke], [118, 104, 58, C.smokeLight], [192, 100, 56, C.smoke], [244, 148, 48, C.smokeLight], [160, 186, 58, C.smoke], [86, 200, 42, C.smokeLight], [226, 204, 40, C.smoke]]
  const bits: [number, number, number, string][] = [[24, 70, 9, C.fire], [282, 60, 7, C.ember], [290, 210, 8, C.fire], [16, 226, 6, C.ember], [150, 8, 8, C.ember], [60, 30, 5, C.smoke], [250, 20, 6, C.smoke]]
  return (
    <svg viewBox="0 0 300 260" className={`boom boom-play ${className}`} style={style} aria-hidden="true">
      <g className="b-smoke">{smoke.map(([x, y, r, f], i) => <circle key={i} cx={x} cy={y} r={r} fill={f} />)}</g>
      <g className="b-fire"><polygon points={star(155, 145, 118, 74, 11)} fill={C.fireDeep} transform="translate(0 8)" /><polygon points={star(155, 145, 118, 74, 11)} fill={C.fire} /></g>
      <g className="b-core"><polygon points={star(155, 145, 76, 48, 9, .3)} fill={C.ember} /><circle cx="155" cy="145" r="34" fill={C.core} /></g>
      <g className="b-bits">{bits.map(([x, y, s, f], i) => <rect key={i} x={x} y={y} width={s * 2} height={s * 2} rx={s / 2} fill={f} transform={`rotate(${i * 37} ${x + s} ${y + s})`} />)}</g>
    </svg>
  )
}

/** Hand Broc a plate: he holds it, tosses it over his shoulder without looking, boom.
 *  `auto` plays once on mount (landing page). */
export function TossPlay({ auto = false, onToss, again = 'Hand him another plate', first = 'Hand Broc a plate', big = false }: {
  auto?: boolean; onToss?: () => void; again?: string; first?: string; big?: boolean
}) {
  const [phase, setPhase] = useState<'ready' | 'holding' | 'toss'>('ready')
  const [round, setRound] = useState(0)
  const timer = useRef<number>()
  function give() {
    window.clearTimeout(timer.current)
    setPhase('holding')
    timer.current = window.setTimeout(() => { setPhase('toss'); setRound(r => r + 1); onToss?.() }, 750)
  }
  useEffect(() => {
    if (auto) give()
    return () => window.clearTimeout(timer.current)
  }, []) // eslint-disable-line react-hooks/exhaustive-deps
  const pose: Pose = phase === 'ready' ? 'hello' : phase === 'holding' ? 'plate' : 'toss'
  return (
    <div className={`toss ${big ? 'toss-big' : ''}`}>
      <div className={`scene ${phase === 'toss' ? 'tossed' : ''}`} role="img" aria-label={phase === 'toss' ? 'Broc tossed the plate over his shoulder without looking. It exploded behind him.' : 'Broc, waiting for a plate'}
        onClick={() => phase !== 'holding' && give()}>
        {phase === 'toss' && <Boom key={`b${round}`} />}
        {phase === 'toss' && <Plate key={`p${round}`} className="flying-plate" />}
        <Broc pose={pose} aura={phase === 'toss'} />
      </div>
      <button className="btn btn-secondary btn-s toss-btn" onClick={give} disabled={phase === 'holding'}>
        {phase === 'holding' ? 'He has it…' : round === 0 ? first : again}
      </button>
    </div>
  )
}

/** Success: Broc in front of a small boom, with aura. */
export function Win({ pose = 'celebrate' }: { pose?: Pose }) {
  return <div className="state-art"><Boom /><Broc pose={pose} size={170} aura className="wobble" /></div>
}

export function Logo({ size = 36 }: { size?: number }) {
  return (
    <svg viewBox="0 0 64 64" width={size} height={size} aria-hidden="true">
      <g fill={C.greenDeep}><circle cx="20" cy="30" r="15" /><circle cx="32" cy="22" r="17" /><circle cx="44" cy="30" r="15" /><circle cx="32" cy="38" r="17" /></g>
      <g fill={C.green}><circle cx="20" cy="27" r="15" /><circle cx="32" cy="19" r="17" /><circle cx="44" cy="27" r="15" /><circle cx="32" cy="35" r="17" /></g>
      <ellipse cx="25" cy="36" rx="6.5" ry="7.5" fill={C.white} /><ellipse cx="39" cy="36" rx="6.5" ry="7.5" fill={C.white} />
      <circle cx="26" cy="38" r="3.5" fill={C.dark} /><circle cx="40" cy="38" r="3.5" fill={C.dark} />
      <path d="M18 35 a7 7 0 0 1 14 0 Z M32 35 a7 7 0 0 1 14 0 Z" fill={C.green} />
    </svg>
  )
}

export type DoorState = 'closed' | 'out' | 'in' | 'fault'

/** Two-bay pass-through locker. Doors swing via CSS 3D. */
export function Locker({ doors, parcels = [false, false], highlight, labels, size }: {
  doors: [DoorState, DoorState]; parcels?: [boolean, boolean]; highlight?: 1 | 2; labels?: [ReactNode, ReactNode]; size?: number
}) {
  const name = { closed: 'closed', out: 'outside door open', in: 'inside door open', fault: 'fault' }
  return (
    <div className={`locker ${labels ? 'has-labels' : ''}`} style={size ? ({ '--bay': `${size}px` } as CSSProperties) : undefined}
      role="img" aria-label={`Locker. Compartment 1 ${name[doors[0]]}${parcels[0] ? ', parcel inside' : ''}. Compartment 2 ${name[doors[1]]}${parcels[1] ? ', parcel inside' : ''}.`}>
      <div className="locker-body">
        {doors.map((d, i) => (
          <div key={i} className="bay" data-state={d} data-hl={highlight === i + 1}>
            <div className="bay-in">{parcels[i] && <Parcel />}</div>
            <div className="door"><span className="door-num">{i + 1}</span><span className="door-led" /><span className="door-handle" /></div>
            {labels && <div className="bay-label">{labels[i]}</div>}
          </div>
        ))}
      </div>
      <div className="locker-feet"><i /><i /></div>
    </div>
  )
}

/** Loading: the padlock jiggles. */
export function Padlock({ size = 64 }: { size?: number }) {
  return (
    <svg viewBox="0 0 64 72" width={size} className="jiggle" aria-hidden="true">
      <path d="M18 34 V22 a14 14 0 0 1 28 0 V34" fill="none" stroke="#A8A096" strokeWidth="8" strokeLinecap="round" />
      <rect x="8" y="34" width="48" height="36" rx="10" fill="#C9962F" />
      <rect x="8" y="30" width="48" height="36" rx="10" fill={C.ember} />
      <circle cx="32" cy="46" r="5" fill={C.dark} /><rect x="29.5" y="48" width="5" height="10" rx="2.5" fill={C.dark} />
    </svg>
  )
}
