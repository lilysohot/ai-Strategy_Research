import { request } from './client'
import type { ApprovalDecisionValue, RunControlRecord } from '../types'

export interface Page<T> { items: T[]; next_after: string | null }
/** A snapshot list carries an exact total; pagination never shrinks it. */
export interface SnapshotPage<T> { items: T[]; total: number; next_after: string | null }
export interface Participant {
  participant_id: string; session_id: string; role: string; available?: boolean
}
export interface Space {
  space_id: string; goal: string; goal_version: number; paused: boolean
  control_state: 'active' | 'paused' | 'stopping' | 'stopped'; control_version: number; can_control?: boolean
  delivery_cutoff?: string | null
  participants?: Participant[]
  automatic_budget?: { used: number; limit: number; remaining: number }
}
/** Business handoff outcome; separate from Run status and technical finalization. */
export interface HandoffStatus {
  contract_version: number | null
  task_kind: string | null
  obligation: string | null
  outcome: 'not_required' | 'pending' | 'registered' | 'ended' | 'objection_recorded'
    | 'missing' | 'registration_failed' | 'legacy_unknown'
  outcome_version: number | null
  expected_relation: string | null
  message_id: string | null
  source_message_id: string | null
  review_number: number | null
  root_run_id: string | null
  parent_run_id: string | null
  recovery_index: number | null
  recovery_limit: number | null
  error_code: string | null
  recoverable: boolean
}
export interface LinkRun {
  run_id: string; session_id: string; status: string; pipeline_id: string; created_at: string
  finalization: { state: string; error: string | null; attempts: number; limit: number } | null
  model_snapshot?: Record<string, unknown> | null
  dispatch: { status: string; error: string | null } | null
  handoff?: HandoffStatus | null
}
/** What a source tag actually proves; verifying bytes is not verifying the fact. */
export interface DeliveryEvidenceItem {
  name: string
  sha256: string
  material_type: string
  source_kind: string
  source_ref: string
  attests: string[]
  source_message_id: string | null
  source_run_id: string | null
  verification_status: string
  verification_scope: Record<string, unknown> | null
  locator: Record<string, unknown> | null
  collected_at: string | null
  source_time: string | null
  source_time_unknown: boolean
  supports: string | null
}
export interface DeliveryEvidence {
  contract: string
  items: DeliveryEvidenceItem[]
  /** Fixed legend shared with the reviewer prompt; never reworded client-side. */
  legend: string
}
export interface DeliveryCorrectionChain {
  root_message_id: string
  revisions: number
  revision_limit: number
  no_progress_streak: number
  no_progress_limit: number
  exhausted: boolean
  halted_reason: string | null
  halted_at: string | null
  correction_credits: number
  resumed_at: string | null
  /** Frozen derivation: credits > 0 and exhausted. */
  correction_credit_available: boolean
}
export interface Delivery {
  message_id: string; phase: string; sender_id: string; recipient_id: string
  request_id: string; revises_message_id: string | null; published_at: string | null
  created_at?: string; cursor?: string
  goal_version?: number; content_sha256?: string
  content?: { body: string; requests_execution: boolean }
  inspection: { verdict: string; explanation: string; attempts: number; limit: number; failure_kind: string | null; state?: 'pending' | 'running' | 'recovering' | 'completed'; retry_at?: string | null; lease_until?: string | null } | null
  source_run: LinkRun | null; recipient_run: LinkRun | null
  feedback: { run: LinkRun | null; error: string | null } | null
  correction?: { review_number: number; run: LinkRun | null; handoff: HandoffStatus | null } | null
  revisions?: string[]
  attempts?: { number: number; verdict: string; explanation: string; started_at: string; finished_at: string | null; state?: 'running' | 'completed' | 'interrupted'; model_snapshot?: Record<string, unknown>; input?: Record<string, unknown>; failure_kind?: string | null }[]
  /** Absent on older deliveries; render "no bound evidence", never "verified". */
  evidence?: DeliveryEvidence | null
  correction_chain?: DeliveryCorrectionChain | null
}
export interface ControlCommand {
  action: 'pause' | 'stop' | 'resume' | 'continue'; idempotency_key: string
  expected_version: number; reason: string; participant_id?: string; message?: string
}
export interface RecoveryCommand {
  action: 'inspection_retry' | 'admission_retry' | 'feedback_retry' | 'finalization_retry' | 'abandon_finalization' | 'extend_budget' | 'handoff_retry'
  idempotency_key: string; reason: string; target_id?: string; additional_runs?: number
  expected_handoff_version?: number
}
export interface RecoveryRecord { id: string; actor_id: string; request: Record<string, unknown>; result: Record<string, unknown>; created_at: string }

/** Parameters of the consistent snapshot; all list anchors page independently. */
export interface SnapshotQuery {
  min_cursor?: string
  limit?: number
  runs_after?: string
  deliveries_after?: string
  pending_after?: string
  actions_after?: string
}
export interface SpaceSnapshot {
  schema_version: number
  /** `sl1:<space>:<epoch>:<seq>`; the SSE `after` must use this value. */
  cursor: string
  as_of: string
  durability_scope: string
  space: Space
  participants: Participant[]
  runs: SnapshotPage<LinkRun>
  deliveries: SnapshotPage<Delivery>
  pending_interventions: SnapshotPage<RunControlRecord>
  actions: SnapshotPage<RecoveryRecord>
  active_run_ids: string[]
  capabilities: { replay: boolean; live_output: string }
}
const root = '/super-link'
const space = (id: string) => `${root}/spaces/${encodeURIComponent(id)}`
export const superLink = {
  capabilities: () => request<{ can_create: boolean; reason: string | null }>(`${root}/capabilities`),
  spaces: (after?: string) => request<Page<Space>>(`${root}/spaces`, { query: { after } }),
  create: (goal: string, creation_key: string) => request<{ space_id: string; initial_run_id: string }>(`${root}/spaces`, { method: 'POST', body: { goal, creation_key } }),
  space: (id: string) => request<Space>(space(id)),
  snapshot: (id: string, query: SnapshotQuery = {}) => request<SpaceSnapshot>(`${space(id)}/snapshot`, {
    query: {
      min_cursor: query.min_cursor,
      limit: query.limit,
      runs_after: query.runs_after,
      deliveries_after: query.deliveries_after,
      pending_after: query.pending_after,
      actions_after: query.actions_after,
    },
  }),
  runs: (id: string, after?: string) => request<Page<LinkRun>>(`${space(id)}/runs`, { query: { after, limit: 50, newest_first: 'true' } }),
  deliveries: (id: string, after?: string) => request<Page<Delivery>>(`${space(id)}/deliveries`, { query: { after, limit: 50, newest_first: 'true' } }),
  delivery: (id: string, mid: string, signal?: AbortSignal) => request<Delivery>(`${space(id)}/deliveries/${encodeURIComponent(mid)}`, { signal }),
  control: (id: string, body: ControlCommand) => request<Record<string, unknown>>(`${space(id)}/control`, { method: 'POST', body }),
  recover: (id: string, body: RecoveryCommand) => request<Record<string, unknown>>(`${space(id)}/recovery`, { method: 'POST', body }),
  recoveryActions: (id: string, after?: string) => request<Page<RecoveryRecord>>(`${space(id)}/recovery-actions`, { query: { after, limit: 50, newest_first: 'true' } }),
  interventions: (id: string) => request<{ pending: RunControlRecord[]; recent: RunControlRecord[]; active_runs: LinkRun[] }>(`${space(id)}/interventions`),
  approve: (id: string, rid: string, approval_id: string, decision: ApprovalDecisionValue, replacement_command?: string) => request(`${space(id)}/runs/${encodeURIComponent(rid)}/approve`, { method: 'POST', body: { approval_id, decision, replacement_command } }),
  steer: (id: string, rid: string, message: string) => request(`${space(id)}/runs/${encodeURIComponent(rid)}/steer`, { method: 'POST', body: { message } }),
}
