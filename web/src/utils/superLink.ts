const labels: Record<string, string> = {
  queued: '排队中', running: '执行中', completed: '运行完成', failed: '运行失败', stopped: '已停止',
  registered: '已登记', awaiting_exit: '等待运行结束', finalizing: '保存成果中',
  source_failed: '来源运行失败', finalization_exhausted: '收尾需要处理',
  awaiting_receipt: '等待接收', awaiting_inspection: '等待旁路检查', inspecting: '旁路检查中',
  inspection_retry: '检查等待重试', inspection_exhausted: '检查重试已耗尽',
  inspection_configuration_required: '检查配置待处理', correction_required: '等待原 Agent 补正',
  correction_running: '原 Agent 补正中', correction_ended_without_delivery: '研究已结束，修订交付未登记',
  correction_ended: '补正已明确结束', correction_objection_recorded: '已记录补正异议',
  revision_registered: '修订已登记',
  not_required: '无需交接', ended: '已明确结束', objection_recorded: '已记录异议',
  missing: '交接缺失', registration_failed: '交接登记失败', legacy_unknown: '历史记录未判定',
  handoff_not_registered: '研究已结束，正式交付未登记',
  handoff_run_not_complete: '运行未正常结束，交接未完成',
  handoff_terminal_conflict: '已有登记回执，不能改判为结束或异议',
  handoff_not_recoverable: '当前交接状态不支持恢复',
  handoff_recovery_exists: '该义务已有恢复运行',
  stale_handoff_version: '交接结果版本已变化，请刷新后重试',
  handoff_recovery_scheduled: '已创建有界恢复运行',
  handoff_not_authorized: '当前无权写入交接结果',
  stale_handoff_obligation: '该补正义务已随核查更新失效',
  recovery_evidence_mutated: '归档证据与哈希不一致',
  informational_available: '信息已可读取', awaiting_admission: '等待进入执行队列',
  admission_held: '执行受理待处理', execution_queued: '接收方排队中', execution_running: '接收方执行中',
  execution_completed: '接收方运行完成', execution_finalizing: '接收方保存成果中',
  execution_failed: '接收方运行失败', execution_stopped: '接收方已停止', transport_blocked: '交付传输受阻',
  pass: '通过', caveat: '附带说明通过', block: '阻断', incomplete: '检查未完成', ready: '已保存', pending: '等待保存', executing: '运行中',
  automatic_run_limit: '自动跟进额度已用完', queue_full: '执行队列已满，等待空位',
  continuity_not_saved: '本轮记忆尚未保存', continuity_head_mismatch: '会话记忆版本待核对',
  source_run_not_complete: '来源运行未正常完成', owner_abandoned: '已放弃本次收尾',
  recovery_failed: '收尾恢复失败', inspection_failed: '检查服务暂时失败',
  cancelled_by_stop: '停止时已取消后续处理', adopted: '已采纳', rejected: '已拒绝',
  expired: '已超时拒绝', abandoned: '已终止', dropped: '未采纳', undelivered: '未送达',
}
export function linkLabel(value: string): string { return labels[value] ?? value }
/** Business handoff outcome, deliberately separate from Run/finalization labels. */
const handoffLabels: Record<string, string> = {
  not_required: '无需交接', pending: '交接待完成', registered: '已登记交接',
  ended: '已明确结束', objection_recorded: '已记录异议', missing: '交接缺失',
  registration_failed: '交接登记失败', legacy_unknown: '历史记录未判定',
}
export function handoffLabel(value: string | null | undefined): string {
  if (!value) return '交接未判定'
  return handoffLabels[value] ?? value
}
