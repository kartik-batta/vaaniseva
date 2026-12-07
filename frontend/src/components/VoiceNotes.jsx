import { useEffect, useRef, useState } from 'react'
import { TurnRecorder } from '../lib/wav.js'
import { addNote, listNotes, syncNotes, reconcileNotes, deleteNote } from '../lib/offlineQueue.js'
import ReadBack from './ReadBack.jsx'
import OfflineEdit from './OfflineEdit.jsx'
import { getWorkspace } from '../lib/access.js'

const NO_CHANGES = new Set()

export default function VoiceNotes({ onBusy = () => {} }) {
  const [pending, setPending] = useState([])
  const [busy, setBusy] = useState(false)
  const [unsaved, setUnsaved] = useState(null)
  const [editing, setEditing] = useState(null)
  const editingRef = useRef(null)
  editingRef.current = editing
  const scope = useRef(getWorkspace())
  const [notes, setNotes] = useState([])
  const [recording, setRecording] = useState(false)
  const [online, setOnline] = useState(navigator.onLine)
  const [msg, setMsg] = useState('')
  const rec = useRef(null)

  const refresh = async () => {
    try {
      if (getWorkspace() !== scope.current) return
      if (navigator.onLine) {
        const r = await fetch('/api/offline/notes',{signal:AbortSignal.timeout(15000)})
        if (r.ok) {
          const rows=await r.json()
          if(getWorkspace()!==scope.current)return
          if(Array.isArray(rows)){if(!editingRef.current)setNotes(rows);await reconcileNotes(rows,scope.current)}
        }
      }
    } catch { /* retain all local recordings */ }
    try { if(getWorkspace()===scope.current)setPending(await listNotes()) }
    catch {setMsg('Local storage unavailable. Do not discard an unsaved recording.')}
  }
  const sync=async(manual=false)=>{
    if(getWorkspace()!==scope.current)return
    setBusy(true);setMsg('Syncing…')
    try{
      const {sent,failed}=await syncNotes({retryReviewed:manual})
      setMsg(failed?sent+' received; '+failed+' not verified. Audio retained.':sent?sent+' received for review; audio retained until durable save.':'No new receipts. Local audio retained.')
    }catch{setMsg('Sync failed. Local audio retained.')}
    finally{await refresh();setBusy(false)}
  }
  useEffect(()=>{
    refresh()
    const up=()=>{setOnline(true);if(!editingRef.current)sync()}
    const down=()=>setOnline(false)
    window.addEventListener('online',up);window.addEventListener('offline',down)
    return()=>{window.removeEventListener('online',up);window.removeEventListener('offline',down);rec.current?.stream?.getTracks().forEach(t=>t.stop())}
  },[])
  useEffect(()=>{
    const blocked=recording||busy||!!unsaved||!!editing
    onBusy(blocked)
    const warn=e=>{e.preventDefault();e.returnValue=''}
    if(blocked)window.addEventListener('beforeunload',warn)
    return()=>{onBusy(false);window.removeEventListener('beforeunload',warn)}
  },[recording,busy,unsaved,editing])
  const keep=async take=>{
    try{
      await addNote(take.blob,'asha-demo-01',scope.current,take.id)
      setUnsaved(null);setMsg(take.truncated?'Recording limit reached. Prefix saved; review completeness.':'Audio saved on this phone; not a clinical record.')
      if(navigator.onLine)await sync();else await refresh()
    }catch{setUnsaved(take);setMsg('Could not store audio. Retry storage or export before leaving.')}
  }
  const toggle=async()=>{
    if(!recording){
      rec.current=new TurnRecorder();setBusy(true)
      try{await rec.current.start();setRecording(true);setMsg('')}catch(e){rec.current?.stream?.getTracks().forEach(t=>t.stop());setMsg('Microphone: '+e.message)}
      finally{setBusy(false)}
      return
    }
    setBusy(true)
    try{const take={...await rec.current.stop(),id:crypto.randomUUID()};setRecording(false);await keep(take)}
    catch{setMsg('Could not finalize recording. Try stopping again; do not leave this screen.')}
    finally{setBusy(false)}
  }
  const exportAudio=n=>{
    const url=URL.createObjectURL(n.blob)
    const a=document.createElement('a');a.href=url;a.download='synthetic-note-'+n.id+'.wav';a.click()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  const confirm=async(id,revision)=>{
    setBusy(true)
    try{
      const response=await fetch('/api/offline/notes/'+id+'/confirm?revision='+encodeURIComponent(revision),{method:'POST'})
      const r=await response.json()
      setMsg(response.ok&&r.result?.ok?'Saved. Check follow-up actions below if needed.':r.result?.error||r.detail||'Could not save')
    }catch{setMsg('Save outcome unknown. Reconnect and check the same record before retrying.')}
    finally{await refresh();setBusy(false)}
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
        <p className="muted">No connection for a live conversation? Record the whole visit as one voice note. It stays on this phone and is sent when the signal returns while this tab is open, or when you press sync. Nothing is saved until you check the record and confirm it.</p>
        <div className="rec-bar">
          <button className={recording ? 'rec on' : 'rec'} disabled={busy || !!unsaved || !!editing} onClick={toggle}>{recording ? 'Stop and keep note' : 'Record voice note'}</button>
          <span className={`pill ${online ? 'risk-none' : 'risk-moderate'}`}>{online ? 'Online' : 'Offline'}</span>
          <span className="muted">{pending.length} local recording(s) retained</span>
          {pending.length > 0 && online && <button className="ghost" disabled={busy || recording || !!editing} onClick={()=>sync(true)}>Sync / check receipts</button>}
        </div>
        {msg && <p className="note" role="status">{msg}</p>}
        {unsaved && <div className="issue"><button onClick={()=>keep(unsaved)}>Retry local storage</button><button onClick={()=>exportAudio(unsaved)}>Export unsaved audio</button><button onClick={()=>{if(window.confirm('Discard this unsaved synthetic recording?'))setUnsaved(null)}}>Discard</button></div>}
        <p className="muted">Keep this tab open to record while offline. After reload, reconnect to authenticate. Clearing browser data may erase local recordings. Synthetic data only.</p>
        {pending.map(n=><div key={n.id} className="rec-bar"><span>{n.localStatus || 'waiting'} · {new Date(n.recordedAt).toLocaleTimeString()}</span><button className="ghost" disabled={busy || recording} onClick={()=>exportAudio(n)}>Export audio</button><button className="ghost" disabled={busy || recording} onClick={async()=>{if(window.confirm('Delete this local audio? A memory-only or failed server record may be lost.')){try{await deleteNote(n.id);await refresh()}catch{setMsg('Could not delete local recording')}}}}>Delete local copy</button></div>)}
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
          {n.status === 'needs_review' && n.visit?.identity_verified && (editing === n.id ? <OfflineEdit key={n.visit.draft_revision} note={n} online={online} onCancel={()=>{setEditing(null);refresh()}} onApply={updated=>{setNotes(old=>old.map(row=>row.id===updated.id?updated:row));setEditing(null);setMsg('Corrections applied. Review the new revision before confirming.')}}/> : <button className="ghost" disabled={busy || recording || !!editing} onClick={()=>setEditing(n.id)}>Correct extracted values</button>)}
          {n.status === 'needs_review' && n.visit?.complete && n.visit?.identity_verified && !editing && (
            <div className="rec-bar"><button className="rec" disabled={!online || busy || recording} onClick={() => confirm(n.id, n.visit.draft_revision)}>I verified the name, MCP and every value: save</button><span className="muted">Correct any wrong value before confirming. No save occurs during editing.</span></div>
          )}
          {n.status === 'needs_review' && n.visit && !n.visit.complete && (
            <p className="missing">Cannot save yet: {[...n.visit.missing_fields, ...n.visit.issues].join(', ').replaceAll('_', ' ')}. Correct missing measurements before confirming.</p>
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
