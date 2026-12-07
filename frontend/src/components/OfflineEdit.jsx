import { useState } from 'react'
const ANC = [['gestational_weeks','Pregnancy weeks'],['bp_systolic','Systolic BP'],['bp_diastolic','Diastolic BP'],['hb_g_dl','Hb (g/dL)'],['weight_kg','Weight (kg)'],['ifa_tablets_given','IFA tablets']]
const HBNC = [['newborn_age_days','Baby age (days)'],['newborn_weight_g','Baby weight (g)'],['temperature_c','Temperature (°C)'],['resp_rate','Respiratory rate']]
const SIGNS = {
  anc: ['vaginal_bleeding','convulsions','severe_abdominal_pain','severe_headache','blurred_vision','reduced_fetal_movement','leaking_fluid','fever','breathlessness'],
  hbnc: ['not_feeding','convulsions','chest_indrawing','lethargic','jaundice_palms_soles','umbilical_pus','skin_pustules'],
}
export default function OfflineEdit({note,online,onApply,onCancel}) {
  const v=note.visit
  const [fields,setFields]=useState({})
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const numbers=v.visit_type==='anc'?ANC:HBNC
  const signKey=v.visit_type==='anc'?'danger_signs':'newborn_danger_signs'
  const signs=fields[signKey]??v.draft[signKey]
  const boolKey=v.visit_type==='anc'?'oedema':'breastfeeding_ok'
  const boolVal=fields[boolKey]??v.draft[boolKey]
  const submit=async e=>{
    e.preventDefault();setError('')
    const payload={}
    for(const [k,val] of Object.entries(fields)){
      if(val===''){setError('Enter a measured value or cancel the correction.');return}
      payload[k]=numbers.some(([key])=>key===k)?Number(val):val
      if(typeof payload[k]==='number'&&!Number.isFinite(payload[k])){setError('Invalid number');return}
    }
    setBusy(true)
    try{
      const r=await fetch('/api/offline/notes/'+encodeURIComponent(note.id),{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:v.draft_revision,fields:payload})})
      const result=await r.json()
      if(!r.ok||!result.result?.ok){setError(result.result?.error||result.detail||'Correction refused');return}
      onApply(result.note)
    }catch{setError('Connection lost. Reopen the current revision before retrying. Nothing was confirmed.')}
    finally{setBusy(false)}
  }
  return <form onSubmit={submit} className="card">
    <h3>Correct measurements (not a save)</h3>
    <p className="muted">Identity is locked. Edit only measured or explicitly reported values. Apply online, then review the new record separately.</p>
    {numbers.map(([key,label])=><label key={key}>{label} <input type="number" step="any" value={fields[key]??v.draft[key]??''} onChange={e=>setFields({...fields,[key]:e.target.value})}/></label>)}
    <label>{v.visit_type==='anc'?'Oedema':'Breastfeeding going well'} <select value={boolVal==null?'':String(boolVal)} onChange={e=>setFields({...fields,[boolKey]:e.target.value==='true'})}><option value="" disabled>Not assessed</option><option value="true">Yes</option><option value="false">No</option></select></label>
    <fieldset><legend>Reported danger signs</legend>
      <p>{signs==null?'Not assessed':signs.length===0?'Explicitly none':'Reported signs selected'}</p>
      {SIGNS[v.visit_type].map(s=><label key={s}><input type="checkbox" checked={!!signs?.includes(s)} onChange={e=>setFields({...fields,[signKey]:e.target.checked?[...(signs||[]),s]:(signs||[]).filter(x=>x!==s)})}/>{s.replaceAll('_',' ')}</label>)}
      <button type="button" className="ghost" onClick={()=>setFields({...fields,[signKey]:[]})}>I explicitly assessed: no danger signs</button>
    </fieldset>
    {error&&<p role="alert" className="issue">{error}</p>}
    <button type="submit" disabled={!online||busy||!Object.keys(fields).length}>Apply corrections</button>
    <button type="button" className="ghost" disabled={busy} onClick={onCancel}>Cancel corrections</button>
  </form>
}
