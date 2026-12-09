<script setup lang="ts">
/**
 * 资源金库（/resources）：
 * - 视图 1「今日 5 分钟金矿（默认）」：3 步清零流 + NDA 授权引导 + 公开网盘 Top10 / 绿灯 GitHub Top5 / 精选干货与精品站 Top5
 * - 视图 2「全量 5 类金库」：5 个分段 Tab + 动态赛道胶囊 + 14 网盘/3 色协议灯筛选 + 批量导出条 + 右侧完整上下文抽屉
 * - 工具弹窗：手动贴正文挖链、三源历史回填、异步历史窗口补采、出口群授权（NDA 闸）
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ApiError, request } from '@/api/client'
import type {
  ArticleCardDTO,
  GroupDTO,
  HandledState,
  LinkEnrichBatchResultDTO,
  LinkEnrichResultDTO,
  LinkLicenseNoticeDTO,
  LinksBackfillResultDTO,
  LinksCountsDTO,
  LinksExportFormat,
  LinksListDTO,
  Paged,
  PanCheckAndRelayResultDTO,
  PanImportSourcesResultDTO,
  PanWorkbenchStatusDTO,
  SettingsDTO,
  SiteProfileDTO,
  TodayGoldDTO,
  TodayGoldStatsDTO,
  VaultLinkDTO,
  VaultTrackOption,
  WindowBackfillJobDTO,
} from '@/api/types'
import { notify } from '@/stores/toast'
import { copyText } from '@/utils/clipboard'
import { saveBlob } from '@/utils/download'
import { fmtAgo, fmtCompact, fmtDateTime } from '@/utils/format'
import { safeUrl } from '@/utils/markdown'
import { PLATFORM } from '@/utils/meta'
import HudPanel from '@/components/hud/HudPanel.vue'
import CopyButton from '@/components/ui/CopyButton.vue'
import Drawer from '@/components/ui/Drawer.vue'
import HudSwitch from '@/components/ui/HudSwitch.vue'
import Modal from '@/components/ui/Modal.vue'
import SegPicker from '@/components/ui/SegPicker.vue'
import Icon from '@/components/Icon.vue'
import ManualPasteModal from '@/components/resources/ManualPasteModal.vue'
import NdaExportGateModal from '@/components/resources/NdaExportGateModal.vue'

type ViewMode = 'gold' | 'vault'
type VaultTab = 'netdisk' | 'github' | 'articles' | 'sites' | 'leads'

const NETDISK_PROVIDERS: { value: string; label: string }[] = [
  { value: '', label: '全部 14 网盘' },
  { value: 'quark', label: '夸克网盘' },
  { value: 'baidu', label: '百度网盘' },
  { value: 'uc', label: 'UC 网盘' },
  { value: 'aliyun', label: '阿里云盘' },
  { value: '123pan', label: '123 云盘' },
  { value: 'lanzou', label: '蓝奏云' },
  { value: 'xunlei', label: '迅雷云盘' },
  { value: 'tianyi', label: '天翼云盘' },
  { value: '115', label: '115 网盘' },
  { value: 'caiyun', label: '移动云盘' },
  { value: 'google_drive', label: 'Google Drive' },
  { value: 'guangya', label: '光鸭云盘' },
  { value: 'wukong', label: '悟空网盘' },
  { value: 'pikpak', label: 'PikPak' },
  { value: 'other_netdisk', label: '其他网盘' },
]

const PROVIDER_MAP: Record<string, string> = Object.fromEntries(
  NETDISK_PROVIDERS.filter((p) => p.value).map((p) => [p.value, p.label]),
)
PROVIDER_MAP.alipan = '阿里云盘'

const KIND_LABELS: Record<string, string> = {
  netdisk: '网盘',
  github: 'GitHub',
  x: 'X 推文',
  wechat_article: '公众号',
  pan_search: '搜盘站',
  tool_site: '工具站',
  tech_site: '技术站',
  tg_channel: 'TG 频道',
  doc: '在线文档',
  video: '视频',
  short: '短链',
  web: '网页',
  manual_lead: '疑似线索',
  noise: '噪音池',
}

const SOURCE_FIELD_LABELS: Record<string, string> = {
  text: '群消息正文',
  quote_text: '引用回复',
  attachment: '卡片/附件',
  card: '卡片/转发',
  manual_lead: '疑似线索',
  media_doc: '公开文档抽取',
  doc_extract: '公开文档抽取',
  media_qr: '图片二维码',
  hop_extract: '二跳正文挖链',
  manual_paste: '手动贴正文',
  kb_article: '知识库回填',
  report_resource: '历史报告回填',
}

function formatSourceField(sf?: string | null): string {
  const raw = (sf ?? '').trim()
  if (!raw) return '正文'
  if (SOURCE_FIELD_LABELS[raw]) return SOURCE_FIELD_LABELS[raw]
  if (raw.startsWith('report:')) return '历史报告回填'
  if (raw.startsWith('kb:')) return '知识库回填'
  if (raw.startsWith('enrich_2hop:')) return '二跳正文挖链'
  return raw
}

const route = useRoute()
const router = useRouter()

const view = ref<ViewMode>(route.query.view === 'vault' ? 'vault' : 'gold')
const pasteModalOpen = ref(false)
const ndaModalOpen = ref(false)
const windowBackfillOpen = ref(false)
const backfillingThree = ref(false)

// ── 视图 1：今日 5 分钟金矿 ──
const goldLoading = ref(false)
const goldStats = ref<TodayGoldStatsDTO>({
  total_links: 0,
  public_netdisk: 0,
  exportable_netdisk: 0,
  unauthorized_netdisk_groups: 0,
})
const goldNetdisk = ref<VaultLinkDTO[]>([])
const goldGithub = ref<VaultLinkDTO[]>([])
const goldCurated = ref<VaultLinkDTO[]>([])
const sunkItems = ref<VaultLinkDTO[]>([])
const sunkExpanded = ref(false)
const goldExportFmt = ref<LinksExportFormat>('manifest_json')
const goldWriteLocal = ref(false)
const goldExportBusy = ref(false)

// ── 视图 2：全量 5 类金库 ──
const vaultLoading = ref(false)
const vaultTab = ref<VaultTab>('netdisk')
const vaultItems = ref<VaultLinkDTO[]>([])
const vaultTotal = ref(0)
const vaultCounts = ref<LinksCountsDTO>({
  all: 0,
  netdisk: 0,
  github: 0,
  x: 0,
  wechat_article: 0,
  sites: 0,
  manual_lead: 0,
  noise: 0,
})
const vaultTracks = ref<VaultTrackOption[]>([])
const trackFilter = ref('')
const providerFilter = ref('')
const licenseFilter = ref('')
const articleSubKind = ref<'all' | 'x' | 'wechat_article'>('all')
const leadSubKind = ref<'all' | 'manual_lead' | 'noise'>('all')
const exportableOnly = ref(false)
const handledFilter = ref<'all' | HandledState>('all')
const sinceDays = ref<number>(0)
const searchQ = ref('')
const sortBy = ref<'recent' | 'mentions' | 'stars'>('recent')
const pageOffset = ref(0)
const PAGE_LIMIT = 50

const selectedIds = ref<Set<number>>(new Set())
const writeLocalManifest = ref(false)
const markExportedAfter = ref(true)
const batchBusy = ref(false)

// ── M3：批量/单条深度解析与可选外部网盘连接器状态 ──
const enrichBatchBusy = ref(false)
const enrichSingleBusyId = ref<number | null>(null)
const drawerCostNote = ref('')
const autoBatchPolicy = ref<'free_only' | 'budget_capped'>('free_only')

const panStatus = ref<PanWorkbenchStatusDTO>({
  ok: false,
  enabled: false,
  online: false,
  base_url: 'http://127.0.0.1:43120',
})
const connectorEnabled = computed(() => panStatus.value.enabled === true)

const CORE_PAN_PROVIDERS = new Set(['quark', 'baidu', 'uc', 'xunlei', 'aliyun', 'alipan', 'caiyun'])
const EXTENDED_PAN_PROVIDERS = new Set(['123pan', 'lanzou', 'tianyi', '115', 'guangya', 'wukong', 'pikpak', 'google_drive', 'other_netdisk'])
const TARGET_PROVIDER_OPTIONS: { value: string; label: string }[] = [
  { value: 'quark', label: '夸克网盘' },
  { value: 'baidu', label: '百度网盘' },
  { value: 'uc', label: 'UC 网盘' },
  { value: 'aliyun', label: '阿里云盘' },
  { value: 'xunlei', label: '迅雷云盘' },
  { value: 'caiyun', label: '移动云盘' },
]

const panRelayOpen = ref(false)
const panRelayBusy = ref(false)
const panRelayDryOnly = ref(false)
const panRelayTargets = ref<string[]>([])
const panRelayResult = ref<PanCheckAndRelayResultDTO | null>(null)

const sourceImportOpen = ref(false)
const sourceImportProbing = ref(false)
const sourceImportCommitting = ref(false)
const sourceImportIds = ref<number[]>([])
const sourceImportData = ref<PanImportSourcesResultDTO | null>(null)

// ── 右侧详情抽屉 ──
const drawerItem = ref<VaultLinkDTO | null>(null)
const drawerChildSel = ref<Set<number>>(new Set())

// ── 异步历史窗口补采弹窗 ──
const bwStartDate = ref(new Date(Date.now() - 6 * 86400_000).toISOString().slice(0, 10))
const bwEndDate = ref(new Date().toISOString().slice(0, 10))
const bwSourceType = ref('wechat.wda')
const bwGroups = ref<GroupDTO[]>([])
const bwSelectedGroups = ref<string[]>([])
const bwBusy = ref(false)
const bwJob = ref<WindowBackfillJobDTO | null>(null)
let bwTimer: ReturnType<typeof setTimeout> | null = null

// ── 元数据归一化工具 ──
function parseMeta(item: VaultLinkDTO): Record<string, unknown> {
  if (item.meta && typeof item.meta === 'object') return item.meta
  if (typeof item.meta_json === 'string' && item.meta_json.trim()) {
    try {
      const parsed = JSON.parse(item.meta_json)
      if (parsed && typeof parsed === 'object') return parsed as Record<string, unknown>
    } catch { /* ignore */ }
  } else if (item.meta_json && typeof item.meta_json === 'object') {
    return item.meta_json
  }
  return {}
}

function parseTracks(item: VaultLinkDTO): string[] {
  if (Array.isArray(item.biz_tracks)) return item.biz_tracks.map(String).filter(Boolean)
  if (typeof item.biz_tracks === 'string' && item.biz_tracks.trim()) {
    try {
      const parsed = JSON.parse(item.biz_tracks)
      if (Array.isArray(parsed)) return parsed.map(String).filter(Boolean)
    } catch {
      return item.biz_tracks.split(',').map((s) => s.trim()).filter(Boolean)
    }
  }
  return []
}

function trackLabel(key: string): string {
  return vaultTracks.value.find((t) => t.key === key)?.label ?? key
}

function getStars(item: VaultLinkDTO): number | null {
  const m = parseMeta(item)
  const v = item.stars ?? m.stars ?? m.stargazers_count
  const n = Number(v)
  return Number.isFinite(n) && v !== undefined && v !== null ? n : null
}

function getLanguage(item: VaultLinkDTO): string {
  const m = parseMeta(item)
  return String(item.language ?? m.language ?? '').trim()
}

function hasWinPackage(item: VaultLinkDTO): boolean {
  const m = parseMeta(item)
  if (item.has_win_release || m.has_win_release || m.win_portable) return true
  const rr = String(item.release_readiness ?? '').toLowerCase()
  return rr.includes('win') || rr.includes('portable')
}

function getLicenseGrade(item: VaultLinkDTO): 'green' | 'yellow' | 'red' | 'unknown' {
  const g = String(item.license_grade ?? '').toLowerCase()
  if (g === 'green' || g === 'yellow' || g === 'red') return g
  return 'unknown'
}

function licenseBadgeInfo(item: VaultLinkDTO): { cls: string; label: string; dotColor: string } {
  const grade = getLicenseGrade(item)
  const spdx = item.license_spdx ? ` ${item.license_spdx}` : ''
  if (grade === 'green') return { cls: 'green', label: `绿灯可商用${spdx}`, dotColor: '#2bff9a' }
  if (grade === 'yellow') return { cls: 'amber', label: `黄灯需注明${spdx}`, dotColor: '#ffb020' }
  if (grade === 'red') return { cls: 'red', label: `红灯禁商用${spdx}`, dotColor: '#ff4d5e' }
  return { cls: 'grey', label: `灰态待核验${spdx}`, dotColor: '#8aa4c2' }
}

function getChildLinks(item: VaultLinkDTO): VaultLinkDTO[] {
  const m = parseMeta(item)
  const raw = item.child_links ?? item.sub_links ?? (Array.isArray(m.child_links) ? (m.child_links as VaultLinkDTO[]) : [])
  return Array.isArray(raw) ? raw : []
}

function getChildCount(item: VaultLinkDTO): number {
  const listLen = getChildLinks(item).length
  if (listLen > 0) return listLen
  const cnt = Number(item.child_count ?? 0)
  return Number.isFinite(cnt) && cnt > 0 ? cnt : 0
}

function isTwoHop(item: VaultLinkDTO): boolean {
  return Boolean(item.parent_link_id) || getChildCount(item) > 0
}

function getReadmeWarnings(item: VaultLinkDTO): string[] {
  const m = parseMeta(item)
  const raw = [
    ...(Array.isArray(item.warnings) ? item.warnings : []),
    ...(Array.isArray(item.readme_warnings) ? item.readme_warnings : []),
    ...(Array.isArray(m.warnings) ? (m.warnings as unknown[]) : []),
    ...(Array.isArray(m.readme_warnings) ? (m.readme_warnings as unknown[]) : []),
  ]
  const seen = new Set<string>()
  const out: string[] = []
  for (const x of raw) {
    const s = String(x ?? '').trim()
    if (s && !seen.has(s)) {
      seen.add(s)
      out.push(s)
    }
  }
  return out
}

const ARTICLE_CARD_LABELS: Record<string, string> = {
  tutorial_workflow: '教程与工作流',
  resource_roundup: '资源盘点合集',
  tool_review: '工具与项目评测',
  industry_insight: '行业趋势洞察',
  case_study: '实战案例复盘',
}

function getArticleCard(item: VaultLinkDTO): {
  label: string
  summary: string
  points: string[]
  tips: string[]
} | null {
  const m = parseMeta(item)
  const raw = (item.article_card ?? (m.article_card as ArticleCardDTO | undefined) ?? null)
  if (!raw || typeof raw !== 'object') return null
  const c = raw as ArticleCardDTO
  const rawType = String(c.card_type ?? c.category ?? '').trim()
  const label = String(c.card_label ?? ARTICLE_CARD_LABELS[rawType] ?? (rawType || '干货卡片')).trim()
  const summary = String(c.summary_cn ?? c.summary ?? '').trim()
  const rawPoints = c.key_points ?? c.points ?? c.takeaways ?? []
  const points = Array.isArray(rawPoints) ? rawPoints.map((x) => String(x ?? '').trim()).filter(Boolean) : []
  const rawTips = c.actionable_tips ?? c.action_items ?? c.tools ?? []
  const tips = Array.isArray(rawTips) ? rawTips.map((x) => String(x ?? '').trim()).filter(Boolean) : []
  if (!summary && !points.length && !tips.length) return null
  return { label, summary, points, tips }
}

function getSiteProfile(item: VaultLinkDTO): {
  categoryLabel: string
  coreFunction: string
  targetUsers: string
  pricingHint: string
  highlights: string[]
} | null {
  const m = parseMeta(item)
  const raw = (item.site_profile ?? (m.site_profile as SiteProfileDTO | undefined) ?? null)
  if (!raw || typeof raw !== 'object') {
    const role = String(m.site_role ?? '').trim()
    if (!role && !SITE_SITE_CHECK(item.kind)) return null
    if (!role) return null
    return {
      categoryLabel: KIND_LABELS[role] ?? role,
      coreFunction: item.summary_cn || '',
      targetUsers: '',
      pricingHint: '',
      highlights: m.searchable ? ['支持站内检索'] : [],
    }
  }
  const sp = raw as SiteProfileDTO
  const rawCat = String(sp.site_category ?? sp.role ?? sp.site_role ?? sp.category ?? item.kind).trim()
  const categoryLabel = String(sp.category_label ?? KIND_LABELS[rawCat] ?? rawCat).trim()
  const coreFunction = String(sp.core_function ?? sp.positioning ?? sp.summary ?? '').trim()
  const targetUsers = String(sp.target_users ?? '').trim()
  const pricingHint = String(sp.pricing_hint ?? sp.pricing ?? '').trim()
  const rawHl = sp.highlights ?? sp.features ?? sp.capabilities ?? []
  const highlights = Array.isArray(rawHl) ? rawHl.map((x) => String(x ?? '').trim()).filter(Boolean) : []
  if (!coreFunction && !highlights.length && !targetUsers && !pricingHint) return null
  return { categoryLabel, coreFunction, targetUsers, pricingHint, highlights }
}

function SITE_SITE_CHECK(kind: string): boolean {
  return ['pan_search', 'tool_site', 'tech_site', 'tg_channel', 'web'].includes(kind)
}

function getGroupName(item: VaultLinkDTO): string {
  return item.source_group || item.source_groups?.[0] || item.group_name || item.mentions?.[0]?.group_name || '未知来源群'
}

function getQuote(item: VaultLinkDTO): string {
  return item.source_quote || item.latest_context || item.context_snippet || item.mentions?.[0]?.context_snippet || item.summary_cn || ''
}

function providerLabel(p?: string | null): string {
  if (!p) return '未知网盘'
  return PROVIDER_MAP[p.toLowerCase()] ?? p
}

function buildAttributionText(item: VaultLinkDTO): string {
  const grade = getLicenseGrade(item)
  const gradeText =
    grade === 'green'
      ? '绿灯可商用（遵循原仓 SPDX 协议）'
      : grade === 'yellow'
        ? '黄灯提醒（强传染或受限商用，请严格遵守原仓条款）'
        : grade === 'red'
          ? '红灯禁商用（含 NC 非商业限制或闭源限制，严禁商业打包）'
          : '灰态待核验（尚未完成 SPDX 自动核验）'
  const stars = getStars(item)
  return [
    `项目名称：${item.title || item.norm_url}`,
    `原仓链接：${item.norm_url}`,
    `SPDX 协议：${item.license_spdx || '待核验'}`,
    `协议评级：${gradeText}`,
    stars !== null ? `GitHub Stars：${fmtCompact(stars)}` : null,
    getLanguage(item) ? `主要语言：${getLanguage(item)}` : null,
    `发现时间：${fmtDateTime(item.first_seen_at || item.last_seen_at)}`,
    `来源声明：本整理清单基于社区公开讨论代为归档，非原项目官方出品，请保留原仓链接并遵守原仓库开源协议。`,
  ]
    .filter(Boolean)
    .join('\n')
}

async function copyAttribution(item: VaultLinkDTO): Promise<void> {
  let content = ''
  try {
    const res = await request<LinkLicenseNoticeDTO>('GET', `/links/${item.id}/license-notice`, { silent: true })
    if (res?.content) content = res.content
  } catch { /* fallback below */ }
  const ok = await copyText(content || buildAttributionText(item))
  if (ok) notify.ok('已复制来源声明.txt 内容')
  else notify.warn('复制失败，请手动复制')
}

async function downloadAttribution(item: VaultLinkDTO): Promise<void> {
  const safeName = (item.title || `repo-${item.id}`).replace(/[^\w.-]+/g, '_')
  try {
    const res = await request<LinkLicenseNoticeDTO>('GET', `/links/${item.id}/license-notice`)
    const text = res.content || buildAttributionText(item)
    const fname = res.filename && res.filename !== '来源声明.txt' ? res.filename : `${safeName}-来源声明.txt`
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' })
    saveBlob(blob, fname)
    notify.ok(`已下载 ${fname}`)
  } catch { /* toast handled by client */ }
}

// ── 加载逻辑 ──
async function loadTodayGold(): Promise<void> {
  goldLoading.value = true
  try {
    const res = await request<TodayGoldDTO>('GET', '/links/today-gold')
    goldNetdisk.value = res.netdisk_top10 ?? []
    goldGithub.value = res.github_top5 ?? []
    goldCurated.value = res.sites_and_articles_top5 ?? []
    goldStats.value = res.stats ?? {
      total_links: 0,
      public_netdisk: 0,
      exportable_netdisk: 0,
      unauthorized_netdisk_groups: 0,
    }
  } catch {
    /* toast */
  } finally {
    goldLoading.value = false
  }
}

let vaultReqSeq = 0
async function loadVault(resetOffset = false): Promise<void> {
  if (resetOffset) pageOffset.value = 0
  const seq = ++vaultReqSeq
  vaultLoading.value = true

  const baseQuery: Record<string, string | number | boolean | undefined> = {
    track: trackFilter.value || undefined,
    handled: handledFilter.value === 'all' ? 'all' : handledFilter.value,
    q: searchQ.value.trim() || undefined,
    since_days: sinceDays.value > 0 ? sinceDays.value : undefined,
    sort: sortBy.value,
    limit: PAGE_LIMIT,
    offset: pageOffset.value,
  }

  try {
    const kindParam =
      vaultTab.value === 'netdisk'
        ? 'netdisk'
        : vaultTab.value === 'github'
          ? 'github'
          : vaultTab.value === 'sites'
            ? 'sites'
            : vaultTab.value === 'articles'
              ? (articleSubKind.value === 'all' ? 'x_and_wechat' : articleSubKind.value)
              : (leadSubKind.value === 'all' ? 'lead_and_noise' : leadSubKind.value)
    const query: Record<string, string | number | boolean | undefined> = {
      ...baseQuery,
      kind: kindParam,
      provider: vaultTab.value === 'netdisk' && providerFilter.value ? providerFilter.value : undefined,
      license_grade: vaultTab.value === 'github' && licenseFilter.value ? licenseFilter.value : undefined,
      exportable_only: vaultTab.value === 'netdisk' && exportableOnly.value ? true : undefined,
    }
    const res = await request<LinksListDTO>('GET', '/links', { query })
    if (seq !== vaultReqSeq) return
    vaultItems.value = res.items ?? []
    vaultTotal.value = res.total ?? vaultItems.value.length
    if (res.counts) vaultCounts.value = res.counts
    syncTracks(res.tracks ?? [], vaultItems.value)
    selectedIds.value = new Set([...selectedIds.value].filter((id) => vaultItems.value.some((x) => x.id === id)))
  } catch {
    /* toast */
  } finally {
    if (seq === vaultReqSeq) vaultLoading.value = false
  }
}

function syncTracks(raw: Array<string | VaultTrackOption> | undefined, items: VaultLinkDTO[]): void {
  if (Array.isArray(raw) && raw.length) {
    vaultTracks.value = raw.map((t) =>
      typeof t === 'string' ? { key: t, label: t } : { key: t.key, label: t.label || t.key, count: t.count },
    )
    return
  }
  if (!vaultTracks.value.length && items.length) {
    const seen = new Map<string, number>()
    for (const it of items) {
      for (const tk of parseTracks(it)) seen.set(tk, (seen.get(tk) ?? 0) + 1)
    }
    if (seen.size) {
      vaultTracks.value = [...seen.entries()].map(([key, count]) => ({ key, label: key, count }))
    }
  }
}

function openVaultTab(tab: VaultTab): void {
  vaultTab.value = tab
  view.value = 'vault'
}

async function refreshActive(): Promise<void> {
  await Promise.all([loadTodayGold(), loadVault(false)])
}

watch(view, (v) => {
  void router.replace({ query: { ...route.query, view: v === 'vault' ? 'vault' : undefined } })
  if (v === 'vault') void loadVault(true)
  else void loadTodayGold()
})

watch(
  () => route.query.view,
  (v) => {
    const next: ViewMode = v === 'vault' ? 'vault' : 'gold'
    if (next !== view.value) view.value = next
  },
)

watch([vaultTab, trackFilter, providerFilter, licenseFilter, articleSubKind, leadSubKind, exportableOnly, handledFilter, sinceDays, sortBy], () => {
  selectedIds.value = new Set()
  if (view.value === 'vault') void loadVault(true)
})

let searchTm: ReturnType<typeof setTimeout> | null = null
watch(searchQ, () => {
  if (searchTm) clearTimeout(searchTm)
  searchTm = setTimeout(() => {
    if (view.value === 'vault') void loadVault(true)
  }, 260)
})

onMounted(() => {
  void loadTodayGold()
  void loadVault(true)
  void loadConnectorStatus()
  void loadBatchPolicyHint()
})

// ── 状态切换与沉底 ──
async function setItemState(item: VaultLinkDTO, state: HandledState): Promise<void> {
  try {
    await request('POST', `/links/${item.id}/state`, { body: { handled_state: state } })
    item.handled_state = state
    if (drawerItem.value?.id === item.id) drawerItem.value.handled_state = state

    if (state === 'new') {
      sunkItems.value = sunkItems.value.filter((x) => x.id !== item.id)
      notify.ok('已恢复为待处理')
      await refreshActive()
    } else {
      const existsInGold =
        goldNetdisk.value.some((x) => x.id === item.id) ||
        goldGithub.value.some((x) => x.id === item.id) ||
        goldCurated.value.some((x) => x.id === item.id)
      if (existsInGold) {
        goldNetdisk.value = goldNetdisk.value.filter((x) => x.id !== item.id)
        goldGithub.value = goldGithub.value.filter((x) => x.id !== item.id)
        goldCurated.value = goldCurated.value.filter((x) => x.id !== item.id)
        if (!sunkItems.value.some((x) => x.id === item.id)) {
          sunkItems.value = [{ ...item, handled_state: state }, ...sunkItems.value]
        }
      }
      notify.ok(state === 'exported' ? '已标为已处理并自动沉底' : '已忽略并沉底')
      if (view.value === 'vault') void loadVault(false)
      void loadTodayGold()
    }
  } catch {
    /* toast */
  }
}

async function batchSetState(state: HandledState): Promise<void> {
  const ids = [...selectedIds.value]
  if (!ids.length || batchBusy.value) return
  batchBusy.value = true
  try {
    await Promise.all(ids.map((id) => request('POST', `/links/${id}/state`, { body: { handled_state: state } })))
    notify.ok(`已批量更新 ${ids.length} 条记录状态`)
    selectedIds.value = new Set()
    await refreshActive()
  } catch {
    /* toast */
  } finally {
    batchBusy.value = false
  }
}

// ── 导出动作（兼容 JSON Envelope 与文本直出） ──
async function runExport(
  format: LinksExportFormat,
  opts: { linkIds?: number[]; writeLocal?: boolean; markExported?: boolean; filenamePrefix?: string } = {},
): Promise<void> {
  const body = {
    format,
    link_ids: opts.linkIds,
    write_local_manifest: Boolean(opts.writeLocal),
    mark_exported: Boolean(opts.markExported),
    filters: !opts.linkIds?.length
      ? {
          kind: vaultTab.value === 'netdisk' ? 'netdisk' : vaultTab.value === 'github' ? 'github' : vaultTab.value === 'sites' ? 'sites' : undefined,
          provider: providerFilter.value || undefined,
          track: trackFilter.value || undefined,
          license_grade: licenseFilter.value || undefined,
          handled: handledFilter.value === 'all' ? undefined : handledFilter.value,
          q: searchQ.value.trim() || undefined,
          since_days: sinceDays.value > 0 ? sinceDays.value : undefined,
        }
      : undefined,
  }
  const res = await request<unknown>('POST', '/links/export', { body, timeoutMs: 60000 })
  const ext = format === 'manifest_json' ? 'json' : format === 'csv' ? 'csv' : format === 'txt' ? 'txt' : 'md'
  const dateTag = new Date().toISOString().slice(0, 10)
  const defaultName = `${opts.filenamePrefix ?? 'intel-bureau-links'}-${dateTag}.${ext}`

  let contentText = ''
  let filename = defaultName
  let localPath = ''
  let count: number | undefined

  if (typeof res === 'string') {
    contentText = res
  } else if (res && typeof res === 'object') {
    const obj = res as Record<string, unknown>
    if (typeof obj.filename === 'string' && obj.filename) filename = obj.filename
    if (typeof obj.local_manifest_path === 'string') localPath = obj.local_manifest_path
    else if (typeof obj.manifest_path === 'string') localPath = obj.manifest_path
    else if (typeof obj.written_path === 'string') localPath = obj.written_path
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
  if (opts.markExported) {
    selectedIds.value = new Set()
    await refreshActive()
  }
}

async function exportTodayTopNetdisk(): Promise<void> {
  if (goldExportBusy.value) return
  if (!goldNetdisk.value.length) {
    notify.info('今日公开网盘 Top10 已全部清空')
    return
  }
  goldExportBusy.value = true
  try {
    await runExport(goldExportFmt.value, {
      linkIds: goldNetdisk.value.map((x) => x.id),
      writeLocal: goldWriteLocal.value,
      markExported: false,
      filenamePrefix: 'today-top-netdisk',
    })
  } catch (e) {
    if (e instanceof ApiError && e.code === 'nda_export_blocked') ndaModalOpen.value = true
  } finally {
    goldExportBusy.value = false
  }
}

async function batchExport(format: LinksExportFormat): Promise<void> {
  const ids = [...selectedIds.value]
  if (!ids.length || batchBusy.value) return
  batchBusy.value = true
  try {
    await runExport(format, {
      linkIds: ids,
      writeLocal: format === 'manifest_json' && writeLocalManifest.value,
      markExported: markExportedAfter.value,
    })
  } catch (e) {
    if (e instanceof ApiError && e.code === 'nda_export_blocked') ndaModalOpen.value = true
  } finally {
    batchBusy.value = false
  }
}

// ── 三源历史回填 ──
async function triggerThreeSourceBackfill(): Promise<void> {
  if (backfillingThree.value) return
  backfillingThree.value = true
  try {
    const res = await request<LinksBackfillResultDTO>('POST', '/links/backfill', { body: {}, timeoutMs: 120000 })
    const st = res.stats ?? {}
    const added = st.links_created ?? st.links_added ?? st.links ?? 0
    const updated = st.links_updated ?? 0
    const scanned = (st.messages_scanned ?? 0) + (st.reports_scanned ?? 0) + (st.kb_scanned ?? 0)
    notify.ok(`三源历史回填完成：新增 ${added} 条资产${updated ? `（更新 ${updated} 条）` : ''}`, {
      detail: scanned ? `已扫描消息/报告/知识库共 ${scanned} 条记录` : '已合并历史消息、报告与知识库链接',
    })
    await refreshActive()
  } catch {
    /* toast */
  } finally {
    backfillingThree.value = false
  }
}

// ── 通用异步历史窗口补采 ──
async function openWindowBackfill(): Promise<void> {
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
      notify.ok(`历史窗口补采完成：抽取 ${job.links_extracted ?? 0} 条链接`, {
        detail: `已拉取 ${job.messages_fetched ?? 0} 条消息，新增入库 ${job.messages_inserted ?? 0} 条`,
      })
      await refreshActive()
      return
    }
    if (job.status === 'failed' || job.status === 'error') {
      bwBusy.value = false
      notify.error('历史窗口补采失败', { detail: job.error || job.detail || '请检查采集服务状态' })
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
    notify.warn('请填写有效的起止日期（开始日期不能晚于结束日期）')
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

// ── M3：批量 / 单条 AI 深度解析与可选外部连接器 ──
async function loadConnectorStatus(): Promise<void> {
  try {
    const res = await request<PanWorkbenchStatusDTO>('GET', '/links/connectors/pan-workbench/status', { silent: true })
    if (res && typeof res.enabled === 'boolean') panStatus.value = res
  } catch {
    panStatus.value = { ok: false, enabled: false, online: false, base_url: 'http://127.0.0.1:43120' }
  }
}

async function loadBatchPolicyHint(): Promise<void> {
  try {
    const s = await request<SettingsDTO>('GET', '/settings', { silent: true })
    const pol = String((s?.llm as Record<string, unknown> | undefined)?.auto_batch_policy ?? 'free_only')
    autoBatchPolicy.value = pol === 'budget_capped' ? 'budget_capped' : 'free_only'
  } catch { /* ignore */ }
}

const enrichSingleTooltip = computed(() =>
  autoBatchPolicy.value === 'free_only'
    ? '显式触发单条 AI 深度解析（当前策略：仅限免费白名单模型 free_only，不自动扣费；GitHub 仓核验协议与 README 隐雷，文章/站点生成干货卡与画像）'
    : '显式触发单条 AI 深度解析（当前策略：按日预算上限放行 budget_capped；单条解析将计入日配额，解析后会展示费率提示）',
)

function patchLinkInLists(updated: VaultLinkDTO): void {
  const applyPatch = (arr: VaultLinkDTO[]) => {
    const idx = arr.findIndex((x) => x.id === updated.id)
    if (idx >= 0) {
      arr.splice(idx, 1, {
        ...arr[idx],
        ...updated,
        mentions: updated.mentions?.length ? updated.mentions : arr[idx]!.mentions,
        child_links: updated.child_links?.length ? updated.child_links : arr[idx]!.child_links,
      })
    }
  }
  applyPatch(vaultItems.value)
  applyPatch(goldNetdisk.value)
  applyPatch(goldGithub.value)
  applyPatch(goldCurated.value)
}

async function triggerEnrichBatch(): Promise<void> {
  if (enrichBatchBusy.value) return
  enrichBatchBusy.value = true
  try {
    const res = await request<LinkEnrichBatchResultDTO>('POST', '/links/enrich-batch', {
      body: { limit: 20 },
      timeoutMs: 120000,
    })
    const enriched = res.enriched ?? res.updated ?? 0
    const skipped = res.skipped ?? 0
    const blockedPaid = res.blocked_paid ?? 0
    const failed = res.failed ?? 0
    const details: string[] = []
    if (typeof res.processed === 'number') details.push(`处理 ${res.processed} 条`)
    if (blockedPaid > 0) details.push(`已拦截付费调用 ${blockedPaid} 次`)
    if (failed > 0) details.push(`失败 ${failed} 条`)
    if (typeof res.tokens_used === 'number' && res.tokens_used > 0) details.push(`消耗 ${res.tokens_used} tokens`)
    notify.ok(`后台异步增强完成：增强 ${enriched} 条，跳过 ${skipped} 条`, {
      detail: details.length ? details.join(' · ') : '已遵守免费白名单与限流策略',
    })
    if (Array.isArray(res.items)) {
      for (const it of res.items) patchLinkInLists(it)
    }
    await refreshActive()
  } catch {
    /* toast handled by client */
  } finally {
    enrichBatchBusy.value = false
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
    patchLinkInLists(merged)
    if (res.skipped) {
      notify.info('已完成核对（本次未消耗额外额度）', { detail: res.reason || res.estimated_cost_note || undefined })
    } else {
      notify.ok('AI 深度解析完成', {
        detail: res.estimated_cost_note || '已刷新协议灯、隐雷提醒与结构化画像',
      })
    }
    void refreshActive()
  } catch {
    /* toast handled by client */
  } finally {
    enrichSingleBusyId.value = null
  }
}

const selectedItems = computed(() => vaultItems.value.filter((x) => selectedIds.value.has(x.id)))
const selectedCoreNetdisks = computed(() =>
  selectedItems.value.filter((x) => x.kind === 'netdisk' && CORE_PAN_PROVIDERS.has(String(x.provider ?? '').toLowerCase())),
)
const selectedExtendedNetdisks = computed(() =>
  selectedItems.value.filter((x) => x.kind === 'netdisk' && EXTENDED_PAN_PROVIDERS.has(String(x.provider ?? '').toLowerCase())),
)
const selectedRelaySkipped = computed(() =>
  selectedItems.value.filter((x) => x.kind !== 'netdisk' || x.exportable === false),
)
const selectedExpandableSources = computed(() =>
  selectedItems.value.filter((x) => x.kind === 'pan_search' || x.kind === 'tg_channel'),
)
const showExpandSourcesBtn = computed(
  () => connectorEnabled.value && vaultTab.value === 'sites' && selectedExpandableSources.value.length > 0,
)

function openPanRelayConfirm(): void {
  panRelayResult.value = null
  panRelayDryOnly.value = false
  panRelayOpen.value = true
}

function toggleRelayTarget(prov: string): void {
  panRelayTargets.value = panRelayTargets.value.includes(prov)
    ? panRelayTargets.value.filter((x) => x !== prov)
    : [...panRelayTargets.value, prov]
}

async function confirmPanRelay(): Promise<void> {
  const ids = [...selectedIds.value]
  if (!ids.length || panRelayBusy.value) return
  panRelayBusy.value = true
  try {
    const res = await request<PanCheckAndRelayResultDTO>('POST', '/links/connectors/pan-workbench/check-and-relay', {
      body: {
        link_ids: ids,
        target_providers: panRelayTargets.value.length ? panRelayTargets.value : undefined,
        dry_check_only: panRelayDryOnly.value,
      },
      timeoutMs: 90000,
    })
    panRelayResult.value = res
    const coreCnt = res.core_relayed?.length ?? 0
    const extCnt = res.extended_checked?.length ?? 0
    const skipCnt = res.skipped_blocked?.length ?? 0
    notify.ok(
      `四线分流完成：核心盘 ${coreCnt} 条 · 扩展盘 ${extCnt} 条`,
      {
        detail: `${res.task_id ? `任务 ${res.task_id} · ` : ''}跳过/拦截 ${skipCnt} 条`,
      },
    )
    await refreshActive()
  } catch (e) {
    if (e instanceof ApiError && e.code === 'nda_export_blocked') {
      panRelayOpen.value = false
      ndaModalOpen.value = true
    }
  } finally {
    panRelayBusy.value = false
  }
}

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
    await refreshActive()
  } catch {
    /* toast */
  } finally {
    sourceImportCommitting.value = false
  }
}

// ── 抽屉逻辑 ──
async function openDrawer(item: VaultLinkDTO): Promise<void> {
  drawerItem.value = item
  drawerChildSel.value = new Set()
  drawerCostNote.value = item.estimated_cost_note ?? ''
  if (!item.mentions?.length && !getChildLinks(item).length) {
    try {
      const res = await request<{ item?: VaultLinkDTO } & VaultLinkDTO>('GET', `/links/${item.id}`, { silent: true })
      const full = res.item ?? res
      if (full && typeof full.id === 'number' && drawerItem.value?.id === item.id) {
        drawerItem.value = full
      }
    } catch { /* 若后端仅列表返回上下文，静默保留已有条目 */ }
  }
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
    notify.warn('请先勾选至少一条二跳子链接')
    return
  }
  try {
    await runExport(format, { linkIds: ids, filenamePrefix: 'sub-links' })
  } catch (e) {
    if (e instanceof ApiError && e.code === 'nda_export_blocked') ndaModalOpen.value = true
  }
}

// ── 表格选择与分页 ──
const allVaultChecked = computed(
  () => vaultItems.value.length > 0 && vaultItems.value.every((x) => selectedIds.value.has(x.id)),
)
function toggleSelectAll(): void {
  if (allVaultChecked.value) selectedIds.value = new Set()
  else selectedIds.value = new Set(vaultItems.value.map((x) => x.id))
}
function toggleRow(id: number): void {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
}

const currentPage = computed(() => Math.floor(pageOffset.value / PAGE_LIMIT) + 1)
const totalPages = computed(() => Math.max(1, Math.ceil(vaultTotal.value / PAGE_LIMIT)))
function goPage(delta: number): void {
  const nextOff = Math.max(0, pageOffset.value + delta * PAGE_LIMIT)
  if (nextOff === pageOffset.value || nextOff >= vaultTotal.value) return
  pageOffset.value = nextOff
  void loadVault(false)
}

const tabOptions = computed<{ value: VaultTab; label: string; count: number }[]>(() => [
  { value: 'netdisk', label: '网盘宝库', count: vaultCounts.value.netdisk },
  { value: 'github', label: 'GitHub 绿灯榜', count: vaultCounts.value.github },
  { value: 'articles', label: 'X & 公众号干货', count: vaultCounts.value.x + vaultCounts.value.wechat_article },
  { value: 'sites', label: '精品网站与搜盘·频道', count: vaultCounts.value.sites },
  { value: 'leads', label: '疑似线索与噪音池', count: vaultCounts.value.manual_lead + vaultCounts.value.noise },
])

onBeforeUnmount(() => {
  stopBwPoll()
  if (searchTm) clearTimeout(searchTm)
})
</script>

<template>
  <div class="page rv">
    <!-- 顶部主切换与核心工具条 -->
    <header class="rv-top">
      <div class="rv-switch">
        <SegPicker
          v-model="view"
          :options="[
            { value: 'gold', label: '今日 5 分钟金矿' },
            { value: 'vault', label: '全量 5 类金库' },
          ]"
        />
        <span class="rv-sub">自动从公开白名单群、历史报告与知识库聚合链接资产（涉密 NDA 群默认硬隔离）</span>
      </div>
      <div class="rv-tools">
        <button type="button" class="btn sm" @click="pasteModalOpen = true">
          <Icon name="edit" :size="13" />手动贴正文挖链
        </button>
        <button
          type="button"
          class="btn sm"
          :disabled="enrichBatchBusy"
          :title="enrichSingleTooltip"
          @click="triggerEnrichBatch"
        >
          <Icon name="bolt" :size="13" :class="{ spin: enrichBatchBusy }" />
          {{ enrichBatchBusy ? '异步增强中…' : '后台异步增强（免费额度）' }}
        </button>
        <button type="button" class="btn sm" :disabled="backfillingThree" @click="triggerThreeSourceBackfill">
          <Icon name="database" :size="13" :class="{ spin: backfillingThree }" />
          {{ backfillingThree ? '三源回填中…' : '三源历史回填' }}
        </button>
        <button type="button" class="btn sm" @click="openWindowBackfill">
          <Icon name="refresh" :size="13" />历史窗口补采
        </button>
        <button
          type="button"
          class="btn sm"
          :class="goldStats.unauthorized_netdisk_groups > 0 ? 'primary' : ''"
          @click="ndaModalOpen = true"
        >
          <Icon name="shield" :size="13" />
          出口群授权（NDA闸）
          <b v-if="goldStats.unauthorized_netdisk_groups > 0" class="gate-cnt num">
            {{ goldStats.unauthorized_netdisk_groups }}
          </b>
        </button>
      </div>
    </header>

    <!-- ══════════════════ 视图 1：今日 5 分钟金矿（默认） ══════════════════ -->
    <template v-if="view === 'gold'">
      <!-- 3 步轻量化清零条 -->
      <section class="steps-bar" aria-label="每日清零流程">
        <div class="step-card">
          <span class="step-idx disp">STEP 01</span>
          <div class="step-txt">
            <b>扫 Top10 公开网盘</b>
            <span>当前待核对 <i class="num c-cyan">{{ goldNetdisk.length }}</i> 条高热网盘</span>
          </div>
        </div>
        <Icon name="chevronRight" :size="15" class="step-arrow" />
        <div class="step-card">
          <span class="step-idx disp">STEP 02</span>
          <div class="step-txt">
            <b>一键导出 / 复制提取码</b>
            <span>独立提取码按钮 + 授权闸安全打包</span>
          </div>
        </div>
        <Icon name="chevronRight" :size="15" class="step-arrow" />
        <div class="step-card">
          <span class="step-idx disp">STEP 03</span>
          <div class="step-txt">
            <b>标为已处理自动沉底</b>
            <span>本轮已清零 <i class="num c-green">{{ sunkItems.length }}</i> 条</span>
          </div>
        </div>
        <span class="spacer" />
        <div class="gold-kpis">
          <span>公开网盘 <b class="num">{{ goldStats.public_netdisk }}</b></span>
          <span>可安全导出 <b class="num c-green">{{ goldStats.exportable_netdisk }}</b></span>
          <span>金库总资产 <b class="num">{{ goldStats.total_links }}</b></span>
        </div>
      </section>

      <!-- 未授权含盘群醒目引导条 -->
      <div v-if="goldStats.unauthorized_netdisk_groups > 0" class="nda-banner" role="alert">
        <Icon name="alert" :size="16" class="b-ico" />
        <div class="b-msg">
          <strong>检测到 {{ goldStats.unauthorized_netdisk_groups }} 个包含网盘的白名单群尚未开启出口授权：</strong>
          为确保付费课程、签约内部群不误入导出清单，未逐群授权的网盘会被出口闸拦截。请核对并放行公开交流群。
        </div>
        <button type="button" class="btn sm primary" @click="ndaModalOpen = true">
          <Icon name="shield" :size="13" />立即授权公开群
        </button>
      </div>

      <!-- 三块精选金矿卡片 -->
      <div class="gold-grid">
        <!-- 卡片 1：今日公开网盘 Top10 -->
        <HudPanel lite title="今日公开网盘 Top10" code="NETDISK TOP 10" class="gold-card span-2">
          <template #actions>
            <div class="card-export">
              <select v-model="goldExportFmt" class="select sm-sel" aria-label="导出格式">
                <option value="manifest_json">Manifest JSON</option>
                <option value="csv">CSV 表格</option>
                <option value="txt">TXT 清单</option>
              </select>
              <label v-if="goldExportFmt === 'manifest_json'" class="chk-inline">
                <input v-model="goldWriteLocal" type="checkbox" />
                <span>写入本地清单</span>
              </label>
              <button
                type="button"
                class="btn sm primary"
                :disabled="goldExportBusy || !goldNetdisk.length"
                @click="exportTodayTopNetdisk"
              >
                <Icon name="download" :size="13" />
                {{ goldExportBusy ? '导出中…' : '一键导出今日公开网盘' }}
              </button>
            </div>
          </template>

          <div v-if="goldLoading" class="empty">正在聚合今日公开网盘…</div>
          <div v-else-if="!goldNetdisk.length" class="empty">
            <span>今日公开网盘 Top10 已全部清零</span>
            <button type="button" class="btn sm" @click="view = 'vault'">查看全量网盘宝库</button>
          </div>
          <div v-else class="nd-list">
            <article v-for="item in goldNetdisk" :key="item.id" class="nd-row" @click="openDrawer(item)">
              <div class="nd-main">
                <div class="nd-head">
                  <span class="badge cyan">{{ providerLabel(item.provider) }}</span>
                  <span class="nd-ttl">{{ item.title || item.norm_url }}</span>
                  <span v-if="item.exportable === false" class="badge amber" title="该条来源群尚未在出口闸开启授权">待授权导出</span>
                  <span v-else class="badge green">已过出口闸</span>
                </div>
                <div class="nd-quote">
                  <span class="grp-tag">{{ getGroupName(item) }}</span>
                  <span class="qt">{{ getQuote(item) || item.norm_url }}</span>
                </div>
              </div>
              <div class="nd-ops" @click.stop>
                <div v-if="item.passcode" class="code-chip">
                  <span class="clbl">{{ item.passcode_confidence === 'inferred' ? '推算码' : '提取码' }}</span>
                  <b class="num">{{ item.passcode }}</b>
                  <CopyButton :text="item.passcode" what="提取码" />
                </div>
                <div v-else-if="item.share_token" class="code-chip">
                  <span class="clbl">口令</span>
                  <CopyButton :text="item.share_token" label="复制口令" what="口令" />
                </div>
                <CopyButton :text="item.norm_url" label="复制链" what="链接" />
                <a
                  v-if="safeUrl(item.norm_url)"
                  :href="safeUrl(item.norm_url)!"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="btn ghost sm icon"
                  title="打开链接"
                ><Icon name="external" :size="13" /></a>
                <button type="button" class="btn sm" title="标为已处理并沉底" @click="setItemState(item, 'exported')">
                  <Icon name="check" :size="12" />已处理
                </button>
                <button type="button" class="btn ghost sm" title="忽略此条并沉底" @click="setItemState(item, 'ignored')">忽略</button>
              </div>
            </article>
          </div>

          <!-- 自动沉底区 -->
          <div v-if="sunkItems.length" class="sunk-box">
            <button type="button" class="sunk-toggle" @click="sunkExpanded = !sunkExpanded">
              <Icon :name="sunkExpanded ? 'chevronDown' : 'chevronRight'" :size="13" />
              <span>已处理 / 已忽略沉底（<b class="num">{{ sunkItems.length }}</b> 条）</span>
            </button>
            <div v-if="sunkExpanded" class="sunk-list">
              <div v-for="s in sunkItems" :key="s.id" class="sunk-row">
                <span class="badge grey">{{ s.handled_state === 'exported' ? '已处理' : '已忽略' }}</span>
                <span class="s-ttl ellipsis">{{ s.title || s.norm_url }}</span>
                <button type="button" class="btn ghost sm" @click="setItemState(s, 'new')">撤销恢复</button>
              </div>
            </div>
          </div>
        </HudPanel>

        <!-- 卡片 2：今日绿灯开源 GitHub Top5 -->
        <HudPanel lite title="今日绿灯开源 GitHub Top5" code="GITHUB GREEN TOP 5" class="gold-card">
          <template #actions>
            <button type="button" class="btn ghost sm" @click="openVaultTab('github')">查看全部</button>
          </template>
          <div v-if="goldLoading" class="empty">加载中…</div>
          <div v-else-if="!goldGithub.length" class="empty">今日暂未收录新的绿灯开源项目</div>
          <div v-else class="gh-list">
            <article v-for="item in goldGithub" :key="item.id" class="gh-row" @click="openDrawer(item)">
              <div class="gh-top">
                <span class="gh-ttl">{{ item.title || item.norm_url }}</span>
                <span class="stars num">
                  <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                    <path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9z" />
                  </svg>
                  {{ getStars(item) !== null ? fmtCompact(getStars(item)!) : '—' }}
                </span>
                <span v-if="getLanguage(item)" class="badge grey">{{ getLanguage(item) }}</span>
                <span v-if="hasWinPackage(item)" class="badge cyan">Win 绿色包</span>
                <span class="badge" :class="licenseBadgeInfo(item).cls">
                  <i class="lic-dot" :style="{ background: licenseBadgeInfo(item).dotColor }" />
                  {{ licenseBadgeInfo(item).label }}
                </span>
              </div>
              <p class="gh-desc">{{ item.summary_cn || '暂无中文简介' }}</p>
              <div class="gh-ops" @click.stop>
                <button type="button" class="btn sm" @click="copyAttribution(item)">
                  <Icon name="copy" :size="12" />复制来源声明.txt
                </button>
                <button type="button" class="btn sm" @click="downloadAttribution(item)">
                  <Icon name="download" :size="12" />下载来源声明
                </button>
                <span class="spacer" />
                <button type="button" class="btn ghost sm" @click="setItemState(item, 'exported')">已处理</button>
                <button type="button" class="btn ghost sm" @click="setItemState(item, 'ignored')">忽略</button>
              </div>
            </article>
          </div>
        </HudPanel>

        <!-- 卡片 3：今日精选干货与精品站 Top5 -->
        <HudPanel lite title="今日精选干货与精品站 Top5" code="CURATED & 2-HOP" class="gold-card">
          <template #actions>
            <button type="button" class="btn ghost sm" @click="openVaultTab('articles')">查看全部</button>
          </template>
          <div v-if="goldLoading" class="empty">加载中…</div>
          <div v-else-if="!goldCurated.length" class="empty">今日暂无新的精选干货或站点</div>
          <div v-else class="cur-list">
            <article v-for="item in goldCurated" :key="item.id" class="cur-row" @click="openDrawer(item)">
              <div class="cur-top">
                <span class="badge violet">{{ KIND_LABELS[item.kind] ?? item.kind }}</span>
                <span v-if="isTwoHop(item)" class="badge cyan">
                  <Icon name="link" :size="11" />
                  {{ getChildCount(item) ? `二跳挖出 ${getChildCount(item)} 条隐藏链` : '二次深挖链' }}
                </span>
                <span class="cur-grp">{{ getGroupName(item) }}</span>
              </div>
              <div class="cur-ttl">{{ item.title || item.norm_url }}</div>
              <p class="cur-desc">{{ item.summary_cn || getQuote(item) || item.norm_url }}</p>
              <div class="cur-ops" @click.stop>
                <a
                  v-if="safeUrl(item.norm_url)"
                  :href="safeUrl(item.norm_url)!"
                  target="_blank"
                  rel="noopener noreferrer"
                  class="btn sm"
                ><Icon name="external" :size="12" />访问原文</a>
                <span class="spacer" />
                <button type="button" class="btn ghost sm" @click="setItemState(item, 'exported')">已处理</button>
                <button type="button" class="btn ghost sm" @click="setItemState(item, 'ignored')">忽略</button>
              </div>
            </article>
          </div>
        </HudPanel>
      </div>
    </template>

    <!-- ══════════════════ 视图 2：全量 5 类金库 ══════════════════ -->
    <template v-else>
      <!-- 5 个分段 Tab -->
      <div class="v-tabs" role="tablist" aria-label="资源分类">
        <button
          v-for="t in tabOptions"
          :key="t.value"
          type="button"
          role="tab"
          class="v-tab"
          :class="{ on: vaultTab === t.value }"
          :aria-selected="vaultTab === t.value"
          @click="vaultTab = t.value"
        >
          <span>{{ t.label }}</span>
          <b class="num">{{ t.count }}</b>
        </button>
      </div>

      <!-- 动态赛道胶囊（严格由后端 tracks 返回渲染） -->
      <div v-if="vaultTracks.length" class="track-bar" aria-label="赛道分类筛选">
        <span class="tb-lbl">分类赛道</span>
        <button type="button" class="t-pill" :class="{ on: trackFilter === '' }" @click="trackFilter = ''">全部赛道</button>
        <button
          v-for="tr in vaultTracks"
          :key="tr.key"
          type="button"
          class="t-pill"
          :class="{ on: trackFilter === tr.key }"
          @click="trackFilter = trackFilter === tr.key ? '' : tr.key"
        >
          {{ tr.label }}
          <b v-if="tr.count !== undefined" class="num">{{ tr.count }}</b>
        </button>
      </div>

      <!-- 多维筛选工具栏 -->
      <div class="v-toolbar">
        <div class="v-search">
          <Icon name="search" :size="14" />
          <input v-model="searchQ" class="input" placeholder="搜索标题、网址、提取码、摘要或群名" aria-label="搜索资源金库" />
        </div>

        <select v-if="vaultTab === 'netdisk'" v-model="providerFilter" class="select sm-w" aria-label="筛选网盘平台">
          <option v-for="p in NETDISK_PROVIDERS" :key="p.value" :value="p.value">{{ p.label }}</option>
        </select>

        <div v-if="vaultTab === 'netdisk'" class="sw-pill">
          <HudSwitch v-model="exportableOnly" label="仅看可安全导出" />
        </div>

        <select v-if="vaultTab === 'github'" v-model="licenseFilter" class="select sm-w" aria-label="筛选开源协议等级">
          <option value="">全部协议等级</option>
          <option value="green">绿灯可商用</option>
          <option value="yellow">黄灯需注明</option>
          <option value="red">红灯禁商用</option>
          <option value="unknown">灰态待核验</option>
        </select>

        <SegPicker
          v-if="vaultTab === 'articles'"
          v-model="articleSubKind"
          :options="[
            { value: 'all', label: '全部干货' },
            { value: 'x', label: 'X 推文' },
            { value: 'wechat_article', label: '公众号' },
          ]"
        />

        <SegPicker
          v-if="vaultTab === 'leads'"
          v-model="leadSubKind"
          :options="[
            { value: 'all', label: '全部' },
            { value: 'manual_lead', label: '疑似线索' },
            { value: 'noise', label: '噪音池' },
          ]"
        />

        <select v-model="handledFilter" class="select xs-w" aria-label="处理状态">
          <option value="all">全部状态</option>
          <option value="new">待处理</option>
          <option value="exported">已导出/已处理</option>
          <option value="ignored">已忽略</option>
        </select>

        <select v-model.number="sinceDays" class="select xs-w" aria-label="时间范围">
          <option :value="0">全部时间</option>
          <option :value="1">近 24 小时</option>
          <option :value="7">近 7 天</option>
          <option :value="30">近 30 天</option>
        </select>

        <select v-model="sortBy" class="select xs-w" aria-label="排序方式">
          <option value="recent">最新发现</option>
          <option value="mentions">群热度优先</option>
          <option value="stars">GitHub 星数</option>
        </select>

        <span class="spacer" />
        <button
          v-if="showExpandSourcesBtn"
          type="button"
          class="btn sm primary"
          :disabled="sourceImportProbing"
          @click="probeExpandSources"
        >
          <Icon name="globe" :size="13" />
          {{ sourceImportProbing ? '正在探测源站…' : `一键扩充外部搜盘源 (${selectedExpandableSources.length})` }}
        </button>
        <span class="dim num">共 {{ vaultTotal }} 条</span>
      </div>

      <!-- 主表格 -->
      <div class="v-table-wrap">
        <table class="tbl v-tbl">
          <thead>
            <tr>
              <th style="width: 36px">
                <input type="checkbox" :checked="allVaultChecked" aria-label="全选当前页" @change="toggleSelectAll" />
              </th>
              <th style="width: 110px">类型 / 平台</th>
              <th>资源标题与地址</th>
              <th v-if="vaultTab === 'netdisk'" style="width: 150px">提取码 / 口令</th>
              <th v-if="vaultTab === 'github'" style="width: 190px">协议灯与星数</th>
              <th v-if="vaultTab === 'articles' || vaultTab === 'sites'" style="width: 120px">深挖线索</th>
              <th style="width: 165px">来源群与热度</th>
              <th style="width: 96px">状态</th>
              <th style="width: 120px" class="r">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="vaultLoading">
              <td :colspan="vaultTab === 'leads' ? 6 : 7"><div class="empty">正在检索全量资源金库…</div></td>
            </tr>
            <tr v-else-if="!vaultItems.length">
              <td :colspan="vaultTab === 'leads' ? 6 : 7"><div class="empty">当前筛选条件下暂无匹配链接，可尝试切换赛道或触发「三源历史回填」。</div></td>
            </tr>
            <tr
              v-for="item in vaultItems"
              v-else
              :key="item.id"
              class="v-row"
              :class="{ sel: selectedIds.has(item.id), dimmed: item.handled_state !== 'new' }"
              @click="openDrawer(item)"
            >
              <td @click.stop>
                <input
                  type="checkbox"
                  :checked="selectedIds.has(item.id)"
                  :aria-label="`选择 ${item.title || item.norm_url}`"
                  @change="toggleRow(item.id)"
                />
              </td>
              <td>
                <div class="kind-col">
                  <span class="badge cyan">{{ item.kind === 'netdisk' ? providerLabel(item.provider) : (KIND_LABELS[item.kind] ?? item.kind) }}</span>
                  <span v-if="item.kind === 'netdisk' && item.exportable === false" class="mini-warn">未授权群</span>
                </div>
              </td>
              <td>
                <div class="ttl-main">
                  <span class="ttl-txt">{{ item.title || item.norm_url }}</span>
                  <span v-if="item.risk_flag === 'blocked'" class="badge red">风控拦截</span>
                </div>
                <div class="ttl-sub">
                  <span class="u num">{{ item.norm_url }}</span>
                  <span v-if="item.summary_cn" class="sum">{{ item.summary_cn }}</span>
                </div>
                <div v-if="parseTracks(item).length" class="tr-row">
                  <span v-for="tk in parseTracks(item)" :key="tk" class="chip">{{ trackLabel(tk) }}</span>
                </div>
              </td>
              <td v-if="vaultTab === 'netdisk'" @click.stop>
                <div v-if="item.passcode" class="code-chip">
                  <b class="num">{{ item.passcode }}</b>
                  <CopyButton :text="item.passcode" what="提取码" />
                </div>
                <div v-else-if="item.share_token" class="code-chip">
                  <CopyButton :text="item.share_token" label="复制口令" what="口令" />
                </div>
                <span v-else class="dim">无提取码</span>
              </td>
              <td v-if="vaultTab === 'github'">
                <div class="gh-cell">
                  <span class="badge" :class="licenseBadgeInfo(item).cls">
                    <i class="lic-dot" :style="{ background: licenseBadgeInfo(item).dotColor }" />
                    {{ licenseBadgeInfo(item).label }}
                  </span>
                  <div class="gh-sub-meta num">
                    <span class="stars">
                      <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                        <path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9z" />
                      </svg>
                      {{ getStars(item) !== null ? fmtCompact(getStars(item)!) : '—' }}
                    </span>
                    <span v-if="getLanguage(item)">{{ getLanguage(item) }}</span>
                    <span v-if="hasWinPackage(item)" class="c-cyan">Win绿色包</span>
                  </div>
                </div>
              </td>
              <td v-if="vaultTab === 'articles' || vaultTab === 'sites'">
                <span v-if="isTwoHop(item)" class="badge cyan">
                  {{ getChildCount(item) ? `${getChildCount(item)} 条隐藏链` : '二跳深挖' }}
                </span>
                <span v-else class="dim">直达正文</span>
              </td>
              <td>
                <div class="src-cell">
                  <span class="src-grp">{{ getGroupName(item) }}</span>
                  <span class="src-tm num">提及 {{ item.mention_count ?? 1 }} 次 · {{ fmtAgo(item.last_seen_at) }}</span>
                </div>
              </td>
              <td>
                <span class="badge" :class="item.handled_state === 'exported' ? 'green' : item.handled_state === 'ignored' ? 'grey' : 'cyan'">
                  {{ item.handled_state === 'exported' ? '已处理' : item.handled_state === 'ignored' ? '已忽略' : '待处理' }}
                </span>
              </td>
              <td class="r" @click.stop>
                <div class="row-acts">
                  <a
                    v-if="safeUrl(item.norm_url)"
                    :href="safeUrl(item.norm_url)!"
                    target="_blank"
                    rel="noopener noreferrer"
                    class="btn ghost sm icon"
                    title="打开链接"
                  ><Icon name="external" :size="13" /></a>
                  <button
                    v-if="item.handled_state === 'new'"
                    type="button"
                    class="btn ghost sm"
                    @click="setItemState(item, 'exported')"
                  >已处理</button>
                  <button
                    v-else
                    type="button"
                    class="btn ghost sm"
                    @click="setItemState(item, 'new')"
                  >恢复</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 分页条 -->
      <div class="pager">
        <span class="dim num">第 {{ currentPage }} / {{ totalPages }} 页（共 {{ vaultTotal }} 条）</span>
        <span class="spacer" />
        <button type="button" class="btn sm" :disabled="pageOffset <= 0" @click="goPage(-1)">上一页</button>
        <button type="button" class="btn sm" :disabled="pageOffset + PAGE_LIMIT >= vaultTotal" @click="goPage(1)">下一页</button>
      </div>

      <!-- 底部浮现批量操作条 -->
      <Transition name="fade">
        <div v-if="selectedIds.size" class="batch-bar">
          <span class="batch-cnt">已选 <b class="num">{{ selectedIds.size }}</b> 条</span>
          <button type="button" class="btn ghost sm" @click="selectedIds = new Set()">清空</button>
          <span class="sep-v" />
          <label class="chk-inline">
            <input v-model="writeLocalManifest" type="checkbox" />
            <span>写入本地 local_manifest</span>
          </label>
          <label class="chk-inline">
            <input v-model="markExportedAfter" type="checkbox" />
            <span>导出后标为已导出</span>
          </label>
          <span class="spacer" />
          <button type="button" class="btn sm primary" :disabled="batchBusy" @click="batchExport('manifest_json')">Manifest JSON</button>
          <button type="button" class="btn sm" :disabled="batchBusy" @click="batchExport('csv')">CSV</button>
          <button type="button" class="btn sm" :disabled="batchBusy" @click="batchExport('txt')">TXT</button>
          <button type="button" class="btn sm" :disabled="batchBusy" @click="batchExport('bundle_md')">开源合规整理单 MD</button>
          <template v-if="connectorEnabled">
            <span class="sep-v" />
            <button
              type="button"
              class="btn sm primary"
              :disabled="batchBusy || panRelayBusy"
              @click="openPanRelayConfirm"
            >
              <Icon name="cloud" :size="13" />测活并转存换链（四线分流）
            </button>
            <button
              v-if="showExpandSourcesBtn"
              type="button"
              class="btn sm primary"
              :disabled="batchBusy || sourceImportProbing"
              @click="probeExpandSources"
            >
              <Icon name="globe" :size="13" />一键扩充外部搜盘源
            </button>
          </template>
          <span class="sep-v" />
          <button type="button" class="btn sm" :disabled="batchBusy" @click="batchSetState('exported')">标为已导出</button>
          <button type="button" class="btn ghost sm" :disabled="batchBusy" @click="batchSetState('ignored')">忽略</button>
        </div>
      </Transition>
    </template>

    <!-- ══════════════════ 右侧详情抽屉 ══════════════════ -->
    <Drawer
      :open="!!drawerItem"
      :title="drawerItem?.title || drawerItem?.norm_url || '资源详情'"
      :code="drawerItem ? (KIND_LABELS[drawerItem.kind] ?? drawerItem.kind).toUpperCase() : undefined"
      :width="600"
      @close="drawerItem = null"
    >
      <template v-if="drawerItem" #actions>
        <button
          type="button"
          class="btn sm"
          :disabled="enrichSingleBusyId === drawerItem.id"
          :title="enrichSingleTooltip"
          @click="enrichSingle(drawerItem)"
        >
          <Icon name="bolt" :size="13" :class="{ spin: enrichSingleBusyId === drawerItem.id }" />
          {{ enrichSingleBusyId === drawerItem.id ? '解析中…' : 'AI 深度解析' }}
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
          <span class="badge cyan">{{ drawerItem.kind === 'netdisk' ? providerLabel(drawerItem.provider) : (KIND_LABELS[drawerItem.kind] ?? drawerItem.kind) }}</span>
          <span v-if="drawerItem.kind === 'github'" class="badge" :class="licenseBadgeInfo(drawerItem).cls">
            {{ licenseBadgeInfo(drawerItem).label }}
          </span>
          <span v-if="hasWinPackage(drawerItem)" class="badge cyan">Win 绿色包</span>
          <span v-if="isTwoHop(drawerItem)" class="badge violet">二跳深挖资产</span>
          <span class="badge" :class="drawerItem.exportable === false ? 'amber' : 'green'">
            {{ drawerItem.exportable === false ? '未过出口授权闸' : '可安全导出' }}
          </span>
          <span
            class="badge"
            :class="autoBatchPolicy === 'free_only' ? 'green' : 'amber'"
            :title="enrichSingleTooltip"
          >
            {{ autoBatchPolicy === 'free_only' ? '免费白名单模式' : '按日预算上限模式' }}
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
          </div>
        </div>

        <div v-if="drawerItem.summary_cn" class="dw-sec">
          <h4>摘要说明</h4>
          <p class="dw-p">{{ drawerItem.summary_cn }}</p>
        </div>

        <div v-if="getReadmeWarnings(drawerItem).length" class="callout warn">
          <b>README 隐雷与合规警告：</b>
          <ul class="warn-list">
            <li v-for="(w, wi) in getReadmeWarnings(drawerItem)" :key="wi">{{ w }}</li>
          </ul>
        </div>

        <!-- 5 类文章干货卡要点 -->
        <div v-if="getArticleCard(drawerItem)" class="dw-insight-card">
          <div class="dw-sec-head">
            <h4>文章干货卡要点</h4>
            <span class="badge violet">{{ getArticleCard(drawerItem)!.label }}</span>
          </div>
          <p v-if="getArticleCard(drawerItem)!.summary" class="dw-p">{{ getArticleCard(drawerItem)!.summary }}</p>
          <ul v-if="getArticleCard(drawerItem)!.points.length" class="insight-list">
            <li v-for="(pt, pi) in getArticleCard(drawerItem)!.points" :key="pi">{{ pt }}</li>
          </ul>
          <div v-if="getArticleCard(drawerItem)!.tips.length" class="insight-tips">
            <span v-for="(tp, ti) in getArticleCard(drawerItem)!.tips" :key="ti" class="chip">{{ tp }}</span>
          </div>
        </div>

        <!-- 网站功能画像 -->
        <div v-if="getSiteProfile(drawerItem)" class="dw-insight-card">
          <div class="dw-sec-head">
            <h4>网站功能画像</h4>
            <span class="badge cyan">{{ getSiteProfile(drawerItem)!.categoryLabel }}</span>
          </div>
          <p v-if="getSiteProfile(drawerItem)!.coreFunction" class="dw-p">{{ getSiteProfile(drawerItem)!.coreFunction }}</p>
          <div v-if="getSiteProfile(drawerItem)!.targetUsers || getSiteProfile(drawerItem)!.pricingHint" class="site-meta-row">
            <span v-if="getSiteProfile(drawerItem)!.targetUsers">适用对象：<b>{{ getSiteProfile(drawerItem)!.targetUsers }}</b></span>
            <span v-if="getSiteProfile(drawerItem)!.pricingHint">访问说明：<b>{{ getSiteProfile(drawerItem)!.pricingHint }}</b></span>
          </div>
          <div v-if="getSiteProfile(drawerItem)!.highlights.length" class="insight-tips">
            <span v-for="(hl, hi) in getSiteProfile(drawerItem)!.highlights" :key="hi" class="chip">{{ hl }}</span>
          </div>
        </div>

        <div v-if="drawerItem.kind === 'github'" class="dw-sec">
          <h4>开源合规声明</h4>
          <div class="row">
            <button type="button" class="btn sm" @click="copyAttribution(drawerItem)">
              <Icon name="copy" :size="13" />复制 来源声明.txt
            </button>
            <button type="button" class="btn sm primary" @click="downloadAttribution(drawerItem)">
              <Icon name="download" :size="13" />下载 来源声明.txt
            </button>
          </div>
        </div>

        <!-- 二跳挖出的子链接列表 -->
        <div v-if="getChildLinks(drawerItem).length" class="dw-sec">
          <div class="dw-sec-head">
            <h4>二跳挖出子链接（<b class="num">{{ getChildLinks(drawerItem).length }}</b> 条）</h4>
            <div v-if="drawerChildSel.size" class="row">
              <button type="button" class="btn sm primary" @click="exportDrawerChildren('manifest_json')">导出勾选 JSON</button>
              <button type="button" class="btn sm" @click="exportDrawerChildren('txt')">导出 TXT</button>
            </div>
          </div>
          <div class="child-list">
            <div v-for="ch in getChildLinks(drawerItem)" :key="ch.id || ch.norm_url" class="child-row">
              <input
                v-if="ch.id"
                type="checkbox"
                :checked="drawerChildSel.has(ch.id)"
                :aria-label="`勾选子链接 ${ch.title || ch.norm_url}`"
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

        <!-- 群友脱敏原话与出现上下文 -->
        <div class="dw-sec">
          <h4>群友脱敏原话与出现记录（{{ drawerItem.mentions?.length ?? drawerItem.mention_count ?? 1 }}）</h4>
          <div v-if="!drawerItem.mentions?.length" class="mention-card">
            <div class="m-top">
              <span class="plat-pill">{{ (drawerItem.source_groups?.length ? drawerItem.source_groups.join('、') : getGroupName(drawerItem)) }}</span>
              <span v-if="drawerItem.latest_sender" class="dim">{{ drawerItem.latest_sender }}</span>
              <span class="spacer" />
              <span class="dim num">{{ fmtDateTime(drawerItem.last_seen_at) }}</span>
            </div>
            <p class="m-txt">{{ getQuote(drawerItem) || '来自历史记录聚合，暂无逐条上下文快照。' }}</p>
          </div>
          <div v-else class="mention-list">
            <div v-for="(m, idx) in drawerItem.mentions" :key="m.id || idx" class="mention-card">
              <div class="m-top">
                <span class="plat-pill">
                  <i class="pdot" :style="{ background: PLATFORM[m.platform as keyof typeof PLATFORM]?.color ?? '#6c86a3' }" />
                  {{ m.group_name || m.group_key || '公开来源' }}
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
          <button type="button" class="btn sm" @click="downloadAttribution(drawerItem)">
            <Icon name="download" :size="13" />下载 来源声明.txt
          </button>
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
          >恢复待处理</button>
        </div>
      </div>
    </Drawer>

    <!-- ══════════════════ 弹窗：手动贴正文 / NDA 闸 / 历史窗口补采 ══════════════════ -->
    <ManualPasteModal :open="pasteModalOpen" @close="pasteModalOpen = false" @extracted="refreshActive" />
    <NdaExportGateModal :open="ndaModalOpen" @close="ndaModalOpen = false" @saved="refreshActive" />

    <Modal :open="windowBackfillOpen" title="异步历史窗口补采" code="WINDOW BACKFILL" :width="620" @close="windowBackfillOpen = false">
      <div class="bw">
        <div class="callout">
          按单日切片倒序回溯历史聊天窗口，规避单日上限截断并分片写入金库；<b>绝不触发发报告、绝不改动日常增量游标</b>。
        </div>
        <div class="grid-3">
          <label class="field">
            <span class="lbl">数据源适配器</span>
            <select v-model="bwSourceType" class="select">
              <option value="wechat.wda">微信 WDA 历史库</option>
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
          <span class="lbl">限定补采群（不选则自动覆盖全部公开白名单群）</span>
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
              任务状态：<b>{{ bwJob.status === 'done' || bwJob.status === 'success' ? '已完成' : bwJob.status === 'failed' || bwJob.status === 'error' ? '失败' : '单日切片拉取中…' }}</b>
              <template v-if="bwJob.current_group"> · {{ bwJob.current_group }}</template>
            </span>
            <span class="num">{{ bwPct }}%</span>
          </div>
          <div class="bw-bar"><i :style="{ width: `${bwPct}%` }" /></div>
          <div class="bw-stats num">
            <span>天数 {{ bwJob.days_done ?? 0 }} / {{ bwJob.days_total ?? 1 }}</span>
            <span>拉取消息 {{ bwJob.messages_fetched ?? 0 }}</span>
            <span>新增入库 {{ bwJob.messages_inserted ?? 0 }}</span>
            <span>抽取链接 {{ bwJob.links_extracted ?? 0 }}</span>
          </div>
          <div v-if="bwJob.detail || bwJob.error" class="dim">{{ bwJob.error || bwJob.detail }}</div>
        </div>
      </div>

      <template #foot>
        <button type="button" class="btn" @click="windowBackfillOpen = false">关闭</button>
        <button type="button" class="btn primary" :disabled="bwBusy" @click="startWindowBackfill">
          <Icon name="play" :size="13" />{{ bwBusy ? '后台补采中…' : '启动窗口补采' }}
        </button>
      </template>
    </Modal>

    <!-- 弹窗：可选外部网盘连接器 · 四线测活并转存换链确认 -->
    <Modal :open="panRelayOpen" title="测活并转存换链（四线分流确认）" code="PAN CONNECTOR" :width="680" @close="panRelayOpen = false">
      <div class="bw">
        <div class="callout">
          将严格遵循实时 NDA 双闸与四线分流规范执行，绝不把未换链外部网盘地址直推资料库：
        </div>

        <div class="grid-2">
          <div class="route-card core">
            <div class="rc-head">
              <span class="badge cyan">轨 1 · 6 大核心盘</span>
              <b class="num">{{ selectedCoreNetdisks.length }} 条</b>
            </div>
            <p class="rc-desc">6 大核心盘 → 自动测活转存换链（夸克 / 百度 / UC / 迅雷 / 阿里 / 移动）</p>
            <div v-if="selectedCoreNetdisks.length" class="rc-list">
              <div v-for="x in selectedCoreNetdisks.slice(0, 6)" :key="x.id" class="rc-item ellipsis">
                <span class="badge grey">{{ providerLabel(x.provider) }}</span>
                <span>{{ x.title || x.norm_url }}</span>
              </div>
              <div v-if="selectedCoreNetdisks.length > 6" class="dim">另有 {{ selectedCoreNetdisks.length - 6 }} 条核心盘…</div>
            </div>
            <div v-else class="dim">当前勾选不含 6 大核心盘</div>
          </div>

          <div class="route-card ext">
            <div class="rc-head">
              <span class="badge amber">轨 2 · 7 种扩展盘</span>
              <b class="num">{{ selectedExtendedNetdisks.length }} 条</b>
            </div>
            <p class="rc-desc">7 种扩展盘 → 仅测活归入拼包池（123 / 蓝奏 / 天翼 / 115 / 光鸭 / 悟空 / PikPak 等）</p>
            <div v-if="selectedExtendedNetdisks.length" class="rc-list">
              <div v-for="x in selectedExtendedNetdisks.slice(0, 6)" :key="x.id" class="rc-item ellipsis">
                <span class="badge grey">{{ providerLabel(x.provider) }}</span>
                <span>{{ x.title || x.norm_url }}</span>
              </div>
              <div v-if="selectedExtendedNetdisks.length > 6" class="dim">另有 {{ selectedExtendedNetdisks.length - 6 }} 条扩展盘…</div>
            </div>
            <div v-else class="dim">当前勾选不含 7 种扩展盘</div>
          </div>
        </div>

        <div v-if="selectedRelaySkipped.length" class="callout warn">
          有 <b>{{ selectedRelaySkipped.length }}</b> 条非网盘或未过 NDA 出口授权闸的条目，提交后将被安全跳过拦截。
        </div>

        <div class="relay-opts">
          <div class="field">
            <span class="lbl">目标转存网盘（留空则按连接器默认配置）</span>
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
          <HudSwitch v-model="panRelayDryOnly">仅执行测活校验（dry_check_only），暂不触发转存换链</HudSwitch>
        </div>

        <div v-if="panRelayResult" class="bw-progress">
          <div class="bw-p-head">
            <b>四线分流执行回执</b>
            <span v-if="panRelayResult.task_id" class="badge cyan num">{{ panRelayResult.task_id }}</span>
          </div>
          <div class="bw-stats num">
            <span class="c-cyan">核心盘入队/测活：{{ panRelayResult.core_relayed.length }}</span>
            <span class="c-amber">扩展盘测活拼包池：{{ panRelayResult.extended_checked.length }}</span>
            <span class="dim">跳过/拦截：{{ panRelayResult.skipped_blocked.length }}</span>
          </div>
          <div v-if="panRelayResult.skipped_blocked.length" class="rc-list">
            <div v-for="(sk, idx) in panRelayResult.skipped_blocked.slice(0, 5)" :key="idx" class="dim">
              #{{ sk.link_id }} · {{ sk.detail || sk.reason }}
            </div>
          </div>
        </div>
      </div>

      <template #foot>
        <span class="dim">连接器：{{ panStatus.online ? '在线' : '待机/离线' }}（{{ panStatus.base_url }}）</span>
        <span class="spacer" />
        <button type="button" class="btn" @click="panRelayOpen = false">关闭</button>
        <button
          type="button"
          class="btn primary"
          :disabled="panRelayBusy || (!selectedCoreNetdisks.length && !selectedExtendedNetdisks.length)"
          @click="confirmPanRelay"
        >
          <Icon name="cloud" :size="13" />
          {{ panRelayBusy ? '正在分流执行…' : (panRelayDryOnly ? '确认仅测活' : '确认执行四线分流') }}
        </button>
      </template>
    </Modal>

    <!-- 弹窗：可选外部网盘连接器 · 一键扩充外部搜盘源（先探测预览，确认后写入） -->
    <Modal :open="sourceImportOpen" title="一键扩充外部搜盘源（探测与确认）" code="SOURCE EXPAND" :width="680" @close="sourceImportOpen = false">
      <div class="bw">
        <div class="callout">
          先对勾选的搜盘导航站（<code>pan_search</code>）与 Telegram 频道（<code>tg_channel</code>）执行无写入探测预览，核对结构正常后再确认扩充。
        </div>

        <div v-if="sourceImportProbing" class="empty">正在探测外部搜盘站点结构与频道信息…</div>
        <template v-else-if="sourceImportData">
          <div v-if="sourceImportData.pan_search?.length" class="dw-sec">
            <h4>搜盘聚合站点探测结果（{{ sourceImportData.pan_search.length }} 个）</h4>
            <div class="rc-list">
              <div v-for="ps in sourceImportData.pan_search" :key="ps.link_id" class="probe-row">
                <div class="p-top">
                  <span class="badge" :class="ps.registered ? 'green' : ps.detected_ok ? 'cyan' : 'amber'">
                    {{ ps.registered ? '已写入外部源' : ps.detected_ok ? '探测可用' : '需人工复核' }}
                  </span>
                  <b>{{ ps.source_name || ps.title || ps.url }}</b>
                  <span v-if="ps.preview_count !== undefined" class="dim num">试探命中 {{ ps.preview_count }} 条</span>
                </div>
                <div class="dim num">{{ ps.search_url_template || ps.url }}</div>
                <div v-if="ps.message" class="dim">{{ ps.message }}</div>
              </div>
            </div>
          </div>

          <div v-if="sourceImportData.tg_channels?.length" class="dw-sec">
            <h4>Telegram 公开频道解析结果（{{ sourceImportData.tg_channels.length }} 个）</h4>
            <div class="rc-list">
              <div v-for="tg in sourceImportData.tg_channels" :key="tg.link_id" class="probe-row">
                <div class="p-top">
                  <span class="badge" :class="tg.imported ? 'green' : 'cyan'">
                    {{ tg.imported ? '已导入频道' : '待确认导入' }}
                  </span>
                  <b>{{ tg.channel || tg.title || tg.url }}</b>
                  <span v-if="tg.mode" class="badge grey">{{ tg.mode }}</span>
                </div>
                <div class="dim num">{{ tg.url }}</div>
                <div v-if="tg.message" class="dim">{{ tg.message }}</div>
              </div>
            </div>
          </div>

          <div v-if="sourceImportData.skipped_blocked?.length" class="callout warn">
            已过滤 {{ sourceImportData.skipped_blocked.length }} 条不适用或受限链接。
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
          {{ sourceImportCommitting ? '正在写入外部源…' : '确认扩充并写入外部搜盘源' }}
        </button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.rv { gap: 16px; padding-bottom: 72px; }
.rv-top { display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.rv-switch { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.rv-sub { font-size: 12.5px; color: var(--text-1); }
.rv-tools { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.gate-cnt {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 9px;
  background: rgba(255, 176, 32, 0.22);
  color: #ffd27d;
  font-size: 11px;
}

.steps-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(8, 18, 40, 0.62);
}
.step-card { display: flex; align-items: center; gap: 10px; }
.step-idx {
  padding: 3px 8px;
  border: 1px solid rgba(34, 228, 255, 0.35);
  border-radius: 2px;
  background: rgba(34, 228, 255, 0.08);
  color: var(--cyan);
  font-size: 10px;
}
.step-txt { display: flex; flex-direction: column; gap: 2px; }
.step-txt b { font-size: 13px; color: var(--text-0); }
.step-txt span { font-size: 12px; color: var(--text-1); }
.step-txt i { font-style: normal; font-weight: 600; }
.step-arrow { color: var(--text-2); flex: none; }
.gold-kpis { display: flex; align-items: center; gap: 18px; font-size: 12.5px; color: var(--text-1); }
.gold-kpis b { margin-left: 4px; color: var(--text-0); font-size: 14px; }

.nda-banner {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 11px 14px;
  border: 1px solid rgba(255, 176, 32, 0.52);
  border-radius: 3px;
  background: rgba(255, 176, 32, 0.09);
  color: var(--text-0);
  font-size: 13px;
}
.b-ico { color: var(--amber); flex: none; }
.b-msg { flex: 1; line-height: 1.55; }

.gold-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.span-2 { grid-column: 1 / -1; }
.card-export { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.sm-sel { width: 140px; height: 26px; font-size: 12px; }
.chk-inline { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--text-1); cursor: pointer; user-select: none; }
.chk-inline input { accent-color: var(--cyan); }

.nd-list { display: flex; flex-direction: column; gap: 8px; }
.nd-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 10px 12px;
  border: 1px solid rgba(80, 200, 255, 0.14);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.58);
  cursor: pointer;
  transition: border-color var(--t-fast), background var(--t-fast);
}
.nd-row:hover { border-color: var(--cyan); background: rgba(34, 228, 255, 0.05); }
.nd-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.nd-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.nd-ttl { font-size: 13.5px; font-weight: 600; color: var(--text-0); }
.nd-quote { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--text-1); min-width: 0; }
.grp-tag { padding: 1px 6px; border-radius: 2px; background: rgba(169, 196, 221, 0.12); color: var(--text-0); font-size: 11.5px; white-space: nowrap; }
.qt { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nd-ops { display: flex; align-items: center; gap: 7px; flex: none; flex-wrap: wrap; }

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
.code-chip .clbl { font-size: 11px; color: var(--text-1); }
.code-chip b { color: var(--cyan); font-size: 13px; letter-spacing: 0.5px; }

.sunk-box { margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line); }
.sunk-toggle { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--text-1); }
.sunk-toggle:hover { color: var(--cyan); }
.sunk-list { display: flex; flex-direction: column; gap: 6px; margin-top: 8px; }
.sunk-row { display: flex; align-items: center; gap: 10px; padding: 6px 10px; border-radius: 3px; background: rgba(3, 8, 20, 0.45); opacity: 0.78; }
.s-ttl { flex: 1; min-width: 0; font-size: 12.5px; color: var(--text-1); }

.gh-list, .cur-list { display: flex; flex-direction: column; gap: 10px; }
.gh-row, .cur-row {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 11px 12px;
  border: 1px solid rgba(80, 200, 255, 0.14);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.58);
  cursor: pointer;
  transition: border-color var(--t-fast), background var(--t-fast);
}
.gh-row:hover, .cur-row:hover { border-color: var(--cyan); background: rgba(34, 228, 255, 0.05); }
.gh-top, .cur-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.gh-ttl, .cur-ttl { font-size: 13.5px; font-weight: 600; color: var(--text-0); }
.stars { display: inline-flex; align-items: center; gap: 4px; color: #f2c879; font-size: 12.5px; }
.lic-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
.gh-desc, .cur-desc { margin: 0; font-size: 12.5px; line-height: 1.6; color: var(--text-1); }
.gh-ops, .cur-ops { display: flex; align-items: center; gap: 8px; }
.cur-grp { font-size: 12px; color: var(--text-1); margin-left: auto; }

/* 视图 2 */
.v-tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.v-tab {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 40px;
  padding: 0 16px;
  font-size: 13.5px;
  color: var(--text-1);
}
.v-tab b { font-size: 12px; color: var(--text-2); }
.v-tab:hover { color: var(--text-0); }
.v-tab.on { color: var(--text-0); font-weight: 600; }
.v-tab.on b { color: var(--cyan); }
.v-tab.on::after {
  content: '';
  position: absolute;
  left: 10px;
  right: 10px;
  bottom: -1px;
  height: 2px;
  background: var(--cyan);
  box-shadow: 0 0 10px var(--cyan);
}

.track-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tb-lbl { font-size: 12px; color: var(--text-1); margin-right: 4px; }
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
.t-pill b { font-size: 11px; opacity: 0.85; }

.v-toolbar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.v-search { position: relative; width: 250px; }
.v-search :deep(svg) { position: absolute; left: 10px; top: 50%; transform: translateY(-50%); color: var(--text-2); pointer-events: none; }
.v-search .input { padding-left: 30px; }
.sm-w { width: 152px; }
.xs-w { width: 122px; }
.sw-pill { padding: 0 10px; height: 32px; display: inline-flex; align-items: center; border: 1px solid var(--line); border-radius: var(--radius); background: rgba(3, 8, 20, 0.5); }

.v-table-wrap { border: 1px solid var(--line); border-radius: 3px; overflow-x: auto; background: rgba(6, 14, 32, 0.55); }
.v-tbl th { color: var(--text-1); font-size: 12.5px; }
.v-row { cursor: pointer; }
.v-row.dimmed { opacity: 0.72; }
.v-tbl input[type='checkbox'] { accent-color: var(--cyan); }
.kind-col { display: flex; flex-direction: column; align-items: flex-start; gap: 4px; }
.mini-warn { font-size: 11px; color: #ffd27d; }
.ttl-main { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.ttl-txt { font-size: 13.5px; font-weight: 600; color: var(--text-0); }
.ttl-sub { display: flex; flex-direction: column; gap: 2px; margin-top: 3px; }
.ttl-sub .u { font-size: 11.5px; color: var(--text-1); word-break: break-all; }
.ttl-sub .sum { font-size: 12px; color: var(--text-1); }
.tr-row { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 5px; }

.gh-cell { display: flex; flex-direction: column; gap: 5px; align-items: flex-start; }
.gh-sub-meta { display: flex; gap: 8px; font-size: 12px; color: var(--text-1); flex-wrap: wrap; }
.src-cell { display: flex; flex-direction: column; gap: 2px; }
.src-grp { font-size: 12.5px; color: var(--text-0); }
.src-tm { font-size: 11.5px; color: var(--text-1); }
.row-acts { display: inline-flex; align-items: center; gap: 4px; }

.pager { display: flex; align-items: center; gap: 10px; }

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
.sep-v { width: 1px; height: 18px; background: var(--line); }

/* 抽屉详情 */
.dw { display: flex; flex-direction: column; gap: 16px; }
.dw-badges { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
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
.dw-sec { display: flex; flex-direction: column; gap: 8px; }
.dw-sec h4 { margin: 0; font-size: 13.5px; color: var(--text-0); }
.dw-sec-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.dw-p { margin: 0; font-size: 13px; line-height: 1.65; color: var(--text-1); }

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

/* 窗口补采弹窗 */
.bw { display: flex; flex-direction: column; gap: 14px; }
.bw-groups { display: flex; flex-wrap: wrap; gap: 7px; max-height: 140px; overflow-y: auto; }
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

.spacer { flex: 1; }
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
.dw-cost-note :deep(svg) { color: var(--cyan); flex: none; }
.warn-list { margin: 6px 0 0; padding-left: 18px; display: flex; flex-direction: column; gap: 3px; }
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
.insight-list { margin: 0; padding-left: 18px; display: flex; flex-direction: column; gap: 4px; font-size: 12.5px; color: var(--text-1); line-height: 1.6; }
.insight-tips { display: flex; flex-wrap: wrap; gap: 6px; }
.site-meta-row { display: flex; gap: 14px; flex-wrap: wrap; font-size: 12px; color: var(--text-1); }
.site-meta-row b { color: var(--text-0); }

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

.fade-enter-active, .fade-leave-active { transition: opacity 0.2s, transform 0.2s; }
.fade-enter-from, .fade-leave-to { opacity: 0; transform: translateY(8px); }
</style>
