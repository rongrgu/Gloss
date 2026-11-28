import { describe, expect, it } from 'vitest'
import { clampView, FIT, MAX_ZOOM, MIN_ZOOM, panBy, wheelFactor, zoomAt } from './zoom'

const W = 800, H = 450

describe('slide zoom', () => {
  it('zooms around the pointer: the point under it stays put', () => {
    const v = zoomAt(FIT, 2, 200, 100, W, H)
    expect(v.s).toBe(2)
    // the stage point that was at (200, 100) is still at (200, 100): tx + 200 * s == 200
    expect(v.tx + 200 * v.s).toBeCloseTo(200)
    expect(v.ty + 100 * v.s).toBeCloseTo(100)
  })
  it('keeps the zoomed-in slide covering its box, and centres it when zoomed out', () => {
    const v = zoomAt(FIT, 2, 0, 0, W, H)
    expect(panBy(v, 10000, 10000, W, H)).toEqual({ s: 2, tx: -W, ty: -H }) // can't pan past the far edge
    expect(panBy(v, -10000, -10000, W, H)).toEqual({ s: 2, tx: 0, ty: 0 })
    const out = zoomAt(FIT, 0.5, 0, 0, W, H)
    expect(out).toEqual({ s: 0.5, tx: W / 4, ty: H / 4 })
  })
  it('stays within the zoom range', () => {
    expect(zoomAt(FIT, 100, 0, 0, W, H).s).toBe(MAX_ZOOM)
    expect(zoomAt(FIT, 0.001, 0, 0, W, H).s).toBe(MIN_ZOOM)
    expect(clampView({ s: 1, tx: 33, ty: -5 }, W, H)).toEqual(FIT)
  })
  it('turns pinch wheel deltas into gentle factors', () => {
    expect(wheelFactor(-10)).toBeGreaterThan(1) // fingers apart -> zoom in
    expect(wheelFactor(10)).toBeLessThan(1)
    expect(wheelFactor(-1000)).toBeCloseTo(wheelFactor(-50)) // one big jump is capped
  })
})
