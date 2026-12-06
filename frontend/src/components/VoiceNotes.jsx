import { useEffect, useRef, useState } from 'react'
import { TurnRecorder } from '../lib/wav.js'
import { addNote, listNotes, syncNotes } from '../lib/offlineQueue.js'
import ReadBack from './ReadBack.jsx'

const NO_CHANGES = new Set()

export default function VoiceNotes() {
  const [pending, setPending] = useState(0)
  const [notes, setNotes] = useState([])
  const [recording, setRecording] = useState(false)
  const [online, setOnline] = useState(navigator.onLine)
  const [msg, setMsg] = useState('')
  const rec = useRef(null)

  const refresh = async () => {
    setPending((await listNotes()).length)
    if (navigator.onLine) fetch('/api/offline/notes').then((r) => (r.ok ? r.json() : [])).then((x) => setNotes(Array.isArray(x) ? x : [])).catch(() => {})
  }
  const sync = async () => {
    setMsg('Syncing…')
    const { sent, failed } = await syncNotes()
    setMsg(failed ? `${sent} sent, ${failed} failed. They stay on the phone and retry later.` : sent ? `${sent} voice note(s) sent for review.` : '')
    refresh()
  }
  useEffect(() => {
    refresh()
    const up = () => { setOnline(true); sync() }
    const down = () => setOnline(false)
    window.addEventListener('online', up)
    window.addEventListener('offline', down)
    return () => { window.removeEventListener('online', up); window.removeEventListener('offline', down) }
  }, [])

  const toggle = async () => {
    if (!recording) {
      rec.current = new TurnRecorder()
      try { await rec.current.start(); setRecording(true); setMsg('') } catch (e) { setMsg(`Microphone: ${e.message}`) }
      return
    }
    const { blob, seconds } = await rec.current.stop()
    setRecording(false)
    await addNote(blob)
    setMsg(`Saved a ${seconds.toFixed(0)} s voice note on this phone.`)
    if (navigator.onLine) sync(); else refresh()
  }
  const confirm = async (id, revision) => {
    const r = await fetch(`/api/offline/notes/${id}/confirm?revision=${encodeURIComponent(revision)}`, { method: 'POST' }).then((x) => x.json())
    setMsg(r.result?.ok ? 'Saved. Book follow-up actions below if needed.' : r.result?.error || 'Could not save')
    refresh()
  }
  const act = async (visitId, name, args) => {
    const r = await fetch(`/api/visits/${visitId}/tools/${name}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(args),
    }).then((x) => x.json())
    setMsg(r.result?.ok ? `${name.replaceAll('_', ' ')}: ${r.result.simulated ? 'simulated only' : 'done'}` : r.result?.error || r.detail || 'Failed')
    refresh()
  }

  return (
    <div className="dash">
      <section className="card">
        <h2>Voice notes for weak signal</h2>
        <p className="muted">No connection for a live conversation? Record the whole visit as one voice note. It stays on this phone and is sent automatically when the signal returns. Nothing is saved until you check the record and confirm it.</p>
        <div className="rec-bar">
          <button className={recording ? 'rec on' : 'rec'} onClick={toggle}>{recording ? 'Stop and keep note' : 'Record voice note'}</button>
          <span className={`pill ${online ? 'risk-none' : 'risk-moderate'}`}>{online ? 'Online' : 'Offline'}</span>
          <span className="muted">{pending} note(s) waiting on this phone</span>
          {pending > 0 && online && <button className="ghost" onClick={sync}>Sync now</button>}
        </div>
        {msg && <p className="note">{msg}</p>}
      </section>
      {notes.length === 0 && <p className="muted pad">No voice notes to review.</p>}
      {notes.map((n) => (
        <section className="card" key={n.id}>
          <div className="queue-head">
            <h2>Voice note · {n.recorded_at ? new Date(n.recorded_at).toLocaleString() : 'unknown time'}</h2>
            <span className={`pill ${n.status === 'saved' ? 'risk-none' : n.status === 'failed' ? 'risk-high' : 'risk-moderate'}`}>{n.status.replace('_', ' ')}</span>
          </div>
          {n.transcript && <p className="muted"><b>Heard:</b> {n.transcript}</p>}
          {n.error && <p className="issue">{n.error}</p>}
          {n.visit && <ReadBack visit={n.visit} changed={NO_CHANGES} />}
          {n.status === 'needs_review' && n.visit?.complete && n.visit?.identity_verified && (
            <div className="rec-bar"><button className="rec" onClick={() => confirm(n.id, n.visit.draft_revision)}>I verified the name, MCP and every value: save</button><span className="muted">Wrong value? Open the live console and say it again, or re-record.</span></div>
          )}
          {n.status === 'needs_review' && n.visit && !n.visit.complete && (
            <p className="missing">Cannot save yet: {[...n.visit.missing_fields, ...n.visit.issues].join(', ').replaceAll('_', ' ')}. Re-record the note with these details.</p>
          )}
          {n.status === 'saved' && ['high', 'emergency'].includes(n.visit?.risk_level) && (
            <div className="rec-bar">
              <button className="ghost" onClick={() => act(n.visit_id, 'book_referral', { facility: 'PHC', urgency: n.visit.risk_level === 'emergency' ? 'today' : 'within_24h', reason: n.visit.risk_flags.map((f) => f.message).join('; ') })}>Propose PHC referral (mock)</button>
              <button className="ghost" onClick={() => act(n.visit_id, 'notify_beneficiary', { message_type: 'referral' })}>Queue SMS (mock)</button>
              {n.visit.risk_level === 'emergency' && <button className="rec on" onClick={() => act(n.visit_id, 'request_transport', { revision: n.visit.draft_revision })}>Authorize simulated 102 request</button>}
            </div>
          )}
        </section>
      ))}
    </div>
  )
}
