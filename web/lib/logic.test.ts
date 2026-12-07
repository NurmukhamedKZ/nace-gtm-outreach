import { test } from 'node:test'
import assert from 'node:assert/strict'
import { authorized, isPublic } from './auth.ts'
import { confusion, gmailUrl, nextRunAt, parseClaims, parseDrex, parseFacts, parseList, pct, safeUrl, segments } from './logic.ts'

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

test('confusion: Drex decision (not none, fit >= 0.35) against labels, whatever the status', () => {
  const row = (human_label: number | null, product: string | null, drex_fit: number | null, status = 'drafted') => ({ human_label, product, drex_fit, status })
  const c = confusion([
    row(1, 'router', 0.78),
    row(1, 'docs', 0.35, 'sent'), // threshold is inclusive
    row(0, 'drex', 0.5, 'rejected'),
    row(1, 'router', 0.9, 'skipped'), // Drex fit, skipped only for reachability
    row(1, 'drex', 0.34, 'skipped'),
    row(0, 'none', 0.9, 'skipped'),
    row(1, null, null, 'new'), // not scored yet
    row(null, 'router', 0.9),
  ])
  assert.deepEqual(c, { tp: 3, fp: 1, fn: 1, tn: 1, n: 6, unreachable: 1 })
  assert.equal(pct(c.tp, c.tp + c.fp), '75%')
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

test('parseList: valid JSON of the wrong shape does not crash the page', () => {
  assert.deepEqual(parseList('{"id":"e1"}'), [])
  assert.deepEqual(parseList('"drex"'), [])
  assert.deepEqual(parseList(null), [])
  assert.deepEqual(parseList('[null,"drex"]'), ['drex'])
})

test('parseDrex: real API shape, seed shape and junk', () => {
  const real = '{"source":"haiku-fallback","answers":{"product":{"choice":"router","probabilities":{"none":0.1,"router":0.9}},"worth_contacting":{"noul":0.8}}}'
  assert.deepEqual(parseDrex(real), { source: 'haiku-fallback', skipReason: undefined, worth: 0.8, probabilities: [['router', 0.9], ['none', 0.1]] })
  const seed = '{"skip_reason":"no email","product":{"probabilities":{"docs":0.7,"x":"?"}},"worth_contacting":{"p_true":0.5}}'
  assert.deepEqual(parseDrex(seed), { source: undefined, skipReason: 'no email', worth: 0.5, probabilities: [['docs', 0.7]] })
  assert.deepEqual(parseDrex('"x"'), { source: undefined, skipReason: undefined, worth: undefined, probabilities: [] })
})
