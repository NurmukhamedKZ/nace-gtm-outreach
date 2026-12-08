import { test, before } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdtempSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

process.env.DATABASE_URL = 'file:' + join(mkdtempSync(join(tmpdir(), 't2-')), 'test.db')
const { db, all, transition, isSuppressed, suppress, SENDABLE, send, updateDraft, logClick, lastRun, queueRepo, FROM_REPO, CLIENT, INBOX_ORDER, SOURCE } = await import('./db.ts')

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

// fresh approved lead for each of the action-level tests
const addLead = async (id: number, login: string, status = 'approved') =>
  db.batch([
    { sql: 'INSERT INTO people (login,email) VALUES (?,?)', args: [login, `${login}@x.dev`] },
    { sql: "INSERT INTO leads (id,token,login,repo,status) VALUES (?,?,?,'o/r',?)", args: [id, `tk${id}`, login, status] },
    { sql: "INSERT INTO drafts (id,lead_id,channel,subject,body) VALUES (?,?,'email','s','b')", args: [id, id] },
  ])
const setLive = (live: boolean) => db.execute({ sql: "UPDATE settings SET value=? WHERE key='mode'", args: [live ? 'live' : 'dry-run'] })

test('send: mode decides what is recorded; stale mode and suppression block it', async () => {
  await addLead(10, 'ten')
  assert.equal(await send(10, 'live'), false) // page showed live, setting says dry-run
  assert.equal(await send(10, 'dry-run'), true)
  assert.equal((await lead(10)).contacted_at, null)
  assert.equal((await events(10, 'sent'))[0].meta, '{"dry_run":true}')
  await setLive(true)
  await addLead(11, 'eleven')
  await suppress('eleven', null)
  assert.equal(await send(11, 'live'), false)
  assert.equal((await lead(11)).status, 'approved')
  assert.equal(await send(10, 'live'), true)
  assert.ok((await lead(10)).contacted_at)
  await setLive(false)
})

test('updateDraft: marks edited, logs the event, refuses closed leads', async () => {
  await addLead(12, 'twelve', 'drafted')
  assert.equal(await updateDraft(12, ' new subject ', 'l1\r\nl2'), true)
  assert.deepEqual((await all('SELECT subject,body,edited FROM drafts WHERE id=12'))[0], { subject: 'new subject', body: 'l1\nl2', edited: 1 })
  assert.equal((await events(12, 'edited')).length, 1)
  await assert.rejects(updateDraft(12, 's', '  '))
  await addLead(13, 'thirteen', 'rejected')
  assert.equal(await updateDraft(13, 's', 'changed'), false)
  assert.equal((await all<{ body: string }>('SELECT body FROM drafts WHERE id=13'))[0].body, 'b')
  assert.equal((await all<{ updated_at: string | null }>('SELECT updated_at FROM leads WHERE id=13'))[0].updated_at, null)
})

test('logClick: records known tokens only, truncates the user agent', async () => {
  await addLead(14, 'fourteen')
  await logClick('tk14', 'u'.repeat(500))
  await logClick('unknown', 'x')
  assert.equal((await events(14, 'click'))[0].meta?.length, JSON.stringify({ ua: 'u'.repeat(200) }).length)
  assert.equal((await all<{ n: number }>("SELECT count(*) n FROM events WHERE type='click'"))[0].n, 1)
})

test('lastRun: latest finished run, running ones ignored, empty history gives a row of nulls', async () => {
  await db.execute('DELETE FROM pipeline_runs')
  assert.deepEqual(await lastRun(), { runs: 0, finished_at: null, drafted: null })
  await db.executeMultiple(`INSERT INTO pipeline_runs (started_at, finished_at, stats) VALUES
    ('2026-12-07T00:00:00Z', '2026-12-07T00:10:00Z', '{"drafted": 7}'),
    ('2026-12-07T03:00:00Z', '2026-12-07T03:10:00Z', '{"drafted": 4}'),
    ('2026-12-07T06:00:00Z', NULL, '{"drafted": 0}');`)
  assert.deepEqual(await lastRun(), { runs: 3, finished_at: '2026-12-07T03:10:00Z', drafted: 4 })
})

test('queueRepo: one open request per repository', async () => {
  await queueRepo('acme/app')
  await queueRepo('Acme/App')
  await db.execute("UPDATE repo_requests SET status='running'")
  await queueRepo('acme/app')
  assert.equal((await all('SELECT * FROM repo_requests')).length, 1)
  await db.execute("UPDATE repo_requests SET status='done'")
  await queueRepo('acme/app')
  assert.deepEqual((await all<{ status: string }>('SELECT status FROM repo_requests ORDER BY id')).map((r) => r.status), ['done', 'queued'])
})

test('FROM_REPO: leads by their repo, a signal there, or the analysis of it', async () => {
  await addLead(20, 'direct')
  await addLead(21, 'signalled')
  await addLead(22, 'collected')
  await addLead(23, 'unrelated')
  await db.executeMultiple(`UPDATE leads SET repo='me/Target' WHERE id=20;
    INSERT INTO signals (repo,login,product,strength,kind,ref) VALUES ('me/target','signalled','router','S','pr','#1');
    INSERT INTO repo_requests (repo,status,requested_at,stats) VALUES ('me/target','done','x','{"logins":["collected"]}'),
      ('me/target','failed','x','{}'), ('me/target','queued','x',NULL);`)
  const rows = await all<{ login: string }>(`SELECT l.login FROM leads l WHERE ${FROM_REPO} ORDER BY l.id`, Array(3).fill('Me/Target'))
  assert.deepEqual(rows.map((r) => r.login), ['direct', 'signalled', 'collected'])
})

test('integration leads sink to the bottom of Drafted only, and are not client leads', async () => {
  const add = (id: number, status: string, score: number, raw: string | null) =>
    db.execute({ sql: "INSERT INTO leads (id,token,login,repo,status,score,drex_raw) VALUES (?,?,?,'g/h',?,?,?)", args: [id, `g${id}`, `g${id}`, status, score, raw] })
  await add(901, 'drafted', 9, '{"group":"integration"}')
  await add(902, 'drafted', 1, null)
  await add(903, 'drafted', 2, '{"source":"drex"}')
  await add(904, 'approved', 9, '{"group":"integration"}')
  await add(905, 'approved', 1, '{}')
  const queue = async (status: string) => (await all<{ id: number }>(`SELECT l.id FROM leads l WHERE l.repo='g/h' AND l.status=? ORDER BY ${INBOX_ORDER}`, [status])).map((r) => r.id)
  assert.deepEqual(await queue('drafted'), [903, 902, 901])
  assert.deepEqual(await queue('approved'), [904, 905])
  const client = await all<{ id: number }>(`SELECT l.id FROM leads l WHERE l.repo='g/h' AND ${CLIENT} ORDER BY l.id`)
  assert.deepEqual(client.map((r) => r.id), [902, 903, 905])
})

test('SOURCE: the signal in the lead own repository, strongest, then latest', async () => {
  await db.execute("INSERT INTO leads (id,token,login,repo) VALUES (910,'s910','src-user','o/mine')")
  const add = (repo: string, strength: string, ref: string, at: string) =>
    db.execute({ sql: "INSERT INTO signals (repo,login,product,strength,kind,ref,url,updated_at) VALUES (?,'src-user','drex',?,'pr',?,'u',?)", args: [repo, strength, ref, at] })
  await add('o/other', 'S', '#1', '2026-12-08')
  await add('o/mine', 'W', '#2', '2026-12-08')
  await add('o/mine', 'M', '#3', '2026-12-01')
  await add('o/mine', 'M', '#4', '2026-12-05')
  const source = async () => JSON.parse((await all<{ source: string }>(`SELECT ${SOURCE} FROM leads l WHERE l.id=910`))[0].source)
  assert.deepEqual(await source(), { kind: 'pr', ref: '#4', url: 'u', repo: null })
  await add('o/mine', 'S', '#5', '2026-11-01')
  assert.equal((await source()).ref, '#5') // strength before date
  await db.execute("DELETE FROM signals WHERE login='src-user' AND repo='o/mine'")
  assert.deepEqual(await source(), { kind: 'pr', ref: '#1', url: 'u', repo: 'o/other' }) // elsewhere, and says where
})
