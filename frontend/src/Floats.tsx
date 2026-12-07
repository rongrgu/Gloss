import { useLayoutEffect, useRef, useState } from 'react'
import { isSendEnter } from './keys'
import { api, type Message, type Thread } from './api'
import { placePopup, type Box } from './geometry'
import { useT } from './i18n'
import { Icon } from './Icon'
import { Markdown } from './Markdown'
import { titleOf, type Sel } from './Stage'
import { describeTool, type AnswerStream } from './useSlide'

const isNarrow = () => window.matchMedia('(max-width:760px)').matches

/** Where a popup points: `sel` (0–1) within `box` (viewport px). Read lazily so it follows layout changes. */
export type Anchor = () => { box: Box; sel: Sel } | null

export const stageAnchor = (stage: React.RefObject<HTMLElement | null>, sel: Sel): Anchor => () =>
  stage.current ? { box: stage.current.getBoundingClientRect(), sel } : null
export const elementAnchor = (el: React.RefObject<HTMLElement | null>): Anchor => () =>
  el.current ? { box: el.current.getBoundingClientRect(), sel: { x: 0, y: 0, w: 1, h: 1 } } : null
export const fixedAnchor = (box: Box): Anchor => () => ({ box, sel: { x: 0, y: 0, w: 1, h: 1 } })

/** Where a dragged box goes: its grab point follows the pointer, kept inside the viewport below the top bar. */
export function dragTo(start: { left: number; top: number }, dx: number, dy: number,
  size: { width: number; height: number }, view: { width: number; height: number }, minTop: number) {
  const left = Math.min(Math.max(start.left + dx, 0), Math.max(view.width - size.width, 0))
  const top = Math.min(Math.max(start.top + dy, minTop), Math.max(view.height - 40, minTop)) // keep the header reachable
  return { left, top }
}

const HANDLE = '[data-drag]'
const NOT_HANDLE = 'button, input, textarea, select, a, img'

/** A fixed-position box placed next to its anchor. Re-placed whenever `tick` changes or it resizes — until the user
 *  drags it by its header (`data-drag`); then it stays where it was put. */
function Popup({ anchor, width, tick, z, className, children, onPointerDown, ...rest }: {
  anchor: Anchor
  width: number
  tick: number
  z: number
  className: string
  children: React.ReactNode
} & React.HTMLAttributes<HTMLDivElement>) {
  const el = useRef<HTMLDivElement>(null)
  const moved = useRef<{ left: number; top: number } | null>(null)
  const [, force] = useState(0)

  useLayoutEffect(() => {
    const box = el.current
    const a = anchor()
    if (!box || !a) return
    if (isNarrow()) {
      box.style.left = box.style.top = box.style.width = ''
      return
    }
    const bar = document.querySelector('.bar')?.getBoundingClientRect().bottom ?? 0
    if (moved.current) {
      const p = dragTo(moved.current, 0, 0, { width: box.offsetWidth, height: box.offsetHeight },
        { width: innerWidth, height: innerHeight }, bar + 8)
      box.style.left = p.left + 'px'
      box.style.top = p.top + 'px'
      return
    }
    const p = placePopup(a.box, a.sel, width, box.offsetHeight || 300,
      { width: innerWidth, height: innerHeight }, bar + 8)
    box.style.left = p.left + 'px'
    box.style.top = p.top + 'px'
    box.style.width = p.width + 'px'
  })
  useLayoutEffect(() => {
    // Height changes (streaming text) can push the box off-screen: re-place.
    const ro = new ResizeObserver(() => force((n) => n + 1))
    if (el.current) ro.observe(el.current)
    return () => ro.disconnect()
  }, [])
  void tick

  const grab = (e: React.PointerEvent<HTMLDivElement>) => {
    onPointerDown?.(e)
    const box = el.current
    const t = e.target as HTMLElement
    if (!box || e.button !== 0 || isNarrow() || !t.closest(HANDLE) || t.closest(NOT_HANDLE)) return
    e.preventDefault()
    const r = box.getBoundingClientRect()
    const start = { left: r.left, top: r.top }
    const bar = document.querySelector('.bar')?.getBoundingClientRect().bottom ?? 0
    box.classList.add('dragging')
    const move = (ev: PointerEvent) => {
      const p = dragTo(start, ev.clientX - e.clientX, ev.clientY - e.clientY, { width: r.width, height: r.height },
        { width: innerWidth, height: innerHeight }, bar + 8)
      moved.current = p
      box.style.left = p.left + 'px'
      box.style.top = p.top + 'px'
    }
    const up = () => {
      box.classList.remove('dragging')
      removeEventListener('pointermove', move)
      removeEventListener('pointerup', up)
      removeEventListener('pointercancel', up)
    }
    addEventListener('pointermove', move)
    addEventListener('pointerup', up)
    addEventListener('pointercancel', up)
  }
  return <div ref={el} className={'pop ' + className} style={{ zIndex: z }} onPointerDown={grab} {...rest}>{children}</div>
}

export function Composer({ anchor, quote, tick, z, onCancel, onSubmit }: {
  anchor: Anchor
  quote?: string // asking about a passage of the explanation
  tick: number
  z: number
  onCancel: () => void
  onSubmit: (q: string) => Promise<void>
}) {
  const [q, setQ] = useState('')
  const m = useT()
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const ta = useRef<HTMLTextAreaElement>(null)
  useLayoutEffect(() => { ta.current?.focus() }, [])
  const submit = async () => {
    if (!q.trim() || busy) return
    setBusy(true)
    setErr(null)
    try {
      await onSubmit(q.trim())
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
      setBusy(false)
    }
  }
  return (
    <Popup anchor={anchor} width={320} tick={tick} z={z} className="composer">
      <label htmlFor="ask" data-drag title={m.dragToMove}>{quote ? m.askQuote : m.askRegion}</label>
      {quote && <blockquote className="quote">{quote}</blockquote>}
      <textarea id="ask" ref={ta} value={q} placeholder={m.askPlaceholder}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (isSendEnter(e)) { e.preventDefault(); submit() }
          if (e.key === 'Escape') onCancel()
        }} />
      {err && <p className="err">{err}</p>}
      <div className="row">
        <button className="btn ghost" onClick={onCancel}>{m.cancel}</button>
        <button className="btn primary" onClick={submit} disabled={!q.trim() || busy}>{m.ask}</button>
      </div>
    </Popup>
  )
}

export function ChatBox({ cid, thread, stream, queuedBehind, anchor, tick, z, onFront, onMinimize, onDelete,
  onFollowUp, onRetry, onClip, onUnderstood }: {
  cid: string
  thread: Thread
  stream: AnswerStream | undefined
  queuedBehind: number | null // number of the question the page session is busy with
  anchor: Anchor
  tick: number
  z: number
  onFront: () => void
  onMinimize: () => void
  onDelete: () => void
  onFollowUp: (text: string) => Promise<void>
  onRetry: () => void
  onClip: (m: Message) => void
  onUnderstood: (v: boolean | null) => void // §15.2; clicking the active one again clears it
}) {
  const [draft, setDraft] = useState('')
  const m = useT()
  const body = useRef<HTMLDivElement>(null)
  const nearBottom = useRef(true)
  const t = thread

  useLayoutEffect(() => {
    // Follow the stream only if the user hasn't scrolled up.
    const b = body.current
    if (b && nearBottom.current) b.scrollTop = b.scrollHeight
  }, [t.messages.length, stream?.text])

  const send = async () => {
    const text = draft.trim()
    if (!text || (stream && stream.status !== 'error')) return
    setDraft('')
    nearBottom.current = true
    try {
      await onFollowUp(text)
    } catch {
      setDraft(text)
    }
  }
  const busy = !!stream && stream.status !== 'error'
  const status = stream?.status === 'answering' && stream.activity ? describeTool(stream.activity, m)
    : stream?.status === 'answering' && !stream.text ? m.answering
    : stream?.status === 'queued' ? m.queued(queuedBehind)
    : ''

  return (
    <Popup anchor={anchor} width={360} tick={tick} z={z}
      className="cbox" role="dialog" aria-label={m.question(t.n)} onPointerDown={onFront}>
      <div className="chead" data-drag title={m.dragToMove}>
        <span className="num">{t.n}</span>
        {t.rect ? (
          <img src={api.cropUrl(cid, t.id)} alt="" style={{ height: 36, maxWidth: 96, objectFit: 'contain', flex: 'none',
            borderRadius: 5, border: '1px solid var(--line)', background: '#fff' }} />
        ) : <span className="qsnip" title={t.quote ?? ''}>“{t.quote}”</span>}
        <span className="ttl">{titleOf(t, m.newQuestion)}</span>
        {t.understood !== null && (
          <span className={'umark ' + (t.understood ? 'got' : 'confused')} role="img"
            aria-label={t.understood ? m.gotIt : m.stillConfused} title={t.understood ? m.gotIt : m.stillConfused} />
        )}
        <button className="iconbtn" aria-label={m.deleteQuestion} title={m.delete} disabled={busy}
          onClick={() => confirm(m.deleteQuestionConfirm(t.n)) && onDelete()}><Icon name="trash" /></button>
        <button className="iconbtn" aria-label={m.minimizeQuestion} title={m.minimize} onClick={onMinimize}><Icon name="min" /></button>
      </div>
      <div className="cbody" ref={body}
        onScroll={(e) => { const b = e.currentTarget; nearBottom.current = b.scrollHeight - b.scrollTop - b.clientHeight < 90 }}>
        {t.messages.map((msg, i) => msg.role === 'user'
          ? <div key={msg.id} className="mq">{msg.content}</div>
          : (
            <div key={msg.id}>
              <Markdown className="ma" text={msg.content} />
              <div className="ma-actions">
                <button className="linkbtn" onClick={() => onClip(msg)}><Icon name="pen" />{m.clipToNotes}</button>
                {i === t.messages.length - 1 && !busy && (
                  <span className="umarks" role="group" aria-label={m.understoodLabel}>
                    {[true, false].map((v) => (
                      <button key={String(v)} className={'chipbtn ' + (v ? 'got' : 'confused')} aria-pressed={t.understood === v}
                        title={t.understood === v ? m.clearMark : undefined}
                        onClick={() => onUnderstood(t.understood === v ? null : v)}>
                        {v ? m.gotIt : m.stillConfused}
                      </button>
                    ))}
                  </span>
                )}
              </div>
            </div>
          ))}
        {stream?.text && <Markdown className="ma streaming" text={stream.text} />}
        {stream?.status === 'error' && (
          <div className="merr" role="alert">
            <span>{m.answerFailed}{stream.error}</span>
            <button className="btn" onClick={onRetry}>{m.retry}</button>
          </div>
        )}
      </div>
      <div className="status" aria-live="polite">{status}</div>
      <div className="cfoot">
        <input type="text" value={draft} placeholder={busy ? m.followUpWait : m.followUp}
          aria-label={m.followUpIn(t.n)} onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => { if (isSendEnter(e, { shift: true })) { e.preventDefault(); send() } }} />
        <button className="send" aria-label={m.sendFollowUp} onClick={send} disabled={busy || !draft.trim()}><Icon name="send" /></button>
      </div>
    </Popup>
  )
}
