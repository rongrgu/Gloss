import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { Markdown } from './Markdown'

describe('Markdown', () => {
  it('renders GFM tables, with inline code and math in cells', () => {
    const html = renderToStaticMarkup(<Markdown text={'| | Git | 区块链 |\n|---|---|---|\n| 哈希 | `f1.txt` | $x^2$ |'} />)
    expect(html).toContain('<div class="md-table"><table>')
    expect(html).toContain('<th>Git</th>')
    expect(html).toContain('<code>f1.txt</code>')
    expect(html).toContain('katex')
  })
  it('keeps a single ~ literal', () => {
    expect(renderToStaticMarkup(<Markdown text="约 ~3 到 ~5 页" />)).not.toContain('<del>')
  })
})
