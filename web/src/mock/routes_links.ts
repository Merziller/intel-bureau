/**
 * 资源金库（Link Vault）与异步历史窗口补采 Mock 路由。
 * 保持 100% 开源中性示范数据，完整模拟实时 NDA 双闸、14 网盘、3 色协议灯、手动贴正文挖链与导出。
 */
import type {
  ArticleCardDTO,
  ExportSafeGroupDTO,
  HandledState,
  LinkMentionDTO,
  LinksCountsDTO,
  LinksExportFormat,
  LinksGroupStatsDTO,
  PanCoreRelayedItem,
  PanExtendedCheckedItem,
  PanImportSearchSourceItem,
  PanImportTgChannelItem,
  PanSkippedBlockedItem,
  SiteProfileDTO,
  VaultLinkDTO,
  VaultTrackOption,
  WindowBackfillJobDTO,
} from '@/api/types'
import { deepMerge } from '@/api/settingsPaths'
import { groupById, groupKey, WHITELIST } from './data/groups'
import { clone, err, ok, type Route } from './routes'
import { S } from './state'
import { HOUR, iso } from './util'

const NOW = Date.now()

const TRACKS: VaultTrackOption[] = [
  { key: 'ai_coding', label: 'AI 编程与开发工具' },
  { key: 'comfy_workflow', label: '工作流与模型资产' },
  { key: 'content_ops', label: '内容创作与自动化' },
  { key: 'open_data', label: '语料与公开数据集' },
  { key: 'design_assets', label: '设计素材与排版' },
]

const HIGH_RISK_WORDS = ['VIP', '付费', '签约', '训练营', '内部', '星球', '私密', '保密']

const MOCK_GROUPS: ExportSafeGroupDTO[] = [
  ...WHITELIST.map((g, idx) => {
    const k = groupKey(g)
    const highRisk = HIGH_RISK_WORDS.some((w) => g.name.includes(w))
    return {
      group_key: k,
      group_name: g.name,
      platform: g.platform,
      whitelisted: true,
      confidential: false,
      export_safe: idx < 5 && !highRisk,
      netdisk_count: idx < 4 ? 3 - (idx % 2) : idx < 7 ? 2 : 0,
      link_count: 4 + (idx % 5),
      high_risk_hint: highRisk,
      risk_reasons: highRisk ? ['群名含高风险提醒词'] : [],
      tags: [...g.tags],
    }
  }),
  {
    group_key: 'wechat:demo_camp_highrisk',
    group_name: 'AI 实战训练营（示范高危群）',
    platform: 'wechat',
    whitelisted: true,
    confidential: false,
    export_safe: false,
    netdisk_count: 2,
    link_count: 5,
    high_risk_hint: true,
    risk_reasons: ['群名含「训练营」提醒词，授权对外导出前请人工核实版权'],
    tags: ['示例', '需人工核实'],
  },
  {
    group_key: 'feishu:demo_nda_locked',
    group_name: '合作方保密评审群（示范涉密锁定）',
    platform: 'feishu',
    whitelisted: true,
    confidential: true,
    export_safe: false,
    netdisk_count: 1,
    link_count: 2,
    high_risk_hint: true,
    risk_reasons: ['已标记为涉密 NDA 群，禁止对外导出'],
    tags: ['涉密 NDA'],
  },
]

const SITE_KINDS = new Set(['pan_search', 'tool_site', 'tech_site', 'tg_channel', 'doc', 'video', 'short', 'web'])

let nextLinkId = 2000

const MOCK_LINKS: VaultLinkDTO[] = [
  {
    id: 101,
    norm_url: 'https://pan.quark.cn/s/mockPackClaude01',
    raw_url_first: 'https://pan.quark.cn/s/mockPackClaude01',
    host: 'pan.quark.cn',
    kind: 'netdisk',
    provider: 'quark',
    passcode: 'qk88',
    passcode_confidence: 'explicit',
    share_token: '/~mockQuarkToken01~:/',
    hop_depth: 1,
    title: 'Claude Code 多智能体工作流配置与 Hooks 范例合集（12GB）',
    summary_cn: '包含多仓库 worktree 模板、Hook 自动质检脚本与中文提示词手册，社区高频复用。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding', 'content_ops'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 9,
    first_seen_at: iso(NOW - 36 * HOUR),
    last_seen_at: iso(NOW - 2 * HOUR),
    source_group: 'Claude Code 实战营',
    source_quote: '整理了一套开箱即用的 hooks 模板放夸克盘了，提取码 qk88',
    mentions: [
      {
        id: 1,
        link_id: 101,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 A***k',
        sent_at: iso(NOW - 2 * HOUR),
        source_field: 'text',
        extract_code: 'qk88',
        share_token: '/~mockQuarkToken01~:/',
        context_snippet: '整理了一套开箱即用的 hooks 模板放夸克盘了，链接 https://pan.quark.cn/s/mockPackClaude01 提取码 qk88，欢迎拿去改。',
        confidential: 0,
      },
      {
        id: 2,
        link_id: 101,
        group_key: 'feishu:oc_5f2a9c71e0d84b6aa3c1d9e07b4f6a21',
        group_name: '飞书 · 增长小组',
        platform: 'feishu',
        sender_masked: '群友 R***n',
        sent_at: iso(NOW - 5 * HOUR),
        source_field: 'quote_text',
        extract_code: 'qk88',
        context_snippet: '同推荐这套 worktree 模板，今天团队刚落地，确实省心。',
        confidential: 0,
      },
    ],
  },
  {
    id: 102,
    norm_url: 'https://pan.baidu.com/s/1mockComfyPack02',
    raw_url_first: 'https://pan.baidu.com/s/1mockComfyPack02',
    host: 'pan.baidu.com',
    kind: 'netdisk',
    provider: 'baidu',
    passcode: 'cf92',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: 'ComfyUI 轻量节点整合与分镜工作流模板（14GB）',
    summary_cn: '打包常用开源节点配置 JSON 与分镜线稿对照样例，适合本地直接加载调试。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['comfy_workflow', 'design_assets'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 7,
    first_seen_at: iso(NOW - 18 * HOUR),
    last_seen_at: iso(NOW - 3 * HOUR),
    source_group: '水彩手绘研习社',
    source_quote: '线稿两步法节点 JSON 传百度网盘了，提取码 cf92',
    mentions: [
      {
        id: 3,
        link_id: 102,
        group_key: groupKey(groupById('sh8')),
        group_name: '水彩手绘研习社',
        platform: 'wechat',
        sender_masked: '群友 M***u',
        sent_at: iso(NOW - 3 * HOUR),
        source_field: 'text',
        extract_code: 'cf92',
        context_snippet: '线稿两步法节点 JSON 传百度网盘了 https://pan.baidu.com/s/1mockComfyPack02 提取码 cf92',
        confidential: 0,
      },
    ],
  },
  {
    id: 103,
    norm_url: 'https://www.alipan.com/s/mockN8nFlow03',
    raw_url_first: 'https://www.alipan.com/s/mockN8nFlow03',
    host: 'www.alipan.com',
    kind: 'netdisk',
    provider: 'aliyun',
    passcode: 'n8n5',
    passcode_confidence: 'inferred',
    hop_depth: 2,
    parent_link_id: 301,
    title: 'n8n 自动化选题与字幕校对流水线 JSON 工程',
    summary_cn: '从公众号深度文章正文中二次提取的网盘工程包，含多语种字幕时间轴模板。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['content_ops', 'ai_coding'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 6,
    first_seen_at: iso(NOW - 14 * HOUR),
    last_seen_at: iso(NOW - 4 * HOUR),
    source_group: '飞书 · 增长小组',
    source_quote: '原文末尾附了阿里云盘工程模板，口令 120 秒内补发为 n8n5',
    mentions: [
      {
        id: 4,
        link_id: 103,
        group_key: 'feishu:oc_5f2a9c71e0d84b6aa3c1d9e07b4f6a21',
        group_name: '飞书 · 增长小组',
        platform: 'feishu',
        sender_masked: '群友 R***n',
        sent_at: iso(NOW - 4 * HOUR),
        source_field: 'hop_extract',
        extract_code: 'n8n5',
        context_snippet: '从公众号《n8n 内容流水线自动化实战》二跳抽链命中，紧邻消息补充：n8n5',
        confidential: 0,
      },
    ],
  },
  {
    id: 104,
    norm_url: 'https://www.123pan.com/s/mockDataset04',
    raw_url_first: 'https://www.123pan.com/s/mockDataset04',
    host: 'www.123pan.com',
    kind: 'netdisk',
    provider: '123pan',
    passcode: 'ds24',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '公开中文微调问答与表格解析测试集（11GB）',
    summary_cn: '免限速 123 云盘直链，含清洗后 JSONL 对话评测集与基准脚本。',
    license_grade: 'green',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['open_data', 'ai_coding'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 5,
    first_seen_at: iso(NOW - 20 * HOUR),
    last_seen_at: iso(NOW - 5 * HOUR),
    source_group: 'AI 出图研究所',
    source_quote: '评测数据集放 123 盘不限速，提取码 ds24',
    mentions: [
      {
        id: 5,
        link_id: 104,
        group_key: groupKey(groupById('aiimg')),
        group_name: 'AI 出图研究所',
        platform: 'wechat',
        sender_masked: '群友 D***g',
        sent_at: iso(NOW - 5 * HOUR),
        source_field: 'text',
        extract_code: 'ds24',
        context_snippet: '评测数据集放 123 盘不限速 https://www.123pan.com/s/mockDataset04 提取码 ds24',
        confidential: 0,
      },
    ],
  },
  {
    id: 105,
    norm_url: 'https://drive.uc.cn/s/mockUcPack05',
    raw_url_first: 'https://drive.uc.cn/s/mockUcPack05',
    host: 'drive.uc.cn',
    kind: 'netdisk',
    provider: 'uc',
    passcode: 'uc33',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '短剧分镜脚本与镜头语言对照表（示范模板库）',
    summary_cn: '包含三段式镜头描述词表与字幕压制常用参数对照文档。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['content_ops'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 4,
    first_seen_at: iso(NOW - 24 * HOUR),
    last_seen_at: iso(NOW - 6 * HOUR),
    source_group: '短剧出海交流',
    source_quote: '把镜头词表更新到 UC 网盘了，提取码 uc33',
    mentions: [
      {
        id: 6,
        link_id: 105,
        group_key: 'qq:615930284',
        group_name: '短剧出海交流',
        platform: 'qq',
        sender_masked: '群友 K***n',
        sent_at: iso(NOW - 6 * HOUR),
        source_field: 'text',
        extract_code: 'uc33',
        context_snippet: '把镜头词表更新到 UC 网盘了 https://drive.uc.cn/s/mockUcPack05 提取码 uc33',
        confidential: 0,
      },
    ],
  },
  {
    id: 106,
    norm_url: 'https://pan.xunlei.com/s/mockXunleiPack06',
    raw_url_first: 'https://pan.xunlei.com/s/mockXunleiPack06',
    host: 'pan.xunlei.com',
    kind: 'netdisk',
    provider: 'xunlei',
    passcode: 'xl77',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '本地语音合成音色参考包与模型权重备份（16GB）',
    summary_cn: '社区整理的开源语音合成示例音频与参数配置文件，含校验 SHA256。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['comfy_workflow', 'open_data'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 4,
    first_seen_at: iso(NOW - 28 * HOUR),
    last_seen_at: iso(NOW - 7 * HOUR),
    source_group: 'ComfyUI 工作流研究',
    source_quote: '大体积权重镜像传迅雷盘了，码 xl77',
    mentions: [
      {
        id: 7,
        link_id: 106,
        group_key: 'qq:852117306',
        group_name: 'ComfyUI 工作流研究',
        platform: 'qq',
        sender_masked: '群友 A***j',
        sent_at: iso(NOW - 7 * HOUR),
        source_field: 'text',
        extract_code: 'xl77',
        context_snippet: '大体积权重镜像传迅雷盘了 https://pan.xunlei.com/s/mockXunleiPack06 提取码 xl77',
        confidential: 0,
      },
    ],
  },
  {
    id: 107,
    norm_url: 'https://cloud.189.cn/t/mockTianyi07',
    raw_url_first: 'https://cloud.189.cn/t/mockTianyi07',
    host: 'cloud.189.cn',
    kind: 'netdisk',
    provider: 'tianyi',
    passcode: 'ty91',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '跨平台桌面自动化脚本与环境变量模板集',
    summary_cn: '覆盖 Windows / macOS 常见命令行效率脚本与排查清单。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 3,
    first_seen_at: iso(NOW - 30 * HOUR),
    last_seen_at: iso(NOW - 8 * HOUR),
    source_group: 'AI 实战训练营（示范高危群）',
    source_quote: '来自未授权群的示例网盘链接，用于在金矿视图提醒授权 NDA 闸',
    mentions: [
      {
        id: 8,
        link_id: 107,
        group_key: 'wechat:demo_camp_highrisk',
        group_name: 'AI 实战训练营（示范高危群）',
        platform: 'wechat',
        sender_masked: '群友 L***o',
        sent_at: iso(NOW - 8 * HOUR),
        source_field: 'text',
        extract_code: 'ty91',
        context_snippet: '训练营群内补充脚本合集 https://cloud.189.cn/t/mockTianyi07 访问码 ty91',
        confidential: 0,
      },
    ],
  },
  {
    id: 108,
    norm_url: 'https://www.lanzoue.com/imockLanzou08',
    raw_url_first: 'https://www.lanzoue.com/imockLanzou08',
    host: 'www.lanzoue.com',
    kind: 'netdisk',
    provider: 'lanzou',
    passcode: 'lz45',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '轻量 Markdown 排版样式包与 SVG 图标库',
    summary_cn: '单包不到 12MB，蓝奏云免登录直下，附带多种技术专栏排版样式。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['design_assets', 'content_ops'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 3,
    first_seen_at: iso(NOW - 32 * HOUR),
    last_seen_at: iso(NOW - 9 * HOUR),
    source_group: '小红书起号营',
    source_quote: '免登录直下样式包，提取码 lz45',
    mentions: [
      {
        id: 9,
        link_id: 108,
        group_key: groupKey(groupById('xhs')),
        group_name: '小红书起号营',
        platform: 'wechat',
        sender_masked: '群友 Q***7',
        sent_at: iso(NOW - 9 * HOUR),
        source_field: 'text',
        extract_code: 'lz45',
        context_snippet: '排版样式压缩包放蓝奏了 https://www.lanzoue.com/imockLanzou08 密码 lz45',
        confidential: 0,
      },
    ],
  },
  {
    id: 109,
    norm_url: 'https://yun.139.com/shareweb/#/w/i/mockCaiyun09',
    raw_url_first: 'https://yun.139.com/shareweb/#/w/i/mockCaiyun09',
    host: 'yun.139.com',
    kind: 'netdisk',
    provider: 'caiyun',
    passcode: 'cy68',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '移动云盘路由保留实测包 · 历史归档精选资料',
    summary_cn: '验证保留移动云盘 #/ SPA 路由并剥离伪锚点后的完整可用链接。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['open_data'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 2,
    first_seen_at: iso(NOW - 34 * HOUR),
    last_seen_at: iso(NOW - 10 * HOUR),
    source_group: 'Claude Code 实战营',
    source_quote: '移动云盘不限流量链接，提取码 cy68',
    mentions: [
      {
        id: 10,
        link_id: 109,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 Z***g',
        sent_at: iso(NOW - 10 * HOUR),
        source_field: 'text',
        extract_code: 'cy68',
        context_snippet: '移动云盘归档链接 https://yun.139.com/shareweb/#/w/i/mockCaiyun09 提取码 cy68',
        confidential: 0,
      },
    ],
  },
  {
    id: 110,
    norm_url: 'https://115.com/s/mock115Pack10',
    raw_url_first: 'https://115.com/s/mock115Pack10',
    host: '115.com',
    kind: 'netdisk',
    provider: '115',
    passcode: 'p115',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '开源字体与无版权高清背景纹理包（22GB）',
    summary_cn: '汇集 OFL / CC0 协议可商用开源字体及设计底图素材包。',
    license_grade: 'green',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['design_assets'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 2,
    first_seen_at: iso(NOW - 40 * HOUR),
    last_seen_at: iso(NOW - 11 * HOUR),
    source_group: '水彩手绘研习社',
    source_quote: 'OFL 开源字体合集放 115 了，访问码 p115',
    mentions: [
      {
        id: 11,
        link_id: 110,
        group_key: groupKey(groupById('sh8')),
        group_name: '水彩手绘研习社',
        platform: 'wechat',
        sender_masked: '群友 T***o',
        sent_at: iso(NOW - 11 * HOUR),
        source_field: 'text',
        extract_code: 'p115',
        context_snippet: '全部是 OFL 可商用字体 https://115.com/s/mock115Pack10 访问码 p115',
        confidential: 0,
      },
    ],
  },
  {
    id: 111,
    norm_url: 'https://drive.google.com/drive/folders/mockGdrive11',
    raw_url_first: 'https://drive.google.com/drive/folders/mockGdrive11',
    host: 'drive.google.com',
    kind: 'netdisk',
    provider: 'google_drive',
    passcode: null,
    passcode_confidence: 'none',
    hop_depth: 1,
    title: '英文多语种大模型提示词基准评测集（公开只读文件夹）',
    summary_cn: 'Google Drive 免提取码公开文件夹，包含评测脚本与英文对比样本。',
    license_grade: 'green',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['open_data'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 2,
    first_seen_at: iso(NOW - 48 * HOUR),
    last_seen_at: iso(NOW - 13 * HOUR),
    source_group: 'Claude Code 实战营',
    mentions: [
      {
        id: 12,
        link_id: 111,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 L***o',
        sent_at: iso(NOW - 13 * HOUR),
        source_field: 'text',
        context_snippet: '海外评测对比样本在这里 https://drive.google.com/drive/folders/mockGdrive11',
        confidential: 0,
      },
    ],
  },
  // ── GitHub 仓库（含 3 色协议灯 + 灰态待核验 + Win 绿色包） ──
  {
    id: 201,
    norm_url: 'https://github.com/ollama/ollama',
    raw_url_first: 'https://github.com/ollama/ollama',
    host: 'github.com',
    kind: 'github',
    title: 'ollama/ollama',
    summary_cn: '本机一键运行开源大语言模型的标准 CLI 与本地 API 服务，MIT 协议可安心集成。',
    license_spdx: 'MIT',
    license_grade: 'green',
    release_readiness: 'win_portable',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding', 'dev_tools'],
    stars: 152400,
    language: 'Go',
    has_win_release: true,
    meta: { owner: 'ollama', repo: 'ollama', stars: 152400, language: 'Go', has_win_release: true, latest_tag: 'v0.6.5', readme_warnings: [] },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 14,
    first_seen_at: iso(NOW - 72 * HOUR),
    last_seen_at: iso(NOW - 1 * HOUR),
    source_group: 'Claude Code 实战营',
    mentions: [
      {
        id: 21,
        link_id: 201,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 S***g',
        sent_at: iso(NOW - 1 * HOUR),
        source_field: 'text',
        context_snippet: '本地跑离线模型直接用 https://github.com/ollama/ollama，MIT 协议零负担，官网有 Win 独立包。',
        confidential: 0,
      },
    ],
  },
  {
    id: 202,
    norm_url: 'https://github.com/doocs/md',
    raw_url_first: 'https://github.com/doocs/md',
    host: 'github.com',
    kind: 'github',
    title: 'doocs/md',
    summary_cn: '高颜值微信 Markdown 排版编辑器，支持一键代码高亮、图床与多套极简主题。',
    license_spdx: 'MIT',
    license_grade: 'green',
    release_readiness: 'win_portable',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['content_ops', 'design_assets'],
    stars: 10400,
    language: 'Vue',
    has_win_release: true,
    meta: { owner: 'doocs', repo: 'md', stars: 10400, language: 'Vue', has_win_release: true, latest_tag: 'v2.1.0' },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 8,
    first_seen_at: iso(NOW - 48 * HOUR),
    last_seen_at: iso(NOW - 2 * HOUR),
    source_group: '飞书 · 内容中台',
    mentions: [
      {
        id: 22,
        link_id: 202,
        group_key: 'feishu:oc_9b04e3d2c6a14f7d8e5b2a1c0f9d3e77',
        group_name: '飞书 · 内容中台',
        platform: 'feishu',
        sender_masked: '群友 Y***n',
        sent_at: iso(NOW - 2 * HOUR),
        source_field: 'text',
        context_snippet: '公众号排版推荐 https://github.com/doocs/md，MIT 协议很干净。',
        confidential: 0,
      },
    ],
  },
  {
    id: 203,
    norm_url: 'https://github.com/n8n-io/n8n',
    raw_url_first: 'https://github.com/n8n-io/n8n',
    host: 'github.com',
    kind: 'github',
    title: 'n8n-io/n8n',
    summary_cn: '可视化自托管工作流编排平台，含 400+ 连接器；注意采用公平源码协议（Fair-code），商用需合规自用不转售。',
    license_spdx: 'Sustainable Use License',
    license_grade: 'yellow',
    release_readiness: 'release',
    commercial_fit: 'yellow',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding', 'content_ops'],
    stars: 128300,
    language: 'TypeScript',
    has_win_release: false,
    meta: { owner: 'n8n-io', repo: 'n8n', stars: 128300, language: 'TypeScript', readme_warnings: ['受限商用协议，仅限内部使用与非转售场景'] },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 11,
    first_seen_at: iso(NOW - 60 * HOUR),
    last_seen_at: iso(NOW - 3 * HOUR),
    source_group: '飞书 · 增长小组',
    mentions: [
      {
        id: 23,
        link_id: 203,
        group_key: 'feishu:oc_5f2a9c71e0d84b6aa3c1d9e07b4f6a21',
        group_name: '飞书 · 增长小组',
        platform: 'feishu',
        sender_masked: '群友 R***n',
        sent_at: iso(NOW - 3 * HOUR),
        source_field: 'text',
        context_snippet: '自动化流水线底座 https://github.com/n8n-io/n8n，内部自用非常稳，注意协议限制勿直接打包转售。',
        confidential: 0,
      },
    ],
  },
  {
    id: 204,
    norm_url: 'https://github.com/openai/whisper',
    raw_url_first: 'https://github.com/openai/whisper',
    host: 'github.com',
    kind: 'github',
    title: 'openai/whisper',
    summary_cn: '多语种离线语音识别与字幕时间轴生成引擎，MIT 协议，开源视频字幕流水线基石。',
    license_spdx: 'MIT',
    license_grade: 'green',
    release_readiness: 'source_only',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['content_ops', 'ai_coding'],
    stars: 79600,
    language: 'Python',
    has_win_release: false,
    meta: { owner: 'openai', repo: 'whisper', stars: 79600, language: 'Python' },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 9,
    first_seen_at: iso(NOW - 50 * HOUR),
    last_seen_at: iso(NOW - 4 * HOUR),
    source_group: '短剧出海交流',
    mentions: [
      {
        id: 24,
        link_id: 204,
        group_key: 'qq:615930284',
        group_name: '短剧出海交流',
        platform: 'qq',
        sender_masked: '群友 K***n',
        sent_at: iso(NOW - 4 * HOUR),
        source_field: 'text',
        context_snippet: '批量出双语字幕还是 https://github.com/openai/whisper 最准。',
        confidential: 0,
      },
    ],
  },
  {
    id: 205,
    norm_url: 'https://github.com/FunAudioLLM/CosyVoice',
    raw_url_first: 'https://github.com/FunAudioLLM/CosyVoice',
    host: 'github.com',
    kind: 'github',
    title: 'FunAudioLLM/CosyVoice',
    summary_cn: 'Apache-2.0 协议高质量多语种语音合成仓库，支持零样本音色克隆与本地部署。',
    license_spdx: 'Apache-2.0',
    license_grade: 'green',
    release_readiness: 'win_portable',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['comfy_workflow', 'content_ops'],
    stars: 16200,
    language: 'Python',
    has_win_release: true,
    meta: { owner: 'FunAudioLLM', repo: 'CosyVoice', stars: 16200, language: 'Python', has_win_release: true },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 6,
    first_seen_at: iso(NOW - 30 * HOUR),
    last_seen_at: iso(NOW - 5 * HOUR),
    source_group: '短剧出海交流',
    mentions: [
      {
        id: 25,
        link_id: 205,
        group_key: 'qq:615930284',
        group_name: '短剧出海交流',
        platform: 'qq',
        sender_masked: '群友 A***j',
        sent_at: iso(NOW - 5 * HOUR),
        source_field: 'text',
        context_snippet: '配音可以接 https://github.com/FunAudioLLM/CosyVoice，Apache-2.0 协议放心用。',
        confidential: 0,
      },
    ],
  },
  {
    id: 206,
    norm_url: 'https://github.com/comfyanonymous/ComfyUI',
    raw_url_first: 'https://github.com/comfyanonymous/ComfyUI',
    host: 'github.com',
    kind: 'github',
    title: 'comfyanonymous/ComfyUI',
    summary_cn: '节点式 AI 图像与视频扩散模型引擎，GPL-3.0 协议（衍生整合包需注意开源传染条款）。',
    license_spdx: 'GPL-3.0',
    license_grade: 'yellow',
    release_readiness: 'win_portable',
    commercial_fit: 'yellow',
    risk_flag: 'ok',
    biz_tracks: ['comfy_workflow'],
    stars: 90100,
    language: 'Python',
    has_win_release: true,
    meta: { owner: 'comfyanonymous', repo: 'ComfyUI', stars: 90100, language: 'Python', has_win_release: true, readme_warnings: ['GPL-3.0 协议：二次分发需同协议开源'] },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 10,
    first_seen_at: iso(NOW - 90 * HOUR),
    last_seen_at: iso(NOW - 6 * HOUR),
    source_group: 'ComfyUI 工作流研究',
    mentions: [
      {
        id: 26,
        link_id: 206,
        group_key: 'qq:852117306',
        group_name: 'ComfyUI 工作流研究',
        platform: 'qq',
        sender_masked: '群友 S***n',
        sent_at: iso(NOW - 6 * HOUR),
        source_field: 'text',
        context_snippet: '官方绿色包刚更新了 https://github.com/comfyanonymous/ComfyUI',
        confidential: 0,
      },
    ],
  },
  {
    id: 207,
    norm_url: 'https://github.com/demo-org/nc-licensed-weights-toolkit',
    raw_url_first: 'https://github.com/demo-org/nc-licensed-weights-toolkit',
    host: 'github.com',
    kind: 'github',
    title: 'demo-org/nc-licensed-weights-toolkit',
    summary_cn: '含 CC-BY-NC-4.0 非商业协议声明及外接付费 API 依赖提示，已自动拦截商业整理单。',
    license_spdx: 'CC-BY-NC-4.0',
    license_grade: 'red',
    release_readiness: 'source_only',
    commercial_fit: 'red',
    risk_flag: 'ok',
    biz_tracks: ['comfy_workflow'],
    stars: 2300,
    language: 'Python',
    has_win_release: false,
    meta: { owner: 'demo-org', repo: 'nc-licensed-weights-toolkit', stars: 2300, language: 'Python', readme_warnings: ['CC-BY-NC 禁止商业用途', 'README 含付费外部 API Key 说明'] },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 3,
    first_seen_at: iso(NOW - 24 * HOUR),
    last_seen_at: iso(NOW - 10 * HOUR),
    source_group: 'AI 出图研究所',
    mentions: [
      {
        id: 27,
        link_id: 207,
        group_key: groupKey(groupById('aiimg')),
        group_name: 'AI 出图研究所',
        platform: 'wechat',
        sender_masked: '群友 X***u',
        sent_at: iso(NOW - 10 * HOUR),
        source_field: 'text',
        context_snippet: '这个脚本只适合个人测试 https://github.com/demo-org/nc-licensed-weights-toolkit，协议写了 NC 禁商用。',
        confidential: 0,
      },
    ],
  },
  {
    id: 208,
    norm_url: 'https://github.com/demo-org/fresh-unverified-cli',
    raw_url_first: 'https://github.com/demo-org/fresh-unverified-cli',
    host: 'github.com',
    kind: 'github',
    title: 'demo-org/fresh-unverified-cli',
    summary_cn: '新入库仓库尚未完成协议字段核验（灰态待核验），请勿直接打包商用。',
    license_spdx: null,
    license_grade: 'unknown',
    release_readiness: 'source_only',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding'],
    stars: 420,
    language: 'Rust',
    has_win_release: false,
    meta: { owner: 'demo-org', repo: 'fresh-unverified-cli', stars: 420, language: 'Rust' },
    enrich_status: 'pending',
    handled_state: 'new',
    mention_count: 2,
    first_seen_at: iso(NOW - 5 * HOUR),
    last_seen_at: iso(NOW - 4 * HOUR),
    source_group: 'Claude Code 实战营',
    mentions: [
      {
        id: 28,
        link_id: 208,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 L***o',
        sent_at: iso(NOW - 4 * HOUR),
        source_field: 'text',
        context_snippet: '刚看到的 Rust 小工具 https://github.com/demo-org/fresh-unverified-cli 还没写 LICENSE',
        confidential: 0,
      },
    ],
  },
  // ── X & 公众号干货（包含二跳挖出子链接！） ──
  {
    id: 301,
    norm_url: 'https://mp.weixin.qq.com/s/mock-n8n-pipeline-001',
    raw_url_first: 'https://mp.weixin.qq.com/s/mock-n8n-pipeline-001',
    host: 'mp.weixin.qq.com',
    kind: 'wechat_article',
    hop_depth: 1,
    title: 'n8n 内容流水线自动化实战：从选题到多语种字幕校对',
    summary_cn: '详述 4 步自动拉流、校对与排版方案；已从正文中二跳挖出 2 条隐藏网盘与代码仓链接。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['content_ops', 'ai_coding'],
    author: '自动化实验室（示例）',
    meta: {
      author: '自动化实验室（示例）',
      words: 4200,
      extracted_children: 2,
      article_card: {
        card_type: 'tutorial_workflow',
        card_label: '教程与工作流',
        summary_cn: '拆解 n8n 自动抓取与多语种字幕时间轴校对的 4 步可落地流水线。',
        key_points: [
          '使用 Webhook + 定时触发器分离内容拉取与重试队列',
          '字幕分段校对采用滑动窗口，避免长视频上下文截断',
          '成品工作流 JSON 已通过正文二跳抽链归档至网盘',
        ],
        actionable_tips: ['建议直接导入模板 JSON 后替换本地模型接口地址即可开跑'],
      },
    },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 6,
    first_seen_at: iso(NOW - 16 * HOUR),
    last_seen_at: iso(NOW - 3 * HOUR),
    source_group: '飞书 · 增长小组',
    child_links: [
      {
        id: 103,
        norm_url: 'https://www.alipan.com/s/mockN8nFlow03',
        kind: 'netdisk',
        provider: 'aliyun',
        passcode: 'n8n5',
        title: 'n8n 自动化选题与字幕校对流水线 JSON 工程',
        handled_state: 'new',
        mention_count: 6,
      },
      {
        id: 203,
        norm_url: 'https://github.com/n8n-io/n8n',
        kind: 'github',
        license_grade: 'yellow',
        license_spdx: 'Sustainable Use License',
        title: 'n8n-io/n8n',
        handled_state: 'new',
        mention_count: 11,
      },
    ],
    mentions: [
      {
        id: 31,
        link_id: 301,
        group_key: 'feishu:oc_5f2a9c71e0d84b6aa3c1d9e07b4f6a21',
        group_name: '飞书 · 增长小组',
        platform: 'feishu',
        sender_masked: '群友 R***n',
        sent_at: iso(NOW - 3 * HOUR),
        source_field: 'text',
        context_snippet: '这篇长文把工作流拆分得很透彻 https://mp.weixin.qq.com/s/mock-n8n-pipeline-001 里面隐藏给了阿里盘工程包。',
        confidential: 0,
      },
    ],
  },
  {
    id: 302,
    norm_url: 'https://x.com/devtools_weekly/status/1850000000000000003',
    raw_url_first: 'https://x.com/devtools_weekly/status/1850000000000000003',
    host: 'x.com',
    kind: 'x',
    hop_depth: 1,
    title: '@devtools_weekly：用 git worktree 并行跑 6 个编程 Agent 的目录隔离实践',
    summary_cn: '详细拆解多 Agent 并行改动避免锁冲突的 5 条工程规范，含仓库范例二跳链接。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding'],
    author: '@devtools_weekly',
    meta: {
      author: '@devtools_weekly',
      likes: 5320,
      retweets: 911,
      replies: 184,
      article_card: {
        card_type: 'case_study',
        card_label: '案例复盘',
        summary_cn: '总结多编程智能体共享代码仓库时的 git worktree 目录与分支隔离规范。',
        key_points: [
          '每个并发 Agent 独占独立 worktree，避免锁文件与暂存区相互覆盖',
          '只读审计角色共享只读视图，作者角色独立工作区再统一合并',
          '配套二跳引用已命中开源项目与官方 Hook 规范文档',
        ],
        actionable_tips: ['并发前为每个 Agent 指定独占目录与明确完成条件'],
      },
    },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 7,
    first_seen_at: iso(NOW - 12 * HOUR),
    last_seen_at: iso(NOW - 2 * HOUR),
    source_group: 'Claude Code 实战营',
    child_links: [
      {
        id: 201,
        norm_url: 'https://github.com/ollama/ollama',
        kind: 'github',
        license_grade: 'green',
        license_spdx: 'MIT',
        title: 'ollama/ollama',
        handled_state: 'new',
        mention_count: 14,
      },
    ],
    mentions: [
      {
        id: 32,
        link_id: 302,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 L***o',
        sent_at: iso(NOW - 2 * HOUR),
        source_field: 'text',
        context_snippet: 'X 上这篇 worktree 并发实测值得一看 https://x.com/devtools_weekly/status/1850000000000000003',
        confidential: 0,
      },
    ],
  },
  {
    id: 303,
    norm_url: 'https://mp.weixin.qq.com/s/mock-comic-layout-002',
    raw_url_first: 'https://mp.weixin.qq.com/s/mock-comic-layout-002',
    host: 'mp.weixin.qq.com',
    kind: 'wechat_article',
    hop_depth: 2,
    parent_link_id: 302,
    title: 'AI 漫画分镜与角色一致性：线稿锁定的 6 个实操细节',
    summary_cn: '公众号实操拆解，已通过正文二跳抽取出配套百度网盘分镜模板包。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['design_assets', 'comfy_workflow'],
    author: '绘本工坊观察（示例）',
    meta: { author: '绘本工坊观察（示例）', words: 3400 },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 5,
    first_seen_at: iso(NOW - 22 * HOUR),
    last_seen_at: iso(NOW - 4 * HOUR),
    source_group: '水彩手绘研习社',
    child_links: [
      {
        id: 102,
        norm_url: 'https://pan.baidu.com/s/1mockComfyPack02',
        kind: 'netdisk',
        provider: 'baidu',
        passcode: 'cf92',
        title: 'ComfyUI 轻量节点整合与分镜工作流模板（14GB）',
        handled_state: 'new',
        mention_count: 7,
      },
    ],
    mentions: [
      {
        id: 33,
        link_id: 303,
        group_key: groupKey(groupById('sh8')),
        group_name: '水彩手绘研习社',
        platform: 'wechat',
        sender_masked: '群友 T***o',
        sent_at: iso(NOW - 4 * HOUR),
        source_field: 'text',
        context_snippet: '这篇线稿锁定教程写得很细 https://mp.weixin.qq.com/s/mock-comic-layout-002',
        confidential: 0,
      },
    ],
  },
  // ── 精品网站 / 搜盘站 / TG 频道 / 在线文档 ──
  {
    id: 401,
    norm_url: 'https://pansearch-demo.example.org/',
    raw_url_first: 'https://pansearch-demo.example.org/',
    host: 'pansearch-demo.example.org',
    kind: 'pan_search',
    sub_kind: 'pan_search',
    hop_depth: 1,
    title: '聚合公开网盘检索导航站（示范）',
    summary_cn: '支持夸克/百度/阿里/123 多引擎聚合检索，具备清晰的网页搜索表单与结果直达。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['open_data'],
    meta: {
      site_role: 'pan_search',
      searchable: true,
      site_profile: {
        site_category: 'pan_search',
        category_label: '网盘搜索引擎',
        core_function: '聚合型公开网盘检索导航站，支持多引擎交叉检索与直达分享页。',
        target_users: '需要快速定位公开盘源与汇总检索入口的用户',
        pricing_hint: '公开免费访问，免登录直查',
        highlights: ['多网盘聚合搜索', '无需登录直查', '公开分享页解析友好'],
      },
    },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 6,
    first_seen_at: iso(NOW - 48 * HOUR),
    last_seen_at: iso(NOW - 3 * HOUR),
    source_group: 'AI 副业互助会',
    mentions: [
      {
        id: 41,
        link_id: 401,
        group_key: groupKey(groupById('side')),
        group_name: 'AI 副业互助会',
        platform: 'wechat',
        sender_masked: '群友 W***g',
        sent_at: iso(NOW - 3 * HOUR),
        source_field: 'text',
        context_snippet: '找冷门开源语料盘源可以用这个聚合搜盘站 https://pansearch-demo.example.org/',
        confidential: 0,
      },
    ],
  },
  {
    id: 402,
    norm_url: 'https://t.me/mock_opensource_share',
    raw_url_first: 'https://t.me/mock_opensource_share',
    host: 't.me',
    kind: 'tg_channel',
    sub_kind: 'tg_channel',
    hop_depth: 1,
    title: 't.me/mock_opensource_share · 开源工具与公开网盘分享频道',
    summary_cn: '每日搬运高星开源 Releases 与公开网盘工具合集，频道信息结构规整。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding', 'dev_tools'],
    meta: {
      site_role: 'tg_channel',
      site_profile: {
        site_category: 'tg_channel',
        category_label: 'Telegram 公开频道',
        core_function: '高频搬运开源 Releases 与公开网盘工具包的公开频道源。',
        target_users: '关注开源桌面工具与即时软件更新的技术爱好者',
        pricing_hint: '公开频道免费订阅',
        highlights: ['日更开源工具链', '结构化频道消息流', '支持外部频道同步扩展'],
      },
    },
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 5,
    first_seen_at: iso(NOW - 64 * HOUR),
    last_seen_at: iso(NOW - 5 * HOUR),
    source_group: 'Claude Code 实战营',
    mentions: [
      {
        id: 42,
        link_id: 402,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 K***n',
        sent_at: iso(NOW - 5 * HOUR),
        source_field: 'text',
        context_snippet: '这个 TG 频道经常发开源 Releases 整理 https://t.me/mock_opensource_share',
        confidential: 0,
      },
    ],
  },
  {
    id: 403,
    norm_url: 'https://docs.anthropic.com/en/docs/claude-code/hooks',
    raw_url_first: 'https://docs.anthropic.com/en/docs/claude-code/hooks',
    host: 'docs.anthropic.com',
    kind: 'tech_site',
    sub_kind: 'tech_site',
    hop_depth: 2,
    parent_link_id: 302,
    title: 'Claude Code Hooks 官方开发规范文档',
    summary_cn: '从 X 贴文中二跳挖出的官方技术文档页，完整说明 PreToolUse / PostToolUse 钩子。',
    license_grade: 'green',
    commercial_fit: 'green',
    risk_flag: 'ok',
    biz_tracks: ['ai_coding'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 4,
    first_seen_at: iso(NOW - 24 * HOUR),
    last_seen_at: iso(NOW - 6 * HOUR),
    source_group: 'Claude Code 实战营',
    mentions: [
      {
        id: 43,
        link_id: 403,
        group_key: 'qq:738204615',
        group_name: 'Claude Code 实战营',
        platform: 'qq',
        sender_masked: '群友 L***o',
        sent_at: iso(NOW - 6 * HOUR),
        source_field: 'hop_extract',
        context_snippet: '推文引用二跳抽链：官方 Hooks 接口规范。',
        confidential: 0,
      },
    ],
  },
  {
    id: 404,
    norm_url: 'https://svg-tools-demo.example.org/',
    raw_url_first: 'https://svg-tools-demo.example.org/',
    host: 'svg-tools-demo.example.org',
    kind: 'tool_site',
    sub_kind: 'tool_site',
    hop_depth: 1,
    title: '在线线性 SVG 图标精简与调色工具站（示范）',
    summary_cn: '纯前端 SVG 路径压缩与描边预览站点，适合深色仪表盘界面图标快速清理。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['design_assets'],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 3,
    first_seen_at: iso(NOW - 36 * HOUR),
    last_seen_at: iso(NOW - 8 * HOUR),
    source_group: '小红书起号营',
    mentions: [
      {
        id: 44,
        link_id: 404,
        group_key: groupKey(groupById('xhs')),
        group_name: '小红书起号营',
        platform: 'wechat',
        sender_masked: '群友 A***m',
        sent_at: iso(NOW - 8 * HOUR),
        source_field: 'text',
        context_snippet: '精简 SVG 路径很好用的在线工具 https://svg-tools-demo.example.org/',
        confidential: 0,
      },
    ],
  },
  // ── 疑似线索 & 噪音池 ──
  {
    id: 501,
    norm_url: 'manual-lead://wechat-miniprogram-share-01',
    raw_url_first: '【小程序卡片】群友分享资源包（需在微信内回复关键词领取）',
    host: 'wechat-miniprogram',
    kind: 'manual_lead',
    sub_kind: 'miniprogram',
    hop_depth: 1,
    title: '【疑似线索】微信群提及「评论区/私信领完整素材合集」',
    summary_cn: '原消息含网盘引导词或小程序卡片但无明文 URL，已保留原话上下文供人工核对跟进。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: ['design_assets'],
    enrich_status: 'skipped',
    handled_state: 'new',
    mention_count: 2,
    first_seen_at: iso(NOW - 10 * HOUR),
    last_seen_at: iso(NOW - 4 * HOUR),
    source_group: '水彩手绘研习社',
    mentions: [
      {
        id: 51,
        link_id: 501,
        group_key: groupKey(groupById('sh8')),
        group_name: '水彩手绘研习社',
        platform: 'wechat',
        sender_masked: '群友 C***n',
        sent_at: iso(NOW - 4 * HOUR),
        source_field: 'card',
        context_snippet: '发了一张网盘小程序卡片，附言：需要完整工程模板的在群里回“资料”我再单发口令。',
        confidential: 0,
      },
    ],
  },
  {
    id: 601,
    norm_url: 'https://vc.feishu.cn/j/998877665',
    raw_url_first: 'https://vc.feishu.cn/j/998877665',
    host: 'vc.feishu.cn',
    kind: 'noise',
    sub_kind: 'meeting',
    hop_depth: 1,
    title: '飞书视频会议临时链接（已自动归入噪音池）',
    summary_cn: '识别为一次性会议链接，默认不混入今日金矿或知识库主表。',
    license_grade: 'unknown',
    commercial_fit: 'unknown',
    risk_flag: 'ok',
    biz_tracks: [],
    enrich_status: 'skipped',
    handled_state: 'ignored',
    mention_count: 1,
    first_seen_at: iso(NOW - 16 * HOUR),
    last_seen_at: iso(NOW - 16 * HOUR),
    source_group: '飞书 · 增长小组',
    mentions: [
      {
        id: 61,
        link_id: 601,
        group_key: 'feishu:oc_5f2a9c71e0d84b6aa3c1d9e07b4f6a21',
        group_name: '飞书 · 增长小组',
        platform: 'feishu',
        sender_masked: '群友 R***n',
        sent_at: iso(NOW - 16 * HOUR),
        source_field: 'text',
        context_snippet: '今晚 8 点对齐会议室 https://vc.feishu.cn/j/998877665',
        confidential: 0,
      },
    ],
  },
  // ── 涉密 NDA 群样本（在导出与公开查询中自动硬隔离，绝不放行！） ──
  {
    id: 901,
    norm_url: 'https://pan.quark.cn/s/confidentialDemo901',
    raw_url_first: 'https://pan.quark.cn/s/confidentialDemo901',
    host: 'pan.quark.cn',
    kind: 'netdisk',
    provider: 'quark',
    passcode: 'nda9',
    passcode_confidence: 'explicit',
    hop_depth: 1,
    title: '【涉密 NDA 示例】内部合作评审素材包（默认拦截不可导出）',
    summary_cn: '来自已标记涉密 NDA 群，用于验证导出双闸与金矿视图硬隔离。',
    license_grade: 'red',
    commercial_fit: 'red',
    risk_flag: 'ok',
    biz_tracks: [],
    enrich_status: 'done',
    handled_state: 'new',
    mention_count: 1,
    first_seen_at: iso(NOW - 2 * HOUR),
    last_seen_at: iso(NOW - 2 * HOUR),
    source_group: '合作方保密评审群（示范涉密锁定）',
    mentions: [
      {
        id: 91,
        link_id: 901,
        group_key: 'feishu:demo_nda_locked',
        group_name: '合作方保密评审群（示范涉密锁定）',
        platform: 'feishu',
        sender_masked: '成员 ***',
        sent_at: iso(NOW - 2 * HOUR),
        source_field: 'text',
        extract_code: 'nda9',
        context_snippet: '涉密群内部资料包，严禁流向公开金矿或外部导出。',
        confidential: 1,
      },
    ],
  },
]

const BACKFILL_JOBS = new Map<string, { job: WindowBackfillJobDTO; polls: number }>()

function groupState(groupKeyStr?: string): ExportSafeGroupDTO | undefined {
  if (!groupKeyStr) return undefined
  return MOCK_GROUPS.find((g) => g.group_key === groupKeyStr)
}

function isLinkConfidential(link: VaultLinkDTO): boolean {
  const ms = link.mentions ?? []
  return ms.some((m) => Boolean(m.confidential) || Boolean(groupState(m.group_key)?.confidential))
}

function isLinkExportable(link: VaultLinkDTO): boolean {
  if (isLinkConfidential(link)) return false
  const ms = link.mentions ?? []
  if (!ms.length) return false
  return ms.some((m) => {
    if (m.source_field === 'manual_paste') return !m.confidential
    const g = groupState(m.group_key)
    return Boolean(g && !g.confidential && g.export_safe)
  })
}

function isPublicVisible(link: VaultLinkDTO): boolean {
  return !isLinkConfidential(link)
}

function getUnauthorizedGroupNames(link: VaultLinkDTO): string[] {
  const names: string[] = []
  for (const m of link.mentions ?? []) {
    if (m.confidential) continue
    const g = groupState(m.group_key)
    if (g && !g.confidential && !g.export_safe) {
      const nm = g.group_name || m.group_name || m.group_key || ''
      if (nm && !names.includes(nm)) names.push(nm)
    }
  }
  return names
}

function computeChildNetdiskCount(link: VaultLinkDTO): number {
  const seen = new Set<string>()
  for (const ch of link.child_links ?? []) {
    if (ch.kind === 'netdisk') seen.add(ch.norm_url || String(ch.id))
  }
  for (const other of MOCK_LINKS) {
    if (other.parent_link_id === link.id && other.kind === 'netdisk' && !isLinkConfidential(other)) {
      seen.add(other.norm_url || String(other.id))
    }
  }
  return seen.size
}

function enrichExportFlag(link: VaultLinkDTO): VaultLinkDTO {
  const safe = isLinkExportable(link)
  const sg = link.source_group || link.mentions?.[0]?.group_name || ''
  return {
    ...clone(link),
    exportable: safe,
    export_safe: safe,
    source_group: sg,
    source_group_name: sg,
    unauthorized_group_names: getUnauthorizedGroupNames(link),
    child_netdisk_count: computeChildNetdiskCount(link),
  }
}

function computeGroupKindCounts(gkey: string): {
  total: number
  netdisk: number
  kind_counts: Record<string, number>
} {
  const kindCounts: Record<string, number> = {
    netdisk: 0,
    github: 0,
    wechat_article: 0,
    x: 0,
    articles: 0,
    sites: 0,
    manual_lead: 0,
  }
  let total = 0
  for (const link of MOCK_LINKS) {
    if (link.kind === 'noise' || isLinkConfidential(link)) continue
    const hasGroup = (link.mentions ?? []).some((m) => m.group_key === gkey && !m.confidential)
    if (!hasGroup) continue
    total += 1
    if (link.kind === 'netdisk') kindCounts.netdisk += 1
    else if (link.kind === 'github') kindCounts.github += 1
    else if (link.kind === 'wechat_article') {
      kindCounts.wechat_article += 1
      kindCounts.articles += 1
    } else if (link.kind === 'x') {
      kindCounts.x += 1
      kindCounts.articles += 1
    } else if (link.kind === 'manual_lead') kindCounts.manual_lead += 1
    else if (SITE_KINDS.has(link.kind)) kindCounts.sites += 1
  }
  return { total, netdisk: kindCounts.netdisk, kind_counts: kindCounts }
}

function buildEnrichedMockGroups(): ExportSafeGroupDTO[] {
  return MOCK_GROUPS.map((g) => {
    const countsInfo = computeGroupKindCounts(g.group_key)
    const totalLinks = Math.max(countsInfo.total, g.total_link_count ?? g.link_count ?? 0)
    const netdiskCount = Math.max(countsInfo.netdisk, g.netdisk_count ?? 0)
    return {
      ...clone(g),
      netdisk_count: netdiskCount,
      link_count: totalLinks,
      total_link_count: totalLinks,
      kind_counts: countsInfo.kind_counts,
    }
  })
}

function computeGroupStats(): LinksGroupStatsDTO {
  const groups = buildEnrichedMockGroups()
  const publicGroups = groups.filter((g) => g.whitelisted && !g.confidential)
  const authorized = publicGroups.filter((g) => Boolean(g.export_safe)).length
  const unauthorizedAll = publicGroups.filter((g) => !g.export_safe && (g.total_link_count ?? 0) > 0).length
  const unauthorizedNetdisk = publicGroups.filter((g) => !g.export_safe && g.netdisk_count > 0).length
  const publicPool = MOCK_LINKS.filter((x) => isPublicVisible(x) && x.kind !== 'noise')
  return {
    authorized_groups_count: authorized,
    unauthorized_groups_count: unauthorizedAll,
    unauthorized_netdisk_groups: unauthorizedNetdisk,
    total_public_groups: publicGroups.length,
    exportable_links: publicPool.filter(isLinkExportable).length,
  }
}

function computeCounts(pool: VaultLinkDTO[]): LinksCountsDTO {
  return {
    all: pool.length,
    netdisk: pool.filter((x) => x.kind === 'netdisk').length,
    github: pool.filter((x) => x.kind === 'github').length,
    x: pool.filter((x) => x.kind === 'x').length,
    wechat_article: pool.filter((x) => x.kind === 'wechat_article').length,
    sites: pool.filter((x) => SITE_KINDS.has(x.kind)).length,
    manual_lead: pool.filter((x) => x.kind === 'manual_lead').length,
    noise: pool.filter((x) => x.kind === 'noise').length,
  }
}

function normalizeTrackList(pool: VaultLinkDTO[]): VaultTrackOption[] {
  const counts = new Map<string, number>()
  for (const item of pool) {
    const ts = Array.isArray(item.biz_tracks) ? item.biz_tracks : []
    for (const t of ts) counts.set(t, (counts.get(t) ?? 0) + 1)
  }
  return TRACKS.map((t) => ({ ...t, count: counts.get(t.key) ?? 0 }))
}

function filterLinks(q: URLSearchParams, pool: VaultLinkDTO[]): VaultLinkDTO[] {
  let xs = [...pool]
  const kind = q.get('kind')?.trim() ?? ''
  const provider = q.get('provider')?.trim() ?? ''
  const track = q.get('track')?.trim() ?? ''
  const licenseGrade = q.get('license_grade')?.trim() ?? ''
  const exportableOnly = q.get('exportable_only') === 'true' || q.get('exportable_only') === '1'
  const handled = q.get('handled')?.trim() ?? 'all'
  const kw = q.get('q')?.trim().toLowerCase() ?? ''
  const sinceDays = Number(q.get('since_days') ?? 0)

  if (kind) {
    if (kind === 'all') xs = xs.filter((x) => x.kind !== 'noise')
    else if (kind === 'sites') xs = xs.filter((x) => SITE_KINDS.has(x.kind))
    else if (kind === 'x_and_wechat') xs = xs.filter((x) => x.kind === 'x' || x.kind === 'wechat_article')
    else if (kind === 'lead_and_noise') xs = xs.filter((x) => x.kind === 'manual_lead' || x.kind === 'noise')
    else if (kind.includes(',')) {
      const ks = new Set(kind.split(',').map((s) => s.trim()))
      xs = xs.filter((x) => ks.has(x.kind))
    } else {
      xs = xs.filter((x) => x.kind === kind)
    }
  } else {
    xs = xs.filter((x) => x.kind !== 'noise')
  }
  if (provider) xs = xs.filter((x) => (x.provider ?? '').toLowerCase() === provider.toLowerCase())
  if (track) xs = xs.filter((x) => Array.isArray(x.biz_tracks) && x.biz_tracks.includes(track))
  if (licenseGrade) {
    const lg = licenseGrade.toLowerCase()
    if (lg === 'unknown' || lg === 'pending_verify') {
      xs = xs.filter((x) => {
        const g = (x.license_grade ?? '').toLowerCase()
        return !g || g === 'unknown' || g === 'pending_verify'
      })
    } else {
      xs = xs.filter((x) => (x.license_grade ?? 'unknown').toLowerCase() === lg)
    }
  }
  if (exportableOnly) xs = xs.filter((x) => isLinkExportable(x))
  if (handled && handled !== 'all') {
    const h = handled.toLowerCase()
    if (h === 'handled' || h === 'archived') {
      xs = xs.filter((x) => x.handled_state === 'exported' || x.handled_state === 'ignored')
    } else if (h === 'unhandled' || h === 'active') {
      xs = xs.filter((x) => x.handled_state === 'new')
    } else {
      xs = xs.filter((x) => x.handled_state === h)
    }
  }
  if (Number.isFinite(sinceDays) && sinceDays > 0) {
    const cutoff = Date.now() - sinceDays * 24 * HOUR
    xs = xs.filter((x) => Date.parse(x.last_seen_at ?? '') >= cutoff)
  }
  if (kw) {
    xs = xs.filter((x) => {
      const blob = [x.title, x.norm_url, x.host, x.passcode, x.summary_cn, x.source_group, x.provider, x.license_spdx]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return blob.includes(kw)
    })
  }

  const sort = q.get('sort') ?? 'recent'
  xs.sort((a, b) => {
    if (sort === 'mentions') return (b.mention_count ?? 0) - (a.mention_count ?? 0)
    if (sort === 'stars') return (b.stars ?? 0) - (a.stars ?? 0)
    return Date.parse(b.last_seen_at ?? '') - Date.parse(a.last_seen_at ?? '')
  })
  return xs
}

function detectProviderFromUrl(url: string): string | null {
  const u = url.toLowerCase()
  if (u.includes('pan.quark.cn')) return 'quark'
  if (u.includes('pan.baidu.com') || u.includes('yun.baidu.com')) return 'baidu'
  if (u.includes('drive.uc.cn') || u.includes('fast.uc.cn')) return 'uc'
  if (u.includes('alipan.com') || u.includes('aliyundrive.com')) return 'aliyun'
  if (u.includes('123pan.') || u.includes('123684.com') || u.includes('123865.com') || u.includes('123912.com') || u.includes('123592.com')) return '123pan'
  if (u.includes('lanzou') || u.includes('ilanzou.com')) return 'lanzou'
  if (u.includes('pan.xunlei.com')) return 'xunlei'
  if (u.includes('cloud.189.cn')) return 'tianyi'
  if (u.includes('115.com') || u.includes('115cdn.com')) return '115'
  if (u.includes('139.com')) return 'caiyun'
  if (u.includes('drive.google.com')) return 'google_drive'
  if (u.includes('pikpak')) return 'pikpak'
  if (u.includes('feijipan.com') || u.includes('wenshushu.cn') || u.includes('weiyun.com')) return 'other_netdisk'
  return null
}

function classifyUrlSimple(url: string): { kind: string; provider: string | null } {
  const provider = detectProviderFromUrl(url)
  if (provider) return { kind: 'netdisk', provider }
  const u = url.toLowerCase()
  if (u.includes('github.com/')) return { kind: 'github', provider: null }
  if (u.includes('mp.weixin.qq.com/s')) return { kind: 'wechat_article', provider: null }
  if (u.includes('x.com/') || u.includes('twitter.com/')) return { kind: 'x', provider: null }
  if (u.includes('t.me/')) return { kind: 'tg_channel', provider: null }
  if (u.includes('feishu.cn/') || u.includes('yuque.com/') || u.includes('docs.qq.com/')) return { kind: 'doc', provider: null }
  return { kind: 'tool_site', provider: null }
}

function formatExportPayload(format: LinksExportFormat, items: VaultLinkDTO[], writeLocal: boolean): Record<string, unknown> {
  const exportedAt = new Date().toISOString()
  if (format === 'manifest_json') {
    const manifest = {
      schema: 'intel-bureau-netdisk-manifest/v1',
      exportedAt,
      items: items.map((x) => ({
        title: x.title || x.norm_url,
        shareUrl: x.norm_url,
        passcode: x.passcode ?? '',
        provider: x.provider ?? x.kind,
        category: (Array.isArray(x.biz_tracks) && x.biz_tracks[0]) || 'general',
        aliases: [],
        tags: Array.isArray(x.biz_tracks) ? x.biz_tracks : [],
        summary: x.summary_cn ?? '',
        sourceGroup: x.source_group || x.mentions?.[0]?.group_name || '',
        mentionCount: x.mention_count ?? 1,
        licenseGrade: x.license_grade ?? 'unknown',
        discoveredAt: x.first_seen_at ?? exportedAt,
      })),
    }
    return {
      ok: true,
      format,
      count: items.length,
      filename: `intel-bureau-manifest-${exportedAt.slice(0, 10)}.json`,
      content: JSON.stringify(manifest, null, 2),
      manifest,
      ...(writeLocal ? { local_manifest_path: 'data/exports/netdisk_manifest.json' } : {}),
    }
  }
  if (format === 'csv') {
    const esc = (v: unknown) => {
      const clean = String(v ?? '').replace(/链接[:：]/g, '').replace(/"/g, '""')
      return `"${clean}"`
    }
    const header = '标题,链接,提取码,网盘/类型,分类标签,中文简介,来源群,开源许可,发现时间'
    const rows = items.map((x) => [
      esc(x.title || x.norm_url),
      esc(x.norm_url),
      esc(x.passcode ?? ''),
      esc(x.provider ?? x.kind),
      esc(Array.isArray(x.biz_tracks) ? x.biz_tracks.join('|') : ''),
      esc(x.summary_cn ?? ''),
      esc(x.source_group || x.mentions?.[0]?.group_name || ''),
      esc(x.license_grade ?? 'unknown'),
      esc(x.first_seen_at ?? exportedAt),
    ].join(','))
    return {
      ok: true,
      format,
      count: items.length,
      filename: `intel-bureau-links-${exportedAt.slice(0, 10)}.csv`,
      content: '\ufeff' + [header, ...rows].join('\n'),
    }
  }
  if (format === 'list_md') {
    const groups: { key: string; title: string; items: VaultLinkDTO[] }[] = [
      { key: 'netdisk', title: '网盘资源', items: [] },
      { key: 'github', title: 'GitHub 开源项目', items: [] },
      { key: 'articles', title: '公众号与 X 文章', items: [] },
      { key: 'sites', title: '精品网站与文档', items: [] },
    ]
    for (const x of items) {
      if (x.kind === 'netdisk') groups[0]!.items.push(x)
      else if (x.kind === 'github') groups[1]!.items.push(x)
      else if (x.kind === 'wechat_article' || x.kind === 'x') groups[2]!.items.push(x)
      else groups[3]!.items.push(x)
    }
    const mdLines: string[] = [
      `# 资料与链接汇总清单（${exportedAt.slice(0, 10)}）`,
      '',
      `> 共导出 **${items.length}** 条已授权公开资料（已自动过滤涉密群及未授权群）。`,
      '',
    ]
    for (const grp of groups) {
      if (!grp.items.length) continue
      mdLines.push(`## ${grp.title}（${grp.items.length} 条）`, '')
      grp.items.forEach((x, idx) => {
        const title = x.title || x.norm_url
        const srcGroup = x.source_group || x.mentions?.[0]?.group_name || '公开群'
        mdLines.push(`### ${idx + 1}. ${title}`)
        mdLines.push(`- 链接：${x.norm_url}`)
        if (x.passcode) mdLines.push(`- 提取码：\`${x.passcode}\``)
        if (x.share_token) mdLines.push(`- 口令：\`${x.share_token}\``)
        if (x.kind === 'github') {
          mdLines.push(`- 开源许可：\`${x.license_spdx || '待核查'}\`（${x.license_grade || 'unknown'}）${x.stars ? ` · Stars ${x.stars}` : ''}`)
        }
        if (x.summary_cn) mdLines.push(`- 中文简介：${x.summary_cn}`)
        mdLines.push(`- 来源群：${srcGroup} · 发现时间：${(x.first_seen_at || exportedAt).slice(0, 10)}`)
        mdLines.push('')
      })
    }
    return {
      ok: true,
      format,
      count: items.length,
      filename: `intel-bureau-list-${exportedAt.slice(0, 10)}.md`,
      content: mdLines.join('\n'),
    }
  }
  if (format === 'txt') {
    const kindNames: Record<string, string> = {
      netdisk: '网盘',
      github: 'GitHub',
      wechat_article: '公众号',
      x: 'X/推特',
      pan_search: '搜盘站',
      tool_site: '工具站',
      tech_site: '技术文档',
      tg_channel: 'TG频道',
      doc: '在线文档',
    }
    const lines = items.map((x) => {
      const tag = kindNames[x.kind] ?? x.kind
      const title = x.title || x.norm_url
      const sum = x.summary_cn ? ` — ${x.summary_cn}` : ''
      const code = x.passcode ? ` 提取码：${x.passcode}` : ''
      const tok = x.share_token ? ` 口令：${x.share_token}` : ''
      const src = x.source_group || x.mentions?.[0]?.group_name || ''
      return `[${tag}] ${title}${sum}\n${x.norm_url}${code}${tok}${src ? `\n来源：${src}` : ''}`
    })
    return {
      ok: true,
      format,
      count: items.length,
      filename: `intel-bureau-links-${exportedAt.slice(0, 10)}.txt`,
      content: lines.join('\n\n'),
    }
  }
  // bundle_md: 仅允许 license_grade === 'green' 且 commercial_fit === 'green'
  const compliant = items.filter((x) => x.license_grade === 'green' && x.commercial_fit === 'green')
  const mdLines = [
    `# 开源合规资源整理单（${exportedAt.slice(0, 10)}）`,
    '',
    '> 声明：本整理单仅汇总可商用绿灯开源项目与授权公开资源，属于开源代整理归档，非原仓官方出品；二次使用请遵守各原仓 SPDX 开源协议。',
    '',
    ...compliant.map((x, idx) => [
      `## ${idx + 1}. ${x.title || x.norm_url}`,
      `- 原仓 / 地址：${x.norm_url}`,
      `- SPDX 协议：\`${x.license_spdx || 'MIT / Apache-2.0'}\`（绿灯可商用）`,
      `- 摘要：${x.summary_cn || '社区精选公开开源资产'}`,
      '',
    ].join('\n')),
  ]
  if (!compliant.length) {
    mdLines.push('（当前选中或已授权条目中暂无同时满足绿灯协议与绿灯商用条件的仓库，请先切换至「GitHub 绿灯榜」筛选绿灯项目。）')
  }
  return {
    ok: true,
    format,
    count: compliant.length,
    filename: `intel-bureau-open-source-bundle-${exportedAt.slice(0, 10)}.md`,
    content: mdLines.join('\n'),
  }
}

const CORE_PAN_PROVIDERS = new Set(['quark', 'baidu', 'uc', 'xunlei', 'aliyun', 'alipan', 'caiyun'])
const EXTENDED_PAN_PROVIDERS = new Set(['123pan', 'lanzou', 'tianyi', '115', 'guangya', 'wukong', 'pikpak', 'google_drive', 'other_netdisk'])

function getPanConnectorConfig(): { enabled: boolean; baseUrl: string } {
  const pw = ((S.settings.connectors as Record<string, unknown> | undefined)?.pan_workbench as Record<string, unknown> | undefined) ?? {}
  return {
    enabled: Boolean(pw.enabled),
    baseUrl: typeof pw.base_url === 'string' && pw.base_url.trim() ? pw.base_url.trim().replace(/\/+$/, '') : 'http://127.0.0.1:43120',
  }
}

function getMockActiveLlmDesc(): string {
  const llm = (S.settings.llm ?? {}) as Record<string, unknown>
  const prov = String(llm.provider ?? 'offline').trim()
  if (prov === 'offline' || prov === 'auto') return '离线规则引擎（未调用大模型）'
  const sub = (llm[prov] ?? {}) as Record<string, unknown>
  const mod = String(sub.model ?? '').trim()
  return mod ? `${prov} · ${mod}` : prov
}

function buildMockLicenseNotice(item: VaultLinkDTO): string {
  const grade = String(item.license_grade ?? 'unknown').toLowerCase()
  const gradeDesc =
    grade === 'green'
      ? '绿灯（可安全参考与合规集成，请保留原作者署名与许可证正文）'
      : grade === 'yellow'
        ? '黄灯（传染性开源协议：二次分发或衍生整合须同步提供完整对应源码与许可证）'
        : grade === 'red'
          ? '红灯（含非商业限制或未明确开源授权，禁止用于商业打包分发）'
          : '灰态待核验（尚未取得明确 SPDX 协议字段，请先核实原仓 LICENSE）'
  const lines = [
    `项目名称：${item.title || item.norm_url}`,
    `原仓地址：${item.norm_url}`,
    `SPDX 协议：${item.license_spdx || '待核验'}`,
    `合规评级：${gradeDesc}`,
    item.stars !== undefined && item.stars !== null ? `GitHub Stars：${item.stars}` : null,
    item.language ? `主要语言：${item.language}` : null,
    `归档来源：社区公开讨论代为整理归档，非原项目官方出品，请保留原仓链接与版权标识。`,
  ].filter(Boolean)
  if (grade === 'yellow') {
    lines.push('特别提示：如基于该项目分发衍生二进制/打包产物，必须随附完整源码包或对应版本源码获取声明。')
  }
  return lines.join('\n')
}

function enrichMockItem(item: VaultLinkDTO, userExplicit: boolean): {
  warnings: string[]
  article_card: ArticleCardDTO | null
  site_profile: SiteProfileDTO | null
  estimated_cost_note: string
} {
  const meta: Record<string, unknown> = (item.meta && typeof item.meta === 'object') ? { ...item.meta } : {}
  let warnings: string[] = Array.isArray(item.readme_warnings)
    ? [...item.readme_warnings]
    : Array.isArray(meta.readme_warnings)
      ? (meta.readme_warnings as string[]).map(String)
      : []
  let articleCard = (item.article_card ?? (meta.article_card as ArticleCardDTO | undefined) ?? null)
  let siteProfile = (item.site_profile ?? (meta.site_profile as SiteProfileDTO | undefined) ?? null)

  if (item.kind === 'github') {
    if (!item.license_spdx || item.license_grade === 'unknown') {
      item.license_spdx = 'MIT'
      item.license_grade = 'green'
      item.commercial_fit = 'green'
      item.stars = item.stars ?? 1280
      item.language = item.language ?? 'Rust'
      item.summary_cn = '已完成 GitHub 协议与 README 扫描：MIT 许可绿灯放行，未见收费外部 API 硬依赖。'
    }
    if (item.id === 207 && !warnings.length) {
      warnings = ['CC-BY-NC 禁止商业用途', 'README 含付费外部 API Key 说明']
    }
    if (!warnings.length && item.license_grade === 'yellow') {
      warnings = ['强传染开源协议：二次分发需附完整源码']
    }
    meta.readme_warnings = warnings
    item.readme_warnings = warnings
    item.warnings = warnings
  } else if (item.kind === 'wechat_article' || item.kind === 'x' || item.kind === 'doc') {
    if (!articleCard) {
      articleCard = {
        card_type: item.kind === 'x' ? 'tool_review' : 'case_study',
        card_label: item.kind === 'x' ? '工具评测' : '案例复盘',
        summary_cn: item.summary_cn || '已自动提炼核心实操步骤与二跳工具清单。',
        key_points: [
          '提炼正文关键实操步骤与环境前置依赖',
          '已完成正文 2-hop 隐藏链接与网盘口令扫描',
        ],
        actionable_tips: ['可结合二跳抽取子链复现文中工作流环境'],
      }
    }
    meta.article_card = articleCard
    item.article_card = articleCard
  } else if (SITE_KINDS.has(item.kind)) {
    if (!siteProfile) {
      siteProfile = {
        site_category: item.kind,
        category_label: item.kind === 'tool_site' ? '在线工具站' : item.kind === 'tech_site' ? '技术文档站' : '综合公开站点',
        core_function: item.summary_cn || '公开资源站点与垂直工具入口，已识别核心功能画像。',
        target_users: '开发者与效率工具研究者',
        pricing_hint: '公开免费访问（免注册或基础功能免费）',
        highlights: ['无需复杂注册即可浏览', '适合纳入垂直资源导航'],
      }
    }
    meta.site_profile = siteProfile
    item.site_profile = siteProfile
  }

  item.meta = meta
  item.enrich_status = 'done'

  const llmDesc = getMockActiveLlmDesc()
  const costNote = userExplicit
    ? `当前按选定模型执行（${llmDesc}）：单条手动触发估算消耗 ~680 tokens`
    : `当前按选定模型执行（${llmDesc}）：受每日条数与 Token 上限保护`

  return {
    warnings,
    article_card: articleCard,
    site_profile: siteProfile,
    estimated_cost_note: costNote,
  }
}

export const ROUTES_LINKS: Route[] = [
  ['GET', /^\/links$/, ({ q }) => {
    const publicPool = MOCK_LINKS.filter(isPublicVisible)
    const filtered = filterLinks(q, publicPool)
    const off = Math.max(0, Number(q.get('offset') ?? 0))
    const lim = Math.min(500, Math.max(1, Number(q.get('limit') ?? 50)))
    return ok({
      ok: true,
      items: filtered.slice(off, off + lim).map(enrichExportFlag),
      total: filtered.length,
      counts: computeCounts(publicPool),
      tracks: normalizeTrackList(publicPool),
      group_stats: computeGroupStats(),
    })
  }],

  ['GET', /^\/links\/stats$/, () => {
    const publicPool = MOCK_LINKS.filter((x) => isPublicVisible(x) && x.kind !== 'noise')
    const allNetdisk = publicPool.filter((x) => x.kind === 'netdisk')
    const gs = computeGroupStats()
    return ok({
      ok: true,
      total_links: publicPool.length,
      exportable_links: gs.exportable_links ?? 0,
      public_netdisk: allNetdisk.length,
      exportable_netdisk: allNetdisk.filter(isLinkExportable).length,
      counts: computeCounts(MOCK_LINKS.filter(isPublicVisible)),
      ...gs,
      link_groups_total: gs.total_public_groups,
    })
  }],

  ['GET', /^\/links\/today-gold$/, () => {
    const publicPool = MOCK_LINKS.filter(isPublicVisible)
    const active = publicPool.filter((x) => x.handled_state === 'new')
    const netdiskTop10 = active
      .filter((x) => x.kind === 'netdisk')
      .sort((a, b) => (b.mention_count ?? 0) - (a.mention_count ?? 0))
      .slice(0, 10)
      .map(enrichExportFlag)
    const githubTop5 = active
      .filter((x) => x.kind === 'github' && x.license_grade === 'green')
      .sort((a, b) => (b.stars ?? 0) - (a.stars ?? 0))
      .slice(0, 5)
      .map(enrichExportFlag)
    const sitesAndArticlesTop5 = active
      .filter((x) => x.kind === 'wechat_article' || x.kind === 'x' || SITE_KINDS.has(x.kind))
      .sort((a, b) => ((b.hop_depth ?? 1) - (a.hop_depth ?? 1)) || ((b.mention_count ?? 0) - (a.mention_count ?? 0)))
      .slice(0, 5)
      .map(enrichExportFlag)
    const gs = computeGroupStats()
    const allNetdisk = publicPool.filter((x) => x.kind === 'netdisk')
    return ok({
      ok: true,
      netdisk_top10: netdiskTop10,
      github_top5: githubTop5,
      sites_and_articles_top5: sitesAndArticlesTop5,
      stats: {
        total_links: publicPool.length,
        public_netdisk: allNetdisk.length,
        exportable_netdisk: allNetdisk.filter(isLinkExportable).length,
        unauthorized_netdisk_groups: gs.unauthorized_netdisk_groups,
        authorized_groups_count: gs.authorized_groups_count,
        unauthorized_groups_count: gs.unauthorized_groups_count,
      },
    })
  }],

  ['GET', /^\/links\/export-(?:safe-)?groups$/, () => {
    const groups = buildEnrichedMockGroups().sort(
      (a, b) => b.netdisk_count - a.netdisk_count || (b.total_link_count ?? 0) - (a.total_link_count ?? 0) || a.group_name.localeCompare(b.group_name),
    )
    return ok({ ok: true, groups, items: groups, summary: computeGroupStats() })
  }],

  ['PUT', /^\/links\/export-safe-groups$/, ({ body }) => {
    const b = (body ?? {}) as Record<string, unknown>
    for (const bad of ['all', 'select_all', 'allow_all', 'enable_all', 'export_all', 'set_all']) {
      if (bad in b) {
        return err(400, 'bulk_export_safe_forbidden', '严禁一键全选放行出口授权，请逐群显式确认')
      }
    }
    const updates = (b as { updates?: { group_key: string; export_safe: boolean }[] }).updates ?? []
    let updated = 0
    for (const u of updates) {
      const g = MOCK_GROUPS.find((x) => x.group_key === u.group_key)
      if (!g) continue
      if (g.confidential && u.export_safe) {
        return err(400, 'CONFIDENTIAL_EXPORT_FORBIDDEN', `群「${g.group_name}」为涉密 NDA 群，禁止开启出口授权`)
      }
      if (Boolean(g.export_safe) !== Boolean(u.export_safe)) {
        g.export_safe = Boolean(u.export_safe)
        updated++
      }
    }
    return ok({ ok: true, updated })
  }],

  ['POST', /^\/links\/backfill$/, async () => {
    await new Promise((r) => setTimeout(r, 500))
    const exists = MOCK_LINKS.some((x) => x.id === 405)
    if (!exists) {
      MOCK_LINKS.unshift({
        id: 405,
        norm_url: 'https://pan.quark.cn/s/mockRescuedBackfill',
        raw_url_first: 'https://pan.quark.cn/s/mockRescuedBackfill',
        host: 'pan.quark.cn',
        kind: 'netdisk',
        provider: 'quark',
        passcode: 'bk99',
        passcode_confidence: 'explicit',
        hop_depth: 1,
        title: '三源回填抢救 · 历史知识库精选提示词归档包',
        summary_cn: '从历史报告与知识库条目中抢救补齐的公开网盘链接，已自动关联脱敏来源。',
        license_grade: 'unknown',
        commercial_fit: 'unknown',
        risk_flag: 'ok',
        biz_tracks: ['ai_coding', 'content_ops'],
        enrich_status: 'done',
        handled_state: 'new',
        mention_count: 3,
        first_seen_at: iso(NOW - 120 * HOUR),
        last_seen_at: iso(NOW - 1 * HOUR),
        source_group: 'Claude Code 实战营',
        mentions: [
          {
            id: 4051,
            link_id: 405,
            group_key: 'qq:738204615',
            group_name: 'Claude Code 实战营',
            platform: 'qq',
            sender_masked: '历史归档',
            sent_at: iso(NOW - 120 * HOUR),
            source_field: 'kb_article',
            extract_code: 'bk99',
            context_snippet: '来自历史知识库《Agent 工程化清单》三源回填，提取码 bk99。',
            confidential: 0,
          },
        ],
      })
    }
    return ok({
      ok: true,
      stats: {
        messages_scanned: 1420,
        reports_scanned: 18,
        kb_scanned: 46,
        links_created: exists ? 0 : 1,
        links_updated: exists ? 1 : 0,
        mentions_created: exists ? 0 : 1,
        links_added: exists ? 0 : 1,
        mentions_added: exists ? 0 : 1,
      },
    })
  }],

  ['POST', /^\/links\/manual-paste$/, ({ body }) => {
    const b = (body ?? {}) as { text?: string; source_title?: string; source_url?: string }
    const text = String(b.text ?? '').trim()
    if (!text) return err(400, 'empty_text', '请先粘贴需要挖链的文本内容')

    const urlMatches = text.match(/https?:\/\/[^\s<>"'）)】\]]+/gi) ?? []
    const tokenMatch = /\/~([A-Za-z0-9]{6,20})~:\/?/.exec(text)
    const codeMatch = /(?:提取码|访问码|密码|口令|pwd|code)\s*[:：=＝]?\s*([A-Za-z0-9]{4,8})/i.exec(text)
    const extracted: VaultLinkDTO[] = []

    const uniqueUrls = [...new Set(urlMatches.map((u) => u.replace(/[，。；;、！!？?,.]+$/, '')))]
    for (const u of uniqueUrls) {
      const { kind, provider } = classifyUrlSimple(u)
      let existing = MOCK_LINKS.find((x) => x.norm_url === u)
      if (!existing) {
        const host = (() => { try { return new URL(u).hostname } catch { return '' } })()
        const isNetdisk = kind === 'netdisk'
        const mention: LinkMentionDTO = {
          id: ++nextLinkId,
          group_key: 'manual_paste',
          group_name: b.source_title?.trim() || '手动粘贴文本',
          platform: 'demo',
          sender_masked: '手动导入',
          sent_at: new Date().toISOString(),
          source_field: 'manual_paste',
          extract_code: isNetdisk ? (codeMatch?.[1] ?? null) : null,
          share_token: isNetdisk ? (tokenMatch?.[0] ?? null) : null,
          context_snippet: text.slice(0, 180),
          confidential: 0,
        }
        existing = {
          id: ++nextLinkId,
          norm_url: u,
          raw_url_first: u,
          host,
          kind,
          provider,
          passcode: isNetdisk ? (codeMatch?.[1] ?? null) : null,
          passcode_confidence: isNetdisk && codeMatch ? 'explicit' : 'none',
          share_token: isNetdisk ? (tokenMatch?.[0] ?? null) : null,
          hop_depth: 1,
          title: b.source_title?.trim() ? `${b.source_title.trim()} · ${host}` : u.replace(/^https?:\/\//, '').slice(0, 64),
          summary_cn: '由「手动贴正文挖链」即时解析入库。',
          license_grade: kind === 'github' ? 'green' : 'unknown',
          license_spdx: kind === 'github' ? 'MIT' : null,
          commercial_fit: kind === 'github' ? 'green' : 'unknown',
          risk_flag: 'ok',
          biz_tracks: ['content_ops'],
          enrich_status: 'done',
          handled_state: 'new',
          mention_count: 1,
          first_seen_at: new Date().toISOString(),
          last_seen_at: new Date().toISOString(),
          source_group: b.source_title?.trim() || '手动粘贴',
          mentions: [mention],
        }
        MOCK_LINKS.unshift(existing)
      }
      extracted.push(enrichExportFlag(existing))
    }

    if (!extracted.length && tokenMatch) {
      const tokenUrl = `https://pan.quark.cn/s/${tokenMatch[1]}`
      const item: VaultLinkDTO = {
        id: ++nextLinkId,
        norm_url: tokenUrl,
        raw_url_first: tokenMatch[0],
        host: 'pan.quark.cn',
        kind: 'netdisk',
        provider: 'quark',
        passcode: codeMatch?.[1] ?? null,
        passcode_confidence: codeMatch ? 'explicit' : 'none',
        share_token: tokenMatch[0],
        hop_depth: 1,
        title: b.source_title?.trim() || '夸克口令资源分享',
        summary_cn: '由夸克分享口令还原入库。',
        license_grade: 'unknown',
        commercial_fit: 'unknown',
        risk_flag: 'ok',
        biz_tracks: [],
        enrich_status: 'done',
        handled_state: 'new',
        mention_count: 1,
        first_seen_at: new Date().toISOString(),
        last_seen_at: new Date().toISOString(),
        source_group: '手动粘贴',
        mentions: [{
          id: ++nextLinkId,
          group_key: 'manual_paste',
          group_name: b.source_title?.trim() || '手动粘贴文本',
          platform: 'demo',
          sender_masked: '手动导入',
          sent_at: new Date().toISOString(),
          source_field: 'manual_paste',
          share_token: tokenMatch[0],
          context_snippet: text.slice(0, 180),
          confidential: 0,
        }],
      }
      MOCK_LINKS.unshift(item)
      extracted.push(enrichExportFlag(item))
    }

    return ok({ ok: true, extracted, count: extracted.length })
  }],

  ['POST', /^\/links\/export$/, ({ body }) => {
    const b = (body ?? {}) as {
      format?: LinksExportFormat
      link_ids?: number[]
      filters?: Record<string, unknown>
      write_local_manifest?: boolean
      mark_exported?: boolean
    }
    const fmt = b.format ?? 'manifest_json'
    // 实时 NDA 双闸过滤：涉密绝对拦死，未授权公开群拦截
    let pool = MOCK_LINKS.filter((x) => isLinkExportable(x))
    if (Array.isArray(b.link_ids) && b.link_ids.length) {
      const idSet = new Set(b.link_ids)
      pool = pool.filter((x) => idSet.has(x.id))
    } else if (b.filters) {
      const qs = new URLSearchParams()
      for (const [k, v] of Object.entries(b.filters)) {
        if (v !== undefined && v !== null && v !== '') qs.set(k, String(v))
      }
      pool = filterLinks(qs, pool)
    }
    if (!pool.length) {
      return err(400, 'nda_export_blocked', '当前选中或筛选的条目暂无已授权公开群可导出资源，请先在「出口群授权（NDA闸）」勾选允许导出的公开群。')
    }
    if (b.mark_exported) {
      for (const item of pool) item.handled_state = 'exported'
    }
    return ok(formatExportPayload(fmt, pool, Boolean(b.write_local_manifest)))
  }],

  ['POST', /^\/links\/enrich-batch$/, async ({ body }) => {
    await new Promise((r) => setTimeout(r, 380))
    const b = (body ?? {}) as { limit?: number; mode?: string }
    const limit = Math.max(1, Math.min(200, Number(b.limit ?? 20)))
    const mode = String(b.mode || 'auto')
    const publicPool = MOCK_LINKS.filter(isPublicVisible)
    const candidates = publicPool.filter((x) => x.kind !== 'noise' && x.kind !== 'manual_lead').slice(0, limit)
    let enriched = 0
    let skipped = 0
    const updatedItems: VaultLinkDTO[] = []
    for (const item of candidates) {
      if (item.enrich_status === 'done' && item.license_grade !== 'unknown' && (item.kind !== 'tool_site' || item.site_profile)) {
        skipped++
        continue
      }
      enrichMockItem(item, false)
      enriched++
      updatedItems.push(enrichExportFlag(item))
    }
    return ok({
      ok: true,
      mode,
      processed: candidates.length,
      enriched,
      metadata_enriched: enriched,
      llm_enriched: mode === 'metadata_only' ? 0 : enriched,
      ai_enriched: mode === 'metadata_only' ? 0 : enriched,
      skipped,
      failed: 0,
      blocked_paid: 0,
      tokens_used: mode === 'metadata_only' ? 0 : enriched * 420,
      ai_skipped_reason: null,
      detail: `已完成标题/简介补全（模型：${getMockActiveLlmDesc()} · 共处理 ${candidates.length} 条，增强 ${enriched} 条）`,
      items: updatedItems,
    })
  }],

  ['GET', /^\/links\/connectors\/pan-workbench\/status$/, () => {
    const cfg = getPanConnectorConfig()
    return ok({
      ok: true,
      enabled: cfg.enabled,
      online: cfg.enabled,
      base_url: cfg.baseUrl,
      version: cfg.enabled ? '1.1.1-mock' : null,
      detail: cfg.enabled ? '《禾杨云盘工坊》连接正常（Mock 在线）' : '连接器当前未开启',
    })
  }],

  ['POST', /^\/links\/connectors\/pan-workbench\/test$/, async ({ body }) => {
    await new Promise((r) => setTimeout(r, 240))
    const b = (body ?? {}) as { enabled?: boolean; base_url?: string; pan_access_token?: string | null; save?: boolean }
    const shouldSave = b.save !== false
    const cur = getPanConnectorConfig()
    const nextEnabled = typeof b.enabled === 'boolean' ? b.enabled : cur.enabled
    const nextUrl = typeof b.base_url === 'string' && b.base_url.trim()
      ? b.base_url.trim().replace(/\/+$/, '')
      : cur.baseUrl
    if (!/^https?:\/\/\S+/i.test(nextUrl)) {
      return err(400, 'invalid_connector_url', '连接器地址必须是合法的 http:// 或 https:// 地址')
    }
    if (shouldSave) {
      const patch: Record<string, unknown> = {
        enabled: nextEnabled,
        base_url: nextUrl,
      }
      if ('pan_access_token' in b) {
        patch.pan_access_token = b.pan_access_token === null ? '' : String(b.pan_access_token || '')
      }
      deepMerge(S.settings as unknown as Record<string, unknown>, { connectors: { pan_workbench: patch } })
    }
    return ok({
      ok: true,
      saved: shouldSave,
      enabled: nextEnabled,
      online: nextEnabled,
      base_url: nextUrl,
      version: nextEnabled ? '1.1.1-mock' : null,
      detail: nextEnabled ? `已连通 ${nextUrl}（《禾杨云盘工坊》Mock 在线）` : '连接器未开启',
    })
  }],

  ['POST', /^\/links\/connectors\/pan-workbench\/check-and-relay$/, async ({ body }) => {
    const cfg = getPanConnectorConfig()
    if (!cfg.enabled) {
      return err(400, 'connector_disabled', '外部网盘连接器未启用，请先开启后再推送')
    }
    await new Promise((r) => setTimeout(r, 320))
    const b = (body ?? {}) as {
      link_ids?: number[]
      filters?: Record<string, unknown>
      target_providers?: string[]
      dry_check_only?: boolean
    }
    let ids = Array.isArray(b.link_ids) ? b.link_ids : []
    if (!ids.length && b.filters) {
      const qs = new URLSearchParams()
      for (const [k, v] of Object.entries(b.filters)) {
        if (v !== undefined && v !== null && v !== '') qs.set(k, String(v))
      }
      qs.set('kind', 'netdisk')
      qs.set('exportable_only', 'true')
      ids = filterLinks(qs, MOCK_LINKS.filter(isPublicVisible)).slice(0, 200).map((x) => x.id)
    }
    const dryOnly = Boolean(b.dry_check_only)
    const taskId = `relay-mock-${Date.now().toString(36)}`
    const coreRelayed: PanCoreRelayedItem[] = []
    const extendedChecked: PanExtendedCheckedItem[] = []
    const skippedBlocked: PanSkippedBlockedItem[] = []

    for (const id of ids) {
      const item = MOCK_LINKS.find((x) => x.id === id)
      if (!item || isLinkConfidential(item)) {
        skippedBlocked.push({ link_id: id, reason: 'nda_blocked', detail: '受涉密隔离保护或链接不存在' })
        continue
      }
      if (!isLinkExportable(item)) {
        skippedBlocked.push({ link_id: id, reason: 'nda_export_blocked', detail: '所属公开群尚未允许导出' })
        continue
      }
      if (item.kind !== 'netdisk') {
        skippedBlocked.push({ link_id: id, reason: 'not_netdisk', detail: '非网盘资源，已跳过' })
        continue
      }
      const prov = (item.provider ?? '').toLowerCase()
      if (CORE_PAN_PROVIDERS.has(prov)) {
        coreRelayed.push({
          link_id: item.id,
          title: item.title || item.norm_url,
          url: item.norm_url,
          provider: prov,
          check_status: 'alive',
          relay_status: dryOnly ? 'dry_checked' : 'queued',
          task_id: dryOnly ? null : taskId,
          ad_shell_suspected: false,
        })
      } else if (EXTENDED_PAN_PROVIDERS.has(prov)) {
        extendedChecked.push({
          link_id: item.id,
          title: item.title || item.norm_url,
          url: item.norm_url,
          provider: prov,
          check_status: 'alive',
          bundle_role: 'manual_bundle_candidate',
          source_deleted: false,
        })
      } else {
        skippedBlocked.push({ link_id: id, reason: 'unsupported_provider', detail: `未归入核心/扩展盘分流表（${prov || '未知'}）` })
      }
    }

    return ok({
      ok: true,
      dry_check_only: dryOnly,
      matched_count: ids.length,
      task_id: coreRelayed.length && !dryOnly ? taskId : null,
      core_relayed: coreRelayed,
      extended_checked: extendedChecked,
      skipped_blocked: skippedBlocked,
    })
  }],

  ['POST', /^\/links\/connectors\/pan-workbench\/import-sources$/, async ({ body }) => {
    const cfg = getPanConnectorConfig()
    if (!cfg.enabled) {
      return err(400, 'connector_disabled', '可选外部网盘连接器未启用，请先在「系统设置」开启后再操作')
    }
    await new Promise((r) => setTimeout(r, 320))
    const b = (body ?? {}) as { link_ids?: number[]; confirm_register?: boolean }
    const ids = Array.isArray(b.link_ids) ? b.link_ids : []
    const confirmRegister = Boolean(b.confirm_register)
    const panSearch: PanImportSearchSourceItem[] = []
    const tgChannels: PanImportTgChannelItem[] = []
    const skippedBlocked: PanSkippedBlockedItem[] = []

    for (const id of ids) {
      const item = MOCK_LINKS.find((x) => x.id === id)
      if (!item || isLinkConfidential(item)) {
        skippedBlocked.push({ link_id: id, reason: 'nda_blocked', detail: '受涉密 NDA 隔离保护或链接不存在' })
        continue
      }
      if (item.kind === 'pan_search') {
        panSearch.push({
          link_id: item.id,
          title: item.title || item.host || item.norm_url,
          url: item.norm_url,
          detected_ok: true,
          source_name: item.title || item.host || '外部搜盘站点',
          search_url_template: `${item.norm_url.replace(/\/+$/, '')}/search?q={keyword}`,
          preview_count: 12,
          registered: confirmRegister,
          source_id: confirmRegister ? `src-pan-${item.id}` : null,
          message: confirmRegister ? '已写入外部搜盘源列表' : '探测通过：已识别搜索表单与公开网盘结果条目',
        })
      } else if (item.kind === 'tg_channel') {
        const handle = item.norm_url.split('t.me/')[1]?.split('/')[0] || 'channel'
        tgChannels.push({
          link_id: item.id,
          title: item.title || `@${handle}`,
          url: item.norm_url,
          channel: `@${handle}`,
          imported: confirmRegister,
          mode: 'merge',
          message: confirmRegister ? '已合入 Telegram 频道订阅列表' : '已解析频道标识，待确认导入',
        })
      } else {
        skippedBlocked.push({ link_id: id, reason: 'unsupported_kind', detail: '仅支持 pan_search 与 tg_channel 类型扩充源' })
      }
    }

    return ok({
      ok: true,
      confirm_register: confirmRegister,
      pan_search: panSearch,
      tg_channels: tgChannels,
      tg_import_summary: {
        channels: tgChannels.map((c) => c.channel || c.url),
        mode: 'merge',
        executed: confirmRegister && tgChannels.length > 0,
        imported_count: confirmRegister ? tgChannels.length : 0,
        skipped_count: 0,
      },
      skipped_blocked: skippedBlocked,
    })
  }],

  ['GET', /^\/v2\/demand-radar$/, ({ q }) => {
    const conf = (q.get('confidential') ?? '').trim().toLowerCase()
    if (conf && !['0', 'false', 'no'].includes(conf)) {
      return err(403, 'confidential_forbidden', '公开求资源榜单接口严禁访问涉密 NDA 数据')
    }
    const hours = Math.max(1, Math.min(Number(q.get('hours') ?? 24) || 24, 744))
    const limit = Math.max(1, Math.min(Number(q.get('limit') ?? 10) || 10, 50))
    const platform = (q.get('platform') ?? 'qq').trim().toLowerCase() || 'qq'
    const checkStockRaw = (q.get('check_stock') ?? 'true').trim().toLowerCase()
    const checkStock = !['0', 'false', 'no'].includes(checkStockRaw)

    const nowSec = Math.floor(Date.now() / 1000)
    interface MockDemandSeed {
      topic: string
      topic_key: string
      platform: 'qq' | 'wechat' | 'feishu'
      ageHours: number
      direct_mentions: number
      reply_boosts: number
      unique_requesters: number
      stock_status: 'missing' | 'in_stock'
      matched_library_titles: string[]
      groups: { name: string; count: number }[]
      samples: { group: string; sent_at: string; text: string; kind: string }[]
    }

    const seeds: MockDemandSeed[] = [
      {
        topic: 'Claude Code 多智能体 Hooks 实战模板',
        topic_key: 'claudecode多智能体hooks实战模板',
        platform: 'qq',
        ageHours: 3,
        direct_mentions: 3,
        reply_boosts: 6,
        unique_requesters: 8,
        stock_status: 'in_stock',
        matched_library_titles: ['Claude Code 多智能体工作流配置与 Hooks 范例合集（12GB）'],
        groups: [{ name: 'Claude Code 实战营', count: 9 }],
        samples: [{ group: 'Claude Code 实战营', sent_at: iso(NOW - 3 * HOUR), text: '大佬们求《Claude Code 多智能体 Hooks 实战模板》网盘链接', kind: 'request' }],
      },
      {
        topic: 'ComfyUI 线稿上色两步法整合包',
        topic_key: 'comfyui线稿上色两步法整合包',
        platform: 'qq',
        ageHours: 5,
        direct_mentions: 3,
        reply_boosts: 5,
        unique_requesters: 7,
        stock_status: 'missing',
        matched_library_titles: [],
        groups: [{ name: 'ComfyUI 工作流研究', count: 8 }],
        samples: [{ group: 'ComfyUI 工作流研究', sent_at: iso(NOW - 5 * HOUR), text: '有没有《ComfyUI 线稿上色两步法整合包》的夸克或百度链接呀', kind: 'request' }],
      },
      {
        topic: 'Whisper 双语字幕批量压制脚本',
        topic_key: 'whisper双语字幕批量压制脚本',
        platform: 'qq',
        ageHours: 9,
        direct_mentions: 2,
        reply_boosts: 4,
        unique_requesters: 5,
        stock_status: 'missing',
        matched_library_titles: [],
        groups: [{ name: '短剧出海交流', count: 6 }],
        samples: [{ group: '短剧出海交流', sent_at: iso(NOW - 9 * HOUR), text: '跪求《Whisper 双语字幕批量压制脚本》绿色工具包', kind: 'request' }],
      },
      {
        topic: 'CosyVoice 本地音色参考音频包',
        topic_key: 'cosyvoice本地音色参考音频包',
        platform: 'qq',
        ageHours: 14,
        direct_mentions: 2,
        reply_boosts: 2,
        unique_requesters: 4,
        stock_status: 'in_stock',
        matched_library_titles: ['本地语音合成音色参考包与模型权重备份（16GB）'],
        groups: [{ name: 'ComfyUI 工作流研究', count: 4 }],
        samples: [{ group: 'ComfyUI 工作流研究', sent_at: iso(NOW - 14 * HOUR), text: '谁有《CosyVoice 本地音色参考音频包》分享一下', kind: 'request' }],
      },
      {
        topic: 'FastAPI 异步任务调度工程脚手架',
        topic_key: 'fastapi异步任务调度工程脚手架',
        platform: 'qq',
        ageHours: 42,
        direct_mentions: 2,
        reply_boosts: 3,
        unique_requesters: 5,
        stock_status: 'missing',
        matched_library_titles: [],
        groups: [{ name: 'Claude Code 实战营', count: 5 }],
        samples: [{ group: 'Claude Code 实战营', sent_at: iso(NOW - 42 * HOUR), text: '求《FastAPI 异步任务调度工程脚手架》开源模板', kind: 'request' }],
      },
      {
        topic: 'n8n 自动化选题与字幕校对流水线',
        topic_key: 'n8n自动化选题与字幕校对流水线',
        platform: 'feishu',
        ageHours: 6,
        direct_mentions: 2,
        reply_boosts: 4,
        unique_requesters: 6,
        stock_status: 'in_stock',
        matched_library_titles: ['n8n 自动化选题与字幕校对流水线 JSON 工程'],
        groups: [{ name: '飞书 · 增长小组', count: 6 }],
        samples: [{ group: '飞书 · 增长小组', sent_at: iso(NOW - 6 * HOUR), text: '求《n8n 自动化选题与字幕校对流水线》JSON 模板', kind: 'request' }],
      },
      {
        topic: '水彩分镜光影参考图集',
        topic_key: '水彩分镜光影参考图集',
        platform: 'wechat',
        ageHours: 11,
        direct_mentions: 2,
        reply_boosts: 3,
        unique_requesters: 5,
        stock_status: 'missing',
        matched_library_titles: [],
        groups: [{ name: '水彩手绘研习社', count: 5 }],
        samples: [{ group: '水彩手绘研习社', sent_at: iso(NOW - 11 * HOUR), text: '有没有《水彩分镜光影参考图集》高清打包资源', kind: 'request' }],
      },
      {
        topic: 'Markdown 技术专栏排版样式包',
        topic_key: 'markdown技术专栏排版样式包',
        platform: 'wechat',
        ageHours: 96,
        direct_mentions: 1,
        reply_boosts: 3,
        unique_requesters: 4,
        stock_status: 'in_stock',
        matched_library_titles: ['轻量 Markdown 排版样式包与 SVG 图标库'],
        groups: [{ name: '小红书起号营', count: 4 }],
        samples: [{ group: '小红书起号营', sent_at: iso(NOW - 96 * HOUR), text: '蹲一个《Markdown 技术专栏排版样式包》', kind: 'request' }],
      },
    ]

    const filtered = seeds
      .filter((s) => s.ageHours <= hours && (platform === 'all' || s.platform === platform))
      .map((s) => {
        const heatScore = s.unique_requesters * 2 + s.direct_mentions + s.reply_boosts
        return {
          topic: s.topic,
          topic_key: s.topic_key,
          heat_score: heatScore,
          direct_mentions: s.direct_mentions,
          reply_boosts: s.reply_boosts,
          unique_requesters: s.unique_requesters,
          stock_status: checkStock ? s.stock_status : ('unknown' as const),
          matched_library_titles: checkStock ? s.matched_library_titles : [],
          groups: s.groups,
          samples: s.samples,
          last_seen_ts: nowSec - s.ageHours * 3600,
        }
      })
      .sort((a, b) => (
        b.heat_score - a.heat_score
        || b.unique_requesters - a.unique_requesters
        || (b.stock_status === 'missing' ? 1 : 0) - (a.stock_status === 'missing' ? 1 : 0)
        || b.last_seen_ts - a.last_seen_ts
      ))

    const topItems = filtered.slice(0, limit)
    const totalReq = filtered.reduce((acc, it) => acc + it.direct_mentions, 0)
    const totalBoost = filtered.reduce((acc, it) => acc + it.reply_boosts, 0)
    const missingInTop = topItems.filter((it) => it.stock_status === 'missing').length

    return ok({
      ok: true,
      hours,
      platform,
      generated_at: iso(Date.now()),
      truncated: false,
      total_messages_scanned: Math.max(120, Math.round((hours / 24) * (platform === 'all' ? 980 : 420))),
      total_request_messages: totalReq,
      total_reply_boosts: totalBoost,
      total_topics_found: filtered.length,
      pan_stock_checked: checkStock,
      missing_in_top: missingInTop,
      items: clone(topItems),
    })
  }],

  ['GET', /^\/links\/(\d+)$/, ({ m }) => {
    const id = Number(m[1])
    const item = MOCK_LINKS.find((x) => x.id === id)
    if (!item || isLinkConfidential(item)) return err(404, 'not_found', '链接记录不存在或受 NDA 隔离保护')
    return ok({ ok: true, item: enrichExportFlag(item) })
  }],

  ['POST', /^\/links\/(\d+)\/enrich$/, async ({ m, body }) => {
    const id = Number(m[1])
    const item = MOCK_LINKS.find((x) => x.id === id)
    if (!item || isLinkConfidential(item)) return err(404, 'link_not_found', '链接记录不存在或受 NDA 隔离保护')
    await new Promise((r) => setTimeout(r, 260))
    const userExplicit = Boolean((body ?? {}) && ((body as { user_explicit?: boolean }).user_explicit ?? true))
    const info = enrichMockItem(item, userExplicit)
    return ok({
      ok: true,
      item: enrichExportFlag(item),
      warnings: info.warnings,
      estimated_cost_note: info.estimated_cost_note,
      article_card: info.article_card,
      site_profile: info.site_profile,
      child_count: Array.isArray(item.child_links) ? item.child_links.length : (item.child_count ?? 0),
      enrich_status: item.enrich_status ?? 'done',
    })
  }],

  ['GET', /^\/links\/(\d+)\/license-notice$/, ({ m }) => {
    const id = Number(m[1])
    const item = MOCK_LINKS.find((x) => x.id === id)
    if (!item || isLinkConfidential(item)) return err(404, 'link_not_found', '链接记录不存在或受 NDA 隔离保护')
    const safeName = (item.title || `repo-${item.id}`).replace(/[^\w.-]+/g, '_')
    return ok({
      ok: true,
      filename: `${safeName}-来源声明.txt`,
      content: buildMockLicenseNotice(item),
      license_spdx: item.license_spdx ?? null,
      license_grade: item.license_grade ?? 'unknown',
    })
  }],

  ['POST', /^\/links\/(\d+)\/state$/, ({ m, body }) => {
    const id = Number(m[1])
    const item = MOCK_LINKS.find((x) => x.id === id)
    if (!item || isLinkConfidential(item)) return err(404, 'link_not_found', '链接记录不存在或受 NDA 隔离保护')
    const st = String(((body ?? {}) as { handled_state?: string }).handled_state ?? '') as HandledState
    if (!['new', 'exported', 'ignored'].includes(st)) return err(400, 'invalid_state', 'handled_state 必须为 new / exported / ignored')
    item.handled_state = st
    return ok({ ok: true, link_id: id, handled_state: st })
  }],

  ['POST', /^\/sources\/backfill-window$/, ({ body }) => {
    const b = (body ?? {}) as { source_type?: string; start_date?: string; end_date?: string; group_keys?: string[] }
    const start = b.start_date || new Date(Date.now() - 6 * 86400_000).toISOString().slice(0, 10)
    const end = b.end_date || new Date().toISOString().slice(0, 10)
    if (start > end) return err(400, 'invalid_window', '开始日期不能晚于结束日期')
    const jobId = `bw-${Date.now().toString(36)}`
    const daysTotal = Math.max(1, Math.min(31, Math.round((Date.parse(end) - Date.parse(start)) / 86400_000) + 1))
    const job: WindowBackfillJobDTO = {
      ok: true,
      job_id: jobId,
      source_type: b.source_type || 'wechat.wda',
      start_date: start,
      end_date: end,
      status: 'running',
      progress: 12,
      current_date: end,
      current_group: '示范公开群',
      days_done: 0,
      days_total: daysTotal,
      groups_done: 1,
      groups_total: b.group_keys?.length || 4,
      messages_fetched: 180,
      messages_inserted: 42,
      links_extracted: 6,
    }
    BACKFILL_JOBS.set(jobId, { job, polls: 0 })
    return ok(clone(job), 202)
  }],

  ['GET', /^\/sources\/backfill-window\/([\w-]+)$/, ({ m }) => {
    const rec = BACKFILL_JOBS.get(m[1]!)
    if (!rec) return err(404, 'not_found', '历史补采任务不存在')
    rec.polls += 1
    const j = rec.job
    if (rec.polls >= 3) {
      j.status = 'done'
      j.progress = 100
      j.days_done = j.days_total
      j.groups_done = j.groups_total
      j.current_date = j.start_date
      j.current_group = null
      j.messages_fetched = (j.days_total ?? 1) * 460
      j.messages_inserted = (j.days_total ?? 1) * 115
      j.links_extracted = (j.days_total ?? 1) * 9
      j.detail = '单日切片拉取并抽取入库完成，增量游标未改动'
    } else {
      const frac = Math.min(0.9, 0.25 + rec.polls * 0.3)
      j.progress = Math.round(frac * 100)
      j.days_done = Math.max(1, Math.floor((j.days_total ?? 1) * frac))
      j.groups_done = Math.max(1, Math.floor((j.groups_total ?? 4) * frac))
      j.messages_fetched = Math.round(frac * (j.days_total ?? 1) * 420)
      j.messages_inserted = Math.round(frac * (j.days_total ?? 1) * 105)
      j.links_extracted = Math.round(frac * (j.days_total ?? 1) * 8)
    }
    return ok(clone(j))
  }],
]
