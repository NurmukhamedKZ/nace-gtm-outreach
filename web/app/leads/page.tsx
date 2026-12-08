import Link from 'next/link'
import { all, FROM_REPO } from '@/lib/db'
import { CHANNELS, parseDrex, PRODUCTS, safeUrl, STATUSES, whySkipped } from '@/lib/logic'
import { markReplied, suppressLead } from '../actions'
import { Header } from '../header'

type Row = {
  id: number; login: string; company: string | null; repo: string; product: string | null; channel: string | null
  score: number | null; drex_fit: number | null; status: string; contacted_at: string | null; human_label: number | null; cost_usd: number; suppressed: number; drex_raw: string | null
  email: string | null; email_source: string | null; blog: string | null; twitter: string | null
}

const COLS = 'grid grid-cols-[minmax(0,1.5fr)_minmax(0,2fr)_5rem_minmax(0,1.2fr)_4rem] gap-2 px-2 py-1'

export default async function Leads({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams
  const one = (k: string) => (typeof sp[k] === 'string' ? (sp[k] as string) : '')
  const [product, status, channel, repo] = [one('product'), one('status'), one('channel'), one('repo')]
  const asc = one('sort') === 'asc'
  const where: string[] = []
  const args: string[] = []
  if (product) { where.push('l.product=?'); args.push(product) }
  if (status === 'outbox') where.push("l.status IN ('approved','sent')")
  else if (status) { where.push('l.status=?'); args.push(status) }
  if (channel) { where.push('l.channel=?'); args.push(channel) }
  if (repo) { where.push(FROM_REPO); args.push(repo, repo, repo) }

  // ponytail: no pagination, fine for hundreds of leads; add LIMIT/OFFSET past a few thousand
  const rows = await all<Row>(
    `SELECT l.*, p.company, p.email, p.email_source, p.blog, p.twitter, EXISTS (SELECT 1 FROM suppression s WHERE (s.kind='login' AND s.value=lower(l.login))
       OR (s.kind='email' AND s.value=lower(p.email))
       OR (s.kind='domain' AND s.value=substr(lower(p.email), instr(p.email,'@')+1))) suppressed
     FROM leads l LEFT JOIN people p USING (login)
     ${where.length ? 'WHERE ' + where.join(' AND ') : ''}
     ORDER BY l.score ${asc ? 'ASC' : 'DESC'}, l.id`,
    args,
  )
  const select = (name: string, value: string, options: string[]) => (
    <select name={name} aria-label={name} defaultValue={value} className="field text-xs">
      <option value="">all {name === 'status' ? 'statuses' : `${name}s`}</option>
      {options.map((o) => <option key={o} value={o}>{o}</option>)}
    </select>
  )

  return (
    <>
    <Header active="/leads" />
    <main className="page min-h-0 flex-1 overflow-auto">
    <div className="p-4">
      {/* key: reset the selects when a link changes the filters */}
      <form key={`${product}|${status}|${channel}|${repo}`} className="mb-3 flex items-center gap-2">
        {select('product', product, [...PRODUCTS.filter((p) => p !== '*'), 'none'])}
        {select('status', status, ['outbox', ...STATUSES])}
        {select('channel', channel, CHANNELS)}
        <input type="hidden" name="sort" value={asc ? 'asc' : 'desc'} />
        {repo && <input type="hidden" name="repo" value={repo} />}
        <button className="btn">Filter</button>
        <Link className="btn" href="/leads?status=outbox">Outbox</Link>
        {repo && <span className="pill font-mono">repo: {repo}</span>}
        {(product || status || channel || repo) && <Link className="ext" href="/leads">reset</Link>}
        <span className="ml-auto text-ink-subtle">{rows.length} leads</span>
      </form>
      {/* <details> rows: the whole row opens, no client code */}
      <div className="tabular-nums">
        <div className={`${COLS} border-b border-hairline-strong text-xs font-medium text-ink-subtle`}>
          <span>login</span><span>repo</span><span>product</span><span>status</span>
          <Link aria-label={`sort by score, now ${asc ? 'ascending' : 'descending'}`} href={{ pathname: '/leads', query: { product, status, channel, repo, sort: asc ? 'desc' : 'asc' } }}>score {asc ? '↑' : '↓'}</Link>
        </div>
        {rows.map((l) => (
          <details key={l.id} className="border-b border-hairline open:bg-surface-2">
            <summary className={`${COLS} list-none hover:bg-surface-2`}>
              <span className="truncate">
                <span className="font-medium text-ink">{l.login}</span>
                <span className="block truncate text-xs text-ink-subtle">{[l.email, l.blog, l.twitter && `@${l.twitter}`].filter(Boolean).join(' · ') || 'no public contact'}</span>
              </span>
              <span className="truncate font-mono text-xs text-ink-muted">
                {l.repo}{parseDrex(l.drex_raw).contributesToTool && <span className="pill ml-2 font-sans">contributes to a tool</span>}
              </span>
              <span className="text-ink-muted">{l.product ?? '—'}</span>
              <span className="text-ink-muted">
                {l.status}{!!l.suppressed && <span className="ml-1 text-danger">· suppressed</span>}
                {l.status === 'skipped' && <span className="block text-xs text-ink-subtle">{whySkipped(l.drex_raw, l.product, l.drex_fit)}</span>}
              </span>
              <span className="font-mono text-ink-muted">{l.score?.toFixed(2) ?? '—'}</span>
            </summary>
            <div className="flex flex-wrap items-center gap-4 px-2 pb-2 text-xs text-ink-subtle">
              <a className="ext" href={`https://github.com/${l.login}`} target="_blank" rel="noreferrer">GitHub profile</a>
              <span>email {l.email ? `${l.email} (from ${l.email_source ?? 'unknown'})` : '—'}</span>
              {l.blog && <a className="ext" href={safeUrl(l.blog.includes('://') ? l.blog : `https://${l.blog}`)} target="_blank" rel="noreferrer">{l.blog}</a>}
              <span>company {l.company ?? '—'}</span>
              <span>channel {l.channel ?? '—'}</span>
              <span>drex_fit {l.drex_fit?.toFixed(2) ?? '—'}</span>
              <span>label {l.human_label === null ? '—' : l.human_label ? 'fit' : 'no fit'}</span>
              <span>cost ${l.cost_usd.toFixed(4)}</span>
              <Link className="ext" href={`/?lead=${l.id}`}>Open</Link>
              {l.status === 'sent' && l.contacted_at && (
                <form action={markReplied}><button className="ext" name="id" value={l.id}>Mark replied</button></form>
              )}
              {!l.suppressed && (
                <details>
                  <summary className="hover:text-ink">Suppress</summary>
                  <form action={suppressLead}><button className="btn" name="id" value={l.id}>Never contact {l.login}</button></form>
                </details>
              )}
            </div>
          </details>
        ))}
      </div>
      {rows.length === 0 && <div className="empty mt-4"><p>No leads match.</p></div>}
    </div>
    </main>
    </>
  )
}
