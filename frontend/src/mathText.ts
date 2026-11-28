// Dollar signs that are money, not math (e.g. "pays $1 at maturity", "discounting $1 over $N$ years").
// remark-math pairs any two `$`, so "$1 over $" became a formula. Before rendering, a `$` that cannot open
// a proper inline formula is escaped (`\$`). A proper formula `$…$` (like pandoc's rule) starts with a
// non-space, ends with a non-space before the closing `$`, the closing `$` is not followed by a digit, and
// contains no bare `$`. Code (``` fences, `inline`) and `$$…$$` display math are left untouched.

const FENCE = /^(\s*)(```|~~~)/

export function escapeMoney(md: string): string {
  if (!md.includes('$')) return md
  const lines = md.split('\n')
  const out: string[] = []
  let fence: string | null = null
  let para: string[] = []
  const flush = () => { if (para.length) { out.push(...fixParagraph(para.join('\n')).split('\n')); para = [] } }
  for (const line of lines) {
    const f = FENCE.exec(line)
    if (fence) {
      out.push(line)
      if (f && f[2] === fence) fence = null
      continue
    }
    if (f) { flush(); fence = f[2]; out.push(line); continue }
    if (!line.trim()) { flush(); out.push(line); continue }
    para.push(line)
  }
  flush()
  return out.join('\n')
}

const isSpace = (c: string | undefined) => c === undefined || /\s/.test(c)
const isDigit = (c: string | undefined) => c !== undefined && c >= '0' && c <= '9'

/** One paragraph (no blank lines inside): math can't span paragraphs. */
function fixParagraph(s: string): string {
  let res = ''
  let i = 0
  while (i < s.length) {
    const c = s[i]
    if (c === '\\') { res += s.slice(i, i + 2); i += 2; continue } // \$ and other escapes stay as they are
    if (c === '`') { // inline code: copy through the matching run of backticks
      const run = /^`+/.exec(s.slice(i))![0]
      const end = s.indexOf(run, i + run.length)
      if (end < 0) { res += run; i += run.length; continue }
      res += s.slice(i, end + run.length); i = end + run.length; continue
    }
    if (c !== '$') { res += c; i++; continue }
    if (s[i + 1] === '$') { // $$…$$ display (or inline-display) math: copy to the closing $$
      const end = s.indexOf('$$', i + 2)
      if (end < 0) { res += '$$'; i += 2; continue }
      res += s.slice(i, end + 2); i = end + 2; continue
    }
    const close = closingDollar(s, i)
    if (close < 0) { res += '\\$'; i++; continue } // money
    res += s.slice(i, close + 1); i = close + 1
  }
  return res
}

/** Index of the `$` that closes an inline formula opened at `open`, or -1 if this `$` can't open one. */
function closingDollar(s: string, open: number): number {
  if (isSpace(s[open + 1])) return -1
  for (let j = open + 1; j < s.length; j++) {
    if (s[j] === '\\') { j++; continue }
    if (s[j] !== '$') continue
    if (s[j + 1] === '$' || isSpace(s[j - 1]) || isDigit(s[j + 1])) return -1 // a bare $ inside: not math
    return j
  }
  return -1
}
