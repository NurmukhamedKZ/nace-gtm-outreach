// Pure helpers, safe to import from both server and client.
import ab from '../ab.json' with { type: 'json' }
import fitRule from '../fit.json' with { type: 'json' }

/** The same numbers pipeline/rules.py reads. */
export const FIT_THRESHOLD: number = fitRule.threshold
export const UNGATED_THRESHOLD: number = fitRule.ungated_threshold

/** The bar for drex_fit: lower for the three-factor gated score. Same rule as rules.threshold() in the pipeline. */
export function threshold(drexRaw: unknown) {
  const raw = parseJson<Drex>(drexRaw, {})
  // older requested and issue-author scores have two factors: only a "gated" mark says they have three
  const marked = raw.requested || raw.issue_author
  return raw.answers?.uses_not_provides !== undefined && (raw.gated || !marked) ? FIT_THRESHOLD : UNGATED_THRESHOLD
}

/** The draft model A/B starts here; the reason is in ab.json. */
export const AB_SINCE: string = ab.since

export type Claim = { quote: string; source: string }

export function parseJson<T>(s: unknown, fallback: T): T {
  try {
    return (typeof s === 'string' ? (JSON.parse(s) as T) : fallback) ?? fallback
  } catch {
    return fallback
  }
}

export function parseClaims(s: unknown): Claim[] {
  const v = parseJson<unknown>(s, [])
  return Array.isArray(v) ? v.filter((c) => typeof c?.quote === 'string' && typeof c?.source === 'string') : []
}

/** Splits body at claim boundaries; each segment lists the claims covering it. */
export function segments(body: string, claims: Claim[]) {
  const ranges = claims.map((c) => {
    const start = c.quote ? body.indexOf(c.quote) : -1
    return start < 0 ? null : [start, start + c.quote.length]
  })
  const cuts = [...new Set([0, body.length, ...ranges.flatMap((r) => r ?? [])])].sort((a, b) => a - b)
  const segs = cuts.slice(1).map((end, i) => ({
    text: body.slice(cuts[i], end),
    claims: ranges.flatMap((r, n) => (r && r[0] <= cuts[i] && r[1] >= end ? [n] : [])),
  }))
  return { segs, missing: ranges.flatMap((r, n) => (r ? [] : [n])) }
}

type Labeled = { status: string; human_label: number | null; product: string | null; drex_fit: number | null; drex_raw?: string | null }

/**
 * Drex decision against the human label. Fit is the pipeline's own rule (product not 'none', drex_fit >= threshold()),
 * not the status: a fit lead can be skipped just because there is no way to reach it (`unreachable`).
 */
export function confusion(rows: Labeled[]) {
  const c = { tp: 0, fp: 0, fn: 0, tn: 0, n: 0, unreachable: 0 }
  for (const r of rows) {
    if (r.human_label === null || r.product === null || r.drex_fit === null) continue // not labeled or not scored
    const fit = r.product !== 'none' && r.drex_fit >= threshold(r.drex_raw)
    c[fit ? (r.human_label ? 'tp' : 'fp') : r.human_label ? 'fn' : 'tn']++
    c.n++
    if (fit && r.status === 'skipped') c.unreachable++
  }
  return c
}

export const pct = (n: number, of: number) => (of ? `${Math.round((n / of) * 100)}%` : '—')

// ponytail: reads only the flat `key: "value"` shape of facts.yaml; use a yaml parser if it ever nests
export function parseFacts(text: string): Record<string, string> {
  return Object.fromEntries([...text.matchAll(/^(\w+):\s*"(.*?)"/gm)].map((m) => [m[1], m[2]]))
}

export const gmailUrl = (to: string, subject: string, body: string) =>
  `https://mail.google.com/mail/?view=cm&to=${encodeURIComponent(to)}&su=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`

export const safeUrl = (u: unknown) => (typeof u === 'string' && /^https?:\/\//i.test(u) ? u : undefined)

export function ago(stamp: string, now = new Date()) {
  const min = Math.floor((now.getTime() - Date.parse(stamp)) / 60_000)
  if (min < 1) return 'just now'
  return min < 60 ? `${min} min ago` : `${Math.floor(min / 60)} h ${min % 60} min ago`
}

export const REJECT_REASONS = ['wrong_product', 'not_relevant', 'bad_tone', 'factual_error', 'other'] as const
export const PRODUCTS = ['*', 'drex', 'router', 'browser', 'docs', 'search', 'finance', 'drex_open', 'mcp']
export const CHANNELS = ['email', 'github']
export const STATUSES = ['new', 'skipped', 'drafted', 'approved', 'rejected', 'sent', 'replied']

/** JSON column that should hold an array; the pipeline writes it, so don't trust the shape. */
export function parseList<T>(s: unknown): T[] {
  const v = parseJson<unknown>(s, [])
  return Array.isArray(v) ? (v.filter(Boolean) as T[]) : []
}

type Drex = {
  source?: string
  skip_reason?: string
  requested?: boolean
  issue_author?: boolean
  gated?: boolean
  group?: string
  role?: { rank?: unknown; commits?: unknown }
  answers?: {
    product?: { probabilities?: Record<string, unknown> }
    worth_contacting?: { noul?: unknown }
    uses_not_provides?: { noul?: unknown }
  }
}

/** drex_raw is the API response as is, plus source/skip_reason. `noul` is P(true). */
export function parseDrex(s: unknown) {
  const raw = parseJson<Drex>(s, {})
  const worth = raw.answers?.worth_contacting?.noul
  const uses = raw.answers?.uses_not_provides?.noul
  return {
    // the lead comes from a repository the team picked, and that repository is itself a tool
    contributesToTool: raw.requested === true && typeof uses === 'number' && uses < 0.5,
    usesNotProvides: typeof uses === 'number' ? uses : undefined,
    // a tool with plug-in engines: the draft is an issue offering one more, not a letter to a client
    integration: raw.group === 'integration',
    source: raw.source,
    skipReason: raw.skip_reason,
    worth: typeof worth === 'number' ? worth : undefined,
    probabilities: Object.entries(raw.answers?.product?.probabilities ?? {})
      .filter((e): e is [string, number] => typeof e[1] === 'number')
      .sort((x, y) => y[1] - x[1]),
  }
}

const SOURCE_NAMES: Record<string, string> = { pr: 'PR', issue: 'Issue', dependency: 'Dependency', code: 'Code', contributor: 'Contributor', stargazer: 'Stargazer' }

/** Where the lead came from: "PR #123", "Code app.py". `source` is the SOURCE column of lib/db.ts. */
export function sourceLabel(source: unknown, role?: string) {
  const s = parseJson<{ kind?: string; ref?: string; url?: unknown; repo?: string | null }>(source, {})
  const name = SOURCE_NAMES[s.kind ?? '']
  if (!name || (s.kind === 'contributor' && role?.includes('contributor'))) return
  // a contributor's ref is the login and a stargazer's the starred repository: neither adds anything here
  const ref = s.kind === 'contributor' || s.kind === 'stargazer' ? '' : (s.ref?.split('/').pop() ?? '')
  const text = ref ? `${name} ${ref}` : name
  return { text: s.repo ? `${text} in ${s.repo}` : text, url: safeUrl(s.url) }
}

/** The person's place in the repository. Never "maintainer": GitHub does not tell us that. */
export function roleLabel(login: string, repo: string, drexRaw: unknown) {
  if (login.toLowerCase() === repo.split('/')[0].toLowerCase()) return 'owner'
  const role = parseJson<Drex>(drexRaw, {}).role
  if (typeof role?.rank !== 'number') return
  if (role.rank <= 3) return 'top contributor'
  return typeof role.commits === 'number' ? `contributor · ${role.commits} commit${role.commits === 1 ? '' : 's'}` : 'contributor'
}

/** Why a lead was skipped: the pipeline's own reason, otherwise the scoring rule it failed. */
export function whySkipped(drexRaw: unknown, product: string | null, fit: number | null) {
  const reason = parseDrex(drexRaw).skipReason
  if (reason) return reason
  if (product === 'none') return 'product: none'
  if (fit !== null && fit < threshold(drexRaw)) return `low fit (drex_fit ${fit.toFixed(2)} < ${threshold(drexRaw)})`
}

/** "owner/name" or a github.com URL. It ends up in API paths, so the check is strict (same as pipeline/rules.py). */
export function parseRepo(input: string) {
  const text = input.trim()
  const url = text.match(/^(?:https?:\/\/)?(?:www\.)?github\.com\/([^?#]*)/i)
  const name = (url ? url[1].split('/').slice(0, 2).join('/') : text).replace(/\/$/, '').replace(/\.git$/, '')
  return /^[A-Za-z0-9-]+\/[A-Za-z0-9._-]+$/.test(name) && !/\/\.\.?$/.test(name) ? name : null
}

/** What to say about a request that is still waiting. `busy`: the worker is on another request. */
export function queueNote(status: string, requestedAt: string, busy: boolean, now = new Date()) {
  if (status !== 'queued' || now.getTime() - Date.parse(requestedAt) < 3 * 60_000) return
  return busy ? 'waiting for the previous request' : 'worker offline: run scripts/local-cron.sh'
}

/** Is the worker on a request right now? One "running" for half an hour was left by a killed worker. */
export function isBusy(requests: { status: string; started_at: string | null }[], now = new Date()) {
  return requests.some((r) => r.status === 'running' && !!r.started_at && now.getTime() - Date.parse(r.started_at) < 30 * 60_000)
}

/** Where /r/<token> sends a click: an open-weights letter to the weights, every other letter to the referral link. */
export const OPEN_WEIGHTS_URL = 'https://huggingface.co/nace-ai/drex-v2.0'
export function clickDestination(product: string | null | undefined, referral: string) {
  return product === 'drex_open' ? OPEN_WEIGHTS_URL : referral
}
