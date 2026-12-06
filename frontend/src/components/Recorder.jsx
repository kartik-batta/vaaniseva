import { useEffect, useRef, useState } from 'react'
import { TurnRecorder } from '../lib/wav.js'

export default function Recorder() {
  const [tasks, setTasks] = useState([])
  const [speaker, setSpeaker] = useState(() => 'dev-01')
  const [active, setActive] = useState(null) // "taskId:turn"
  const [takes, setTakes] = useState({}) // key -> {url, blob, seconds}
  const [msg, setMsg] = useState('')
  const [consent, setConsent] = useState(false)
  const rec = useRef(null)

  const load = () => fetch(`/api/eval/tasks?speaker=${encodeURIComponent(speaker)}`).then((r) => r.json())
    .then((t) => setTasks(Array.isArray(t) ? t : [])).catch(() => setMsg('Could not load tasks'))
  useEffect(() => {
    if (speaker.length >= 1) load()
  }, [speaker])
  useEffect(() => {
    setConsent(false); setTakes(old => { Object.values(old).forEach(t => URL.revokeObjectURL(t.url)); return {} })
    return () => { rec.current?.stop().catch(() => {}) }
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
    if (!consent || !takes[key]) return
    const r = await fetch(`/api/eval/audio/${taskId}/${turn}?speaker=${encodeURIComponent(speaker)}&consent=${consent}`, {
      method: 'POST', body: takes[key].blob, headers: { 'Content-Type': 'audio/wav' },
    })
    const j = await r.json()
    setMsg(r.ok ? `Saved ${j.path}` : `Upload failed: ${j.detail}`)
    if (r.ok) load()
  }
  const download = async () => {
    const r = await fetch(`/api/eval/recordings.zip?speaker=${encodeURIComponent(speaker)}`)
    if (!r.ok) { setMsg('No saved recordings for this speaker yet.'); return }
    const url = URL.createObjectURL(await r.blob())
    const a = document.createElement('a')
    a.href = url
    a.download = `${speaker}.zip`
    a.click()
    URL.revokeObjectURL(url)
  }
  const erase = async () => {
    if (!window.confirm('Delete this speaker slot from the current workspace? Exported copies must be deleted separately.')) return
    const r = await fetch('/api/eval/recordings?speaker=' + encodeURIComponent(speaker), { method: 'DELETE' })
    if (r.ok) { setTakes(old => { Object.values(old).forEach(t => URL.revokeObjectURL(t.url)); return {} }); setConsent(false); setMsg('Deleted workspace recordings. Remove exported copies separately.'); load() }
    else setMsg('Deletion failed')
  }
  const done = tasks.reduce((n, t) => n + t.recorded.filter(Boolean).length, 0)
  const total = tasks.reduce((n, t) => n + t.turns.length, 0)

  return (
    <div className="dash">
      <section className="card">
        <h2>Benchmark recorder</h2>
        <p className="muted">Read only the synthetic scripts naturally in a quiet room. Use the assigned pseudonymous slot; one adult per slot and no overlap between development and held-out groups. Download to approved private storage, never Git. The evaluation owner must remove expired or withdrawn exports.</p>
        <label className="toggle">
          <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
          I am an adult and voluntarily consent to recording my voice for VaaniSeva evaluation, including processing by the configured AI service, for up to 30 days. I can withdraw and request deletion; exported copies must also be removed by the evaluation owner.
        </label>
        <div className="rec-bar">
          <label htmlFor="speaker">Speaker ID</label>
          <select id="speaker" value={speaker} disabled={active !== null} onChange={(e) => setSpeaker(e.target.value)}>{['dev-01','dev-02','dev-03','held-01','held-02','held-03'].map(s => <option key={s}>{s}</option>)}</select>
          <span className="muted">{done} of {total} turns recorded</span>
          <button className="ghost" onClick={download} disabled={done === 0 || active !== null}>Download my recordings (.zip)</button>
          <button className="ghost" onClick={erase} disabled={active !== null}>Withdraw / delete workspace recordings</button>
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
                    <button className={recording ? 'rec on' : 'rec'} disabled={!consent || (active !== null && !recording)}
                      onClick={() => (recording ? stop() : start(key))}>{recording ? 'Stop' : take ? 'Re-record' : 'Record'}</button>
                    {take && !recording && (
                      <>
                        <audio controls src={take.url} aria-label={`Playback of turn ${i + 1}`} />
                        <span className="muted">{take.seconds.toFixed(1)} s</span>
                        <button className="ghost" disabled={!consent} onClick={() => upload(t.id, i)}>Save</button>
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
