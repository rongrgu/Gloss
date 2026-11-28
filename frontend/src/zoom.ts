// Pinch-to-zoom on the slide (DESIGN.md §9.1). The stage keeps its fitted layout size; zoom is a CSS transform
// `translate(tx, ty) scale(s)` with origin 0 0, so everything inside it (selection overlay, question markers)
// scales with it, and getBoundingClientRect-based geometry (selection, dialog anchors) keeps working.
// Pure helpers are unit-tested in zoom.test.ts.
import { useCallback, useEffect, useRef, useState } from 'react'

export const MIN_ZOOM = 0.5
export const MAX_ZOOM = 5
export type View = { s: number; tx: number; ty: number }
export const FIT: View = { s: 1, tx: 0, ty: 0 }

const clampN = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

/** Keep the slide in sight: zoomed out it stays centred in its box; zoomed in it always covers its box. */
export function clampView(v: View, w: number, h: number): View {
  const s = clampN(v.s, MIN_ZOOM, MAX_ZOOM)
  if (s <= 1) return { s, tx: (w * (1 - s)) / 2, ty: (h * (1 - s)) / 2 }
  return { s, tx: clampN(v.tx, w * (1 - s), 0), ty: clampN(v.ty, h * (1 - s), 0) }
}

/** Zoom by `factor` keeping the point (px, py) — relative to the stage's untransformed top-left — still. */
export function zoomAt(v: View, factor: number, px: number, py: number, w: number, h: number): View {
  const s = clampN(v.s * factor, MIN_ZOOM, MAX_ZOOM)
  const k = s / v.s
  return clampView({ s, tx: px - (px - v.tx) * k, ty: py - (py - v.ty) * k }, w, h)
}

export function panBy(v: View, dx: number, dy: number, w: number, h: number): View {
  return clampView({ ...v, tx: v.tx - dx, ty: v.ty - dy }, w, h)
}

/** Ctrl+wheel (trackpad pinch in Chrome / Firefox / Edge, or ctrl + mouse wheel) -> a zoom factor. */
export const wheelFactor = (deltaY: number) => Math.exp(-clampN(deltaY, -50, 50) * 0.01)

type GestureEvent = Event & { scale: number; clientX: number; clientY: number }

/**
 * Zoom the slide (`stage`) with a pinch over `area`, pan it with two fingers while zoomed in.
 * Resets when `resetKey` changes (the page). `onChange` runs after every change (to re-place dialogs).
 */
export function useSlideZoom(area: React.RefObject<HTMLElement | null>, stage: React.RefObject<HTMLElement | null>,
  resetKey: unknown, onChange: () => void) {
  const [view, setViewState] = useState<View>(FIT)
  const viewRef = useRef<View>(FIT)
  const changed = useRef(onChange)
  changed.current = onChange

  const apply = useCallback((v: View) => {
    viewRef.current = v
    const el = stage.current
    if (el) {
      el.style.transformOrigin = '0 0'
      el.style.transform = v.s === 1 ? '' : `translate(${v.tx}px, ${v.ty}px) scale(${v.s})`
    }
    setViewState(v)
    changed.current()
  }, [stage])

  const size = () => {
    const el = stage.current
    return el ? { w: el.offsetWidth, h: el.offsetHeight } : { w: 0, h: 0 }
  }
  /** Client coordinates -> the stage's untransformed coordinates (for zoomAt). */
  const local = (cx: number, cy: number) => {
    const el = stage.current
    if (!el) return { x: 0, y: 0 }
    const r = el.getBoundingClientRect()
    const v = viewRef.current
    return { x: v.tx + (cx - r.left), y: v.ty + (cy - r.top) }
  }

  const zoomBy = useCallback((factor: number, cx?: number, cy?: number) => {
    const { w, h } = size()
    if (!w) return
    const p = cx === undefined || cy === undefined ? { x: w / 2, y: h / 2 } : local(cx, cy)
    apply(zoomAt(viewRef.current, factor, p.x, p.y, w, h))
  }, [apply]) // eslint-disable-line react-hooks/exhaustive-deps
  const reset = useCallback(() => apply(FIT), [apply])

  useEffect(() => { if (viewRef.current !== FIT) apply(FIT) }, [resetKey]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const el = area.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      if (e.ctrlKey) { // pinch (or ctrl + wheel): ours, not the browser's page zoom
        e.preventDefault()
        zoomBy(wheelFactor(e.deltaY * (e.deltaMode === 1 ? 16 : 1)), e.clientX, e.clientY)
        return
      }
      if (viewRef.current.s > 1) { // zoomed in: two-finger scroll pans instead of turning the page
        e.preventDefault()
        e.stopImmediatePropagation()
        const { w, h } = size()
        const unit = e.deltaMode === 1 ? 16 : 1
        apply(panBy(viewRef.current, e.deltaX * unit, e.deltaY * unit, w, h))
      }
    }
    // Safari reports pinches as gesture events (scale relative to the start of the gesture)
    let start = 1
    const onGestureStart = (e: Event) => { e.preventDefault(); start = viewRef.current.s }
    const onGestureChange = (e: Event) => {
      e.preventDefault()
      const g = e as GestureEvent
      zoomBy((start * g.scale) / viewRef.current.s, g.clientX, g.clientY)
    }
    const prevent = (e: Event) => e.preventDefault()
    el.addEventListener('wheel', onWheel, { passive: false, capture: true })
    el.addEventListener('gesturestart', onGestureStart)
    el.addEventListener('gesturechange', onGestureChange)
    el.addEventListener('gestureend', prevent)
    return () => {
      el.removeEventListener('wheel', onWheel, { capture: true })
      el.removeEventListener('gesturestart', onGestureStart)
      el.removeEventListener('gesturechange', onGestureChange)
      el.removeEventListener('gestureend', prevent)
    }
  }, [area, zoomBy, apply]) // eslint-disable-line react-hooks/exhaustive-deps

  return { scale: view.s, zoomBy, reset, isZoomed: () => viewRef.current.s !== 1 }
}
