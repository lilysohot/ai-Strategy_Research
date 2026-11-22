/* Three-role studio regression. Uses an isolated HTTP fixture with real SSE writes;
 * never forwards /api to a business service or invokes a model. */
const assert = require('node:assert/strict')
const http = require('node:http')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { chromium } = require('playwright')
const frontend = process.env.WEB_TEST_ORIGIN || 'http://127.0.0.1:5187'
const output = process.env.WEB_TEST_OUTPUT || path.join(os.tmpdir(), 'super-link-researcher')

async function until(check, label) {
  const end = Date.now() + 10000
  while (Date.now() < end) {
    if (await check()) return
    await new Promise(resolve => setTimeout(resolve, 80))
  }
  throw new Error(`Timed out: ${label}`)
}

async function main() {
  fs.mkdirSync(output, { recursive: true })
  const spaceId = 'researcher-pilot'
  const runId = 'team-run-01'
  const peers = [{ participant_id: 'team', session_id: 'team-session', role: 'team' }, { participant_id: 'single', session_id: 'single-session', role: 'single' }]
  const space = { space_id: spaceId, goal: '研究员单角色示例：核对三份研报的来源与日期，整理证据及待核验事项。', goal_version: 1, control_state: 'active', control_version: 0, paused: false, can_control: true, automatic_budget: { used: 0, limit: 20, remaining: 20 } }
  const run = { run_id: runId, session_id: 'team-session', pipeline_id: 'agent_team', status: 'running', created_at: '2026-11-22T03:00:00Z', finalization: null, dispatch: null }
  const oldRun = { ...run, run_id: 'team-run-old', status: 'completed', created_at: '2026-11-21T03:00:00Z', finalization: { state: 'ready', error: null, attempts: 1, limit: 3 } }
  let pending = []
  let records = []
  let traceFailure = false
  const followRun = { ...run, run_id: 'follow-run-01', session_id: 'single-session', pipeline_id: 'stateful-react-agent' }
  let extraRuns = []
  let followRecords = []
  let deliveryRows = []
  let detailFailure = false
  let detailDelay = 0
  let detailReads = 0
  let sequence = 1
  let outputSeq = 0
  let connectionCount = 0
  let runStreamCount = 0
  let snapshotCount = 0
  const streams = new Set()
  const pageErrors = []
  const requests = []
  const pageOf = items => ({ items, total: items.length, next_after: null })
  const cursor = () => `sl1:${spaceId}:epoch-pilot:${sequence}`
  const snapshot = () => ({ schema_version: 1, cursor: cursor(), as_of: new Date().toISOString(), durability_scope: 'committed_records', space,
    participants: peers, runs: pageOf([run, oldRun, ...extraRuns]), deliveries: pageOf(deliveryRows.map(({ attempts, content, ...summary }) => summary)), pending_interventions: pageOf(pending), actions: pageOf([]),
    active_run_ids: [run, ...extraRuns].filter(r => r.status === 'running').map(r => r.run_id), capabilities: { replay: true, live_output: 'local_owner_only' } })
  function send(event, data) {
    const frame = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
    for (const stream of streams) stream.write(frame)
  }
  function fact(scopes = ['runs', 'interventions']) {
    sequence++
    send('sl.fact', { schema_version: 1, type: 'sl.run.changed', space_id: spaceId, stream_epoch: 'epoch-pilot', seq: String(sequence), cursor: cursor(), invalidate: scopes })
  }
  function preview(kind, text, extra = {}) {
    send('sl.run.preview', { schema_version: 1, space_id: spaceId, run_id: runId, output_epoch: `connection-${connectionCount}`, output_seq: ++outputSeq,
      kind, text, member: { agent_kind: 'coordinator', agent_id: 'lead' }, turn: 1, block_key: `${kind}|coordinator|lead|1`, ...extra })
  }
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://fixture')
    const pathname = url.pathname
    if (!pathname.startsWith('/api/')) {
      const upstream = http.request(new URL(req.url, frontend), { headers: { ...req.headers, host: new URL(frontend).host } }, response => {
        res.writeHead(response.statusCode, response.headers); response.pipe(res)
      })
      upstream.on('error', error => { res.writeHead(502); res.end(error.message) })
      req.pipe(upstream)
      return
    }
    requests.push(`${req.method} ${req.url}`)
    if (pathname.endsWith('/events') && pathname.startsWith('/api/runs/')) runStreamCount++
    if (pathname === `/api/super-link/spaces/${spaceId}/events`) {
      if (req.headers.authorization !== 'Bearer researcher-test' || !url.searchParams.get('after')) { res.writeHead(401); res.end(); return }
      connectionCount++; outputSeq = 0
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no' })
      res.write(': connected\n\n'); streams.add(res)
      res.on('close', () => streams.delete(res))
      return
    }
    let body = {}; let status = 200
    if (pathname.includes('/deliveries/')) {
      detailReads++
      const detail = deliveryRows.find(d => d.message_id === pathname.split('/').at(-1))
      const payload = JSON.stringify(detailFailure ? { detail: '核查详情暂不可用' } : detail ?? { detail: 'not_found' })
      const code = detailFailure ? 503 : detail ? 200 : 404
      setTimeout(() => { res.writeHead(code, { 'Content-Type': 'application/json' }); res.end(payload) }, detailDelay)
      return
    }
    if (pathname === '/api/auth/me') body = { id: 'pilot-user', username: 'researcher' }
    else if (pathname.endsWith('/snapshot')) { snapshotCount++; body = snapshot() }
    else if (pathname.endsWith('/interventions')) body = { pending, pending_total: pending.length, recent: [], active_runs: run.status === 'running' ? [run] : [], cursor: cursor() }
    else if (pathname.endsWith('/recovery-actions')) body = pageOf([])
    else if (pathname === `/api/runs/${followRun.run_id}/trace`) body = { run_id: followRun.run_id, records: followRecords, completeness: { state: followRun.status === 'running' ? 'partial' : 'complete', sources: [] } }
    else if (pathname.endsWith('/trace')) {
      if (traceFailure) { status = 503; body = { detail: '示例归档暂不可用' } }
      else body = { run_id: pathname.split('/')[3], records: pathname.includes(oldRun.run_id) ? [{ t: 'llm', turn: 1, content: '上一轮归档，独立于当前研究。', agent_kind: 'coordinator', agent_id: 'lead' }] : records, completeness: { state: run.status === 'running' ? 'partial' : 'complete', sources: [] } }
    }
    else if (pathname.endsWith('/artifacts')) body = { artifacts: [] }
    else if (pathname === `/api/runs/${runId}`) body = { ...run, final_answer: run.status === 'completed' ? '本轮核对完成，待进一步验证。' : null }
    else if (pathname === `/api/runs/${oldRun.run_id}`) body = { ...oldRun, final_answer: '上一轮成果。' }
    else if (pathname === `/api/runs/${followRun.run_id}`) body = { ...followRun, final_answer: '跟进成果：下次检查来源更新。' }
    else { status = 404; body = { detail: 'fixture endpoint not provided' } }
    res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(body))
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const origin = `http://127.0.0.1:${server.address().port}`
  let browser
  try {
    browser = await chromium.launch({ headless: true, ...(process.env.PLAYWRIGHT_CHANNEL ? { channel: process.env.PLAYWRIGHT_CHANNEL } : {}) })
    const context = await browser.newContext({ viewport: { width: 1440, height: 1050 } })
    await context.addInitScript(() => {
      if (location.protocol === 'http:') localStorage.setItem('frontier-agent.token', 'researcher-test')
    })
    const page = await context.newPage()
    page.on('pageerror', error => pageErrors.push(error.message))
    await page.goto(`${origin}/super-link/${spaceId}`)
    const panel = page.getByTestId('researcher-console')
    await panel.waitFor({ state: 'attached' })
    assert.equal(await panel.isVisible(), false, 'terminal starts folded into the studio')
    await until(() => streams.size === 1, 'space SSE connected')
    await page.locator('[data-agent="team"].working').waitFor()
    const studio = page.getByRole('region', { name: '三位 Agent 协作工作室' })
    await studio.screenshot({ animations: 'disabled', path: path.join(output, 'researcher-collapsed.png') })
    assert.equal(space.participants, undefined, 'real snapshot has participants only at top level')
    await page.getByRole('button', { name: '打开研究员终端' }).click()
    await panel.waitFor()
    assert.match(await panel.innerText(), /正在研究/)
    assert.equal(await panel.evaluate(el => !!el.closest('.studio')), true, 'terminal expands inside the same studio')
    assert.equal(await panel.evaluate(el => document.activeElement === el), true)

    preview('thinking', '先核对材料的发布日期与引用来源，再区分事实和假设。')
    preview('content', '正在核对三份研报，')
    await panel.getByText('正在核对三份研报，', { exact: true }).waitFor()
    preview('content', '将保留来源和日期。')
    await panel.getByText('正在核对三份研报，将保留来源和日期。', { exact: true }).waitFor()
    await panel.getByText('模型推理 / 说明', { exact: true }).click()
    await panel.getByText('先核对材料的发布日期与引用来源，再区分事实和假设。', { exact: true }).waitFor()
    preview('content', '成员正在比对公告原文。', { member: { agent_kind: 'subagent', agent_id: 'evidence-reader' }, block_key: 'content|subagent|evidence-reader|1' })
    await panel.getByText('成员 · evidence-reader', { exact: true }).waitFor()
    preview('tool', '', { block_key: 'tool|lead|search-1', tool: { call_id: 'search-1', name: 'corpus_search', state: 'started' } })
    await panel.getByText('corpus_search', { exact: true }).waitFor()
    preview('content', 'THIS IS SINGLE OUTPUT', { run_id: 'single-run', output_seq: 1 })
    await until(async () => (await panel.innerText()).includes('corpus_search'), 'tool output')
    assert.equal((await panel.innerText()).includes('THIS IS SINGLE OUTPUT'), false)
    await studio.screenshot({ animations: 'disabled', path: path.join(output, 'researcher-live-desktop.png') })
    await panel.screenshot({ animations: 'disabled', path: path.join(output, 'researcher-live-output.png') })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    assert.equal(await page.locator('[data-agent="team"] .typing-hands').evaluate(el => getComputedStyle(el).animationName), 'none')
    await page.emulateMedia({ reducedMotion: 'no-preference' })

    pending = [{ control_id: 'approval-1', external_id: 'approval-worker-1', run_id: runId, kind: 'approval', status: 'pending', request: { tool_name: 'bash', risk: 'high', preview: 'echo example' } }]
    fact()
    await panel.getByRole('button', { name: '查看待处理审批（1）' }).waitFor()
    assert.equal(await page.locator('[data-agent="team"].working').count(), 0)
    await panel.getByRole('button', { name: '查看待处理审批（1）' }).click()
    assert.equal(await page.locator('[aria-label="协作审批与控制"]').evaluate(el => document.activeElement === el), true)
    pending = []; fact()
    await page.locator('[data-agent="team"].working').waitFor()

    await panel.getByLabel('任务记录').selectOption(oldRun.run_id)
    await panel.getByText('上一轮归档，独立于当前研究。', { exact: true }).waitFor()
    await panel.press('Escape')
    await panel.waitFor({ state: 'hidden' })
    assert.equal(await page.getByRole('button', { name: '打开研究员终端' }).evaluate(el => document.activeElement === el), true)
    preview('content', '新片段不应抢走历史阅读。')
    await page.getByRole('button', { name: '打开研究员终端' }).click()
    await panel.waitFor()
    assert.equal(await panel.getByLabel('任务记录').inputValue(), oldRun.run_id)
    await panel.getByRole('button', { name: '查看当前任务' }).click()
    await panel.getByText(/新片段不应抢走历史阅读/).waitFor()

    preview('content', '\n\n' + Array.from({ length: 45 }, (_, i) => `核对记录 ${i + 1}：来源与日期待核验。`).join('\n\n'))
    const viewport = panel.getByLabel('研究员输出内容')
    await until(() => viewport.evaluate(el => el.scrollHeight > el.clientHeight * 2), 'long output scrolls')
    await viewport.evaluate(el => { el.scrollTop = 120; el.dispatchEvent(new Event('scroll')) })
    await panel.getByText(/已暂停自动滚动/).waitFor()
    preview('content', '\n\n额外内容到达，不应抢滚动。')
    await panel.getByRole('button', { name: /有新内容.*回到底部/ }).waitFor()
    assert.equal(await viewport.evaluate(el => el.scrollTop), 120)
    await panel.getByRole('button', { name: '收起终端', exact: true }).click()
    await panel.waitFor({ state: 'hidden' })
    preview('content', '\n\n收起时研究仍在继续。')
    await page.getByRole('button', { name: '打开研究员终端' }).click()
    await panel.getByText(/收起时研究仍在继续/).waitFor()
    assert.equal(await viewport.evaluate(el => el.scrollTop), 120, 'folding preserves reading position')
    await panel.getByRole('button', { name: /回到底部/ }).click()

    records = [{ t: 'llm', turn: 1, agent_kind: 'coordinator', agent_id: 'lead', content: '归档校正：三份研报的引用已整理。', thinking: '归档中的可读说明。' }]
    send('sl.output_reset', { schema_version: 1, space_id: spaceId, run_ids: [runId], reason: 'preview_overflow' })
    await panel.getByText('归档校正：三份研报的引用已整理。', { exact: true }).waitFor()
    preview('content', '第二轮的暂存结果。', { turn: 2, block_key: 'content|coordinator|lead|2' })
    await panel.getByText('第二轮的暂存结果。', { exact: true }).waitFor()
    traceFailure = true
    run.status = 'completed'; run.finalization = { state: 'ready', error: null, attempts: 1, limit: 3 }
    preview('terminal', '', { status: 'completed' }); fact()
    await panel.getByText('示例归档暂不可用', { exact: true }).waitFor()
    assert.equal(await panel.getByText('第二轮的暂存结果。', { exact: true }).count(), 1, 'failed archive retains preview')
    assert.equal(await panel.getByText('归档校正：三份研报的引用已整理。', { exact: true }).count(), 1, 'failed archive retains saved records')
    traceFailure = false
    records.push({ t: 'llm', turn: 2, agent_kind: 'coordinator', agent_id: 'lead', content: '第二轮的暂存结果。' })
    // Retry repairs the archive without losing the readable output.
    await panel.getByRole('button', { name: /重试|刷新/ }).first().click()
    await until(async () => await panel.locator('.live-output').count() === 0, 'archive takes over terminal preview')
    assert.equal(await panel.locator('.timeline').evaluate(el => getComputedStyle(el).maxHeight), 'none', 'archive has no nested vertical scroll area')
    assert.equal(await panel.getByText('第二轮的暂存结果。', { exact: true }).count(), 1)
    assert.equal(await page.locator('[data-agent="team"].working').count(), 0)
    await panel.getByRole('button', { name: '成果与产物' }).click()
    await page.getByText('本轮核对完成，待进一步验证。', { exact: true }).waitFor()
    await page.getByRole('button', { name: '返回研究员终端查看输出' }).click()
    await page.getByRole('dialog', { name: '会话运行详情' }).waitFor({ state: 'hidden' })
    assert.equal(await page.locator('.run-detail').count(), 1, 'Team archive has one owner')

    await page.evaluate(() => document.documentElement.dataset.theme = 'light')
    await studio.screenshot({ animations: 'disabled', path: path.join(output, 'researcher-light.png') })
    await page.setViewportSize({ width: 390, height: 844 })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    await panel.getByRole('button', { name: '收起终端', exact: true }).click()
    await panel.waitFor({ state: 'hidden' })
    await page.getByRole('button', { name: '打开研究员终端' }).click()
    await panel.waitFor()
    // A taller capture fits the full component without the app footer covering it.
    await page.setViewportSize({ width: 390, height: 1120 })
    await studio.screenshot({ animations: 'disabled', path: path.join(output, 'researcher-mobile.png') })

    // Follow-up role shares the one space stream, but owns its own run and archive.
    await page.setViewportSize({ width: 1440, height: 1100 })
    await page.evaluate(() => document.documentElement.dataset.theme = 'dark')
    const follow = page.getByTestId('single-console')
    await page.getByRole('button', { name: '打开跟进员终端' }).click()
    await follow.getByText('跟进员正在等待任务', { exact: true }).waitFor()
    extraRuns = [followRun]; fact()
    await page.locator('[data-agent="single"].working').waitFor()
    let followSeq = 0
    const followPreview = (kind, text, extra = {}) => preview(kind, text, { run_id: followRun.run_id, output_seq: ++followSeq, member: { agent_kind: 'single', agent_id: 'follow' }, block_key: `${kind}|single|follow|1`, ...extra })
    followPreview('content', '跟进员已接手核验日期，')
    followPreview('content', '准备安排下一次检查。')
    followPreview('thinking', '只处理本轮承接的交付。')
    followPreview('tool', '', { block_key: 'tool|single|check', tool: { name: 'read_file', state: 'started', call_id: 'check' } })
    await follow.getByText('跟进员已接手核验日期，准备安排下一次检查。', { exact: true }).waitFor()
    assert.equal((await follow.innerText()).includes('第二轮的暂存结果'), false)
    assert.equal(await panel.isVisible(), false)
    await page.getByRole('button', { name: '打开研究员终端' }).click()
    assert.equal((await panel.innerText()).includes('跟进员已接手'), false)
    await page.getByRole('button', { name: '打开跟进员终端' }).click()
    await studio.screenshot({ animations: 'disabled', path: path.join(output, 'single-live-desktop.png') })
    pending = [{ control_id: 'follow-approval', external_id: 'follow-worker', run_id: followRun.run_id, kind: 'approval', status: 'pending', request: { tool_name: 'bash', preview: 'echo test' } }]; fact()
    await follow.getByRole('button', { name: '查看待处理审批（1）' }).waitFor()
    assert.equal(await page.locator('[data-agent="single"].working').count(), 0)
    pending = []; fact()
    followRecords = [{ t: 'llm', turn: 1, agent_kind: 'single', agent_id: 'follow', content: '跟进员已接手核验日期，准备安排下一次检查。' }]
    followRun.status = 'completed'; followRun.finalization = { state: 'ready', error: null, attempts: 0, limit: 3 }
    followPreview('terminal', '', { status: 'completed' }); fact()
    await until(async () => await follow.locator('.live-output').count() === 0, 'Single archive takes over')
    await follow.getByRole('button', { name: '成果与产物' }).click()
    await page.getByText('跟进成果：下次检查来源更新。', { exact: true }).waitFor()
    await page.getByRole('button', { name: '返回跟进员终端查看输出' }).click()
    await page.getByRole('dialog', { name: '会话运行详情' }).waitFor({ state: 'hidden' })
    assert.equal(await page.locator('.run-detail').count(), 2, 'one archive owner for each run role')

    // Inspection has delivery/attempt identity, never a fabricated run stream.
    const inspector = page.getByTestId('inspector-console')
    await page.getByRole('button', { name: '打开核查员终端' }).click()
    await inspector.getByText('核查员正在等待交付', { exact: true }).waitFor()
    const review = { message_id: 'delivery-new', phase: 'inspecting', sender_id: 'team', recipient_id: 'single', request_id: 'request-new', revises_message_id: null, created_at: '2026-11-22T04:00:00Z', published_at: '2026-11-22T04:00:00Z', goal_version: 1, content: { body: '核对后的原始交付内容。', requests_execution: true }, inspection: { state: 'running', verdict: 'incomplete', explanation: 'inspection_pending', attempts: 1, limit: 3, failure_kind: null }, source_run: run, recipient_run: null, feedback: null, attempts: [{ number: 1, state: 'running', verdict: 'incomplete', explanation: 'inspection_pending', started_at: '2026-11-22T04:00:01Z', finished_at: null }] }
    const oldReview = { ...review, message_id: 'delivery-old', created_at: '2026-11-21T04:00:00Z', phase: 'correction_required', inspection: { ...review.inspection, state: 'completed', verdict: 'block', explanation: '旧交付缺少来源。' }, attempts: [{ ...review.attempts[0], state: 'completed', verdict: 'block', explanation: '旧交付缺少来源。', finished_at: '2026-11-21T04:00:10Z' }] }
    deliveryRows = [review, oldReview]; fact(['deliveries'])
    await inspector.getByText('正在核对目标、证据和下一步安排。结论与理由将在本次核查完成后显示。', { exact: true }).waitFor()
    assert.equal((await inspector.innerText()).includes('inspection_pending'), false)
    assert.equal(await page.locator('[data-agent="inspector"].working').count(), 1)
    // An old request delayed past a selection change cannot replace the new selection.
    detailDelay = 350
    const priorReads = detailReads
    await inspector.getByLabel('交付记录').selectOption(oldReview.message_id)
    await until(() => detailReads > priorReads, 'old detail started')
    detailDelay = 0
    await inspector.getByLabel('交付记录').selectOption(review.message_id)
    await inspector.getByText(/正在核对目标/).waitFor()
    await page.waitForTimeout(400)
    assert.equal((await inspector.innerText()).includes('旧交付缺少来源。'), false)
    review.phase = 'inspection_retry'
    review.inspection = { ...review.inspection, state: 'completed', verdict: 'incomplete', explanation: 'inspection_failed', failure_kind: 'technical' }
    review.attempts[0] = { ...review.attempts[0], state: 'completed', explanation: 'inspection_failed', failure_kind: 'technical', finished_at: '2026-11-22T04:00:10Z' }
    fact(['deliveries'])
    await inspector.getByText('技术失败，不代表内容被业务否决', { exact: true }).waitFor()
    assert.equal(await page.locator('[data-agent="inspector"].working').count(), 0)
    detailFailure = true
    review.phase = 'inspecting'; review.inspection = { ...review.inspection, state: 'running', attempts: 2, failure_kind: null }
    review.attempts.push({ ...review.attempts[0], number: 2, state: 'running', explanation: 'inspection_pending', failure_kind: null, finished_at: null })
    fact(['deliveries'])
    await inspector.getByText(/核查详情暂不可用/).waitFor()
    assert.equal((await inspector.innerText()).includes('技术失败，不代表内容被业务否决'), true, 'transient failure retains saved check')
    detailFailure = false
    review.phase = 'execution_completed'; review.recipient_run = followRun
    review.inspection = { ...review.inspection, state: 'completed', verdict: 'caveat', explanation: '来源已核对，但时间覆盖有限。' }
    review.attempts[1] = { ...review.attempts[1], state: 'completed', verdict: 'caveat', explanation: '来源已核对，但时间覆盖有限。', finished_at: '2026-11-22T04:00:20Z' }
    await inspector.getByRole('button', { name: '重试读取核查记录' }).click()
    await inspector.getByRole('button', { name: '查看最新尝试' }).click()
    await inspector.getByText('来源已核对，但时间覆盖有限。', { exact: true }).waitFor()
    fact(['deliveries'])
    await inspector.getByRole('status').filter({ hasText: '附带说明通过' }).waitFor()
    await studio.screenshot({ animations: 'disabled', path: path.join(output, 'inspector-desktop.png') })
    await inspector.getByLabel('核查尝试').selectOption('1')
    await inspector.getByText('技术失败，不代表内容被业务否决', { exact: true }).waitFor()
    await page.getByRole('button', { name: '打开跟进员终端' }).click()
    await follow.getByRole('button', { name: /承接交付/ }).waitFor()
    await follow.getByRole('button', { name: /承接交付/ }).click()
    await page.getByText('核对后的原始交付内容。', { exact: true }).waitFor()
    await page.getByRole('dialog', { name: '正式交付与独立检查' }).getByRole('button', { name: /Close|关闭/ }).first().click()
    await page.getByRole('dialog', { name: '正式交付与独立检查' }).waitFor({ state: 'hidden' })
    await page.getByRole('button', { name: '打开核查员终端' }).click()
    assert.equal(await inspector.getByLabel('核查尝试').inputValue(), '1')
    await inspector.getByRole('button', { name: '查看最新尝试' }).click()
    await page.setViewportSize({ width: 390, height: 1120 })
    await page.evaluate(() => document.documentElement.dataset.theme = 'light')
    await studio.screenshot({ animations: 'disabled', path: path.join(output, 'inspector-mobile.png') })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
    await inspector.press('Escape')
    await inspector.waitFor({ state: 'hidden' })
    assert.equal(await page.getByRole('button', { name: '打开核查员终端' }).evaluate(el => document.activeElement === el), true)
    assert.equal(runStreamCount, 0, 'no duplicate per-run SSE subscription')
    assert.equal(connectionCount, 1, 'one space stream throughout normal interactions')
    for (const stream of streams) stream.end()
    await until(() => connectionCount === 2, 'SSE reconnects')
    await page.goto('about:blank')
    await until(() => streams.size === 0, 'leaving space closes SSE')
    assert.deepEqual(pageErrors, [])
    fs.writeFileSync(path.join(output, 'result.json'), JSON.stringify({ passed: true, mode: 'isolated HTTP SSE fixture; no model or business API', connections: connectionCount, runStreamCount, snapshotCount, requests, pageErrors }, null, 2))
    console.log(`Three-role studio passed. Evidence: ${output}`)
  } catch (error) {
    if (browser) {
      const page = browser.contexts()[0]?.pages()[0]
      if (page) { await page.screenshot({ animations: 'disabled', path: path.join(output, 'failure.png') }); fs.writeFileSync(path.join(output, 'failure.txt'), await page.locator('body').innerText()) }
    }
    throw error
  } finally {
    await browser?.close()
    for (const stream of streams) stream.end()
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
