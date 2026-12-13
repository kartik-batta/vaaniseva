import { useEffect, useState } from 'react'
import { getWorkspace, setWorkspace } from './lib/access.js'
import VoiceConsole from './components/VoiceConsole.jsx'
import Dashboard from './components/Dashboard.jsx'
import Recorder from './components/Recorder.jsx'
import VoiceNotes from './components/VoiceNotes.jsx'
import AccessGate from './components/AccessGate.jsx'
import ErrorBoundary from './components/ErrorBoundary.jsx'

export default function App() {
  const [tab, setTab] = useState('voice')
  const [session, setSession] = useState(null)
  const [loading, setLoading] = useState(true)
  const [switching, setSwitching] = useState(false)
  const [error, setError] = useState('')
  const [connected, setConnected] = useState(navigator.onLine)
  const [noteBusy,setNoteBusy] = useState(false)
  const accept = (s) => { setWorkspace(s.workspace); setSession(s); setTab(s.role === 'anm' ? 'dash' : 'voice'); setSwitching(false); setError('') }
  useEffect(() => {
    const expire = () => { setSession(null); setWorkspace('') }
    window.addEventListener('vaaniseva-auth-required', expire)
    const check = () => fetch('/api/session').then(r => r.ok ? r.json() : null).then(s => { if (s) accept(s) }).catch(() => {}).finally(() => setLoading(false))
    check()
    const up = () => { setConnected(true); if (!getWorkspace()) check() }
    const down = () => setConnected(false)
    window.addEventListener('online', up); window.addEventListener('offline', down)
    return () => { window.removeEventListener('vaaniseva-auth-required', expire); window.removeEventListener('online', up); window.removeEventListener('offline', down) }
  }, [])
  const logout = async () => {
    setTab('dash')
    const r = await fetch('/api/logout', { method: 'POST' })
    if (r.ok) { setWorkspace(''); setSession(null); setSwitching(false) }
    else setError('Stop active operations before signing out.')
  }
  if (loading) return <p className="muted pad">Loading session…</p>
  if (!session) return !connected ? <p className="issue pad">Offline shell available. Reconnect to verify your session before opening saved local notes. Existing recordings have not been erased.</p> : <AccessGate onLogin={accept} />
  const canCapture = session.role !== 'anm'
  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <img src="/icon.svg" alt="" width="36" height="36" />
          <div>
            <div className="brand-name">Vaani<span>Seva</span></div>
            <div className="brand-sub">वाणी सेवा · Voice for frontline care</div>
          </div>
        </div>
        <nav className="tabs" aria-label="Views">
          {canCapture && <button className={tab === 'voice' ? 'active' : ''} disabled={noteBusy} onClick={() => setTab('voice')}>ASHA voice console</button>}
          {canCapture && <button className={tab === 'notes' ? 'active' : ''} onClick={() => setTab('notes')}>Voice notes</button>}
          <button className={tab === 'dash' ? 'active' : ''} disabled={noteBusy} onClick={() => setTab('dash')}>ANM dashboard</button>
          {session.role === 'admin' && <button className={tab === 'rec' ? 'active' : ''} disabled={noteBusy} onClick={() => setTab('rec')}>Benchmark recorder</button>}
          {session.workspace !== 'local' && <><button disabled={noteBusy} onClick={() => { setTab('dash'); setSwitching(true) }}>Switch role</button><button disabled={noteBusy} onClick={logout}>Sign out</button></>}
        </nav>
      </header>
      <p className="issue pad" role="note"><strong>Synthetic prototype only.</strong> Do not enter real patient information. Not clinically validated; healthcare actions may be simulated. Do not rely on this app for clinical decisions.</p>
      <main><ErrorBoundary key={tab}>{{ voice: <VoiceConsole />, notes: <VoiceNotes onBusy={setNoteBusy} />, dash: <Dashboard role={session.role} />, rec: <Recorder /> }[tab]}</ErrorBoundary></main>
      {error && <p className="issue">{error}</p>}
      {switching && <AccessGate onLogin={accept} onCancel={() => setSwitching(false)} />}
      <footer className="foot">Prototype with synthetic data. Risk flags come from rules, not the AI; a medical officer makes every clinical decision.</footer>
    </div>
  )
}
