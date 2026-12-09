import type { ArticleCardDTO, SiteProfileDTO, VaultLinkDTO } from '@/api/types'
import { fmtCompact, fmtDateTime } from '@/utils/format'

export const NETDISK_PROVIDERS: { value: string; label: string }[] = [
  { value: '', label: '全部网盘' },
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

export const PROVIDER_MAP: Record<string, string> = {
  ...Object.fromEntries(NETDISK_PROVIDERS.filter((p) => p.value).map((p) => [p.value, p.label])),
  alipan: '阿里云盘',
}

export const KIND_LABELS: Record<string, string> = {
  netdisk: '网盘',
  github: 'GitHub',
  x: 'X / 推特',
  wechat_article: '公众号',
  pan_search: '搜盘站',
  tool_site: '工具站',
  tech_site: '技术文档',
  tg_channel: 'TG 频道',
  doc: '在线文档',
  video: '视频',
  short: '短链',
  web: '网站',
  manual_lead: '待复核线索',
  noise: '疑似噪音',
}

export const CORE_PAN_PROVIDERS = new Set(['quark', 'baidu', 'uc', 'xunlei', 'aliyun', 'alipan', 'caiyun'])
export const EXTENDED_PAN_PROVIDERS = new Set([
  '123pan', 'lanzou', 'tianyi', '115', 'guangya', 'wukong', 'pikpak', 'google_drive', 'other_netdisk',
])

export const TARGET_PROVIDER_OPTIONS: { value: string; label: string }[] = [
  { value: 'quark', label: '夸克网盘' },
  { value: 'baidu', label: '百度网盘' },
  { value: 'uc', label: 'UC 网盘' },
  { value: 'aliyun', label: '阿里云盘' },
  { value: 'xunlei', label: '迅雷云盘' },
  { value: 'caiyun', label: '移动云盘' },
]

const SOURCE_FIELD_LABELS: Record<string, string> = {
  text: '群消息正文',
  quote_text: '引用回复',
  attachment: '卡片/附件',
  card: '卡片/转发',
  manual_lead: '疑似线索',
  media_doc: '公开文档抽取',
  doc_extract: '公开文档抽取',
  media_qr: '图片二维码',
  hop_extract: '文章内含链接',
  manual_paste: '手动粘贴正文',
  kb_article: '知识库扫描',
  report_resource: '历史报告扫描',
}

const ARTICLE_CARD_LABELS: Record<string, string> = {
  tutorial_workflow: '教程与工作流',
  resource_roundup: '资源盘点合集',
  tool_review: '工具与项目评测',
  industry_insight: '行业趋势洞察',
  case_study: '实战案例复盘',
}

export function formatSourceField(sf?: string | null): string {
  const raw = (sf ?? '').trim()
  if (!raw) return '群消息'
  if (SOURCE_FIELD_LABELS[raw]) return SOURCE_FIELD_LABELS[raw]
  if (raw.startsWith('report:')) return '历史报告扫描'
  if (raw.startsWith('kb:')) return '知识库扫描'
  if (raw.startsWith('enrich_2hop:')) return '文章内含链接'
  return raw
}

export function parseMeta(item: VaultLinkDTO): Record<string, unknown> {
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

export function parseTracks(item: VaultLinkDTO): string[] {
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

export function getStars(item: VaultLinkDTO): number | null {
  const m = parseMeta(item)
  const v = item.stars ?? m.stars ?? m.stargazers_count
  const n = Number(v)
  return Number.isFinite(n) && v !== undefined && v !== null ? n : null
}

export function getLanguage(item: VaultLinkDTO): string {
  const m = parseMeta(item)
  return String(item.language ?? m.language ?? '').trim()
}

export function hasWinPackage(item: VaultLinkDTO): boolean {
  const m = parseMeta(item)
  if (item.has_win_release || m.has_win_release || m.win_portable) return true
  const rr = String(item.release_readiness ?? '').toLowerCase()
  return rr.includes('win') || rr.includes('portable')
}

export function getLicenseGrade(item: VaultLinkDTO): 'green' | 'yellow' | 'red' | 'unknown' {
  const g = String(item.license_grade ?? '').trim().toLowerCase()
  if (g === 'green' || g === 'yellow' || g === 'red') return g
  return 'unknown'
}

export function licenseBadgeInfo(item: VaultLinkDTO): { cls: string; label: string; dotColor: string } {
  const grade = getLicenseGrade(item)
  const spdx = item.license_spdx ? ` · ${item.license_spdx}` : ''
  if (grade === 'green') return { cls: 'green', label: `绿灯可商用${spdx}`, dotColor: '#2bff9a' }
  if (grade === 'yellow') return { cls: 'amber', label: `黄灯需附源码${spdx}`, dotColor: '#ffb020' }
  if (grade === 'red') return { cls: 'red', label: `红灯勿商用${spdx}`, dotColor: '#ff4d5e' }
  return { cls: 'grey', label: `待核查${spdx}`, dotColor: '#8aa4c2' }
}

export function getChildLinks(item: VaultLinkDTO): VaultLinkDTO[] {
  const m = parseMeta(item)
  const raw = item.child_links ?? item.sub_links ?? (Array.isArray(m.child_links) ? (m.child_links as VaultLinkDTO[]) : [])
  return Array.isArray(raw) ? raw : []
}

export function getChildNetdiskCount(item: VaultLinkDTO): number {
  if (typeof item.child_netdisk_count === 'number' && Number.isFinite(item.child_netdisk_count)) {
    return Math.max(0, item.child_netdisk_count)
  }
  const children = getChildLinks(item)
  if (children.length > 0) {
    return children.filter((c) => c.kind === 'netdisk').length
  }
  return 0
}

export function getChildCount(item: VaultLinkDTO): number {
  const listLen = getChildLinks(item).length
  if (listLen > 0) return listLen
  const cnt = Number(item.child_count ?? 0)
  return Number.isFinite(cnt) && cnt > 0 ? cnt : 0
}

export function isItemExportSafe(item: VaultLinkDTO): boolean {
  if (typeof item.export_safe === 'boolean') return item.export_safe
  if (typeof item.exportable === 'boolean') return item.exportable
  return true
}

export function getReadmeWarnings(item: VaultLinkDTO): string[] {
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

export function getArticleCard(item: VaultLinkDTO): {
  label: string
  summary: string
  points: string[]
  tips: string[]
} | null {
  const m = parseMeta(item)
  const raw = item.article_card ?? (m.article_card as ArticleCardDTO | undefined) ?? null
  if (!raw || typeof raw !== 'object') return null
  const c = raw as ArticleCardDTO
  const rawType = String(c.card_type ?? c.category ?? '').trim()
  const label = String(c.card_label ?? ARTICLE_CARD_LABELS[rawType] ?? (rawType || '内容要点')).trim()
  const summary = String(c.summary_cn ?? c.summary ?? '').trim()
  const rawPoints = c.key_points ?? c.points ?? c.takeaways ?? []
  const points = Array.isArray(rawPoints) ? rawPoints.map((x) => String(x ?? '').trim()).filter(Boolean) : []
  const rawTips = c.actionable_tips ?? c.action_items ?? c.tools ?? []
  const tips = Array.isArray(rawTips) ? rawTips.map((x) => String(x ?? '').trim()).filter(Boolean) : []
  if (!summary && !points.length && !tips.length) return null
  return { label, summary, points, tips }
}

export function getSiteProfile(item: VaultLinkDTO): {
  categoryLabel: string
  coreFunction: string
  targetUsers: string
  pricingHint: string
  highlights: string[]
} | null {
  const m = parseMeta(item)
  const raw = item.site_profile ?? (m.site_profile as SiteProfileDTO | undefined) ?? null
  if (!raw || typeof raw !== 'object') {
    const role = String(m.site_role ?? '').trim()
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

export function getGroupName(item: VaultLinkDTO): string {
  return (
    item.source_group
    || item.source_group_name
    || item.source_groups?.[0]
    || item.group_name
    || item.mentions?.[0]?.group_name
    || '公开来源'
  )
}

export function getQuote(item: VaultLinkDTO): string {
  return (
    item.source_quote
    || item.latest_context
    || item.context_snippet
    || item.mentions?.[0]?.context_snippet
    || item.summary_cn
    || ''
  )
}

export function getCardSummary(item: VaultLinkDTO): string {
  const sum = String(item.summary_cn ?? '').trim()
  if (sum) return sum
  const ac = getArticleCard(item)
  if (ac?.summary) return ac.summary
  const sp = getSiteProfile(item)
  if (sp?.coreFunction) return sp.coreFunction
  const quote = getQuote(item).trim()
  if (quote) return quote
  return '暂无中文简介（可在「更多工具 → 补全标题和中文简介」一键自动补充）'
}

export function providerLabel(p?: string | null): string {
  if (!p) return '网盘'
  return PROVIDER_MAP[p.toLowerCase()] ?? p
}

export function buildAttributionText(item: VaultLinkDTO): string {
  const grade = getLicenseGrade(item)
  const gradeText =
    grade === 'green'
      ? '绿灯可商用（遵循原仓开源协议）'
      : grade === 'yellow'
        ? '黄灯提醒（需附源码或保留开源条款）'
        : grade === 'red'
          ? '红灯勿商用（含非商业或闭源限制）'
          : '待核查（尚未取得完整开源协议信息）'
  const stars = getStars(item)
  return [
    `项目名称：${item.title || item.norm_url}`,
    `原仓链接：${item.norm_url}`,
    `开源协议：${item.license_spdx || '待核查'}`,
    `商用评级：${gradeText}`,
    stars !== null ? `GitHub Stars：${fmtCompact(stars)}` : null,
    getLanguage(item) ? `主要语言：${getLanguage(item)}` : null,
    `发现时间：${fmtDateTime(item.first_seen_at || item.last_seen_at)}`,
    '来源声明：本整理清单由社区公开讨论整理归档，非原项目官方出品，请保留原仓链接并遵守开源协议。',
  ]
    .filter(Boolean)
    .join('\n')
}
