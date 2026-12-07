import Link from 'next/link'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { all, getMode, isSuppressed, lastRun } from '@/lib/db'
import { ago, parseClaims, parseDrex, parseFacts, parseJson, parseList, safeUrl, STATUSES } from '@/lib/logic'
import { DraftPane } from './draft-pane'
import { Header } from './header'

type Lead = {
  id: number; login: string; repo: string; product: string | null; alt_products: string | null; channel: string | null
  score: number | null; score_breakdown: string | null; drex_raw: string | null; status: string
  human_label: number | null; reject_reason: string | null; contacted_at: string | null
  name: string | null; email: string | null; email_source: string | null; company: string | null
  followers: number | null; blog: string | null; description: string | null; stars: number | null
}
type Signal = { id: number; product: string; strength: string; kind: string; ref: string; url: string | null; snippet: string | null; repo: string }
type Draft = { id: number; channel: string; subject: string | null; body: string; target_url: string | null; evidence: string | null; claims: string | null; edited: number; model: string | null }
type Evidence = { id: string; file?: string; line?: number; quote?: string; url?: string; why_relevant?: string }
const SELECT = `SELECT l.*, p.name, p.email, p.email_source, p.company, p.followers, p.blog, r.description, r.stars
  FROM leads l LEFT JOIN people p USING (login) LEFT JOIN repos r ON r.full_name = l.repo`
const TABS = ['drafted', 'approved', 'skipped']

// ponytail: relative to the web/ cwd; if the host doesn't ship the file, claims show the key only
const loadFacts = () =>
  readFile(path.join(process.cwd(), '..', 'pipeline', 'facts.yaml'), 'utf8').then(parseFacts, () => ({}) as Record<string, string>)

export default async function Inbox({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams
  const picked = Number(sp.lead) ? (await all<Lead>(`${SELECT} WHERE l.id=?`, [Number(sp.lead)]))[0] : undefined
  const tab = STATUSES.includes(String(sp.q)) ? String(sp.q) : (picked?.status ?? 'drafted')
  const [queue, counts, mode, run] = await Promise.all([
    all<Lead>(`${SELECT} WHERE l.status=? ORDER BY l.score DESC, l.id`, [tab]),
    all<{ status: string; n: number }>('SELECT status, count(*) n FROM leads GROUP BY status'),
    getMode(),
    lastRun(),
  ])
  const lead = picked ?? queue[0]
  const index = queue.findIndex((l) => l.id === lead?.id)

  return (
    <>
    <Header />
    <main className="grid min-h-0 flex-1 grid-cols-[15rem_minmax(0,1fr)_minmax(0,1fr)] grid-rows-[minmax(0,1fr)]">
      <aside className="flex min-h-0 flex-col border-r border-zinc-200">
        <div className="flex flex-wrap gap-1 border-b border-zinc-200 p-2">
          {[...TABS, ...(TABS.includes(tab) ? [] : [tab])].map((t) => (
            <Link key={t} href={`/?q=${t}`} className={`rounded px-2 py-1 text-xs whitespace-nowrap capitalize ${t === tab ? 'bg-zinc-900 text-white' : 'hover:bg-zinc-100'}`}>
              {t} {counts.find((c) => c.status === t)?.n ?? 0}
            </Link>
          ))}
        </div>
        <ul className="min-h-0 flex-1 overflow-auto">
          {queue.map((l) => (
            <li key={l.id}>
              <Link href={`/?q=${tab}&lead=${l.id}`} aria-current={l.id === lead?.id} className="block border-b border-zinc-100 px-3 py-2 hover:bg-zinc-50 aria-[current=true]:bg-blue-50">
                <div className="flex justify-between gap-2">
                  <span className="truncate font-medium">{l.login}</span>
                  <span className="font-mono text-xs">{l.score?.toFixed(2) ?? '—'}</span>
                </div>
                <div className="truncate text-xs text-zinc-500">
                  {l.product ?? '—'} · {l.repo}
                  {l.human_label !== null && (l.human_label ? ' · ✓ fit' : ' · ✗ no fit')}
                </div>
              </Link>
            </li>
          ))}
        </ul>
        <p className="space-x-2 border-t border-zinc-200 p-2 text-xs text-zinc-500">
          <span><kbd>j</kbd>/<kbd>k</kbd> move</span>
          <span><kbd>a</kbd> approve</span>
          <span><kbd>e</kbd> edit</span>
          <span><kbd>r</kbd> reject</span>
          <span><kbd>1</kbd>/<kbd>0</kbd> fit / no fit</span>
        </p>
      </aside>
      {lead ? (
        <Detail lead={lead} tab={tab} mode={mode} prev={queue[index - 1]?.id ?? null} next={queue[index + 1]?.id ?? (index < 0 ? (queue[0]?.id ?? null) : null)} />
      ) : (
        <p className="col-span-2 p-8 text-zinc-500">
          {tab !== 'drafted'
            ? `No ${tab} leads.`
            : run.finished_at
              ? `Queue is empty — last pipeline run ${ago(run.finished_at)} · ${run.drafted ?? 0} drafts.`
              : 'Queue is empty — no pipeline run has finished yet.'}
        </p>
      )}
    </main>
    </>
  )
}

async function Detail({ lead, tab, mode, prev, next }: { lead: Lead; tab: string; mode: 'dry-run' | 'live'; prev: number | null; next: number | null }) {
  const [signals, drafts, facts, suppressed] = await Promise.all([
    all<Signal>("SELECT * FROM signals WHERE login=? ORDER BY CASE strength WHEN 'S' THEN 0 WHEN 'M' THEN 1 ELSE 2 END, updated_at DESC", [lead.login]),
    // ponytail: shows one draft (the lead's channel); add a switcher if the pipeline writes both
    all<Draft>('SELECT * FROM drafts WHERE lead_id=? ORDER BY (channel IS ?) DESC, id DESC LIMIT 1', [lead.id, lead.channel]),
    loadFacts(),
    isSuppressed(lead.login, lead.email),
  ])
  const draft = drafts[0]
  const evidence = parseList<Evidence>(draft?.evidence)
  const claims = parseClaims(draft?.claims).map((c) => {
    const [kind, key] = [c.source.slice(0, c.source.indexOf(':')), c.source.slice(c.source.indexOf(':') + 1)]
    const e = kind === 'evidence' ? evidence.find((x) => x.id === key) : undefined
    return {
      ...c,
      kind: kind === 'evidence' ? ('evidence' as const) : ('fact' as const),
      detail: e ? (e.quote ?? '') : kind === 'fact' ? (facts[key] ?? '') : '',
      url: safeUrl(e?.url),
    }
  })
  const drex = parseDrex(lead.drex_raw)
  const score = parseJson<Record<string, number>>(lead.score_breakdown, {})
  const alt = parseList<string>(lead.alt_products)
  // GitHub profiles often store the blog without a scheme
  const blog = safeUrl(lead.blog && !lead.blog.includes('://') ? `https://${lead.blog}` : lead.blog)

  return (
    <>
      <section className="min-h-0 space-y-4 overflow-auto border-r border-zinc-200 p-4">
        <div>
          <h1 className="text-base font-semibold">
            <a className="ext" href={`https://github.com/${lead.repo}`} target="_blank" rel="noreferrer">{lead.repo}</a>
          </h1>
          <p className="text-zinc-600">{lead.description}{lead.stars !== null && ` · ★ ${lead.stars}`}</p>
          <p className="mt-1">
            {lead.name ?? lead.login} ·{' '}
            <a className="ext" href={`https://github.com/${lead.login}`} target="_blank" rel="noreferrer">@{lead.login}</a>
            {lead.company && ` · ${lead.company}`}
            {lead.followers !== null && ` · ${lead.followers} followers`}
            {blog && <> · <a className="ext" href={blog} target="_blank" rel="noreferrer">blog</a></>}
          </p>
          <p>{lead.email ? <><span className="font-mono">{lead.email}</span> <span className="text-zinc-500">(from {lead.email_source ?? 'unknown'})</span></> : <span className="text-zinc-500">no public email</span>}</p>
        </div>

        <div>
          <h2>Signals</h2>
          {signals.length === 0 && <p className="text-zinc-500">None.</p>}
          {signals.map((s) => (
            <div key={s.id} className="mb-2">
              <p>
                <span className="rounded bg-zinc-200 px-1 font-mono text-xs">{s.strength}</span> {s.product} · {s.kind}{' '}
                <a className="ext font-mono text-xs" href={safeUrl(s.url)} target="_blank" rel="noreferrer">{s.repo !== lead.repo && `${s.repo} `}{s.ref}</a>
              </p>
              {s.snippet && <pre className="max-h-32 overflow-auto rounded bg-zinc-50 p-2 text-xs whitespace-pre-wrap wrap-anywhere">{s.snippet}</pre>}
            </div>
          ))}
        </div>

        <div>
          <h2>Score {lead.score?.toFixed(2) ?? '—'}</h2>
          <p className="font-mono text-xs">{Object.entries(score).map(([k, v]) => `${k} ${v}`).join('  ×  ') || 'no breakdown'}</p>
        </div>

        <div>
          <h2>
            Drex: {lead.product ?? '—'}
            {drex.source === 'haiku-fallback' && <span className="ml-2 rounded bg-amber-200 px-1 text-amber-900 normal-case">haiku-fallback</span>}
          </h2>
          {drex.probabilities.map(([name, p]) => (
            <div key={name} className="flex items-center gap-2 text-xs">
              <span className="w-20">{name}</span>
              <span className="h-2 flex-1 bg-zinc-100"><span className="block h-2 bg-zinc-600" style={{ width: `${p * 100}%` }} /></span>
              <span className="w-10 text-right font-mono">{p.toFixed(2)}</span>
            </div>
          ))}
          <p className="mt-1">worth_contacting: <span className="font-mono">{drex.worth?.toFixed(2) ?? '—'}</span></p>
          {alt.length > 0 && <p>also fits: {alt.join(', ')}</p>}
          {drex.skipReason && <p>skip reason: {drex.skipReason}</p>}
          {lead.drex_raw && (
            <details className="text-xs text-zinc-500">
              <summary>raw</summary>
              <pre className="whitespace-pre-wrap wrap-anywhere">{lead.drex_raw}</pre>
            </details>
          )}
        </div>

        <div>
          <h2>Evidence</h2>
          {evidence.length === 0 && <p className="text-zinc-500">None.</p>}
          {evidence.map((e) => (
            <div key={e.id} className="mb-2">
              <a className="ext font-mono text-xs" href={safeUrl(e.url)} target="_blank" rel="noreferrer">{e.file}{e.line ? `:${e.line}` : ''}</a>
              <pre className="max-h-32 overflow-auto rounded bg-zinc-50 p-2 text-xs whitespace-pre-wrap wrap-anywhere">{e.quote}</pre>
              <p className="text-zinc-600">{e.why_relevant}</p>
            </div>
          ))}
        </div>
      </section>

      <DraftPane
        key={lead.id}
        lead={{ id: lead.id, status: lead.status, label: lead.human_label, email: lead.email, contacted: !!lead.contacted_at, rejectReason: lead.reject_reason }}
        draft={draft ? { id: draft.id, channel: draft.channel, subject: draft.subject ?? '', body: draft.body, targetUrl: safeUrl(draft.target_url), edited: !!draft.edited, model: draft.model } : null}
        claims={claims}
        mode={mode}
        suppressed={suppressed}
        tab={tab}
        prev={prev}
        next={next}
      />
    </>
  )
}
