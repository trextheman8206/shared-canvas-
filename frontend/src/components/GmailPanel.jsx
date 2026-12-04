import { useEffect, useState } from 'react'
import { btn, input, primary } from './Modal.jsx'

export async function request(path = '', body, approval = false) {
  const response = await fetch('/api/gmail' + path, {
    cache: 'no-store',
    ...(body === undefined ? {} : { method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(approval ? { 'X-Shared-Canvas-Review': '1' } : {}) }, body }),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Gmail could not complete the request.')
  return data
}

export function GmailResults({ mail, onAsk }) {
  return (
    <div className="mt-2 space-y-2 text-xs">
      {mail.errors.map((row) => <p key={row.account} className="break-words text-red-600 dark:text-red-300">{row.account} · {row.message}</p>)}
      {!mail.results.length && !mail.errors.length && <p>No matching email.</p>}
      {mail.results.map((row) => (
        <article key={row.account + '/' + row.id} className="min-w-0 rounded-md border border-zinc-300 p-2 dark:border-zinc-700">
          <p className="break-words font-semibold">{row.subject}</p>
          <p className="break-words text-zinc-500">{[row.sender, row.account, row.date && new Date(row.date).toLocaleDateString()].filter(Boolean).join(' · ')}</p>
          {(row.important || row.unread) && <p className="font-medium">{[row.important && 'Marked important by Gmail', row.unread && 'Unread'].filter(Boolean).join(' · ')}</p>}
          {row.snippet && <p className="mt-1 break-words">{row.snippet}</p>}
          <div className="mt-1 flex flex-wrap items-center gap-3">
            {row.url.startsWith('https://mail.google.com/mail/u/') && <a href={row.url} target="_blank" rel="noopener noreferrer" className="font-medium underline">Open in Gmail</a>}
            {onAsk && <button type="button" className="font-medium text-accent underline" onClick={() => onAsk(row)}>Ask AI about this email</button>}
          </div>
        </article>
      ))}
      {mail.more && <p className="text-zinc-500">More results are available. Narrow the search by sender, subject, or date.</p>}
    </div>
  )
}

function BrowserSetup() {
  const [setup, setSetup] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function load(action) {
    setError('')
    setBusy(true)
    try { setSetup(await request('/browser-setup', action ? JSON.stringify({ action }) : undefined)) }
    catch (problem) { setError(problem.message) }
    finally { setBusy(false) }
  }
  return <details className="mb-3 text-xs" onToggle={(event) => { if (event.currentTarget.open && !setup && !busy) load() }}>
    <summary className="cursor-pointer font-medium">Use Shared Canvas inside Gmail</summary>
    <p className="mt-2">Load the Shared Canvas Gmail panel in Edge or Chrome, then paste a pairing code into the panel in Gmail.</p>
    {setup && <>
      <p className="my-1 break-all">Extension folder <code>{setup.folder}</code></p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={btn} disabled={busy} onClick={() => load('code')}>Get pairing code</button>
        {setup.paired && <button type="button" className={btn} disabled={busy} onClick={() => load('unpair')}>Unpair browser</button>}
      </div>
      {setup.code && <p role="status" className="mt-2">Pairing code <code className="select-all text-sm font-semibold">{setup.code}</code> · expires in five minutes</p>}
    </>}
    {error && <p role="alert">{error}</p>}
  </details>
}

export default function GmailPanel({ Section, onAsk, onStatus, showWorkspace }) {
  const [status, setStatus] = useState(null)
  const [pending, setPending] = useState(false)
  const [problem, setProblem] = useState('')
  const [authorize, setAuthorize] = useState('')
  const [account, setAccount] = useState('')
  const [query, setQuery] = useState('')
  const [mail, setMail] = useState(null)

  useEffect(() => {
    request().then(setStatus).catch((error) => setProblem(error.message))
  }, [])

  useEffect(() => {
    if (!status?.connecting) return undefined
    const timer = setInterval(() => request().then(setStatus).catch(() => {}), 1200)
    return () => clearInterval(timer)
  }, [status?.connecting])

  useEffect(() => { onStatus?.(status) }, [status, onStatus])

  async function perform(job) {
    setPending(true)
    setProblem('')
    try { await job() }
    catch (error) { setProblem(error.message) }
    finally { setPending(false) }
  }

  function configure(event) {
    const file = event.target.files[0]
    event.target.value = ''
    if (file) perform(async () => {
      if (file.size > 16_384) throw new Error('Choose a Google OAuth client JSON under 16 KB.')
      setStatus(await request('/client', await file.text()))
    })
  }

  function search(important) {
    perform(async () => setMail(await request('/search', JSON.stringify({ query, account, important }))))
  }

  function connect(upgrade = '') {
    perform(async () => {
      const data = await request('/connect', JSON.stringify({ upgrade }))
      setAuthorize(data.authorize_url)
      setStatus(await request())
    })
  }

  return (
    <Section title="Gmail" hint="Search connected mailboxes and open the originals. You choose whether to enable reviewed replies and Trash for each account.">
      {showWorkspace && <button type="button" className={btn + ' mb-2'} onClick={() => showWorkspace()}>Open Gmail assistant</button>}
      <BrowserSetup />
      {status && <>
        {!status.configured && <div className="mb-2 space-y-1 text-xs">
          <p>Enable the Gmail API and create a Desktop app OAuth client in Google Cloud. Then choose its downloaded JSON.</p>
          <a href="https://developers.google.com/workspace/gmail/api/quickstart/python" target="_blank" rel="noopener noreferrer" className="underline">Google’s setup guide</a>
          <label className="block">Google Desktop client JSON
            <input type="file" accept=".json,application/json" disabled={pending} className="block" onChange={configure} />
          </label>
        </div>}
        {status.configured && <div className="mb-2 flex flex-wrap items-center gap-2">
          <button type="button" className={btn} disabled={pending || status.connecting} onClick={() => connect()}>Connect Gmail account</button>
          {status.connecting && <>
            <span role="status" className="text-xs">Waiting for Google sign-in…</span>
            {authorize.startsWith('https://accounts.google.com/') && <a href={authorize} target="_blank" rel="noopener noreferrer" className="text-xs underline">Open Google sign-in</a>}
            <button type="button" className={btn} onClick={() => perform(async () => setStatus(await request('/cancel', '{}')))}>Cancel sign-in</button>
          </>}
        </div>}
        {status.configured && <details className="mb-3 text-xs text-zinc-600 dark:text-zinc-400">
          <summary className="cursor-pointer">Google blocked the connection?</summary>
          <p className="mt-1">For Error 403 on an app in Testing, add the Gmail address under Google Auth Platform → Audience → Test users. Then connect again using that account.</p>
          <a href={status.audience_url || 'https://console.cloud.google.com/auth/audience'} target="_blank" rel="noopener noreferrer" className="underline">Open Google Auth Platform Audience</a>
        </details>}
        {!!status.accounts.length && <>
          <ul className="mb-3 space-y-1 text-xs">
            {status.accounts.map((address) => (
              <li key={address} className="flex flex-wrap items-center justify-between gap-2">
                <span className="break-all">{address}</span>
                {status.review_accounts?.includes(address) ? <span className="text-xs">Reviewed actions enabled</span> :
                  <button type="button" className={btn} disabled={pending || status.connecting} onClick={() => connect(address)}
                    aria-label={'Enable reviewed actions for ' + address}>Enable reviewed replies and Trash</button>}
                <button type="button" className={btn} disabled={pending} aria-label={'Disconnect ' + address} onClick={() => perform(async () => {
                  setStatus(await request('/disconnect', JSON.stringify({ account: address })))
                  if (account === address) setAccount('')
                  setMail(null)
                })}>Disconnect</button>
              </li>
            ))}
          </ul>
          <label className="mb-3 flex items-center gap-2 text-xs">
            <input type="checkbox" checked={!!status.phone_reviews} disabled={pending} onChange={(e) => {
              const enabled = e.target.checked
              perform(async () => setStatus(await request('/phone-reviews', JSON.stringify({ enabled }))))
            }} />
            Notify my paired phones when a Gmail action needs review
          </label>
          <form className="space-y-2" onSubmit={(e) => { e.preventDefault(); search(false) }}>
            <select className={input} aria-label="Gmail account" value={account} onChange={(e) => setAccount(e.target.value)}>
              <option value="">All connected accounts</option>
              {status.accounts.map((address) => <option key={address}>{address}</option>)}
            </select>
            <input className={input} value={query} aria-label="Search terms" placeholder="Search mail, e.g. invoice or from:someone@example.com"
              maxLength={500} onChange={(e) => setQuery(e.target.value)} />
            <div className="flex flex-wrap gap-2">
              <button type="submit" className={primary} disabled={pending}>Search Gmail</button>
              <button type="button" className={btn} disabled={pending} onClick={() => search(true)}>Important mail</button>
            </div>
          </form>
        </>}
      </>}
      {(problem || status?.problem) && <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-300">{problem || status.problem}</p>}
      {mail && <GmailResults mail={mail} onAsk={onAsk} />}
    </Section>
  )
}
