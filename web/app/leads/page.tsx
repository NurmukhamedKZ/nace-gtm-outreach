import Link from 'next/link'
import { all } from '@/lib/db'
import { CHANNELS, PRODUCTS, STATUSES, whySkipped } from '@/lib/logic'
import { markReplied, suppressLead } from '../actions'
import { Header } from '../header'

type Row = {
  id: number; login: string; company: string | null; repo: string; product: string | null; channel: string | null
  score: number | null; drex_fit: number | null; status: string; contacted_at: string | null; human_label: number | null; cost_usd: number; suppressed: number; drex_raw: string | null
}

export default async function Leads({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams
  const one = (k: string) => (typeof sp[k] === 'string' ? (sp[k] as string) : '')
  const [product, status, channel] = [one('product'), one('status'), one('channel')]
  const asc = one('sort') === 'asc'
  const where: string[] = []
  const args: string[] = []
  if (product) { where.push('l.product=?'); args.push(product) }
  if (status === 'outbox') where.push("l.status IN ('approved','sent')")
  else if (status) { where.push('l.status=?'); args.push(status) }
  if (channel) { where.push('l.channel=?'); args.push(channel) }

  // ponytail: no pagination, fine for hundreds of leads; add LIMIT/OFFSET past a few thousand
  const rows = await all<Row>(
    `SELECT l.*, p.company, EXISTS (SELECT 1 FROM suppression s WHERE (s.kind='login' AND s.value=lower(l.login))
       OR (s.kind='email' AND s.value=lower(p.email))
       OR (s.kind='domain' AND s.value=substr(lower(p.email), instr(p.email,'@')+1))) suppressed
     FROM leads l LEFT JOIN people p USING (login)
     ${where.length ? 'WHERE ' + where.join(' AND ') : ''}
     ORDER BY l.score ${asc ? 'ASC' : 'DESC'}, l.id`,
    args,
  )
  const select = (name: string, value: string, options: string[]) => (
    <select name={name} aria-label={name} defaultValue={value} className="field">
      <option value="">all {name === 'status' ? 'statuses' : `${name}s`}</option>
      {options.map((o) => <option key={o} value={o}>{o}</option>)}
    </select>
  )

  return (
    <>
    <Header active="/leads" />
    <main className="min-h-0 flex-1 overflow-auto">
    <div className="p-4">
      {/* key: reset the selects when a link changes the filters */}
      <form key={`${product}|${status}|${channel}`} className="mb-3 flex items-center gap-2">
        {select('product', product, [...PRODUCTS.filter((p) => p !== '*'), 'none'])}
        {select('status', status, ['outbox', ...STATUSES])}
        {select('channel', channel, CHANNELS)}
        <input type="hidden" name="sort" value={asc ? 'asc' : 'desc'} />
        <button className="btn">Filter</button>
        <Link className="btn" href="/leads?status=outbox">Outbox</Link>
        <Link className="ext" href="/leads">reset</Link>
        <span className="ml-auto text-ink-subtle">{rows.length} leads</span>
      </form>
      <div className="overflow-x-auto">
      <table>
        <thead>
          <tr>
            <th>login</th><th>company</th><th>repo</th><th>product</th><th>channel</th>
            <th aria-sort={asc ? 'ascending' : 'descending'}>
              <Link href={{ pathname: '/leads', query: { product, status, channel, sort: asc ? 'desc' : 'asc' } }}>score {asc ? '↑' : '↓'}</Link>
            </th>
            <th>drex_fit</th><th>status</th><th>label</th><th>cost</th><th>actions</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((l) => (
            <tr key={l.id}>
              <td className="font-medium text-ink">{l.login}</td>
              <td>{l.company ?? '—'}</td>
              <td className="font-mono text-xs">{l.repo}</td>
              <td>{l.product ?? '—'}</td>
              <td>{l.channel ?? '—'}</td>
              <td className="font-mono">{l.score?.toFixed(2) ?? '—'}</td>
              <td className="font-mono">{l.drex_fit?.toFixed(2) ?? '—'}</td>
              <td>
                {l.status}{!!l.suppressed && <span className="ml-1 text-danger">· suppressed</span>}
                {l.status === 'skipped' && <span className="block text-xs text-ink-subtle">{whySkipped(l.drex_raw, l.product, l.drex_fit)}</span>}
              </td>
              <td>{l.human_label === null ? '—' : l.human_label ? 'fit' : 'no fit'}</td>
              <td className="font-mono">${l.cost_usd.toFixed(4)}</td>
              <td className="whitespace-nowrap">
                <div className="flex gap-2">
                <Link className="ext" href={`/?lead=${l.id}`}>Open</Link>
                {l.status === 'sent' && l.contacted_at && (
                  <form action={markReplied}><button className="ext" name="id" value={l.id}>Mark replied</button></form>
                )}
                {!l.suppressed && (
                  <details>
                    <summary className="text-ink-subtle hover:text-ink">Suppress</summary>
                    <form action={suppressLead}><button className="btn" name="id" value={l.id}>Never contact {l.login}</button></form>
                  </details>
                )}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      {rows.length === 0 && <p className="p-4 text-ink-subtle">No leads match.</p>}
    </div>
    </main>
    </>
  )
}
