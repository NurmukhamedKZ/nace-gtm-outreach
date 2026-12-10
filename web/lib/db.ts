import { createClient, type InValue } from '@libsql/client'

export const db = createClient({
  url: process.env.DATABASE_URL || 'file:../local.db',
  authToken: process.env.DATABASE_AUTH_TOKEN,
  timeout: 5000, // local file only: wait while the pipeline holds the write lock
})

export async function all<T>(sql: string, args: InValue[] = []): Promise<T[]> {
  const { rows } = await db.execute({ sql, args })
  return rows.map((r) => ({ ...r }) as T) // plain objects: libsql rows can't be passed to client components
}

export type Mode = 'dry-run' | 'live'

export async function getMode(): Promise<Mode> {
  const [row] = await all<{ value: string }>("SELECT value FROM settings WHERE key='mode'")
  return row?.value === 'live' ? 'live' : 'dry-run'
}

/** Not an offer to a tool to add one more engine (alias l). Same rule as CLIENT in pipeline/metrics.py. */
export const CLIENT = "json_extract(l.drex_raw,'$.group') IS NOT 'integration'"

/** Inbox queue order: in Drafted the integration leads form their own block below the clients. */
export const INBOX_ORDER = `(l.status='drafted' AND NOT ${CLIENT}), l.score DESC, l.id`

// SQLite does not resolve the outer `l` in a subquery's ORDER BY, hence two lookups instead of one sorted by repo
const bestSignal = (where: string) => `(SELECT json_object('kind', s.kind, 'ref', s.ref, 'url', s.url, 'repo', nullif(s.repo, l.repo)) FROM signals s WHERE ${where}
  ORDER BY CASE s.strength WHEN 'S' THEN 0 WHEN 'M' THEN 1 ELSE 2 END, s.updated_at DESC LIMIT 1)`

/** The signal a lead came from (column `source`, alias l): in its own repository, the strongest, then the latest. */
export const SOURCE = `coalesce(${bestSignal('s.login = l.login AND s.repo = l.repo')}, ${bestSignal('s.login = l.login')}) source`

/** Which leads may be marked sent. A dry-run send never contacted anyone, so it can still be sent live. */
export const SENDABLE: Record<Mode, string> = {
  'dry-run': "status='approved'",
  live: "(status='approved' OR (status='sent' AND contacted_at IS NULL))",
}

/**
 * Moves a lead to a new status and logs the event atomically, only if `where` still holds.
 * `where` is SQL from our own code, never user input.
 */
export async function transition(
  id: number,
  where: string,
  to: string,
  event: string,
  { meta, reason, contacted }: { meta?: object; reason?: string; contacted?: boolean } = {},
) {
  const now = new Date().toISOString()
  const [inserted] = await db.batch(
    [
      {
        sql: `INSERT INTO events (lead_id,type,at,meta) SELECT id,?,?,? FROM leads WHERE id=? AND ${where}`,
        args: [event, now, meta ? JSON.stringify(meta) : null, id],
      },
      {
        sql: `UPDATE leads SET status=?, updated_at=?, reject_reason=COALESCE(?,reject_reason),
              contacted_at=COALESCE(?,contacted_at) WHERE id=? AND ${where}`,
        args: [to, now, reason ?? null, contacted ? now : null, id],
      },
    ],
    'write',
  )
  return inserted.rowsAffected > 0
}

export async function isSuppressed(login: string, email: string | null) {
  const mail = email?.toLowerCase() ?? ''
  const rows = await all(
    `SELECT 1 FROM suppression WHERE (kind='login' AND value=?) OR (kind='email' AND value=?) OR (kind='domain' AND value=?)`,
    [login.toLowerCase(), mail, mail.split('@')[1] ?? ''],
  )
  return rows.length > 0
}

export async function suppress(login: string, email: string | null) {
  const add = (value: string, kind: string) => ({
    sql: "INSERT OR IGNORE INTO suppression VALUES (?,?,'manual')",
    args: [value.toLowerCase(), kind],
  })
  await db.batch([add(login, 'login'), ...(email ? [add(email, 'email')] : [])], 'write')
}

/** "Mark sent". `shownMode` is what the button said: a mode changed elsewhere must not turn into a real send. */
export async function send(id: number, shownMode: Mode) {
  const mode = await getMode()
  if (mode !== shownMode) return false
  const [lead] = await all<{ login: string; email: string | null }>(
    'SELECT l.login, p.email FROM leads l LEFT JOIN people p USING (login) WHERE l.id=?',
    [id],
  )
  if (!lead || (await isSuppressed(lead.login, lead.email))) return false
  return transition(id, SENDABLE[mode], 'sent', 'sent', mode === 'live' ? { contacted: true } : { meta: { dry_run: true } })
}

/** Returns false when the lead is no longer open for edits. */
export async function updateDraft(draftId: number, subject: string, body: string) {
  // textareas may send CRLF; claim quotes are matched against LF text
  const text = body.replace(/\r\n/g, '\n')
  if (!text.trim()) throw new Error('Empty body')
  const now = new Date().toISOString()
  const open = "id=? AND lead_id IN (SELECT id FROM leads WHERE status IN ('drafted','approved'))"
  const [inserted] = await db.batch(
    [
      { sql: `INSERT INTO events (lead_id,type,at) SELECT lead_id,'edited',? FROM drafts WHERE ${open}`, args: [now, draftId] },
      { sql: `UPDATE leads SET updated_at=? WHERE id=(SELECT lead_id FROM drafts WHERE ${open})`, args: [now, draftId] },
      { sql: `UPDATE drafts SET subject=CASE WHEN channel='email' THEN ? END, body=?, edited=1 WHERE ${open}`, args: [subject.trim(), text, draftId] },
    ],
    'write',
  )
  return inserted.rowsAffected > 0
}

// ponytail: mail scanners that GET the link count as clicks; filter by user-agent if the numbers look off
/** Records a click and returns the lead's product (null for an unknown token): it picks where the click goes. */
export async function logClick(token: string, userAgent: string) {
  await db.execute({
    sql: "INSERT INTO events (lead_id,type,at,meta) SELECT id,'click',?,? FROM leads WHERE token=?",
    args: [new Date().toISOString(), JSON.stringify({ ua: userAgent.slice(0, 200) }), token],
  })
  const [lead] = await all<{ product: string | null }>('SELECT product FROM leads WHERE token=?', [token])
  return lead?.product ?? null
}

/** The latest finished pipeline run and how many runs there were in total. */
export async function lastRun() {
  const [row] = await all<{ runs: number; finished_at: string | null; drafted: number | null }>(
    `SELECT (SELECT count(*) FROM pipeline_runs) runs, finished_at, json_extract(stats,'$.drafted') drafted
     FROM (SELECT 1) LEFT JOIN (SELECT * FROM pipeline_runs WHERE finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT 1)`,
  )
  return row
}

/** Queues a repository for the local worker, unless it is already waiting or being analyzed. */
export async function queueRepo(repo: string) {
  await db.execute({
    sql: `INSERT INTO repo_requests (repo, requested_at) SELECT ?, ? WHERE NOT EXISTS
          (SELECT 1 FROM repo_requests WHERE lower(repo)=lower(?) AND status IN ('queued','running'))`,
    args: [repo, new Date().toISOString(), repo],
  })
}

/** "Leads from this repo" (alias l, the repo three times): a contributor's best code may live in another repo. */
export const FROM_REPO = `(lower(l.repo)=lower(?)
  OR l.login IN (SELECT login FROM signals WHERE lower(repo)=lower(?) AND login IS NOT NULL)
  OR l.login IN (SELECT j.value FROM repo_requests q, json_each(q.stats,'$.logins') j WHERE lower(q.repo)=lower(?)))`
