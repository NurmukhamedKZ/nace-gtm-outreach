import { test } from 'node:test'
import assert from 'node:assert/strict'
import { authorized, isPublic } from './auth.ts'
import { confusion, gmailUrl, nextRunAt, parseClaims, parseFacts, pct, safeUrl, segments } from './logic.ts'

test('segments: highlights claims, handles overlap and missing quotes', () => {
  const claims = [
    { quote: 'one two', source: 'fact:a' },
    { quote: 'two three', source: 'evidence:e1' },
    { quote: 'gone', source: 'fact:b' },
    { quote: '', source: 'fact:c' },
  ]
  const { segs, missing } = segments('x one two three y', claims)
  assert.equal(segs.map((s) => s.text).join(''), 'x one two three y')
  assert.deepEqual(segs.map((s) => [s.text, s.claims]), [
    ['x ', []], ['one ', [0]], ['two', [0, 1]], [' three', [1]], [' y', []],
  ])
  assert.deepEqual(missing, [2, 3])
  assert.deepEqual(segments('', []).segs, [])
})

test('parseClaims: bad JSON and bad shapes do not throw', () => {
  assert.deepEqual(parseClaims(null), [])
  assert.deepEqual(parseClaims('{"a":1}'), [])
  assert.deepEqual(parseClaims('nope'), [])
  assert.deepEqual(parseClaims('[null,{"quote":1},{"quote":"q","source":"fact:x"}]'), [{ quote: 'q', source: 'fact:x' }])
})

test('confusion: precision and agreement from labels, status new ignored', () => {
  const c = confusion([
    { status: 'drafted', human_label: 1 },
    { status: 'sent', human_label: 1 },
    { status: 'rejected', human_label: 0 },
    { status: 'skipped', human_label: 1 },
    { status: 'skipped', human_label: 0 },
    { status: 'new', human_label: 1 },
    { status: 'drafted', human_label: null },
  ])
  assert.deepEqual(c, { tp: 2, fp: 1, fn: 1, tn: 1, n: 5 })
  assert.equal(pct(c.tp, c.tp + c.fp), '67%')
  assert.equal(pct(0, 0), '—')
})

test('parseFacts reads quoted values and skips comments', () => {
  const f = parseFacts('# c\nlatency: "~171 ms"\naa_rank: "#3 of 18"   # NOT #1\n')
  assert.deepEqual(f, { latency: '~171 ms', aa_rank: '#3 of 18' })
})

test('gmailUrl encodes everything', () => {
  const u = new URL(gmailUrl('a+b@x.com', 'Q & A', 'l1\nl2 #3'))
  assert.equal(u.searchParams.get('to'), 'a+b@x.com')
  assert.equal(u.searchParams.get('su'), 'Q & A')
  assert.equal(u.searchParams.get('body'), 'l1\nl2 #3')
  assert.equal(u.searchParams.get('view'), 'cm')
})

test('safeUrl allows only http(s)', () => {
  assert.equal(safeUrl('https://a.b/c'), 'https://a.b/c')
  assert.equal(safeUrl('javascript:alert(1)'), undefined)
  assert.equal(safeUrl(null), undefined)
})

test('nextRunAt: cron 0 */6 UTC', () => {
  assert.equal(nextRunAt(new Date('2026-12-07T05:59:00Z')), '2026-12-07 06:00 UTC')
  assert.equal(nextRunAt(new Date('2026-12-07T18:00:00Z')), '2026-12-08 00:00 UTC')
})

test('basic auth', () => {
  const h = (s: string) => 'Basic ' + Buffer.from(s).toString('base64')
  assert.equal(authorized(h('any:p:w'), 'p:w', false), true)
  assert.equal(authorized(h('any:nope'), 'p:w', false), false)
  assert.equal(authorized(null, 'p:w', false), false)
  assert.equal(authorized('Basic !!!', 'p:w', false), false)
  assert.equal(authorized(null, undefined, false), true) // local dev without password
  assert.equal(authorized(null, undefined, true), false) // deployed without password: closed
})

test('only GET/HEAD /r/<token> is public', () => {
  assert.equal(isPublic('GET', '/r/tk_demo_a1'), true)
  assert.equal(isPublic('HEAD', '/r/x'), true)
  assert.equal(isPublic('POST', '/r/x'), false)
  assert.equal(isPublic('GET', '/r/x/y'), false)
  assert.equal(isPublic('GET', '/leads'), false)
})
