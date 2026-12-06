import { useEffect, useState } from 'react'
import { getCode, setCode } from '../lib/access.js'

export default function AccessGate() {
  const [needed, setNeeded] = useState(false)
  const [value, setValue] = useState('')
  const [wrong, setWrong] = useState(false)
  useEffect(() => {
    const on = () => { setWrong(Boolean(getCode())); setNeeded(true) }
    window.addEventListener('vaaniseva-auth-required', on)
    return () => window.removeEventListener('vaaniseva-auth-required', on)
  }, [])
  if (!needed) return null
  const submit = (e) => {
    e.preventDefault()
    setCode(value.trim())
    window.location.reload()
  }
  return (
    <div className="gate" role="dialog" aria-modal="true" aria-labelledby="gate-title">
      <form className="card gate-card" onSubmit={submit}>
        <h2 id="gate-title">Enter access code</h2>
        <p className="muted">This VaaniSeva demo is protected. Ask the team for the access code.</p>
        {wrong && <p className="issue">That code did not work.</p>}
        <label htmlFor="gate-code" className="sr-only">Access code</label>
        <input id="gate-code" type="password" autoComplete="off" value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
        <button type="submit" className="rec">Continue</button>
      </form>
    </div>
  )
}
