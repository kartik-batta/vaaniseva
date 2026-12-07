// Local audio stays in IndexedDB until a durable saved receipt or explicit deletion.
import { getWorkspace } from './access.js'
const dbName = workspace => 'vaaniseva-notes-' + workspace
const STORE = 'notes'

const open = workspace => new Promise((resolve, reject) => {
  if (!workspace) return reject(new Error('No authenticated workspace'))
  const req = indexedDB.open(dbName(workspace), 1)
  req.onupgradeneeded = () => req.result.createObjectStore(STORE, { keyPath: 'id' })
  req.onsuccess = () => resolve(req.result)
  req.onerror = () => reject(req.error)
})

const tx = async (mode, fn, workspace = getWorkspace()) => {
  const db = await open(workspace)
  return new Promise((resolve, reject) => {
    let t, result
    try { t = db.transaction(STORE, mode); result = fn(t.objectStore(STORE)) }
    catch (e) { db.close(); reject(e); return }
    t.oncomplete = () => { db.close(); resolve(result?.result ?? result) }
    t.onerror = t.onabort = () => { db.close(); reject(t.error || new Error('Storage transaction aborted')) }
  })
}

export const addNote = (blob, ashaId = 'asha-demo-01', workspace = getWorkspace(), id = crypto.randomUUID()) =>
  tx('readwrite', s => s.put({ id, blob, ashaId, recordedAt: new Date().toISOString(), localStatus: 'waiting' }), workspace)
export const listNotes = () => tx('readonly', s => s.getAll())
export const deleteNote = id => tx('readwrite', s => s.delete(id))

// Never infer persistence from HTTP 200 alone. Failed extraction is retained for export.
export function receiptDecision(note, receipt) {
  if (!receipt || receipt.id !== note.id || !['processing','failed','needs_review','saved'].includes(receipt.status)) return 'retry'
  if (receipt.status === 'saved' && receipt.durable === true && receipt.visit?.saved === true && receipt.visit?.confirmed_revision) return 'delete'
  return receipt.status
}
async function applyReceipt(note, receipt, workspace) {
  const state = receiptDecision(note, receipt)
  if (state === 'delete') await tx('readwrite', s => s.delete(note.id), workspace)
  else if (state !== 'retry') await tx('readwrite', s => s.put({...note, localStatus: state}), workspace)
  return state
}
export async function reconcileNotes(receipts, workspace = getWorkspace()) {
  if (!workspace || getWorkspace() !== workspace || !Array.isArray(receipts)) return
  for (const n of await tx('readonly', s => s.getAll(), workspace)) {
    if (getWorkspace() !== workspace) break
    const receipt = receipts.find(r => r.id === n.id)
    if (receipt) await applyReceipt(n, receipt, workspace)
    // Missing server receipt after restart: retain the original ID and audio; allow
    // explicit retry, never silently make a replacement or discard the note.
  }
}
let syncing = false
export async function syncNotes({retryReviewed = false} = {}) {
  if (syncing || !navigator.onLine || !getWorkspace()) return { sent: 0, failed: 0 }
  const workspace = getWorkspace()
  syncing = true
  let sent = 0, failed = 0
  try {
    for (const n of await tx('readonly', s => s.getAll(), workspace)) {
      if (getWorkspace() !== workspace) break
      if (n.localStatus === 'saved' || (!retryReviewed && ['needs_review','failed'].includes(n.localStatus))) continue
      const qs = new URLSearchParams({ asha: n.ashaId, recorded_at: n.recordedAt, client_note_id: n.id })
      try {
        const r = await fetch('/api/offline/notes?' + qs, { method: 'POST', body: n.blob,
          signal: AbortSignal.timeout(120000), headers: { 'Content-Type': 'audio/wav', 'X-Workspace': workspace } })
        if (getWorkspace() !== workspace) break
        const state = r.ok ? await applyReceipt(n, await r.json(), workspace) : 'retry'
        if (['delete','saved','needs_review'].includes(state)) sent++
        else failed++
      } catch { failed++ }
    }
  } finally { syncing = false }
  return { sent, failed }
}
