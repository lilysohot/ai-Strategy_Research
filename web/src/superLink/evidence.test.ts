import test from 'node:test'
import assert from 'node:assert/strict'
import type {
  DeliveryCorrectionChain,
  DeliveryEvidence,
  DeliveryEvidenceItem,
} from '../api/superLink.ts'
import {
  attestLabel,
  chainView,
  evidenceRows,
  scopeLabel,
  verificationView,
} from './evidence.ts'

const item = (over: Partial<DeliveryEvidenceItem> = {}): DeliveryEvidenceItem => ({
  name: 'output/table.csv',
  sha256: 'a'.repeat(64),
  material_type: 'data',
  source_kind: 'output',
  source_ref: 'run:abc',
  attests: ['host_digest'],
  source_message_id: null,
  source_run_id: 'run-1',
  verification_status: 'not_assessed',
  verification_scope: null,
  locator: null,
  collected_at: null,
  source_time: null,
  source_time_unknown: true,
  supports: '毛利率',
  ...over,
})

const evidence = (items: DeliveryEvidenceItem[]): DeliveryEvidence => ({
  contract: 'v3',
  legend: '固定 legend',
  items,
})

const chain = (over: Partial<DeliveryCorrectionChain> = {}): DeliveryCorrectionChain => ({
  root_message_id: 'm1',
  revisions: 3,
  revision_limit: 3,
  no_progress_streak: 0,
  no_progress_limit: 2,
  exhausted: true,
  halted_reason: 'limit',
  halted_at: '2026-11-25T00:00:00Z',
  correction_credits: 0,
  resumed_at: null,
  correction_credit_available: false,
  ...over,
})

test('an unknown or missing check status never defaults to verified', () => {
  assert.deepEqual(verificationView(undefined), {
    label: '核查状态未知',
    tone: 'neutral',
  })
  assert.deepEqual(verificationView(null), {
    label: '核查状态未知',
    tone: 'neutral',
  })
  const unfamiliar = verificationView('brand_new_status')
  assert.equal(unfamiliar.tone, 'neutral')
  assert.match(unfamiliar.label, /未知核查状态/)

  // "Passed" is scoped to the checks it names; it is never plain "verified".
  const passed = verificationView('passed_for_declared_checks')
  assert.equal(passed.tone, 'positive')
  assert.match(passed.label, /声明/)
  assert.notEqual(passed.label, '已验证')

  assert.deepEqual(verificationView('not_assessed'), {
    label: '未核查',
    tone: 'neutral',
  })
  assert.equal(verificationView('scope_unavailable').tone, 'warning')
  assert.equal(verificationView('partial').tone, 'warning')
})

test('source tags say what was checked, and an unknown tag is not hidden', () => {
  assert.equal(attestLabel('host_digest'), '宿主已复算字节')
  assert.equal(attestLabel('worker_provenance'), '成员自述来源')
  assert.equal(attestLabel('future_tag'), 'future_tag')
})

test('a scope is reported as a bounded historical check, not as full coverage', () => {
  assert.equal(scopeLabel(null), '未记录核查范围')
  assert.equal(scopeLabel([]), '未记录核查范围')
  const bounded = scopeLabel([{ check_id: 'c1' }, { check_id: 'c2' }])
  assert.match(bounded, /2 项/)
  assert.match(bounded, /仅在其声明的检查内有效/)
  assert.equal(scopeLabel({ scope: 'checks' }), '已记录核查范围，仅在其声明的检查内有效')
})

test('old deliveries without evidence render as no evidence, never as passed', () => {
  assert.deepEqual(evidenceRows(null), [])
  assert.deepEqual(evidenceRows(undefined), [])
  assert.deepEqual(evidenceRows({ contract: 'v1', legend: 'l', items: [] }), [])

  const [row] = evidenceRows(evidence([item()]))
  assert.equal(row.name, 'output/table.csv')
  assert.equal(row.source, 'output · data')
  assert.deepEqual(row.attests, ['宿主已复算字节'])
  assert.equal(row.verification.label, '未核查')
  assert.equal(row.scope, '未记录核查范围')
})

test('chain facts stay separate: stop history, exhaustion and extra credit', () => {
  const stopped = chainView(chain())!
  assert.equal(stopped.exhausted, true)
  assert.equal(stopped.haltedLine, '历史停止原因：达到修订上限')
  assert.match(stopped.creditLine, /无额外额度/)
  assert.match(stopped.creditLine, /等待人工决定/)
  assert.equal(stopped.counters, '修订 3/3 · 无新缺口 0/2')

  const granted = chainView(
    chain({ correction_credits: 1, correction_credit_available: true }),
  )!
  assert.match(granted.creditLine, /有额外额度/)
  // Granting does not rewrite why the chain stopped.
  assert.equal(granted.haltedLine, '历史停止原因：达到修订上限')

  const notExhausted = chainView(
    chain({ exhausted: false, halted_reason: null, correction_credits: 1 }),
  )!
  assert.match(notExhausted.creditLine, /未达阈值/)
  assert.doesNotMatch(notExhausted.creditLine, /^有额外额度/)

  const used = chainView(
    chain({ correction_credits: 0, correction_credit_available: false }),
  )!
  assert.match(used.creditLine, /无额外额度/)

  assert.equal(chainView(null), null)
  assert.equal(haltLabelOf('no_progress'), '历史停止原因：连续无新缺口')
  assert.equal(haltLabelOf('manual_review'), '历史停止原因：manual_review')
})

function haltLabelOf(reason: string): string | null {
  return chainView(chain({ halted_reason: reason }))!.haltedLine
}
