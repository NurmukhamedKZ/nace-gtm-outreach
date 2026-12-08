import Link from 'next/link'
import { all } from '@/lib/db'
import { CHANNELS, PRODUCTS } from '@/lib/logic'
import { saveTemplate, toggleTemplate } from '../actions'
import { Header } from '../header'

type Template = { id: number; product: string; channel: string; name: string; prompt: string; active: number }
type Lead = { id: number; login: string; repo: string; product: string; token: string }

export default async function Templates({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams
  const templates = await all<Template>('SELECT * FROM templates ORDER BY product, channel, id')
  const isNew = sp.id === 'new'
  const t = isNew ? undefined : (templates.find((x) => x.id === Number(sp.id)) ?? templates[0])
  const matching = await all<Lead>(
    `SELECT id, login, repo, product, token FROM leads
     WHERE product IS NOT NULL AND product<>'none' AND ? IN ('*', product) ORDER BY score DESC LIMIT 100`,
    [t?.product ?? '*'],
  )
  const lead = matching.find((l) => l.id === Number(sp.lead)) ?? matching[0]
  // same substitution as the pipeline: {product} and {link}
  const base = (process.env.PUBLIC_BASE_URL || 'http://localhost:3000').replace(/\/$/, '')
  const preview = t && lead && t.prompt.replaceAll('{product}', lead.product).replaceAll('{link}', `${base}/r/${lead.token}`)
  const options = (list: string[]) => list.map((o) => <option key={o} value={o}>{o}</option>)

  return (
    <>
    <Header active="/templates" />
    <main className="page min-h-0 flex-1 overflow-auto">
    <div className="grid grid-cols-[16rem_minmax(0,1fr)] gap-4 p-4">
      <aside>
        <ul>
          {templates.map((x) => (
            <li key={x.id}>
              <Link href={`/templates?id=${x.id}`} aria-current={x.id === t?.id} className={`block rounded-md px-2 py-1 hover:bg-surface-2 aria-[current=true]:bg-surface-3 ${x.active ? 'text-ink' : 'text-ink-subtle'}`}>
                {x.name}
                <span className="block text-xs text-ink-subtle">{x.product} · {x.channel}{!x.active && ' · off'}</span>
              </Link>
            </li>
          ))}
        </ul>
        <Link className="btn mt-2 inline-block" href="/templates?id=new">New template</Link>
      </aside>

      <div className="max-w-3xl space-y-4">
        {/* key: reload the uncontrolled fields when another template is picked */}
        <form key={t?.id ?? 'new'} action={saveTemplate} className="space-y-2">
          <input type="hidden" name="id" value={t?.id ?? ''} />
          <div className="flex gap-2">
            <input name="name" aria-label="Name" placeholder="Name" required defaultValue={t?.name} className="field flex-1" />
            <select name="product" aria-label="Product" defaultValue={t?.product ?? '*'} className="field">{options(PRODUCTS)}</select>
            <select name="channel" aria-label="Channel" defaultValue={t?.channel ?? 'email'} className="field">{options(CHANNELS)}</select>
          </div>
          <textarea name="prompt" aria-label="Prompt" required rows={12} defaultValue={t?.prompt} className="field w-full font-mono text-xs" placeholder="Prompt. {product} and {link} are substituted." />
          <button className="btn">Save</button>
        </form>
        {t && (
          <>
            <form action={toggleTemplate}>
              <button className="btn" name="id" value={t.id}>{t.active ? 'Disable' : 'Enable'}</button>
              <span className="ml-2 text-ink-subtle">{t.active ? 'Used by the pipeline.' : 'Off: the pipeline ignores it.'}</span>
            </form>
            <details open={sp.lead !== undefined}>
              <summary className="btn mb-2 list-none">Preview</summary>
              {lead ? (
                <>
                  <form className="mb-2 flex gap-2">
                    <input type="hidden" name="id" value={t.id} />
                    <select key={lead.id} name="lead" aria-label="Lead" defaultValue={lead.id} className="field">
                      {matching.map((l) => <option key={l.id} value={l.id}>{l.login} · {l.product} · {l.repo}</option>)}
                    </select>
                    <button className="btn">Show</button>
                  </form>
                  <pre className="code">{preview}</pre>
                </>
              ) : (
                <p className="text-ink-subtle">No leads for this product yet.</p>
              )}
            </details>
          </>
        )}
      </div>
    </div>
    </main>
    </>
  )
}
