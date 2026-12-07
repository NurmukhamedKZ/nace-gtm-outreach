import { test, before } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

process.env.DATABASE_URL = 'file:' + join(mkdtempSync(join(tmpdir(), 't2-')), 'test.db')
const { db, all, transition, isSuppressed, suppress, SENDABLE } = await import('./db.ts')

before(async () => {
  for (const f of ['schema.sql', 'seed.sql']) await db.executeMultiple(readFileSync(new URL('../../db/' + f, import.meta.url), 'utf8'))
})

const lead = async (id: number) => (await all<{ status: string; contacted_at: string | null; reject_reason: string | null }>('SELECT * FROM leads WHERE id=?', [id]))[0]
const events = async (id: number, type: string) => all<{ meta: string | null }>('SELECT meta FROM events WHERE lead_id=? AND type=?', [id, type])

test('transition writes status and event once; wrong state writes nothing', async () => {
  assert.equal(await transition(1, "status='drafted'", 'approved', 'approved'), true)
  assert.equal(await transition(1, "status='drafted'", 'approved', 'approved'), false)
  assert.equal((await lead(1)).status, 'approved')
  assert.equal((await events(1, 'approved')).length, 1)
})

test('reject stores reason; invalid reason rolls back the event too', async () => {
  await assert.rejects(transition(2, "status='drafted'", 'rejected', 'rejected', { reason: 'nonsense' }))
  assert.equal((await lead(2)).status, 'drafted')
  assert.equal((await events(2, 'rejected')).length, 0)
  await transition(2, "status='drafted'", 'rejected', 'rejected', { reason: 'bad_tone' })
  assert.equal((await lead(2)).reject_reason, 'bad_tone')
})

test('dry-run send keeps contacted_at empty, and the lead can still be sent live once', async () => {
  assert.equal(await transition(3, SENDABLE['dry-run'], 'sent', 'sent', { meta: { dry_run: true } }), true)
  assert.equal((await lead(3)).contacted_at, null)
  assert.equal((await events(3, 'sent'))[0].meta, '{"dry_run":true}')
  assert.equal(await transition(3, SENDABLE['dry-run'], 'sent', 'sent'), false)
  assert.equal(await transition(3, SENDABLE.live, 'sent', 'sent', { contacted: true }), true)
  assert.ok((await lead(3)).contacted_at)
  assert.equal(await transition(3, SENDABLE.live, 'sent', 'sent', { contacted: true }), false)
})

test('suppression matches login, email and domain case-insensitively', async () => {
  assert.equal(await isSuppressed('Demo-User-1', 'Demo1@Example.com'), false)
  await suppress('Demo-User-1', 'Demo1@Example.com')
  await suppress('Demo-User-1', 'Demo1@Example.com') // idempotent
  assert.equal(await isSuppressed('demo-user-1', null), true)
  assert.equal(await isSuppressed('other', 'DEMO1@example.com'), true)
  await db.execute("INSERT INTO suppression VALUES ('corp.io','domain',NULL)")
  assert.equal(await isSuppressed('other', 'x@Corp.io'), true)
})
