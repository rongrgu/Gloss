import { describe, expect, it } from 'vitest'
import { locate } from './quoteMarks'

describe('locate', () => {
  const pieces = ['冲突时怎么办（课件之外补充）', '：Git 会在文件里标出 ', '<<<<<<<', '、', '=======']
  it('finds a quote inside one piece', () => {
    expect(locate(pieces, '冲突时怎么办（课件之外补充）')).toEqual({ start: [0, 0], end: [0, 14] })
  })
  it('spans pieces and ignores whitespace and line breaks from the selection', () => {
    expect(locate(pieces, '补充）\n：Git 会在文件里标出\n<<<<<<<')).toEqual({ start: [0, 11], end: [2, 7] })
  })
  it('returns null when the text is not there', () => {
    expect(locate(pieces, 'rebase')).toBeNull()
    expect(locate(pieces, '   ')).toBeNull()
  })
})
