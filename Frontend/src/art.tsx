import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

// Flat shapes, no outlines: a darker copy underneath gives the depth.
const C = {
  green: '#62B043', greenDeep: '#478A2D', greenLight: '#8FCF6E',
  stalk: '#D3EDB8', stalkDeep: '#AFD88E', dark: '#1D1B20', white: '#FFFFFF',
  suit: '#2B2A33', suitDeep: '#1F1E25', shirt: '#FFFFFF', sky: '#3E95D1',
  fire: '#E8834F', fireDeep: '#BF6234', ember: '#F0BE55', core: '#FFF4D6',
  smoke: '#D9D2C7', smokeLight: '#E6E0D6', box: '#D9A06A', boxDeep: '#B57E4B', tape: '#F3DAB4',
  chair: '#1B1A1F', chairDeep: '#0E0D11', cup: '#3A3742',
}

export type Pose = 'hello' | 'plate' | 'toss' | 'shrug' | 'hiding' | 'sleeping' | 'celebrate' | 'bouncer'
  | 'peek' | 'think' | 'point' | 'wink' | 'sip' | 'phone'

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
  gx?: number; gy?: number; lids?: boolean; mouth: 'smirk' | 'grin' | 'flat' | 'o' | 'wavy' | 'none'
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
        <g fill={C.green}>{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y} r={r} />)}</g>
        <g fill={C.greenLight}><circle cx="80" cy="30" r="8" /><circle cx="40" cy="84" r="5" /><circle cx="110" cy="20" r="6" /></g>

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
          : L.mouth === 'smirk' && <path d="M90 126 q12 9 24 -4" fill="none" stroke={C.dark} strokeWidth="5" strokeLinecap="round" />}

        {pose === 'sleeping' && <g className="zz" fill="#8B847A" fontFamily="Nunito, sans-serif" fontWeight="900">
          <text x="150" y="40" fontSize="26">z</text><text x="170" y="20" fontSize="17">z</text></g>}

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

/* ===== The toss (landing + /broc) =====
   Broc holds a tray of broccoli with a lidded side-glance, shrugs his eyebrows, and flips it over his
   shoulder without looking: impact, boom, broccoli everywhere, then it all fades. One CSS clock
   (styles.css, "The toss", --toss) drives every part, timed to a 43-frame reference GIF, so nothing
   jumps between poses. A new round remounts the clock, which restarts every animation at once.
   `room` (/broc): seated in a streaming room with chat, the boom shakes the whole page, and one throw
   in 20 (or /broc#surprise) does something else entirely. */
const TOSS_MS = 2900, BOOM_MS = TOSS_MS * .705

function Mini({ x = 0, y = 0, s = 1, rot = 0 }: { x?: number; y?: number; s?: number; rot?: number }) {
  return <g transform={`translate(${x} ${y}) rotate(${rot}) scale(${s})`}>
    <rect x="-3.5" y="0" width="7" height="11" rx="3" fill={C.stalkDeep} />
    <g fill={C.greenDeep}><circle cx="-6" cy="1" r="6" /><circle cx="6" cy="1" r="6" /><circle cx="0" cy="-4" r="7" /></g>
    <g fill={C.green}><circle cx="-6" cy="-1" r="6" /><circle cx="6" cy="-1" r="6" /><circle cx="0" cy="-6" r="7" /></g>
    <circle cx="-2" cy="-9" r="2.2" fill={C.greenLight} />
  </g>
}

/** A foam tray of broccoli, centred on (0,0), 100 wide. */
function Tray() {
  return <>
    <polygon points="-50,8 50,8 49,13 -49,13" fill="#D6CEC3" />
    <polygon points="-43,-10 43,-10 50,8 -50,8" fill={C.white} />
    <polygon points="-35,-7 35,-7 40,5 -40,5" fill="#F1ECE5" />
    <g className="t-greens"><Mini x={-24} y={-1} s={.95} rot={-14} /><Mini x={22} y={-1} s={.9} rot={16} /><Mini x={-8} y={-4} s={1.05} rot={-4} /><Mini x={9} y={-2} rot={8} /><Mini x={-1} y={3} s={.85} rot={2} /></g>
  </>
}

/** Broc's suit arm hanging from the shoulder; CSS turns it. */
function TossArm({ x, side }: { x: number; side: 'l' | 'r' }) {
  return <g transform={`translate(${x} 146)`}><g className={`t-arm-${side}`}>
    <circle cx="0" cy="36" r="8.5" fill={C.stalkDeep} /><rect x="-8" y="25" width="16" height="7" rx="3" fill={C.shirt} /><rect x="-10" y="-8" width="20" height="35" rx="8" fill={C.suit} />
  </g></g>
}

/** A heavy-lidded eye glancing to his left. */
const lidEye = (cx: number) => <g key={cx}>
  <ellipse cx={cx} cy="100" rx="17" ry="19" fill={C.white} />
  <circle cx={cx + 9} cy="104" r="9" fill={C.dark} /><circle cx={cx + 6} cy="100" r="3.2" fill={C.white} />
  <path d={`M${cx - 18} 101 a18 19 0 0 1 36 0 Z`} fill={C.green} /><path d={`M${cx - 17} 101 h34`} stroke={C.greenDeep} strokeWidth="4" strokeLinecap="round" />
</g>

/** Florets that leave the tray at release: [end x, end y, mid x, mid y, spin, end opacity, bounce]. Three sail off, four land. */
const SPILL = [
  [-170, -160, -90, -110, -320, 0, 0], [-140, -60, -80, -70, -220, 0, 0], [-40, -170, -20, -110, -140, 0, 0],
  [-95, 84, -60, -40, 250, 1, 6], [-30, 84, -16, -50, 170, 1, 8], [65, 86, 30, -44, 220, 1, 6], [128, 84, 70, -36, -150, 1, 7],
]

/** Broc for the toss. Standing on the landing page; `seated` in a gaming chair with headphones (/broc).
 *  `giant` is the secret's version: shades, a grin and his aura, no tray. */
function TossBroc({ seated = false, giant = false }: { seated?: boolean; giant?: boolean }) {
  const aura = <g className="aura">
    <g fill={C.ember} opacity=".14">{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y + 4} r={r + 26} />)}<ellipse cx="100" cy="170" rx="70" ry="50" /></g>
    <g fill={C.ember} opacity=".22">{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y + 4} r={r + 12} />)}</g>
    <Sparkle x={14} y={46} s={9} /><Sparkle x={188} y={30} s={7} /><Sparkle x={184} y={150} s={8} />
  </g>
  const grin = <g className="t-m-grin"><path d="M86 124 q14 20 28 0 Z" fill={C.dark} /><path d="M93 131 q7 6 14 0 q-7 -4 -14 0 Z" fill="#F08A7E" /></g>
  return (
    <svg className="broc toss-broc" viewBox="0 0 200 224" aria-hidden="true">
      {giant ? aura : <g className="t-fade"><g className="t-after">{aura}</g></g>}
      <ellipse cx="100" cy="219" rx="60" ry="5" fill="#000" opacity=".18" />
      {seated && <g>
        <rect x="96" y="198" width="8" height="14" fill={C.chairDeep} />
        <path d="M66 214 h68" stroke={C.chairDeep} strokeWidth="6" strokeLinecap="round" />
        <circle cx="66" cy="218" r="4" fill={C.chairDeep} /><circle cx="100" cy="219" r="4" fill={C.chairDeep} /><circle cx="134" cy="218" r="4" fill={C.chairDeep} />
        <rect x="22" y="44" width="156" height="158" rx="34" fill={C.chairDeep} />
        <rect x="22" y="40" width="156" height="156" rx="34" fill={C.chair} />
        <rect x="30" y="70" width="8" height="118" rx="4" fill={C.fire} /><rect x="162" y="70" width="8" height="118" rx="4" fill={C.fire} />
        <rect x="30" y="190" width="140" height="14" rx="7" fill={C.chairDeep} />
      </g>}

      <g className="b-idle"><g className="t-lean">
        {!seated && <g>
          <ellipse cx="86" cy="205" rx="13" ry="7" fill={C.dark} /><ellipse cx="114" cy="205" rx="13" ry="7" fill={C.dark} />
          <path d="M76 180 h48 l2 16 q0 6 -6 6 h-40 q-6 0 -6 -6 Z" fill={C.suitDeep} />
          <path d="M100 186 v14" stroke={C.suit} strokeWidth="3" />
        </g>}
        <path d="M68 136 h64 l4 50 q0 6 -6 6 h-60 q-6 0 -6 -6 Z" fill={C.suit} />
        <path d="M86 136 L100 164 L114 136 Z" fill={C.shirt} />
        <path d="M96 140 h8 l-1 5 h-6 Z M97 145 l-3 14 l6 6 l6 -6 l-3 -14 Z" fill={C.dark} />
        <path d="M84 136 L100 166 L93 170 L74 140 Z M116 136 L100 166 L107 170 L126 140 Z" fill={C.suitDeep} />
        <circle cx="100" cy="176" r="2.6" fill={C.suitDeep} />
        {seated && <g>
          <rect x="72" y="186" width="24" height="16" rx="8" fill={C.suitDeep} /><rect x="104" y="186" width="24" height="16" rx="8" fill={C.suitDeep} />
          <rect x="72" y="183" width="24" height="15" rx="7.5" fill={C.suit} /><rect x="104" y="183" width="24" height="15" rx="7.5" fill={C.suit} />
          <rect x="79" y="196" width="10" height="9" fill={C.suitDeep} /><rect x="111" y="196" width="10" height="9" fill={C.suitDeep} />
          <ellipse cx="84" cy="207" rx="13" ry="6" fill={C.dark} /><ellipse cx="116" cy="207" rx="13" ry="6" fill={C.dark} />
        </g>}

        <g fill={C.greenDeep}>{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y + 8} r={r} />)}</g>
        <g fill={C.green}>{FLORETS.map(([x, y, r], i) => <circle key={i} cx={x} cy={y} r={r} />)}</g>
        <g fill={C.greenLight}><circle cx="80" cy="30" r="8" /><circle cx="40" cy="84" r="5" /><circle cx="110" cy="20" r="6" /></g>

        {seated && <g>
          <path d="M33 90 Q28 -2 100 -2 Q172 -2 167 90" fill="none" stroke={C.cup} strokeWidth="10" strokeLinecap="round" />
          <path d="M52 30 Q70 4 100 3" fill="none" stroke="#6A6574" strokeWidth="3" strokeLinecap="round" />
          <rect x="18" y="78" width="24" height="42" rx="11" fill={C.dark} /><rect x="36" y="83" width="9" height="32" rx="4.5" fill={C.cup} />
          <rect x="158" y="78" width="24" height="42" rx="11" fill={C.dark} /><rect x="155" y="83" width="9" height="32" rx="4.5" fill={C.cup} />
        </g>}

        {giant ? <g>
          <rect x="62" y="88" width="36" height="24" rx="9" fill={C.dark} /><rect x="102" y="88" width="36" height="24" rx="9" fill={C.dark} />
          <path d="M96 96 h8" stroke={C.dark} strokeWidth="4" /><path d="M70 94 l10 0 M110 94 l10 0" stroke="#5A5560" strokeWidth="3" strokeLinecap="round" />
        </g> : <g className="b-eyes">{lidEye(83)}{lidEye(117)}</g>}
        <g className="t-brow-loop"><g className="t-brows" fill="none" stroke={C.dark} strokeWidth="6" strokeLinecap="round">
          <path d="M69 74 q14 -8 28 -3" /><path d="M103 71 q14 -5 28 3" /></g></g>
        {giant ? grin : <>
          <path className="t-m-calm" d="M92 127 q9 6 18 -1" fill="none" stroke={C.dark} strokeWidth="5" strokeLinecap="round" />
          {grin}
          <g transform="translate(100 176)"><g className="t-plate"><Tray /></g></g>
        </>}
        <TossArm x={74} side="l" /><TossArm x={126} side="r" />
      </g></g>

      {!giant && <g className="t-fade"><g className="t-spill">{SPILL.map(([x, y, mx, my, r, o, b], i) =>
        <g key={i} style={{ '--x': `${x}px`, '--y': `${y}px`, '--mx': `${mx}px`, '--my': `${my}px`, '--r': `${r}deg`, '--o': o, '--b': `${b}px` } as CSSProperties}>
          <Mini x={40 + (i % 3) * 6} y={128 + (i % 2) * 6} s={.9} rot={i * 40} />
        </g>)}</g></g>}
    </svg>
  )
}

/** The toss's blast: smoke column, two-layer fireball, a second blast, a shockwave ring, broccoli debris, embers. */
function BigBoom() {
  const smoke: [number, number, number, string][] = [[60, 160, 56, C.smoke], [112, 100, 64, C.smokeLight], [196, 96, 62, C.smoke], [252, 150, 54, C.smokeLight], [160, 196, 64, C.smoke], [80, 214, 46, C.smokeLight], [232, 214, 46, C.smoke]]
  const column = [[150, 40, 44], [118, 20, 34], [184, 18, 36], [150, -6, 32]]
  const sparks = [[40, 120], [90, 50], [210, 40], [276, 110], [130, 240], [256, 236], [16, 190], [180, 120], [70, 90]]
  const debris = [[-150, -70, -400], [-120, 60, 300], [-40, -140, -250], [60, -150, 280], [150, -90, 360], [170, 40, -300], [90, 110, 240], [-80, 120, -200], [10, 150, 160]]
  return (
    <svg viewBox="0 0 300 260" className="t-boom" aria-hidden="true">
      <g className="t-column">{column.map(([x, y, r], i) => <circle key={i} cx={x} cy={y} r={r} fill="#8B847A" opacity=".55" />)}</g>
      <g className="t-smoke">{smoke.map(([x, y, r, f], i) => <circle key={i} cx={x} cy={y} r={r} fill={f} />)}</g>
      <g className="t-fire"><polygon points={star(155, 145, 132, 82, 13)} fill={C.fireDeep} transform="translate(0 8)" /><polygon points={star(155, 145, 132, 82, 13)} fill={C.fire} /></g>
      <g className="t-blast2"><polygon points={star(236, 84, 48, 28, 9, .2)} fill={C.fire} /><polygon points={star(236, 84, 30, 18, 7)} fill={C.ember} /><circle cx="236" cy="84" r="12" fill={C.core} /></g>
      <g className="t-core"><polygon points={star(155, 145, 86, 54, 11, .3)} fill={C.ember} /><circle cx="155" cy="145" r="40" fill={C.core} /></g>
      <circle className="t-ring" cx="155" cy="145" r="60" fill="none" stroke={C.core} strokeWidth="10" />
      <g className="t-debris">{debris.map(([x, y, r], i) => <g key={i} style={{ '--x': `${x}px`, '--y': `${y}px`, '--r': `${r}deg` } as CSSProperties}><Mini x={155} y={145} s={1.3 + (i % 3) * .2} rot={i * 50} /></g>)}</g>
      <g className="t-sparks" fill={C.ember}>{sparks.map(([x, y], i) => <circle key={i} cx={x} cy={y} r="3.2" />)}</g>
    </svg>
  )
}

/** /broc's streaming room: a scrolling monitor, a little platformer, a flickering neon GG,
 *  an LED strip cycling colour, a PC tower with spinning fans. Flat and low contrast. */
function Room() {
  return (
    <svg className="t-room" viewBox="0 0 560 504" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      <defs><clipPath id="t-m1"><rect x="42" y="78" width="174" height="96" rx="4" /></clipPath><clipPath id="t-m2"><rect x="387" y="61" width="136" height="78" rx="4" /></clipPath></defs>
      <rect width="560" height="504" fill="#221C18" />
      <rect y="400" width="560" height="104" fill="#17130F" />
      <rect x="34" y="70" width="190" height="112" rx="8" fill="#0E0C0B" /><rect x="42" y="78" width="174" height="96" rx="4" fill="#1F3546" />
      <g clipPath="url(#t-m1)"><g className="t-scroll">{Array.from({ length: 12 }, (_, i) =>
        <rect key={i} x="54" y={88 + i * 15} width={[90, 140, 110, 60, 130, 100][i % 6]} height="6" rx="3" fill={i % 4 ? '#284658' : '#3E6E8E'} />)}</g></g>
      <rect x="118" y="182" width="22" height="26" fill="#0E0C0B" />
      <rect x="380" y="54" width="150" height="92" rx="8" fill="#0E0C0B" /><rect x="387" y="61" width="136" height="78" rx="4" fill="#1D3344" />
      <g clipPath="url(#t-m2)">
        <rect x="387" y="122" width="136" height="17" fill="#2F5A3A" /><rect x="440" y="104" width="30" height="8" rx="2" fill="#2F5A3A" />
        <rect className="t-sprite" x="402" y="110" width="12" height="12" rx="3" fill={C.green} />
        <rect x="394" y="67" width="40" height="5" rx="2" fill="#13222D" /><rect className="t-hp" x="394" y="67" width="40" height="5" rx="2" fill={C.fire} />
        <circle className="t-dot" cx="508" cy="72" r="4" fill={C.ember} />
      </g>
      <rect x="440" y="146" width="18" height="22" fill="#0E0C0B" />
      <text className="t-neon" x="228" y="150" fontFamily="Nunito, sans-serif" fontWeight="900" fontSize="58" fill="none" stroke={C.fire} strokeWidth="4">GG</text>
      <rect x="0" y="232" width="560" height="10" fill="#2B241F" />
      <rect className="t-led" x="0" y="242" width="560" height="3" fill={C.fire} opacity=".7" />
      <rect x="300" y="196" width="22" height="36" rx="4" fill="#2E2823" /><rect x="330" y="206" width="16" height="26" rx="4" fill="#3A3029" /><circle cx="364" cy="220" r="12" fill="#2E2823" />
      <rect x="0" y="394" width="560" height="10" fill="#2B241F" />
      <rect x="468" y="290" width="74" height="120" rx="6" fill="#121014" />
      <rect className="t-led-line" x="474" y="296" width="62" height="108" rx="4" fill="none" stroke={C.fire} strokeWidth="2" opacity=".8" />
      {[326, 374].map(cy => <g key={cy} className="t-fan"><circle cx="505" cy={cy} r="18" fill="#1E1A22" />
        {[0, 120, 240].map(a => <path key={a} d={`M505 ${cy} q10 -14 0 -16`} stroke="#4A4452" strokeWidth="7" strokeLinecap="round" fill="none" transform={`rotate(${a} 505 ${cy})`} />)}
        <circle cx="505" cy={cy} r="4" fill="#4A4452" /></g>)}
    </svg>
  )
}

// ponytail: canned chat lines on a timer, not a real chat
const CHAT_NAMES: [string, string][] = [['vault_fan', '#F0BE55'], ['plate_watch', '#8FCF6E'], ['courier22', '#3E95D1'], ['tax_free', '#E8834F'], ['greenery', '#8FCF6E'], ['lockbox', '#F0BE55']]
const CHAT_IDLE = ['he gonna eat it?', 'eat the greens', 'no way', 'plate check', 'suit is crazy', 'the headphones lol', 'hi broc', 'is he live?', 'those eyebrows']
const CHAT_HYPE = ['W', "didn't even look", 'aura +1000', 'BROCCOLI DOWN', 'the PLATE', 'unbothered', 'W W W', 'fanum tax denied']
const CHAT_WHAT = ['WHAT', 'WHAT WAS THAT', '???????', 'CLIP IT', 'my screen', 'TAX DENIED', 'bro', 'IT BROKE']
const pick = <T,>(a: T[]) => a[Math.floor(Math.random() * a.length)]
const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

/** The secret's overlay: a giant Broc in shades slams in over a spinning sunburst in a rain of broccoli. */
function Secret({ leaving }: { leaving: boolean }) {
  const [rain] = useState(() => Array.from({ length: 34 }, () => ({
    left: `${Math.random() * 100}%`, '--s': `${24 + Math.random() * 70}px`, '--d': `${.9 + Math.random() * 1.4}s`, '--w': `${-Math.random() * 2}s`, '--r': `${(Math.random() - .5) * 1080}deg`,
  } as CSSProperties)))
  const [shaking, setShaking] = useState(true)
  useEffect(() => { const t = window.setTimeout(() => setShaking(false), 600); return () => window.clearTimeout(t) }, [])
  return createPortal(
    <div className={`broc-secret ${shaking ? 'shaking' : ''} ${leaving ? 'out' : ''}`} role="img" aria-label="A giant Broc in sunglasses grins out of a blast of broccoli. Tax denied.">
      <div className="rays" />
      {rain.map((style, i) => <svg key={i} className="rain" viewBox="-14 -16 28 30" style={style} aria-hidden="true"><Mini /></svg>)}
      <div className="giant"><TossBroc seated giant /></div>
      <h2><small>A message from the vault</small>TAX DENIED.</h2>
      <div className="whiteout" />
    </div>, document.body)
}

/** Hand Broc a plate. `auto` plays once on mount (landing). `room` is /broc's version (see the note above). */
export function TossPlay({ auto = false, onToss, again = 'Hand him another plate', first = 'Hand Broc a plate', room = false }: {
  auto?: boolean; onToss?: () => void; again?: string; first?: string; room?: boolean
}) {
  const [round, setRound] = useState(0)
  const [busy, setBusy] = useState(false)
  const [secret, setSecret] = useState<'' | 'on' | 'out'>('')
  const [chat, setChat] = useState<[number, string, string, string][]>([])
  const [viewers, setViewers] = useState(1204)
  const [live, setLive] = useState(true)
  const timers = useRef<number[]>([])
  const quiet = useRef(false), lineId = useRef(0)
  const later = (ms: number, fn: () => void) => { timers.current.push(window.setTimeout(fn, ms)) }
  const say = (pool: string[]) => {
    if (quiet.current) return
    const [name, colour] = pick(CHAT_NAMES)
    setChat(c => [...c.slice(-6), [++lineId.current, name, colour, pick(pool)]])
  }
  const flood = (pool: string[], n: number) => { for (let i = 0; i < n; i++) later(i * 130, () => say(pool)) }
  const quake = () => {
    const b = document.body
    b.classList.remove('broc-quake'); void b.offsetWidth; b.classList.add('broc-quake')
    later(1000, () => b.classList.remove('broc-quake'))
  }

  function surprise() {
    const parts = [...document.querySelectorAll<HTMLElement>('#root .ribbon, #root .topbar, #main > * > *')]
    quiet.current = true; setLive(false)
    document.body.classList.add('broc-glitch')
    later(500, () => {
      document.body.classList.remove('broc-glitch')
      parts.forEach(el => {
        const a = Math.random() * Math.PI * 2, d = 90 + Math.random() * 60
        el.classList.add('t-blown')
        el.style.transform = `translate(${Math.cos(a) * d}vw, ${Math.sin(a) * d}vh) rotate(${(Math.random() - .5) * 1440}deg) scale(${.3 + Math.random()})`
        el.style.opacity = '0'
      })
    })
    later(1100, () => setSecret('on'))
    later(4300, () => setSecret('out'))
    later(4900, () => {
      setSecret('')
      parts.forEach(el => { el.style.transform = ''; el.style.opacity = '' })
      quake()
      quiet.current = false; setLive(true)
      setViewers(v => v + 40000 + Math.floor(Math.random() * 9000))
      flood(CHAT_WHAT, 7)
    })
    later(5800, () => { parts.forEach(el => el.classList.remove('t-blown')); setBusy(false) })
  }

  function give() {
    if (busy) return
    timers.current.forEach(clearTimeout); timers.current = []
    const calm = reducedMotion()
    const secretRound = room && !calm && (window.location.hash === '#surprise' || Math.random() < .20)
    setRound(r => r + 1); setBusy(true)
    later(BOOM_MS, () => {
      onToss?.()
      if (secretRound) return surprise()
      if (!room) return
      if (!calm) quake()
      setViewers(v => v + 300 + Math.floor(Math.random() * 200))
      flood(CHAT_HYPE, 5)
    })
    if (!secretRound) later(TOSS_MS, () => setBusy(false))
  }

  useEffect(() => {
    if (auto) give()
    let chatter = 0
    if (room) {
      say(CHAT_IDLE); say(CHAT_IDLE)
      if (!reducedMotion()) chatter = window.setInterval(() => { say(CHAT_IDLE); setViewers(v => v + Math.floor(Math.random() * 5) - 1) }, 1600)
    }
    return () => {
      window.clearInterval(chatter); timers.current.forEach(clearTimeout)
      document.body.classList.remove('broc-quake', 'broc-glitch')
      document.querySelectorAll<HTMLElement>('.t-blown').forEach(el => { el.classList.remove('t-blown'); el.style.transform = ''; el.style.opacity = '' })
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const label = round === 0 ? 'Broc, waiting for a plate'
    : busy ? 'Broc holds a tray of broccoli at his chest, glances to the side and shrugs his eyebrows'
    : 'Broc flipped the tray over his shoulder without looking. It exploded behind him, broccoli everywhere.'
  return (
    <div className={`toss ${room ? 'toss-room' : 'toss-plain'}`}>
      <div className="toss-stage">
        <div key={round} className={`toss-clock ${round ? 'go' : ''}`}>
          <div className="toss-scene" role="img" aria-label={label} onClick={give}>
            {room && <Room />}
            <div className="toss-boom"><div className="t-fade"><BigBoom /></div></div>
            <TossBroc seated={room} />
          </div>
          {room && <><div className="t-fade t-glow-wrap"><div className="t-glow" /></div><div className="t-vig" /><div className="t-grain" /><div className="t-impact" /></>}
          <div className="t-flash" />
        </div>
        {room && <>
          <div className="t-live" aria-hidden="true"><span className="tag"><i />{live ? 'LIVE' : 'SIGNAL LOST'}</span><span className="count">{viewers.toLocaleString('en-US')}</span></div>
          <ul className="t-chat" aria-hidden="true">{chat.map(([id, name, colour, text]) => <li key={id}><b style={{ color: colour }}>{name}</b> {text}</li>)}</ul>
        </>}
      </div>
      <button className="btn btn-secondary btn-s toss-btn" onClick={give} disabled={busy}>
        {busy ? 'He has it…' : round === 0 ? first : again}
      </button>
      {secret && <Secret leaving={secret === 'out'} />}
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
