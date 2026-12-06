import { useEffect, useRef, useState } from 'react'
import { TurnRecorder } from '../lib/wav.js'

export default function Recorder() {
  const [tasks, setTasks] = useState([])
  const [speaker, setSpeaker] = useState(() => localStorage.getItem('vs-speaker') || 'spk-01')
  const [active, setActive] = useState(null) // "taskId:turn"
  const [takes, setTakes] = useState({}) // key -> {url, blob, seconds}
  const [msg, setMsg] = useState('')
  const rec = useRef(null)

  const load = () => fetch('/api/eval/tasks').then((r) => r.json()).then(setTasks).catch(() => setMsg('Could not load tasks'))
  useEffect(() => {
    load()
  }, [])
  useEffect(() => {
    try { localStorage.setItem('vs-speaker', speaker) } catch { /* storage may be unavailable */ }
  }, [speaker])

  const start = async (key) => {
    setMsg('')
    rec.current = new TurnRecorder()
    try {
      await rec.current.start()
      setActive(key)
    } catch (e) {
      setMsg(`Microphone: ${e.message}`)
    }
  }
  const stop = async () => {
    const { blob, seconds } = await rec.current.stop()
    setTakes((t) => ({ ...t, [active]: { blob, seconds, url: URL.createObjectURL(blob) } }))
    setActive(null)
  }
  const upload = async (taskId, turn) => {
    const key = `${taskId}:${turn}`
    const r = await fetch(`/api/eval/audio/${taskId}/${turn}?speaker=${encodeURIComponent(speaker)}`, {
      method: 'POST', body: takes[key].blob, headers: { 'Content-Type': 'audio/wav' },
    })
    const j = await r.json()
    setMsg(r.ok ? `Saved ${j.path}` : `Upload failed: ${j.detail}`)
    if (r.ok) load()
  }
  const done = tasks.reduce((n, t) => n + t.recorded.filter(Boolean).length, 0)
  const total = tasks.reduce((n, t) => n + t.turns.length, 0)

  return (
    <div className="dash">
      <section className="card">
        <h2>Benchmark recorder</h2>
        <p className="muted">Read each line naturally, the way an ASHA would say it. Recordings are saved as 16 kHz mono WAV under <code>eval/audio/</code>. Record in a quiet room; noise is mixed in later at fixed levels with <code>make_noisy_set.py</code>.</p>
        <div className="rec-bar">
          <label htmlFor="speaker">Speaker ID</label>
          <input id="speaker" value={speaker} onChange={(e) => setSpeaker(e.target.value.replace(/[^a-z0-9-]/gi, '').toLowerCase())} />
          <span className="muted">{done} of {total} turns recorded</span>
        </div>
        {msg && <p className="note">{msg}</p>}
      </section>
      {tasks.map((t) => (
        <section className="card" key={t.id}>
          <h2>{t.id} <span className="muted">· {t.language}</span></h2>
          <ol className="turns">
            {t.turns.map((line, i) => {
              const key = `${t.id}:${i}`
              const take = takes[key]
              const recording = active === key
              return (
                <li key={key}>
                  <div className="turn-text">{line}</div>
                  <div className="turn-actions">
                    {t.recorded[i] && <span className="pill risk-none">saved</span>}
                    <button className={recording ? 'rec on' : 'rec'} disabled={active !== null && !recording}
                      onClick={() => (recording ? stop() : start(key))}>{recording ? 'Stop' : take ? 'Re-record' : 'Record'}</button>
                    {take && !recording && (
                      <>
                        <audio controls src={take.url} aria-label={`Playback of turn ${i + 1}`} />
                        <span className="muted">{take.seconds.toFixed(1)} s</span>
                        <button className="ghost" onClick={() => upload(t.id, i)}>Save</button>
                      </>
                    )}
                  </div>
                </li>
              )
            })}
          </ol>
        </section>
      ))}
    </div>
  )
}
