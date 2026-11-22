import type { Delivery, Space } from '../api/superLink.ts'

export interface InspectorState {
  delivery: Delivery | null
  deliveries: Delivery[]
  label: string
  working: boolean
  attention: boolean
  activeCount: number
}

export function inspectorState(input: {
  space: Space; deliveries: Delivery[]; stale: boolean; history: boolean
}): InspectorState {
  const deliveries = input.deliveries.slice().sort((a, b) =>
    (b.created_at ?? b.published_at ?? '').localeCompare(a.created_at ?? a.published_at ?? ''))
  const active = deliveries.filter(d => d.phase === 'inspecting' &&
    (!d.inspection?.state || d.inspection.state === 'running'))
  const waiting = deliveries.find(d => d.phase === 'awaiting_inspection')
  const delivery = active[0] ?? waiting ?? deliveries[0] ?? null
  const state: InspectorState = { delivery, deliveries, label: '等待交付', working: false, attention: false, activeCount: active.length }
  const show = (label: string, working = false, attention = false) => ({ ...state, label, working, attention })
  if (input.stale) return show('状态待同步')
  if (input.history) return show('正在查看历史记录')
  if (input.space.control_state === 'stopped') return show('已停止')
  if (input.space.control_state === 'stopping') return show('正在停止 / 收尾')
  if (active.length) return show(input.space.paused ? '协作已暂停 · 核查仍在收尾' : active.length > 1 ? `正在核查 ${active.length} 项交付` : '正在核查', true)
  if (delivery?.inspection?.state === 'recovering') return show('核查中断 · 等待恢复', false, true)
  if (input.space.paused) return show('协作已暂停')
  if (waiting) return show('等待核查')
  switch (delivery?.phase) {
    case 'inspection_retry': return show('技术失败 · 等待重试', false, true)
    case 'inspection_exhausted': return show('核查重试已耗尽', false, true)
    case 'inspection_configuration_required': return show('核查配置待处理', false, true)
    case 'cancelled_by_stop': return show('本次交付已取消')
  }
  const review = delivery?.inspection
  if (review?.verdict === 'pass') return show('核查通过')
  if (review?.verdict === 'caveat') return show('附带说明通过')
  if (review?.verdict === 'block') return show('核查阻断 · 等待补正', false, true)
  if (review?.verdict === 'incomplete') return show('材料不足 · 等待补正', false, true)
  return state
}
