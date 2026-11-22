<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ApiError } from '../api/client'
import { superLink, type Delivery } from '../api/superLink'
import type { InspectorState } from '../superLink/inspector'
import { linkLabel } from '../utils/superLink'
import { renderMarkdown } from '../utils/markdown'

const props = defineProps<{ spaceId: string; state: InspectorState; expanded: boolean; stale: boolean; history: boolean }>()
const emit = defineEmits<{ close: []; inspect: [messageId: string]; recovery: [] }>()
const panel = ref<HTMLElement | null>(null)
const selectedId = ref('')
const selectedAttempt = ref<number | null>(null)
const detail = ref<Delivery | null>(null)
const loading = ref(false)
const error = ref('')
let request: AbortController | null = null
let version = 0
const summary = computed(() => props.state.deliveries.find(d => d.message_id === selectedId.value))
const attempt = computed(() => detail.value?.attempts?.find(a => a.number === selectedAttempt.value))
const isCurrent = computed(() => selectedId.value === props.state.delivery?.message_id)
const attemptLabel = (a: NonNullable<Delivery['attempts']>[number]) => a.finished_at ? linkLabel(a.verdict) : a.state === 'interrupted' ? '中断 / 待恢复' : '进行中'
const date = (value?: string | null) => value ? new Date(value).toLocaleString('zh-CN') : '尚无时间记录'

watch(() => props.state.delivery?.message_id, id => { if (!selectedId.value && id) selectedId.value = id }, { immediate: true })
async function load() {
  const ticket = ++version
  request?.abort()
  const id = selectedId.value
  if (!id || !props.expanded) { loading.value = false; return }
  request = new AbortController()
  loading.value = true
  error.value = ''
  try {
    const result = await superLink.delivery(props.spaceId, id, request.signal)
    if (ticket !== version) return
    detail.value = result
    if (selectedAttempt.value === null) selectedAttempt.value = result.attempts?.at(-1)?.number ?? null
  } catch (e) {
    if (ticket !== version) return
    if (e instanceof ApiError && e.status === 404) detail.value = null
    error.value = e instanceof Error ? e.message : '核查记录读取失败'
  } finally { if (ticket === version) loading.value = false }
}
watch(selectedId, () => { detail.value = null; selectedAttempt.value = null; error.value = '' })
// Only changes to the selected delivery refresh its details. Live token traffic
// for Team/Single must not generate inspection REST traffic.
watch([selectedId, () => props.expanded, () => JSON.stringify(summary.value)], () => { void load() }, { immediate: true })
onUnmounted(() => { ++version; request?.abort() })
function open() { panel.value?.focus({ preventScroll: true }) }
defineExpose({ open })
</script>

<template>
  <section ref="panel" class="researcher-console terminal-inspector" :class="{ 'is-working': state.working, 'needs-attention': state.attention }" tabindex="-1" aria-label="核查员专属终端" data-testid="inspector-console" @keydown.esc.stop="emit('close')">
    <header class="console-heading">
      <div class="console-identity"><span class="console-icon" aria-hidden="true">✓</span><div><span class="console-eyebrow">REVIEW / 02</span><h2>核查员的终端</h2></div></div>
      <div class="console-actions"><span class="console-status" role="status"><span class="signal" aria-hidden="true"><i /><i /><i /></span>{{ state.label }}</span><button class="console-fold" aria-label="收起终端" @click="emit('close')">⌃</button></div>
    </header>
    <div class="console-toolbar">
      <label for="inspector-delivery">交付记录</label>
      <select id="inspector-delivery" v-model="selectedId" :disabled="!state.deliveries.length">
        <option v-if="!state.deliveries.length" value="">暂无交付</option>
        <option v-if="selectedId && !summary" :value="selectedId">{{ selectedId.slice(0, 8) }} · 较早交付</option>
        <option v-for="d in state.deliveries" :key="d.message_id" :value="d.message_id">{{ date(d.created_at ?? d.published_at) }} · {{ linkLabel(d.phase) }} · {{ d.message_id.slice(0, 8) }}</option>
      </select>
      <button v-if="!isCurrent && state.delivery" class="console-button" @click="selectedId = state.delivery.message_id">查看当前核查</button>
      <button v-if="selectedId" class="console-button" @click="emit('inspect', selectedId)">交付与依据 ↗</button>
      <button v-if="state.attention" class="console-button" @click="emit('recovery')">查看协作控制</button>
    </div>
    <p v-if="stale" class="console-notice">连接正在恢复，保留最近记录；核查状态以同步结果为准。</p>
    <p v-else-if="history || (selectedId && !isCurrent)" class="console-notice">正在阅读历史交付，新核查不会替换当前阅读内容。</p>
    <div class="console-viewport" tabindex="0" aria-label="核查员输出内容" :aria-busy="loading">
      <p v-if="loading" class="inspection-muted" role="status">正在更新核查记录…</p>
      <div v-if="error" class="inspection-error" role="alert"><p>{{ error }}{{ detail ? '；以下保留上次读取的记录。' : '' }}</p><button class="console-button" @click="load">重试读取核查记录</button></div>
      <template v-if="detail">
        <div class="review-context"><span>交付 {{ detail.message_id.slice(0, 8) }}</span><span>目标版本 {{ detail.goal_version ?? '—' }}</span><span>{{ detail.content?.requests_execution ? '请求执行' : '信息交付' }}</span></div>
        <div v-if="detail.attempts?.length" class="attempt-picker"><label for="inspection-attempt">核查尝试</label><select id="inspection-attempt" v-model="selectedAttempt"><option v-for="a in detail.attempts" :key="a.number" :value="a.number">第 {{ a.number }} 次 · {{ attemptLabel(a) }}</option></select><button v-if="selectedAttempt !== detail.attempts.at(-1)?.number" class="console-button" @click="selectedAttempt = detail.attempts.at(-1)!.number">查看最新尝试</button></div>
        <article v-if="attempt" class="inspection-result" :class="{ 'inspection-result--blocked': attempt.finished_at && ['block', 'incomplete'].includes(attempt.verdict) }">
          <header><span class="console-eyebrow">ATTEMPT {{ attempt.number }}</span><h3>{{ attemptLabel(attempt) }}</h3></header>
          <p v-if="!attempt.finished_at" class="inspection-muted">{{ attempt.state === 'interrupted' ? '本次核查中断，正在等待恢复；尚无完成结论。' : '正在核对目标、证据和下一步安排。结论与理由将在本次核查完成后显示。' }}</p>
          <template v-else><p v-if="attempt.failure_kind" class="failure-kind">{{ attempt.failure_kind === 'technical' ? '技术失败，不代表内容被业务否决' : attempt.failure_kind === 'configuration' ? '核查配置需要处理' : '材料或业务检查未通过' }}</p><div class="inspection-prose" v-html="renderMarkdown(linkLabel(attempt.explanation))" /></template>
          <p class="inspection-muted">开始 {{ date(attempt.started_at) }}<template v-if="attempt.finished_at"> · 完成 {{ date(attempt.finished_at) }}</template></p>
        </article>
        <article v-else-if="detail.inspection && (detail.inspection.state === 'completed' || (!detail.inspection.state && detail.phase !== 'inspecting'))" class="inspection-result"><h3>{{ linkLabel(detail.inspection.verdict) }}</h3><div class="inspection-prose" v-html="renderMarkdown(linkLabel(detail.inspection.explanation))" /><p class="inspection-muted">此交付仅有已保存结论，暂无分次核查记录。</p></article>
        <div v-else class="console-empty"><span aria-hidden="true">◇</span><p>{{ linkLabel(detail.phase) }}</p><small>尚无核查尝试记录；接收交付后由现有流程安排核查。</small></div>
        <p v-if="detail.inspection?.retry_at" class="inspection-muted">计划重试：{{ date(detail.inspection.retry_at) }}</p>
        <p v-if="detail.feedback?.error" class="failure-kind">反馈跟进：{{ linkLabel(detail.feedback.error) }}</p>
      </template>
      <div v-else-if="!loading && !error" class="console-empty"><span aria-hidden="true">◇</span><p>核查员正在等待交付</p><small>独立核对共同目标、证据与下一步安排。</small></div>
    </div>
    <footer class="console-footer"><span>核查结果来自已保存记录 · 当前不提供逐字预览</span><span class="console-shortcut">ESC 收起</span></footer>
  </section>
</template>

<style scoped src="../superLink/terminal.css"></style>
<style scoped>
.review-context{display:flex;gap:12px;flex-wrap:wrap;color:var(--muted);font-size:11px;margin-bottom:18px}.attempt-picker{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:12px}.attempt-picker label{color:var(--muted)}.inspection-result{margin-top:20px;border-left:2px solid var(--terminal-accent);padding-left:18px}.inspection-result h3{margin:8px 0 12px;font-size:19px;font-weight:500}.inspection-result--blocked{border-left-color:var(--danger)}.inspection-muted{font-size:11px;color:var(--muted);line-height:1.8}.inspection-prose{font-size:13px;line-height:1.85;overflow-wrap:anywhere}.inspection-prose :deep(pre){overflow-x:auto}.inspection-prose :deep(img){max-width:100%}.failure-kind,.inspection-error{font-size:12px;color:var(--warning);line-height:1.8}
</style>
