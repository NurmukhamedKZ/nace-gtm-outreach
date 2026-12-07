import { createClient, type InValue } from '@libsql/client'

export const db = createClient({
  url: process.env.DATABASE_URL || 'file:../local.db',
  authToken: process.env.DATABASE_AUTH_TOKEN,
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
