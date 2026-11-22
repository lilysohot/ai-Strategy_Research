import test from 'node:test'
import assert from 'node:assert/strict'
import type { Delivery, Space } from '../api/superLink.ts'
import { inspectorState } from './inspector.ts'
import { runRoleState } from './researcher.ts'

const space: Space = { space_id: 's', goal: 'g', goal_version: 1, control_state: 'active', control_version: 0, paused: false }
const delivery: Delivery = { message_id: 'd', phase: 'inspecting', sender_id: 'team', recipient_id: 'single', request_id: 'req', revises_message_id: null, published_at: '2026-11-22T00:00:00Z', inspection: { state: 'running', verdict: 'incomplete', explanation: 'inspection_pending', attempts: 1, limit: 3, failure_kind: null }, source_run: null, recipient_run: null, feedback: null }
const input = { space, deliveries: [delivery], stale: false, history: false }
test('running placeholder is not a failed inspection; expired lease is not working', () => {
  assert.equal(inspectorState(input).label, '正在核查')
  const result = inspectorState({ ...input, deliveries: [{ ...delivery, inspection: { ...delivery.inspection!, state: 'recovering' } }] })
  assert.equal(result.working, false)
  assert.equal(result.label, '核查中断 · 等待恢复')
})
test('inspection selects active work over a newer final record and counts concurrent work', () => {
  const complete = { ...delivery, message_id: 'new', phase: 'execution_completed', published_at: '2026-11-23T00:00:00Z', inspection: { ...delivery.inspection!, state: 'completed' as const, verdict: 'pass' } }
  const result = inspectorState({ ...input, deliveries: [complete, delivery, { ...delivery, message_id: 'other' }] })
  assert.equal(result.delivery?.message_id, 'd')
  assert.equal(result.activeCount, 2)
  assert.equal(result.working, true)
})
test('old failed checks do not replace a newer successful check', () => {
  const result = inspectorState({ ...input, deliveries: [{ ...delivery, phase: 'correction_required', inspection: { ...delivery.inspection!, state: 'completed', verdict: 'block' } }, { ...delivery, message_id: 'new', published_at: '2026-11-23T00:00:00Z', phase: 'execution_running', inspection: { ...delivery.inspection!, state: 'completed', verdict: 'caveat' } }] })
  assert.equal(result.label, '附带说明通过')
  assert.equal(result.working, false)
})
test('stale, stopped and history disable inspection animation; paused in-flight remains explicit', () => {
  for (const change of [{ stale: true }, { history: true }, { space: { ...space, control_state: 'stopped' as const } }]) assert.equal(inspectorState({ ...input, ...change }).working, false)
  assert.equal(inspectorState({ ...input, space: { ...space, paused: true } }).label, '协作已暂停 · 核查仍在收尾')
})
test('Single run state uses its own session, approvals and finalization', () => {
  const own = { run_id: 'single-run', session_id: 'single-session', status: 'running', pipeline_id: 'stateful-react-agent', created_at: '2026-11-22', finalization: null, dispatch: null }
  const state = runRoleState({ space, participants: [{ participant_id: 's', session_id: 'single-session', role: 'single' }], runs: [own, { ...own, run_id: 'team-run', session_id: 'team-session' }], activeRunIds: ['single-run', 'team-run'], pending: [{ control_id: 'p', run_id: 'team-run', kind: 'approval', status: 'pending', request: {} }], stale: false, history: false }, 'single')
  assert.equal(state.label, '正在跟进')
  assert.deepEqual(state.runs.map(r => r.run_id), ['single-run'])
  assert.equal(state.pending, 0)
})
