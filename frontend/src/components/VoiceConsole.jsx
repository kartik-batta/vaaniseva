import { useEffect, useRef, useState } from 'react'
import { LiveSession, percentile } from '../lib/live.js'
import ReadBack from './ReadBack.jsx'
import { getWorkspace } from '../lib/access.js'

const newVisitId = () => `visit-${crypto.randomUUID()}`
const visitKey = () => `vaaniseva-current-visit-${getWorkspace()}`
const initialVisit = () => sessionStorage.getItem(visitKey()) || newVisitId()

export default function VoiceConsole() {
  const [visitId, setVisitId] = useState(initialVisit)
  const [status, setStatus] = useState('idle')
  const [log, setLog] = useState([])
  const [visit, setVisit] = useState(null)
  const [changed, setChanged] = useState(new Set())
  const [level, setLevel] = useState(0)
  const [speaking, setSpeaking] = useState(false)
  const [ttfas, setTtfas] = useState([])
  const [bargeins, setBargeins] = useState([])
  const [toolMs, setToolMs] = useState(null)
  const [cost, setCost] = useState(0)
  const [playbackMs,setPlaybackMs] = useState(null)
  const [networkMs,setNetworkMs] = useState(null)
  const [gate, setGate] = useState(true)
  const [text, setText] = useState('')
  const [identityText, setIdentityText] = useState('')
  const [reviewText, setReviewText] = useState('')
  const [identityError, setIdentityError] = useState('')
  const [identityBusy, setIdentityBusy] = useState(false)
  const [hints, setHints] = useState([])
  const [lang, setLang] = useState('hi-IN')
  const session = useRef(null)
  const logEnd = useRef(null)

  useEffect(() => {
    fetch('/api/beneficiaries').then((r) => (r.ok ? r.json() : [])).then((x) => setHints(Array.isArray(x) ? x : [])).catch(() => {})
    return () => { session.current?.stop().catch(() => {}); session.current = null }
  }, [])
  useEffect(() => {
    sessionStorage.setItem(visitKey(), visitId)
    let active = true
    fetch(`/api/visits/${visitId}`).then(r => r.ok ? r.json() : null).then(v => { if (active && v) setVisit(v) }).catch(() => {})
    return () => { active = false }
  }, [visitId])
  useEffect(() => {
    logEnd.current?.scrollIntoView({ block: 'end' })
  }, [log])

  const push = (entry) => setLog((l) => {
    const last = l[l.length - 1]
    if (entry.kind === 'say' && last?.kind === 'say' && last.role === entry.role && !last.closed) {
      return [...l.slice(0, -1), { ...last, text: last.text + entry.text }]
    }
    return [...l, entry]
  })

  const onEvent = (e) => {
    switch (e.type) {
      case 'ready': if (e.visit) setVisit(e.visit); setIdentityBusy(false); setReviewText(''); break
      case 'identity_review_offer': setReviewText(e.text || ''); break
      case 'identity_review_result':
        setIdentityBusy(false); if(e.visit) setVisit(e.visit)
        setIdentityError(e.result?.ok ? '' : (e.result?.error || 'Identity not verified'))
        if(e.result?.ok) { setIdentityText(''); setReviewText(''); push({kind:'event',text:'Identity verified on screen. Continue with visit measurements.'}) }
        break
      case 'transcript': push({ kind: 'say', role: e.role, text: e.text }); break
      case 'turn_complete': if (e.visit) setVisit(e.visit); setLog((l) => l.map((x, i) => (i === l.length - 1 ? { ...x, closed: true } : x))); break
      case 'interrupted':
        if (e.visit) setVisit(e.visit)
        push({ kind: 'event', text: `Interrupted${e.bargein_ms ? ` · agent stopped in ${e.bargein_ms} ms` : ''}` })
        if (e.bargein_ms) setBargeins((b) => [...b, e.bargein_ms])
        break
      case 'agent_audio_start': if (e.ttfa_ms) setTtfas((t) => [...t, e.ttfa_ms]); break
      case 'tool':
        setToolMs(e.ms)
        if (e.visit) {
          setChanged(new Set(e.result?.updated || []))
          setVisit(e.visit)
        }
        {
          const unverified = e.name === 'get_beneficiary_history' && !e.result?.identity_verified
          push({ kind: 'tool', text: `${e.name} → ${unverified ? 'Identity not verified — check both identifiers in the identity review below' : e.result?.ok ? 'ok' : e.result?.error || 'failed'}`, ok: e.result?.ok && !unverified })
        }
        break
      case 'usage': setCost(e.session_cost_rs); break
      case 'playback_metric': setPlaybackMs(e.playback_queue_ms); break
      case 'network_metric': setNetworkMs(e.rtt_ms); break
      case 'error': push({ kind: 'event', text: e.message, error: true }); break
      default: break
    }
  }

  const start = async () => {
    const s = new LiveSession({ visitId, lang, onEvent, onStatus: setStatus, onLevel: (l, sp) => { setLevel(l); setSpeaking(sp) } })
    s.noiseGate = gate
    session.current = s
    try { await s.start() } catch (err) { setStatus('error'); push({ kind: 'event', text: `Microphone: ${err.message}`, error: true }) }
  }
  const stop = async () => { await session.current?.stop(); session.current = null; setIdentityBusy(false); setReviewText('') }
  const newVisit = async () => {
    await stop()
    setIdentityText(''); setReviewText(''); setIdentityError(''); setIdentityBusy(false)
    setVisitId(newVisitId()); setLog([]); setVisit(null); setChanged(new Set()); setCost(0); setTtfas([]); setBargeins([]); setToolMs(null); setPlaybackMs(null); setNetworkMs(null); setStatus('idle')
  }
  const sendText = (ev) => {
    ev.preventDefault()
    if (!text.trim() || !session.current) return
    push({ kind: 'say', role: 'user', text, closed: true })
    session.current.sendText(text)
    setText('')
  }
  const verifyIdentity = ev => {
    ev.preventDefault()
    if(status !== 'live' || !session.current || !visit?.draft_revision || !identityText.trim()) return
    setIdentityError('')
    if(session.current.reviewIdentity(identityText, visit.draft_revision)) setIdentityBusy(true)
    else setIdentityError('No active connection. Reconnect to verify.')
  }
  const live = ['live', 'connecting', 'reconnecting'].includes(status)
  const p50 = percentile(ttfas, 0.5)
  const p90 = percentile(ttfas, 0.9)

  return (
    <div className="console">
      <section className="card talk">
        <div className="talk-head">
          <button className={`mic ${live ? 'on' : ''}`} onClick={live ? stop : start} aria-label={live ? 'End visit conversation' : 'Start talking'}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v6a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-2.08A7 7 0 0 0 19 12h-2Z" fill="currentColor"/></svg>
          </button>
          <div className="talk-status">
            <div className="status-line"><span className={`dot ${status}`} />{{ idle: 'Tap the mic to start', live: speaking ? 'Listening…' : 'Live', connecting: 'Connecting…', reconnecting: 'Reconnecting…', stopped: 'Stopped', error: 'Error', disconnected: 'Disconnected' }[status]}</div>
            <div className="meter" aria-hidden="true"><div style={{ width: `${Math.round(level * 100)}%` }} /></div>
          </div>
          <label htmlFor="lang" className="sr-only">Conversation language</label>
          <select id="lang" className="lang" value={lang} onChange={(e) => setLang(e.target.value)} disabled={live}>
            <option value="hi-IN">Hindi / Hinglish</option>
            <option value="ta-IN">Tamil / Tanglish</option>
            <option value="en-IN">English (India)</option>
          </select>
          <button className="ghost" onClick={newVisit}>New visit</button>
        </div>
        {['disconnected', 'error'].includes(status) && (
          <p className="issue">No live connection. Reconnect to check this visit before starting a replacement, or use Voice notes when the signal is weak.</p>
        )}
        <div className="hints">Try: {hints.map((h) => <span key={h.id}>{h.name} (MCP {h.mcp_card})</span>)}</div>
        <div className="log" role="log" aria-live="polite">
          {log.map((m, i) => (
            <div key={i} className={`msg ${m.kind} ${m.role || ''} ${m.error ? 'err' : ''} ${m.ok === false ? 'bad' : ''}`}>
              {m.kind === 'say' && <b>{m.role === 'user' ? 'ASHA' : 'VaaniSeva'}: </b>}{m.text}
            </div>
          ))}
          <div ref={logEnd} />
        </div>
        {!visit?.identity_verified && !visit?.saved && <form className="card" onSubmit={verifyIdentity}>
          <h3>Verify beneficiary on screen</h3>
          <p className="muted">If voice verification is unavailable, check the beneficiary's name and MCP number against the card. Enter or correct both below. This verifies identity only; no visit is saved.</p>
          {reviewText && <button type="button" className="ghost" disabled={identityBusy || status !== 'live'} onClick={()=>setIdentityText(reviewText)}>Use recognized speech for review</button>}
          <label htmlFor="identity-review">Name and MCP number</label>
          <input id="identity-review" value={identityText} maxLength={400} placeholder="e.g. Priya Devi MCP 4471" onChange={e=>setIdentityText(e.target.value)} disabled={identityBusy || status !== 'live'} />
          <button type="submit" disabled={identityBusy || status !== 'live' || !visit?.draft_revision || !identityText.trim()}>I checked both identifiers — verify identity</button>
          {identityError && <p className="issue" role="alert">{identityError}</p>}
        </form>}
        {visit?.identity_verified && <p className="note" role="status">Identity verified{visit.identity_source === 'user_review' ? ' on screen' : ''}. Continue with visit measurements.</p>}
        <form className="typebox" onSubmit={sendText}>
          <label htmlFor="type-in" className="sr-only">Type instead of speaking</label>
          <input id="type-in" value={text} onChange={(e) => setText(e.target.value)} placeholder="Type instead (e.g. haan save karo)" disabled={!live} />
          <button type="submit" disabled={!live}>Send</button>
        </form>
      </section>

      <ReadBack visit={visit} changed={changed} />

      <aside className="card meters">
        <h2>Live meters</h2>
        <dl>
          <div><dt>First audio, last turn</dt><dd>{ttfas.length ? `${ttfas[ttfas.length - 1]} ms` : '–'}</dd></div>
          <div><dt>First audio p50 / p90</dt><dd>{p50 ? `${p50} / ${p90} ms` : '–'}</dd></div>
          <div><dt>Barge-in stop</dt><dd>{bargeins.length ? `${bargeins[bargeins.length - 1]} ms` : '–'}</dd></div>
          <div><dt>Tool round-trip</dt><dd>{toolMs != null ? `${toolMs} ms` : '–'}</dd></div>
          <div><dt>WebSocket round trip (probe)</dt><dd>{networkMs === null ? '–' : networkMs+' ms'}</dd></div>
          <div><dt>Playback worklet start (estimate)</dt><dd>{playbackMs === null ? '–' : playbackMs+' ms'}</dd></div>
          <div><dt>Cost this visit</dt><dd>₹{cost.toFixed(2)}</dd></div>
        </dl>
        <label className="toggle">
          <input type="checkbox" checked={gate} onChange={(e) => { setGate(e.target.checked); if (session.current) session.current.noiseGate = e.target.checked }} />
          Noise gate (send silence between words)
        </label>
        <h3>Actions</h3>
        <ul className="actions">
          {(visit?.saved && log.filter((m) => m.kind === 'tool' && m.ok).map((m, i) => <li key={i}>{m.text.split(' → ')[0].replaceAll('_', ' ')}</li>)) || <li className="muted">None yet</li>}
        </ul>
      </aside>
    </div>
  )
}
