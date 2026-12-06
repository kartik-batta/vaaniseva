const LABELS = {
  gestational_weeks: ['Pregnancy', (v) => `${v} weeks`],
  bp_systolic: null,
  bp_diastolic: null,
  hb_g_dl: ['Hb', (v) => `${v} g/dL`],
  weight_kg: ['Weight', (v) => `${v} kg`],
  oedema: ['Oedema', (v) => (v ? 'Yes' : 'No')],
  danger_signs: ['Danger signs', (v) => (v.length ? v.join(', ').replaceAll('_', ' ') : 'None')],
  ifa_tablets_given: ['IFA given', (v) => `${v} tablets`],
  td_dose: ['TD dose', (v) => v],
  newborn_age_days: ['Baby age', (v) => `${v} days`],
  newborn_weight_g: ['Baby weight', (v) => `${v} g`],
  temperature_c: ['Temperature', (v) => `${v} °C`],
  resp_rate: ['Breathing', (v) => `${v}/min`],
  breastfeeding_ok: ['Breastfeeding', (v) => (v ? 'Going well' : 'Problem')],
  newborn_danger_signs: ['Danger signs', (v) => (v.length ? v.join(', ').replaceAll('_', ' ') : 'None')],
  notes: ['Notes', (v) => v],
}

export default function ReadBack({ visit, changed }) {
  if (!visit || !visit.beneficiary) {
    return (
      <section className="card readback empty">
        <h2>Visit record</h2>
        <p>Start the visit and say both the beneficiary name and MCP card number.</p>
      </section>
    )
  }
  const d = visit.draft || {}
  const rows = []
  if (d.bp_systolic != null || d.bp_diastolic != null)
    rows.push(['BP', `${d.bp_systolic ?? '?'}/${d.bp_diastolic ?? '?'} mmHg`, changed.has('bp_systolic') || changed.has('bp_diastolic')])
  for (const [k, v] of Object.entries(d)) {
    const l = LABELS[k]
    if (l) rows.push([l[0], l[1](v), changed.has(k)])
  }
  return (
    <section className="card readback">
      <div className="rb-head">
        <div>
          <h2>{visit.beneficiary.name}</h2>
          <div className="muted">MCP {visit.beneficiary.mcp_card} · {visit.beneficiary.village} · {visit.visit_type === 'anc' ? 'Antenatal visit' : 'Newborn visit'}</div>
        </div>
        <span className={`pill risk-${visit.risk_level}`}>{visit.risk_level === 'none' ? (visit.screening_status === 'unknown' || !visit.complete ? 'Assessment incomplete' : 'No recorded flags') : `${visit.risk_level} risk`}</span>
      </div>
      <table className="fields">
        <tbody>
          {rows.map(([k, v, c]) => (
            <tr key={k} className={c ? 'changed' : ''}><th>{k}</th><td>{v}</td></tr>
          ))}
        </tbody>
      </table>
      {visit.unassessed_fields?.length > 0 && <p className="muted">Not assessed: {visit.unassessed_fields.join(", ").replaceAll("_", " ")}</p>}
      {visit.missing_fields?.length > 0 && <p className="missing">Still needed: {visit.missing_fields.join(', ').replaceAll('_', ' ')}</p>}
      {visit.issues?.map((i) => <p key={i} className="issue">Check: {i}</p>)}
      {visit.risk_flags?.length > 0 && (
        <ul className="flags">
          {visit.risk_flags.map((f) => (
            <li key={f.code} className={`risk-${f.severity}`}><strong>{f.message}</strong><span>{f.basis}</span></li>
          ))}
        </ul>
      )}
      <div className={`save-state ${visit.saved ? 'saved' : ''}`}>
        {visit.saved ? `Saved to FHIR store after ${visit.confirmed_via === 'voice' ? 'spoken' : 'on-screen'} confirmation` : !visit.identity_verified ? 'Verify name and MCP card' : visit.confirmation_state === 'awaiting_confirmation' ? 'Say confirm save / haan save karo' : visit.complete ? 'Review the exact record before confirming' : 'Collecting fields'}
      </div>
    </section>
  )
}
