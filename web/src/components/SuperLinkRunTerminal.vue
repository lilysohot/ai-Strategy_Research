<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import RunDetailView from '../views/RunDetailView.vue'
import type { LiveState } from '../superLink/live'
import type { ResearcherState, RunRole } from '../superLink/researcher'
import type { Delivery } from '../api/superLink'
import { linkLabel } from '../utils/superLink'

const props = defineProps<{
  role: RunRole
  deliveries: Delivery[]
  state: ResearcherState
  live: LiveState
  activeRunIds: string[]
  stale: boolean
  history: boolean
  expanded: boolean
}>()
const title = computed(() => props.role === 'team' ? '研究员' : '跟进员')
const roleCode = computed(() => props.role === 'team' ? 'RESEARCH / 01' : 'FOLLOW UP / 03')
const emit = defineEmits<{
  archiveLoaded: [runId: string]
  inspect: [runId: string]
  approvals: []
  close: []
  delivery: [messageId: string]
}>()
const selectedId = ref('')
const panel = ref<HTMLElement | null>(null)
const viewport = ref<HTMLElement | null>(null)
const content = ref<HTMLElement | null>(null)
const following = ref(true)
const unread = ref(false)
let observer: ResizeObserver | undefined
let savedScrollTop = 0
const selected = computed(() => props.state.runs.find(r => r.run_id === selectedId.value) ?? null)
const selectedLive = computed(() => props.live.runs[selectedId.value] ?? null)
const selectedActive = computed(() => props.activeRunIds.includes(selectedId.value) && selectedLive.value?.active !== false)
const isCurrent = computed(() => selectedId.value === props.state.run?.run_id)
const handoffs = computed(() => props.deliveries.filter(d => d.recipient_run?.run_id === selectedId.value || d.feedback?.run?.run_id === selectedId.value))

watch(() => props.state.run?.run_id, id => {
  // Keep an explicit reading selection when a new run starts.
  if (!selectedId.value && id) selectedId.value = id
}, { immediate: true })
watch(selectedId, async () => {
  following.value = true
  unread.value = false
  await nextTick()
  toLatest()
})
function toLatest() {
  following.value = true
  unread.value = false
  if (viewport.value && props.expanded) viewport.value.scrollTop = viewport.value.scrollHeight
}
function onScroll() {
  const el = viewport.value
  if (!el || !props.expanded) return
  savedScrollTop = el.scrollTop
  following.value = el.scrollHeight - el.scrollTop - el.clientHeight < 48
  if (following.value) unread.value = false
}
function open(runId?: string) {
  if (runId && props.state.runs.some(r => r.run_id === runId)) selectedId.value = runId
  panel.value?.focus({ preventScroll: true })
}
watch(() => props.expanded, async expanded => {
  if (!expanded) return
  await nextTick()
  if (following.value) toLatest()
  else if (viewport.value) viewport.value.scrollTop = savedScrollTop
})
defineExpose({ open })
onMounted(() => {
  observer = new ResizeObserver(() => {
    if (!props.expanded) return
    if (following.value) toLatest()
    else unread.value = true
  })
  if (content.value) observer.observe(content.value)
})
onUnmounted(() => observer?.disconnect())
</script>

<template>
  <section ref="panel" class="researcher-console" :class="{ 'is-working': state.working, 'needs-attention': state.attention, 'terminal-single': role === 'single' }" tabindex="-1" :aria-label="`${title}专属终端`" :data-testid="role === 'team' ? 'researcher-console' : 'single-console'" @keydown.esc.stop="emit('close')">
    <header class="console-heading">
      <div class="console-identity"><span class="console-icon" aria-hidden="true">&gt;_</span><div><span class="console-eyebrow">{{ roleCode }}</span><h2>{{ title }}的终端</h2></div></div>
      <div class="console-actions"><span class="console-status" role="status"><span class="signal" aria-hidden="true"><i /><i /><i /></span>{{ state.label }}</span><button v-if="state.pending" class="console-button" @click="emit('approvals')">查看待处理审批（{{ state.pending }}）</button><button class="console-fold" aria-label="收起终端" title="收起终端 · Esc" @click="emit('close')"><span aria-hidden="true">⌃</span></button></div>
    </header>
    <div class="console-toolbar">
      <label :for="`${role}-run`">任务记录</label>
      <select :id="`${role}-run`" v-model="selectedId" :disabled="!state.runs.length">
        <option v-if="!state.runs.length" value="">暂无任务</option>
        <option v-if="selectedId && !selected" :value="selectedId">{{ selectedId.slice(0, 8) }} · 较早任务</option>
        <option v-for="run in state.runs" :key="run.run_id" :value="run.run_id">{{ new Date(run.created_at).toLocaleString('zh-CN') }} · {{ linkLabel(run.status) }} · {{ run.run_id.slice(0, 8) }}</option>
      </select>
      <button v-if="!isCurrent && state.run" class="console-button" @click="selectedId = state.run.run_id">查看当前任务</button>
      <button v-if="selectedId" class="console-button" @click="emit('inspect', selectedId)">成果与产物 ↗</button>
    </div>
    <div v-if="handoffs.length" class="console-handoffs"><span>本轮任务来源</span><button v-for="d in handoffs" :key="d.message_id" class="console-button" @click="emit('delivery', d.message_id)">{{ d.feedback?.run?.run_id === selectedId ? '核查补正' : '承接交付' }} · {{ d.message_id.slice(0, 8) }} ↗</button></div>
    <p v-if="stale" class="console-notice">连接正在恢复，以下保留最近记录；任务是否继续以同步后的状态为准。</p>
    <p v-else-if="history || !isCurrent" class="console-notice">正在阅读历史任务，新任务不会替换当前阅读内容。</p>
    <p v-if="state.pending" class="console-notice">{{ role === 'team' ? '部分操作等待人工确认；其他 Team 成员可能仍在执行。' : '当前跟进任务有操作等待人工确认。' }}</p>
    <p v-if="selectedLive?.needsArchive" class="console-notice">实时片段不完整，正在读取已保存记录。</p>
    <div ref="viewport" class="console-viewport" tabindex="0" :aria-label="`${title}输出内容`" @scroll="onScroll">
      <div ref="content">
        <RunDetailView v-if="selectedId" :key="selectedId" :run-id="selectedId" :live="selectedLive" :live-mode="true" :live-active="selectedActive" @archive-loaded="emit('archiveLoaded', $event)" />
        <div v-else class="console-empty"><span aria-hidden="true">▤</span><p>{{ title }}正在等待任务</p><small>本方运行的文字、可读思考与工具进度会显示在这里。</small></div>
      </div>
    </div>
    <footer class="console-footer"><span><i class="follow-dot" :class="{ following }" />{{ following ? '跟随最新输出' : '已暂停自动滚动' }}<span class="archive-hint"> · 实时内容以保存后的记录为准</span></span><button v-if="!following" class="console-button" @click="toLatest">{{ unread ? '有新内容 · ' : '' }}回到底部 ↓</button><span v-else class="console-shortcut">ESC 收起</span></footer>
  </section>
</template>

<style scoped src="../superLink/terminal.css"></style>
