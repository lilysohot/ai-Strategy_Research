/**
 * Presentation rules for bound evidence and the correction chain (task 05).
 *
 * Contract: a source tag never turns into "the fact is verified". Bytes, rows,
 * receipts and member-declared provenance are all reported as what they are, and
 * an unknown or missing status stays unknown instead of defaulting to a pass.
 *
 * Everything here is pure so the rules can be tested without mounting a view.
 */

import type {
  DeliveryCorrectionChain,
  DeliveryEvidence,
  DeliveryEvidenceItem,
} from '../api/superLink.ts'

const ATTEST_LABELS: Record<string, string> = {
  host_digest: '宿主已复算字节',
  host_state: '宿主已核对记录',
  worker_provenance: '成员自述来源',
  tool_receipt: '回执可复核',
}

/** Unknown tags are shown verbatim: a new attestation must not become invisible. */
export function attestLabel(tag: string): string {
  return ATTEST_LABELS[tag] ?? tag
}

export type VerificationTone = 'neutral' | 'warning' | 'positive'

export interface VerificationView {
  label: string
  tone: VerificationTone
}

const VERIFICATION_LABELS: Record<string, VerificationView> = {
  not_assessed: { label: '未核查', tone: 'neutral' },
  partial: { label: '仅覆盖声明范围', tone: 'warning' },
  passed_for_declared_checks: { label: '声明的检查已通过', tone: 'positive' },
  scope_unavailable: { label: '历史核查范围不可用', tone: 'warning' },
  failed: { label: '核查未通过', tone: 'warning' },
}

/**
 * Unknown, missing and malformed statuses fall back to a neutral "unknown".
 * There is deliberately no branch that returns a verified tone by default.
 */
export function verificationView(
  status: string | null | undefined,
): VerificationView {
  const key = typeof status === 'string' ? status : ''
  const known = VERIFICATION_LABELS[key]
  if (known) return known
  return {
    label: key ? `未知核查状态（${key}）` : '核查状态未知',
    tone: 'neutral',
  }
}

/**
 * A bound check list is only valid inside the checks it names. We report how
 * many checks were recorded, never that they cover the whole source.
 */
export function scopeLabel(scope: unknown): string {
  if (scope === null || scope === undefined) return '未记录核查范围'
  if (Array.isArray(scope)) {
    if (scope.length === 0) return '未记录核查范围'
    return `历史核查 ${scope.length} 项，仅在其声明的检查内有效`
  }
  return '已记录核查范围，仅在其声明的检查内有效'
}

export interface EvidenceRow {
  name: string
  /** Item digest; shown as an identifier, never as proof of the fact. */
  sha256: string
  source: string
  attests: string[]
  verification: VerificationView
  scope: string
  supports: string | null
}

/** Old deliveries carry no evidence block at all; render that as "none", not "ok". */
export function evidenceRows(evidence: DeliveryEvidence | null | undefined): EvidenceRow[] {
  const items: DeliveryEvidenceItem[] = Array.isArray(evidence?.items) ? evidence.items : []
  return items.map((item) => ({
    name: item.name,
    sha256: item.sha256,
    source: [item.source_kind, item.material_type].filter(Boolean).join(' · '),
    attests: (Array.isArray(item.attests) ? item.attests : []).map(attestLabel),
    verification: verificationView(item.verification_status),
    scope: scopeLabel(item.verification_scope),
    supports: item.supports ?? null,
  }))
}

export interface ChainView {
  /** Revision / no-progress counters, shown as "used / limit". */
  counters: string
  exhausted: boolean
  /** Why automatic correction stopped in the past; kept after a credit is granted. */
  haltedLine: string | null
  creditLine: string
}

const HALT_LABELS: Record<string, string> = {
  limit: '达到修订上限',
  no_progress: '连续无新缺口',
}

export function haltLabel(reason: string | null | undefined): string | null {
  if (!reason) return null
  return HALT_LABELS[reason] ?? reason
}

/**
 * The three facts are reported separately on purpose: "threshold exhausted" is
 * not "no way forward" once a human grants a credit, and granting never erases
 * why the chain stopped.
 */
export function chainView(
  chain: DeliveryCorrectionChain | null | undefined,
): ChainView | null {
  if (!chain) return null
  const exhausted = chain.exhausted === true
  const credits = Number.isFinite(chain.correction_credits)
    ? chain.correction_credits
    : 0
  const halted = haltLabel(chain.halted_reason)
  const creditAvailable = chain.correction_credit_available === true
  let creditLine: string
  if (creditAvailable) {
    creditLine = '有额外额度：可用于一次补正，使用前仍受阈值约束'
  } else if (credits > 0) {
    creditLine = `已发放额外额度 ${credits} 次，当前未达阈值，无需使用`
  } else if (exhausted) {
    creditLine = '无额外额度：补正已停止，等待人工决定'
  } else {
    creditLine = '无额外额度'
  }
  return {
    counters: `修订 ${chain.revisions}/${chain.revision_limit} · 无新缺口 ${chain.no_progress_streak}/${chain.no_progress_limit}`,
    exhausted,
    haltedLine: halted ? `历史停止原因：${halted}` : null,
    creditLine,
  }
}
