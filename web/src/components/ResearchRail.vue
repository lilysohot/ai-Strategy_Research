<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import { ApiError } from '@/api/client'
import { WORKSPACE_NAV_ITEMS, type WorkspaceArea } from '@/business-ui'
import { useAuthStore } from '@/stores/auth'
import { useSessionsStore } from '@/stores/sessions'
import ThemeToggle from '@/components/ThemeToggle.vue'

const props = withDefaults(defineProps<{
  activeArea?: WorkspaceArea
  beforeLeave?: () => boolean
}>(), { activeArea: 'research' })

const emit = defineEmits<{
  selected: []
  created: []
  navigate: [area: WorkspaceArea]
}>()

const auth = useAuthStore()
const router = useRouter()
const sessions = useSessionsStore()

const creating = ref(false)
const filter = ref('')
const listElement = ref<HTMLElement | null>(null)

async function loadMore(): Promise<void> {
  try {
    await sessions.loadMoreSessions()
  } catch {
    // Keep existing rows visible; the list footer offers an explicit retry.
  }
}

function onListScroll(): void {
  const el = listElement.value
  // Local filtering can shrink the list to nothing. Do not automatically
  // download the entire history just because the filtered list is short.
  if (!el || filter.value.trim() || sessions.moreSessionsError
    || sessions.loadingList || sessions.loadingMoreSessions || !sessions.hasMoreSessions) return
  if (el.scrollHeight - el.scrollTop - el.clientHeight <= 160) void loadMore()
}

watch([listElement, () => sessions.list.length, () => sessions.loadingList, filter],
  onListScroll, { flush: 'post' })

const visibleSessions = computed(() => {
  const q = filter.value.trim().toLowerCase()
  if (!q) return sessions.list
  return sessions.list.filter((s) => (s.title || '未命名研究').toLowerCase().includes(q))
})

function formatDate(value: string | null): string {
  if (!value) return '暂无活动'
  return value.slice(0, 10)
}

async function onNew(): Promise<void> {
  if (creating.value) return
  if (props.beforeLeave && !props.beforeLeave()) return
  creating.value = true
  try {
    const created = await sessions.create()
    await sessions.select(created.id)
    ElMessage.success('已新建研究')
    emit('created')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '新建研究失败')
  } finally {
    creating.value = false
  }
}

async function onSelect(id: string): Promise<void> {
  // Selecting the active research also navigates away from the business page.
  if (props.beforeLeave && !props.beforeLeave()) return
  try {
    await sessions.select(id)
    emit('selected')
  } catch (err) {
    const msg =
      err instanceof ApiError && err.status === 404
        ? '研究不可用'
        : err instanceof Error
          ? err.message
          : '打开研究失败'
    ElMessage.error(msg)
  }
}

async function onDelete(id: string, title: string | null): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `确定移除研究「${title || '未命名研究'}」？此操作会在当前视图移除研究。`,
      '移除研究',
      { type: 'warning', confirmButtonText: '移除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }

  if (id === sessions.activeId && props.beforeLeave && !props.beforeLeave()) return
  try {
    await sessions.remove(id)
    ElMessage.success('已移除研究')
  } catch (err) {
    const msg =
      err instanceof ApiError && err.status === 404
        ? '研究不可用'
        : err instanceof Error
          ? err.message
          : '移除失败'
    ElMessage.error(msg)
  }
}

async function goModels(): Promise<void> {
  await router.push({ name: 'models' })
}

async function onLogout(): Promise<void> {
  if (props.beforeLeave && !props.beforeLeave()) return
  await auth.logout()
  await router.push({ name: 'login' })
}

onMounted(async () => {
  try {
    await sessions.loadList()
  } catch {
    ElMessage.error(sessions.error ?? '加载研究列表失败')
  }
})
</script>

<template>
  <aside class="research-rail" aria-label="研究导航">
    <header class="rail-head">
      <div>
        <div class="brand">投研 Agent</div>
        <div class="brand-sub">研究工作台</div>
      </div>
      <el-button
        type="primary"
        size="small"
        :loading="creating"
        data-testid="new-session"
        @click="onNew"
      >
        新建研究
      </el-button>
    </header>

    <nav class="workspace-nav" aria-label="工作台功能">
      <RouterLink class="workspace-nav__item" :to="{ name: 'super-link' }" style="text-decoration: none">
        <span class="workspace-nav__copy"><strong>Super-link</strong><small>独立协作空间</small></span>
        <span aria-hidden="true">↗</span>
      </RouterLink>
      <button
        v-for="item in WORKSPACE_NAV_ITEMS"
        :key="item.id"
        type="button"
        class="workspace-nav__item"
        :class="{ active: activeArea === item.id }"
        @click="emit('navigate', item.id)"
      >
        <span class="workspace-nav__copy">
          <strong>{{ item.label }}</strong>
          <small>{{ item.caption }}</small>
        </span>
        <span v-if="item.count" class="workspace-nav__count">{{ item.count }}</span>
      </button>
    </nav>

    <div class="rail-search">
      <el-input
        v-model="filter"
        size="small"
        clearable
        placeholder="筛选已加载研究"
        data-testid="session-filter"
      />
    </div>

    <el-alert
      v-if="sessions.error"
      :title="sessions.error"
      type="error"
      show-icon
      :closable="false"
      class="rail-error"
    />

    <div class="rail-section">
      <span>最近</span>
      <span class="rail-counts">
        <span v-if="sessions.unreadCount" class="unread-count" role="status" aria-live="polite"
          data-testid="unread-count">{{ sessions.unreadCount }} 个未读</span>
        <span>{{ visibleSessions.length }}<template v-if="sessions.hasMoreSessions"> / {{ sessions.totalSessions }}</template></span>
      </span>
    </div>

    <div v-if="sessions.loadingList && !sessions.list.length" class="rail-loading">加载中...</div>
    <nav v-else ref="listElement" class="research-list" aria-label="研究列表"
      :aria-busy="sessions.loadingMoreSessions" @scroll.passive="onListScroll">
      <button
        v-for="s in visibleSessions"
        :key="s.id"
        type="button"
        class="research-item"
        :class="{ active: s.id === sessions.activeId }"
        data-testid="session-item"
        @click="onSelect(s.id)"
      >
        <span class="item-heading">
          <span class="item-title" :title="s.title ?? undefined">{{ s.title || '未命名研究' }}</span>
          <span v-if="sessions.isUnread(s.id)" class="item-unread"
            title="回答已完成，点击查看" aria-label="回答已完成，未读"
            data-testid="session-unread"></span>
        </span>
        <span class="item-meta">
          {{ s.turn_count ?? 0 }} 条 · {{ formatDate(s.updated_at || s.created_at) }}
        </span>
        <el-button
          class="item-delete"
          text
          size="small"
          type="danger"
          data-testid="delete-session"
          @click.stop="onDelete(s.id, s.title)"
        >
          移除
        </el-button>
      </button>
      <div v-if="!visibleSessions.length" class="rail-empty">
        {{ filter ? '没有匹配的已加载研究' : '还没有研究' }}
      </div>
      <div v-if="sessions.hasMoreSessions" class="rail-pagination">
        <p v-if="sessions.moreSessionsError" role="alert">{{ sessions.moreSessionsError }}</p>
        <el-button text size="small" :loading="sessions.loadingMoreSessions"
          :disabled="sessions.loadingList" data-testid="load-more-sessions" @click="loadMore">
          {{ sessions.loadingMoreSessions ? '加载中...' : sessions.moreSessionsError ? '加载失败，点击重试' : '加载更多研究' }}
        </el-button>
      </div>
      <div v-else-if="sessions.list.length" class="rail-pagination">已加载全部研究</div>
    </nav>

    <footer class="rail-account">
      <el-dropdown trigger="click">
        <button type="button" class="account-button">
          <span class="account-avatar">{{ auth.user?.username?.slice(0, 1).toUpperCase() || 'U' }}</span>
          <span class="account-text">
            <span>{{ auth.user?.username || '账户' }}</span>
            <small>模型与连接</small>
          </span>
        </button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item @click="goModels">模型与连接</el-dropdown-item>
            <el-dropdown-item divided @click="onLogout">退出</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <ThemeToggle icon-only />
    </footer>
  </aside>
</template>

<style scoped>
.research-rail {
  width: 252px;
  min-width: 252px;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg-rail);
  border-right: 1px solid var(--line);
  color: var(--text);
}

.rail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 18px 14px 14px;
  border-bottom: 1px solid var(--line);
}

.brand {
  font-weight: 700;
  letter-spacing: 0;
}

.brand-sub,
.rail-section,
.item-meta,
.rail-empty,
.rail-loading,
.account-text small {
  color: var(--muted);
  font-size: 12px;
}

.rail-search {
  padding: 12px 14px 8px;
}

.workspace-nav {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 8px;
  border-bottom: 1px solid var(--line);
}

.workspace-nav__item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  text-align: left;
  cursor: pointer;
}

.workspace-nav__item:hover {
  background: var(--surface-hover);
  color: var(--text);
}

.workspace-nav__item.active {
  border-color: color-mix(in srgb, var(--accent) 42%, transparent);
  background: color-mix(in srgb, var(--accent) 9%, transparent);
  color: var(--text);
}

.workspace-nav__copy {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.workspace-nav__copy strong {
  font-size: 13px;
  font-weight: 650;
}

.workspace-nav__copy small {
  overflow: hidden;
  color: var(--quiet);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workspace-nav__count {
  display: grid;
  place-items: center;
  min-width: 20px;
  height: 20px;
  border-radius: 10px;
  background: var(--accent);
  color: var(--accent-text);
  font-size: 11px;
  font-weight: 700;
}

.rail-error {
  margin: 8px 14px;
}

.rail-section {
  display: flex;
  justify-content: space-between;
  padding: 8px 14px;
}

.research-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0 8px 12px;
}

.research-item {
  position: relative;
  display: flex;
  flex-direction: column;
  width: 100%;
  min-height: 68px;
  gap: 4px;
  padding: 10px 36px 10px 10px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.research-item:hover {
  background: var(--surface-hover);
}

.research-item.active {
  border-color: color-mix(in srgb, var(--accent) 60%, transparent);
  background: color-mix(in srgb, var(--accent) 13%, transparent);
}

.item-title {
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 600;
}

.item-heading {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
}

.item-unread {
  flex-shrink: 0;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--accent);
}

.rail-counts {
  display: flex;
  align-items: center;
  gap: 8px;
}

.unread-count {
  color: var(--accent);
}

.item-delete {
  position: absolute;
  right: 4px;
  top: 8px;
  opacity: 0;
}

.research-item:hover .item-delete,
.research-item:focus-visible .item-delete {
  opacity: 1;
}

.rail-empty,
.rail-loading,
.rail-pagination {
  padding: 24px 12px;
  text-align: center;
}

.rail-pagination {
  color: var(--muted);
  font-size: 12px;
  padding: 12px;
}

.rail-pagination p {
  margin: 0 0 6px;
}

.rail-account {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px;
  border-top: 1px solid var(--line);
}

.rail-account :deep(.el-dropdown) {
  min-width: 0;
  flex: 1;
}

.account-button {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--bg-raised);
  color: var(--text);
  cursor: pointer;
}

.account-avatar {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: var(--accent);
  color: var(--accent-text);
  font-weight: 700;
}

.account-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  text-align: left;
}

.account-text span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 1279px) {
  .research-rail {
    width: 232px;
    min-width: 232px;
  }
}
</style>
