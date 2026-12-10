/**
 * 接口类型：与 docs/API.md「类型」一节逐字段一致（只加了 export）。
 * v2 的类型（ArticleDTO 等）与 docs/V2_KNOWLEDGE.md §7 逐字段一致，ReportDTO 的 v2 字段全部可选（兼容 v1 旧报告）。
 * 第二部分是 API.md 接口表和 SSE 表里出现的请求/响应结构。
 * 改这里之前先改 API.md。
 */

// ───────────────────────── 第一部分：API.md 类型块 ─────────────────────────

export type Platform = 'wechat' | 'qq' | 'feishu' | 'dingtalk' | 'wecom' | 'demo'
export type Health = 'ok' | 'degraded' | 'down' | 'disabled' | 'unconfigured'
export type RunStatus = 'queued' | 'running' | 'success' | 'partial' | 'failed' | 'cancelled'
export type StageName = 'collect'|'clean'|'stats'|'segment'|'extract'|'merge'|'score'|'verify'|'compose'|'render'|'deliver'|'archive'
export type StageStatus = 'pending' | 'running' | 'done' | 'skipped' | 'failed'
export type AgentCode = 'SCOUT'|'SWEEPER'|'ANALYST'|'DECODER'|'STRATEGIST'|'AUDITOR'|'WRITER'|'COURIER'
export type Trend = 'new' | 'developing' | 'repeat'

export interface ConfigField { key: string; label: string; type: 'text'|'secret'|'number'|'bool'|'select'|'textarea'|'url';
  required?: boolean; default?: unknown; options?: {value: string; label: string}[]; help?: string; placeholder?: string }

export interface PlatformDTO { platform: Platform; label: string; enabled: boolean; adapter: string;
  adapters: { key: string; label: string; config_schema: ConfigField[]; available?: boolean; realtime?: boolean }[];
  health: Health; detail: string; hint?: string; checked_at?: string;
  groups_total: number; groups_whitelisted: number; messages_24h: number; last_collect_at?: string;
  /** 当前适配器的配置（密钥已掩码），用来预填表单（后端 v1.0 补充字段） */
  config?: Record<string, unknown> }

export interface GroupDTO { key: string; platform: Platform; native_id: string; name: string; alias?: string;
  member_count?: number; whitelisted: boolean; confidential?: boolean; weight: number; tags: string[];
  messages_24h: number; messages_7d: number; last_message_at?: string; last_collect_at?: string }

export interface StageDTO { name: StageName; agent: AgentCode; status: StageStatus; started_at?: string; finished_at?: string;
  duration_ms?: number; metrics: Record<string, number | string>; message?: string }

export interface RunDTO { id: string; schedule_id?: string; trigger: 'manual'|'schedule'|'catchup'|'demo';
  status: RunStatus; dry_run: boolean; window_start: string; window_end: string;
  started_at?: string; finished_at?: string; stages: StageDTO[];
  totals: { messages_raw: number; messages_clean: number; chunks: number; candidates: number; items: number;
            tokens_in: number; tokens_out: number; cost_cny: number; llm_provider: string };
  report_id?: string; error?: string }

export interface Evidence { message_id: string; group_key: string; group_name: string; platform: Platform;
  sender: string; sent_at: string; quote: string }

export interface IntelItemDTO { id: string; report_id: string; rank: number; title: string; hook: string; summary: string;
  category: string; kind: string; score: number;
  arbitrage_score?: number; compliance_risk_score?: number; confidential?: number;
  scores: { novelty: number; actionability: number; credibility: number; heat: number; relevance: number };
  trend: Trend; risk_flags: string[]; tags: string[]; steps: string[]; tools: string[];
  links: { url: string; title?: string }[]; evidence: Evidence[];
  sources: { group_key: string; group_name: string; platform: Platform; count: number }[];
  participants: string[]; is_headline: boolean; is_feature: boolean }

export interface ReportSummaryDTO { id: string; run_id: string; title: string; date_label: string; window_label: string;
  created_at: string; items_total: number; headlines: { title: string; category: string; score: number }[];
  deliveries: { channel_id: string; channel_name: string; kind: string; ok: boolean }[] }

export interface ReportDTO extends ReportSummaryDTO { judgments: { text: string; basis: string }[];
  full_md: string; summary_md: string; items: IntelItemDTO[]; stats: StatsDTO
  // ── v2（docs/V2_KNOWLEDGE.md §7）：v1 旧报告没有这些字段，前端退回 full_md 阅读器 ──
  sections?: Partial<Record<SectionKey, string>>
  articles?: ArticleDTO[]
  resources?: ResourceDTO[]
  media?: MediaDTO[]
  groups?: GroupDigestDTO[]
  section_counts?: Partial<Record<SectionKey, number>> }

// ───────────────────────── v2：情报 + 知识库（V2_KNOWLEDGE.md §3.1、§7） ─────────────────────────

/** 当日报告的 12 个板块，key 与顺序固定（§3.1） */
export type SectionKey = 'overview' | 'articles' | 'resources' | 'prompts' | 'sops' | 'tools' | 'data'
  | 'risks' | 'quotes' | 'media' | 'groups' | 'briefs'
export const SECTION_KEYS: SectionKey[] = ['overview', 'articles', 'resources', 'prompts', 'sops', 'tools', 'data',
  'risks', 'quotes', 'media', 'groups', 'briefs']

export type ResourceKind = 'github' | 'x' | 'wechat_article' | 'netdisk' | 'video' | 'doc' | 'web' | 'other'

export interface ArticleSource { group_name: string; platform: Platform; sender: string; sent_at: string }

export interface ArticleDTO { id: string; seq: number; title: string; hook: string; category: string; body_md: string;
  risk_flags: string[]; risk_note?: string; sources: ArticleSource[];
  arbitrage_score?: number; compliance_risk_score?: number; confidential?: number;
  images: string[]; videos?: MediaDTO[]; is_memo?: boolean; outline?: string[];
  kb_id?: string; research_refs: {n: number; title: string; url: string}[] }

export interface ResourceDTO { kind: ResourceKind; title: string; url: string;
  code?: string; meta: Record<string, unknown>; note?: string; shared_by?: string; group_name?: string; sent_at?: string;
  monetize_status?: string; monetize_label?: string }

export interface MediaDTO { kind: 'image'|'file'|'video'; name: string; url?: string; poster_url?: string;
  duration_sec?: number; width?: number; height?: number;
  ocr_text?: string; summary?: string; why?: string;
  group_name?: string; sender?: string; sent_at?: string; article_seq?: number }

export interface GroupDigestDTO { group_key: string; group_name: string; platform: Platform; messages: number; summary: string;
  highlights: string[]; counts: {links: number; prompts: number; sops: number; data: number} }

export interface KbSummaryDTO { id: string; title: string; category: string; tags: string[]; hook: string; risk_flags: string[];
  updated_at: string; created_at: string; versions: number; sources: number }

/** §7 写的是 `extends KbSummaryDTO`，但 versions / sources 在详情里是数组、在摘要里是数字，TS 里只能先 Omit 再覆盖 */
export interface KbArticleDTO extends Omit<KbSummaryDTO, 'versions' | 'sources'> { body_md: string;
  versions: {at: string; report_id: string; note: string}[];
  sources: {group_name: string; sender: string; sent_at: string}[]; related: {id: string; title: string}[] }

export interface KbQuery { q?: string; category?: string; tag?: string; limit?: number; offset?: number }
export interface KbListDTO { items: KbSummaryDTO[]; total: number; categories: {name: string; count: number}[];
  tags: {name: string; count: number}[] }
export interface KbCountsDTO { total: number; updated_today: number; new_today: number }

export interface StatsDTO {
  messages_raw: number; messages_clean: number; snr: number; speakers: number;
  by_platform: { platform: Platform; messages: number; groups: number }[];
  hourly: { hour: number; wechat: number; qq: number; feishu: number; demo: number }[]   // 0..23
  heat_7x24: [number, number, number][]          // [dayIndex 0..6 (0=最旧), hour 0..23, count]
  msg_types: { kind: string; count: number }[]
  top_groups: { group_key: string; name: string; platform: Platform; messages: number; speakers: number; heat: number }[]
  top_speakers: { name: string; group_name: string; messages: number }[]
  keywords: { word: string; weight: number; trend: 'up'|'flat'|'new' }[]                  // 词云，最多 80 个
  rising: { word: string; today: number; avg7: number; z: number; groups: string[]; spark: number[] }[]  // spark 为 7 天
}

export interface OverviewDTO {
  generated_at: string; mode: 'live' | 'demo'; window: { start: string; end: string };
  kpis: { messages_24h: number; messages_delta: number; intel_today: number; intel_delta: number;
          groups_active: number; groups_whitelisted: number; snr: number; signals_rising: number;
          next_run_at?: string; last_run_status?: RunStatus };
  platforms: PlatformDTO[]; stats: StatsDTO;
  constellation: { nodes: { id: string; name: string; type: 'platform'|'group'|'topic'; platform?: Platform;
                            value: number; category?: string }[];
                   links: { source: string; target: string; value: number }[] };
  headlines: IntelItemDTO[];                 // 最近一份报告的头条，可能为空
  latest_report?: ReportSummaryDTO; current_run?: RunDTO; last_run?: RunDTO;
  agents: { code: AgentCode; name: string; stages: StageName[]; status: StageStatus; task: string; metric?: string }[];
  ticker: string[];                          // 底部滚动条
  llm: { provider: string; model?: string; ready: boolean; cloud_consent: boolean; tokens_today: number; cost_today_cny: number };
  /** v2：知识库计数（§7）；v1 后端没有 */
  kb?: KbCountsDTO;
}

export interface ScheduleDTO { id: string; name: string; enabled: boolean; cron: string; timezone: string;
  window_mode: 'since_last' | 'fixed_hours'; window_hours: number;
  platforms: Platform[]; group_keys: string[];      // 空数组表示该平台全部白名单群
  channel_ids: string[]; top_n: number; dry_run: boolean; next_run_at?: string; last_run?: { id: string; status: RunStatus; finished_at?: string } }

export interface ChannelKindDTO { kind: string; label: string; platform_label: string; config_schema: ConfigField[]; available?: boolean }
export interface ChannelDTO { id: string; kind: string; name: string; enabled: boolean; config: Record<string, unknown>;  // 密钥已掩码
  last_result?: { ok: boolean; detail: string; at: string } }

export interface LogDTO { ts: string; level: 'debug'|'info'|'warn'|'error'; source: string; message: string; run_id?: string; stage?: StageName }
export interface DoctorCheck { id: string; title: string; status: Health; detail: string; hint?: string }

// ───────────────────── 第二部分：接口表 / SSE 表中的结构 ─────────────────────

export type AgentDTO = OverviewDTO['agents'][number]
export type ConstellationNode = OverviewDTO['constellation']['nodes'][number]
export type ConstellationLink = OverviewDTO['constellation']['links'][number]
export type KeywordTrend = StatsDTO['keywords'][number]['trend']

/** 错误统一格式 */
export interface ApiErrorBody { error: { code: string; message: string; hint?: string; retry_after?: number } }
/** 列表分页 */
export interface Paged<T> { items: T[]; total: number }
export interface OkDTO { ok: true }

export type FeishuDocFallback = 'single' | 'none'
export type QqStyle = 'image_brief' | 'html_file' | 'compact_text'
export type RemoteMode = 'local_only' | 'lan' | 'tailnet' | 'public_tunnel'

export interface DeliveryMobileHtmlSettings {
  enabled: boolean
  max_size_kb?: number
}

export interface DeliverySettings {
  hide_loopback_links: boolean
  feishu_doc_fallback: FeishuDocFallback
  mobile_html: DeliveryMobileHtmlSettings
  qq_style: QqStyle
  embed_top_netdisk: number
}

export interface RemoteSettings {
  mode: RemoteMode
  public_base_url: string
  share_link_ttl_hours: number
  allow_confidential_remote?: boolean
  has_password?: boolean
  access_password?: string | null
  share_signing_key?: string
  confidential_key?: string
}

export interface RemoteDetectResult {
  ok: boolean
  lan_ip: string | null
  tailnet_ip: string | null
  port: number
  lan_url: string | null
  tailnet_url: string | null
}

export interface AuthLoginBody {
  password: string
}

export interface AuthLoginResult {
  ok: boolean
  authenticated: boolean
  expires_in?: number
}

export interface SessionDTO {
  ok?: boolean
  token?: string
  version: string
  mode: 'live' | 'demo'
  auth_required?: boolean
  authenticated?: boolean
  remote_mode?: RemoteMode
}
export interface HealthDTO { ok: boolean; version: string }

export interface PlatformUpdate { enabled?: boolean; adapter?: string; config?: Record<string, unknown> }
export interface RefreshGroupsResult { added: number; updated: number; total: number }
export interface GroupQuery { platform?: Platform; whitelisted?: boolean; confidential?: boolean; q?: string; limit?: number; offset?: number }
export interface GroupPatch { whitelisted?: boolean; confidential?: boolean; weight?: number; alias?: string; tags?: string[] }
export interface GroupBulk { keys: string[]; whitelisted: boolean }
export interface GroupBulkResult { updated: number }
export interface ImportResult { group: GroupDTO; imported: number; skipped: number; format: string; warnings: string[] }

/** POST/PUT /api/schedules 的请求体（服务端生成 id、next_run_at、last_run） */
export type ScheduleInput = Omit<ScheduleDTO, 'id' | 'next_run_at' | 'last_run'>
export interface ScheduleRunBody { dry_run?: boolean }
export interface RunCreate { platforms?: Platform[]; group_keys?: string[]; channel_ids?: string[];
  window_hours?: number; dry_run?: boolean; demo?: boolean }

export interface DeliverBody { channel_ids: string[] }
export interface DeliverResult { results: { channel_id: string; ok: boolean; detail: string }[] }
export type ExportFormat = 'md' | 'html' | 'json'

/**
 * GET /api/items/{id} 的证据上下文消息。API.md 只写了 `Msg`，没有给字段；
 * 这里按 RawMessage 取最可能的字段，全部可选，渲染时容错。
 */
export interface ContextMsg { message_id?: string; native_id?: string; sender?: string; sender_name?: string;
  sent_at?: string; text?: string; quote?: string; group_name?: string }
export type IntelItemDetail = IntelItemDTO & { context?: { before: ContextMsg[]; after: ContextMsg[] } }

export interface ChannelInput { kind: string; name: string; enabled: boolean; config: Record<string, unknown> }
export interface TestResult { ok: boolean; detail: string }

export interface LlmProviderDTO { key: string; label: string; config_schema: ConfigField[] }
export interface LlmStatusDTO { provider: string; model?: string | null; ready: boolean; cloud_consent: boolean;
  requested?: string; reason?: string; offline_mode?: boolean; blocked_by_consent?: boolean; legacy_auto?: boolean }
export interface CliCandidateDTO { path: string; source: string; version?: string }
export interface CliDetectItemDTO { provider: string; kind: string; configured: string; configured_valid?: boolean;
  configured_missing?: boolean; found: boolean; best: string | null; candidates: CliCandidateDTO[] }
export interface CliDetectResult { ok: boolean; clis: Record<string, CliDetectItemDTO> }
export interface LlmModelItemDTO { id: string; label: string; owned_by?: string }
export interface LlmModelsRequest { provider?: string; preset?: string; base_url?: string; api_key?: string;
  secret_scope?: 'llm' | 'media_vision' | 'research_override'; clear_api_key?: boolean }
export interface LlmModelsResult { ok: boolean; base_url: string; endpoint: string; count: number;
  models: LlmModelItemDTO[]; ids: string[]; detail?: string; hint?: string }
export interface OpenAICompatPresetDTO { label: string; base_url: string }
export type VisionMode = 'follow_llm' | 'custom'
export type OverrideProviderKey = '' | 'openai_compat' | 'anthropic' | 'codex_cli' | 'claude_code' | 'agy_cli'
export interface LlmOverrideConfig {
  provider?: OverrideProviderKey | string
  preset?: string
  base_url?: string
  model?: string
  api_key?: string | null
  cli_command?: string
}
export interface MediaSettings {
  enabled?: boolean
  ocr?: 'windows' | 'llm' | 'off'
  max_images?: number
  max_files?: number
  max_file_mb?: number
  vision_mode?: VisionMode
  vision_llm?: LlmOverrideConfig
  clear_vision_api_key?: boolean
  [k: string]: unknown
}
export interface ResearchSettings {
  enabled?: boolean
  provider?: 'follow_llm' | 'magpie' | 'deepseek' | 'none'
  max_searches?: number
  max_fetches?: number
  per_article_queries?: number
  github_enrich?: boolean
  x_enrich?: boolean
  github_token?: string | null
  clear_github_token?: boolean
  deepseek_api_key?: string | null
  clear_deepseek_api_key?: boolean
  llm_override_enabled?: boolean
  llm_override?: LlmOverrideConfig
  clear_override_api_key?: boolean
  allow_tun_fake_ip?: boolean
  proxy_url?: string
  [k: string]: unknown
}
/** GET /api/settings：各节内部结构由后端决定，前端按 settingsPaths.ts 读写 */
export interface SettingsDTO { app: Record<string, unknown>; llm: Record<string, unknown>;
  pipeline: Record<string, unknown>; interests: Record<string, unknown>; privacy: Record<string, unknown>;
  delivery?: Partial<DeliverySettings>; remote?: Partial<RemoteSettings>;
  link_enrich?: Partial<LinkEnrichSettings>; connectors?: Partial<ConnectorsSettings>;
  openai_compat_presets?: Record<string, OpenAICompatPresetDTO>;
  llm_providers: LlmProviderDTO[]; llm_status?: LlmStatusDTO; [section: string]: unknown }
export type SettingsPatch = Partial<Record<'app' | 'llm' | 'pipeline' | 'interests' | 'privacy' | 'sources' | 'research' | 'media' | 'delivery' | 'remote' | 'link_enrich' | 'connectors',
  Record<string, unknown>>>
export interface LlmTestResult { ok: boolean; provider: string; model: string; latency_ms: number; detail: string }
export type PromptName = 'extract' | 'compose' | 'merge' | 'extract_v2' | 'planner' | 'article' | 'digest' | 'research_queries'
export interface PromptDTO { name: string; content: string }
export interface LogQuery { level?: LogDTO['level']; limit?: number }
export interface DemoSeedResult { groups: number; messages: number }

// ── SSE 事件（event 名 → data） ──
export interface HelloEvent { server_time: string; mode: 'live' | 'demo' }
export interface HeartbeatEvent { server_time: string }
export interface RunStageEvent { run_id: string; stage: StageDTO }
export interface DeliveryEvent { run_id: string; report_id: string; channel_id: string; channel_name: string;
  kind: string; ok: boolean; detail: string }
export interface IngestEvent { platform: Platform; group_name: string; count: number; sender?: string; preview?: string }

export interface SseEventMap {
  hello: HelloEvent
  heartbeat: HeartbeatEvent
  'run.started': RunDTO
  'run.stage': RunStageEvent
  'run.log': LogDTO
  'run.finished': RunDTO
  'report.created': ReportSummaryDTO
  'delivery.result': DeliveryEvent
  'ingest.message': IngestEvent
  'platform.health': PlatformDTO
  'overview.dirty': Record<string, never>
}
export type SseEventName = keyof SseEventMap
export const SSE_EVENTS: SseEventName[] = ['hello', 'heartbeat', 'run.started', 'run.stage', 'run.log',
  'run.finished', 'report.created', 'delivery.result', 'ingest.message', 'platform.health', 'overview.dirty']

// ── 资源金库（Link Vault）与异步历史窗口补采 DTO ──

export type VaultLinkKind =
  | 'netdisk'
  | 'github'
  | 'x'
  | 'wechat_article'
  | 'pan_search'
  | 'tool_site'
  | 'tech_site'
  | 'tg_channel'
  | 'doc'
  | 'video'
  | 'short'
  | 'web'
  | 'manual_lead'
  | 'noise'

export type LicenseGrade = 'green' | 'yellow' | 'red' | 'unknown' | 'pending_verify'
export type HandledState = 'new' | 'exported' | 'ignored'
export type PasscodeConfidence = 'explicit' | 'inferred' | 'none'

export interface LinkMentionDTO {
  id?: number
  link_id?: number
  message_id?: string | number | null
  group_key?: string
  group_name?: string
  platform?: Platform | string
  sender_masked?: string
  sent_at?: string
  source_field?: string
  extract_code?: string | null
  share_token?: string | null
  context_snippet?: string | null
  confidential?: number | boolean
}

export interface VaultLinkDTO {
  id: number
  norm_url_hash?: string
  norm_url: string
  raw_url_first?: string
  final_url?: string | null
  host?: string
  kind: VaultLinkKind | string
  sub_kind?: string | null
  provider?: string | null
  passcode?: string | null
  passcode_confidence?: PasscodeConfidence | string
  share_token?: string | null
  parent_link_id?: number | null
  hop_depth?: number
  title?: string | null
  summary_cn?: string | null
  meta_json?: Record<string, unknown> | string | null
  meta?: Record<string, unknown>
  license_spdx?: string | null
  license_grade?: LicenseGrade | string | null
  release_readiness?: string | null
  commercial_fit?: LicenseGrade | string | null
  risk_flag?: string | null
  biz_tracks?: string[] | string
  external_sync_json?: Record<string, unknown> | string | null
  enrich_status?: string | null
  enrich_tier?: number | string | null
  handled_state: HandledState
  mention_count: number
  first_seen_at?: string
  last_seen_at?: string
  // 聚合视图可选扩展字段
  stars?: number | null
  language?: string | null
  has_win_release?: boolean
  source_group?: string | null
  source_groups?: string[]
  group_name?: string | null
  context_snippet?: string | null
  source_quote?: string | null
  latest_context?: string | null
  latest_sender?: string | null
  child_count?: number
  child_netdisk_count?: number
  exportable?: boolean
  export_safe?: boolean
  source_group_name?: string | null
  unauthorized_group_names?: string[]
  author?: string | null
  readme_warnings?: string[]
  warnings?: string[]
  article_card?: ArticleCardDTO | null
  site_profile?: SiteProfileDTO | null
  estimated_cost_note?: string | null
  external_sync?: Record<string, unknown> | null
  mentions?: LinkMentionDTO[]
  child_links?: VaultLinkDTO[]
  sub_links?: VaultLinkDTO[]
}

export interface ArticleCardDTO {
  card_type?: 'tutorial_workflow' | 'resource_roundup' | 'tool_review' | 'industry_insight' | 'case_study' | string
  card_label?: string
  category?: string
  title?: string
  summary_cn?: string
  summary?: string
  key_points?: string[]
  actionable_tips?: string[]
  points?: string[]
  takeaways?: string[]
  tools?: string[]
  action_items?: string[]
  target_audience?: string
  [k: string]: unknown
}

export interface SiteProfileDTO {
  site_category?: string
  category_label?: string
  core_function?: string
  target_users?: string
  pricing_hint?: string
  highlights?: string[]
  role?: string
  site_role?: string
  category?: string
  positioning?: string
  summary?: string
  features?: string[]
  capabilities?: string[]
  searchable?: boolean
  auth_required?: boolean
  pricing?: string
  [k: string]: unknown
}

export interface VaultTrackOption {
  key: string
  label: string
  count?: number
}

export interface LinksCountsDTO {
  all: number
  netdisk: number
  github: number
  x: number
  wechat_article: number
  sites: number
  manual_lead: number
  noise: number
}

export interface LinksQuery {
  kind?: string
  provider?: string
  track?: string
  license_grade?: string
  exportable_only?: boolean
  handled?: 'all' | 'handled' | 'archived' | 'unhandled' | HandledState
  q?: string
  since_days?: number
  sort?: 'recent' | 'mentions' | 'stars'
  limit?: number
  offset?: number
}

export interface LinksStatsDTO {
  ok?: boolean
  total_links: number
  exportable_links?: number
  public_netdisk: number
  exportable_netdisk: number
  counts?: LinksCountsDTO
  authorized_groups_count?: number
  unauthorized_groups_count?: number
  unauthorized_netdisk_groups?: number
  total_public_groups?: number
  link_groups_total?: number
}

export interface LinksGroupStatsDTO {
  authorized_groups_count: number
  unauthorized_groups_count: number
  unauthorized_netdisk_groups: number
  total_public_groups: number
  exportable_links?: number
}

export interface LinksListDTO {
  ok: boolean
  items: VaultLinkDTO[]
  total: number
  counts: LinksCountsDTO
  tracks: Array<string | VaultTrackOption>
  group_stats?: LinksGroupStatsDTO
  stats?: Partial<LinksStatsDTO>
}

export interface TodayGoldStatsDTO {
  total_links: number
  public_netdisk: number
  exportable_netdisk: number
  unauthorized_netdisk_groups: number
}

export interface TodayGoldDTO {
  ok: boolean
  netdisk_top10: VaultLinkDTO[]
  github_top5: VaultLinkDTO[]
  sites_and_articles_top5: VaultLinkDTO[]
  stats: TodayGoldStatsDTO
}

export interface LinkStateUpdateResult {
  ok: boolean
  link_id: number
  handled_state: HandledState
}

export interface LinksBackfillResultDTO {
  ok: boolean
  stats: Record<string, number>
}

export interface ManualPasteBody {
  text: string
  source_title?: string
  source_url?: string
}

export interface ManualPasteResultDTO {
  ok: boolean
  extracted: VaultLinkDTO[]
  count: number
}

export interface ExportSafeGroupDTO {
  group_key: string
  group_name: string
  alias?: string
  platform: Platform | string
  whitelisted: boolean | number
  confidential: boolean | number
  export_safe: boolean | number
  netdisk_count: number
  link_count?: number
  total_link_count?: number
  kind_counts?: Record<string, number>
  high_risk_hint: boolean
  high_risk_matched?: string[]
  risk_reasons?: string[]
  tags?: string[]
}

export interface ExportSafeGroupsDTO {
  ok: boolean
  groups?: ExportSafeGroupDTO[]
  items?: ExportSafeGroupDTO[]
  summary?: {
    authorized_groups_count?: number
    unauthorized_groups_count?: number
    unauthorized_netdisk_groups?: number
    total_public_groups?: number
  }
}

export interface ExportSafeGroupUpdate {
  group_key: string
  export_safe: boolean
}

export interface ExportSafeGroupsSaveResult {
  ok: boolean
  updated: number
}

export type LinksExportFormat = 'manifest_json' | 'csv' | 'txt' | 'list_md' | 'bundle_md'

export interface LinksExportRequest {
  format: LinksExportFormat
  link_ids?: number[]
  filters?: {
    kind?: string
    provider?: string
    track?: string
    license_grade?: string
    handled?: string
    q?: string
    since_days?: number
  }
  write_local_manifest?: boolean
  mark_exported?: boolean
}

export interface WindowBackfillRequest {
  source_type: string
  start_date: string
  end_date: string
  group_keys?: string[]
}

export interface WindowBackfillJobDTO {
  ok?: boolean
  job_id: string
  source_type: string
  start_date: string
  end_date: string
  status: 'queued' | 'running' | 'done' | 'success' | 'failed' | 'error'
  progress?: number
  current_date?: string
  current_group?: string | null
  days_done?: number
  days_total?: number
  groups_done?: number
  groups_total?: number
  messages_fetched?: number
  messages_inserted?: number
  messages_skipped?: number
  links_extracted?: number
  warnings?: string[]
  errors?: string[]
  error?: string | null
  detail?: string | null
}

// ── M3：深度解析、协议声明与可选外部连接器 DTO ──

export interface LinkEnrichSettings {
  enabled?: boolean
  max_ai_items_per_day?: number
  max_tokens_per_day?: number
  [k: string]: unknown
}

export interface PanWorkbenchConnectorSettings {
  enabled?: boolean
  base_url?: string
  pan_access_token?: string
  timeout_sec?: number
  [k: string]: unknown
}

export interface ConnectorsSettings {
  pan_workbench?: Partial<PanWorkbenchConnectorSettings>
  [k: string]: unknown
}

export interface LinkEnrichRequest {
  user_explicit?: boolean
}

export interface LinkEnrichResultDTO {
  ok: boolean
  item?: VaultLinkDTO
  link?: VaultLinkDTO
  link_id?: number
  skipped?: boolean
  reason?: string
  policy?: string
  estimated_cost_note?: string | null
  warnings?: string[]
  readme_warnings?: string[]
  article_card?: ArticleCardDTO | null
  site_profile?: SiteProfileDTO | null
  child_count?: number
  enrich_status?: string | null
  tokens_used?: number
}

export interface LinkEnrichBatchRequest {
  limit?: number
  mode?: 'auto' | 'metadata_only' | 'llm'
}

export interface LinkEnrichBatchResultDTO {
  ok: boolean
  mode?: string
  processed?: number
  enriched?: number
  metadata_enriched?: number
  llm_enriched?: number
  ai_enriched?: number
  updated?: number
  skipped?: number
  failed?: number
  blocked_paid?: number
  tokens_used?: number
  ai_skipped_reason?: string | null
  items?: VaultLinkDTO[]
  warnings?: string[]
  detail?: string
  message?: string
}

export interface LinkLicenseNoticeDTO {
  ok: boolean
  filename: string
  content: string
  license_spdx?: string | null
  license_grade?: LicenseGrade | string | null
}

export interface PanWorkbenchStatusDTO {
  ok: boolean
  enabled: boolean
  online: boolean
  base_url: string
  version?: string | null
  detail?: string | null
  saved?: boolean
  error?: string | null
}

export interface PanWorkbenchTestRequest {
  enabled?: boolean
  base_url?: string
  pan_access_token?: string | null
  save?: boolean
}

export interface PanCheckAndRelayRequest {
  link_ids?: number[]
  filters?: LinksExportRequest['filters']
  target_providers?: string[]
  dry_check_only?: boolean
}

export interface PanCoreRelayedItem {
  link_id: number
  title?: string
  url?: string
  norm_url?: string
  provider?: string
  check_status?: string
  relay_status?: string
  task_id?: string | null
  ad_shell_suspected?: boolean
}

export interface PanExtendedCheckedItem {
  link_id: number
  title?: string
  url?: string
  norm_url?: string
  provider?: string
  check_status?: string
  bundle_role?: string
  source_deleted?: boolean
}

export interface PanSkippedBlockedItem {
  link_id: number
  reason: string
  detail?: string
}

export interface PanCheckAndRelayResultDTO {
  ok: boolean
  dry_check_only?: boolean
  matched_count?: number
  task_id?: string | null
  core_relayed: PanCoreRelayedItem[]
  extended_checked: PanExtendedCheckedItem[]
  skipped_blocked: PanSkippedBlockedItem[]
  detail?: string
}

export interface PanImportSourcesRequest {
  link_ids: number[]
  confirm_register?: boolean
}

export interface PanImportSearchSourceItem {
  link_id: number
  title?: string
  url: string
  detected_ok?: boolean
  source_name?: string
  search_url_template?: string
  preview_count?: number
  registered?: boolean
  source_id?: string | null
  message?: string
}

export interface PanImportTgChannelItem {
  link_id: number
  title?: string
  url: string
  channel?: string
  imported?: boolean
  mode?: string
  message?: string
}

export interface PanImportSourcesResultDTO {
  ok: boolean
  confirm_register: boolean
  pan_search: PanImportSearchSourceItem[]
  tg_channels: PanImportTgChannelItem[]
  tg_import_summary?: {
    channels?: string[]
    mode?: string
    executed?: boolean
    imported_count?: number
    skipped_count?: number
  }
  skipped_blocked: PanSkippedBlockedItem[]
  detail?: string
}
