<script setup lang="ts">
/**
 * Run detail / trajectory timeline replay (T3.5).
 *
 * Source of truth is ``GET /api/runs/{run_id}/trace`` which returns the merged
 * single- or multi-agent trajectory. Each record carries a ``t`` discriminator:
 *   - ``start``      run bootstrap (model, tool set, max_turns)
 *   - ``llm``        one model turn: assistant content + tool_calls + usage
 *   - ``result``     a tool call result (name, ok/error, short result, ms)
 *   - ``compaction`` context compaction notice
 *
 * We render them as a vertical timeline. Content is treated as untrusted (it is
 * agent/LLM output) so assistant text goes through the shared markdown sanitizer.
 */

import { computed, onUnmounted, ref, watch } from 'vue'

import { ApiError } from '@/api/client'
import { runs as runsApi } from '@/api'
import { renderMarkdown } from '@/utils/markdown'
import { redactDeep, redactSecrets } from '@/utils/redact'
import {
  initialResultChars,
  nextResultChars,
  resultView,
  thinkingLabel,
  thinkingView,
  type ThinkingView,
} from '@/utils/traceView'
import type { RunTraceRecord, TraceCompleteness } from '@/types'
import { useRunStreamStore } from '@/stores/runs'
import { isActiveRunStatus } from '@/utils/runStatus'
import {
  blockMemberLabel,
  shouldPollRunDetail,
  visibleBlocks,
  type LiveBlock,
  type RunLiveOutput,
} from '@/superLink/live'

const props = withDefaults(
  defineProps<{
    runId: string | null
    active?: boolean
    /** Ephemeral Super-link preview; absent keeps the normal-mode behaviour. */
    live?: RunLiveOutput | null
    /**
     * Explicit space-mode flag. An absent Boolean prop resolves to false in
     * Vue, so mode must never be inferred from `liveActive === undefined`.
     */
    liveMode?: boolean
    /** Only the Super-link drawer passes this; it owns polling and the final reload. */
    liveActive?: boolean
  }>(),
  { active: true, live: null, liveMode: false },
)
const emit = defineEmits<{ archiveLoaded: [runId: string] }>()

const runStream = useRunStreamStore()

const records = ref<RunTraceRecord[]>([])
const loading = ref(false)
const errorMsg = ref('')
/** F06: null until the server reports it — never assume "complete". */
const completeness = ref<TraceCompleteness | null>(null)
let loadVersion = 0
let refreshTimer: ReturnType<typeof setInterval> | null = null
const running = computed(() => runStream.runId === props.runId
  && isActiveRunStatus(runStream.status))
/** The global run store only describes this run in normal mode, not in a space. */
const globalRun = computed(() => !!props.runId && runStream.runId === props.runId)
/** In the drawer the parent's activity flag decides; otherwise keep T3.5 polling. */
const polling = computed(() => shouldPollRunDetail({
  liveMode: props.liveMode,
  liveActive: props.liveActive === true,
  globalRunning: running.value,
}))

const hasContent = computed(() => records.value.length > 0)
const liveBlocks = computed(() => visibleBlocks(props.live, records.value))

/** Live fragments grouped by member, preserving first-seen order. */
const liveGroups = computed(() => {
  const groups = new Map<string, { key: string; label: string; blocks: LiveBlock[] }>()
  for (const block of liveBlocks.value) {
    const key = `${block.agent_kind}|${block.agent_id}`
    let group = groups.get(key)
    if (!group) {
      group = { key, label: blockMemberLabel(block), blocks: [] }
      groups.set(key, group)
    }
    group.blocks.push(block)
  }
  return [...groups.values()]
})

function toolStateLabel(block: LiveBlock): string {
  const tool = block.tool
  if (!tool) return ''
  if (tool.state === 'started') return '执行中'
  if (tool.skipped) return '已跳过'
  return tool.ok === false ? '失败' : '完成'
}

/**
 * F06: an interrupted run must say so. A `partial` trace is still readable, so
 * this is a warning beside the records, not an error that replaces them.
 */
const completenessNotice = computed(() => {
  const c = completeness.value
  if (!c) return ''
  const partialSources = c.sources?.filter((source) => source.state !== 'complete') ?? []
  if (c.state === 'complete') {
    if (!partialSources.length) return ''
    return `主 Agent 已完成；${partialSources.length} 条成员/阶段轨迹不完整，已保留可读取部分`
  }
  if (polling.value) return '运行仍在进行中，轨迹会自动更新；尚未写入结束记录'
  if (c.state === 'unavailable') return c.reason || '没有可读的轨迹记录'
  return c.reason || '运行未正常结束，已保存的记录可能缺少最后一部分内容'
})

async function load() {
  const runId = props.runId
  const version = ++loadVersion
  if (!runId) {
    records.value = []
    completeness.value = null
    loading.value = false
    return
  }
  loading.value = true
  errorMsg.value = ''
  try {
    const res = await runsApi.trace(runId)
    if (version !== loadVersion || runId !== props.runId) return
    records.value = res.records
    completeness.value = res.completeness ?? null
    // Only release a terminal preview once polling has stopped (or a gap was
    // declared): a periodic poll that started before the terminal frame may
    // still lack the final turn, and dropping the live text for it would flash
    // a partial archive.
    if (!props.liveMode || props.liveActive === false || props.live?.needsArchive) {
      emit('archiveLoaded', runId)
    }
  } catch (err) {
    if (version !== loadVersion || runId !== props.runId) return
    if (err instanceof ApiError && err.status === 404) {
      errorMsg.value = '该运行不存在或无权限查看'
    } else {
      errorMsg.value = err instanceof ApiError ? err.message : '加载轨迹失败'
    }
    // Keep already readable space output on a transient archive failure.
    // Run changes clear the old records in the watcher before loading.
    if (!props.liveMode || (err instanceof ApiError && err.status === 404)) {
      records.value = []
      completeness.value = null
    }
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

// How many characters of each tool result the reader has unlocked. Keyed by
// record index, reset on every (re)load so a previous run's expansion state
// never leaks into the next one (F05: reading is progressive, not lossy).
const revealed = ref<Record<number, number>>({})

// The same component survives follow-up turns and tab switches. Refresh on
// terminal status too: a snapshot read during execution is not the final trace.
// In the Super-link drawer `liveActive` replaces the global run status as the
// polling switch; its true→false edge means the run settled, so reload once
// immediately and let the archived trace replace every live fragment.
watch(
  [() => props.runId, () => props.active, () => runStream.status, () => props.liveActive],
  ([id, active, , liveActiveValue], previous) => {
    ++loadVersion
    if (refreshTimer !== null) clearInterval(refreshTimer)
    refreshTimer = null
    loading.value = false
    if (id !== previous?.[0]) {
      revealed.value = {}
      completeness.value = null
      records.value = []
      errorMsg.value = ''
    }
    if (!id || !active) return
    const settled = previous !== undefined && previous[3] === true && liveActiveValue === false
    void load()
    if (settled) return
    if (polling.value) {
      refreshTimer = setInterval(() => {
        if (!loading.value) void load()
      }, 3000)
    }
  },
  { immediate: true },
)

// A preview gap is repaired from the archive; fetch saved turns again so the
// remaining live fragments are filtered against the latest records.
watch(
  () => props.live?.needsArchive ?? false,
  (needs) => {
    if (needs && props.runId && props.active && !loading.value) void load()
  },
)

onUnmounted(() => {
  ++loadVersion
  if (refreshTimer !== null) clearInterval(refreshTimer)
})

function kindLabel(t: string): string {
  switch (t) {
    case 'start':
      return '运行开始'
    case 'llm':
      return `第 ${(records.value.find((r) => r.t === 'llm')?.turn ?? '?')} 轮 · 模型`
    case 'result':
      return '工具结果'
    case 'compaction':
      return '上下文压缩'
    default:
      return t
  }
}

/** Human-readable owner of a replay record (T05 multi-agent refresh). */
function agentLabel(rec: RunTraceRecord): string {
  if (rec.agent_kind === 'subagent') return `成员 · ${rec.agent_id || '未知'}`
  if (rec.agent_kind === 'coordinator') {
    return rec.trajectory_source === 'main_planning' ? '主 Agent · 规划' : '主 Agent'
  }
  if (rec.agent_kind === 'single') return '单 Agent'
  return ''
}

function renderContent(c: string | null | undefined): string {
  if (!c) return ''
  return renderMarkdown(c)
}

/**
 * Tool results are rendered as text, not markdown, so they do not pass through
 * ``renderMarkdown``'s redaction — a ``read_file`` of an env file would
 * otherwise print its secrets verbatim. Redact deeply (results can be objects)
 * before stringifying.
 *
 * Truncation is now *progressive* rather than a silent 300-char cut: the first
 * slice is a preview and each further slice is explicit, so an error that begins
 * at char 301 stays reachable (F05).
 */
function resultText(rec: RunTraceRecord): string {
  if (rec.result == null) return ''
  const safe = redactDeep(rec.result)
  return typeof safe === 'string' ? safe : JSON.stringify(safe)
}

function shownChars(i: number): number {
  return revealed.value[i] ?? initialResultChars()
}

function viewOf(rec: RunTraceRecord, i: number) {
  return resultView(resultText(rec), shownChars(i))
}

/** Unlock the next slice of one result. A button, so it is keyboard-reachable. */
function readMore(i: number): void {
  revealed.value[i] = nextResultChars(shownChars(i))
}

/**
 * Reasoning is shown only when it is prose. A turn with nothing recorded — or
 * one whose only reasoning is an encrypted/signed native block — gets an
 * explicit note instead of a fabricated explanation (F05).
 */
function thinkingOf(rec: RunTraceRecord): ThinkingView {
  return thinkingView({ thinking: rec.thinking, thinking_blocks: rec.thinking_blocks })
}

/** Readable reasoning text, or null when there is none to show. */
function thinkingText(rec: RunTraceRecord): string | null {
  const view = thinkingOf(rec)
  return view.state === 'visible' ? view.text : null
}

/** Note shown in place of reasoning when it is absent, empty or restricted. */
function thinkingNote(rec: RunTraceRecord): string {
  return thinkingLabel(thinkingOf(rec))
}

defineExpose({ load })
</script>

<template>
  <div class="run-detail">
    <el-alert
      v-if="errorMsg"
      :title="errorMsg"
      type="error"
      show-icon
      :closable="false"
    />
    <el-button v-if="errorMsg && liveMode" :loading="loading" @click="load">
      重试加载归档
    </el-button>

    <!--
      F06: completeness sits beside the records, not in place of them — a
      partial trace is still readable and must stay readable.
    -->
    <el-alert
      v-if="completenessNotice"
      :title="completenessNotice"
      type="warning"
      show-icon
      :closable="false"
    />

    <!--
      §6.4 P2：本次运行的工作目录（outputs/inputs 落点）+ 失败原因。
      Kept OUT of the v-if/else chain below: chaining it made the timeline the
      `v-else` branch, so any finished run (reconcile fills runDir) rendered the
      meta box *instead of* its records. Found by the F05 browser validation.
    -->
    <div v-if="globalRun && (runStream.runDir || runStream.errorMessage)" class="run-detail__meta">
      <div v-if="runStream.runDir" class="run-detail__meta-row">
        <span class="run-detail__meta-label">运行目录</span>
        <code class="run-detail__meta-value">{{ runStream.runDir }}</code>
      </div>
      <div v-if="runStream.errorMessage" class="run-detail__meta-row run-detail__meta-error">
        <span class="run-detail__meta-label">失败原因</span>
        <span class="run-detail__meta-value">{{ runStream.errorMessage }}</span>
      </div>
    </div>

    <!--
      SSE-T05: ephemeral preview, always shown above the saved timeline. It is
      display-only and disappears once the archive contains the same turn.
    -->
    <section v-if="liveBlocks.length" class="live-output" aria-label="实时输出（未保存）">
      <header class="live-output__head">
        <span class="live-output__title">实时输出（未保存）</span>
        <span class="live-output__hint">运行结束后以归档记录为准</span>
      </header>
      <p v-if="live?.needsArchive" class="live-output__notice">
        部分片段缺失，正在以归档内容校正
      </p>
      <section v-for="group in liveGroups" :key="group.key" class="live-group">
        <div class="live-group__member">{{ group.label }}</div>
        <div
          v-for="block in group.blocks"
          :key="block.key"
          class="live-block"
          :class="`live-block--${block.kind}`"
        >
          <template v-if="block.kind === 'content'">
            <div class="tl-content" v-html="renderContent(block.text)" />
            <span v-if="block.truncated" class="live-truncated">内容过长，仅显示已接收部分</span>
          </template>
          <template v-else-if="block.kind === 'thinking'">
            <details class="tl-thinking">
              <summary class="tl-thinking__summary">模型推理 / 说明</summary>
              <pre class="tl-thinking__body">{{ block.text }}</pre>
            </details>
            <span v-if="block.truncated" class="live-truncated">内容过长，仅显示已接收部分</span>
          </template>
          <div v-else-if="block.kind === 'tool' && block.tool" class="live-tool">
            <code>{{ block.tool.name || '工具' }}</code>
            <el-tag
              size="small"
              :type="block.tool.state === 'started' ? 'info' : block.tool.ok === false ? 'danger' : 'success'"
            >{{ toolStateLabel(block) }}</el-tag>
            <span v-if="block.tool.ms != null" class="tl-meta">{{ block.tool.ms }}ms</span>
            <span v-if="block.tool.detail" class="live-tool__detail">{{ block.tool.detail }}</span>
          </div>
          <p v-else-if="block.kind === 'notice'" class="live-output__notice">{{ block.text }}</p>
        </div>
      </section>
    </section>

    <el-empty
      v-if="!loading && !hasContent && !liveBlocks.length"
      description="暂无轨迹记录（运行可能尚未产生输出）"
    />

    <div v-if="hasContent" v-loading="loading" class="timeline">
      <div v-for="(rec, i) in records" :key="i" class="tl-item" :class="`tl-${rec.t}`">
        <div class="tl-dot" />
        <div class="tl-body">
          <div v-if="agentLabel(rec)" class="tl-source">{{ agentLabel(rec) }}</div>
          <!-- start -->
          <template v-if="rec.t === 'start'">
            <div class="tl-head">
              <span class="tl-kind">运行开始</span>
              <span v-if="rec.model_name" class="tl-meta">模型：{{ rec.model_name }}</span>
            </div>
            <div v-if="rec.tool_names?.length" class="tl-tools">
              工具集：{{ rec.tool_names.join('、') }}
            </div>
            <div v-if="rec.max_turns" class="tl-meta">最大轮次：{{ rec.max_turns }}</div>
          </template>

          <!-- llm turn -->
          <template v-else-if="rec.t === 'llm'">
            <div class="tl-head">
              <span class="tl-kind">第 {{ rec.turn ?? '?' }} 轮 · 模型</span>
            </div>
            <div
              v-if="rec.content"
              class="tl-content bubble-assistant"
              v-html="renderContent(rec.content)"
            />
            <!--
              F05: the model's visible reasoning, collapsed by default (it can be
              long) and rendered as text — never as markdown, so it cannot inject
              markup. A turn without readable reasoning states why instead of
              showing an empty box.
            -->
            <details v-if="thinkingText(rec)" class="tl-thinking">
              <summary class="tl-thinking__summary">模型推理 / 说明</summary>
              <pre class="tl-thinking__body">{{ thinkingText(rec) }}</pre>
            </details>
            <div v-else class="tl-thinking-none">{{ thinkingNote(rec) }}</div>
            <div v-if="rec.tool_calls?.length" class="tl-toolcalls">
              <div v-for="(tc, j) in rec.tool_calls" :key="j" class="tl-toolcall">
                <code>{{ redactSecrets(tc.name ?? '') }}</code>
                <span v-if="tc.args" class="tl-args">{{ JSON.stringify(redactDeep(tc.args)) }}</span>
              </div>
            </div>
            <div v-if="rec.usage" class="tl-usage">
              tokens：prompt {{ rec.usage.prompt_tokens ?? 0 }} ·
              completion {{ rec.usage.completion_tokens ?? 0 }}
              <template v-if="rec.usage.cache_read_tokens != null">
                · cache_read {{ rec.usage.cache_read_tokens }}
              </template>
              <template v-if="rec.usage.cache_write_tokens != null">
                · cache_write {{ rec.usage.cache_write_tokens }}
              </template>
            </div>
          </template>

          <!-- result -->
          <template v-else-if="rec.t === 'result'">
            <div class="tl-head">
              <span class="tl-kind">工具结果</span>
              <el-tag
                v-if="rec.error === false"
                size="small"
                type="success"
              >成功</el-tag>
              <el-tag v-else-if="rec.error === true" size="small" type="danger">失败</el-tag>
              <span class="tl-meta">{{ rec.name }}</span>
              <span v-if="rec.ms != null" class="tl-meta">{{ rec.ms }}ms</span>
            </div>
            <!--
              F05: results keep a short preview, but the tail is never dropped
              silently — "继续读取" unlocks the next bounded slice so a failure
              message past char 300 stays reachable.
            -->
            <template v-if="rec.result != null">
              <pre class="tl-result">{{ viewOf(rec, i).visible }}</pre>
              <button
                v-if="viewOf(rec, i).hasMore"
                type="button"
                class="tl-result__more"
                @click="readMore(i)"
              >
                继续读取（还有 {{ viewOf(rec, i).hidden }} 字符，共
                {{ viewOf(rec, i).total }} 字符）
              </button>
            </template>
          </template>

          <!-- compaction / unknown -->
          <template v-else>
            <div class="tl-head">
              <span class="tl-kind">{{ kindLabel(rec.t) }}</span>
            </div>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.run-detail {
  height: 100%;
}

.run-detail__meta {
  margin-bottom: 12px;
  padding: 8px 12px;
  border: 1px solid var(--el-border-color);
  border-radius: 6px;
  background: var(--el-fill-color-light);
  font-size: 13px;
}

.run-detail__meta-row {
  display: flex;
  gap: 8px;
  align-items: baseline;
  word-break: break-all;
}

.run-detail__meta-label {
  flex: 0 0 auto;
  color: var(--el-text-color-secondary);
}

.run-detail__meta-value {
  font-family: var(--el-font-family-mono, monospace);
}

.run-detail__meta-error .run-detail__meta-value {
  color: var(--el-color-danger);
}

/* SSE-T05: unsaved preview blocks, visually distinct from the archived timeline. */
.live-output {
  margin-bottom: 16px;
  padding: 10px 12px;
  border: 1px dashed var(--el-color-primary-light-5);
  border-radius: 8px;
  background: var(--el-color-primary-light-9);
}

.live-output__head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  flex-wrap: wrap;
}

.live-output__title {
  font-weight: 600;
  font-size: 13px;
}

.live-output__hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.live-output__notice {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--el-color-warning);
}

.live-group {
  margin-top: 8px;
}

.live-group__member {
  display: inline-block;
  margin-bottom: 4px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--el-fill-color);
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.live-block {
  margin-top: 6px;
}

.live-tool {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}

.live-tool code {
  background: var(--el-fill-color);
  padding: 1px 5px;
  border-radius: 4px;
}

.live-tool__detail {
  color: var(--el-text-color-secondary);
  word-break: break-all;
}

.live-truncated {
  display: block;
  margin-top: 2px;
  font-size: 11px;
  color: var(--el-text-color-placeholder);
}

.timeline {
  position: relative;
  padding-left: 18px;
  max-height: 70vh;
  overflow-y: auto;
}

.timeline::before {
  content: '';
  position: absolute;
  left: 5px;
  top: 4px;
  bottom: 4px;
  width: 2px;
  background: var(--el-border-color);
}

.tl-item {
  position: relative;
  margin-bottom: 16px;
}

.tl-dot {
  position: absolute;
  left: -18px;
  top: 4px;
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--el-color-primary);
}

.tl-result ~ .tl-dot,
.tl-llm .tl-dot {
  background: var(--el-color-info);
}

.tl-start .tl-dot {
  background: var(--el-color-success);
}

.tl-compaction .tl-dot {
  background: var(--el-color-warning);
}

.tl-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}

.tl-source {
  display: inline-block;
  margin-bottom: 4px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--el-fill-color);
  color: var(--el-text-color-secondary);
  font-size: 11px;
}

.tl-kind {
  font-weight: 600;
  font-size: 13px;
}

.tl-meta {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.tl-content {
  font-size: 13px;
  line-height: 1.6;
}

.tl-content :deep(pre) {
  background: var(--code-bg);
  color: var(--code-text);
  padding: 8px;
  border-radius: 6px;
  overflow-x: auto;
}

.tl-tools,
.tl-usage {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  margin-top: 2px;
}

.tl-toolcalls {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin-top: 4px;
}

.tl-toolcall {
  font-size: 12px;
}

.tl-toolcall code {
  background: var(--el-fill-color);
  padding: 1px 5px;
  border-radius: 4px;
  margin-right: 6px;
}

.tl-args {
  color: var(--el-text-color-secondary);
  word-break: break-all;
}

/* F05: collapsible reasoning. <details>/<summary> gives keyboard support and
   focus for free; long reasoning is collapsed by default. */
.tl-thinking {
  margin-top: 4px;
  font-size: 12px;
}

.tl-thinking__summary {
  cursor: pointer;
  color: var(--el-text-color-secondary);
  user-select: none;
}

.tl-thinking__summary:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}

.tl-thinking__body {
  margin: 4px 0 0;
  padding: 8px;
  background: var(--el-fill-color-light);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 240px;
  overflow-y: auto;
}

.tl-thinking-none {
  margin-top: 4px;
  font-size: 12px;
  color: var(--el-text-color-placeholder);
}

/* F05: the "read more" control for truncated tool results. */
.tl-result__more {
  margin-top: 4px;
  padding: 2px 8px;
  font-size: 12px;
  color: var(--el-color-primary);
  background: transparent;
  border: 1px solid var(--el-border-color);
  border-radius: 4px;
  cursor: pointer;
}

.tl-result__more:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: 2px;
}

.tl-result {
  background: var(--el-fill-color-light);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px;
  padding: 8px;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
  margin: 4px 0 0;
  max-height: 200px;
  overflow-y: auto;
}
</style>
