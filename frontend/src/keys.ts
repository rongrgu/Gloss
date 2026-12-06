import type { KeyboardEvent } from 'react'

/** Enter that sends, not Enter that picks a word in an input method (Chinese / Japanese IME).
 *  Chrome marks the IME's Enter with `isComposing`; Safari fires it after compositionend, with
 *  isComposing false but keyCode 229 ("processed by the IME"). */
export function isSendEnter(e: KeyboardEvent, { shift = false } = {}): boolean {
  if (e.key !== 'Enter' || (!shift && e.shiftKey)) return false
  const n = e.nativeEvent
  return !(n.isComposing || n.keyCode === 229)
}
