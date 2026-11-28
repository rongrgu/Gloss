import { describe, expect, it } from 'vitest'
import { escapeMoney } from './mathText'

describe('escapeMoney', () => {
  it('escapes dollar signs that are money', () => {
    expect(escapeMoney('discounting $1 over $N$ years')).toBe('discounting \\$1 over $N$ years')
    expect(escapeMoney('pays $1 at maturity.')).toBe('pays \\$1 at maturity.')
    expect(escapeMoney('Costs $5 and $6 are not math')).toBe('Costs \\$5 and \\$6 are not math')
    expect(escapeMoney('from $1,000-$2,000')).toBe('from \\$1,000-\\$2,000')
  })
  it('keeps real formulas', () => {
    for (const s of ['$2 + 3$ is', 'the date-$t$ price of an $N$-year zero', '$P_t^{(N)} = \\frac{1}{[Y_t^{(N)}]^N}$',
      '$x$', 'a \\$5 bill and $y$', '$$\nP = 1\n$$', 'inline display $$a + b$$ here']) {
      expect(escapeMoney(s)).toBe(s)
    }
  })
  it('leaves code alone', () => {
    const md = 'use `$HOME` and\n\n```sh\necho $1 $2\n```\n\nthen $x$'
    expect(escapeMoney(md)).toBe(md)
  })
  it('does not pair across paragraphs', () => {
    expect(escapeMoney('costs $5\n\nnext $x$')).toBe('costs \\$5\n\nnext $x$')
  })
})
