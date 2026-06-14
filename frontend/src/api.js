// Data layer for the BIM Clash Inspector. Talks to FastAPI over the Vite dev
// proxy (/api -> http://127.0.0.1:8000), single-origin in production.

const BASE = '/api'

async function jx(res) {
  if (!res.ok) {
    let msg = res.statusText
    try { const j = await res.json(); if (j?.detail) msg = j.detail } catch { /* non-JSON */ }
    throw new Error(msg)
  }
  return res.json()
}

const getJSON = (url) => fetch(url).then(jx)
const sendJSON = (url, method, body) =>
  fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }).then(jx)

export const listModels = async () => (await getJSON(`${BASE}/models`)).models
export const getModel = (id) => getJSON(`${BASE}/models/${id}`)
export const deleteModel = (id) => fetch(`${BASE}/models/${id}`, { method: 'DELETE' }).then(jx)

// Accepts a single File or an array of Files (federated discipline models).
export function uploadModel(files, name) {
  const list = Array.isArray(files) ? files : [files]
  const fd = new FormData()
  for (const f of list) fd.append('ifc', f)
  if (name) fd.append('name', name)
  return fetch(`${BASE}/models`, { method: 'POST', body: fd }).then(jx)
}

export const askModel = (id, question) => sendJSON(`${BASE}/models/${id}/ask`, 'POST', { question })
export const makeRfi = (id, clashId) => sendJSON(`${BASE}/models/${id}/clashes/${clashId}/rfi`, 'POST', {})
export const rfiPdfUrl = (id, clashId) => `${BASE}/models/${id}/clashes/${clashId}/rfi.pdf`
export const ifcUrl = (id) => `${BASE}/models/${id}/ifc`
