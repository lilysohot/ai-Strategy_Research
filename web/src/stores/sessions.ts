/**
 * Sessions store (T3.3): owns the conversation list and which session is active.
 *
 * A session is just a title + an ordered list of turns (user/assistant messages).
 * The store refreshes list metadata and loads turns for the active session;
 * the live run stream lives in ``runStream`` (T3.1), so this store never holds a
 * fetch handle — it only fetches list/turns and mutates the list optimistically.
 *
 * Setup-store syntax so the plain (non-reactive) ``sessionsApi`` calls stay out of
 * the reactivity proxy; only the ref state is watched by components.
 */

import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'

import { ApiError } from '../api/client'
import { sessions as sessionsApi } from '../api'
import type { Session, Turn } from '../types'
import { useAuthStore } from './auth'

/**
 * Page sizes. Turns come back newest-last, so the first page is the end of the
 * conversation — the part the user came back for — and older pages are fetched
 * on demand instead of on every load.
 */
const SESSION_PAGE_SIZE = 50
const TURN_PAGE_SIZE = 100

export const useSessionsStore = defineStore('sessions', () => {
  const auth = useAuthStore()
  const readThrough = ref<Record<string, number>>({})
  const readStorageKey = computed(() => `frontier-agent.readReplies:${auth.user?.id ?? 'anon'}`)

  function restoreReadState(): void {
    try {
      const stored: unknown = JSON.parse(localStorage.getItem(readStorageKey.value) ?? '{}')
      readThrough.value = stored && typeof stored === 'object' && !Array.isArray(stored)
        ? Object.fromEntries(Object.entries(stored).filter(
          ([, seq]) => Number.isSafeInteger(seq) && seq >= 0,
        )) : {}
    } catch {
      readThrough.value = {}
    }
  }
  watch(readStorageKey, restoreReadState, { immediate: true })

  function saveReadState(): void {
    try {
      localStorage.setItem(readStorageKey.value, JSON.stringify(readThrough.value))
    } catch {
      // Blocked storage still allows unread notifications for this visit.
    }
  }

  // Establish a baseline on first encounter so existing history is not all unread.
  function initializeReadState(rows: Session[]): void {
    let changed = false
    for (const row of rows) {
      if (readThrough.value[row.id] !== undefined) continue
      readThrough.value[row.id] = row.last_completed_turn_seq ?? 0
      changed = true
    }
    if (changed) saveReadState()
  }

  function isUnread(id: string): boolean {
    const latest = list.value.find((row) => row.id === id)?.last_completed_turn_seq ?? 0
    return latest > (readThrough.value[id] ?? latest)
  }

  /** Only acknowledge a completed reply that has actually loaded into the view. */
  function markVisibleTurnsRead(): void {
    const id = activeId.value
    const seq = activeSession.value?.last_completed_turn_seq ?? 0
    if (!id || !isUnread(id) || !activeTurns.value.some(
      (turn) => turn.role === 'assistant' && turn.seq === seq,
    )) return
    readThrough.value[id] = seq
    saveReadState()
  }

  const list = ref<Session[]>([])
  const activeId = ref<string | null>(null)
  const activeTurns = ref<Turn[]>([])
  const loadingList = ref(false)
  const loadingMoreSessions = ref(false)
  const hasMoreSessions = ref(false)
  const totalSessions = ref(0)
  const moreSessionsError = ref<string | null>(null)
  const loadingTurns = ref(false)
  /** Whether older turns exist beyond what ``activeTurns`` currently holds. */
  const hasMoreTurns = ref(false)
  const loadingOlder = ref(false)
  const error = ref<string | null>(null)
  /** Reads of the thread currently in flight — see ``loadTurns``. */
  let turnsRequests = 0

  const activeSession = computed(() =>
    list.value.find((s) => s.id === activeId.value) ?? null,
  )
  const unreadCount = computed(() => list.value.filter((row) => isUnread(row.id)).length)
  let listRequest: Promise<void> | null = null
  let listGeneration = 0
  let listRevision = 0
  // Count server rows consumed, not deduplicated rows displayed.
  let nextSessionOffset = 0

  function loadList(silent = false): Promise<void> {
    return requestList(false, silent)
  }

  async function loadMoreSessions(): Promise<void> {
    const generation = listGeneration
    // A scroll during background refresh still needs the next page once that
    // refresh establishes the new offset. Concurrent scrolls share that page.
    if (listRequest && !loadingMoreSessions.value) await listRequest
    if (generation !== listGeneration || !hasMoreSessions.value) return
    return requestList(true, false)
  }

  function requestList(append: boolean, silent: boolean): Promise<void> {
    // Polling and pagination share a lock so an older refresh cannot truncate
    // a newly appended page, and repeated scroll events cannot request it twice.
    if (listRequest) return listRequest
    const request = fetchList(append, silent).finally(() => {
      if (listRequest === request) listRequest = null
    })
    listRequest = request
    return request
  }

  async function fetchList(append: boolean, silent: boolean): Promise<void> {
    if (append) {
      loadingMoreSessions.value = true
      moreSessionsError.value = null
    } else if (!silent) {
      loadingList.value = true
      error.value = null
      moreSessionsError.value = null
    }
    const userId = auth.user?.id
    const generation = listGeneration
    const isCurrent = () => generation === listGeneration && auth.user?.id === userId
    try {
      // Refresh the loaded window in bounded pages (the API caps limit at 200).
      // Commit once so polling does not flash or temporarily remove old rows.
      while (isCurrent()) {
        const revision = listRevision
        const target = Math.max(SESSION_PAGE_SIZE, nextSessionOffset)
        let offset = append ? nextSessionOffset : 0
        const rows: Session[] = []
        let total = 0
        let hasMore = false
        do {
          const res = await sessionsApi.list({ limit: SESSION_PAGE_SIZE, offset })
          if (!isCurrent()) return
          rows.push(...res.sessions)
          offset += res.sessions.length
          total = res.total
          hasMore = res.has_more && res.sessions.length > 0
          if (revision !== listRevision) break
        } while (!append && hasMore && offset < target)
        // Creating/deleting during a request shifts offset pagination. Retry
        // against the new boundary instead of reviving or skipping a row.
        if (revision !== listRevision) continue
        initializeReadState(rows)
        const merged = new Map((append ? list.value : []).map(row => [row.id, row]))
        for (const row of rows) merged.set(row.id, row)
        list.value = [...merged.values()].sort((a, b) =>
          (b.updated_at ?? b.created_at ?? '').localeCompare(a.updated_at ?? a.created_at ?? ''))
        nextSessionOffset = offset
        totalSessions.value = total
        hasMoreSessions.value = hasMore
        return
      }
    } catch (err) {
      if (!isCurrent()) return
      if (append) moreSessionsError.value = err instanceof ApiError ? err.message : '加载更多研究失败'
      else if (!silent) error.value = err instanceof ApiError ? err.message : '加载会话列表失败'
      throw err
    } finally {
      if (isCurrent()) {
        loadingList.value = false
        loadingMoreSessions.value = false
      }
    }
  }

  async function select(id: string): Promise<void> {
    if (id === activeId.value) {
      if (isUnread(id)) await loadTurns(id)
      return
    }
    activeId.value = id
    activeTurns.value = []
    await loadTurns(id)
  }

  /** Refresh persisted title/count without changing the selected research. */
  async function refreshMetadata(id: string): Promise<void> {
    const updated = await sessionsApi.get(id)
    if (!list.value.some((session) => session.id === id)) return
    list.value = list.value.map((session) => session.id === id ? updated : session)
      .sort((a, b) => (b.updated_at ?? b.created_at ?? '').localeCompare(a.updated_at ?? a.created_at ?? ''))
  }

  /**
   * ``limit`` defaults to one page. Callers refreshing a conversation the user
   * has already paged through pass the current length instead, so a refresh
   * cannot quietly drop the older turns they scrolled up to read.
   *
   * A reply is only applied while ``id`` is still the active session: switching
   * research twice in quick succession can resolve the two turn requests out of
   * order, and the slower one would otherwise paint the research the user has
   * already left (or blank the one on screen) over the current thread.
   */
  async function loadTurns(id: string, limit: number = TURN_PAGE_SIZE): Promise<void> {
    turnsRequests += 1
    loadingTurns.value = true
    error.value = null
    try {
      const res = await sessionsApi.turns(id, { limit })
      if (activeId.value !== id) return
      activeTurns.value = res.turns
      hasMoreTurns.value = res.has_more
    } catch (err) {
      if (activeId.value !== id) return
      error.value = err instanceof ApiError ? err.message : '加载对话记录失败'
      throw err
    } finally {
      // Counted rather than cleared per call: a switch can leave two reads in
      // flight, and the flag must stay up until the last of them settles.
      turnsRequests -= 1
      if (turnsRequests === 0) loadingTurns.value = false
    }
  }

  /**
   * Fetch the page of turns older than the oldest one already held.
   *
   * Prepends instead of replacing: the caller is scrolling up through history,
   * so what is on screen has to stay exactly where it is.
   */
  async function loadOlderTurns(): Promise<void> {
    const id = activeId.value
    const oldest = activeTurns.value[0]?.seq
    if (!id || loadingOlder.value || !hasMoreTurns.value || oldest === undefined) return
    loadingOlder.value = true
    error.value = null
    try {
      const res = await sessionsApi.turns(id, {
        limit: TURN_PAGE_SIZE,
        before_seq: oldest,
      })
      // Same guard as ``loadTurns``: an older page for a session the user has
      // left must not be prepended to the thread now on screen.
      if (activeId.value !== id) return
      activeTurns.value = [...res.turns, ...activeTurns.value]
      hasMoreTurns.value = res.has_more
    } catch (err) {
      if (activeId.value !== id) return
      error.value = err instanceof ApiError ? err.message : '加载更早消息失败'
      throw err
    } finally {
      // Cleared unconditionally: this call is single-flight (a second one returns
      // early while ``loadingOlder`` is set), so a stale reply that skipped the
      // prepend must still release the flag or paging would wedge.
      loadingOlder.value = false
    }
  }

  /**
   * Create a session, optionally seeded with a first message. On success the new
   * session becomes active and its turns are loaded.
   */
  async function create(title?: string, firstMessage?: string): Promise<Session> {
    const created = await sessionsApi.create(title, firstMessage)
    listRevision += 1
    nextSessionOffset += 1
    totalSessions.value += 1
    initializeReadState([created])
    list.value = [created, ...list.value]
    activeId.value = created.id
    hasMoreTurns.value = false
    if (firstMessage) {
      activeTurns.value = [
        { seq: 1, role: 'user', content: firstMessage, run_id: null, created_at: null },
      ]
    } else {
      activeTurns.value = []
    }
    return created
  }

  /** Append a local turn immediately (before the server echoes it back). */
  function appendLocalTurn(turn: Turn): void {
    activeTurns.value = [...activeTurns.value, turn]
  }

  async function remove(id: string): Promise<void> {
    try {
      await sessionsApi.remove(id)
    } catch (err) {
      // A 404 means it was already gone; that's still a successful delete from the
      // user's point of view, so don't surface it.
      if (!(err instanceof ApiError && err.status === 404)) throw err
    }
    listRevision += 1
    if (list.value.some(s => s.id === id)) {
      nextSessionOffset = Math.max(0, nextSessionOffset - 1)
      totalSessions.value = Math.max(0, totalSessions.value - 1)
    }
    list.value = list.value.filter((s) => s.id !== id)
    delete readThrough.value[id]
    saveReadState()
    if (activeId.value === id) {
      activeId.value = null
      activeTurns.value = []
      hasMoreTurns.value = false
    }
  }

  function reset(): void {
    listGeneration += 1
    listRequest = null
    nextSessionOffset = 0
    loadingList.value = false
    loadingMoreSessions.value = false
    hasMoreSessions.value = false
    totalSessions.value = 0
    moreSessionsError.value = null
    list.value = []
    activeId.value = null
    activeTurns.value = []
    hasMoreTurns.value = false
    loadingOlder.value = false
    error.value = null
  }

  watch(() => auth.user?.id, reset)

  return {
    list,
    activeId,
    activeSession,
    activeTurns,
    loadingList,
    loadingMoreSessions,
    hasMoreSessions,
    totalSessions,
    moreSessionsError,
    loadingTurns,
    hasMoreTurns,
    loadingOlder,
    error,
    unreadCount,
    isUnread,
    markVisibleTurnsRead,
    readStorageKey,
    restoreReadState,
    loadList,
    loadMoreSessions,
    refreshMetadata,
    select,
    loadTurns,
    loadOlderTurns,
    create,
    appendLocalTurn,
    remove,
    reset,
  }
})
