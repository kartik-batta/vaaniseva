// Voice notes recorded without a connection wait in IndexedDB until the phone is back online.
const DB = 'vaaniseva'
const STORE = 'notes'

const open = () => new Promise((resolve, reject) => {
  const req = indexedDB.open(DB, 1)
  req.onupgradeneeded = () => req.result.createObjectStore(STORE, { keyPath: 'id' })
  req.onsuccess = () => resolve(req.result)
  req.onerror = () => reject(req.error)
})

const tx = async (mode, fn) => {
  const db = await open()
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
  if (syncing || !navigator.onLine) return { sent: 0, failed: 0 }
  syncing = true
  let sent = 0
  let failed = 0
  try {
    for (const n of await listNotes()) {
      const qs = new URLSearchParams({ asha: n.ashaId, recorded_at: n.recordedAt })
      try {
        const r = await fetch(`/api/offline/notes?${qs}`, { method: 'POST', body: n.blob, headers: { 'Content-Type': 'audio/wav' } })
        if (r.ok) { await deleteNote(n.id); sent++ } else failed++
      } catch { failed++ }
    }
  } finally {
    syncing = false
  }
  return { sent, failed }
}
