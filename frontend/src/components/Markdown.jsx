import { memo, useState } from 'react'

// A small markdown renderer for chat replies. It builds React elements only, never raw HTML, so a
// model's reply can't inject anything into the page.

export function copyText(text) {
  if (navigator.clipboard?.writeText) return navigator.clipboard.writeText(text)
  // Plain http pages (a phone on the home network) have no clipboard API.
  const area = document.createElement('textarea')
  area.value = text
  area.style.position = 'fixed'
  area.style.opacity = '0'
  document.body.append(area)
  area.select()
  document.execCommand('copy')
  area.remove()
  return Promise.resolve()
}

export function CopyButton({ text, label = 'Copy', className = '' }) {
  const [copied, setCopied] = useState(false)
  function copy() {
    copyText(text).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }).catch(() => {})
  }
  return <button type="button" onClick={copy} className={className}>{copied ? 'Copied' : label}</button>
}

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\s][^*\n]*\*)|(_[^_\s][^_\n]*_)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g

function inline(text) {
  const parts = []
  let last = 0
  for (const m of text.matchAll(INLINE)) {
    if (m.index > last) parts.push(text.slice(last, m.index))
    const key = parts.length
    if (m[1]) parts.push(<code key={key} className="rounded bg-black/10 px-1 py-0.5 font-mono text-[0.85em] dark:bg-white/10">{m[1].slice(1, -1)}</code>)
    else if (m[2]) parts.push(<strong key={key}>{inline(m[2].slice(2, -2))}</strong>)
    else if (m[3]) parts.push(<em key={key}>{m[3].slice(1, -1)}</em>)
    else if (m[4]) parts.push(<em key={key}>{m[4].slice(1, -1)}</em>)
    else parts.push(<a key={key} href={m[6]} target="_blank" rel="noopener noreferrer" className="underline">{m[5]}</a>)
    last = m.index + m[0].length
  }
  if (last < text.length) parts.push(text.slice(last))
  return parts
}

const isRule = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line)
const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())
const LIST_ITEM = /^\s*([-*+]|\d+[.)])\s+(.*)$/
const STARTS_BLOCK = /^\s*(```|#{1,6}\s|>|([-*+]|\d+[.)])\s)/

export function parseBlocks(source) {
  const lines = String(source ?? '').replace(/\r\n/g, '\n').split('\n')
  const blocks = []
  for (let i = 0; i < lines.length;) {
    const line = lines[i]
    if (!line.trim()) { i++; continue }
    const fence = /^\s*```(\S*)/.exec(line)
    if (fence) {
      const code = []
      for (i++; i < lines.length && !/^\s*```\s*$/.test(lines[i]); i++) code.push(lines[i])
      i++ // the closing fence; a reply cut off mid-block simply ends here
      blocks.push({ type: 'code', lang: fence[1], text: code.join('\n') })
      continue
    }
    const heading = /^\s*(#{1,6})\s+(.*)$/.exec(line)
    if (heading) { blocks.push({ type: 'heading', level: heading[1].length, text: heading[2] }); i++; continue }
    if (line.includes('|') && i + 1 < lines.length && isRule(lines[i + 1])) {
      const head = cells(line)
      const rows = []
      for (i += 2; i < lines.length && lines[i].includes('|'); i++) rows.push(cells(lines[i]))
      blocks.push({ type: 'table', head, rows })
      continue
    }
    if (/^\s*>/.test(line)) {
      const quote = []
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) quote.push(lines[i].replace(/^\s*>\s?/, ''))
      blocks.push({ type: 'quote', text: quote.join('\n') })
      continue
    }
    if (LIST_ITEM.test(line)) {
      const ordered = /^\s*\d/.test(line)
      const items = []
      for (; i < lines.length && LIST_ITEM.test(lines[i]); i++) items.push(LIST_ITEM.exec(lines[i])[2])
      blocks.push({ type: 'list', ordered, items })
      continue
    }
    const para = []
    for (; i < lines.length && lines[i].trim() && !STARTS_BLOCK.test(lines[i]); i++) para.push(lines[i])
    if (!para.length) para.push(lines[i++]) // never loop forever on an unusual line
    blocks.push({ type: 'text', text: para.join('\n') })
  }
  return blocks
}

const HEADING_SIZE = ['text-base', 'text-base', 'text-sm', 'text-sm', 'text-sm', 'text-sm']

export default memo(function Markdown({ text }) {
  return (
    <div className="space-y-2">
      {parseBlocks(text).map((b, i) => {
        if (b.type === 'code') {
          return (
            <div key={i} className="overflow-hidden rounded-lg bg-zinc-900 text-zinc-100">
              <div className="flex items-center justify-between px-2.5 py-1 text-[10px] text-zinc-400">
                <span>{b.lang || 'code'}</span>
                <CopyButton text={b.text} className="hover:text-white" />
              </div>
              <pre className="overflow-x-auto px-2.5 pb-2 font-mono text-xs leading-5"><code>{b.text}</code></pre>
            </div>
          )
        }
        if (b.type === 'heading') return <div key={i} className={`font-semibold ${HEADING_SIZE[b.level - 1]}`}>{inline(b.text)}</div>
        if (b.type === 'quote') return <blockquote key={i} className="whitespace-pre-wrap border-l-2 border-zinc-400 pl-2.5 opacity-85">{inline(b.text)}</blockquote>
        if (b.type === 'list') {
          const List = b.ordered ? 'ol' : 'ul'
          return <List key={i} className={`space-y-0.5 pl-5 ${b.ordered ? 'list-decimal' : 'list-disc'}`}>{b.items.map((item, j) => <li key={j}>{inline(item)}</li>)}</List>
        }
        if (b.type === 'table') {
          return (
            <div key={i} className="overflow-x-auto">
              <table className="w-full border-collapse text-xs">
                <thead><tr>{b.head.map((c, j) => <th key={j} className="border border-zinc-300 px-2 py-1 text-left font-semibold dark:border-zinc-600">{inline(c)}</th>)}</tr></thead>
                <tbody>{b.rows.map((row, r) => <tr key={r}>{row.map((c, j) => <td key={j} className="border border-zinc-300 px-2 py-1 dark:border-zinc-600">{inline(c)}</td>)}</tr>)}</tbody>
              </table>
            </div>
          )
        }
        return <p key={i} className="whitespace-pre-wrap">{inline(b.text)}</p>
      })}
    </div>
  )
})
