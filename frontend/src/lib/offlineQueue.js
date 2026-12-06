// Voice notes recorded without a connection wait in IndexedDB until the phone is back online.
import { getWorkspace } from './access.js'
const dbName = (workspace) => `vaaniseva-notes-${workspace || 'unassigned'}`
const STORE = 'notes'

const open = (workspace = getWorkspace()) => new Promise((resolve, reject) => {
  const req = indexedDB.open(dbName(workspace), 1)
  req.onupgradeneeded = () => req.result.createObjectStore(STORE, { keyPath: 'id' })
  req.onsuccess = () => resolve(req.result)
  req.onerror = () => reject(req.error)
})

const tx = async (mode, fn, workspace = getWorkspace()) => {
  const db = await open(workspace)
  return new Promise((resolve, reject) => {
    const t = db.transaction(STORE, mode)
    const result = fn(t.objectStore(STORE))
    t.oncomplete = () => resolve(result?.result ?? result)
    t.onerror = () => reject(t.error)
  })
}

export const addNote = (blob, ashaId = 'asha-demo-01') =>
  tx('readwrite', (s) => s.put({ id: crypto.randomUUID(), blob, ashaId, recordedAt: new Date().toISOString() }))
export const listNotes = () => tx('readonly', (s) => s.getAll())
export const deleteNote = (id) => tx('readwrite', (s) => s.delete(id))

let syncing = false
export async function syncNotes() {
  if (syncing || !navigator.onLine || !getWorkspace()) return { sent: 0, failed: 0 }
  const workspace = getWorkspace()
  syncing = true
  let sent = 0
  let failed = 0
  try {
    for (const n of await tx('readonly', s => s.getAll(), workspace)) {
      if (getWorkspace() !== workspace) break
      const qs = new URLSearchParams({ asha: n.ashaId, recorded_at: n.recordedAt, client_note_id: n.id })
      try {
        const r = await fetch(`/api/offline/notes?${qs}`, { method: 'POST', body: n.blob, headers: { 'Content-Type': 'audio/wav', 'X-Workspace': workspace } })
        if (r.ok && (await r.json()).status !== 'processing') { await tx('readwrite', s => s.delete(n.id), workspace); sent++ } else failed++
      } catch { failed++ }
    }
  } finally {
    syncing = false
  }
  return { sent, failed }
}
