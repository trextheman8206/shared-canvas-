import { useCallback, useEffect, useRef, useState } from 'react'
import { useStore } from '../store'
import GmailPanel, { request } from './GmailPanel.jsx'
import Modal, { btn, input, primary } from './Modal.jsx'

function Section({ title, hint, children }) {
  return <section className="space-y-2">
    <h2 className="text-sm font-semibold">{title}</h2>
    <p className="text-xs text-zinc-500">{hint}</p>
    {children}
  </section>
}

function MailConversation({ target, enabled, onReview, agent }) {
  const [turns, setTurns] = useState([])
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [problem, setProblem] = useState('')

  async function ask(intent) {
    if (busy || (intent === 'ask' && !question.trim())) return
    setBusy(true)
    setProblem('')
    setNotice('')
    try {
      const result = await request('/discuss', JSON.stringify({
        account: target.account, message: target.id, intent, question, agent,
        history: turns.slice(-6).map(({ role, content }) => ({ role, content: content.slice(0, 1500) })),
      }))
      if (result.answer) {
        setTurns((current) => [...current, { role: 'user', content: question }, { role: 'assistant', content: result.answer }].slice(-24))
      }
      if (result.review) {
        setNotice(intent === 'reply' ? 'The local AI drafted a reply. Review the exact wording below.' : 'Review which email will move to Trash below.')
        onReview(result.review)
      }
      setQuestion('')
    } catch (error) {
      setProblem(error.message)
    } finally {
      setBusy(false)
    }
  }

  return <section className="space-y-3 rounded-lg border border-zinc-300 p-3 dark:border-zinc-700" aria-label="Email conversation">
    <div>
      <h2 className="break-words text-base font-semibold">{target.subject}</h2>
      <p className="break-all text-xs text-zinc-500">{target.sender} · {target.account}</p>
      <p className="mt-1 text-xs text-zinc-500">Private conversation with your local model</p>
    </div>
    {!!turns.length && <ol className="max-h-72 space-y-2 overflow-auto" aria-label="Conversation about this email">
      {turns.map((turn, i) => <li key={i} className="whitespace-pre-wrap break-words rounded-md bg-zinc-100 p-2 text-sm dark:bg-zinc-800">
        <span className="block text-xs font-semibold">{turn.role === 'user' ? 'You' : 'Local AI'}</span>
        {turn.content}
      </li>)}
    </ol>}
    <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); ask('ask') }}>
      <textarea className={input} rows={3} value={question} maxLength={2000} onChange={(e) => setQuestion(e.target.value)}
        aria-label="Ask about this email" placeholder="Ask a question or describe the reply you want" />
      <div className="flex flex-wrap gap-2">
        <button className={primary} disabled={busy || !question.trim()}>Ask local AI</button>
        <button type="button" className={btn} disabled={busy || !enabled} onClick={() => ask('reply')}>Draft reply for review</button>
        <button type="button" className={btn} disabled={busy || !enabled} onClick={() => ask('trash')}>Request move to Trash</button>
      </div>
    </form>
    {!enabled && <p className="text-xs text-zinc-500">Enable reviewed replies and Trash for this account above to prepare a request.</p>}
    {(busy || notice) && <p role="status" className="text-sm">{busy ? 'Working on this email…' : notice}</p>}
    {problem && <p role="alert" className="break-words text-sm text-red-600 dark:text-red-300">{problem}</p>}
  </section>
}

const STATES = {
  pending: 'Waiting for you', applying: 'Applying approved action…', applied: 'Approved and applied',
  declined: 'Declined', expired: 'Expired', failed: 'Action failed', uncertain: 'Check the result in Gmail',
}

function ReviewCard({ row, decide, busy }) {
  const reply = row.kind === 'reply'
  return <article className="space-y-2 rounded-md border border-zinc-300 p-3 text-sm dark:border-zinc-700">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="font-semibold">{reply ? 'Send this reply' : 'Move this email to Trash'}</h3>
      <span className="text-xs font-medium text-zinc-500">{STATES[row.state] || row.state}</span>
    </div>
    <div className="break-words text-xs">
      <p>{row.account}</p>
      <p><b>{reply ? 'To' : 'From'}</b> {reply ? row.to : row.sender}</p>
      <p><b>Subject</b> {row.subject}</p>
    </div>
    {row.body && <div className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-zinc-100 p-2 dark:bg-zinc-800" aria-label="Exact reply">{row.body}</div>}
    {row.problem && <p role="alert" className="text-xs text-red-600 dark:text-red-300">{row.problem}</p>}
    <div className="flex flex-wrap items-center gap-2">
      {row.state === 'pending' && <>
        <button type="button" className={primary} disabled={busy} onClick={() => decide(row.id, 'approve')}>
          {reply ? 'Approve and send reply' : 'Approve and move to Trash'}
        </button>
        <button type="button" className={btn} disabled={busy} onClick={() => decide(row.id, 'decline')}>Decline</button>
      </>}
      {row.url?.startsWith('https://mail.google.com/mail/u/') && <a className="text-xs underline" href={row.url} target="_blank" rel="noopener noreferrer">Open original in Gmail</a>}
    </div>
  </article>
}

export function GmailWorkspace({ standalone = false, initialTarget = null, agent = '' }) {
  const [target, setTarget] = useState(initialTarget)
  const [status, setStatus] = useState(null)
  const [reviews, setReviews] = useState([])
  const [problem, setProblem] = useState('')
  const [pending, setPending] = useState(false)
  const reviewPanel = useRef(null)

  const loadReviews = useCallback(() => request('/reviews').then((data) => setReviews(data.reviews)).catch((error) => setProblem(error.message)), [])
  useEffect(() => {
    loadReviews()
    window.addEventListener('gmail-reviews-changed', loadReviews)
    window.addEventListener('focus', loadReviews)
    return () => {
      window.removeEventListener('gmail-reviews-changed', loadReviews)
      window.removeEventListener('focus', loadReviews)
    }
  }, [loadReviews])

  async function decide(id, decision) {
    if (pending) return
    setPending(true)
    setProblem('')
    try {
      const row = await request('/reviews/' + id, JSON.stringify({ decision }), true)
      setReviews((current) => current.map((item) => item.id === row.id ? row : item))
    } catch (error) {
      setProblem(error.message)
    } finally {
      await loadReviews()
      setPending(false)
    }
  }

  function showReview(row) {
    setReviews((current) => [row, ...current.filter((item) => item.id !== row.id)])
    reviewPanel.current?.scrollIntoView({ block: 'start', behavior: 'smooth' })
  }

  const targetAvailable = target && status?.accounts.includes(target.account)
  const waiting = reviews.filter((row) => row.state === 'pending')
  const previous = reviews.filter((row) => row.state !== 'pending')

  return <div className="space-y-5">
    {!standalone && <a className="text-xs underline" href="/gmail-assistant" target="_blank" rel="noopener noreferrer">Open the Gmail assistant in its own browser pane</a>}
    <GmailPanel Section={Section} onAsk={setTarget} onStatus={setStatus} />
    {targetAvailable && <MailConversation key={target.account + '/' + target.id} target={target}
      enabled={status.review_accounts?.includes(target.account)} onReview={showReview} agent={agent} />}
    <section className="space-y-2 scroll-mt-3" ref={reviewPanel} aria-label="Gmail action review">
      <h2 className="text-sm font-semibold">Gmail action review</h2>
      {problem && <p role="alert" className="text-sm text-red-600 dark:text-red-300">{problem}</p>}
      {!waiting.length && <p className="text-xs text-zinc-500">No requests waiting for you.</p>}
      {!!waiting.length && <p role="status" className="text-sm font-medium text-accent">{waiting.length} Gmail {waiting.length === 1 ? 'action needs' : 'actions need'} your approval.</p>}
      {waiting.map((row) => <ReviewCard key={row.id} row={row} decide={decide} busy={pending} />)}
      {!!previous.length && <details className="space-y-2">
        <summary className="cursor-pointer text-xs text-zinc-500">Recent review results</summary>
        {previous.map((row) => <ReviewCard key={row.id} row={row} decide={decide} busy={pending} />)}
      </details>}
    </section>
  </div>
}

export function GmailModal() {
  const target = useStore((s) => s.gmailTarget)
  const agent = useStore((s) => s.gmailAgent)
  return <Modal title="Gmail assistant" wide onClose={() => useStore.getState().openModal(null)}>
    <GmailWorkspace initialTarget={target} agent={agent} />
  </Modal>
}

export default function GmailPage() {
  return <main className="mx-auto max-w-2xl space-y-4 p-4">
    <div className="flex items-center justify-between gap-2">
      <h1 className="text-lg font-semibold">Shared Canvas · Gmail assistant</h1>
      <a href="/" className="text-xs underline">Main app</a>
    </div>
    <GmailWorkspace standalone />
  </main>
}
