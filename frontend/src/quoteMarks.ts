import { useCallback, useLayoutEffect, useState, type RefObject } from 'react'

/** Where a quote sits in a run of text pieces (the text nodes of a rendered explanation): start and end as
 *  (piece, offset), end exclusive. Whitespace is ignored on both sides, because a selection's text has line breaks
 *  between paragraphs and list items that the text nodes don't. The first occurrence wins. */
export function locate(pieces: string[], quote: string): { start: [number, number]; end: [number, number] } | null {
  const q = quote.replace(/\s+/g, '')
  if (!q) return null
  let flat = ''
  const at: [number, number][] = [] // flat index -> (piece, offset)
  pieces.forEach((p, i) => {
    for (let j = 0; j < p.length; j++) {
      if (/\s/.test(p[j])) continue
      flat += p[j]
      at.push([i, j])
    }
  })
  const k = flat.indexOf(q)
  if (k < 0) return null
  const [ei, ej] = at[k + q.length - 1]
  return { start: at[k], end: [ei, ej + 1] }
}

export type QuoteMark = { id: string; rects: { left: number; top: number; width: number; height: number }[] }

/** Rectangles (relative to `box`) under each thread's quote in the explanation, for underlines drawn in a layer
 *  above the text: the rendered Markdown is never touched, so selecting and asking work as before. Re-measured
 *  when the text, the quotes or the box size change. */
export function useQuoteMarks(box: RefObject<HTMLElement | null>, quotes: { id: string; quote: string }[], version: unknown) {
  const [marks, setMarks] = useState<QuoteMark[]>([])
  const key = quotes.map((q) => q.id + '\u0000' + q.quote).join('\u0001')

  const measure = useCallback(() => {
    const root = box.current
    if (!root) return
    const nodes: Text[] = []
    const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      // skip the layer itself and KaTeX's hidden MathML copy
      acceptNode: (n) => (n.parentElement?.closest('.qmarks, .katex-mathml') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
    })
    while (walk.nextNode()) nodes.push(walk.currentNode as Text)
    const pieces = nodes.map((n) => n.data)
    const origin = root.getBoundingClientRect()
    const out: QuoteMark[] = []
    for (const { id, quote } of quotes) {
      const loc = locate(pieces, quote)
      if (!loc) continue
      const r = document.createRange()
      r.setStart(nodes[loc.start[0]], loc.start[1])
      r.setEnd(nodes[loc.end[0]], loc.end[1])
      const rects = [...r.getClientRects()]
        .filter((c) => c.width > 1 && c.height > 1)
        .map((c) => ({ left: c.left - origin.left, top: c.top - origin.top, width: c.width, height: c.height }))
      if (rects.length) out.push({ id, rects })
    }
    setMarks(out)
  }, [box, key]) // eslint-disable-line react-hooks/exhaustive-deps

  useLayoutEffect(() => {
    measure()
    const el = box.current
    if (!el) return
    const ro = new ResizeObserver(() => measure())
    ro.observe(el)
    document.fonts?.ready.then(measure).catch(() => {})
    return () => ro.disconnect()
  }, [measure, version, box])

  /** The quote under a viewport point, if any (clicks and the hover cursor). */
  const hit = useCallback((x: number, y: number): string | null => {
    const root = box.current
    if (!root) return null
    const o = root.getBoundingClientRect()
    const px = x - o.left, py = y - o.top
    for (const m of marks) {
      if (m.rects.some((r) => px >= r.left && px <= r.left + r.width && py >= r.top && py <= r.top + r.height + 4)) return m.id
    }
    return null
  }, [box, marks])

  return { marks, hit }
}
