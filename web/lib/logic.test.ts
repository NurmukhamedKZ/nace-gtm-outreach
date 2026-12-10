import { test } from 'node:test'
import assert from 'node:assert/strict'
import { authorized, isPublic } from './auth.ts'
import { AB_SINCE, FIT_THRESHOLD, clickDestination, UNGATED_THRESHOLD, threshold, ago, confusion, gmailUrl, isBusy, parseClaims, parseDrex, parseFacts, parseList, parseRepo, pct, queueNote, roleLabel, safeUrl, segments, sourceLabel, whySkipped } from './logic.ts'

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

test('confusion: Drex decision (not none, fit >= threshold) against labels, whatever the status', () => {
  const row = (human_label: number | null, product: string | null, drex_fit: number | null, status = 'drafted') => ({ human_label, product, drex_fit, status })
  const c = confusion([
    row(1, 'router', 0.78),
    row(1, 'docs', UNGATED_THRESHOLD, 'sent'), // threshold is inclusive
    row(0, 'drex', 0.5, 'rejected'),
    row(1, 'router', 0.9, 'skipped'), // Drex fit, skipped only for reachability
    row(1, 'drex', UNGATED_THRESHOLD - 0.01, 'skipped'),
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

test('ago: minutes, then hours', () => {
  const now = new Date('2026-12-07T12:00:00Z')
  assert.equal(ago('2026-12-07T11:59:40Z', now), 'just now')
  assert.equal(ago('2026-12-07T11:15:00Z', now), '45 min ago')
  assert.equal(ago('2026-12-07T09:55:00Z', now), '2 h 5 min ago')
  assert.equal(ago('2026-12-07T12:00:30Z', now), 'just now') // the pipeline's clock is a bit ahead
})

test('whySkipped: the pipeline reason first, else what the score says', () => {
  assert.equal(whySkipped('{"skip_reason":"no_email"}', 'router', 0.9), 'no_email')
  assert.equal(whySkipped('{"answers":{}}', 'none', 0.9), 'product: none')
  assert.equal(whySkipped('{}', 'router', 0.2712), `low fit (drex_fit 0.27 < ${UNGATED_THRESHOLD})`)
  const gated = '{"answers":{"uses_not_provides":{"noul":0.5}}}'
  assert.equal(whySkipped(gated, 'router', 0.0112), `low fit (drex_fit 0.01 < ${FIT_THRESHOLD})`)
  assert.equal(whySkipped(gated, 'router', 0.2712), undefined)
  assert.equal(whySkipped(null, null, null), undefined)
  assert.equal(whySkipped('not json', 'router', 0.5), undefined)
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

test('parseDrex: API response shape and junk', () => {
  const raw = '{"source":"haiku-fallback","skip_reason":"no email","answers":{"product":{"probabilities":{"none":0.1,"router":0.9,"x":"?"}},"worth_contacting":{"noul":0.8}}}'
  assert.deepEqual(parseDrex(raw), { contributesToTool: false, integration: false, usesNotProvides: undefined, source: 'haiku-fallback', skipReason: 'no email', worth: 0.8, probabilities: [['router', 0.9], ['none', 0.1]] })
  assert.equal(parseDrex('{"group":"integration"}').integration, true)
  assert.deepEqual(parseDrex('"x"'), { contributesToTool: false, integration: false, usesNotProvides: undefined, source: undefined, skipReason: undefined, worth: undefined, probabilities: [] })
})

test('AB_SINCE is a timestamp comparable with drafts.created_at as text', () => {
  assert.match(AB_SINCE, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/)
})

test('parseRepo: owner/name or a github.com URL, nothing else', () => {
  assert.equal(parseRepo(' acme/app.js '), 'acme/app.js')
  assert.equal(parseRepo('https://github.com/Acme/app'), 'Acme/app')
  assert.equal(parseRepo('github.com/acme/app.git'), 'acme/app')
  assert.equal(parseRepo('https://www.github.com/acme/app/tree/main?tab=readme#x'), 'acme/app')
  assert.equal(parseRepo('acme/app/'), 'acme/app')
  for (const bad of ['', 'acme', 'acme/app/x', 'acme/..', 'acme/.', 'ac_me/app', 'a b/c', 'acme/app?x=1',
    'https://gitlab.com/acme/app', 'https://github.com/acme', 'https://github.com.evil.io/acme/app', 'javascript:alert(1)'])
    assert.equal(parseRepo(bad), null, bad)
})

test('queueNote: only a long wait with nothing running means the worker is off', () => {
  const now = new Date('2026-12-08T12:00:00Z')
  assert.equal(queueNote('queued', '2026-12-08T11:58:00Z', false, now), undefined)
  assert.match(queueNote('queued', '2026-12-08T11:56:00Z', false, now)!, /worker offline: run scripts\/local-cron\.sh/)
  assert.match(queueNote('queued', '2026-12-08T11:00:00Z', true, now)!, /previous/)
  assert.equal(queueNote('done', '2026-12-08T11:00:00Z', false, now), undefined)
})

test('isBusy: a request left running by a killed worker does not count', () => {
  const now = new Date('2026-12-08T12:00:00Z')
  assert.equal(isBusy([{ status: 'running', started_at: '2026-12-08T11:50:00Z' }], now), true)
  assert.equal(isBusy([{ status: 'running', started_at: '2026-12-08T11:20:00Z' }], now), false)
  assert.equal(isBusy([{ status: 'queued', started_at: null }], now), false)
})

test('contributesToTool: only for a requested repository that provides rather than uses', () => {
  const raw = (extra: string, uses: number) => `{${extra}"answers":{"uses_not_provides":{"noul":${uses}}}}`
  assert.equal(parseDrex(raw('"requested":true,', 0.1)).contributesToTool, true)
  assert.equal(parseDrex(raw('"requested":true,', 0.9)).contributesToTool, false)
  assert.equal(parseDrex(raw('', 0.1)).contributesToTool, false)
})

test('threshold: the higher bar is only for two-factor scores', () => {
  const gated = '{"answers":{"uses_not_provides":{"noul":0.5}}}'
  const marked = (extra: string) => gated.replace('{', `{${extra}`)
  // same rule as pipeline/rules.py
  for (const raw of [gated, marked('"requested":true,"gated":true,'), marked('"issue_author":true,"gated":true,')])
    assert.equal(threshold(raw), FIT_THRESHOLD)
  // stored before the gate existed, or before it counted for the marked ones
  for (const raw of [null, '{}', marked('"requested":true,'), marked('"issue_author":true,')])
    assert.equal(threshold(raw), UNGATED_THRESHOLD)
})

test('sourceLabel: where the lead came from', () => {
  const label = (kind: string, ref: string) => sourceLabel(JSON.stringify({ kind, ref, url: 'https://github.com/o/r/x' }))
  assert.deepEqual(label('pr', '#123'), { text: 'PR #123', url: 'https://github.com/o/r/x' })
  assert.equal(label('issue', '#45')?.text, 'Issue #45')
  assert.equal(label('dependency', 'a/b/requirements.txt')?.text, 'Dependency requirements.txt')
  assert.equal(label('code', 'src/app.py')?.text, 'Code app.py')
  assert.equal(label('contributor', 'bob')?.text, 'Contributor')
  assert.equal(label('stargazer', 'o/r')?.text, 'Stargazer')
  assert.equal(sourceLabel('{"kind":"pr","ref":"#1","url":"javascript:alert(1)"}')?.url, undefined)
  for (const junk of [null, '', '{}', 'x']) assert.equal(sourceLabel(junk), undefined)
  assert.equal(sourceLabel('{"kind":"pr","ref":"#7","repo":"other/x"}')?.text, 'PR #7 in other/x')
  // the role already says "contributor": not twice
  assert.equal(sourceLabel('{"kind":"contributor","ref":"bob"}', 'top contributor'), undefined)
  assert.equal(sourceLabel('{"kind":"pr","ref":"#7"}', 'top contributor')?.text, 'PR #7')
})

test('roleLabel: owner from the names, the rest from drex_raw.role, never "maintainer"', () => {
  const raw = (rank: number, commits: number | null) => JSON.stringify({ role: { rank, commits } })
  assert.equal(roleLabel('Acme', 'acme/app', null), 'owner')
  assert.equal(roleLabel('bob', 'acme/app', raw(3, 40)), 'top contributor')
  assert.equal(roleLabel('bob', 'acme/app', raw(4, 12)), 'contributor · 12 commits')
  assert.equal(roleLabel('bob', 'acme/app', raw(9, 1)), 'contributor · 1 commit')
  assert.equal(roleLabel('bob', 'acme/app', raw(9, null)), 'contributor')
  for (const junk of [null, '{}', 'x', '{"role":{}}']) assert.equal(roleLabel('bob', 'acme/app', junk), undefined)
})

test('clickDestination: open weights letters go to Hugging Face, the rest to the referral link', () => {
  assert.equal(clickDestination('drex_open', 'https://ref'), 'https://huggingface.co/nace-ai/drex-v2.0')
  assert.equal(clickDestination('drex', 'https://ref'), 'https://ref')
  assert.equal(clickDestination(null, 'https://ref'), 'https://ref')
})
