import Link from 'next/link'
import { all, CLIENT, lastRun } from '@/lib/db'
import { AB_SINCE, ago, confusion, FIT_THRESHOLD, parseJson, pct, UNGATED_THRESHOLD } from '@/lib/logic'
import { Header } from '../header'

const MANUAL_MIN = 15 // minutes an SDR spends researching and writing to one lead
const MIN_LABELS = 30 // below this, precision says little

// integration proposals are not client outreach: CLIENT keeps them out of the funnel
const distinct = (type: string, extra = '') => `(SELECT count(DISTINCT lead_id) FROM events WHERE type='${type}' ${extra} AND lead_id IN (SELECT id FROM leads l WHERE ${CLIENT}))`
// drafts that a later rescore took out of the queue stay in the table but are not counted
const HAS_DRAFT = `l.status!='skipped' AND ${CLIENT} AND EXISTS (SELECT 1 FROM drafts d WHERE d.lead_id=l.id)`
const HAS = (type: string) => `${CLIENT} AND EXISTS (SELECT 1 FROM events e WHERE e.lead_id=l.id AND e.type='${type}')`

function Bar({ value, max }: { value: number; max: number }) {
  return <span className="block h-2 w-full rounded-sm bg-surface-3"><span className="block h-2 rounded-sm bg-ink" style={{ width: `${max ? Math.min(100, (value / max) * 100) : 0}%` }} /></span>
}

function Stat({ title, value, note, hint }: { title: string; value: string; note?: React.ReactNode; hint?: string }) {
  return (
    <div className="flex flex-col" title={hint}>
      <h2 className="mb-0 font-sans text-sm text-ink-subtle">{title}</h2>
      <p className="order-first font-serif text-5xl leading-tight text-ink">{value}</p>
      {note && <p className="text-xs text-ink-subtle">{note}</p>}
    </div>
  )
}

export default async function Insights() {
  const [[f], labels, reasons, [cost], products, signals, runs, models, run] = await Promise.all([
    all<Record<string, number>>(`SELECT
      (SELECT count(*) FROM signals) signals,
      (SELECT count(*) FROM leads) leads,
      (SELECT count(*) FROM leads WHERE status<>'new') processed,
      (SELECT count(*) FROM leads l WHERE status NOT IN ('new','skipped') AND ${CLIENT}) fit,
      (SELECT count(*) FROM leads l WHERE ${HAS_DRAFT}) drafted,
      ${distinct('approved')} approved,
      ${distinct('sent')} sent,
      ${distinct('sent', "AND coalesce(json_extract(meta,'$.dry_run'),0)=0")} sent_real,
      ${distinct('click')} click,
      ${distinct('reply')} reply,
      (SELECT count(*) FROM leads l WHERE ${HAS_DRAFT} AND EXISTS (SELECT 1 FROM drafts d WHERE d.lead_id=l.id AND d.edited=1)) edited`),
    all<Parameters<typeof confusion>[0][number]>(`SELECT status, human_label, product, drex_fit, drex_raw FROM leads l WHERE human_label IS NOT NULL AND ${CLIENT}`),
    all<{ reject_reason: string; n: number }>(`SELECT coalesce(reject_reason,'other') reject_reason, count(*) n FROM leads l WHERE status='rejected' AND ${CLIENT} GROUP BY 1 ORDER BY n DESC`),
    all<{ cost: number | null; latency: number | null; n: number }>(
      "SELECT sum(cost_usd) cost, sum(latency_ms) latency, count(*) FILTER (WHERE status<>'new') n FROM leads"),
    all<{ product: string; leads: number; skipped: number; drafted: number; approved: number; sent: number; reply: number; score: number | null; cost: number }>(
      `SELECT coalesce(l.product,'—') product, count(*) leads, sum(l.status='skipped') skipped,
         sum(${HAS_DRAFT}) drafted, sum(${HAS('approved')}) approved, sum(${HAS('sent')}) sent, sum(${HAS('reply')}) reply,
         avg(l.score) score, sum(l.cost_usd) cost
       FROM leads l GROUP BY 1 ORDER BY leads DESC`),
    all<{ product: string; S: number; M: number; W: number }>(
      "SELECT product, sum(strength='S') S, sum(strength='M') M, sum(strength='W') W FROM signals GROUP BY product ORDER BY count(*) DESC"),
    all<{ id: number; started_at: string; finished_at: string | null; stats: string | null; cost_usd: number; error: string | null }>(
      'SELECT * FROM pipeline_runs ORDER BY started_at DESC LIMIT 30'),
    all<{ model: string; drafted: number; cost: number; approved: number; rejected: number; edited: number }>(
      `SELECT coalesce(d.model,'—') model, count(*) drafted, avg(d.cost_usd) cost, sum(${HAS('approved')}) approved,
         sum(l.status='rejected') rejected, sum(d.edited) edited
       FROM drafts d JOIN leads l ON l.id=d.lead_id WHERE d.created_at>=? AND ${CLIENT} GROUP BY 1 ORDER BY 1`, [AB_SINCE]),
    lastRun(),
  ])

  const funnel: [string, number, string?][] = [
    ['signals', f.signals], ['leads', f.leads], ['processed', f.processed], ['fit', f.fit], ['drafted', f.drafted],
    ['approved', f.approved],
    ['sent', f.sent, f.sent - f.sent_real ? `${f.sent - f.sent_real} of them dry-run` : undefined],
    ['click', f.click], ['reply', f.reply],
  ]
  const c = confusion(labels)
  const labelHint = c.n < MIN_LABELS && (
    <>Label leads in the <Link className="ext" href="/">Inbox</Link> with keys 1 / 0, at least {MIN_LABELS} needed (now {c.n}).</>
  )
  const avgSec = cost.n ? (cost.latency ?? 0) / cost.n / 1000 : 0
  // everything spent, skipped leads included, per lead that got a draft
  const draftSec = f.drafted ? (cost.latency ?? 0) / f.drafted / 1000 : 0

  return (
    <>
    <Header active="/insights" />
    <main className="page min-h-0 flex-1 overflow-auto">
    <div className="max-w-5xl space-y-6 p-4">
      <p className="text-xs text-ink-subtle">
        Data as of {new Date().toISOString().slice(11, 16)} UTC · {run.runs} pipeline {run.runs === 1 ? 'run' : 'runs'}
        {run.finished_at && ` · last finished ${ago(run.finished_at)}`}
      </p>
      <section className="grid grid-cols-4 gap-6 border-y border-hairline py-5">
        <Stat title="Drafts" value={String(f.drafted)} />
        <Stat title="Cost per draft" value={f.drafted ? `$${((cost.cost ?? 0) / f.drafted).toFixed(4)}` : '—'} hint={`All in: $${(cost.cost ?? 0).toFixed(4)} (skipped leads too) / ${f.drafted} drafted`} />
        <Stat title="Precision" value={pct(c.tp, c.tp + c.fp)} hint={`TP / (TP + FP) = ${c.tp} / ${c.tp + c.fp}`} note={c.tp + c.fp === 0 && labelHint} />
        <Stat title="Approval rate" value={pct(f.approved, f.drafted)} hint={`approved / drafted = ${f.approved} / ${f.drafted}`} />
      </section>

      <section>
        <h2 title="percent = share of the previous step">Funnel</h2>
        <table className="text-xs">
          <tbody>
            {funnel.map(([name, n, note], i) => (
              <tr key={name}>
                <td className="w-28">{name}</td>
                <td className="w-16 text-right font-mono">{n}</td>
                <td className="w-16 text-right font-mono text-ink-subtle">{i ? pct(n, funnel[i - 1][1]) : ''}</td>
                <td><Bar value={n} max={Math.max(...funnel.map((s) => s[1]))} /></td>
                <td className="w-40 text-xs text-ink-subtle">{note}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <details>
        <summary className="btn list-none">Details ▸</summary>
        <div className="mt-4 space-y-6">
      <section className="grid grid-cols-4 gap-6 border-y border-hairline py-5">
        <Stat title="Agreement" value={pct(c.tp + c.tn, c.n)} hint={`(TP + TN) / N = ${c.tp + c.tn} / ${c.n} labeled`} />
        <Stat title="Edited" value={pct(f.edited, f.drafted)} hint={`edited / drafted = ${f.edited} / ${f.drafted}`} />
      </section>

      <section className="grid grid-cols-2 gap-6">
        <div>
          <h2>Labels vs Drex decision ({c.n} labeled)</h2>
          <table>
            <thead><tr><th /><th>human: fit</th><th>human: no fit</th></tr></thead>
            <tbody>
              <tr><td>Drex: fit</td><td className="font-mono">TP {c.tp}</td><td className="font-mono">FP {c.fp}</td></tr>
              <tr><td>Drex: no fit</td><td className="font-mono">FN {c.fn}</td><td className="font-mono">TN {c.tn}</td></tr>
            </tbody>
          </table>
          <p className="mt-1 text-xs text-ink-subtle">
            Fit = product is not “none” and drex_fit ≥ {FIT_THRESHOLD} ({UNGATED_THRESHOLD} for scores without the gate), including {c.unreachable} skipped for reachability.
          </p>
        </div>
        <div>
          <h2>Reject reasons</h2>
          {reasons.length === 0 && <p className="text-ink-subtle">No rejections yet.</p>}
          {reasons.map((r) => (
            <div key={r.reject_reason} className="flex items-center gap-2">
              <span className="w-28">{r.reject_reason}</span>
              <span className="flex-1"><Bar value={r.n} max={reasons[0].n} /></span>
              <span className="w-8 text-right font-mono">{r.n}</span>
            </div>
          ))}
        </div>
      </section>

      <section className="grid grid-cols-4 gap-6 border-y border-hairline py-5">
        <Stat title="Cost per lead" value={cost.n ? `$${((cost.cost ?? 0) / cost.n).toFixed(4)}` : '—'} hint={`${cost.n} processed leads`} />
        <Stat title="Time per lead" value={cost.n ? `${avgSec.toFixed(1)} s` : '—'} hint={`model calls only, ${((cost.latency ?? 0) / 60000).toFixed(1)} min in total`} />
        <Stat title="Manual equivalent" value={`${((f.drafted * MANUAL_MIN) / 60).toFixed(1)} h`} hint={`${f.drafted} drafted × ~${MANUAL_MIN} min by hand`} />
        <Stat title="Speed-up" value={draftSec ? `×${Math.round((MANUAL_MIN * 60) / draftSec)}` : '—'} hint={`~${MANUAL_MIN} min by hand vs ${draftSec.toFixed(1)} s per draft, all included`} />
      </section>

      <section>
        <h2>Draft model</h2>
        {models.length === 0 && <p className="text-ink-subtle">No drafts since then yet.</p>}
        <table>
          <thead><tr><th>model</th><th>drafts</th><th>generation cost per draft</th><th>approved</th><th>rejected</th><th>edited</th></tr></thead>
          <tbody>
            {models.map((m) => (
              <tr key={m.model} className="font-mono">
                <td>{m.model}</td><td>{m.drafted}</td><td>${m.cost.toFixed(4)}</td>
                <td>{pct(m.approved, m.drafted)} ({m.approved})</td><td>{pct(m.rejected, m.drafted)} ({m.rejected})</td><td>{pct(m.edited, m.drafted)} ({m.edited})</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-1 text-xs text-ink-subtle">
          Since {AB_SINCE.slice(0, 16).replace('T', ' ')} UTC (before that Haiku failed on the token limit).
        </p>
      </section>

      <section>
        <h2>By product</h2>
        <table>
          <thead><tr><th>product</th><th>leads</th><th>skipped</th><th>drafted</th><th>approved</th><th>sent</th><th>replies</th><th>avg score</th><th>cost</th></tr></thead>
          <tbody>
            {products.map((p) => (
              <tr key={p.product} className="font-mono">
                <td>{p.product}</td><td>{p.leads}</td><td>{p.skipped}</td><td>{p.drafted}</td><td>{p.approved}</td><td>{p.sent}</td><td>{p.reply}</td>
                <td>{p.score?.toFixed(2) ?? '—'}</td><td>${p.cost.toFixed(4)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section>
        <h2>Signals by product and strength</h2>
        <table>
          <thead><tr><th>product</th><th>S</th><th>M</th><th>W</th></tr></thead>
          <tbody>
            {signals.map((s) => <tr key={s.product} className="font-mono"><td>{s.product}</td><td>{s.S}</td><td>{s.M}</td><td>{s.W}</td></tr>)}
          </tbody>
        </table>
      </section>

      <section>
        <h2>Pipeline runs</h2>
        {runs.length === 0 && <p className="text-ink-subtle">No runs yet.</p>}
        <table>
          <thead><tr><th>started (UTC)</th><th>duration</th><th>stats</th><th>cost</th><th>error</th></tr></thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id}>
                <td className="font-mono text-xs">{r.started_at.slice(0, 16).replace('T', ' ')}</td>
                <td>{r.finished_at ? `${Math.round((Date.parse(r.finished_at) - Date.parse(r.started_at)) / 1000)} s` : 'unfinished'}</td>
                <td className="text-xs">{Object.entries(parseJson<object>(r.stats, {})).map(([k, v]) => `${k} ${v}`).join(' · ')}</td>
                <td className="font-mono">${r.cost_usd.toFixed(4)}</td>
                <td className="text-xs text-danger">{r.error}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
        </div>
      </details>
    </div>
    </main>
    </>
  )
}
