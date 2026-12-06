import { describe, expect, it } from 'vitest'
import type { KeyboardEvent } from 'react'
import { isSendEnter } from './keys'

const ev = (key: string, o: { shiftKey?: boolean; isComposing?: boolean; keyCode?: number } = {}) =>
  ({ key, shiftKey: !!o.shiftKey, nativeEvent: { isComposing: !!o.isComposing, keyCode: o.keyCode ?? 13 } }) as unknown as KeyboardEvent

describe('isSendEnter', () => {
  it('sends on a plain Enter only', () => {
    expect(isSendEnter(ev('Enter'))).toBe(true)
    expect(isSendEnter(ev('Enter', { shiftKey: true }))).toBe(false)
    expect(isSendEnter(ev('a'))).toBe(false)
  })
  it('ignores the Enter that confirms an input-method word (Chrome and Safari)', () => {
    expect(isSendEnter(ev('Enter', { isComposing: true }))).toBe(false)
    expect(isSendEnter(ev('Enter', { keyCode: 229 }))).toBe(false)
  })
})
