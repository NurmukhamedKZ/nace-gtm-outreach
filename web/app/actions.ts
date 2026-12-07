'use server'

import { refresh } from 'next/cache'
import { headers } from 'next/headers'
import { redirect } from 'next/navigation'
import { authorized } from '@/lib/auth'
import { all, db, getMode, isSuppressed, SENDABLE, suppress, transition, type Mode } from '@/lib/db'
import { CHANNELS, PRODUCTS, REJECT_REASONS } from '@/lib/logic'

// Server actions are plain POST endpoints: check auth here too, not only in proxy.ts.
async function guard() {
  if (!authorized((await headers()).get('authorization'))) throw new Error('Unauthorized')
}

const now = () => new Date().toISOString()

/** After a queue action: go to the next lead of the same tab. */
function advance(tab: string, next: number | null) {
  const q = new URLSearchParams({ q: tab, ...(next ? { lead: String(Number(next)) } : {}) })
  redirect(`/?${q}`)
}

export async function approve(id: number, tab: string, next: number | null) {
  await guard()
  await transition(Number(id), "status='drafted'", 'approved', 'approved')
  advance(tab, next)
}

export async function reject(id: number, reason: string, tab: string, next: number | null) {
  await guard()
  if (!(REJECT_REASONS as readonly string[]).includes(reason)) throw new Error('Bad reason')
  await transition(Number(id), "status IN ('drafted','approved')", 'rejected', 'rejected', { reason })
  advance(tab, next)
}

export async function markSent(id: number, shownMode: Mode, tab: string, next: number | null) {
  await guard()
  const mode = await getMode()
  if (mode !== shownMode) return refresh() // mode changed in another tab: show the right buttons first
  const [lead] = await all<{ login: string; email: string | null }>(
    'SELECT l.login, p.email FROM leads l LEFT JOIN people p USING (login) WHERE l.id=?',
    [Number(id)],
  )
  if (!lead || (await isSuppressed(lead.login, lead.email))) return refresh()
  await transition(Number(id), SENDABLE[mode], 'sent', 'sent', mode === 'live' ? { contacted: true } : { meta: { dry_run: true } })
  advance(tab, next)
}

export async function saveDraft(draftId: number, subject: string, body: string) {
  await guard()
  // textareas may send CRLF; claim quotes are matched against LF text
  const [s, b] = [String(subject).trim(), String(body).replace(/\r\n/g, '\n')]
  if (!b.trim()) throw new Error('Empty body')
  const open = "id=? AND lead_id IN (SELECT id FROM leads WHERE status IN ('drafted','approved'))"
  const lead = '(SELECT lead_id FROM drafts WHERE id=?)'
  await db.batch(
    [
      {
        sql: `INSERT INTO events (lead_id,type,at) SELECT lead_id,'edited',? FROM drafts WHERE ${open}`,
        args: [now(), Number(draftId)],
      },
      { sql: `UPDATE leads SET updated_at=? WHERE id=${lead}`, args: [now(), Number(draftId)] },
      {
        sql: `UPDATE drafts SET subject=CASE WHEN channel='email' THEN ? END, body=?, edited=1 WHERE ${open}`,
        args: [s, b, Number(draftId)],
      },
    ],
    'write',
  )
  refresh()
}

/** Pressing the same label again clears it. */
export async function setLabel(id: number, label: 0 | 1) {
  await guard()
  const v = label ? 1 : 0
  await db.execute({
    sql: 'UPDATE leads SET human_label = CASE WHEN human_label=? THEN NULL ELSE ? END, updated_at=? WHERE id=?',
    args: [v, v, now(), Number(id)],
  })
  refresh()
}

export async function setMode(form: FormData) {
  await guard()
  const mode = form.get('mode') === 'live' ? 'live' : 'dry-run'
  await db.execute({ sql: "INSERT INTO settings VALUES ('mode',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", args: [mode] })
  refresh()
}

export async function markReplied(form: FormData) {
  await guard()
  await transition(Number(form.get('id')), "status='sent'", 'replied', 'reply')
  refresh()
}

export async function suppressLead(form: FormData) {
  await guard()
  const [lead] = await all<{ login: string; email: string | null }>(
    'SELECT l.login, p.email FROM leads l LEFT JOIN people p USING (login) WHERE l.id=?',
    [Number(form.get('id'))],
  )
  if (lead) await suppress(lead.login, lead.email)
  refresh()
}

export async function saveTemplate(form: FormData) {
  await guard()
  const text = (k: string) => String(form.get(k) ?? '').replace(/\r\n/g, '\n').trim()
  const [product, channel, name, prompt] = [text('product'), text('channel'), text('name'), text('prompt')]
  if (!PRODUCTS.includes(product) || !CHANNELS.includes(channel) || !name || !prompt) throw new Error('Bad template')
  let id = Number(form.get('id'))
  if (id) {
    await db.execute({
      sql: 'UPDATE templates SET product=?, channel=?, name=?, prompt=?, updated_at=? WHERE id=?',
      args: [product, channel, name, prompt, now(), id],
    })
  } else {
    const r = await db.execute({
      sql: 'INSERT INTO templates (product,channel,name,prompt,updated_at) VALUES (?,?,?,?,?)',
      args: [product, channel, name, prompt, now()],
    })
    id = Number(r.lastInsertRowid)
  }
  redirect(`/templates?id=${id}`)
}

export async function toggleTemplate(form: FormData) {
  await guard()
  await db.execute({ sql: 'UPDATE templates SET active=1-active, updated_at=? WHERE id=?', args: [now(), Number(form.get('id'))] })
  refresh()
}
