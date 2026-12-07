// Pure helpers, safe to import from both server and client.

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

/** Pipeline decision (not skipped = fit) against the human label. 'new' has no decision yet. */
export function confusion(rows: { status: string; human_label: number | null }[]) {
  const c = { tp: 0, fp: 0, fn: 0, tn: 0, n: 0 }
  for (const r of rows) {
    if (r.human_label === null || r.status === 'new') continue
    const fit = r.status !== 'skipped'
    c[fit ? (r.human_label ? 'tp' : 'fp') : r.human_label ? 'fn' : 'tn']++
    c.n++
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

/** Pipeline cron is `0 *\/6 * * *` (UTC). */
export function nextRunAt(now = new Date()) {
  const six = 6 * 3600_000
  return new Date((Math.floor(now.getTime() / six) + 1) * six).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'
}

export const REJECT_REASONS = ['wrong_product', 'not_relevant', 'bad_tone', 'factual_error', 'other'] as const
export const PRODUCTS = ['*', 'drex', 'router', 'browser', 'docs', 'search', 'finance', 'drex_open', 'mcp']
export const CHANNELS = ['email', 'github']
export const STATUSES = ['new', 'skipped', 'drafted', 'approved', 'rejected', 'sent', 'replied']
