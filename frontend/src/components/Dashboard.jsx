import { useEffect, useState } from 'react'
import { withCode } from '../lib/access.js'

const fmt = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '')

export default function Dashboard({ role = 'asha' }) {
  const [d, setD] = useState(null)
  const [filter, setFilter] = useState('all')
  const [publishing, setPublishing] = useState(null)
  const [publicationError, setPublicationError] = useState('')
  const load = () => fetch('/api/dashboard').then((r) => (r.ok ? r.json() : null)).then((x) => { if (x) setD(x) }).catch(() => {})
  useEffect(() => {
    load()
    const es = new EventSource(withCode('/api/events'))
    es.onmessage = () => load()
    const t = setInterval(load, 10000)
    return () => { es.close(); clearInterval(t) }
  }, [])
  if (!d) return <p className="muted pad">Loading…</p>
  const reset = async () => { await fetch('/api/demo/reset', { method: 'POST' }); load() }
  const ack = async (id) => { await fetch(`/api/alerts/${id}/ack`, { method: 'POST' }); load() }
  const publish = async (id) => {
    setPublishing(id); setPublicationError('')
    try {
      const r = await fetch('/api/visits/' + encodeURIComponent(id) + '/publish', { method: 'POST' })
      if (!r.ok) setPublicationError((await r.json()).detail || 'Cloud publication not verified')
    } catch { setPublicationError('Connection lost. Reconcile this same visit before retrying.') }
    finally { setPublishing(null); load() }
  }
  const queue = d.high_risk_queue.filter((v) => filter === 'all' || v.risk_level === filter)
  const counts = d.high_risk_queue.reduce((c, v) => ({ ...c, [v.risk_level]: (c[v.risk_level] || 0) + 1 }), {})
  return (
    <div className="dash">
      <div className="kpis">
        <div className="kpi"><b>{d.visits_today}</b><span>visits saved</span></div>
        <div className="kpi"><b>{d.high_risk_queue.length}</b><span>in risk queue</span></div>
        <div className="kpi"><b>{d.latency.p50_ms ?? '–'}{d.latency.p50_ms ? ' ms' : ''}</b><span>first audio p50 ({d.latency.turns} turns)</span></div>
        <div className="kpi"><b>{d.latency.p90_ms ?? '–'}{d.latency.p90_ms ? ' ms' : ''}</b><span>first audio p90</span></div>
        <div className="kpi"><b>{d.avg_cost_rs != null ? `₹${d.avg_cost_rs}` : '–'}</b><span>avg cost per visit</span></div>
        <div className="kpi"><b>₹{d.incentives_rs}</b><span>ASHA incentives logged</span></div>
      </div>
      <section className="card">
        <div className="queue-head">
          <h2>High-risk queue</h2>
          <div className="chips" role="group" aria-label="Filter by risk">
            {['all', 'emergency', 'high', 'moderate'].map((f) => (
              <button key={f} className={filter === f ? 'chip active' : 'chip'} aria-pressed={filter === f} onClick={() => setFilter(f)}>
                {f}{f !== 'all' && counts[f] ? ` (${counts[f]})` : ''}
              </button>
            ))}
          </div>
        </div>
        {queue.length === 0 ? <p className="muted">No flagged visits{filter !== 'all' ? ` at ${filter} risk` : ''}.</p> : (
          <table className="grid">
            <thead><tr><th>Beneficiary</th><th>Risk</th><th>Flags</th><th>Referral</th><th>Saved</th></tr></thead>
            <tbody>
              {queue.map((v) => (
                <tr key={v.id}>
                  <td>{v.name}<div className="muted">{v.village}</div></td>
                  <td><span className={`pill risk-${v.risk_level}`}>{v.risk_level}</span></td>
                  <td>{v.risk_flags.map((f) => f.message).join('; ')}</td>
                  <td>{v.referral ? `${v.referral.facility} · ${v.referral.status || 'proposal (mock)'}` : <span className="muted">no proposal</span>}</td>
                  <td>{fmt(v.saved_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <div className="two">
        <section className="card">
          <h2>Alerts</h2>
          <ul className="list">{d.alerts.length ? d.alerts.map((a) => <li key={a.id} className={a.status === 'acknowledged' ? 'acked' : ''}><span className={`pill risk-${a.severity}`}>{a.severity}</span> {a.name}: {a.reason} <span className="muted">{fmt(a.at)}</span>{' '}{a.status === 'acknowledged' ? <span className="muted">· acknowledged {fmt(a.acked_at)}</span> : role !== 'asha' ? <button className="link" onClick={() => ack(a.id)}>Acknowledge</button> : null}</li>) : <li className="muted">None</li>}</ul>
        </section>
        <section className="card">
          <h2>Outbox (mock adapters)</h2>
          <ul className="list">{d.outbox.length ? d.outbox.map((o) => <li key={o.id}><b>{o.channel === 'register' ? o.target : o.channel.toUpperCase()}</b> {o.text || o.reason || o.purpose || o.status} <span className="muted">· {o.status}</span> <span className="muted">{fmt(o.at)}</span></li>) : <li className="muted">Empty</li>}</ul>
        </section>
      </div>
      <section className="card">
        <h2>Local FHIR store</h2>
        <p>{Object.entries(d.fhir_counts).map(([k, v]) => `${k}: ${v}`).join(' · ') || 'Empty'}</p>
        {role === 'admin' && !d?.durable && <button className="ghost" onClick={reset}>Reset demo data</button>}
        {d.cloud_fhir_enabled && <><h3>Cloud Healthcare publication (synthetic only)</h3>
          <p className="muted">Local save is separate from a verified cloud transaction. Stop active voice sessions before publishing.</p>
          {publicationError && <p className="issue" role="alert">{publicationError}</p>}
          <ul className="list">{(d.publications || []).map(v => <li key={v.visit_id}>{v.name} · {v.status.replaceAll("_", " ")} {v.evidence && (" · " + v.evidence.resource_count + " verified resources")} {role === "admin" && <button className="ghost" disabled={publishing !== null} onClick={() => publish(v.visit_id)}>{publishing === v.visit_id ? "Checking…" : v.status === "verified" ? "Recheck cloud" : "Publish / reconcile"}</button>}</li>)}</ul>
        </>}
      </section>
    </div>
  )
}
