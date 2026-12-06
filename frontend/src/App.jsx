import { useState } from 'react'
import VoiceConsole from './components/VoiceConsole.jsx'
import Dashboard from './components/Dashboard.jsx'
import Recorder from './components/Recorder.jsx'
import VoiceNotes from './components/VoiceNotes.jsx'
import AccessGate from './components/AccessGate.jsx'
import ErrorBoundary from './components/ErrorBoundary.jsx'

export default function App() {
  const [tab, setTab] = useState('voice')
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
          <button className={tab === 'voice' ? 'active' : ''} onClick={() => setTab('voice')}>ASHA voice console</button>
          <button className={tab === 'notes' ? 'active' : ''} onClick={() => setTab('notes')}>Voice notes</button>
          <button className={tab === 'dash' ? 'active' : ''} onClick={() => setTab('dash')}>ANM dashboard</button>
          <button className={tab === 'rec' ? 'active' : ''} onClick={() => setTab('rec')}>Benchmark recorder</button>
        </nav>
      </header>
      <main><ErrorBoundary key={tab}>{{ voice: <VoiceConsole />, notes: <VoiceNotes />, dash: <Dashboard />, rec: <Recorder /> }[tab]}</ErrorBoundary></main>
      <AccessGate />
      <footer className="foot">Prototype with synthetic data. Risk flags come from rules, not the AI; a medical officer makes every clinical decision.</footer>
    </div>
  )
}
