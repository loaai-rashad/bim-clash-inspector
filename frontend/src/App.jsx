import { useEffect, useRef, useState } from 'react'
import * as api from './api'
import ClashViewer from './ClashViewer.jsx'

const SEV_BG = { high: 'bg-high', med: 'bg-med', low: 'bg-low' }
const SEV_TEXT = { high: 'text-high', med: 'text-med', low: 'text-low' }

const PRESET_QS = [
  'Show me the worst clashes',
  'Summarize the high-severity issues',
  'Which clashes involve MEP elements?',
  'What should we fix first and why?',
]

export default function App() {
  const [models, setModels] = useState([])
  const [modelId, setModelId] = useState(null)
  const [model, setModel] = useState(null)        // { meta, analysis }
  const [selectedId, setSelectedId] = useState(null)
  const [highlightIds, setHighlightIds] = useState([])
  const [tab, setTab] = useState('clashes')       // 'clashes' | 'chat'
  const [chat, setChat] = useState([])
  const [asking, setAsking] = useState(false)
  const [rfi, setRfi] = useState(null)
  const [rfiLoading, setRfiLoading] = useState(false)
  const pollRef = useRef(null)

  // ---- load model list ----
  useEffect(() => { api.listModels().then(setModels).catch(() => {}) }, [])

  // ---- load / poll the selected model until analysis is ready ----
  useEffect(() => {
    clearInterval(pollRef.current)
    if (!modelId) return
    let alive = true
    const load = () => api.getModel(modelId).then((m) => {
      if (!alive) return
      setModel(m)
      if (m.meta.status === 'analyzing') return
      clearInterval(pollRef.current)
    }).catch(() => {})
    load()
    pollRef.current = setInterval(load, 2000)
    return () => { alive = false; clearInterval(pollRef.current) }
  }, [modelId])

  const analysis = model?.analysis
  const status = model?.meta?.status
  const clashes = analysis?.clashes || []
  const selected = clashes.find((c) => c.id === selectedId) || null

  function pickModel(id) {
    setModelId(id); setModel(null); setSelectedId(null)
    setHighlightIds([]); setChat([]); setRfi(null)
  }

  function selectClash(id) {
    setSelectedId(id); setRfi(null)
    const c = clashes.find((x) => x.id === id)
    setHighlightIds(c ? [id] : [])
  }

  async function onUpload(e) {
    const files = Array.from(e.target.files || [])
    if (!files.length) return
    try {
      const meta = await api.uploadModel(files)
      const list = await api.listModels(); setModels(list)
      pickModel(meta.id)
    } catch (err) { alert('Upload failed: ' + err.message) }
    e.target.value = ''
  }

  async function removeModel(id, e) {
    e.stopPropagation()
    if (!confirm('Remove this model? (Bundled samples come back on restart.)')) return
    try {
      await api.deleteModel(id)
      if (id === modelId) { setModelId(null); setModel(null); setSelectedId(null); setChat([]); setRfi(null) }
      setModels(await api.listModels())
    } catch (err) { alert('Delete failed: ' + err.message) }
  }

  async function ask(q) {
    if (!q.trim() || !modelId) return
    setChat((c) => [...c, { role: 'user', text: q }])
    setAsking(true); setTab('chat')
    try {
      const r = await api.askModel(modelId, q)
      setChat((c) => [...c, { role: 'ai', text: r.answer, clashIds: r.clash_ids, source: r.source, cached: r.cached }])
      // highlight the clash ids the answer referenced
      setHighlightIds(r.clash_ids || [])
      if (r.clash_ids?.length) setSelectedId(r.clash_ids[0])
    } catch (err) {
      setChat((c) => [...c, { role: 'ai', text: 'Error: ' + err.message }])
    } finally { setAsking(false) }
  }

  async function genRfi() {
    if (!selected) return
    setRfiLoading(true)
    try { setRfi(await api.makeRfi(modelId, selected.id)) }
    catch (err) { alert('RFI failed: ' + err.message) }
    finally { setRfiLoading(false) }
  }

  const counts = clashes.reduce((a, c) => (a[c.severity] = (a[c.severity] || 0) + 1, a), {})

  return (
    <div className="h-full flex flex-col bg-bg text-text">
      {/* header */}
      <header className="flex items-center justify-between px-5 py-3 bg-surface border-b border-line">
        <div className="flex items-center gap-3">
          <img src="/devisionx-logo.png" alt="DevisionX" className="h-9 w-auto" />
          <span className="mx-1 text-line">|</span>
          <span className="font-semibold">BIM Clash Inspector</span>
          <span className="text-muted text-sm hidden md:inline">— As-Designed vs As-Built</span>
        </div>
        <div className="flex items-center gap-3 text-sm">
         
        </div>
      </header>

      <div className="flex-1 flex min-h-0">
        {/* left: models */}
        <aside className="w-64 shrink-0 bg-surface border-r border-line flex flex-col">
          <div className="p-4 border-b border-line">
            <label className="block">
              <span className="text-xs uppercase tracking-wide text-muted">Upload IFC</span>
              <input type="file" accept=".ifc" multiple onChange={onUpload}
                className="mt-2 block w-full text-xs text-muted file:mr-2 file:py-1.5 file:px-3
                  file:rounded file:border-0 file:bg-brand file:text-white file:cursor-pointer
                  hover:file:bg-brand-deep" />
              <span className="mt-1 block text-[11px] text-muted">
                Tip: select multiple discipline files (e.g. architecture + MEP) to federate &amp; clash across them.
              </span>
            </label>
          </div>
          <div className="p-3 overflow-y-auto scroll-thin flex-1">
            <div className="text-xs uppercase tracking-wide text-muted px-1 mb-2">Models</div>
            {models.map((m) => (
              <div key={m.id}
                className={`group relative rounded mb-1 transition
                  ${m.id === modelId ? 'bg-brand' : 'hover:bg-surface-2'}`}>
                <button onClick={() => pickModel(m.id)}
                  className={`w-full text-left px-3 py-2 pr-8 text-sm
                    ${m.id === modelId ? 'text-white' : 'text-text'}`}>
                  <div className="font-medium truncate">{m.name}</div>
                  <div className={`text-xs ${m.id === modelId ? 'text-white/80' : 'text-muted'}`}>
                    {m.status === 'ready' ? `${m.clash_count} clashes` :
                     m.status === 'analyzing' ? 'analyzing…' :
                     m.status === 'error' ? 'error' : m.status}
                    {m.is_sample && ' · sample'}
                  </div>
                </button>
                <button onClick={(e) => removeModel(m.id, e)} title="Remove model"
                  className={`absolute top-1.5 right-1.5 w-6 h-6 rounded flex items-center justify-center
                    text-base leading-none opacity-0 group-hover:opacity-100 transition
                    ${m.id === modelId ? 'text-white/80 hover:bg-white/25'
                                       : 'text-muted hover:bg-line hover:text-high'}`}>
                  ✕
                </button>
              </div>
            ))}
            {models.length === 0 && <div className="text-muted text-sm px-1">No models yet.</div>}
          </div>
        </aside>

        {/* center: 3D viewer */}
        <main className="flex-1 min-w-0 relative bg-bg">
          {analysis && status === 'ready' ? (
            <ClashViewer analysis={analysis} selectedId={selectedId}
              highlightIds={highlightIds} onSelect={selectClash} autoRotate={!selectedId} />
          ) : (
            <div className="absolute inset-0 flex items-center justify-center text-muted">
              {!modelId ? 'Select or upload an IFC model to begin.'
               : status === 'analyzing' ? (
                <div className="text-center">
                  <div className="w-3 h-3 rounded-full bg-brand-bright mx-auto mb-3 animate-pulse-dot" />
                  Computing clashes from geometry…
                </div>
               ) : status === 'error' ? `Analysis error: ${model?.meta?.error}` : 'Loading…'}
            </div>
          )}
          {analysis && status === 'ready' && (
            <div className="absolute top-3 left-3 bg-surface/85 backdrop-blur px-3 py-2 rounded-lg border border-line text-xs">
              <div className="font-semibold">{model.meta.name}</div>
              <div className="text-muted">{analysis.element_count} elements · {analysis.clash_count} clashes</div>
              <div className="flex gap-2 mt-1">
                {['high', 'med', 'low'].map((s) => counts[s] ? (
                  <span key={s} className={`${SEV_TEXT[s]} font-medium`}>{counts[s]} {s}</span>
                ) : null)}
              </div>
            </div>
          )}
        </main>

        {/* right: clashes / chat */}
        <aside className="w-96 shrink-0 bg-surface border-l border-line flex flex-col">
          <div className="flex border-b border-line">
            {['clashes', 'chat'].map((t) => (
              <button key={t} onClick={() => setTab(t)}
                className={`flex-1 py-2.5 text-sm font-medium capitalize transition
                  ${tab === t ? 'text-brand-bright border-b-2 border-brand-bright' : 'text-muted hover:text-text'}`}>
                {t === 'chat' ? 'Ask AI' : 'Clashes'}
              </button>
            ))}
          </div>

          {tab === 'clashes' ? (
            <div className="flex-1 overflow-y-auto scroll-thin">
              {clashes.map((c) => (
                <button key={c.id} onClick={() => selectClash(c.id)}
                  className={`w-full text-left px-4 py-3 border-b border-line/60 transition
                    ${selectedId === c.id ? 'bg-surface-2' : 'hover:bg-surface-2/50'}`}>
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-xs text-muted">{c.id}</span>
                    <span className={`text-xs font-semibold px-1.5 py-0.5 rounded text-white ${SEV_BG[c.severity]}`}>
                      {c.severity} · {c.severity_score}
                    </span>
                  </div>
                  <div className="text-sm mt-1">
                    {c.element_a.type} <span className="text-muted">✕</span> {c.element_b.type}
                  </div>
                  <div className="text-xs text-muted mt-0.5">{c.severity_reason}</div>
                </button>
              ))}
              {status === 'ready' && clashes.length === 0 &&
                <div className="p-4 text-muted text-sm">No clashes detected in this model.</div>}
            </div>
          ) : (
            <div className="flex-1 flex flex-col min-h-0">
              <div className="flex-1 overflow-y-auto scroll-thin p-4 space-y-3">
                {chat.length === 0 && (
                  <div className="text-muted text-sm">Ask about the clashes in plain language.</div>
                )}
                {chat.map((m, i) => (
                  <div key={i} className={m.role === 'user' ? 'text-right' : ''}>
                    <div className={`inline-block px-3 py-2 rounded-lg text-sm whitespace-pre-wrap max-w-[90%]
                      ${m.role === 'user' ? 'bg-brand text-white' : 'bg-surface-2 text-text'}`}>
                      {m.text}
                      {m.role === 'ai' && m.source && (
                        <div className="text-[10px] text-muted mt-1">
                          {m.source === 'offline' ? '⚡ offline answer' : m.cached ? '✓ cached' : '✓ grounded'}
                          {m.clashIds?.length ? ` · ${m.clashIds.join(', ')}` : ''}
                        </div>
                      )}
                    </div>
                  </div>
                ))}
                {asking && <div className="text-muted text-sm animate-pulse-dot">thinking…</div>}
              </div>
              <div className="p-3 border-t border-line">
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {PRESET_QS.map((q) => (
                    <button key={q} onClick={() => ask(q)} disabled={asking || status !== 'ready'}
                      className="text-xs px-2 py-1 rounded bg-surface-2 text-muted hover:text-text disabled:opacity-40">
                      {q}
                    </button>
                  ))}
                </div>
                <ChatInput onSend={ask} disabled={asking || status !== 'ready'} />
              </div>
            </div>
          )}

          {/* selected clash detail + RFI */}
          {selected && (
            <div className="border-t border-line p-4 bg-surface-2/40 max-h-[45%] overflow-y-auto scroll-thin">
              <div className="flex items-center justify-between mb-2">
                <span className="font-mono text-xs text-muted">{selected.id}</span>
                <span className={`text-xs font-semibold px-1.5 py-0.5 rounded text-white ${SEV_BG[selected.severity]}`}>
                  {selected.severity}
                </span>
              </div>
              <div className="text-sm space-y-1">
                <Row k="Element A" v={`${selected.element_a.type} '${selected.element_a.name}'`} />
                <Row k="Element B" v={`${selected.element_b.type} '${selected.element_b.name}'`} />
                <Row k="Storey" v={selected.storey} />
                <Row k="Penetration" v={`${selected.penetration_mm} mm`} />
                <Row k="Disciplines" v={selected.disciplines.join(' ↔ ')} />
              </div>
              {!rfi ? (
                <button onClick={genRfi} disabled={rfiLoading}
                  className="mt-3 w-full py-2 rounded bg-brand hover:bg-brand-deep text-white text-sm font-medium disabled:opacity-50">
                  {rfiLoading ? 'Drafting RFI…' : 'Generate RFI'}
                </button>
              ) : (
                <div className="mt-3 bg-surface rounded-lg border border-line p-3 text-sm">
                  <div className="font-semibold text-brand-bright mb-1">{rfi.title}</div>
                  <Row k="Priority" v={rfi.priority} />
                  <Row k="Discipline" v={rfi.discipline} />
                  <Row k="Location" v={rfi.location} />
                  <div className="mt-2 text-muted text-xs uppercase">Description</div>
                  <div>{rfi.description}</div>
                  <div className="mt-2 text-muted text-xs uppercase">Suggested action</div>
                  <div>{rfi.suggested_action}</div>
                  <div className="mt-2 text-muted text-xs uppercase">Question</div>
                  <div>{rfi.question}</div>
                  <a href={api.rfiPdfUrl(modelId, selected.id)} target="_blank" rel="noreferrer"
                    className="mt-3 inline-block px-3 py-1.5 rounded bg-surface-2 hover:bg-line text-sm">
                    ⬇ Download RFI PDF
                  </a>
                  <div className="text-[10px] text-muted mt-2">
                    {rfi.source === 'offline' ? '⚡ drafted offline' : '✓ drafted by Gemini'}
                  </div>
                </div>
              )}
            </div>
          )}
        </aside>
      </div>
    </div>
  )
}

function Row({ k, v }) {
  return (
    <div className="flex gap-2">
      <span className="text-muted text-xs w-24 shrink-0">{k}</span>
      <span className="text-sm">{v}</span>
    </div>
  )
}

function ChatInput({ onSend, disabled }) {
  const [v, setV] = useState('')
  return (
    <form onSubmit={(e) => { e.preventDefault(); onSend(v); setV('') }} className="flex gap-2">
      <input value={v} onChange={(e) => setV(e.target.value)} disabled={disabled}
        placeholder="Ask about the clashes…"
        className="flex-1 bg-surface-2 border border-line rounded px-3 py-2 text-sm outline-none
          focus:border-brand-bright disabled:opacity-50" />
      <button type="submit" disabled={disabled || !v.trim()}
        className="px-3 py-2 rounded bg-brand hover:bg-brand-deep text-white text-sm disabled:opacity-40">
        Send
      </button>
    </form>
  )
}
