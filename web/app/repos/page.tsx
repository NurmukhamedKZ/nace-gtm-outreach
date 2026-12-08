import Link from 'next/link'
import { all } from '@/lib/db'
import { ago, isBusy, parseJson, queueNote } from '@/lib/logic'
import { analyzeRepo } from '../actions'
import { Header } from '../header'
import { AutoRefresh } from './auto-refresh'

type Request = { id: number; repo: string; status: string; requested_at: string; started_at: string | null; stats: string | null; error: string | null }
const COUNTS = ['contributors', 'prs', 'issues', 'leads', 'drafted'] as const

export default async function Repos({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const invalid = !!(await searchParams).invalid
  const requests = await all<Request>('SELECT * FROM repo_requests ORDER BY id DESC LIMIT 20')
  const busy = isBusy(requests)
  const open = requests.some((r) => r.status === 'queued' || r.status === 'running')

  return (
    <>
    <Header active="/repos" />
    <main className="page min-h-0 flex-1 overflow-auto">
    <div className="max-w-5xl p-4">
      {open && <AutoRefresh />}
      <form action={analyzeRepo} className="mb-2 flex items-center gap-2">
        <input name="repo" required aria-label="GitHub repository" placeholder="owner/name or https://github.com/owner/name" className="field w-96 font-mono text-xs" />
        <button className="btn btn-primary">Analyze repo</button>
      </form>
      {invalid && <p role="alert" className="mb-2 text-danger">Not a GitHub repository. Use owner/name or a github.com URL.</p>}
      <p className="mb-4 text-xs text-ink-subtle">
        Public repositories only. Collects contributors with their public contacts, open PRs and issues, and drafts up to 10 messages. Nothing is sent.
      </p>
      <table>
        <thead>
          <tr><th>repository</th><th>status</th>{COUNTS.map((c) => <th key={c}>{c}</th>)}<th>requested</th><th /></tr>
        </thead>
        <tbody>
          {requests.map((r) => {
            const stats = parseJson<Record<string, unknown>>(r.stats, {})
            const note = queueNote(r.status, r.requested_at, busy)
            return (
              <tr key={r.id}>
                <td><a className="ext font-mono text-xs" href={`https://github.com/${r.repo}`} target="_blank" rel="noreferrer">{r.repo}</a></td>
                <td>
                  <span className={r.status === 'failed' ? 'text-danger' : ''}>{r.status}</span>
                  {note && <span className="block text-xs text-ink-subtle">{note}</span>}
                  {r.error && <span className="block max-w-xs text-xs text-ink-subtle wrap-anywhere">{r.error}</span>}
                </td>
                {COUNTS.map((c) => <td key={c} className="font-mono">{typeof stats[c] === 'number' ? stats[c] : '—'}</td>)}
                <td className="text-xs">{ago(r.requested_at)}</td>
                <td><Link className="ext whitespace-nowrap" href={{ pathname: '/leads', query: { repo: r.repo } }}>Leads from this repo</Link></td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {requests.length === 0 && <div className="empty mt-4"><p>No repositories analyzed yet.</p></div>}
    </div>
    </main>
    </>
  )
}
