'use client'

import { useRouter } from 'next/navigation'
import { useEffect, useEffectEvent, useState, useTransition } from 'react'
import type { Mode } from '@/lib/db'
import { gmailUrl, REJECT_REASONS, segments, type Claim } from '@/lib/logic'
import { approve, markSent, reject, saveDraft, setLabel } from './actions'

type Props = {
  lead: { id: number; status: string; label: number | null; email: string | null; contacted: boolean; rejectReason: string | null }
  draft: { id: number; channel: string; subject: string; body: string; targetUrl?: string; edited: boolean; model: string | null } | null
  claims: (Claim & { kind: 'evidence' | 'fact'; detail: string; url?: string })[]
  mode: Mode
  suppressed: boolean
  tab: string
  prev: number | null
  next: number | null
}

// underline style differs too: color is not the only thing that tells them apart
const COLOR = { evidence: 'bg-evidence text-evidence-ink underline decoration-solid underline-offset-4', fact: 'bg-fact text-fact-ink underline decoration-dotted underline-offset-4' }

export function DraftPane({ lead, draft, claims, mode, suppressed, tab, prev, next }: Props) {
  const router = useRouter()
  const [pending, start] = useTransition()
  const [editing, setEditing] = useState(false)
  const [rejecting, setRejecting] = useState(false)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState('')
  const [subject, setSubject] = useState('')
  const [body, setBody] = useState('')

  const canApprove = !!draft && lead.status === 'drafted'
  const canChange = !!draft && (lead.status === 'drafted' || lead.status === 'approved')
  const canSend = !!draft && !suppressed && (lead.status === 'approved' || (mode === 'live' && lead.status === 'sent' && !lead.contacted))

  const go = (id: number | null) => id && router.replace(`/?q=${tab}&lead=${id}`, { scroll: false })
  const run = (action: () => Promise<unknown>) => start(async () => void (await action()))
  const edit = () => {
    setSubject(draft!.subject)
    setBody(draft!.body)
    setRejecting(false)
    setError('')
    setEditing(true)
  }
  // keep the editor (and the typed text) open unless the save really happened
  const save = () => body.trim() && run(async () => {
    try {
      if (await saveDraft(draft!.id, subject, body)) setEditing(false)
      else setError('Not saved: this lead is no longer drafted or approved. Copy your text.')
    } catch {
      setError('Not saved: the server did not accept it. Try again.')
    }
  })

  const onKey = useEffectEvent((e: KeyboardEvent) => {
    if (e.metaKey || e.ctrlKey || e.altKey || pending) return
    if (e.code === 'Escape') {
      setEditing(false)
      setRejecting(false)
      return
    }
    if (editing || (e.target instanceof HTMLElement && e.target.matches('input, textarea, select'))) return
    // e.code, not e.key: shortcuts keep working on a non-Latin keyboard layout
    if (e.code === 'KeyJ') go(next)
    else if (e.code === 'KeyK') go(prev)
    else if (e.repeat) return
    else if (e.code === 'KeyA' && canApprove) run(() => approve(lead.id, tab, next))
    else if (e.code === 'KeyE' && canChange) edit()
    else if (e.code === 'KeyR' && canChange) setRejecting((v) => !v)
    else if (e.code === 'Digit1' || e.code === 'Numpad1') run(() => setLabel(lead.id, 1))
    else if (e.code === 'Digit0' || e.code === 'Numpad0') run(() => setLabel(lead.id, 0))
    else return
    e.preventDefault()
  })
  useEffect(() => {
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const { segs, missing } = segments(draft?.body ?? '', claims)
  const labelClass = (v: number) => `btn ${lead.label === v ? 'border-ink-subtle bg-surface-3 text-ink' : ''}`

  return (
    <div className="space-y-3" aria-busy={pending}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="pill">{lead.status}{lead.rejectReason && lead.status === 'rejected' ? `: ${lead.rejectReason}` : ''}</span>
        {draft && <span className="text-xs text-ink-subtle">{draft.channel}{draft.edited && ' · edited'}{draft.model && ` · ${draft.model.split('/').pop()}`}</span>}
      </div>
      {suppressed && <p className="rounded-md border border-danger/50 bg-danger/10 p-2 text-danger">On the suppression list — do not contact.</p>}

      {!draft ? (
        <p className="text-ink-subtle">No draft for this lead.</p>
      ) : editing ? (
        <form
          className="space-y-2"
          onSubmit={(e) => { e.preventDefault(); save() }}
          onKeyDown={(e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save() } }}
        >
          {draft.channel === 'email' && <input aria-label="Subject" className="field w-full" value={subject} onChange={(e) => setSubject(e.target.value)} />}
          <textarea aria-label="Body" autoFocus rows={16} className="field w-full" value={body} onChange={(e) => setBody(e.target.value)} />
          <button className="btn" disabled={pending || !body.trim()}>Save <kbd>⌘↵</kbd></button>{' '}
          <button className="btn" type="button" onClick={() => setEditing(false)}>Cancel <kbd>Esc</kbd></button>
          {error && <p role="alert" className="text-danger">{error}</p>}
        </form>
      ) : (
        <article className="wrap-anywhere">
          {draft.channel === 'email' && <h1 className="mb-3 text-2xl leading-tight">{draft.subject}</h1>}
          <div className="text-[14px] leading-6 whitespace-pre-wrap text-ink-muted">
            {segs.map((s, i) => {
              if (!s.claims.length) return <span key={i}>{s.text}</span>
              return (
                <span key={i} tabIndex={0} className={`group relative rounded-sm ${COLOR[claims[s.claims[0]].kind]}`}>
                  {s.text}
                  <span className="popover absolute top-full left-0 z-10 hidden w-72 text-xs leading-4 whitespace-normal no-underline group-hover:block group-focus-within:block">
                    {s.claims.map((n) => (
                      <span key={n} className="block">
                        <b>{claims[n].source}</b>
                        <span className={`block ${claims[n].kind === 'evidence' ? 'font-mono' : ''}`}>{claims[n].detail || 'source text not available'}</span>
                        {claims[n].url && <a className="ext" href={claims[n].url} target="_blank" rel="noreferrer">open code</a>}
                      </span>
                    ))}
                  </span>
                </span>
              )
            })}
          </div>
          {missing.length > 0 && (
            <p className="mt-1 text-xs text-danger">Not found in the text (edited?): {missing.map((n) => `“${claims[n].quote}” (${claims[n].source})`).join(', ')}</p>
          )}
        </article>
      )}

      {!editing && (
        <div className="flex flex-wrap items-center gap-2 border-t border-hairline pt-3">
          {canApprove && <button className="btn btn-primary" disabled={pending} onClick={() => run(() => approve(lead.id, tab, next))}>Approve <kbd>a</kbd></button>}
          {canChange && <button className="btn" disabled={pending} onClick={edit}>Edit <kbd>e</kbd></button>}
          {canChange && <button className="btn btn-danger" disabled={pending} aria-expanded={rejecting} onClick={() => setRejecting((v) => !v)}>Reject <kbd>r</kbd></button>}
          {canSend && mode === 'live' && (
            <>
              {draft!.channel === 'email' ? (
                lead.email ? (
                  <a className="btn" href={gmailUrl(lead.email, draft!.subject, draft!.body)} target="_blank" rel="noreferrer">Open in Gmail</a>
                ) : <span className="text-ink-subtle">no email address</span>
              ) : (
                <>
                  {draft!.targetUrl && <a className="btn" href={draft!.targetUrl} target="_blank" rel="noreferrer">{draft!.targetUrl.endsWith('/issues/new') ? 'Open new issue' : 'Open thread'}</a>}
                  <button className="btn" onClick={() => navigator.clipboard.writeText(draft!.body).then(() => setCopied(true))}>{copied ? 'Copied' : 'Copy text'}</button>
                </>
              )}
              <button className="btn" disabled={pending} onClick={() => run(() => markSent(lead.id, 'live', tab, next))}>Mark sent</button>
            </>
          )}
          {canSend && mode === 'dry-run' && (
            <button className="btn" disabled={pending} onClick={() => run(() => markSent(lead.id, 'dry-run', tab, next))}>Mark sent (dry-run)</button>
          )}
          <span className="ml-auto flex gap-1">
            <button className={labelClass(1)} aria-pressed={lead.label === 1} disabled={pending} onClick={() => run(() => setLabel(lead.id, 1))}>Fit <kbd>1</kbd></button>
            <button className={labelClass(0)} aria-pressed={lead.label === 0} disabled={pending} onClick={() => run(() => setLabel(lead.id, 0))}>No fit <kbd>0</kbd></button>
          </span>
        </div>
      )}
      {rejecting && !editing && (
        <div className="flex flex-wrap gap-1" role="group" aria-label="Reject reason">
          {REJECT_REASONS.map((r, i) => (
            <button key={r} autoFocus={i === 0} className="btn" disabled={pending} onClick={() => run(() => reject(lead.id, r, tab, next))}>{r.replace('_', ' ')}</button>
          ))}
        </div>
      )}
    </div>
  )
}
