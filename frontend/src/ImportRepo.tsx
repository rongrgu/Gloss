import { useEffect, useMemo, useState } from 'react'
import { api, type Course, type OwnerRepo, type RepoFile, type RepoListing } from './api'
import { useT } from './i18n'

const KB = (n: number) => (n < 1024 ? `${n} B` : n < 1024 * 1024 ? `${Math.round(n / 1024)} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`)
const msg = (e: unknown) => (e instanceof Error ? e.message : String(e))

type Owner = { owner: string; repos: OwnerRepo[] }
type Report = { done: string[]; skipped: string[]; failed: string[] }

/** "From GitHub" (DESIGN.md §20). A repository link: its files, picked one by one, become one lecture. An
 *  organisation or user link (github.com/<course-org>): its repositories, each imported as a lecture with the
 *  default pick of files. */
export function ImportRepoDialog({ folder, onClose, onImported }: {
  folder: string
  onClose: () => void
  onImported: (c: Course) => void
}) {
  const t = useT()
  const [url, setUrl] = useState('')
  const [listing, setListing] = useState<RepoListing | null>(null)
  const [owner, setOwner] = useState<Owner | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [title, setTitle] = useState('')
  const [filter, setFilter] = useState('')
  const [phase, setPhase] = useState<'idle' | 'fetching' | 'importing'>('idle')
  const [progress, setProgress] = useState<[number, number, string] | null>(null)
  const [report, setReport] = useState<Report | null>(null)
  const [error, setError] = useState<string | null>(null)
  const busy = phase !== 'idle'

  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && !busy && onClose()
    document.addEventListener('keydown', esc)
    return () => document.removeEventListener('keydown', esc)
  }, [onClose, busy])

  const clear = () => { setListing(null); setOwner(null); setReport(null); setFilter('') }
  const fetchLink = async () => {
    if (!url.trim()) return
    setError(null)
    clear()
    setPhase('fetching')
    try {
      const r = await api.repoFetch(url.trim(), folder)
      if (r.kind === 'owner') {
        setOwner(r)
        // everything not imported here yet; archived repos are usually last year's
        setPicked(new Set(r.repos.filter((x) => !x.imported && !x.archived).map((x) => x.name)))
      } else {
        setListing(r)
        setTitle(r.title)
        setPicked(new Set(r.files.filter((f) => f.selected).map((f) => f.path)))
      }
    } catch (e) {
      setError(msg(e))
    } finally {
      setPhase('idle')
    }
  }

  const importFiles = async () => {
    if (!listing || !picked.size) return
    setError(null)
    setPhase('importing')
    try {
      // reading order is the listing's order, not the order of clicks
      const files = listing.files.filter((f) => picked.has(f.path)).map((f) => f.path)
      onImported(await api.repoImport(listing.token, files, folder, title.trim() || listing.title))
    } catch (e) {
      setError(msg(e))
      setPhase('idle')
    }
  }
  const importRepos = async () => {
    if (!owner || !picked.size) return
    setError(null)
    setPhase('importing')
    const todo = owner.repos.filter((r) => picked.has(r.name))
    const rep: Report = { done: [], skipped: [], failed: [] }
    for (const [i, r] of todo.entries()) {
      setProgress([i + 1, todo.length, r.name])
      try {
        const l = await api.repoFetch(r.html_url, folder)
        if (l.kind !== 'repo') continue
        const files = l.files.filter((f) => f.selected).map((f) => f.path)
        if (!files.length) { rep.skipped.push(r.name); continue }
        await api.repoImport(l.token, files, folder, r.name)
        rep.done.push(r.name)
      } catch (e) {
        rep.failed.push(`${r.name}: ${msg(e)}`)
      }
    }
    setProgress(null)
    setReport(rep)
    setPhase('idle')
  }

  const shownFiles = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (listing?.files ?? []).filter((f) => !q || f.path.toLowerCase().includes(q))
  }, [listing, filter])
  const shownRepos = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return (owner?.repos ?? []).filter((r) => !q || r.name.toLowerCase().includes(q) || (r.description ?? '').toLowerCase().includes(q))
  }, [owner, filter])
  const shownKeys = listing ? shownFiles.map((f) => f.path) : shownRepos.map((r) => r.name)
  const toggle = (k: string) => setPicked((s) => { const n = new Set(s); if (n.has(k)) n.delete(k); else n.add(k); return n })
  const setAll = (on: boolean) => setPicked((s) => {
    const n = new Set(s)
    for (const k of shownKeys) if (on) n.add(k); else n.delete(k)
    return n
  })
  const kind = (f: RepoFile) => (f.todo ? t.repoKindTodo : t.repoKind[f.kind])
  const total = listing ? listing.files.length : owner ? owner.repos.length : 0

  return (
    <div className="modal-back" onClick={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <form className="dialog chat-import repo-import" role="dialog" aria-modal="true" aria-label={t.repoImport}
        onSubmit={(e) => { e.preventDefault(); if (listing) importFiles(); else if (owner && !report) importRepos(); else if (!report) fetchLink() }}>
        <h2>{t.repoImport}</h2>
        {report ? (
          <>
            <p>{t.repoReport(report.done.length)}</p>
            {report.skipped.length > 0 && <p className="tip">{t.repoSkipped(report.skipped.join('、'))}</p>}
            {report.failed.length > 0 && <p className="err">{t.repoFailed(report.failed.join('；'))}</p>}
            <div className="dialog-actions">
              <button type="button" className="btn primary" onClick={onClose}>{t.close}</button>
            </div>
          </>
        ) : (
          <>
            <p className="tip">{t.repoIntro}</p>
            <label className="field">
              <span className="lbl">{t.repoUrl}</span>
              <span className="inline">
                <input value={url} onChange={(e) => { setUrl(e.target.value); if (listing || owner) clear() }} disabled={busy}
                  placeholder="https://github.com/owner/repo" aria-label={t.repoUrl} autoFocus spellCheck={false} />
                {!listing && !owner && <button className="btn primary" disabled={busy || !url.trim()}>
                  {phase === 'fetching' ? <span className="spin" /> : null}{t.repoRead}</button>}
              </span>
            </label>
            {phase === 'fetching' && <p className="tip" role="status">{t.repoFetching}</p>}

            {listing && (
              <label className="field">
                <span className="lbl">{t.repoTitle}</span>
                <input value={title} onChange={(e) => setTitle(e.target.value)} disabled={busy} aria-label={t.repoTitle} />
              </label>
            )}
            {(listing || owner) && (
              <div className="field">
                <span className="inline">
                  <span className="lbl">{listing ? t.repoFiles(picked.size, total) : t.repoRepos(owner!.owner, picked.size, total)}</span>
                  <span className="acts">
                    <button type="button" className="linkbtn" disabled={busy} onClick={() => setAll(true)}>{t.selectAll}</button>
                    <button type="button" className="linkbtn" disabled={busy} onClick={() => setAll(false)}>{t.selectNone}</button>
                  </span>
                </span>
                {total > 8 && (
                  <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={listing ? t.repoFilter : t.repoFilterRepos}
                    aria-label={listing ? t.repoFilter : t.repoFilterRepos} />
                )}
                <ul className="chat-list">
                  {listing && shownFiles.map((f) => (
                    <li key={f.path}>
                      <label>
                        <input type="checkbox" checked={picked.has(f.path)} onChange={() => toggle(f.path)} disabled={busy} />
                        <span className="chat-title mono">{f.path}</span>
                        <span className={'row-meta' + (f.todo ? ' todo' : '')}>{kind(f)} · {KB(f.size)}</span>
                      </label>
                    </li>
                  ))}
                  {owner && shownRepos.map((r) => (
                    <li key={r.name}>
                      <label>
                        <input type="checkbox" checked={picked.has(r.name)} onChange={() => toggle(r.name)} disabled={busy} />
                        <span className="chat-title">{r.name}</span>
                        <span className="row-meta">
                          {[r.imported && t.repoImported, r.private && t.repoPrivate, r.archived && t.repoArchived,
                            r.updated_at?.slice(0, 10)].filter(Boolean).join(' · ')}
                        </span>
                      </label>
                      {r.description && <span className="chat-preview">{r.description}</span>}
                    </li>
                  ))}
                </ul>
                <p className="tip">{listing ? t.repoHow : t.repoHowOwner}</p>
              </div>
            )}
            {phase === 'importing' && (
              <p className="warn quiz-progress" role="status"><span className="spin" />
                {progress ? t.importingN(progress[0], progress[1], progress[2]) : t.repoImporting}</p>
            )}
            {error && <p className="err" role="alert">{error}</p>}
            <div className="dialog-actions">
              <button type="button" className="btn" disabled={busy} onClick={onClose}>{t.cancel}</button>
              {(listing || owner) && (
                <button className="btn primary" disabled={busy || !picked.size}>
                  {owner ? t.repoGoMany(picked.size) : t.repoGo}</button>
              )}
            </div>
          </>
        )}
      </form>
    </div>
  )
}
