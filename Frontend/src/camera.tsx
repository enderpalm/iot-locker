import { useEffect, useRef, useState } from 'react'
import { Banner, Button, Dots } from './ui'

const HINTS = ['Look straight ahead', 'Turn a little left', 'Turn a little right', 'Chin up a bit', 'Big smile, last one']
const WIDTH = 640   // plenty for a face embedding, far under the backend's 8 MB per photo

/** Live front camera with the face guide. Photos stay in memory as JPEG data URLs and go only to onDone. */
export function FaceCamera({ count = 5, busy, onDone }: { count?: number; busy?: boolean; onDone: (photos: string[]) => void }) {
  const video = useRef<HTMLVideoElement>(null)
  const [shots, setShots] = useState<string[]>([])
  const [ready, setReady] = useState(false)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    let stream: MediaStream | undefined
    let gone = false
    if (!navigator.mediaDevices?.getUserMedia) { setErr('This browser cannot open the camera. Try Chrome or Safari on your phone.'); return }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user', width: { ideal: WIDTH } }, audio: false })
      .then(s => {
        if (gone) return s.getTracks().forEach(t => t.stop())
        stream = s
        if (video.current) video.current.srcObject = s
      })
      .catch(() => setErr('We could not open your camera. Allow camera access in your browser settings, then reload.'))
    return () => { gone = true; stream?.getTracks().forEach(t => t.stop()) }
  }, [])

  function take() {
    const v = video.current
    if (!v || !v.videoWidth) return
    const w = Math.min(WIDTH, v.videoWidth), h = Math.round(v.videoHeight * w / v.videoWidth)
    const c = Object.assign(document.createElement('canvas'), { width: w, height: h })
    c.getContext('2d')!.drawImage(v, 0, 0, w, h)
    const next = [...shots, c.toDataURL('image/jpeg', 0.85)]
    setShots(next)
    if (next.length === count) onDone(next)
  }

  if (err) return <Banner tone="warn">{err}</Banner>
  const n = Math.min(shots.length, count - 1)
  return (
    <div className="stack" style={{ textAlign: 'center' }}>
      <h1 style={{ fontSize: '2rem' }}>Photo {n + 1} of {count}</h1>
      <div className="camera" aria-label="Camera preview with a face guide">
        <video ref={video} autoPlay playsInline muted onLoadedData={() => setReady(true)} />
        <span className="hint-pill">{HINTS[n] ?? HINTS[0]}</span>
      </div>
      <Dots total={count} now={shots.length} />
      <div className="bottom-action stack">
        <Button size="l" block loading={busy} disabled={!ready || shots.length >= count} onClick={take}>
          {shots.length === count - 1 ? 'Take last photo' : 'Take photo'}</Button>
        <Button variant="ghost" block disabled={shots.length === 0 || busy} onClick={() => setShots(s => s.slice(0, -1))}>Retake last one</Button>
      </div>
    </div>
  )
}
