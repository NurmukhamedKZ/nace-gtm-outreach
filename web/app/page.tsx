import Link from 'next/link'
import { readFile } from 'node:fs/promises'
import path from 'node:path'
import { all, getMode, INBOX_ORDER, isSuppressed, lastRun, SOURCE } from '@/lib/db'
import { ago, parseClaims, parseDrex, parseFacts, parseJson, parseList, roleLabel, safeUrl, sourceLabel, STATUSES, whySkipped } from '@/lib/logic'
import { DraftPane } from './draft-pane'
import { Header } from './header'

type Lead = {
  id: number; login: string; repo: string; product: string | null; alt_products: string | null; channel: string | null
  score: number | null; score_breakdown: string | null; drex_raw: string | null; drex_fit: number | null; status: string
  human_label: number | null; reject_reason: string | null; contacted_at: string | null
  name: string | null; email: string | null; email_source: string | null; company: string | null
  followers: number | null; blog: string | null; description: string | null; stars: number | null; source: string | null
}
type Signal = { id: number; product: string; strength: string; kind: string; ref: string; url: string | null; snippet: string | null; repo: string }
type Draft = { id: number; channel: string; subject: string | null; body: string; target_url: string | null; evidence: string | null; claims: string | null; edited: number; model: string | null }
type Evidence = { id: string; file?: string; line?: number; quote?: string; url?: string; why_relevant?: string }
const SELECT = `SELECT l.*, p.name, p.email, p.email_source, p.company, p.followers, p.blog, r.description, r.stars, ${SOURCE}
  FROM leads l LEFT JOIN people p USING (login) LEFT JOIN repos r ON r.full_name = l.repo`
const TABS = ['drafted', 'approved', 'skipped']

/** A contributor signal's ref is the login; its snippet starts with "path:line", then that line. */
function signalLine(s: Signal) {
  const [head, line] = s.kind === 'contributor' ? (s.snippet ?? '').split('\n') : [s.ref, s.snippet]
  return { text: line, url: safeUrl(s.url), where: head.split('/').pop() }
}

// ponytail: relative to the web/ cwd; if the host doesn't ship the file, claims show the key only
const loadFacts = () =>
  readFile(path.join(process.cwd(), '..', 'pipeline', 'facts.yaml'), 'utf8').then(parseFacts, () => ({}) as Record<string, string>)

export default async function Inbox({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams
  const picked = Number(sp.lead) ? (await all<Lead>(`${SELECT} WHERE l.id=?`, [Number(sp.lead)]))[0] : undefined
  const tab = STATUSES.includes(String(sp.q)) ? String(sp.q) : (picked?.status ?? 'drafted')
  const [queue, counts, mode, run] = await Promise.all([
    all<Lead>(`${SELECT} WHERE l.status=? ORDER BY ${INBOX_ORDER}`, [tab]),
    all<{ status: string; n: number }>('SELECT status, count(*) n FROM leads GROUP BY status'),
    getMode(),
    lastRun(),
  ])
  const lead = picked ?? queue[0]
  const index = queue.findIndex((l) => l.id === lead?.id)
  const integration = queue.map((l) => parseDrex(l.drex_raw).integration)

  return (
    <>
    <Header active="/" />
    <main className="framed grid min-h-0 flex-1 grid-cols-[24rem_minmax(0,1fr)] grid-rows-[minmax(0,1fr)]">
      <aside className="flex min-h-0 flex-col border-r border-hairline bg-surface-1">
        <div className="flex flex-wrap gap-1 border-b border-hairline p-2">
          {[...TABS, ...(TABS.includes(tab) ? [] : [tab])].map((t) => (
            <Link key={t} href={`/?q=${t}`} className={`rounded-md px-2 py-1 text-xs font-medium whitespace-nowrap capitalize ${t === tab ? 'bg-surface-3 text-ink' : 'text-ink-subtle hover:bg-surface-2 hover:text-ink'}`}>
              {t} {counts.find((c) => c.status === t)?.n ?? 0}
            </Link>
          ))}
        </div>
        <ul className="min-h-0 flex-1 overflow-auto">
          {queue.map((l, i) => (
            <li key={l.id}>
              {tab === 'drafted' && integration[i] && !integration[i - 1] && (
                <h2 className="mb-0 border-b border-hairline bg-surface-2 px-3 py-1 font-sans text-xs font-semibold text-ink-subtle">Integration · {integration.filter(Boolean).length}</h2>
              )}
              <Link href={`/?q=${tab}&lead=${l.id}`} aria-current={l.id === lead?.id} className="block border-b border-l-2 border-b-hairline border-l-transparent px-3 py-2 hover:bg-surface-2 aria-[current=true]:border-l-ink-muted aria-[current=true]:bg-surface-3">
                <span className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate">
                  <span className="font-medium text-ink">{l.login}</span> <span className="text-xs text-ink-subtle">{l.repo}</span>
                </span>
                {l.human_label !== null && <span className="text-xs text-ink-subtle" title={l.human_label ? 'labeled fit' : 'labeled no fit'}>{l.human_label ? '✓' : '✗'}</span>}
                {tab !== 'drafted' && integration[i] && <span className="pill">integration</span>}
                {l.product && <span className="pill pill-ink">{l.product}</span>}
                <span className="w-8 text-right font-mono text-xs tabular-nums text-ink-muted">{l.score?.toFixed(2) ?? '—'}</span>
                </span>
                <span className="block truncate text-xs text-ink-subtle">
                  {[sourceLabel(l.source, roleLabel(l.login, l.repo, l.drex_raw))?.text, roleLabel(l.login, l.repo, l.drex_raw), l.description].filter(Boolean).join(' · ')}
                </span>
              </Link>
            </li>
          ))}
        </ul>
        <p className="truncate border-t border-hairline p-2 text-xs text-ink-subtle">
          <kbd>j</kbd>/<kbd>k</kbd> move · <kbd>a</kbd> approve · <kbd>e</kbd> edit · <kbd>r</kbd> reject · <kbd>1</kbd>/<kbd>0</kbd> fit
        </p>
      </aside>
      {lead ? (
        <Detail lead={lead} tab={tab} mode={mode} prev={queue[index - 1]?.id ?? null} next={queue[index + 1]?.id ?? (index < 0 ? (queue[0]?.id ?? null) : null)} />
      ) : (
        <div className="empty m-4 self-start">
        <p>
          {tab !== 'drafted'
            ? `No ${tab} leads.`
            : run.finished_at
              ? `Queue is empty — last pipeline run ${ago(run.finished_at)} · ${run.drafted ?? 0} drafts.`
              : 'Queue is empty — no pipeline run has finished yet.'}
        </p>
        </div>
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
  const role = roleLabel(lead.login, lead.repo, lead.drex_raw)
  const source = sourceLabel(lead.source, role)
  const score = parseJson<Record<string, number>>(lead.score_breakdown, {})
  const alt = parseList<string>(lead.alt_products)
  // GitHub profiles often store the blog without a scheme
  const blog = safeUrl(lead.blog && !lead.blog.includes('://') ? `https://${lead.blog}` : lead.blog)
  // the one line that says why this person: the best evidence, or the strongest signal when there is no draft
  const main = evidence[0]
    ? { text: evidence[0].quote, url: safeUrl(evidence[0].url), where: `${evidence[0].file?.split('/').pop()}${evidence[0].line ? `:${evidence[0].line}` : ''}` }
    : signals[0] && signalLine(signals[0])

  return (
    <section className="min-h-0 overflow-auto p-4">
      <div className="card mx-auto max-w-3xl space-y-4">
        <div className="space-y-1">
          <p className="wrap-anywhere">
            <a className="ext font-medium" href={`https://github.com/${lead.login}`} target="_blank" rel="noreferrer">@{lead.login}</a>
            {' · '}<a className="ext" href={`https://github.com/${lead.repo}`} target="_blank" rel="noreferrer">{lead.repo}</a>
            {' · '}{lead.email ? <span className="font-mono text-xs text-ink-muted">{lead.email}</span> : <span className="text-ink-subtle">no public email</span>}
          </p>
          <p className="truncate text-xs text-ink-subtle" title={lead.description ?? ''}>
            {source && <a className="ext" href={source.url} target="_blank" rel="noreferrer">{source.text}</a>}
            {[role, lead.description].filter(Boolean).map((text, i) => `${source || i ? ' · ' : ''}${text}`)}
          </p>
          <p className="flex items-center gap-2 text-xs whitespace-nowrap text-ink-subtle">
            <span className="pill pill-ink">{lead.product ?? 'not scored'}</span>
            {lead.drex_fit !== null && <span className="tabular-nums">fit {lead.drex_fit.toFixed(2)}</span>}
            {drex.integration && <span className="pill">integration</span>}
            {drex.contributesToTool && <span className="pill">contributes to a tool</span>}
            {drex.source === 'haiku-fallback' && <span className="pill bg-evidence text-evidence-ink">haiku-fallback</span>}
            {lead.status === 'skipped' && <span>skipped: {whySkipped(lead.drex_raw, lead.product, lead.drex_fit) ?? 'no reason'}</span>}
            {main && (
              <>
                <code className="min-w-0 flex-1 truncate font-mono text-ink-muted" title={main.text ?? ''}>{main.text}</code>
                <a className="ext font-mono" href={main.url} target="_blank" rel="noreferrer">{main.where}</a>
              </>
            )}
          </p>
        </div>

        <DraftPane
          key={`draft-${lead.id}`}
          lead={{ id: lead.id, status: lead.status, label: lead.human_label, email: lead.email, contacted: !!lead.contacted_at, rejectReason: lead.reject_reason }}
          draft={draft ? { id: draft.id, channel: draft.channel, subject: draft.subject ?? '', body: draft.body, targetUrl: safeUrl(draft.target_url), edited: !!draft.edited, model: draft.model } : null}
          claims={claims}
          mode={mode}
          suppressed={suppressed}
          tab={tab}
          prev={prev}
          next={next}
        />

        <details key={`details-${lead.id}`} className="border-t border-hairline pt-3">
          <summary className="text-ink-subtle hover:text-ink">Details</summary>
          <div className="mt-3 space-y-4">
            <div className="text-ink-subtle">
              <p>{lead.description}{lead.stars !== null && ` · ★ ${lead.stars}`}</p>
              <p>
                {lead.name ?? lead.login}
                {lead.company && ` · ${lead.company}`}
                {lead.followers !== null && ` · ${lead.followers} followers`}
                {blog && <> · <a className="ext" href={blog} target="_blank" rel="noreferrer">blog</a></>}
                {lead.email && ` · email from ${lead.email_source ?? 'unknown'}`}
              </p>
            </div>

            <div>
              <h2>Signals</h2>
              {signals.length === 0 && <p className="text-ink-subtle">None.</p>}
              {signals.map((s) => (
                <div key={s.id} className="mb-2">
                  <p>
                    <span className="rounded-sm border border-hairline-strong bg-surface-2 px-1 font-mono text-xs text-ink-muted">{s.strength}</span> {s.product} · {s.kind}{' '}
                    <a className="ext font-mono text-xs" href={safeUrl(s.url)} target="_blank" rel="noreferrer">{s.repo !== lead.repo && `${s.repo} `}{s.ref}</a>
                  </p>
                  {s.snippet && <pre className="code max-h-32 overflow-auto">{s.snippet}</pre>}
                </div>
              ))}
            </div>

            <div>
              <h2>Score {lead.score?.toFixed(2) ?? '—'}</h2>
              <p className="font-mono text-xs tabular-nums text-ink-muted">{Object.entries(score).map(([k, v]) => `${k} ${v}`).join('  ×  ') || 'no breakdown'}</p>
            </div>

            <div>
              <h2>Drex: {lead.product ?? '—'}</h2>
              {drex.probabilities.map(([name, p]) => (
                <div key={name} className="flex items-center gap-2 text-xs">
                  <span className="w-20">{name}</span>
                  <span className="h-1 flex-1 rounded-sm bg-surface-3"><span className={`block h-1 rounded-sm ${name === lead.product ? 'bg-primary' : 'bg-ink-subtle'}`} style={{ width: `${p * 100}%` }} /></span>
                  <span className="w-10 text-right font-mono tabular-nums">{p.toFixed(2)}</span>
                </div>
              ))}
              <p className="mt-1">worth_contacting: <span className="font-mono">{drex.worth?.toFixed(2) ?? '—'}</span></p>
              <p>uses_not_provides: <span className="font-mono">{drex.usesNotProvides?.toFixed(2) ?? '—'}</span></p>
              {alt.length > 0 && <p>also fits: {alt.join(', ')}</p>}
              {lead.drex_raw && (
                <details className="text-xs text-ink-subtle">
                  <summary>raw</summary>
                  <pre className="code">{lead.drex_raw}</pre>
                </details>
              )}
            </div>

            <div>
              <h2>Evidence</h2>
              {evidence.length === 0 && <p className="text-ink-subtle">None.</p>}
              {evidence.map((e) => (
                <div key={e.id} className="mb-2">
                  <a className="ext font-mono text-xs" href={safeUrl(e.url)} target="_blank" rel="noreferrer">{e.file}{e.line ? `:${e.line}` : ''}</a>
                  <pre className="code max-h-32 overflow-auto">{e.quote}</pre>
                  <p className="text-ink-subtle">{e.why_relevant}</p>
                </div>
              ))}
            </div>
          </div>
        </details>
      </div>
    </section>
  )
}
