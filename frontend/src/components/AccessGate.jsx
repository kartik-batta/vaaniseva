import { useState } from 'react'

export default function AccessGate({ onLogin, onCancel }) {
  const [value, setValue] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setError('')
    try {
      const r = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: value.trim() }) })
      if (!r.ok) { setError((await r.json()).detail || 'Login failed'); return }
      setValue(''); onLogin(await r.json())
    } catch { setError('Could not reach the demo') }
    finally { setBusy(false) }
  }
  return <div className="gate" role="dialog" aria-modal="true" aria-labelledby="gate-title">
    <form className="card gate-card" onSubmit={submit}>
      <h2 id="gate-title">Enter access code</h2>
      <p className="issue"><strong>Synthetic prototype only.</strong> No real patient data or clinical use.</p>
      <p className="muted">Use your ASHA, ANM or administrator demo code. Your workspace is isolated.</p>
      {error && <p className="issue">{error}</p>}
      <label htmlFor="gate-code" className="sr-only">Access code</label>
      <input id="gate-code" type="password" autoComplete="off" value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
      <button type="submit" className="rec" disabled={busy || !value.trim()}>Continue</button>
      {onCancel && <button type="button" className="ghost" onClick={onCancel}>Cancel</button>}
    </form>
  </div>
}
