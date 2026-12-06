import { useEffect, useMemo, useRef, useState } from 'react'
import { api, followJob, type ChatInput, type ChatMatch, type ChatPreview, type FolderKind, type JobEvent } from './api'
import { Icon } from './Icon'
import { useT } from './i18n'
import { Markdown } from './Markdown'
import { go } from './route'

type Done = Extract<JobEvent, { type: 'done' }>
const SOURCES: Record<string, string> = { 'claude.ai': 'Claude.ai', chatgpt: 'ChatGPT', 'claude-code': 'Claude Code', text: 'Text' }

/** "Import earlier study chats" (DESIGN.md §18): chats from Claude.ai / ChatGPT / Claude Code / pasted text go
 *  into a course folder's study profile. */
export function ImportChatDialog({ folder, onClose }: { folder: string; onClose: () => void }) {
  const t = useT()
  const [folders, setFolders] = useState<{ path: string; kind: FolderKind }[] | null>(null)
  const [target, setTarget] = useState('')
  const [input, setInput] = useState<ChatInput | null>(null)
  const [paste, setPaste] = useState('')
  const [preview, setPreview] = useState<ChatPreview | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [filter, setFilter] = useState('')
  const [phase, setPhase] = useState<'idle' | 'reading' | 'running' | 'profile'>('idle')
  const [part, setPart] = useState<[number, number] | null>(null)
  const [merging, setMerging] = useState(false)
  // earlier imports of the same chat in the chosen course (by content, not title), and which to replace
  const [matches, setMatches] = useState<ChatMatch[]>([])
  const [replace, setReplace] = useState<Set<string>>(new Set())
  const [done, setDone] = useState<Done | null>(null)
  const [profileFailed, setProfileFailed] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const file = useRef<HTMLInputElement>(null)
  const busy = phase !== 'idle'

  useEffect(() => {
    api.libraryTree().then((xs) => {
      const ok = xs.filter((x) => x.path && x.kind !== 'group')
      setFolders(ok)
      if (ok.some((x) => x.path === folder)) setTarget(folder)
    }).catch((e) => setError(String(e.message ?? e)))
  }, [folder])
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && !busy && onClose()
    document.addEventListener('keydown', esc)
    return () => document.removeEventListener('keydown', esc)
  }, [onClose, busy])

  const load = async (x: ChatInput) => {
    setError(null)
    setPhase('reading')
    try {
      const p = await api.previewChat(x)
      setInput(x)
      setPreview(p)
      setPicked(new Set(p.conversations.length === 1 ? [p.conversations[0].id] : []))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setPhase('idle')
    }
  }
  const reset = () => { setInput(null); setPreview(null); setPicked(new Set()); setFilter('') }

  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (preview?.conversations ?? []).filter((c) => !q || c.title.toLowerCase().includes(q) || c.preview.toLowerCase().includes(q))
  }, [preview, filter])
  const chars = (preview?.conversations ?? []).filter((c) => picked.has(c.id)).reduce((n, c) => n + c.chars, 0)
  // an upper bound: when it is split, AI replies are shortened first, so the real count is often lower
  const parts = preview ? Math.max(1, Math.ceil(chars / preview.chunk)) : 0
  const tooLong = !!preview && parts > preview.max_chunks
  const keys = useMemo(() => [...new Set((preview?.conversations ?? []).filter((c) => picked.has(c.id)).flatMap((c) => c.keys))],
    [preview, picked])
  useEffect(() => {
    if (!target || !keys.length) { setMatches([]); return }
    let live = true
    api.matchChat(target, keys).then((r) => {
      if (!live) return
      setMatches(r.matches)
      setReplace(new Set(r.matches.filter((m) => m.overlap >= 0.5).map((m) => m.id))) // likely the same chat: on
    }).catch(() => setMatches([]))
    return () => { live = false }
  }, [target, keys])
  const toggle = (id: string) => setPicked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n })

  const start = async () => {
    if (!input || !target || !picked.size) return
    setError(null)
    setPhase('running')
    try {
      const all = preview && picked.size === preview.conversations.length
      const { job } = await api.importChat(input, target, all ? null : [...picked], matches.map((m) => m.id).filter((id) => replace.has(id)))
      await followJob(job.id, (ev) => {
        if (ev.type === 'phase' && ev.phase === 'profile') setPhase('profile')
        if (ev.type === 'phase' && ev.phase === 'read' && ev.parts) setPart([ev.part ?? 0, ev.parts])
        if (ev.type === 'phase' && ev.phase === 'merge') setMerging(true)
        if (ev.type === 'phase' && ev.phase === 'profile_failed') setProfileFailed(true)
        if (ev.type === 'done') setDone(ev)
        if (ev.type === 'error') setError(ev.message)
      })
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setPhase('idle')
    }
  }

  const imp = done?.import
  return (
    <div className="modal-back" onClick={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <form className="dialog chat-import" role="dialog" aria-modal="true" aria-label={t.importChat}
        onSubmit={(e) => { e.preventDefault(); start() }}>
        <h2>{t.importChat}</h2>
        {imp ? (
          <>
            <p>{t.importChatDone(imp.found)}</p>
            {profileFailed && <p className="warn">{t.importChatProfileFailed}</p>}
            {imp.summary && <Markdown text={imp.summary} className="chat-summary" />}
            {imp.studied.length > 0 && (
              <>
                <h3 className="sub">{t.importChatStudied}</h3>
                <ul className="chat-studied">{imp.studied.map((s, i) => <li key={i}><Markdown text={s.topic} /></li>)}</ul>
              </>
            )}
            <div className="dialog-actions">
              <button type="button" className="btn" onClick={onClose}>{t.close}</button>
              <button type="button" className="btn primary" onClick={() => { go({ name: 'home', folder: target }); onClose() }}>
                {t.importChatOpen}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="tip">{t.importChatIntro}</p>
            <label className="field">
              <span className="lbl">{t.importChatFolder}</span>
              {folders && !folders.length ? <p className="warn">{t.importChatNoFolder}</p> : (
                <select value={target} onChange={(e) => setTarget(e.target.value)} disabled={busy} aria-label={t.importChatFolder}>
                  <option value="" disabled>{t.importChatPick}</option>
                  {folders?.map((f) => <option key={f.path} value={f.path}>{f.path.split('/').join(' / ')}</option>)}
                </select>
              )}
            </label>

            <div className="field">
              <span className="lbl">{t.importChatSource}</span>
              {!preview ? (
                <>
                  <input ref={file} type="file" accept=".zip,.json,.jsonl,.pdf,.txt,.md,.markdown" hidden
                    onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) load({ file: f }) }} />
                  <button type="button" className="btn" disabled={busy} onClick={() => file.current?.click()}>
                    {phase === 'reading' ? <span className="spin" /> : <Icon name="doc" />}{t.importChatFile}
                  </button>
                  <textarea value={paste} onChange={(e) => setPaste(e.target.value)} rows={5} placeholder={t.importChatPaste}
                    aria-label={t.importChatPaste} disabled={busy} />
                  {paste.trim() && <button type="button" className="btn" disabled={busy} onClick={() => load({ text: paste })}>{t.importChatNext}</button>}
                  <p className="tip">{t.importChatHow}</p>
                </>
              ) : (
                <>
                  <span className="inline">
                    <span className="row-meta">{t.importChatFound(preview.conversations.length, SOURCES[preview.source] ?? preview.source)}</span>
                    <button type="button" className="linkbtn" disabled={busy} onClick={reset}>{t.importChatClear}</button>
                  </span>
                  {preview.conversations.length > 1 && (
                    <>
                      <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={t.importChatFilter} aria-label={t.importChatFilter} />
                      <ul className="chat-list">
                        {shown.map((c) => (
                          <li key={c.id}>
                            <label>
                              <input type="checkbox" checked={picked.has(c.id)} onChange={() => toggle(c.id)} disabled={busy} />
                              <span className="chat-title">{c.title}</span>
                              <span className="row-meta">{c.created_at ? c.created_at.slice(0, 10) + ' · ' : ''}{t.importChatMessages(c.messages)}</span>
                            </label>
                            {c.preview && <span className="chat-preview">{c.preview}</span>}
                          </li>
                        ))}
                      </ul>
                    </>
                  )}
                  {picked.size > 0 && <p className={parts > 1 ? 'warn' : 'tip'}>{t.importChatSelected(picked.size, parts, preview.model)}</p>}
                  {tooLong && <p className="err">{t.importChatTooLong(preview.max_chunks)}</p>}
                  {matches.map((m) => (
                    <label key={m.id} className="chat-replace">
                      <input type="checkbox" checked={replace.has(m.id)} disabled={busy}
                        onChange={() => setReplace((s) => { const n = new Set(s); if (n.has(m.id)) n.delete(m.id); else n.add(m.id); return n })} />
                      <span>{t.importChatReplace(m.title, m.created_at.slice(0, 10), Math.round(m.overlap * 100))}</span>
                    </label>
                  ))}
                </>
              )}
            </div>

            {(phase === 'running' || phase === 'profile') && (
              <p className="warn quiz-progress" role="status"><span className="spin" />{phase === 'profile' ? t.importChatProfile : merging ? t.importChatMerging
                : part && part[1] > 1 ? t.importChatPart(part[0], part[1]) : t.importChatRunning}</p>
            )}
            {error && <p className="err" role="alert">{error}</p>}
            <div className="dialog-actions">
              <button type="button" className="btn" disabled={busy} onClick={onClose}>{t.cancel}</button>
              <button className="btn primary" disabled={busy || !target || !picked.size || tooLong}>{t.importChatGo}</button>
            </div>
          </>
        )}
      </form>
    </div>
  )
}
