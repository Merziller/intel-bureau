<script setup lang="ts">
/**
 * 资料与链接（/resources）· 新手 3 秒看懂的单一极简视图：
 * - 顶行左侧 5 个大白话分类 Tab（全部 / 网盘资源 / GitHub 开源 / 公众号与 X / 精品网站与文档）
 * - 顶行右侧严格 3 个清晰按钮（发到云盘工坊或对接云盘工坊 / 一键导出 / 更多工具）
 * - 次行轻量筛选（全部时间|今日新增 · 只看未处理|全部状态|已归档/已发 · 搜索 · 动态二级筛选 · 安静群授权胶囊）
 * - 卡片极简 3 行排版 + 右侧 2 个直观小按钮 + 右侧完整详情抽屉
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ApiError, request } from '@/api/client'
import type {
  ExportSafeGroupsDTO,
  GroupDTO,
  HandledState,
  LinkEnrichBatchResultDTO,
  LinkEnrichResultDTO,
  LinkLicenseNoticeDTO,
  LinksBackfillResultDTO,
  LinksCountsDTO,
  LinksExportFormat,
  LinksListDTO,
  LinksStatsDTO,
  Paged,
  PanCheckAndRelayResultDTO,
  PanImportSourcesResultDTO,
  PanWorkbenchStatusDTO,
  VaultLinkDTO,
  WindowBackfillJobDTO,
} from '@/api/types'
import { notify } from '@/stores/toast'
import { copyText } from '@/utils/clipboard'
import { saveBlob } from '@/utils/download'
import { fmtAgo, fmtCompact, fmtDateTime } from '@/utils/format'
import { safeUrl } from '@/utils/markdown'
import { PLATFORM } from '@/utils/meta'
import CopyButton from '@/components/ui/CopyButton.vue'
import Drawer from '@/components/ui/Drawer.vue'
import HudSwitch from '@/components/ui/HudSwitch.vue'
import Modal from '@/components/ui/Modal.vue'
import SegPicker from '@/components/ui/SegPicker.vue'
import Icon from '@/components/Icon.vue'
import ManualPasteModal from '@/components/resources/ManualPasteModal.vue'
import NdaExportGateModal from '@/components/resources/NdaExportGateModal.vue'
import PanQuickConnectModal from '@/components/resources/PanQuickConnectModal.vue'
import DemandRadarPanel from '@/components/resources/DemandRadarPanel.vue'
import {
  buildAttributionText,
  CORE_PAN_PROVIDERS,
  EXTENDED_PAN_PROVIDERS,
  formatSourceField,
  getArticleCard,
  getCardSummary,
  getChildCount,
  getChildLinks,
  getChildNetdiskCount,
  getGroupName,
  getQuote,
  getReadmeWarnings,
  getSiteProfile,
  getStars,
  hasWinPackage,
  isItemExportSafe,
  KIND_LABELS,
  licenseBadgeInfo,
  NETDISK_PROVIDERS,
  providerLabel,
  TARGET_PROVIDER_OPTIONS,
} from '@/components/resources/resourceMeta'

type PrimaryTab = 'all' | 'netdisk' | 'github' | 'articles' | 'sites' | 'leads'

const NDA_DISMISS_STORAGE_KEY = 'ib_nda_banner_dismissed_v1'

const route = useRoute()

// ── 分类与默认筛选（Q3 拍板默认值：全部时间 + 只看未处理） ──
const activeTab = ref<PrimaryTab>('all')
const sinceDaysStr = ref<'0' | '1'>('0')
const sinceDays = computed(() => Number(sinceDaysStr.value))
const handledFilter = ref<'new' | 'all' | 'handled'>('new')
const searchQ = ref('')
const providerFilter = ref('')
const licenseFilter = ref('')
const articleSubKind = ref<'all' | 'wechat_article' | 'x'>('all')
const siteSubKind = ref<string>('sites')
const leadSubKind = ref<'all' | 'manual_lead' | 'noise'>('all')

const loading = ref(false)
const items = ref<VaultLinkDTO[]>([])
const total = ref(0)
const counts = ref<LinksCountsDTO>({
  all: 0,
  netdisk: 0,
  github: 0,
  x: 0,
  wechat_article: 0,
  sites: 0,
  manual_lead: 0,
  noise: 0,
})
const pageOffset = ref(0)
const PAGE_LIMIT = 50
const selectedIds = ref<Set<number>>(new Set())

// ── 群导出授权状态与永久黄条修复 ──
const groupStatsLoaded = ref(false)
const authorizedGroupsCount = ref(0)
const unauthorizedGroupsCount = ref(0)
const ndaBannerDismissed = ref(localStorage.getItem(NDA_DISMISS_STORAGE_KEY) === '1')
const demandRadarOpen = ref(false)

const showNdaBanner = computed(
  () =>
    groupStatsLoaded.value
    && authorizedGroupsCount.value === 0
    && unauthorizedGroupsCount.value > 0
    && !ndaBannerDismissed.value,
)

function dismissNdaBanner(): void {
  ndaBannerDismissed.value = true
  try {
    localStorage.setItem(NDA_DISMISS_STORAGE_KEY, '1')
  } catch { /* ignore */ }
}

// ── 顶部右侧下拉菜单（一键导出 & 更多工具） ──
const exportMenuOpen = ref(false)
const toolsMenuOpen = ref(false)
const exportBusy = ref(false)
const markExportedAfter = ref(false)
const writeLocalManifest = ref(false)
const exportMenuRef = ref<HTMLElement | null>(null)
const toolsMenuRef = ref<HTMLElement | null>(null)

// ── 子弹窗 & 后台任务状态 ──
const pasteModalOpen = ref(false)
const ndaModalOpen = ref(false)
const quickConnectOpen = ref(false)
const windowBackfillOpen = ref(false)
const backfillingThree = ref(false)
const enrichBatchBusy = ref(false)
const enrichSingleBusyId = ref<number | null>(null)
const drawerCostNote = ref('')

// ── 云盘工坊连接器 ──
const panStatus = ref<PanWorkbenchStatusDTO>({
  ok: false,
  enabled: false,
  online: false,
  base_url: 'http://127.0.0.1:43120',
})
const connectorEnabled = computed(() => panStatus.value.enabled === true)

const panRelayOpen = ref(false)
const panRelayPreparing = ref(false)
const panRelayBusy = ref(false)
const panRelayDryOnly = ref(false)
const panRelayTargets = ref<string[]>([])
const panRelayPreviewItems = ref<VaultLinkDTO[]>([])
const panRelayExplicitIds = ref<number[] | null>(null)
const panRelayUseCurrentFilters = ref(false)
const panRelayResult = ref<PanCheckAndRelayResultDTO | null>(null)

const sourceImportOpen = ref(false)
const sourceImportProbing = ref(false)
const sourceImportCommitting = ref(false)
const sourceImportIds = ref<number[]>([])
const sourceImportData = ref<PanImportSourcesResultDTO | null>(null)

// ── 卡片内展开「内含 N 个网盘链接」 ──
const expandedChildCardIds = reactive(new Set<number>())
const loadingChildCardIds = reactive(new Set<number>())

// ── 右侧详情抽屉 ──
const drawerItem = ref<VaultLinkDTO | null>(null)
const drawerChildSel = ref<Set<number>>(new Set())

// ── 按日期补抓历史群聊弹窗 ──
const bwStartDate = ref(new Date(Date.now() - 6 * 86400_000).toISOString().slice(0, 10))
const bwEndDate = ref(new Date().toISOString().slice(0, 10))
const bwSourceType = ref('wechat.wda')
const bwGroups = ref<GroupDTO[]>([])
const bwSelectedGroups = ref<string[]>([])
const bwBusy = ref(false)
const bwJob = ref<WindowBackfillJobDTO | null>(null)
let bwTimer: ReturnType<typeof setTimeout> | null = null

// ── 筛选参数组装 ──
function currentKindParam(): string | undefined {
  if (activeTab.value === 'all') return 'all'
  if (activeTab.value === 'netdisk') return 'netdisk'
  if (activeTab.value === 'github') return 'github'
  if (activeTab.value === 'articles') {
    return articleSubKind.value === 'all' ? 'x_and_wechat' : articleSubKind.value
  }
  if (activeTab.value === 'sites') {
    return siteSubKind.value || 'sites'
  }
  return leadSubKind.value === 'all' ? 'lead_and_noise' : leadSubKind.value
}

function currentFilterPayload(): Record<string, string | number | undefined> {
  return {
    kind: currentKindParam(),
    provider: activeTab.value === 'netdisk' && providerFilter.value ? providerFilter.value : undefined,
    license_grade: activeTab.value === 'github' && licenseFilter.value ? licenseFilter.value : undefined,
    handled: handledFilter.value,
    q: searchQ.value.trim() || undefined,
    since_days: sinceDays.value > 0 ? sinceDays.value : undefined,
  }
}

// ── 加载数据 ──
let listReqSeq = 0
async function loadLinks(resetOffset = false): Promise<void> {
  if (resetOffset) pageOffset.value = 0
  const seq = ++listReqSeq
  loading.value = true
  try {
    const query: Record<string, string | number | boolean | undefined> = {
      ...currentFilterPayload(),
      sort: 'recent',
      limit: PAGE_LIMIT,
      offset: pageOffset.value,
    }
    const res = await request<LinksListDTO>('GET', '/links', { query })
    if (seq !== listReqSeq) return
    items.value = res.items ?? []
    total.value = res.total ?? items.value.length
    if (res.counts) counts.value = res.counts
    const gs = res.group_stats ?? res.stats
    if (gs) {
      if (typeof gs.authorized_groups_count === 'number') {
        authorizedGroupsCount.value = gs.authorized_groups_count
        groupStatsLoaded.value = true
      }
      if (typeof gs.unauthorized_groups_count === 'number') {
        unauthorizedGroupsCount.value = gs.unauthorized_groups_count
        groupStatsLoaded.value = true
      }
    }
    selectedIds.value = new Set([...selectedIds.value].filter((id) => items.value.some((x) => x.id === id)))
  } catch {
    /* toast handled by client */
  } finally {
    if (seq === listReqSeq) loading.value = false
  }
}

async function loadGroupAuthSummary(): Promise<void> {
  try {
    const stats = await request<LinksStatsDTO>('GET', '/links/stats', { silent: true })
    if (typeof stats.authorized_groups_count === 'number') {
      authorizedGroupsCount.value = stats.authorized_groups_count
      unauthorizedGroupsCount.value = Number(stats.unauthorized_groups_count ?? stats.unauthorized_netdisk_groups ?? 0)
      groupStatsLoaded.value = true
      return
    }
  } catch { /* fallback below */ }

  try {
    const res = await request<ExportSafeGroupsDTO>('GET', '/links/export-safe-groups', { silent: true })
    if (res.summary && typeof res.summary.authorized_groups_count === 'number') {
      authorizedGroupsCount.value = res.summary.authorized_groups_count
      unauthorizedGroupsCount.value = Number(res.summary.unauthorized_groups_count ?? 0)
      groupStatsLoaded.value = true
      return
    }
    const list = res.groups ?? res.items ?? []
    authorizedGroupsCount.value = list.filter((g) => !g.confidential && Boolean(g.export_safe)).length
    unauthorizedGroupsCount.value = list.filter((g) => {
      if (g.confidential || g.export_safe) return false
      const cnt = Number(g.total_link_count ?? g.link_count ?? g.netdisk_count ?? 0)
      return cnt > 0
    }).length
    groupStatsLoaded.value = true
  } catch { /* ignore */ }
}

async function loadConnectorStatus(): Promise<void> {
  try {
    const res = await request<PanWorkbenchStatusDTO>('GET', '/links/connectors/pan-workbench/status', { silent: true })
    if (res && typeof res.enabled === 'boolean') panStatus.value = res
  } catch {
    panStatus.value = { ok: false, enabled: false, online: false, base_url: 'http://127.0.0.1:43120' }
  }
}

async function refreshAll(): Promise<void> {
  await Promise.all([loadLinks(false), loadGroupAuthSummary()])
}

watch(
  [activeTab, sinceDaysStr, handledFilter, providerFilter, licenseFilter, articleSubKind, siteSubKind, leadSubKind],
  () => {
    selectedIds.value = new Set()
    void loadLinks(true)
  },
)

let searchTm: ReturnType<typeof setTimeout> | null = null
watch(searchQ, () => {
  if (searchTm) clearTimeout(searchTm)
  searchTm = setTimeout(() => void loadLinks(true), 240)
})

function onGlobalPointerDown(e: MouseEvent): void {
  const target = e.target as Node | null
  if (exportMenuOpen.value && exportMenuRef.value && target && !exportMenuRef.value.contains(target)) {
    exportMenuOpen.value = false
  }
  if (toolsMenuOpen.value && toolsMenuRef.value && target && !toolsMenuRef.value.contains(target)) {
    toolsMenuOpen.value = false
  }
}

function onGlobalKeyDown(e: KeyboardEvent): void {
  if (e.key === 'Escape') {
    exportMenuOpen.value = false
    toolsMenuOpen.value = false
  }
}

onMounted(() => {
  if (route.query.tab === 'netdisk' || route.query.tab === 'github' || route.query.tab === 'articles' || route.query.tab === 'sites') {
    activeTab.value = route.query.tab
  }
  document.addEventListener('mousedown', onGlobalPointerDown)
  document.addEventListener('keydown', onGlobalKeyDown)
  void loadLinks(true)
  void loadGroupAuthSummary()
  void loadConnectorStatus()
})

onBeforeUnmount(() => {
  document.removeEventListener('mousedown', onGlobalPointerDown)
  document.removeEventListener('keydown', onGlobalKeyDown)
  stopBwPoll()
  if (searchTm) clearTimeout(searchTm)
})

// ── 顶部 Tabs ──
const primaryTabs = computed<{ value: PrimaryTab; label: string; count: number }[]>(() => [
  { value: 'all', label: '全部', count: counts.value.all },
  { value: 'netdisk', label: '网盘资源', count: counts.value.netdisk },
  { value: 'github', label: 'GitHub 开源', count: counts.value.github },
  { value: 'articles', label: '公众号与 X', count: counts.value.wechat_article + counts.value.x },
  { value: 'sites', label: '精品网站与文档', count: counts.value.sites },
])

// ── 单条/批量状态更新 ──
async function setItemState(item: VaultLinkDTO, state: HandledState): Promise<void> {
  try {
    await request('POST', `/links/${item.id}/state`, { body: { handled_state: state } })
    item.handled_state = state
    if (drawerItem.value?.id === item.id) drawerItem.value.handled_state = state
    notify.ok(state === 'exported' ? '已标为已处理' : state === 'ignored' ? '已忽略' : '已恢复为未处理')
    await loadLinks(false)
  } catch { /* toast */ }
}

async function batchSetState(state: HandledState): Promise<void> {
  const ids = [...selectedIds.value]
  if (!ids.length) return
  try {
    await Promise.all(ids.map((id) => request('POST', `/links/${id}/state`, { body: { handled_state: state } })))
    notify.ok(`已批量更新 ${ids.length} 条状态`)
    selectedIds.value = new Set()
    await loadLinks(false)
  } catch { /* toast */ }
}

async function copyNetdiskShare(item: VaultLinkDTO): Promise<void> {
  const parts = [item.norm_url]
  if (item.passcode) parts.push(`提取码：${item.passcode}`)
  else if (item.share_token) parts.push(`口令：${item.share_token}`)
  const ok = await copyText(parts.join(' '))
  if (ok) notify.ok(item.passcode ? '已复制链接和提取码' : '已复制网盘链接')
  else notify.warn('复制失败，请手动选中复制')
}

async function copyCodeOnly(code: string, kindName = '提取码'): Promise<void> {
  const ok = await copyText(code)
  if (ok) notify.ok(`已复制${kindName}：${code}`)
  else notify.warn('复制失败，请手动选中复制')
}

// ── 一键导出（始终可用，无需先勾选） ──
async function handleExportAction(format: LinksExportFormat): Promise<void> {
  exportMenuOpen.value = false
  if (exportBusy.value) return
  exportBusy.value = true
  try {
    const ids = selectedIds.value.size > 0 ? [...selectedIds.value] : undefined
    const body = {
      format,
      link_ids: ids,
      write_local_manifest: format === 'manifest_json' && writeLocalManifest.value,
      mark_exported: markExportedAfter.value,
      filters: !ids
        ? {
            kind: currentKindParam(),
            provider: activeTab.value === 'netdisk' && providerFilter.value ? providerFilter.value : undefined,
            license_grade: activeTab.value === 'github' && licenseFilter.value ? licenseFilter.value : undefined,
            handled: handledFilter.value === 'all' ? undefined : handledFilter.value,
            q: searchQ.value.trim() || undefined,
            since_days: sinceDays.value > 0 ? sinceDays.value : undefined,
          }
        : undefined,
    }
    const res = await request<unknown>('POST', '/links/export', { body, timeoutMs: 60000 })
    const ext = format === 'manifest_json' ? 'json' : format === 'csv' ? 'csv' : format === 'txt' ? 'txt' : 'md'
    const dateTag = new Date().toISOString().slice(0, 10)
    let contentText = ''
    let filename = `intel-bureau-links-${dateTag}.${ext}`
    let localPath = ''
    let count: number | undefined

    if (typeof res === 'string') {
      contentText = res
    } else if (res && typeof res === 'object') {
      const obj = res as Record<string, unknown>
      if (typeof obj.filename === 'string' && obj.filename) filename = obj.filename
      if (typeof obj.local_manifest_path === 'string') localPath = obj.local_manifest_path
      else if (typeof obj.manifest_path === 'string') localPath = obj.manifest_path
      if (typeof obj.count === 'number') count = obj.count
      if (typeof obj.content === 'string') contentText = obj.content
      else if (typeof obj.data === 'string') contentText = obj.data
      else if (obj.manifest && typeof obj.manifest === 'object') contentText = JSON.stringify(obj.manifest, null, 2)
      else contentText = JSON.stringify(obj, null, 2)
    }

    const mime =
      ext === 'json'
        ? 'application/json;charset=utf-8'
        : ext === 'csv'
          ? 'text/csv;charset=utf-8'
          : ext === 'md'
            ? 'text/markdown;charset=utf-8'
            : 'text/plain;charset=utf-8'
    saveBlob(new Blob([contentText], { type: mime }), filename)
    notify.ok(`已导出 ${filename}${count !== undefined ? `（${count} 条）` : ''}`, {
      detail: localPath ? `已同步写入本地清单：${localPath}` : undefined,
    })
    if (markExportedAfter.value) {
      selectedIds.value = new Set()
      await loadLinks(false)
    }
  } catch (e) {
    if (e instanceof ApiError && e.code === 'nda_export_blocked') {
      ndaModalOpen.value = true
    }
  } finally {
    exportBusy.value = false
  }
}

// ── 更多工具 6 项 ──
async function triggerThreeSourceBackfill(): Promise<void> {
  toolsMenuOpen.value = false
  if (backfillingThree.value) return
  backfillingThree.value = true
  try {
    const res = await request<LinksBackfillResultDTO>('POST', '/links/backfill', { body: {}, timeoutMs: 120000 })
    const st = res.stats ?? {}
    const added = st.links_created ?? st.links_added ?? st.links ?? 0
    const updated = st.links_updated ?? 0
    const scanned = (st.messages_scanned ?? 0) + (st.reports_scanned ?? 0) + (st.kb_scanned ?? 0)
    notify.ok(`历史扫描完成：新发现 ${added} 条链接${updated ? `（更新 ${updated} 条）` : ''}`, {
      detail: scanned ? `已检查消息、历史报告与知识库共 ${scanned} 条记录` : undefined,
    })
    await refreshAll()
  } catch { /* toast */ } finally {
    backfillingThree.value = false
  }
}

async function openWindowBackfill(): Promise<void> {
  toolsMenuOpen.value = false
  windowBackfillOpen.value = true
  if (!bwGroups.value.length) {
    try {
      const res = await request<Paged<GroupDTO>>('GET', '/groups', {
        query: { platform: 'wechat', whitelisted: true, limit: 200 },
        silent: true,
      })
      bwGroups.value = (res.items ?? []).filter((g) => !g.confidential)
    } catch { /* ignore */ }
  }
}

async function triggerEnrichBatch(): Promise<void> {
  toolsMenuOpen.value = false
  if (enrichBatchBusy.value) return
  enrichBatchBusy.value = true
  try {
    const res = await request<LinkEnrichBatchResultDTO>('POST', '/links/enrich-batch', {
      body: { limit: 25, mode: 'auto' },
      timeoutMs: 240000,
    })
    const metaCnt = res.metadata_enriched ?? res.enriched ?? res.updated ?? 0
    const llmCnt = res.llm_enriched ?? res.ai_enriched ?? 0
    const skipped = res.skipped ?? 0
    const parts: string[] = []
    if (metaCnt > 0) parts.push(`补全标题/信息 ${metaCnt} 条`)
    if (llmCnt > 0) parts.push(`生成中文简介 ${llmCnt} 条`)
    if (skipped > 0) parts.push(`跳过 ${skipped} 条`)
    notify.ok(parts.length ? `补全完成：${parts.join('，')}` : '已完成本轮检查', {
      detail: res.detail || res.message || res.ai_skipped_reason || '已自动抓取网页/GitHub 真实标题，并用你当前选定的模型生成中文简介',
    })
    if (Array.isArray(res.items)) {
      for (const it of res.items) patchLinkInList(it)
    }
    await loadLinks(false)
  } catch { /* toast */ } finally {
    enrichBatchBusy.value = false
  }
}

function openManualPaste(): void {
  toolsMenuOpen.value = false
  pasteModalOpen.value = true
}

function openNdaGate(): void {
  toolsMenuOpen.value = false
  ndaModalOpen.value = true
}

function openLeadsPool(): void {
  toolsMenuOpen.value = false
  activeTab.value = 'leads'
}

// ── 云盘工坊对接与推送 ──
function handlePanToolbarClick(): void {
  if (!connectorEnabled.value) {
    quickConnectOpen.value = true
    return
  }
  if (selectedIds.value.size > 0) {
    void openPanRelayConfirmForIds([...selectedIds.value])
  } else {
    void openPanRelayConfirmForFiltered()
  }
}

async function onQuickConnected(status: PanWorkbenchStatusDTO): Promise<void> {
  panStatus.value = status
  await loadConnectorStatus()
}

async function openPanRelayConfirmForIds(ids: number[]): Promise<void> {
  const chosen = items.value.filter((x) => ids.includes(x.id))
  panRelayExplicitIds.value = ids
  panRelayUseCurrentFilters.value = false
  panRelayPreviewItems.value = chosen
  panRelayResult.value = null
  panRelayDryOnly.value = false
  panRelayOpen.value = true
}

async function openPanRelayConfirmForFiltered(): Promise<void> {
  panRelayExplicitIds.value = null
  panRelayUseCurrentFilters.value = true
  panRelayResult.value = null
  panRelayDryOnly.value = false
  panRelayOpen.value = true
  panRelayPreparing.value = true
  try {
    const res = await request<LinksListDTO>('GET', '/links', {
      query: {
        kind: 'netdisk',
        provider: activeTab.value === 'netdisk' && providerFilter.value ? providerFilter.value : undefined,
        handled: handledFilter.value === 'all' ? 'all' : handledFilter.value,
        q: searchQ.value.trim() || undefined,
        since_days: sinceDays.value > 0 ? sinceDays.value : undefined,
        exportable_only: true,
        limit: 200,
        offset: 0,
      },
      silent: true,
    })
    panRelayPreviewItems.value = res.items ?? []
  } catch {
    panRelayPreviewItems.value = items.value.filter((x) => x.kind === 'netdisk' && isItemExportSafe(x))
  } finally {
    panRelayPreparing.value = false
  }
}

async function pushSingleToPan(item: VaultLinkDTO): Promise<void> {
  if (!connectorEnabled.value) {
    quickConnectOpen.value = true
    return
  }
  await openPanRelayConfirmForIds([item.id])
}

const relayCoreNetdisks = computed(() =>
  panRelayPreviewItems.value.filter(
    (x) => x.kind === 'netdisk' && isItemExportSafe(x) && CORE_PAN_PROVIDERS.has(String(x.provider ?? '').toLowerCase()),
  ),
)
const relayExtendedNetdisks = computed(() =>
  panRelayPreviewItems.value.filter(
    (x) => x.kind === 'netdisk' && isItemExportSafe(x) && EXTENDED_PAN_PROVIDERS.has(String(x.provider ?? '').toLowerCase()),
  ),
)
const relaySkippedPreview = computed(() =>
  panRelayPreviewItems.value.filter((x) => x.kind !== 'netdisk' || !isItemExportSafe(x)),
)
const relayReadyCount = computed(() => relayCoreNetdisks.value.length + relayExtendedNetdisks.value.length)

function toggleRelayTarget(prov: string): void {
  panRelayTargets.value = panRelayTargets.value.includes(prov)
    ? panRelayTargets.value.filter((x) => x !== prov)
    : [...panRelayTargets.value, prov]
}

async function confirmPanRelay(): Promise<void> {
  if (panRelayBusy.value || relayReadyCount.value === 0) return
  panRelayBusy.value = true
  try {
    const body: Record<string, unknown> = {
      target_providers: panRelayTargets.value.length ? panRelayTargets.value : undefined,
      dry_check_only: panRelayDryOnly.value,
    }
    if (panRelayExplicitIds.value?.length) {
      body.link_ids = panRelayExplicitIds.value
    } else if (panRelayUseCurrentFilters.value) {
      body.filters = {
        kind: 'netdisk',
        provider: activeTab.value === 'netdisk' && providerFilter.value ? providerFilter.value : undefined,
        handled: handledFilter.value === 'all' ? undefined : handledFilter.value,
        q: searchQ.value.trim() || undefined,
        since_days: sinceDays.value > 0 ? sinceDays.value : undefined,
      }
    }
    const res = await request<PanCheckAndRelayResultDTO>('POST', '/links/connectors/pan-workbench/check-and-relay', {
      body,
      timeoutMs: 90000,
    })
    panRelayResult.value = res
    const coreCnt = res.core_relayed?.length ?? 0
    const extCnt = res.extended_checked?.length ?? 0
    const skipCnt = res.skipped_blocked?.length ?? 0
    notify.ok(`已提交到云盘工坊：核心盘 ${coreCnt} 条 · 扩展盘 ${extCnt} 条`, {
      detail: `${res.task_id ? `任务 ${res.task_id} · ` : ''}跳过 ${skipCnt} 条`,
    })
    await refreshAll()
  } catch (e) {
    if (e instanceof ApiError && e.code === 'nda_export_blocked') {
      panRelayOpen.value = false
      ndaModalOpen.value = true
    }
  } finally {
    panRelayBusy.value = false
  }
}

// ── 站内批量扩充外部搜盘源（在底部选择条按需显现） ──
const selectedItems = computed(() => items.value.filter((x) => selectedIds.value.has(x.id)))
const selectedExpandableSources = computed(() =>
  selectedItems.value.filter((x) => x.kind === 'pan_search' || x.kind === 'tg_channel'),
)

async function probeExpandSources(): Promise<void> {
  const ids = selectedExpandableSources.value.map((x) => x.id)
  if (!ids.length || sourceImportProbing.value) return
  sourceImportIds.value = ids
  sourceImportData.value = null
  sourceImportOpen.value = true
  sourceImportProbing.value = true
  try {
    const res = await request<PanImportSourcesResultDTO>('POST', '/links/connectors/pan-workbench/import-sources', {
      body: { link_ids: ids, confirm_register: false },
      timeoutMs: 60000,
    })
    sourceImportData.value = res
  } catch {
    sourceImportOpen.value = false
  } finally {
    sourceImportProbing.value = false
  }
}

async function confirmExpandSources(): Promise<void> {
  if (!sourceImportIds.value.length || sourceImportCommitting.value) return
  sourceImportCommitting.value = true
  try {
    const res = await request<PanImportSourcesResultDTO>('POST', '/links/connectors/pan-workbench/import-sources', {
      body: { link_ids: sourceImportIds.value, confirm_register: true },
      timeoutMs: 60000,
    })
    sourceImportData.value = res
    const panCnt = (res.pan_search ?? []).filter((x) => x.registered).length
    const tgCnt = res.tg_import_summary?.imported_count ?? (res.tg_channels ?? []).filter((x) => x.imported).length
    notify.ok(`已扩充外部搜盘源：搜盘站 ${panCnt} 个 · TG 频道 ${tgCnt} 个`)
    selectedIds.value = new Set()
    await refreshAll()
  } catch { /* toast */ } finally {
    sourceImportCommitting.value = false
  }
}

// ── 卡片展开「内含 N 个网盘链接」 ──
async function toggleCardChildren(item: VaultLinkDTO): Promise<void> {
  if (expandedChildCardIds.has(item.id)) {
    expandedChildCardIds.delete(item.id)
    return
  }
  expandedChildCardIds.add(item.id)
  if (!getChildLinks(item).length && (getChildNetdiskCount(item) > 0 || getChildCount(item) > 0)) {
    loadingChildCardIds.add(item.id)
    try {
      const res = await request<{ item?: VaultLinkDTO } & VaultLinkDTO>('GET', `/links/${item.id}`, { silent: true })
      const full = res.item ?? res
      if (full && typeof full.id === 'number') {
        patchLinkInList(full)
      }
    } catch { /* ignore */ } finally {
      loadingChildCardIds.delete(item.id)
    }
  }
}

// ── 详情抽屉 & 单条 AI 解析 ──
function patchLinkInList(updated: VaultLinkDTO): void {
  const idx = items.value.findIndex((x) => x.id === updated.id)
  if (idx >= 0) {
    items.value.splice(idx, 1, {
      ...items.value[idx],
      ...updated,
      mentions: updated.mentions?.length ? updated.mentions : items.value[idx]!.mentions,
      child_links: updated.child_links?.length ? updated.child_links : items.value[idx]!.child_links,
    })
  }
}

async function openDrawer(item: VaultLinkDTO): Promise<void> {
  drawerItem.value = item
  drawerChildSel.value = new Set()
  drawerCostNote.value = item.estimated_cost_note ?? ''
  if (!item.mentions?.length || (getChildCount(item) > 0 && !getChildLinks(item).length)) {
    try {
      const res = await request<{ item?: VaultLinkDTO } & VaultLinkDTO>('GET', `/links/${item.id}`, { silent: true })
      const full = res.item ?? res
      if (full && typeof full.id === 'number' && drawerItem.value?.id === item.id) {
        drawerItem.value = full
        patchLinkInList(full)
      }
    } catch { /* silent */ }
  }
}

async function enrichSingle(item: VaultLinkDTO): Promise<void> {
  if (enrichSingleBusyId.value !== null) return
  enrichSingleBusyId.value = item.id
  drawerCostNote.value = ''
  try {
    const res = await request<LinkEnrichResultDTO>('POST', `/links/${item.id}/enrich`, {
      body: { user_explicit: true },
      timeoutMs: 90000,
    })
    const merged: VaultLinkDTO = {
      ...item,
      ...(res.item ?? res.link ?? {}),
      mentions: res.item?.mentions?.length ? res.item.mentions : item.mentions,
      child_links: res.item?.child_links?.length ? res.item.child_links : item.child_links,
      warnings: res.warnings ?? res.readme_warnings ?? res.item?.warnings ?? item.warnings,
      readme_warnings: res.readme_warnings ?? res.warnings ?? res.item?.readme_warnings ?? item.readme_warnings,
      article_card: res.article_card ?? res.item?.article_card ?? item.article_card,
      site_profile: res.site_profile ?? res.item?.site_profile ?? item.site_profile,
      enrich_status: res.enrich_status ?? res.item?.enrich_status ?? 'done',
    }
    if (drawerItem.value?.id === item.id) {
      drawerItem.value = merged
      drawerCostNote.value = res.estimated_cost_note ?? merged.estimated_cost_note ?? ''
    }
    patchLinkInList(merged)
    notify.ok('信息补全与解析完成', {
      detail: res.estimated_cost_note || '已更新简介、协议与内含链接',
    })
    void loadLinks(false)
  } catch { /* toast */ } finally {
    enrichSingleBusyId.value = null
  }
}

async function copyAttribution(item: VaultLinkDTO): Promise<void> {
  let content = ''
  try {
    const res = await request<LinkLicenseNoticeDTO>('GET', `/links/${item.id}/license-notice`, { silent: true })
    if (res?.content) content = res.content
  } catch { /* fallback */ }
  const ok = await copyText(content || buildAttributionText(item))
  if (ok) notify.ok('已复制来源声明')
  else notify.warn('复制失败，请手动复制')
}

async function downloadAttribution(item: VaultLinkDTO): Promise<void> {
  const safeName = (item.title || `repo-${item.id}`).replace(/[^\w.-]+/g, '_')
  try {
    const res = await request<LinkLicenseNoticeDTO>('GET', `/links/${item.id}/license-notice`)
    const text = res.content || buildAttributionText(item)
    const fname = res.filename && res.filename !== '来源声明.txt' ? res.filename : `${safeName}-来源声明.txt`
    saveBlob(new Blob([text], { type: 'text/plain;charset=utf-8' }), fname)
    notify.ok(`已下载 ${fname}`)
  } catch { /* toast */ }
}

function toggleChildSel(id: number): void {
  const next = new Set(drawerChildSel.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  drawerChildSel.value = next
}

async function exportDrawerChildren(format: LinksExportFormat): Promise<void> {
  const ids = [...drawerChildSel.value]
  if (!ids.length) {
    notify.warn('请先勾选至少一条内含链接')
    return
  }
  try {
    const res = await request<{ filename?: string; content?: string; count?: number }>('POST', '/links/export', {
      body: { format, link_ids: ids },
    })
    const ext = format === 'manifest_json' ? 'json' : format === 'csv' ? 'csv' : format === 'txt' ? 'txt' : 'md'
    const fname = res.filename || `sub-links-${new Date().toISOString().slice(0, 10)}.${ext}`
    saveBlob(new Blob([res.content || JSON.stringify(res, null, 2)], { type: 'text/plain;charset=utf-8' }), fname)
    notify.ok(`已导出 ${fname}`)
  } catch (e) {
    if (e instanceof ApiError && e.code === 'nda_export_blocked') ndaModalOpen.value = true
  }
}

// ── 历史窗口补采轮询 ──
const bwPct = computed(() => {
  const j = bwJob.value
  if (!j) return 0
  if (j.status === 'done' || j.status === 'success') return 100
  const p = Number(j.progress ?? 0)
  if (!Number.isFinite(p) || p <= 0) return 0
  if (p > 0 && p < 1) return Math.min(99, Math.round(p * 100))
  return Math.min(100, Math.round(p))
})

function stopBwPoll(): void {
  if (bwTimer) {
    clearTimeout(bwTimer)
    bwTimer = null
  }
}

async function pollBwJob(jobId: string): Promise<void> {
  stopBwPoll()
  try {
    const job = await request<WindowBackfillJobDTO>('GET', `/sources/backfill-window/${encodeURIComponent(jobId)}`, { silent: true })
    bwJob.value = job
    if (job.status === 'done' || job.status === 'success') {
      bwBusy.value = false
      notify.ok(`历史群聊补抓完成：提取 ${job.links_extracted ?? 0} 条链接`)
      await refreshAll()
      return
    }
    if (job.status === 'failed' || job.status === 'error') {
      bwBusy.value = false
      notify.error('历史群聊补抓失败', { detail: job.error || job.detail || '请检查微信连接状态' })
      return
    }
    bwTimer = setTimeout(() => void pollBwJob(jobId), 1200)
  } catch {
    bwBusy.value = false
  }
}

async function startWindowBackfill(): Promise<void> {
  if (bwBusy.value) return
  if (!bwStartDate.value || !bwEndDate.value || bwStartDate.value > bwEndDate.value) {
    notify.warn('开始日期不能晚于结束日期')
    return
  }
  bwBusy.value = true
  bwJob.value = null
  try {
    const job = await request<WindowBackfillJobDTO>('POST', '/sources/backfill-window', {
      body: {
        source_type: bwSourceType.value,
        start_date: bwStartDate.value,
        end_date: bwEndDate.value,
        group_keys: bwSelectedGroups.value.length ? bwSelectedGroups.value : undefined,
      },
    })
    bwJob.value = job
    if (job.job_id) void pollBwJob(job.job_id)
    else bwBusy.value = false
  } catch {
    bwBusy.value = false
  }
}

function toggleBwGroup(key: string): void {
  bwSelectedGroups.value = bwSelectedGroups.value.includes(key)
    ? bwSelectedGroups.value.filter((x) => x !== key)
    : [...bwSelectedGroups.value, key]
}

// ── 列表勾选与分页 ──
const allChecked = computed(
  () => items.value.length > 0 && items.value.every((x) => selectedIds.value.has(x.id)),
)
function toggleSelectAll(): void {
  if (allChecked.value) selectedIds.value = new Set()
  else selectedIds.value = new Set(items.value.map((x) => x.id))
}
function toggleRow(id: number): void {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
}

const currentPage = computed(() => Math.floor(pageOffset.value / PAGE_LIMIT) + 1)
const totalPages = computed(() => Math.max(1, Math.ceil(total.value / PAGE_LIMIT)))
function goPage(delta: number): void {
  const nextOff = Math.max(0, pageOffset.value + delta * PAGE_LIMIT)
  if (nextOff === pageOffset.value || nextOff >= total.value) return
  pageOffset.value = nextOff
  void loadLinks(false)
}
</script>

<template>
  <div class="page rv">
    <!-- 顶部第一行：大白话分类 Tab + 严格 3 个主按钮 -->
    <header class="rv-head">
      <nav class="cat-tabs" role="tablist" aria-label="资料分类">
        <button
          v-for="t in primaryTabs"
          :key="t.value"
          type="button"
          role="tab"
          class="cat-tab"
          :class="{ on: activeTab === t.value }"
          :aria-selected="activeTab === t.value"
          @click="activeTab = t.value"
        >
          <span>{{ t.label }}</span>
          <b class="num">{{ t.count }}</b>
        </button>
      </nav>

      <div class="rv-actions">
        <!-- 主按钮 1：发到云盘工坊 / 对接云盘工坊 -->
        <button
          type="button"
          class="btn"
          :class="connectorEnabled ? '' : 'ghost-accent'"
          :disabled="panRelayBusy"
          @click="handlePanToolbarClick"
        >
          <Icon name="cloud" :size="14" />
          <template v-if="!connectorEnabled">对接云盘工坊</template>
          <template v-else-if="selectedIds.size > 0">发到云盘工坊 ({{ selectedIds.size }})</template>
          <template v-else>发到云盘工坊</template>
        </button>

        <!-- 主按钮 2：一键导出（始终亮起可用，无需先勾选） -->
        <div ref="exportMenuRef" class="drop-wrap">
          <button
            type="button"
            class="btn primary"
            :disabled="exportBusy"
            :aria-expanded="exportMenuOpen"
            @click="exportMenuOpen = !exportMenuOpen; toolsMenuOpen = false"
          >
            <Icon name="download" :size="14" :class="{ spin: exportBusy }" />
            {{ exportBusy ? '导出中…' : selectedIds.size > 0 ? `导出已选 (${selectedIds.size})` : '一键导出' }}
            <Icon name="chevronDown" :size="12" />
          </button>

          <div v-if="exportMenuOpen" class="drop-menu export-menu" role="menu">
            <button type="button" class="dm-item" role="menuitem" @click="handleExportAction('csv')">
              <span class="dm-ico"><Icon name="database" :size="14" /></span>
              <span class="dm-body">
                <b>Excel 表格 (.csv)</b>
                <span>适合用 Excel 直接打开筛选（已防中文乱码）</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="handleExportAction('list_md')">
              <span class="dm-ico"><Icon name="book" :size="14" /></span>
              <span class="dm-body">
                <b>通用资料清单 (.md)</b>
                <span>全分类通用，含中文简介、链接与提取码</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="handleExportAction('txt')">
              <span class="dm-ico"><Icon name="copy" :size="14" /></span>
              <span class="dm-body">
                <b>纯文字带简介 (.txt)</b>
                <span>适合直接复制发群或备忘</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="handleExportAction('manifest_json')">
              <span class="dm-ico"><Icon name="cloud" :size="14" /></span>
              <span class="dm-body">
                <b>云盘工坊直导包 (.json)</b>
                <span>供《禾杨云盘工坊》一键导入批量转存</span>
              </span>
            </button>
            <div class="dm-foot">
              <label class="dm-chk">
                <input v-model="markExportedAfter" type="checkbox" />
                <span>导出后顺便标为已处理</span>
              </label>
              <label class="dm-chk">
                <input v-model="writeLocalManifest" type="checkbox" />
                <span>同步写入本地清单文件（仅 JSON）</span>
              </label>
            </div>
          </div>
        </div>

        <!-- 主按钮 3：更多工具（收纳 6 项低频维护操作） -->
        <div ref="toolsMenuRef" class="drop-wrap">
          <button
            type="button"
            class="btn"
            :disabled="backfillingThree || enrichBatchBusy"
            :aria-expanded="toolsMenuOpen"
            @click="toolsMenuOpen = !toolsMenuOpen; exportMenuOpen = false"
          >
            <Icon name="sliders" :size="14" />
            <span>{{ backfillingThree ? '扫描中…' : enrichBatchBusy ? '补全中…' : '更多工具' }}</span>
            <Icon name="chevronDown" :size="12" />
          </button>

          <div v-if="toolsMenuOpen" class="drop-menu tools-menu" role="menu">
            <button type="button" class="dm-item" role="menuitem" @click="triggerThreeSourceBackfill">
              <span class="dm-ico"><Icon name="database" :size="14" /></span>
              <span class="dm-body">
                <b>扫描历史聊天提取链接</b>
                <span>从已有聊天记录里重新挖出遗漏的链接</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="openWindowBackfill">
              <span class="dm-ico"><Icon name="refresh" :size="14" /></span>
              <span class="dm-body">
                <b>按日期补抓历史群聊</b>
                <span>补采指定日期范围内的微信历史群消息</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="triggerEnrichBatch">
              <span class="dm-ico"><Icon name="bolt" :size="14" /></span>
              <span class="dm-body">
                <b>补全标题和中文简介</b>
                <span>自动抓网页/GitHub 真实标题，并用你当前选定的模型生成中文简介</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="openManualPaste">
              <span class="dm-ico"><Icon name="edit" :size="14" /></span>
              <span class="dm-body">
                <b>粘贴文章正文挖网盘链接</b>
                <span>把公众号/网页正文贴进来自动提取里面的网盘链</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="openNdaGate">
              <span class="dm-ico"><Icon name="shield" :size="14" /></span>
              <span class="dm-body">
                <b>管理允许导出的公开群</b>
                <span>勾选哪些群的资料可以导出（防止私密群外泄）</span>
              </span>
            </button>
            <button type="button" class="dm-item" role="menuitem" @click="openLeadsPool">
              <span class="dm-ico"><Icon name="alert" :size="14" /></span>
              <span class="dm-body">
                <b>查看待复核/疑似线索</b>
                <span>查看系统拦截的可疑或无密码残缺线索（当前 {{ counts.manual_lead + counts.noise }} 条）</span>
              </span>
            </button>
          </div>
        </div>
      </div>
    </header>

    <!-- 顶部第二行：轻量筛选条（默认：全部时间 + 只看未处理） -->
    <section class="rv-filters" aria-label="筛选条件">
      <SegPicker
        v-model="sinceDaysStr"
        :options="[
          { value: '0', label: '全部时间' },
          { value: '1', label: '今日新增' },
        ]"
      />

      <SegPicker
        v-model="handledFilter"
        :options="[
          { value: 'new', label: '只看未处理' },
          { value: 'all', label: '全部状态' },
          { value: 'handled', label: '已归档/已发' },
        ]"
      />

      <div class="f-search">
        <Icon name="search" :size="14" />
        <input
          v-model="searchQ"
          class="input"
          placeholder="搜标题、简介、链接、提取码、来源群"
          aria-label="搜索资料"
        />
      </div>

      <button
        type="button"
        class="btn sm"
        :class="demandRadarOpen ? 'primary' : 'ghost'"
        data-testid="btn-demand-radar"
        @click="demandRadarOpen = !demandRadarOpen"
      >
        <Icon name="bolt" :size="13" />
        <span>{{ demandRadarOpen ? '收起求资源缺货榜' : '求资源缺货榜' }}</span>
      </button>

      <!-- 按当前 Tab 动态显示 1 个轻量二级筛选 -->
      <select
        v-if="activeTab === 'netdisk'"
        v-model="providerFilter"
        class="select f-sub-sel"
        aria-label="筛选网盘品牌"
      >
        <option v-for="p in NETDISK_PROVIDERS" :key="p.value" :value="p.value">{{ p.label }}</option>
      </select>

      <select
        v-if="activeTab === 'github'"
        v-model="licenseFilter"
        class="select f-sub-sel"
        aria-label="筛选开源商用许可"
      >
        <option value="">全部开源许可</option>
        <option value="green">绿灯可商用</option>
        <option value="yellow">黄灯需附源码</option>
        <option value="red">红灯勿商用</option>
        <option value="pending_verify">待核查</option>
      </select>

      <SegPicker
        v-if="activeTab === 'articles'"
        v-model="articleSubKind"
        :options="[
          { value: 'all', label: '全部' },
          { value: 'wechat_article', label: '公众号' },
          { value: 'x', label: 'X / 推特' },
        ]"
      />

      <select
        v-if="activeTab === 'sites'"
        v-model="siteSubKind"
        class="select f-sub-sel"
        aria-label="筛选站点类型"
      >
        <option value="sites">全部站点与文档</option>
        <option value="pan_search">聚合搜盘站</option>
        <option value="tool_site">在线工具站</option>
        <option value="tech_site">技术文档站</option>
        <option value="doc">在线文档</option>
        <option value="tg_channel">TG 频道</option>
      </select>

      <SegPicker
        v-if="activeTab === 'leads'"
        v-model="leadSubKind"
        :options="[
          { value: 'all', label: '全部线索' },
          { value: 'manual_lead', label: '待复核线索' },
          { value: 'noise', label: '疑似噪音' },
        ]"
      />

      <span class="spacer" />

      <!-- 安静的群授权状态小胶囊（可随时点击打开设置弹窗） -->
      <button
        type="button"
        class="auth-pill"
        :class="authorizedGroupsCount > 0 ? 'ok' : unauthorizedGroupsCount > 0 ? 'warn' : ''"
        title="点击管理允许导出的公开群"
        @click="ndaModalOpen = true"
      >
        <Icon name="shield" :size="12" />
        <span v-if="authorizedGroupsCount > 0">已授权 <b class="num">{{ authorizedGroupsCount }}</b> 个公开群</span>
        <span v-else-if="unauthorizedGroupsCount > 0">待选公开群 <b class="num">{{ unauthorizedGroupsCount }}</b></span>
        <span v-else>管理公开导出群</span>
      </button>

      <span class="total-txt num">共 {{ total }} 条</span>
    </section>

    <!-- 群聊求资源 Top 10 缺货热词榜（点击上方「求资源缺货榜」展开） -->
    <DemandRadarPanel v-if="demandRadarOpen" @close="demandRadarOpen = false" />

    <!-- 待复核/疑似线索模式提示条 -->
    <div v-if="activeTab === 'leads'" class="leads-bar">
      <Icon name="info" :size="14" />
      <span>当前正在查看系统拦截的「待复核线索与噪音池」，不会混入正常导出清单。</span>
      <span class="spacer" />
      <button type="button" class="btn sm" @click="activeTab = 'all'">返回常规资料</button>
    </div>

    <!-- 仅在尚未授权任何公开群且未点击暂不提醒时显示；一旦保存公开群或点击暂不提醒，自动收起为上方小胶囊 -->
    <div v-if="showNdaBanner" class="nda-banner" role="alert">
      <Icon name="alert" :size="16" class="b-ico" />
      <div class="b-msg">
        <strong>导出前请先确认允许导出的公开群：</strong>
        当前有 <b class="num">{{ unauthorizedGroupsCount }}</b> 个群暂未勾选允许导出（为防付费课或内部群外泄，未勾选的群不会进入导出包）。
      </div>
      <div class="b-acts">
        <button type="button" class="btn sm primary" @click="ndaModalOpen = true">
          <Icon name="shield" :size="13" />去勾选公开群
        </button>
        <button type="button" class="btn sm ghost" @click="dismissNdaBanner">
          暂不提醒（仅导出已授权群）
        </button>
      </div>
    </div>

    <!-- 主内容：清爽极简卡片列表 -->
    <section class="list-wrap">
      <div v-if="items.length" class="list-head-bar">
        <label class="sel-all">
          <input type="checkbox" :checked="allChecked" @change="toggleSelectAll" />
          <span>全选当前页（可选，不勾选也能直接点右上角一键导出）</span>
        </label>
        <span class="spacer" />
        <span v-if="selectedIds.size" class="sel-cnt">已选 <b class="num">{{ selectedIds.size }}</b> 条</span>
      </div>

      <div v-if="loading" class="empty-box">正在加载资料列表…</div>
      <div v-else-if="!items.length" class="empty-box">
        <p class="empty-title">当前筛选条件下暂无资料</p>
        <p class="empty-sub">
          <template v-if="handledFilter === 'new'">可点上方「全部状态」查看已处理过的历史资料，或在「更多工具」里扫描历史聊天。</template>
          <template v-else>可尝试清空搜索词或切换全部分类查看。</template>
        </p>
        <div class="empty-acts">
          <button v-if="handledFilter !== 'all'" type="button" class="btn sm" @click="handledFilter = 'all'">查看全部状态</button>
          <button v-if="sinceDays !== 0" type="button" class="btn sm" @click="sinceDaysStr = '0'">查看全部时间</button>
          <button v-if="searchQ" type="button" class="btn sm" @click="searchQ = ''">清空搜索词</button>
        </div>
      </div>

      <div v-else class="cards-list">
        <article
          v-for="item in items"
          :key="item.id"
          class="res-card"
          :class="{ sel: selectedIds.has(item.id), handled: item.handled_state !== 'new' }"
          @click="openDrawer(item)"
        >
          <div class="card-chk" @click.stop>
            <input
              type="checkbox"
              :checked="selectedIds.has(item.id)"
              :aria-label="`勾选 ${item.title || item.norm_url}`"
              @change="toggleRow(item.id)"
            />
          </div>

          <div class="card-body">
            <!-- 第 1 行：分类/品牌 + 真实标题 + 关键徽标 -->
            <div class="card-row1">
              <span class="badge cyan">
                {{ item.kind === 'netdisk' ? providerLabel(item.provider) : (KIND_LABELS[item.kind] ?? item.kind) }}
              </span>

              <h3 class="card-title">{{ item.title || item.norm_url }}</h3>

              <!-- 网盘提取码/口令一键复制胶囊 -->
              <button
                v-if="item.kind === 'netdisk' && item.passcode"
                type="button"
                class="code-pill"
                title="点击一键复制提取码"
                @click.stop="copyCodeOnly(item.passcode, '提取码')"
              >
                <span>提取码</span>
                <b class="num">{{ item.passcode }}</b>
                <Icon name="copy" :size="11" />
              </button>
              <button
                v-else-if="item.kind === 'netdisk' && item.share_token"
                type="button"
                class="code-pill"
                title="点击复制口令"
                @click.stop="copyCodeOnly(item.share_token, '口令')"
              >
                <span>复制口令</span>
                <Icon name="copy" :size="11" />
              </button>

              <!-- GitHub 商用绿黄红牌 + Star + Win包 -->
              <template v-if="item.kind === 'github'">
                <span class="badge" :class="licenseBadgeInfo(item).cls">
                  <i class="lic-dot" :style="{ background: licenseBadgeInfo(item).dotColor }" />
                  {{ licenseBadgeInfo(item).label }}
                </span>
                <span v-if="getStars(item) !== null" class="star-pill num">
                  <Icon name="star" :size="11" />
                  {{ fmtCompact(getStars(item)!) }}
                </span>
                <span v-if="hasWinPackage(item)" class="badge cyan">Win 直装包</span>
              </template>

              <!-- 公众号与 X / 网页：内含 N 个网盘链接 -->
              <button
                v-if="getChildNetdiskCount(item) > 0"
                type="button"
                class="child-pill"
                title="点击展开查看文中包含的网盘链接"
                @click.stop="toggleCardChildren(item)"
              >
                <Icon name="link" :size="11" />
                <span>内含 <b class="num">{{ getChildNetdiskCount(item) }}</b> 个网盘链接</span>
                <Icon :name="expandedChildCardIds.has(item.id) ? 'chevronDown' : 'chevronRight'" :size="11" />
              </button>
              <button
                v-else-if="getChildCount(item) > 0"
                type="button"
                class="child-pill subtle"
                title="点击展开关联链接"
                @click.stop="toggleCardChildren(item)"
              >
                <Icon name="link" :size="11" />
                <span>内含 <b class="num">{{ getChildCount(item) }}</b> 条关联链接</span>
              </button>

              <!-- 全 Tab 一致展示未授权导出标记（点击可去授权弹窗） -->
              <button
                v-if="!isItemExportSafe(item)"
                type="button"
                class="unauth-pill"
                title="该条来自尚未允许导出的群，导出时会自动跳过；点击可管理公开群"
                @click.stop="ndaModalOpen = true"
              >
                <Icon name="lock" :size="11" />
                <span>未授权导出（私密群）</span>
              </button>

              <span v-if="item.handled_state === 'exported'" class="badge green">已处理</span>
              <span v-else-if="item.handled_state === 'ignored'" class="badge grey">已忽略</span>
            </div>

            <!-- 第 2 行：1 句大白话中文简介 -->
            <p class="card-summary">{{ getCardSummary(item) }}</p>

            <!-- 第 3 行：来源群 + 时间 + 轻量地址复制 -->
            <div class="card-meta">
              <span class="meta-grp">{{ getGroupName(item) }}</span>
              <span class="meta-dot">·</span>
              <span class="num">{{ fmtAgo(item.last_seen_at) }}</span>
              <template v-if="(item.mention_count ?? 1) > 1">
                <span class="meta-dot">·</span>
                <span class="num">群内提及 {{ item.mention_count }} 次</span>
              </template>
              <span class="meta-dot">·</span>
              <span class="meta-url num" :title="item.norm_url">{{ item.norm_url }}</span>
              <CopyButton :text="item.norm_url" label="复制地址" what="链接" />
            </div>

            <!-- 展开的文章内含网盘/关联链接 -->
            <div v-if="expandedChildCardIds.has(item.id)" class="card-children" @click.stop>
              <div v-if="loadingChildCardIds.has(item.id)" class="cc-loading">正在读取内含链接…</div>
              <div v-else-if="!getChildLinks(item).length" class="cc-loading">点击标题打开右侧详情可查看完整链接列表</div>
              <div v-else class="cc-list">
                <div v-for="ch in getChildLinks(item)" :key="ch.id || ch.norm_url" class="cc-row">
                  <span class="badge cyan">
                    {{ ch.kind === 'netdisk' ? providerLabel(ch.provider) : (KIND_LABELS[ch.kind] ?? ch.kind) }}
                  </span>
                  <span class="cc-title ellipsis">{{ ch.title || ch.norm_url }}</span>
                  <button
                    v-if="ch.passcode"
                    type="button"
                    class="code-pill"
                    @click="copyCodeOnly(ch.passcode, '提取码')"
                  >
                    提取码 <b class="num">{{ ch.passcode }}</b>
                    <Icon name="copy" :size="11" />
                  </button>
                  <CopyButton :text="ch.passcode ? `${ch.norm_url} 提取码：${ch.passcode}` : ch.norm_url" label="复制" what="子链接" />
                  <button
                    v-if="ch.kind === 'netdisk' && connectorEnabled && ch.id"
                    type="button"
                    class="btn sm"
                    @click="pushSingleToPan(ch)"
                  >推云盘</button>
                </div>
              </div>
            </div>
          </div>

          <!-- 右侧：严格 2 个直观小按钮 -->
          <div class="card-acts" @click.stop>
            <template v-if="item.kind === 'netdisk'">
              <button
                v-if="connectorEnabled"
                type="button"
                class="btn sm primary"
                @click="pushSingleToPan(item)"
              >
                <Icon name="cloud" :size="13" />推云盘
              </button>
              <button
                v-else
                type="button"
                class="btn sm"
                @click="copyNetdiskShare(item)"
              >
                <Icon name="copy" :size="13" />复制链接
              </button>
            </template>
            <template v-else>
              <a
                v-if="safeUrl(item.norm_url)"
                :href="safeUrl(item.norm_url)!"
                target="_blank"
                rel="noopener noreferrer"
                class="btn sm"
              >
                <Icon name="external" :size="13" />打开链接
              </a>
              <button v-else type="button" class="btn sm" @click="copyNetdiskShare(item)">
                <Icon name="copy" :size="13" />复制链接
              </button>
            </template>

            <button
              v-if="item.handled_state === 'new'"
              type="button"
              class="btn sm ghost"
              @click="setItemState(item, 'exported')"
            >
              <Icon name="check" :size="13" />标为已处理
            </button>
            <button
              v-else
              type="button"
              class="btn sm ghost"
              @click="setItemState(item, 'new')"
            >
              恢复未处理
            </button>
          </div>
        </article>
      </div>

      <!-- 分页 -->
      <div v-if="total > PAGE_LIMIT" class="pager">
        <span class="dim num">第 {{ currentPage }} / {{ totalPages }} 页（共 {{ total }} 条）</span>
        <span class="spacer" />
        <button type="button" class="btn sm" :disabled="pageOffset <= 0" @click="goPage(-1)">上一页</button>
        <button type="button" class="btn sm" :disabled="pageOffset + PAGE_LIMIT >= total" @click="goPage(1)">下一页</button>
      </div>
    </section>

    <!-- 底部轻量批量操作条（仅用户勾选复选框后显现） -->
    <Transition name="fade">
      <div v-if="selectedIds.size > 0" class="batch-bar">
        <span class="batch-cnt">已选 <b class="num">{{ selectedIds.size }}</b> 条</span>
        <button type="button" class="btn ghost sm" @click="selectedIds = new Set()">取消选择</button>
        <span class="spacer" />
        <button
          v-if="connectorEnabled && selectedExpandableSources.length > 0"
          type="button"
          class="btn sm"
          :disabled="sourceImportProbing"
          @click="probeExpandSources"
        >
          <Icon name="globe" :size="13" />
          {{ sourceImportProbing ? '探测中…' : `添为外部搜盘源 (${selectedExpandableSources.length})` }}
        </button>
        <button type="button" class="btn sm primary" @click="batchSetState('exported')">
          <Icon name="check" :size="13" />标为已处理
        </button>
        <button type="button" class="btn sm" @click="batchSetState('ignored')">忽略</button>
      </div>
    </Transition>

    <!-- 右侧详情抽屉 -->
    <Drawer
      :open="!!drawerItem"
      :title="drawerItem?.title || drawerItem?.norm_url || '资料详情'"
      :code="drawerItem ? (KIND_LABELS[drawerItem.kind] ?? drawerItem.kind).toUpperCase() : undefined"
      :width="580"
      @close="drawerItem = null"
    >
      <template v-if="drawerItem" #actions>
        <button
          type="button"
          class="btn sm"
          :disabled="enrichSingleBusyId === drawerItem.id"
          @click="enrichSingle(drawerItem)"
        >
          <Icon name="bolt" :size="13" :class="{ spin: enrichSingleBusyId === drawerItem.id }" />
          {{ enrichSingleBusyId === drawerItem.id ? '补全中…' : '补全详情/简介' }}
        </button>
        <a
          v-if="safeUrl(drawerItem.norm_url)"
          :href="safeUrl(drawerItem.norm_url)!"
          target="_blank"
          rel="noopener noreferrer"
          class="btn sm primary"
        ><Icon name="external" :size="13" />打开链接</a>
      </template>

      <div v-if="drawerItem" class="dw">
        <div class="dw-badges">
          <span class="badge cyan">
            {{ drawerItem.kind === 'netdisk' ? providerLabel(drawerItem.provider) : (KIND_LABELS[drawerItem.kind] ?? drawerItem.kind) }}
          </span>
          <span v-if="drawerItem.kind === 'github'" class="badge" :class="licenseBadgeInfo(drawerItem).cls">
            {{ licenseBadgeInfo(drawerItem).label }}
          </span>
          <span v-if="hasWinPackage(drawerItem)" class="badge cyan">Win 直装包</span>
          <span class="badge" :class="isItemExportSafe(drawerItem) ? 'green' : 'amber'">
            {{ isItemExportSafe(drawerItem) ? '所属群已允许导出' : '未授权导出（私密群）' }}
          </span>
        </div>

        <div v-if="drawerCostNote" class="dw-cost-note">
          <Icon name="info" :size="13" />
          <span>{{ drawerCostNote }}</span>
        </div>

        <div class="dw-url-box">
          <div class="u-line num">{{ drawerItem.norm_url }}</div>
          <div class="u-ops">
            <CopyButton :text="drawerItem.norm_url" label="复制链接" what="链接" />
            <span v-if="drawerItem.passcode" class="code-chip">
              提取码 <b class="num">{{ drawerItem.passcode }}</b>
              <CopyButton :text="drawerItem.passcode" what="提取码" />
            </span>
            <span v-if="drawerItem.share_token" class="code-chip">
              口令 <b class="num">{{ drawerItem.share_token }}</b>
              <CopyButton :text="drawerItem.share_token" what="口令" />
            </span>
            <button
              v-if="drawerItem.kind === 'netdisk'"
              type="button"
              class="btn sm primary"
              @click="pushSingleToPan(drawerItem)"
            >
              <Icon name="cloud" :size="13" />{{ connectorEnabled ? '发到云盘工坊' : '对接云盘工坊' }}
            </button>
          </div>
        </div>

        <div class="dw-sec">
          <h4>中文简介</h4>
          <p class="dw-p">{{ getCardSummary(drawerItem) }}</p>
        </div>

        <div v-if="getReadmeWarnings(drawerItem).length" class="callout warn">
          <b>注意事项与开源协议提醒：</b>
          <ul class="warn-list">
            <li v-for="(w, wi) in getReadmeWarnings(drawerItem)" :key="wi">{{ w }}</li>
          </ul>
        </div>

        <div v-if="getArticleCard(drawerItem)" class="dw-insight-card">
          <div class="dw-sec-head">
            <h4>文章要点</h4>
            <span class="badge violet">{{ getArticleCard(drawerItem)!.label }}</span>
          </div>
          <p v-if="getArticleCard(drawerItem)!.summary" class="dw-p">{{ getArticleCard(drawerItem)!.summary }}</p>
          <ul v-if="getArticleCard(drawerItem)!.points.length" class="insight-list">
            <li v-for="(pt, pi) in getArticleCard(drawerItem)!.points" :key="pi">{{ pt }}</li>
          </ul>
        </div>

        <div v-if="getSiteProfile(drawerItem)" class="dw-insight-card">
          <div class="dw-sec-head">
            <h4>网站功能说明</h4>
            <span class="badge cyan">{{ getSiteProfile(drawerItem)!.categoryLabel }}</span>
          </div>
          <p v-if="getSiteProfile(drawerItem)!.coreFunction" class="dw-p">{{ getSiteProfile(drawerItem)!.coreFunction }}</p>
          <div v-if="getSiteProfile(drawerItem)!.targetUsers || getSiteProfile(drawerItem)!.pricingHint" class="site-meta-row">
            <span v-if="getSiteProfile(drawerItem)!.targetUsers">适用人群：<b>{{ getSiteProfile(drawerItem)!.targetUsers }}</b></span>
            <span v-if="getSiteProfile(drawerItem)!.pricingHint">免费说明：<b>{{ getSiteProfile(drawerItem)!.pricingHint }}</b></span>
          </div>
          <div v-if="getSiteProfile(drawerItem)!.highlights.length" class="insight-tips">
            <span v-for="(hl, hi) in getSiteProfile(drawerItem)!.highlights" :key="hi" class="chip">{{ hl }}</span>
          </div>
        </div>

        <div v-if="drawerItem.kind === 'github'" class="dw-sec">
          <h4>开源来源声明</h4>
          <div class="row">
            <button type="button" class="btn sm" @click="copyAttribution(drawerItem)">
              <Icon name="copy" :size="13" />复制来源声明
            </button>
            <button type="button" class="btn sm" @click="downloadAttribution(drawerItem)">
              <Icon name="download" :size="13" />下载 来源声明.txt
            </button>
          </div>
        </div>

        <!-- 文内包含的子链接（网盘/仓库等） -->
        <div v-if="getChildLinks(drawerItem).length" class="dw-sec">
          <div class="dw-sec-head">
            <h4>文中提取的链接（<b class="num">{{ getChildLinks(drawerItem).length }}</b> 条）</h4>
            <div v-if="drawerChildSel.size" class="row">
              <button type="button" class="btn sm primary" @click="exportDrawerChildren('manifest_json')">导出直导包</button>
              <button type="button" class="btn sm" @click="exportDrawerChildren('txt')">导出纯文字</button>
            </div>
          </div>
          <div class="child-list">
            <div v-for="ch in getChildLinks(drawerItem)" :key="ch.id || ch.norm_url" class="child-row">
              <input
                v-if="ch.id"
                type="checkbox"
                :checked="drawerChildSel.has(ch.id)"
                :aria-label="`勾选 ${ch.title || ch.norm_url}`"
                @change="toggleChildSel(ch.id)"
              />
              <div class="ch-main">
                <div class="ch-top">
                  <span class="badge cyan">{{ ch.kind === 'netdisk' ? providerLabel(ch.provider) : (KIND_LABELS[ch.kind] ?? ch.kind) }}</span>
                  <a v-if="safeUrl(ch.norm_url)" :href="safeUrl(ch.norm_url)!" target="_blank" rel="noopener noreferrer">
                    {{ ch.title || ch.norm_url }}
                  </a>
                  <span v-else>{{ ch.title || ch.norm_url }}</span>
                </div>
                <div class="ch-sub">
                  <span class="num">{{ ch.norm_url }}</span>
                  <span v-if="ch.passcode" class="code-chip">
                    提取码 <b class="num">{{ ch.passcode }}</b>
                    <CopyButton :text="ch.passcode" what="提取码" />
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 群友原话上下文 -->
        <div class="dw-sec">
          <h4>群内原话记录（{{ drawerItem.mentions?.length ?? drawerItem.mention_count ?? 1 }}）</h4>
          <div v-if="!drawerItem.mentions?.length" class="mention-card">
            <div class="m-top">
              <span class="plat-pill">{{ getGroupName(drawerItem) }}</span>
              <span class="spacer" />
              <span class="dim num">{{ fmtDateTime(drawerItem.last_seen_at) }}</span>
            </div>
            <p class="m-txt">{{ getQuote(drawerItem) || '来自历史聊天聚合记录。' }}</p>
          </div>
          <div v-else class="mention-list">
            <div v-for="(m, idx) in drawerItem.mentions" :key="m.id || idx" class="mention-card">
              <div class="m-top">
                <span class="plat-pill">
                  <i class="pdot" :style="{ background: PLATFORM[m.platform as keyof typeof PLATFORM]?.color ?? '#6c86a3' }" />
                  {{ m.group_name || m.group_key || '公开群' }}
                </span>
                <span class="dim">{{ m.sender_masked || '群友' }}</span>
                <span class="badge grey">{{ formatSourceField(m.source_field) }}</span>
                <span class="spacer" />
                <span class="dim num">{{ fmtDateTime(m.sent_at) }}</span>
              </div>
              <p class="m-txt">{{ m.context_snippet || '（无文本片段）' }}</p>
            </div>
          </div>
        </div>

        <div class="dw-foot">
          <span class="spacer" />
          <button
            v-if="drawerItem.handled_state !== 'exported'"
            type="button"
            class="btn sm primary"
            @click="setItemState(drawerItem, 'exported')"
          >标为已处理</button>
          <button
            v-if="drawerItem.handled_state !== 'ignored'"
            type="button"
            class="btn sm"
            @click="setItemState(drawerItem, 'ignored')"
          >忽略</button>
          <button
            v-if="drawerItem.handled_state !== 'new'"
            type="button"
            class="btn sm"
            @click="setItemState(drawerItem, 'new')"
          >恢复未处理</button>
        </div>
      </div>
    </Drawer>

    <!-- 弹窗：1秒快速对接云盘工坊 / 手动粘贴 / 管理公开群 / 补抓历史群聊 -->
    <PanQuickConnectModal
      :open="quickConnectOpen"
      :initial-url="panStatus.base_url"
      @close="quickConnectOpen = false"
      @connected="onQuickConnected"
    />
    <ManualPasteModal :open="pasteModalOpen" @close="pasteModalOpen = false" @extracted="refreshAll" />
    <NdaExportGateModal :open="ndaModalOpen" @close="ndaModalOpen = false" @saved="refreshAll" />

    <Modal :open="windowBackfillOpen" title="按日期补抓历史群聊" code="HISTORY BACKFILL" :width="600" @close="windowBackfillOpen = false">
      <div class="bw">
        <div class="callout">
          补采指定日期范围内的微信历史群消息并自动挖出里面的链接，不会触发推送报告，也不会打乱日常进度。
        </div>
        <div class="grid-3">
          <label class="field">
            <span class="lbl">消息来源</span>
            <select v-model="bwSourceType" class="select">
              <option value="wechat.wda">微信历史聊天</option>
            </select>
          </label>
          <label class="field">
            <span class="lbl">开始日期</span>
            <input v-model="bwStartDate" type="date" class="input num" />
          </label>
          <label class="field">
            <span class="lbl">结束日期</span>
            <input v-model="bwEndDate" type="date" class="input num" />
          </label>
        </div>

        <div v-if="bwGroups.length" class="field">
          <span class="lbl">指定群（不选则默认全部已启用公开群）</span>
          <div class="bw-groups">
            <button
              v-for="g in bwGroups"
              :key="g.key"
              type="button"
              class="t-pill"
              :class="{ on: bwSelectedGroups.includes(g.key) }"
              @click="toggleBwGroup(g.key)"
            >{{ g.alias || g.name }}</button>
          </div>
        </div>

        <div v-if="bwJob" class="bw-progress">
          <div class="bw-p-head">
            <span>
              进度：<b>{{ bwJob.status === 'done' || bwJob.status === 'success' ? '已完成' : bwJob.status === 'failed' || bwJob.status === 'error' ? '失败' : '正在补抓…' }}</b>
              <template v-if="bwJob.current_group"> · {{ bwJob.current_group }}</template>
            </span>
            <span class="num">{{ bwPct }}%</span>
          </div>
          <div class="bw-bar"><i :style="{ width: `${bwPct}%` }" /></div>
          <div class="bw-stats num">
            <span>天数 {{ bwJob.days_done ?? 0 }} / {{ bwJob.days_total ?? 1 }}</span>
            <span>读取消息 {{ bwJob.messages_fetched ?? 0 }}</span>
            <span>提取链接 {{ bwJob.links_extracted ?? 0 }}</span>
          </div>
          <div v-if="bwJob.detail || bwJob.error" class="dim">{{ bwJob.error || bwJob.detail }}</div>
        </div>
      </div>

      <template #foot>
        <button type="button" class="btn" @click="windowBackfillOpen = false">关闭</button>
        <button type="button" class="btn primary" :disabled="bwBusy" @click="startWindowBackfill">
          <Icon name="play" :size="13" />{{ bwBusy ? '补抓中…' : '开始补抓' }}
        </button>
      </template>
    </Modal>

    <!-- 弹窗：发到云盘工坊确认（展示精确条数与核心/扩展分流） -->
    <Modal :open="panRelayOpen" title="发到《禾杨云盘工坊》" code="SEND TO PAN" :width="640" @close="panRelayOpen = false">
      <div class="bw">
        <div v-if="panRelayPreparing" class="empty-box">正在统计当前符合条件的合规网盘链接…</div>
        <template v-else>
          <div class="callout">
            即将推送 <b class="num c-cyan">{{ relayReadyCount }}</b> 条已授权公开网盘链接到本机《禾杨云盘工坊》（{{ panStatus.base_url }}）。
            <template v-if="panRelayUseCurrentFilters">（当前未勾选条目，已自动选取当前筛选下的全部合规网盘）</template>
          </div>

          <div class="grid-2">
            <div class="route-card core">
              <div class="rc-head">
                <span class="badge cyan">6 大核心盘 · 自动测活并转存换链</span>
                <b class="num">{{ relayCoreNetdisks.length }} 条</b>
              </div>
              <p class="rc-desc">夸克 / 百度 / UC / 迅雷 / 阿里 / 移动，支持直接转存换链入库。</p>
              <div v-if="relayCoreNetdisks.length" class="rc-list">
                <div v-for="x in relayCoreNetdisks.slice(0, 5)" :key="x.id" class="rc-item ellipsis">
                  <span class="badge grey">{{ providerLabel(x.provider) }}</span>
                  <span>{{ x.title || x.norm_url }}</span>
                </div>
                <div v-if="relayCoreNetdisks.length > 5" class="dim">另有 {{ relayCoreNetdisks.length - 5 }} 条…</div>
              </div>
              <div v-else class="dim">暂无 6 大核心盘链接</div>
            </div>

            <div class="route-card ext">
              <div class="rc-head">
                <span class="badge amber">7 种扩展盘 · 仅检测是否有效</span>
                <b class="num">{{ relayExtendedNetdisks.length }} 条</b>
              </div>
              <p class="rc-desc">123 / 蓝奏 / 天翼 / 115 / 光鸭 / 悟空 / PikPak 等，测活后归入拼包池。</p>
              <div v-if="relayExtendedNetdisks.length" class="rc-list">
                <div v-for="x in relayExtendedNetdisks.slice(0, 5)" :key="x.id" class="rc-item ellipsis">
                  <span class="badge grey">{{ providerLabel(x.provider) }}</span>
                  <span>{{ x.title || x.norm_url }}</span>
                </div>
                <div v-if="relayExtendedNetdisks.length > 5" class="dim">另有 {{ relayExtendedNetdisks.length - 5 }} 条…</div>
              </div>
              <div v-else class="dim">暂无扩展盘链接</div>
            </div>
          </div>

          <div v-if="relaySkippedPreview.length" class="callout warn">
            已自动跳过 <b>{{ relaySkippedPreview.length }}</b> 条非网盘或未授权群的链接。
          </div>

          <div class="relay-opts">
            <div class="field">
              <span class="lbl">想转存到哪个网盘（不选则按云盘工坊默认设置）</span>
              <div class="bw-groups">
                <button
                  v-for="tp in TARGET_PROVIDER_OPTIONS"
                  :key="tp.value"
                  type="button"
                  class="t-pill"
                  :class="{ on: panRelayTargets.includes(tp.value) }"
                  @click="toggleRelayTarget(tp.value)"
                >{{ tp.label }}</button>
              </div>
            </div>
            <HudSwitch v-model="panRelayDryOnly">仅检测链接是否失效，暂不转存</HudSwitch>
          </div>

          <div v-if="panRelayResult" class="bw-progress">
            <div class="bw-p-head">
              <b>发送结果</b>
              <span v-if="panRelayResult.task_id" class="badge cyan num">{{ panRelayResult.task_id }}</span>
            </div>
            <div class="bw-stats num">
              <span class="c-cyan">核心盘已提交：{{ panRelayResult.core_relayed.length }}</span>
              <span class="c-amber">扩展盘已测活：{{ panRelayResult.extended_checked.length }}</span>
              <span class="dim">跳过：{{ panRelayResult.skipped_blocked.length }}</span>
            </div>
          </div>
        </template>
      </div>

      <template #foot>
        <button type="button" class="btn" @click="panRelayOpen = false">{{ panRelayResult ? '关闭' : '取消' }}</button>
        <button
          v-if="!panRelayResult"
          type="button"
          class="btn primary"
          :disabled="panRelayBusy || panRelayPreparing || relayReadyCount === 0"
          @click="confirmPanRelay"
        >
          <Icon name="cloud" :size="13" />
          {{ panRelayBusy ? '正在发送…' : (panRelayDryOnly ? `确认仅测活 (${relayReadyCount} 条)` : `确认发到云盘工坊 (${relayReadyCount} 条)`) }}
        </button>
        <button
          v-else
          type="button"
          class="btn primary"
          @click="panRelayOpen = false"
        >
          <Icon name="check" :size="13" />完成
        </button>
      </template>
    </Modal>

    <!-- 弹窗：站内扩充外部搜盘源 -->
    <Modal :open="sourceImportOpen" title="添为外部搜盘源" code="ADD SOURCES" :width="640" @close="sourceImportOpen = false">
      <div class="bw">
        <div class="callout">
          先试探网站与频道结构是否可用，确认后再导入到《禾杨云盘工坊》外部搜盘源。
        </div>

        <div v-if="sourceImportProbing" class="empty-box">正在试探站点与频道结构…</div>
        <template v-else-if="sourceImportData">
          <div v-if="sourceImportData.pan_search?.length" class="dw-sec">
            <h4>搜盘网站（{{ sourceImportData.pan_search.length }} 个）</h4>
            <div class="rc-list">
              <div v-for="ps in sourceImportData.pan_search" :key="ps.link_id" class="probe-row">
                <div class="p-top">
                  <span class="badge" :class="ps.registered ? 'green' : ps.detected_ok ? 'cyan' : 'amber'">
                    {{ ps.registered ? '已添加' : ps.detected_ok ? '可用' : '待核实' }}
                  </span>
                  <b>{{ ps.source_name || ps.title || ps.url }}</b>
                  <span v-if="ps.preview_count !== undefined" class="dim num">命中 {{ ps.preview_count }} 条</span>
                </div>
                <div class="dim num">{{ ps.search_url_template || ps.url }}</div>
                <div v-if="ps.message" class="dim">{{ ps.message }}</div>
              </div>
            </div>
          </div>

          <div v-if="sourceImportData.tg_channels?.length" class="dw-sec">
            <h4>Telegram 公开频道（{{ sourceImportData.tg_channels.length }} 个）</h4>
            <div class="rc-list">
              <div v-for="tg in sourceImportData.tg_channels" :key="tg.link_id" class="probe-row">
                <div class="p-top">
                  <span class="badge" :class="tg.imported ? 'green' : 'cyan'">
                    {{ tg.imported ? '已导入' : '待确认' }}
                  </span>
                  <b>{{ tg.channel || tg.title || tg.url }}</b>
                </div>
                <div class="dim num">{{ tg.url }}</div>
                <div v-if="tg.message" class="dim">{{ tg.message }}</div>
              </div>
            </div>
          </div>
        </template>
      </div>

      <template #foot>
        <button type="button" class="btn" @click="sourceImportOpen = false">关闭</button>
        <button
          v-if="sourceImportData && !sourceImportData.confirm_register && (sourceImportData.pan_search?.length || sourceImportData.tg_channels?.length)"
          type="button"
          class="btn primary"
          :disabled="sourceImportCommitting"
          @click="confirmExpandSources"
        >
          <Icon name="check" :size="13" />
          {{ sourceImportCommitting ? '正在写入…' : '确认添加到云盘工坊' }}
        </button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.rv { gap: 14px; padding-bottom: 72px; }

/* 顶行：分类 Tab + 3 主按钮 */
.rv-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  border-bottom: 1px solid var(--line);
  padding-bottom: 0;
  flex-wrap: wrap;
}
.cat-tabs { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
.cat-tab {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  height: 40px;
  padding: 0 14px;
  font-size: 13.5px;
  color: var(--text-1);
}
.cat-tab b { font-size: 12px; color: var(--text-2); }
.cat-tab:hover { color: var(--text-0); }
.cat-tab.on { color: var(--text-0); font-weight: 600; }
.cat-tab.on b { color: var(--cyan); }
.cat-tab.on::after {
  content: '';
  position: absolute;
  left: 10px;
  right: 10px;
  bottom: -1px;
  height: 2px;
  background: var(--cyan);
  box-shadow: 0 0 10px var(--cyan);
}

.rv-actions { display: flex; align-items: center; gap: 10px; padding-bottom: 6px; flex-wrap: wrap; }
.btn.ghost-accent {
  border-color: rgba(34, 228, 255, 0.45);
  color: var(--text-0);
}

/* 下拉菜单 */
.drop-wrap { position: relative; }
.drop-menu {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 60;
  min-width: 310px;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 6px;
  border: 1px solid var(--line-strong);
  border-radius: 4px;
  background: rgba(8, 18, 40, 0.98);
  box-shadow: 0 16px 42px rgba(0, 0, 0, 0.72), 0 0 20px rgba(34, 228, 255, 0.14);
}
.tools-menu { min-width: 340px; }
.dm-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  padding: 9px 10px;
  border-radius: 3px;
  text-align: left;
  transition: background var(--t-fast);
}
.dm-item:hover { background: rgba(34, 228, 255, 0.1); }
.dm-ico {
  width: 24px;
  height: 24px;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 3px;
  background: rgba(34, 228, 255, 0.08);
  color: var(--cyan);
  margin-top: 1px;
}
.dm-body { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.dm-body b { font-size: 13px; color: var(--text-0); font-weight: 600; }
.dm-body span { font-size: 11.5px; color: var(--text-1); line-height: 1.45; }
.dm-foot {
  margin-top: 4px;
  padding: 8px 10px 4px;
  border-top: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.dm-chk { display: flex; align-items: center; gap: 7px; font-size: 12px; color: var(--text-1); cursor: pointer; }
.dm-chk input { accent-color: var(--cyan); }

/* 第二行：轻量筛选条 */
.rv-filters {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.f-search { position: relative; width: 255px; }
.f-search :deep(svg) { position: absolute; left: 10px; top: 50%; transform: translateY(-50%); color: var(--text-2); pointer-events: none; }
.f-search .input { padding-left: 30px; }
.f-sub-sel { width: 158px; }

.auth-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 11px;
  border-radius: 14px;
  border: 1px solid var(--line);
  background: rgba(6, 14, 32, 0.65);
  color: var(--text-1);
  font-size: 12px;
  transition: border-color var(--t-fast), color var(--t-fast);
}
.auth-pill:hover { border-color: var(--cyan); color: var(--text-0); }
.auth-pill.ok { border-color: rgba(43, 255, 154, 0.38); color: #9effc3; }
.auth-pill.warn { border-color: rgba(255, 176, 32, 0.45); color: #ffd27d; }
.total-txt { font-size: 12.5px; color: var(--text-1); }

.leads-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border: 1px solid rgba(34, 228, 255, 0.3);
  border-radius: 3px;
  background: rgba(34, 228, 255, 0.06);
  font-size: 12.5px;
  color: var(--text-0);
}
.leads-bar :deep(svg) { color: var(--cyan); flex: none; }

.nda-banner {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 14px;
  border: 1px solid rgba(255, 176, 32, 0.5);
  border-radius: 3px;
  background: rgba(255, 176, 32, 0.08);
  color: var(--text-0);
  font-size: 13px;
}
.b-ico { color: var(--amber); flex: none; }
.b-msg { flex: 1; min-width: 260px; line-height: 1.55; }
.b-acts { display: flex; align-items: center; gap: 8px; flex: none; }

/* 卡片列表 */
.list-wrap { display: flex; flex-direction: column; gap: 10px; }
.list-head-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 4px 4px;
  font-size: 12px;
  color: var(--text-1);
}
.sel-all { display: inline-flex; align-items: center; gap: 7px; cursor: pointer; user-select: none; }
.sel-all input { accent-color: var(--cyan); }
.sel-cnt { color: var(--text-0); }
.sel-cnt b { color: var(--cyan); }

.empty-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 44px 16px;
  border: 1px dashed var(--line);
  border-radius: 4px;
  background: rgba(6, 14, 32, 0.45);
  color: var(--text-1);
  text-align: center;
}
.empty-title { margin: 0; font-size: 14px; font-weight: 600; color: var(--text-0); }
.empty-sub { margin: 0; font-size: 12.5px; color: var(--text-1); }
.empty-acts { display: flex; gap: 8px; margin-top: 4px; }

.cards-list { display: flex; flex-direction: column; gap: 9px; }
.res-card {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 13px 15px;
  border: 1px solid var(--line);
  border-radius: 4px;
  background: rgba(6, 14, 32, 0.62);
  cursor: pointer;
  transition: border-color var(--t-fast), background var(--t-fast);
}
.res-card:hover { border-color: rgba(34, 228, 255, 0.52); background: rgba(10, 24, 52, 0.72); }
.res-card.sel { border-color: var(--cyan); background: rgba(34, 228, 255, 0.06); }
.res-card.handled { opacity: 0.74; }

.card-chk { padding-top: 3px; flex: none; }
.card-chk input { width: 15px; height: 15px; accent-color: var(--cyan); cursor: pointer; }

.card-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
.card-row1 { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.card-title { margin: 0; font-size: 14.5px; font-weight: 600; color: var(--text-0); line-height: 1.4; }

.code-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 8px;
  border: 1px dashed rgba(34, 228, 255, 0.45);
  border-radius: 3px;
  background: rgba(34, 228, 255, 0.08);
  color: var(--text-0);
  font-size: 12px;
}
.code-pill b { color: var(--cyan); }
.code-pill:hover { border-color: var(--cyan); background: rgba(34, 228, 255, 0.16); }

.star-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: #f2c879;
}
.lic-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }

.child-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 8px;
  border: 1px solid rgba(139, 92, 255, 0.45);
  border-radius: 11px;
  background: rgba(139, 92, 255, 0.12);
  color: #d6c8ff;
  font-size: 11.5px;
}
.child-pill:hover { border-color: var(--violet); background: rgba(139, 92, 255, 0.22); }
.child-pill.subtle { border-color: var(--line); background: rgba(169, 196, 221, 0.08); color: var(--text-1); }

.unauth-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 20px;
  padding: 0 7px;
  border: 1px solid rgba(255, 176, 32, 0.4);
  border-radius: 3px;
  background: rgba(255, 176, 32, 0.08);
  color: #ffd27d;
  font-size: 11px;
}
.unauth-pill:hover { border-color: var(--amber); background: rgba(255, 176, 32, 0.16); }

.card-summary {
  margin: 0;
  font-size: 13px;
  color: var(--text-1);
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.card-meta {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--text-2);
}
.meta-grp { color: var(--text-1); font-weight: 500; }
.meta-url { max-width: 340px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.card-children {
  margin-top: 4px;
  padding: 9px 10px;
  border: 1px solid rgba(139, 92, 255, 0.28);
  border-radius: 3px;
  background: rgba(4, 10, 24, 0.65);
}
.cc-loading { font-size: 12px; color: var(--text-1); }
.cc-list { display: flex; flex-direction: column; gap: 6px; }
.cc-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12.5px; }
.cc-title { flex: 1; min-width: 160px; color: var(--text-0); }

.card-acts {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
  padding-top: 2px;
}

.pager { display: flex; align-items: center; gap: 10px; padding-top: 4px; }

.batch-bar {
  position: sticky;
  bottom: 12px;
  z-index: 30;
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 16px;
  border: 1px solid var(--cyan);
  border-radius: 4px;
  background: rgba(8, 18, 40, 0.96);
  box-shadow: 0 12px 36px rgba(0, 0, 0, 0.65), 0 0 24px rgba(34, 228, 255, 0.18);
}
.batch-cnt { font-size: 13px; color: var(--text-0); }
.batch-cnt b { color: var(--cyan); margin: 0 2px; }

/* 抽屉与弹窗 */
.dw { display: flex; flex-direction: column; gap: 15px; }
.dw-badges { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.dw-cost-note {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 7px 10px;
  border-radius: 3px;
  border: 1px solid rgba(34, 228, 255, 0.28);
  background: rgba(34, 228, 255, 0.06);
  color: var(--text-0);
  font-size: 12px;
}
.dw-url-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 10, 24, 0.68);
}
.u-line { font-size: 12px; color: var(--text-0); word-break: break-all; }
.u-ops { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.code-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 7px;
  border: 1px dashed rgba(34, 228, 255, 0.42);
  border-radius: 3px;
  background: rgba(34, 228, 255, 0.06);
  font-size: 12px;
  color: var(--text-1);
}
.code-chip b { color: var(--cyan); }
.dw-sec { display: flex; flex-direction: column; gap: 8px; }
.dw-sec h4 { margin: 0; font-size: 13.5px; color: var(--text-0); }
.dw-sec-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.dw-p { margin: 0; font-size: 13px; line-height: 1.65; color: var(--text-1); }
.warn-list, .insight-list { margin: 4px 0 0; padding-left: 18px; display: flex; flex-direction: column; gap: 4px; font-size: 12.5px; color: var(--text-1); }
.dw-insight-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 11px 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.62);
}
.dw-insight-card h4 { margin: 0; font-size: 13.5px; color: var(--text-0); }
.site-meta-row { display: flex; gap: 14px; flex-wrap: wrap; font-size: 12px; color: var(--text-1); }
.site-meta-row b { color: var(--text-0); }
.insight-tips { display: flex; flex-wrap: wrap; gap: 6px; }

.child-list, .mention-list { display: flex; flex-direction: column; gap: 8px; }
.child-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(6, 14, 32, 0.56);
}
.child-row input { margin-top: 3px; accent-color: var(--cyan); }
.ch-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.ch-top { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; font-size: 13px; }
.ch-sub { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 11.5px; color: var(--text-1); word-break: break-all; }

.mention-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(6, 14, 32, 0.56);
}
.m-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; }
.plat-pill { display: inline-flex; align-items: center; gap: 5px; color: var(--text-0); font-weight: 600; }
.pdot { width: 6px; height: 6px; border-radius: 50%; }
.m-txt { margin: 0; font-size: 12.5px; line-height: 1.65; color: var(--text-1); white-space: pre-wrap; }
.dw-foot { display: flex; align-items: center; gap: 8px; padding-top: 12px; border-top: 1px solid var(--line); }

.bw { display: flex; flex-direction: column; gap: 14px; }
.bw-groups { display: flex; flex-wrap: wrap; gap: 7px; max-height: 140px; overflow-y: auto; }
.t-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 11px;
  border-radius: 13px;
  border: 1px solid var(--line);
  background: rgba(6, 14, 32, 0.55);
  color: var(--text-1);
  font-size: 12px;
}
.t-pill:hover { border-color: var(--cyan); color: var(--text-0); }
.t-pill.on { border-color: var(--cyan); background: rgba(34, 228, 255, 0.14); color: var(--cyan); font-weight: 600; }
.bw-progress {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--line-strong);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.72);
}
.bw-p-head { display: flex; justify-content: space-between; font-size: 13px; color: var(--text-0); }
.bw-bar { height: 6px; border-radius: 3px; background: rgba(80, 200, 255, 0.16); overflow: hidden; }
.bw-bar i { display: block; height: 100%; background: var(--cyan); transition: width 0.3s ease; }
.bw-stats { display: flex; gap: 16px; flex-wrap: wrap; font-size: 12px; color: var(--text-1); }

.route-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.62);
}
.route-card.core { border-color: rgba(34, 228, 255, 0.35); }
.route-card.ext { border-color: rgba(255, 176, 32, 0.35); }
.rc-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.rc-desc { margin: 0; font-size: 12px; color: var(--text-1); line-height: 1.55; }
.rc-list { display: flex; flex-direction: column; gap: 6px; max-height: 170px; overflow-y: auto; }
.rc-item { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--text-0); }
.relay-opts { display: flex; flex-direction: column; gap: 10px; }
.probe-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 9px 11px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.56);
}
.p-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 13px; color: var(--text-0); }
.spacer { flex: 1; }

.fade-enter-active, .fade-leave-active { transition: opacity 0.2s, transform 0.2s; }
.fade-enter-from, .fade-leave-to { opacity: 0; transform: translateY(8px); }
</style>
