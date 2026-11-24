/* Real sidebar + store, isolated API fixtures. Run: node tests/session-pagination.cjs */
const assert = require('node:assert/strict')
const path = require('node:path')
const { spawn } = require('node:child_process')
const { chromium } = require('playwright')

const root = path.resolve(__dirname, '..')
const origin = 'http://127.0.0.1:55181'
const server = spawn(process.execPath, [path.join(root, 'node_modules/vite/bin/vite.js'),
  '--host', '127.0.0.1', '--port', '55181', '--strictPort'], { cwd: root, stdio: 'pipe' })
let output = ''
server.stdout.on('data', data => { output += data })
server.stderr.on('data', data => { output += data })
const rows = Array.from({ length: 235 }, (_, index) => ({
  id: `session-${index}`, title: `研究 ${index}`, created_at: null, updated_at: null,
  turn_count: 2, last_completed_turn_seq: 2,
}))
const requests = []
let failNext = false
let holdNext = false
let releasePage
let pageHeld
function holdPage() {
  holdNext = true
  return new Promise(resolve => { pageHeld = resolve })
}

async function main() {
  let browser
  try {
    for (let attempt = 0; ; attempt++) {
      if (server.exitCode !== null) throw new Error(output)
      try { if ((await fetch(origin)).ok) break } catch {}
      if (attempt === 120) throw new Error(output)
      await new Promise(resolve => setTimeout(resolve, 250))
    }
    browser = await chromium.launch({ headless: true })
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 } })
    const errors = []
    page.on('pageerror', err => errors.push(err.message))
    await page.route(`${origin}/api/**`, async route => {
      const url = new URL(route.request().url())
      let body = {}
      if (url.pathname === '/api/sessions' && route.request().method() === 'POST') {
        body = { ...rows[0], id: 'new-session', title: '新研究' }
        rows.unshift(body)
      } else if (route.request().method() === 'DELETE') {
        rows.splice(rows.findIndex(row => url.pathname.endsWith(`/${row.id}`)), 1)
        return route.fulfill({ status: 204 })
      } else if (url.pathname === '/api/sessions') {
        const offset = Number(url.searchParams.get('offset') || 0)
        const limit = Number(url.searchParams.get('limit') || 50)
        requests.push({ offset, limit })
        if (failNext) {
          failNext = false
          return route.fulfill({ status: 503, json: { detail: '列表暂时不可用' } })
        }
        if (holdNext) {
          holdNext = false
          await new Promise(resolve => { releasePage = resolve; pageHeld() })
        }
        body = { sessions: rows.slice(offset, offset + limit), total: rows.length,
          has_more: offset + limit < rows.length }
      } else if (url.pathname.endsWith('/turns')) {
        body = { turns: [{ seq: 1, role: 'user', content: '较早的会话', run_id: null, created_at: null }], has_more: false }
      }
      await route.fulfill({ json: body })
    })
    await page.route(`${origin}/__session-test`, route => route.fulfill({
      contentType: 'text/html', body: '<style>html,body,#app{height:900px;margin:0}</style><div id="app"></div><script type="module" src="/tests/fixtures/session-pagination.ts"></script>',
    }))
    await page.goto(`${origin}/__session-test`)
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="session-item"]').length === 50)
    assert.equal(requests.length, 1, 'initial load must fetch only one page')
    const scrollBottom = () => page.locator('.research-list').evaluate(el => {
      el.scrollTop = el.scrollHeight
      el.dispatchEvent(new Event('scroll'))
    })
    await scrollBottom()
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="session-item"]').length === 100,
      null, { timeout: 5000 })
    assert.deepEqual(requests.map(r => r.offset), [0, 50])
    await page.getByTestId('session-item').filter({ hasText: '研究 60' }).click()
    await page.waitForFunction(() => window.sessionsTest.activeTurns.length === 1)
    assert.equal(await page.evaluate(() => window.sessionsTest.activeId), 'session-60')
    assert.equal(await page.evaluate(() => window.sessionsTest.activeTurns[0].content), '较早的会话')

    // Background refresh must preserve every loaded page and the active selection.
    await page.evaluate(() => window.sessionsTest.loadList(true))
    assert.equal(await page.getByTestId('session-item').count(), 100)
    assert.equal(await page.evaluate(() => window.sessionsTest.activeId), 'session-60')

    failNext = true
    await scrollBottom()
    await page.getByTestId('load-more-sessions').filter({ hasText: '重试' }).waitFor()
    assert.equal(await page.getByTestId('session-item').count(), 100)
    let held = holdPage()
    await page.getByTestId('load-more-sessions').click()
    await held
    await page.waitForFunction(() => window.sessionsTest.loadingMoreSessions)
    const beforeRepeatedScroll = requests.length
    await scrollBottom()
    await scrollBottom()
    assert.equal(requests.length, beforeRepeatedScroll, 'only one page request may be in flight')
    releasePage()
    await page.waitForFunction(() => window.sessionsTest.list.length === 150)
    await scrollBottom()
    await page.waitForFunction(() => window.sessionsTest.list.length === 200)
    await scrollBottom()
    await page.waitForFunction(() => window.sessionsTest.list.length === 235)
    await page.getByText('已加载全部研究', { exact: true }).waitFor()
    const completedRequests = requests.length
    await scrollBottom()
    assert.equal(requests.length, completedRequests)
    await page.evaluate(() => window.sessionsTest.loadList(true))
    assert.equal(await page.getByTestId('session-item').count(), 235)
    assert.ok(requests.every(r => r.limit <= 200), 'refresh must respect the server page limit')
    assert.equal(await page.evaluate(() => new Set(window.sessionsTest.list.map(s => s.id)).size), 235)

    // Filtering remains local; it must not eagerly drain all remaining pages.
    await page.evaluate(async () => { window.sessionsTest.reset(); await window.sessionsTest.loadList() })
    const filterRequests = requests.length
    await page.getByTestId('session-filter').fill('does not exist')
    await page.getByText('没有匹配的已加载研究').waitFor()
    assert.equal(requests.length, filterRequests)
    await page.getByTestId('load-more-sessions').click()
    await page.waitForFunction(() => window.sessionsTest.list.length === 100)
    assert.equal(await page.getByTestId('session-item').count(), 0)

    // A stale response from before reset must not repopulate the new list.
    held = holdPage()
    await page.evaluate(() => { window.pendingPage = window.sessionsTest.loadMoreSessions() })
    await held
    await page.waitForFunction(() => window.sessionsTest.loadingMoreSessions)
    await page.evaluate(async () => { window.sessionsTest.reset(); await window.sessionsTest.loadList() })
    releasePage()
    await page.evaluate(() => window.pendingPage)
    assert.equal(await page.evaluate(() => window.sessionsTest.list.length), 50)

    // Local mutations shift offsets while a page is in flight; retry at the
    // adjusted boundary so deletion cannot skip the next unseen session.
    held = holdPage()
    await page.evaluate(() => { window.pendingPage = window.sessionsTest.loadMoreSessions() })
    await held
    await page.waitForFunction(() => window.sessionsTest.loadingMoreSessions)
    await page.evaluate(() => window.sessionsTest.create())
    releasePage()
    await page.evaluate(() => window.pendingPage)
    assert.equal(await page.evaluate(() => window.sessionsTest.list.length), 101)
    assert.equal(await page.evaluate(() => window.sessionsTest.list.filter(s => s.id === 'new-session').length), 1)
    held = holdPage()
    await page.evaluate(() => { window.pendingPage = window.sessionsTest.loadMoreSessions() })
    await held
    await page.waitForFunction(() => window.sessionsTest.loadingMoreSessions)
    await page.evaluate(() => window.sessionsTest.remove('session-0'))
    releasePage()
    await page.evaluate(() => window.pendingPage)
    assert.equal(await page.evaluate(() => window.sessionsTest.list.length), 150)
    assert.equal(await page.evaluate(() => window.sessionsTest.list.some(s => s.id === 'session-100')), true)
    assert.equal(await page.evaluate(() => window.sessionsTest.list.some(s => s.id === 'session-0')), false)

    held = holdPage()
    await page.evaluate(() => { window.pendingRefresh = window.sessionsTest.loadList(true) })
    await held
    await page.evaluate(() => { window.pendingPage = window.sessionsTest.loadMoreSessions() })
    releasePage()
    await page.evaluate(() => Promise.all([window.pendingRefresh, window.pendingPage]))
    assert.equal(await page.evaluate(() => window.sessionsTest.list.length), 200,
      'scrolling during refresh must still load the next page')
    assert.deepEqual(errors, [])
    console.log('PASS: 235 sessions, scrolling, opening older sessions, refresh, retry, single-flight, end, filtering, reset, create/delete races')
  } finally {
    releasePage?.()
    await browser?.close()
    server.kill('SIGTERM')
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
