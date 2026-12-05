/** 内置新手教程结构化内容（与根目录 新手使用说明.html / 新手使用说明.md 双端对齐） */
import type { IconName } from '@/components/icons'

export interface GuideLink {
  label: string
  to: string
  icon?: IconName
  primary?: boolean
}

export interface GuideTable {
  headers: string[]
  rows: string[][]
}

export interface GuideCallout {
  kind: 'info' | 'warn' | 'ok'
  title: string
  text: string
}

export interface GuideFaq {
  q: string
  a: string
  to?: string
  toLabel?: string
}

export interface GuideTopic {
  id: string
  title: string
  badge?: string
  summary: string
  steps?: string[]
  bullets?: string[]
  table?: GuideTable
  callout?: GuideCallout
  faqs?: GuideFaq[]
  links?: GuideLink[]
}

export interface GuideSection {
  id: string
  num: string
  code: string
  title: string
  subtitle: string
  icon: IconName
  accent: string
  links: GuideLink[]
  topics: GuideTopic[]
}

export interface QuickStep {
  step: string
  title: string
  desc: string
  to: string
  action: string
  icon: IconName
}

export const QUICK_START_STEPS: QuickStep[] = [
  {
    step: 'STEP 01',
    title: '清理演示数据 / 跑通体验',
    desc: '首次启动自带 9 个虚构演示群，可先在大屏体验「立即出报」；接真实群前去「系统」页点「清除演示数据」。',
    to: '/system',
    action: '前往系统页',
    icon: 'system',
  },
  {
    step: 'STEP 02',
    title: '接入情报源并勾选白名单',
    desc: '支持微信、钉钉 DWS、飞书、QQ、企微归档或直接拖入聊天记录文件，仅白名单群会被采集，签约群可标「涉密 NDA」。',
    to: '/sources',
    action: '配置情报源',
    icon: 'sources',
  },
  {
    step: 'STEP 03',
    title: '配置智能体并开启云端同意',
    desc: '选 OpenAI 兼容接口（可一键拉取模型列表）或自动探测本机 Codex / AGY / Claude CLI，并按需打开「云端同意」。',
    to: '/agents',
    action: '配置智能体',
    icon: 'agents',
  },
  {
    step: 'STEP 04',
    title: '设定定时出报与推送通道',
    desc: '在「调度中心」调好出报时间窗，在「推送通道」配好飞书/企微/邮箱，或直接在「作战大屏」一键立即出报。',
    to: '/',
    action: '返回作战大屏',
    icon: 'screen',
  },
]

export const GUIDE_SECTIONS: GuideSection[] = [
  {
    id: 'quickstart',
    num: '01',
    code: 'QUICK START · 5 MIN',
    title: '5 分钟极速上手总览',
    subtitle: '从零启动到产出第一份「每日风向标」完整闭环',
    icon: 'bolt',
    accent: 'var(--cyan)',
    links: [
      { label: '打开作战大屏', to: '/', icon: 'screen', primary: true },
      { label: '查看情报档案', to: '/reports', icon: 'reports' },
      { label: '打开知识库', to: '/kb', icon: 'book' },
    ],
    topics: [
      {
        id: 'qs-flow',
        title: '从零跑到第一份日报的 5 步最短路径',
        badge: '推荐路线',
        summary: '整个工作台只在你的本机（127.0.0.1:8765）运行，不会未经允许上传聊天记录。按以下 5 步可在 5 分钟内看到完整出报效果。',
        steps: [
          '首次熟悉界面：保持演示模式，打开「作战大屏」点击右上角「立即出报」，观看 8 位智能体编队（SCOUT → SWEEPER → ANALYST → DECODER → STRATEGIST → AUDITOR → WRITER → COURIER）依次完成 12 个流水线阶段。',
          '查看产出成果：进入「情报档案」切换 12 个板块（今日总览、专题文章、资源库、提示词原文、方法与 SOP、工具与模型、收益与数据、风险与踩坑、金句、图片与文档、分群摘要、快讯），再到「知识库」查看跨天合并的长期沉淀。',
          '切入真实业务前：前往「系统」页 → 演示数据卡片 → 点击「清除演示数据」（仅删虚构演示内容，不影响真实配置）。',
          '接通一个数据源与模型：在「情报源」页导入一份聊天记录或启用微信 / 钉钉 / 飞书并勾选白名单群；在「智能体」页配置模型并测试调用通过。',
          '正式出报：在「调度中心」点「立即运行」或到大屏点「立即出报」，首份真实「每日风向标」会自动归档至本地并推送到已启用通道。',
        ],
        callout: {
          kind: 'ok',
          title: '不懂代码也能无痛运行',
          text: '双击根目录「启动情报局.bat」（macOS 用 .command）即可无黑框后台启动；关掉所有大屏页面约 20 秒后服务自动退出。如需每天无人值守准点出报，见第 03 节「开机自启」。',
        },
        links: [
          { label: '去系统页清演示数据', to: '/system', icon: 'system' },
          { label: '去情报源接第一个群', to: '/sources', icon: 'sources', primary: true },
        ],
      },
      {
        id: 'qs-nav',
        title: '工作台 9 大页面速览',
        summary: '左侧竖向导航栏与大屏顶栏提供全站快捷入口，各司其职。',
        table: {
          headers: ['页面', '定位与核心操作'],
          rows: [
            ['作战大屏 (/)', '全局态势感知：平台健康灯、群热度排行、情报星图、上升信号、智能体编队与「立即出报」'],
            ['情报档案 (/reports)', '按日期阅读每一份「每日风向标」12 大板块，支持导出 Markdown / HTML / JSON 与手动补发通道'],
            ['知识库 (/kb)', '同一话题跨天自动迭代合并、全文检索、按分类与标签筛选、追踪历史版本'],
            ['情报源 (/sources)', '接入微信 / QQ / 飞书 / 钉钉 / 企业微信，拖拽导入聊天文件，管理白名单、权重与涉密 NDA 标记'],
            ['调度中心 (/schedules)', '可视化 Cron 定时任务、自上次运行/固定小时时间窗、手工触发、仅预览模式与运行历史抽屉'],
            ['推送通道 (/channels)', '配置飞书、企业微信、Server酱、PushPlus、WxPusher、QQ、SMTP 邮箱与本地归档，一键发送测试'],
            ['智能体 (/agents)', '模型提供方（含模型列表拉取与 CLI 自动探测）、云端同意、成本护栏、联网研究、图片 OCR、兴趣画像与提示词'],
            ['新手教程 (/guide)', '当前页面：内置全功能操作手册、配置速查与报错排错 FAQ'],
            ['系统 (/system)', '一键系统体检（Doctor）、隐私脱敏规则实时测试、运行日志查看、特效强度与演示数据管理'],
          ],
        },
      },
    ],
  },
  {
    id: 'sources',
    num: '02',
    code: 'DATA SOURCES · INGEST',
    title: '情报源接入全攻略',
    subtitle: '微信、钉钉 DWS、飞书、QQ、企微归档、网页/GitHub/网盘监测与白名单/涉密脱敏',
    icon: 'sources',
    accent: 'var(--green)',
    links: [
      { label: '打开情报源配置', to: '/sources', icon: 'sources', primary: true },
      { label: '设置脱敏与隐私', to: '/system', icon: 'shield' },
    ],
    topics: [
      {
        id: 'src-platforms',
        title: '五大群聊平台只读采集适配器对比',
        badge: '全只读安全',
        summary: '工作台坚持只读原则：绝不替你发消息、绝不改动聊天记录。第三方采集工具不在代码仓库中分发，可通过根目录「安装接入工具.bat」从官方发布页下载并做 SHA-256 校验。',
        table: {
          headers: ['平台', '适配器 key', '接入方式与前置条件'],
          rows: [
            ['微信', 'wechat.wda / wechat.weflow', '通过 WeChatDataAnalysis（默认 http://127.0.0.1:10392）或 WeFlow（:5031）读取本机微信 PC 版聊天记录，需保持电脑端微信已登录'],
            ['钉钉', 'dingtalk.dws_cli', '调用钉钉官方 DWS CLI（dws）纯只读拉取群列表与消息；支持配置 cli_path 与多组织 profile，先在终端完成 dws auth login'],
            ['飞书', 'feishu.lark_cli', '调用飞书官方 lark-cli，浏览器扫码完成一次授权（identity 默认 user），支持通过「飞书重新授权.bat」刷新登录态'],
            ['QQ', 'qq.onebot', '对接任意 OneBot 11 实现（默认 http://127.0.0.1:3010），支持主动拉取与实时事件上报；强烈建议使用小号防止主号风控'],
            ['企业微信', 'wecom.archive_import', '读取合规会话内容存档导出的本地 JSON 归档目录（填写 archive_dir），零逆向风险'],
            ['任意平台文件导入', '*.file_import', '零门槛上手！直接把导出的 JSON / CSV / TXT 聊天记录拖入「情报源」页右侧导入区，或放入 data/inbox/<平台>/ 目录'],
          ],
        },
        callout: {
          kind: 'warn',
          title: 'WeChatDataAnalysis 本地端口安全提醒',
          text: 'WDA 的本机端口 127.0.0.1:10392 默认无密码且允许跨域（CORS *）。运行 WDA 期间请避免访问不可信网页，采集完成后建议关闭 WDA。',
        },
      },
      {
        id: 'src-web-rss',
        title: 'RSS / 订阅源、GitHub、X 与网页监测机制',
        summary: '除群聊实时采集外，系统内置两类外部信息监测与链接增强能力，自动把碎片网址变成结构化资源库：',
        bullets: [
          'GitHub / X / 公众号 / 网页 / 视频 / 文档自动监测增强：凡是群消息或导入文本中出现的外部链接，流水线会自动分类并抓取元数据（GitHub 星数/语言/简介、X 推文正文与互动、公众号标题与正文、B站/YouTube 标题、各大网盘链接与上下文提取码），并缓存 24 小时避免重复请求。',
          'RSS / 资讯源与外部简报导入：可将 RSS 订阅导出、公众号合集、网页摘录整理为 JSON / CSV / TXT 文本拖入「情报源 → 导入聊天记录」，或用定时脚本写入 data/inbox/ 目录参与每日出报分析。',
          '专题联网扩展监测：在「智能体 → 专题与联网研究」开启后，每篇重点专题会自动生成检索词，通过内置 SSRF 防护的安全网页抓取或本机 Magpie 号池补充最新公开网页资料。',
        ],
        links: [
          { label: '去情报源导入文件', to: '/sources', icon: 'upload' },
          { label: '配置链接增强与研究', to: '/agents', icon: 'globe' },
        ],
      },
      {
        id: 'src-whitelist-nda',
        title: '白名单、权重、涉密 NDA 四闸隔离与脱敏设置',
        badge: '隐私红线',
        summary: '只有打开「白名单」开关的群才会被采集和入库；涉密签约群可一键加锁，确保 0 泄漏。',
        steps: [
          '刷新并筛选白名单：在「情报源」页测试连接通过后，点击「刷新群列表」，逐一开启要关注的群的白名单开关，并可给高频高价值群调高权重（默认 1.0）。',
          '标记「涉密 NDA」：涉及客户 NDA 合同或内部机密的群，在群列表中打开「涉密 NDA」开关。系统自动启动四闸物理级隔离——涉密消息、热词、FTS5 检索、SSE 实时流、Word 导出与公开网盘进货流强制分拆，公开渠道 0 混入，且自动生成带红锁水印的独立涉密内参。',
          '配置清洗脱敏规则：前往「系统 → 隐私」卡片，勾选手机号、邮箱、身份证号、银行卡号、微信号脱敏开关，可在右侧「实时预览」框亲眼验证打码效果；所有文本发往云端模型前必经此层脱敏。',
        ],
        links: [
          { label: '管理群白名单与 NDA', to: '/sources', icon: 'shield', primary: true },
          { label: '预览隐私脱敏规则', to: '/system', icon: 'lock' },
        ],
      },
    ],
  },
  {
    id: 'schedules',
    num: '03',
    code: 'SCHEDULER · CRON',
    title: '调度中心配置指南',
    subtitle: '定时采集频率、Cron 表达式、采集时间窗、手工触发、仅预览与断点补跑',
    icon: 'schedules',
    accent: 'var(--violet)',
    links: [
      { label: '打开调度中心', to: '/schedules', icon: 'schedules', primary: true },
    ],
    topics: [
      {
        id: 'sch-cron',
        title: '定时出报频率与 Cron 表达式配置',
        summary: '调度中心默认内置一条每日 08:00 的「晨报」任务，你可按需修改频率或新建多条任务（例如早报 + 晚报 + 周末汇总）。系统统一按 Asia/Shanghai（东八区）时区触发，并实时翻译成人话与下 3 次运行时间。',
        table: {
          headers: ['常见场景', '标准 5 位 Cron', '说明'],
          rows: [
            ['每天早上 8 点出晨报', '0 8 * * *', '最推荐：汇总过去 24 小时全部白名单群精华'],
            ['工作日早晚各一次', '0 9,19 * * 1-5', '周一至周五上午 9 点与傍晚 7 点各出报一次'],
            ['每 6 小时滚动简报', '0 */6 * * *', '适合高频热点群，配合「自上次运行」窗口去重'],
            ['每周日晚 9 点周报', '0 21 * * 0', '配合「固定小时 168」生成一周深度复盘'],
          ],
        },
        callout: {
          kind: 'info',
          title: 'Cron 填写防错提示',
          text: '标准 5 位格式为「分 时 日 月 周」。注意「日」和「周」不能同时限定（同时设非 * 值会被拒绝保存），其中周日为 0 或 7、周一为 1。',
        },
      },
      {
        id: 'sch-window',
        title: '采集时间窗、手工触发、仅预览与关机补跑',
        summary: '理解时间窗和运行历史抽屉，可以零风险调试配置并轻松处理漏跑/重跑。',
        bullets: [
          '自上次运行（since_last，推荐）：自动从上次成功运行的结束时间无缝衔接至当前时刻（最多回溯 72 小时，首次运行默认取 24 小时），不漏消息也不重复统计。',
          '固定小时（fixed_hours，1~168 小时）：强制回溯最近 N 小时，适合制作 48 小时专题回顾、周报或修改兴趣画像后的全量重跑。',
          '平台/群范围与 TOP N：可勾选特定平台或打开「只选部分群」为特定业务线建专属任务；TOP N 控制首页头条条数（1~10）。',
          '仅预览（dry_run）：打开后完整执行采集、提取、成稿与本地保存，但不会向外发推送通道，最适合新配好模型或改完提示词时试跑验收。',
          '手工触发与关机补跑：点任务卡片右下角「立即运行」可随时手工启动；若电脑关机错过定时点，下次开机启动工作台时（36 小时内）会自动补跑一次（catchup）。',
          '运行历史与重跑排错：页面下方「运行历史」表格记录每次运行的状态、有效/原始消息数、Token、费用与耗时；点击任意一行打开右侧抽屉，可逐阶段查看 12 步明细日志与失败原因，修改配置后点「立即运行」即可重跑。',
        ],
        callout: {
          kind: 'warn',
          title: '让定时任务每天准点运行的关键',
          text: '普通双击启动模式在关闭浏览器约 20 秒后会停止后台服务。要实现电脑开机后无人值守准点出报，请在项目根目录 PowerShell 运行：powershell -ExecutionPolicy Bypass -File scripts\\install-autostart.ps1（取消运行 uninstall-autostart.ps1）。',
        },
      },
    ],
  },
  {
    id: 'channels',
    num: '04',
    code: 'DELIVERY · CHANNELS',
    title: '推送通道配置指南',
    subtitle: '飞书机器人/云文档、企业微信、微信个人提醒、QQ、SMTP 邮箱与本地归档',
    icon: 'channels',
    accent: 'var(--amber)',
    links: [
      { label: '打开推送通道页', to: '/channels', icon: 'channels', primary: true },
      { label: '在调度中绑定通道', to: '/schedules', icon: 'schedules' },
    ],
    topics: [
      {
        id: 'ch-matrix',
        title: '全平台推送通道对比与获取方式',
        badge: '支持多通道并行',
        summary: '一份日报可同时投递到多个通道，单个通道失败不影响其他通道，且内置超长自动分段、网络重试与幂等防重复发送。',
        table: {
          headers: ['通道类型', '适用场景', '关键配置与配额注意事项'],
          rows: [
            ['飞书云文档 (feishu_doc)', '完整长文阅读与团队归档', '投递顺序优先级最高！系统会先生成云文档，再把直达文档链接自动注入到其他推送通道的摘要里'],
            ['飞书群 Webhook (feishu_webhook)', '飞书群每日播报', '群设置 → 群机器人 → 自定义机器人，复制 Webhook 与「签名校验」密钥（或添加关键词「情报局」）'],
            ['飞书应用机器人 (feishu_app)', '私聊个人或指定群', '复用 lark-cli 授权，填写目标 open_id（ou_...）或群 ID（oc_...）'],
            ['企业微信机器人 (wecom_webhook)', '企微群团队同步', '群右上角 → 消息推送 → 添加机器人复制 Webhook；markdown_v2 超 4096 字节自动分段，每分钟限 20 条'],
            ['Server酱 (serverchan)', '微信个人轻量提醒', '访问 sct.ftqq.com 扫码拿 SendKey（SCT 开头，Server酱³ 为 sctp 开头）；Turbo 免费版每日 5 条'],
            ['PushPlus (pushplus)', '微信个人高频提醒', '访问 pushplus.plus 扫码并完成实名认证后拿 token；微信渠道每日 200 次，同内容 1 小时限 3 条'],
            ['WxPusher (wxpusher)', '极简单人或多人订阅', '极简模式扫码获取 SPT（SPT_...），标准模式创建应用填 appToken 与 UID / Topic ID'],
            ['QQ OneBot (qq_onebot)', 'QQ 私聊/群推送', '通过 OneBot 11 小号私聊主号（需互加好友），单段 ≤1500 字最多 6 段'],
            ['邮件 SMTP (email_smtp)', '正式归档与抄送', '如 QQ 邮箱填 smtp.qq.com / 465 / SSL 与邮箱「授权码」（非登录密码）；正文为 HTML 精简版，附件为完整 .md'],
            ['本地归档 (local_archive)', '永不丢失的本地兜底', '始终内置且受保护不可删，自动将完整 Markdown / HTML 报告归档至 data/reports/ 目录'],
          ],
        },
        callout: {
          kind: 'info',
          title: '关于钉钉通知与其他 Webhook 通道',
          text: '钉钉目前作为「情报源」支持官方 DWS CLI 只读采集；推送通知推荐使用飞书、企业微信、SMTP 邮箱或微信提醒通道（Server酱 / PushPlus / WxPusher），并在「情报档案」随时导出 Markdown / HTML / Word 分享至钉钉群或文档。',
        },
      },
      {
        id: 'ch-test',
        title: '测试推送、防重复与手动补发',
        summary: '新建通道后先用「发送测试」实测确认收件，再绑定到定时任务，并依托内置幂等机制避免重复推送。',
        steps: [
          '新建通道：在「推送通道」页点击右上角「新增通道」，选择类型、填写名称与配置，点击保存（密钥自动加密隔离保存在 config/secrets.yaml，界面仅显示末 4 位掩码）。',
          '立即验证：点击通道卡片上的「发送测试」按钮，确认手机或电脑客户端实际收到测试卡片/邮件后再投入正式定时任务。',
          '绑定到定时任务：前往「调度中心」，在对应任务的「推送通道」栏点亮要投递的通道胶囊并保存。',
          '幂等防重与手工补发：同一份报告已投递成功的段落不会重复轰炸；若中途部分段落因网络波动失败，在「情报档案」点「重新投递」仅补发失败部分。',
        ],
      },
    ],
  },
  {
    id: 'agents',
    num: '05',
    code: 'AI AGENTS · LLM',
    title: '智能体配置指南',
    subtitle: '自动选择、OpenAI 兼容（一键拉取模型）、三大本机 CLI 自动探测、云端同意与成本护栏',
    icon: 'agents',
    accent: 'var(--cyan)',
    links: [
      { label: '打开智能体配置', to: '/agents', icon: 'agents', primary: true },
    ],
    topics: [
      {
        id: 'ag-auto',
        title: '自动选择（auto）优先级与离线纯规则模式',
        summary: '不知道选哪个时保持「自动选择（auto）」即可，系统按以下顺序挑选第一个就绪且满足隐私授权的引擎：',
        steps: [
          '优先探测已配置且可达的 OpenAI 兼容接口（本机 Magpie :3425 / 本地 Ollama :11434 会先做回环探活，无需云端同意即可本地直连；云端网关需已填 API Key 且开启云端同意）。',
          '其次检查 Anthropic Messages API（需填密钥与云端同意）。',
          '再依次检测本机 CLI（Claude Code → Codex CLI → Antigravity CLI，支持自动扫描 Cherry Studio 等路径，需开启云端同意）。',
          '若均不可用或未开启「云端同意」，自动安全降级为「离线纯规则（offline）」：不调用任何大模型，零费用，按关键词、线索词、链接和权重打分并忠实摘录群聊原话。',
        ],
      },
      {
        id: 'ag-openai',
        title: 'OpenAI 兼容接口与「一键拉取模型列表」',
        badge: '新升级',
        summary: '内置置顶本机 Magpie 号池与禾杨算力，同时兼容 DeepSeek、通义千问、Kimi、智谱 GLM、硅基流动、OpenRouter、本地 Ollama 及任意标准中转站。',
        steps: [
          '在「智能体 → 模型提供方」选择「OpenAI 兼容接口」，于「预设」下拉挑选服务商（如 Magpie http://127.0.0.1:3425/v1、禾杨算力 https://api.heyangai.com/v1、DeepSeek、OpenRouter 等；自定义网关选 custom 并填 Base URL）。',
          '填写 API Key（本机 Magpie 与 Ollama 可留空；修改过其他字段时密钥框留空表示保持原有密钥不变）。',
          '点击「拉取模型列表」按钮：后端自动请求 <base_url>/models（10 秒超时，回环地址自动绕过系统代理防劫持），成功后在下方提供关键词搜索框、下拉菜单与快捷标签，点选即可准确填入模型 ID，杜绝手打拼写错误！',
          '极简中转站兼容：如果目标网关关闭了 /models（报 HTTP 404），完全不影响使用——直接在上方「模型」输入框手动输入模型名即可。',
          '点击右下角「保存」，再点左下角「测试调用」看到绿色 ✓ 调用成功与延迟毫秒数即全部就绪。',
        ],
        callout: {
          kind: 'info',
          title: 'DeepSeek 用户必看：关闭思考模式',
          text: '使用 DeepSeek 官方预设时，保持「思考模式」为「关闭（推荐）」。开启思考模式会让推理文本占用 max_tokens 输出额度，极易导致结构化 JSON 被截断。',
        },
      },
      {
        id: 'ag-cli',
        title: '本机 CLI 三通道（Claude Code / Codex / Antigravity）与 Cherry Studio 自动探测',
        badge: '支持自动探测',
        summary: '已通过 Cherry Studio、npm 或官方包管理器在本机装好 AI 编程 CLI 的用户，可直接复用本机 CLI 额度，无需重复购买 API Key。',
        table: {
          headers: ['CLI 提供方', '运行安全机制', '自动探测范围与说明'],
          rows: [
            ['Codex CLI (codex_cli)', '只读沙盒模式（--sandbox read-only --json），在空临时目录运行，提示词经 stdin 传入', '自动扫描 PATH、%APPDATA%\\CherryStudio\\Toolchain\\mise\\installs\\codex\\<最高版本>\\bin\\codex.exe、shims、npm 与用户目录'],
            ['Antigravity CLI (agy_cli)', '强制独立隔离沙盒目录（默认 data/tmp/agy_cli_sandbox），严禁指向或污染用户全局 ~/.gemini/ 登录态', '自动扫描 PATH、%APPDATA%\\CherryStudio\\Toolchain\\mise\\installs\\aqua-google-antigravity-antigravity-cli\\<最高版本>\\agy.exe、shims 与 .gemini/antigravity/bin'],
            ['Claude Code CLI (claude_code)', '无会话持久化 + 禁用全部工具（--tools "" --strict-mcp-config），纯文本结构化提取', '自动扫描 PATH、npm 全局目录（优先解析真实 claude.exe）与 Cherry Studio 工具链'],
          ],
        },
        steps: [
          '在「智能体」页选中 Codex CLI / Antigravity CLI / Claude Code CLI 后，下方「本机 CLI 自动探测」会自动扫描本机已安装的真实路径（带来源如 Cherry Studio (mise) 与版本号徽章）。',
          '点击目标路径右侧「一键填入」（或保持默认命令名 codex / agy，后端也会自动回落使用探测出的最佳路径），再点右下角「保存」。',
          '点击「测试调用」验证最小 JSON 调用连通性。若返回未登录提示，按报错提示在终端完成一次对应 CLI 登录即可。',
        ],
      },
      {
        id: 'ag-guardrails',
        title: '云端同意开关、Token 护栏与成本上限',
        summary: '四道预算与隐私护栏，确保群聊数据可控、账单绝不失控：',
        bullets: [
          '云端同意（Cloud Consent）：默认关闭。打开后系统才允许把「白名单群 + 已脱敏」的文本发给云端模型和联网研究；随时一键关闭并立即退回离线规则。',
          '单次费用上限（元，默认 5 元）：按输入/输出单价估算，触顶后剩余对话块自动切离线规则收尾，设 0 表示不限。',
          '单轮 Token 护栏（默认 500,000）与单轮最长耗时（默认 1800 秒）：在「专题与联网研究」面板配置，防长尾大群导致耗时或 Token 暴涨。',
          '并发数（默认 3）与每次最多块数（默认 40）：根据模型 RPM 限速灵活调节，遇到 429 限流时适当将并发调低至 1~2。',
        ],
      },
    ],
  },
  {
    id: 'research-system',
    num: '06',
    code: 'RESEARCH · OCR · FAQ',
    title: '专题研究、图片 OCR、系统维护与常见排错',
    subtitle: '跟随主模型研究、GitHub Token 创建、本地 OCR、备份与 10 大高频报错排查',
    icon: 'shield',
    accent: 'var(--magenta)',
    links: [
      { label: '配置研究与 OCR', to: '/agents', icon: 'globe' },
      { label: '运行系统体检', to: '/system', icon: 'pulse', primary: true },
    ],
    topics: [
      {
        id: 'rs-github',
        title: '专题联网研究跟随主模型 & GitHub Token 获取指南',
        badge: '已解绑 DeepSeek',
        summary: '专题联网研究与 GitHub 链接补全默认完全跟随上方主智能体模型（Magpie / 禾杨算力 / OpenAI / Claude / Codex / AGY 均可），彻底告别 DeepSeek 死绑定。',
        bullets: [
          '默认模式「跟随上方主模型（follow_llm）」：主模型为本机 Magpie 时优先走号池检索，其余任意模型自动采用内置安全网页抓取（SSRF 防护）+ 当前主模型提炼要点；仅当你主动手动切到「DeepSeek 官方 Search API」时才需要展开独立研究密钥。',
          'GitHub 链接补全原理：直接请求公开接口 api.github.com 获取仓库星数、主语言与简介（完全不依赖 DeepSeek）；匿名每小时限 60 次，超限时自动回落抓取页面 og 标签。',
          '如何获取 GitHub Token（把限额从 60 次/小时提升到 5000 次/小时）：打开 github.com/settings/personal-access-tokens/new（Fine-grained，推荐）选 Public Repositories (read-only) 且不勾任何写权限，复制 github_pat_...；或打开 github.com/settings/tokens（Classic）生成时所有 Scope 全部不勾选，复制 ghp_...，填入「智能体 → 专题与联网研究 → GitHub Token」并保存即可！',
        ],
        links: [
          { label: '前往填写 GitHub Token', to: '/agents', icon: 'link', primary: true },
        ],
      },
      {
        id: 'rs-media-backup',
        title: '图片 OCR、群文档解析、体检与数据备份',
        summary: '群内干货截图与附件自动进入情报正文，同时所有核心数据集中存放在独立目录便于一键备份迁移。',
        bullets: [
          '图片文字识别（OCR）：默认采用 Windows 本机离线 OCR（零费用、不发图上云）；如需更强的图表/手写理解，可在「智能体 → 图片与文档」切换为「视觉模型 OCR」（需开启云端同意）。表情包会自动忽略。',
          '群文档提取：支持 PDF、Word (.docx)、Excel (.xlsx)、PPT (.pptx)、TXT、Markdown、CSV、HTML，自动提炼正文要点，超过体积上限（默认 20 MB）的文件仅记文件名不下载。',
          '系统体检（Doctor）：定期在「系统」页点「重新体检」，一站式核查 Python、依赖、数据库 FTS5、各平台健康状态、三大本机 CLI 路径、推送通道与端口状态。',
          '数据目录与安全备份：核心运行数据全在 data/（含 bureau.db 数据库、reports/ 报告、cache/ 缓存），非密钥配置在 config/settings.yaml，密钥在 config/secrets.yaml。升级程序前只需备份这三个位置，且绝不要把 secrets.yaml 或 data/ 发给别人或提交到公开仓库！',
        ],
      },
      {
        id: 'rs-faq',
        title: '常见报错一键排错 FAQ',
        badge: '排错速查',
        summary: '遇到异常不用慌，按以下对照表 30 秒定位根因：',
        faqs: [
          {
            q: '点 Codex CLI 或 Antigravity CLI 测试调用，提示「没有找到 codex / agy 命令」？',
            a: '前往「智能体」页选中对应 CLI 提供方，查看下方「本机 CLI 自动探测」卡片并点击「自动探测」。Cherry Studio 用户会自动扫出 %APPDATA%\\CherryStudio\\Toolchain\\mise\\installs\\ 下的真实 exe，点「一键填入」→「保存」即可；即使保持默认命令名，新版后端也会自动回落使用探测路径。',
            to: '/agents',
            toLabel: '去智能体页自动探测',
          },
          {
            q: 'OpenAI 兼容接口点击「拉取模型列表」失败（404 / 401 / 连接失败 / 超时）？',
            a: '401/403 表示 API Key 无效或未填；连接失败请检查本机 Magpie(:3425)/Ollama(:11434) 是否已启动或 Base URL 是否拼错；部分极简中转站关闭了 /models（返回 404），无需纠结，直接在上方「模型」输入框手动输入模型名并保存即可。',
            to: '/agents',
            toLabel: '检查模型配置',
          },
          {
            q: '已经配好了 AI 模型，但报告里还是「离线规则摘录」、没有专题扩展研究？',
            a: '90% 的原因是「智能体」页右侧的「云端同意」开关未打开！未同意前系统强制保护隐私，自动退回离线规则提取。打开「云端同意」后再点「立即出报」即可生效。',
            to: '/agents',
            toLabel: '开启云端同意',
          },
          {
            q: '专题和联网研究里需要专门填 DeepSeek API Key 吗？',
            a: '不需要！默认模式「跟随上方主模型（follow_llm）」会自动用你上方选好的 Magpie / 禾杨算力 / OpenAI / Claude / Codex / AGY 驱动研究与 GitHub 简介提炼。GitHub 补全直连 GitHub 公开 API，只需按需填写可选的 GitHub Token。',
            to: '/agents',
            toLabel: '查看研究设置',
          },
          {
            q: 'GitHub 链接补全提示 403 / 429 限流怎么办？',
            a: 'GitHub 匿名 API 每小时限 60 次。在「智能体 → 专题与联网研究」点击「如何获取 GitHub Token？」按步骤创建无写权限 Token 填入保存，额度立即升至 5000 次/小时；限流期间系统也会自动降级抓取网页 og 标签兜底。',
            to: '/agents',
            toLabel: '配置 GitHub Token',
          },
          {
            q: '每天 08:00 到了但定时任务没有自动出报？',
            a: '直接双击打开的模式在关闭大屏 20 秒后会停止后台服务。要让定时任务准点触发，请保持大屏页面开启，或在项目根目录执行 scripts\\install-autostart.ps1 开启开机常驻后台；电脑关机错过的任务在 36 小时内重启时会自动补跑。',
            to: '/schedules',
            toLabel: '查看调度中心',
          },
          {
            q: '启动时提示 8765 端口被占用，或打不开网页？',
            a: '若工作台已在后台运行，浏览器直接访问 http://127.0.0.1:8765 即可；如需重启先双击「停止情报局.bat」再启动。若打开页面显示「后端已启动但未构建前端」，在 web 目录执行 npm ci 与 npm run build（或运行 scripts\\setup.ps1）。',
            to: '/system',
            toLabel: '打开系统体检',
          },
          {
            q: '推送通道报「429 / 900 频率超限」或「该报告已投递过」？',
            a: 'Server酱免费版每天限 5 条、PushPlus 相同内容 1 小时限 3 条，触发后次日或 1 小时后自动恢复；提示「已投递过」是防重复轰炸保护，验证通道配置请使用「发送测试」按钮（每次都会真实发送）。',
            to: '/channels',
            toLabel: '管理推送通道',
          },
          {
            q: '为什么标记为「涉密 NDA」的群在大屏、搜索或公开导出里查不到？',
            a: '这是涉密四闸物理级隔离的正常保护效果！公开大屏、FTS5 公开检索、公开网盘进货流和公开导出都会强制过滤涉密群（传 confidential=1 会返回 403），防止商业机密外泄；涉密内容会单独生成带红锁水印的涉密内参。',
            to: '/sources',
            toLabel: '查看群密级标记',
          },
          {
            q: 'Antigravity CLI 提示沙盒目录配置违规怎么办？',
            a: '安全红线严禁将 llm.agy_cli.sandbox_dir 指向用户主目录或全局 ~/.gemini/，避免污染日常登录态。将「独立沙盒配置目录」留空即可自动使用安全的 data/tmp/agy_cli_sandbox 独立目录。',
            to: '/agents',
            toLabel: '修复 AGY 沙盒配置',
          },
        ],
      },
    ],
  },
]
