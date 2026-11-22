import type { LinkRun, Participant, Space } from '../api/superLink.ts'
import type { RunControlRecord } from '../types.ts'

export interface ResearcherState {
  run: LinkRun | null
  runs: LinkRun[]
  label: string
  working: boolean
  attention: boolean
  pending: number
}

export type RunRole = 'team' | 'single'
export type StudioRole = RunRole | 'inspector'

/** Presentation only: activity is derived from facts, never token arrival. */
export function runRoleState(input: {
  space: Space
  participants: Participant[]
  runs: LinkRun[]
  activeRunIds: string[]
  pending: RunControlRecord[]
  stale: boolean
  history: boolean
}, role: RunRole): ResearcherState {
  const peer = input.participants.find(p => p.role === role)
  const runs = input.runs.filter(r => peer && r.session_id === peer.session_id)
    .slice().sort((a, b) => b.created_at.localeCompare(a.created_at))
  const active = runs.filter(r => input.activeRunIds.includes(r.run_id))
  const run = active.find(r => r.status === 'running') ?? active[0] ?? runs[0] ?? null
  const pending = input.pending.filter(p => p.run_id === run?.run_id && p.kind === 'approval' && p.status === 'pending').length
  const state: ResearcherState = { run, runs, label: '等待任务', working: false, attention: false, pending }
  const show = (label: string, working = false, attention = false): ResearcherState => ({ ...state, label, working, attention })
  if (input.stale) return show('状态待同步')
  if (input.history) return show('正在查看历史记录')
  if (!peer || input.activeRunIds.some(id => !input.runs.some(r => r.run_id === id))) return show('正在同步任务')
  if (input.space.control_state === 'stopped') return show('已停止')
  if (input.space.control_state === 'stopping') return show('正在停止 / 收尾')
  if (pending) return show(`有 ${pending} 项审批待处理`, false, true)
  if (run?.status === 'running' && active.includes(run)) {
    return show(input.space.paused ? '协作已暂停 · 本轮仍执行中' : role === 'team' ? '正在研究' : '正在跟进', true)
  }
  if (run?.status === 'running') return show('正在同步任务')
  if (run?.finalization?.error) return show('收尾需要处理', false, true)
  if (run?.dispatch?.error) return show('派发需要处理', false, true)
  if (input.space.paused) return show('协作已暂停')
  if (run?.status === 'queued') return show('任务排队中')
  if (run?.status === 'failed') return show('本轮运行失败', false, true)
  if (run?.status === 'stopped') return show('本轮已停止')
  if (run?.status === 'completed') {
    return show(run.finalization && run.finalization.state !== 'ready' ? '本轮结束 · 等待收尾' : role === 'team' ? '本轮研究完成' : '本轮跟进完成')
  }
  return state
}

export function researcherState(input: Parameters<typeof runRoleState>[0]): ResearcherState {
  return runRoleState(input, 'team')
}
