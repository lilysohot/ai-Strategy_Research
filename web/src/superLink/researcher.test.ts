import test from 'node:test'
import assert from 'node:assert/strict'
import { researcherState } from './researcher.ts'
import type { LinkRun } from '../api/superLink.ts'

const run: LinkRun = { run_id: 'team-run', session_id: 'team-session', status: 'running', pipeline_id: 'agent_team', created_at: '2026-11-22T00:00:00Z', finalization: null, dispatch: null }
const input: Parameters<typeof researcherState>[0] = {
  space: { space_id: 'space', goal: 'research', goal_version: 1, control_state: 'active', control_version: 0, paused: false },
  participants: [{ participant_id: 'team', session_id: 'team-session', role: 'team' }],
  runs: [run], activeRunIds: ['team-run'], pending: [], stale: false, history: false,
}
test('top-level participants map Team without a nested space.participants', () => {
  const result = researcherState(input)
  assert.equal(result.run?.run_id, 'team-run')
  assert.equal(result.working, true)
  assert.equal(result.label, '正在研究')
})
test('unrelated sessions and approvals do not become researcher activity', () => {
  const result = researcherState({ ...input, runs: [run, { ...run, run_id: 'single-run', session_id: 'single-session' }], pending: [{ control_id: 'a', run_id: 'single-run', kind: 'approval', status: 'pending', request: {} }] })
  assert.equal(result.runs.length, 1)
  assert.equal(result.pending, 0)
})
test('pending approval stops typing without declaring the whole Team stopped', () => {
  const result = researcherState({ ...input, pending: [{ control_id: 'a', run_id: run.run_id, kind: 'approval', status: 'pending', request: {} }] })
  assert.equal(result.working, false)
  assert.equal(result.label, '有 1 项审批待处理')
})
test('pause permits in-flight work but stale, history and stop never animate it', () => {
  assert.equal(researcherState({ ...input, space: { ...input.space, paused: true, control_state: 'paused' } }).working, true)
  for (const change of [{ stale: true }, { history: true }, { space: { ...input.space, control_state: 'stopping' as const } }, { space: { ...input.space, control_state: 'stopped' as const } }]) {
    assert.equal(researcherState({ ...input, ...change }).working, false)
  }
})
test('unknown active run and missing participant remain explicitly unresolved', () => {
  assert.equal(researcherState({ ...input, activeRunIds: ['unloaded'] }).label, '正在同步任务')
  assert.equal(researcherState({ ...input, participants: [] }).working, false)
})
test('active task wins over a newer queued task; finalization is not success', () => {
  const queued = { ...run, run_id: 'queued', status: 'queued', created_at: '2026-11-23T00:00:00Z' }
  assert.equal(researcherState({ ...input, runs: [queued, run], activeRunIds: ['queued', run.run_id] }).run?.run_id, run.run_id)
  assert.equal(researcherState({ ...input, runs: [{ ...run, status: 'completed', finalization: { state: 'pending', error: null, attempts: 0, limit: 3 } }], activeRunIds: [] }).label, '本轮结束 · 等待收尾')
})
