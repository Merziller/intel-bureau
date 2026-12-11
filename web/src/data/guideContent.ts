/** 内置新手教程结构化内容（与前端表单 schema 及后端采集/推送/LLM 实现逐项核对） */
import type { IconName } from '@/components/icons'

export interface GuideLink {
  label: string
  to: string
  icon?: IconName
  primary?: boolean
}

export interface GuideTable {
  title?: string
  headers: string[]
  rows: string[][]
}

export interface GuideCallout {
  kind: 'info' | 'warn' | 'ok'
  title: string
  text: string
}

export interface GuideSnippet {
  title: string
  code: string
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
  shortLabel?: string
  icon?: IconName
  badge?: string
  summary: string
  steps?: string[]
  bullets?: string[]
  table?: GuideTable
  tables?: GuideTable[]
  snippets?: GuideSnippet[]
  callout?: GuideCallout
  callouts?: GuideCallout[]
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
    title: '接入 5 大情报源并勾白名单',
    desc: '按本手册逐项配好微信、飞书、QQ、企业微信或钉钉（或直接拖入聊天记录文件），仅白名单群会被采集，签约群可标「涉密 NDA」。',
    to: '/sources',
    action: '配置情报源',
    icon: 'sources',
  },
  {
    step: 'STEP 03',
    title: '配置模型 / 本机 CLI 与同意',
    desc: '选 OpenAI 兼容接口（支持一键拉取模型）或自动探测本机独立 Codex / AGY / Claude CLI，并按需打开「云端同意」。',
    to: '/agents',
    action: '配置智能体',
    icon: 'agents',
  },
  {
    step: 'STEP 04',
    title: '配好推送通道与定时 / 72h 补采',
    desc: '在「推送通道」测通飞书/企微/微信提醒/QQ/邮箱，在「调度中心」定好 Cron，或点「补采」一键回溯近 72 小时。',
    to: '/channels',
    action: '配置推送通道',
    icon: 'channels',
  },
]

export const GUIDE_SECTIONS: GuideSection[] = [
  // ===========================================================================
  // 01 · 5 分钟极速上手总览
  // ===========================================================================
  {
    id: 'quickstart',
    num: '01',
    code: 'QUICK START · 5 MIN',
    title: '5 分钟极速上手总览',
    subtitle: '从零启动到产出第一份「每日风向标」完整闭环与 10 大页面速览',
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
        shortLabel: '5 步闭环',
        icon: 'bolt',
        badge: '推荐路线',
        summary: '整个工作台只在你的本机（127.0.0.1:8765）运行，不会未经允许上传聊天记录。按以下 5 步可在 5 分钟内跑通完整出报闭环。',
        steps: [
          '首次熟悉界面：保持演示模式，打开「作战大屏」点击右上角「立即出报」，观看 8 位智能体编队（SCOUT → SWEEPER → ANALYST → DECODER → STRATEGIST → AUDITOR → WRITER → COURIER）依次完成 12 个流水线阶段。',
          '查看产出成果：进入「情报档案」切换 12 个板块（今日总览、专题文章、资源库、提示词原文、方法与 SOP、工具与模型、收益与数据、风险与踩坑、金句、图片与文档、分群摘要、快讯），再到「知识库」查看跨天合并的长期沉淀。',
          '切入真实业务前：前往「系统」页 → 演示数据卡片 → 点击「清除演示数据」（仅删虚构演示内容，不影响真实配置）。',
          '接通数据源与模型：按第 02 节在「情报源」页配好微信 / 飞书 / QQ / 企业微信 / 钉钉（或先拖入一份导出记录）并勾选白名单群；按第 05 节在「智能体」页配置模型并点「测试调用」通过。',
          '正式出报与补采：在「推送通道」配好至少一个外发通道并点「发送测试」确认收件；随后在「调度中心」定好定时任务，或点「补采」一键回溯近 72 小时生成首份真实「每日风向标」。',
        ],
        callout: {
          kind: 'ok',
          title: '不懂代码也能无痛运行',
          text: '双击根目录「启动情报局.bat」（macOS 用「启动情报局.command」）即可无黑框后台启动；关掉所有大屏页面约 20 秒后服务自动退出。如需每天无人值守准点出报，见第 03 节「开机自启」。',
        },
        links: [
          { label: '去系统页清演示数据', to: '/system', icon: 'system' },
          { label: '去情报源接第一个群', to: '/sources', icon: 'sources', primary: true },
        ],
      },
      {
        id: 'qs-nav',
        title: '工作台 10 大页面速览',
        shortLabel: '页面速览',
        icon: 'screen',
        summary: '左侧竖向导航栏与大屏顶栏提供全站快捷入口，各页面职责清晰分离。',
        table: {
          headers: ['页面', '定位与核心操作'],
          rows: [
            ['作战大屏 (/)', '全局态势感知：平台健康灯、群热度排行、情报星图、上升信号、智能体编队、右上角「立即出报」与「补采」按钮'],
            ['情报档案 (/reports)', '按日期阅读每一份「每日风向标」12 大板块，支持导出 Markdown / HTML / JSON 与手动补发通道'],
            ['知识库 (/kb)', '同一话题跨天自动迭代合并、全文检索、按分类与标签筛选、追踪历史版本'],
            ['资源金库 (/resources)', '统一管理公开群网盘/GitHub/外链资源，内置三色开源协议灯、外部网盘工作台连接器与公开群「求资源 Top 10 缺货热词榜」'],
            ['情报源 (/sources)', '接入微信 / QQ / 飞书 / 钉钉 / 企业微信，拖拽导入聊天文件，管理白名单、权重与涉密 NDA 标记（页内随手对照配置教程）'],
            ['调度中心 (/schedules)', '可视化 Cron 定时任务、自上次运行/固定小时时间窗、顶部「手动补采 / 指定窗口」、仅预览模式与运行历史抽屉'],
            ['推送通道 (/channels)', '配置飞书（文档/Webhook/应用机器人）、企业微信、Server酱、PushPlus、WxPusher、QQ、SMTP 邮箱与本地归档，弹窗内嵌逐字段配置教程并支持一键发送测试'],
            ['智能体 (/agents)', '模型提供方（严格锁模，支持 OpenAI 兼容一键拉取模型 + 本机独立 CLI 自动探测）、云端同意、成本护栏、联网研究、图片 OCR、兴趣画像与提示词'],
            ['新手教程 (/guide)', '当前页面：逐项字段级配置指南、Token/ID 查找方法、72 小时补采教程与高频排错 FAQ'],
            ['系统 (/system)', '可选外部网盘工作台连接器、一键系统体检（Doctor）、隐私脱敏规则实时测试、运行日志查看、特效强度与演示数据管理'],
          ],
        },
      },
    ],
  },

  // ===========================================================================
  // 02 · 五大情报源保姆级逐项配置指南
  // ===========================================================================
  {
    id: 'sources',
    num: '02',
    code: 'DATA SOURCES · INGEST',
    title: '五大情报源保姆级接入指南',
    subtitle: '微信、飞书、QQ（OneBot 11）、企业微信合规存档、钉钉 DWS CLI 逐项表单填法与密钥/路径查法',
    icon: 'sources',
    accent: 'var(--green)',
    links: [
      { label: '打开情报源配置', to: '/sources', icon: 'sources', primary: true },
      { label: '设置脱敏与隐私', to: '/system', icon: 'shield' },
    ],
    topics: [
      {
        id: 'src-platforms',
        title: '五大群聊平台只读采集适配器总览',
        shortLabel: '总览对比',
        icon: 'sources',
        badge: '全只读安全',
        summary: '工作台坚持只读原则：绝不替你发消息、绝不改动聊天记录。所有第三方工具不在代码仓库中分发，可通过根目录「安装接入工具.bat」从官方发布页下载并做 SHA-256 校验。',
        table: {
          headers: ['平台', '适配器 key', '接入方式与前置条件'],
          rows: [
            ['微信', 'wechat.wda / wechat.weflow', 'WeChatDataAnalysis（默认 http://127.0.0.1:10392，支持实时失效时纯 Python 自动解密兜底）或 WeFlow（:5031）；需保持 PC 微信登录'],
            ['飞书', 'feishu.lark_cli', '官方 lark-cli（identity 默认 user），支持双击根目录「飞书重新授权.bat」扫码授权与一键续期'],
            ['QQ', 'qq.onebot', '对接任意 OneBot 11 HTTP 服务端（NapCat / LLOneBot / LuckyLilliaBot / Lagrange / SnowLuma，默认 http://127.0.0.1:3010）；务必用小号'],
            ['企业微信', 'wecom.archive_import', '零逆向只读本地合规会话内容存档目录（填写 archive_dir，留空默认读 data/inbox/wecom/）'],
            ['钉钉', 'dingtalk.dws_cli', '调用钉钉官方 dws CLI 纯只读拉取群列表与消息；支持配置 cli_path 与多组织 profile，先执行 dws auth login'],
            ['任意平台文件导入', '<平台>.file_import', '零门槛上手！直接把 JSON / JSONL / CSV / TXT / ZIP 聊天记录拖入「情报源」页右侧导入区，或放入 data/inbox/<平台>/ 目录'],
          ],
        },
      },
      {
        id: 'src-wechat',
        title: '微信接入（wechat.wda / wechat.weflow）保姆级配置',
        shortLabel: '微信',
        icon: 'wechat',
        badge: '推荐 WDA :10392',
        summary: '微信支持 WeChatDataAnalysis（WDA，推荐，默认 10392 端口）与 WeFlow（备选，默认 5031 端口）两种本地只读方式；WDA 内置纯 Python 解密快照自动兜底机制，即使 WDA 实时内核到期也能持续采到最新消息。',
        steps: [
          '前置准备（登录 PC 微信）：先在本机打开 PC 版微信（4.x）扫码登录，采集期间保持微信在线；无需任何外挂或修改微信本体。',
          '安装并初始化 WDA：双击根目录「安装接入工具.bat」选 1（或在 PowerShell 运行 scripts\\tools\\get-wechat-data-analysis.ps1），脚本会从官方 Release 下载并做 SHA-256 校验到 third_party\\tools\\wda\\，手动双击安装包完成安装（源码版运行 uv run main.py）。打开 WDA 按向导依次完成「获取密钥」→「解密数据库」，再打开「实时模式 / 实时更新」（默认监听 http://127.0.0.1:10392）。',
          '填写工作台表单：进入「情报源 → 微信」，在「采集适配器」选中「WeChatDataAnalysis 本地 API (wechat.wda)」，按下方表格逐项核对，打开右上角「启用」开关并点「保存配置」。',
          '测试并配置白名单与涉密 NDA：点「测试连接」，看到「已连接 WeChatDataAnalysis，账号 xxx，实时读取可用」（或已就绪自动解密兜底）即成功；再点下方「刷新群列表」，打开需要监控群的「白名单」开关；签约/机密群同步打开「涉密 NDA」开关隔离。',
          '备选方案 WeFlow（wechat.weflow）：WeFlow 官方不再内置读取/解密组件，需你自备解密组件并在 WeFlow 完成数据库连接后，在 WeFlow「设置 → API 服务」开启服务（默认端口 5031）并复制页面显示的 API Token，切到「WeFlow HTTP API (wechat.weflow)」填入即可。',
        ],
        tables: [
          {
            title: 'wechat.wda（WeChatDataAnalysis 本地 API）表单逐项填法',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['WDA 地址 (base_url)', 'http://127.0.0.1:10392', '保持默认即可；如你在 WDA 里改过端口，保持与 WDA 一致。必须为本机回环地址才允许自动解密兜底'],
              ['微信账号 (account)', '留空（自动选择）', '只登录一个微信号时留空即可；多账号时填 WDA 账号列表中的名字（通常是 wxid_ 开头目录名），可在浏览器打开 http://127.0.0.1:10392/api/chat/accounts 查看 accounts 列表'],
              ['数据来源 (source)', '自动（空值）', '强烈建议保持「自动（优先实时，失效自动解密兜底）」；另可选「只读实时库 (realtime)」或「只读解密快照 (decrypted)」'],
              ['实时失效时自动解密快照兜底 (auto_decrypt_fallback)', '开启 (true)', '核心保活机制！当 WDA 实时内核 45 天有效期到期或策略受限时，工作台自动从本机 WDA 读取已保存密钥并调用纯 Python 解密接口 POST /api/decrypt 刷新快照，不依赖会过期的 native DLL，且绝不记录或上传密钥'],
              ['拉取前先同步到解密快照 (sync_before_fetch)', '关闭 (false)', '仅当你手动把「数据来源」设为「只读解密快照」时才需要打开（调用 WDA 实时同步后再读）；「自动」模式下保持关闭即可'],
            ],
          },
          {
            title: 'wechat.weflow（WeFlow HTTP API，备选）表单逐项填法',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['WeFlow 地址 (base_url)', 'http://127.0.0.1:5031', '打开 WeFlow → 设置 → 开启「API 服务」，默认监听 127.0.0.1:5031'],
              ['API Token (token)', '必填（密钥）', '在 WeFlow「设置 → API 服务」界面直接复制 API Token 粘贴；加密隔离保存在 config/secrets.yaml'],
              ['拉取方式 (mode)', 'ChatLab Pull (chatlab)', '推荐保持「ChatLab Pull（推荐，带群昵称）」；仅需原始结构时改选「/api/v1/messages（原始字段）」'],
            ],
          },
        ],
        snippets: [
          {
            title: 'PowerShell 下载并校验 WDA 安装包（仅下载，不自动安装）',
            code: 'powershell -ExecutionPolicy Bypass -File scripts\\tools\\get-wechat-data-analysis.ps1',
          },
        ],
        callout: {
          kind: 'warn',
          title: 'WDA 本地端口安全提醒',
          text: 'WDA 的本机端口 127.0.0.1:10392 默认无密码且允许任意网页跨域（CORS *）。运行 WDA 期间请不要访问不可信网页，采集完成后建议关闭 WDA；若实时失效自动解密报错「未找到有效的已保存数据库密钥」，回 WDA 界面重新点一次「获取密钥」和「解密数据库」即可。',
        },
        links: [
          { label: '前往配置微信情报源', to: '/sources', icon: 'wechat', primary: true },
        ],
      },
      {
        id: 'src-feishu',
        title: '飞书接入（feishu.lark_cli）保姆级配置',
        shortLabel: '飞书',
        icon: 'feishu',
        badge: '支持一键续期',
        summary: '通过飞书官方命令行工具 lark-cli（@larksuite/cli）只读拉取你所在的飞书群消息。推荐使用「用户身份 (user)」，能直接读你本人所在的全部群，无需把机器人逐一拉进每个群。',
        steps: [
          '安装官方 lark-cli（需 Node.js 20+）：在项目根目录执行 scripts\\tools\\get-lark-cli.ps1（或通过「安装接入工具.bat」安装；macOS 运行 scripts/tools/install-bundled-tools-mac.sh），工具会安装到 third_party\\tools\\lark-cli\\。',
          '首次初始化应用配置（若尚未配过）：在终端运行 third_party\\tools\\lark-cli\\node_modules\\@larksuite\\cli\\bin\\lark-cli.exe config init 按交互向导绑定你的飞书应用。',
          '完成用户身份授权：最省事的方式是直接双击项目根目录「飞书重新授权.bat」（macOS 用「飞书重新授权.command」），浏览器会自动弹出飞书确认页，用本人账号点「授权」即可（默认申请 im,docs 权限，授权完自动通知运行中的工作台复检，无需重启）。若还要使用「飞书文档 / 知识库」的知识库树写入，请在终端多补一次 wiki 权限：lark-cli auth login --domain im,docs,wiki。',
          '填写工作台表单：进入「情报源 → 飞书」，适配器选「飞书官方 lark-cli (feishu.lark_cli)」，保持「读取身份 = 用户身份 (user)」、「lark-cli 路径」留空，打开右上角「启用」并点「保存配置」→「测试连接」。',
          '同步群列表与查 ID：点下方「刷新群列表」，系统会调用 lark-cli im +chat-list 自动同步你所在的全部飞书群并展示 oc_xxxxxxxx 群 ID，勾选白名单即可。若推送通道或脚本需要手动查 ID，见下方命令片段。',
        ],
        table: {
          title: 'feishu.lark_cli 表单逐项填法',
          headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
          rows: [
            ['读取身份 (identity)', 'user（用户身份）', '推荐保持「用户身份（推荐，能读你所在的全部群）」；若改选「机器人身份 (bot)」，只能读机器人被拉入的群，且需在飞书开发者后台开通 im:message.group_msg 与 im:chat:read'],
            ['lark-cli 路径 (cli_path)', '留空（自动查找）', '留空会自动按顺序查找：系统 PATH → third_party/tools/lark-cli → 本机其他工具自带的 lark-cli（且自动绕过 .cmd 外壳直调原生 lark-cli.exe）。装在其他目录时再填绝对路径如 C:\\Tools\\lark-cli\\lark-cli.exe'],
            ['单次命令超时（秒） (timeout_sec)', '120', '一般保持 120；超活跃大群历史消息较多时可适当调大到 180~240'],
          ],
        },
        snippets: [
          {
            title: '安装、补齐 wiki 权限与常用 ID 查询命令',
            code: '# 1. 安装 lark-cli\npowershell -ExecutionPolicy Bypass -File scripts\\tools\\get-lark-cli.ps1\n\n# 2. 同时授权消息 + 云文档 + 知识库（给飞书知识库推送用）\nlark-cli auth login --domain im,docs,wiki\n\n# 3. 检查登录状态并查看自己的 open_id（ou_xxxxxxxx）\nlark-cli auth status\n\n# 4. 按群名搜索群 chat_id（oc_xxxxxxxx）\nlark-cli im +chat-search --query 你的群名关键词',
          },
        ],
        callout: {
          kind: 'info',
          title: '访问令牌自动续期与 7 天刷新说明',
          text: '飞书用户访问令牌（2 小时）过期是正常现象，lark-cli 在下一次拉取时会自动用刷新令牌（7 天）续期并顺延有效期；只有超过 7 天完全未使用导致刷新令牌过期时，才需要重新双击根目录「飞书重新授权.bat」。若「测试连接」提示缺少 im:chat:read 或 im:message.group_msg:get_as_user，在终端运行 lark-cli auth login --domain im 补授权即可。',
        },
        links: [
          { label: '前往配置飞书情报源', to: '/sources', icon: 'feishu', primary: true },
        ],
      },
      {
        id: 'src-qq',
        title: 'QQ 接入（qq.onebot）保姆级配置与 Token 查法',
        shortLabel: 'QQ / OneBot',
        icon: 'qq',
        badge: '重点详解 Token',
        summary: '工作台不绑定任何 QQ 框架，只依赖标准 OneBot 11 HTTP 协议（约定地址 http://127.0.0.1:3010）。兼容 NapCat、LLOneBot / LuckyLilliaBot、Lagrange、SnowLuma 等任意 OneBot 11 实现。',
        steps: [
          '第一步（防风控铁律 · 先备小号）：所有 OneBot 工具都属于非官方客户端，存在腾讯风控风险。请务必准备专用「情报员小号」登录并加入待监控的群，绝不要登录主号；小号不要开自动加群、自动回复或频繁群发。主号收日报请用小号加主号好友后走「QQ 推送通道」单向私聊。',
          '第二步（安装并开启 OneBot 11 HTTP 服务端 · 端口 3010）：选择以下任一实现安装并用小号扫码登录——注意工作台采集与推送均只走 HTTP 协议（POST http://127.0.0.1:3010/<action>），不需要配置 ws_url / WebSocket（如客户端默认开着 3001 等 WebSocket 端口，可关闭，千万不要把 ws:// 地址填进工作台）：\n• NapCat：启动后打开控制台日志打印的 WebUI 地址（常见 http://127.0.0.1:6099/webui）→ 左侧「网络配置」→「新建」→ 选「HTTP 服务器」→ 名称填 bureau、开启启用、主机必须填 127.0.0.1（严禁 0.0.0.0）、端口填 3010、消息格式选 array、关闭 CORS 与 WebSocket、在 Token 框填入你生成的强随机串并保存。\n• LLOneBot / LuckyLilliaBot：按官方仓库安装（需对应版 QQ 或 Node.js 24+）并登录小号 → 在设置页 / WebUI 的「OneBot 11 / 网络配置」开启「HTTP 服务」、监听 127.0.0.1、端口 3010、消息格式 array、填入自定义 Token（或 access_token）并保存。\n• Lagrange（Lagrange.OneBot）：解压官方 Release 首次运行生成 appsettings.json 并扫码登录 → 编辑 appsettings.json 中的 Implementations 数组，配置 "Type": "Http"、"Host": "127.0.0.1"、"Port": 3010、"AccessToken": "YOUR_ONEBOT_TOKEN" 后重启。',
          '第三步（精确查找 Token / access_token 并确保双向一致）：强烈建议自己生成 32 位随机串（见下方 PowerShell 命令）并两边填入完全相同的字符串。注意：NapCat 控制台打印的「WebUI 登录 Token」仅用于登录网页后台，不是 OneBot 接口 Token！真正要核对的位置：\n• NapCat 图形界面：WebUI →「网络配置」→ 点开端口 3010 的 HTTP 服务器卡片 → 复制里面的 Token。\n• NapCat 配置文件：打开 NapCat 目录下的 config/onebot11_<小号QQ号>.json，查找 network.httpServers 中 port 为 3010 那一项的 "token" 字段（可对照本仓库 scripts/tools/onebot-config-template.json）。\n• LLOneBot / Lagrange：分别在插件配置（config_<小号QQ号>.json）的 token / access_token 或 appsettings.json 的 Http 节点 AccessToken 字段查看。',
          '第四步（可选 · 开启实时事件上报）：不开也能按定时窗口拉取历史消息；想让新消息实时流入大屏，可在 OneBot 服务端「网络配置」再新建一个「HTTP 客户端（HTTP 上报 / HttpPost）」：URL 填 http://127.0.0.1:8765/api/ingest/onebot，消息格式 array，关闭「上报自身消息」，Token（Lagrange 叫 Secret）填与上面完全相同的 Token。工作台只接受本机上报且直接丢弃非白名单群消息。',
          '第五步（填写工作台表单并测试）：进入「情报源 → QQ」，选适配器「OneBot 11（QQ） (qq.onebot)」，填入 http://127.0.0.1:3010 和刚才核对一致的 Token（不要多带空格），打开右上角「启用」→「保存配置」→「测试连接」，看到「已连接 OneBot 11 服务端，登录账号 xxx」后点「刷新群列表」勾选白名单。',
        ],
        table: {
          title: 'qq.onebot（OneBot 11）表单逐项填法',
          headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
          rows: [
            ['OneBot HTTP 地址 (base_url)', 'http://127.0.0.1:3010', '填写 OneBot 11 HTTP 服务端地址（本项目约定 3010 端口，必须是 http://，不要填 ws:// WebSocket 地址）'],
            ['Token (token)', '强烈建议填写（密钥）', '必须与 NapCat WebUI「网络配置 → HTTP 服务器」/ config/onebot11_<qq>.json 的 token（或 LLOneBot/Lagrange 的 access_token/AccessToken）完全一致！工作台以 Authorization: Bearer <token> 鉴权'],
            ['上报签名密钥 (report_secret)', '留空（复用上方 Token）', '如果「HTTP 上报客户端」与「HTTP 服务端」用的是同一个 Token，这里留空即可（自动复用 Token 校验 X-Signature: sha1=...）；仅当两边刻意设了不同密钥时才单独填'],
            ['每页条数 (page_size)', '50', '回溯群历史消息（get_group_msg_history）每次请求条数，范围 10~200，一般保持 50'],
          ],
        },
        snippets: [
          {
            title: '1) 生成随机 Token 命令（PowerShell / macOS·Linux）',
            code: "# Windows PowerShell\n[guid]::NewGuid().ToString('N')\n\n# macOS / Linux\nuuidgen | tr -d '-' | tr 'A-Z' 'a-z'",
          },
          {
            title: '2) NapCat config/onebot11_<小号QQ号>.json 关键片段示例（对照 scripts/tools/onebot-config-template.json）',
            code: '{\n  "network": {\n    "httpServers": [\n      {\n        "name": "bureau",\n        "enable": true,\n        "host": "127.0.0.1",\n        "port": 3010,\n        "enableCors": false,\n        "enableWebsocket": false,\n        "messagePostFormat": "array",\n        "token": "YOUR_ONEBOT_TOKEN"\n      }\n    ],\n    "httpClients": [\n      {\n        "name": "bureau-ingest",\n        "enable": false,\n        "url": "http://127.0.0.1:8765/api/ingest/onebot",\n        "messagePostFormat": "array",\n        "reportSelfMessage": false,\n        "token": "YOUR_ONEBOT_TOKEN"\n      }\n    ]\n  }\n}',
          },
        ],
        callouts: [
          {
            kind: 'warn',
            title: '安全红线与 401 / 403 高频排错',
            text: '1) 服务端主机必须监听 127.0.0.1，严禁填 0.0.0.0，否则同一局域网设备都能操控你的 QQ；2) 点「测试连接」报 HTTP 401/403「服务端拒绝访问：token 不正确」或 retcode 1403 时，请对照 config/onebot11_<qq>.json 里的 httpServers[].token（而非 WebUI 登录密码），重新复制并确认无首尾空格后点「保存配置」再测。',
          },
        ],
        links: [
          { label: '前往配置 QQ 情报源', to: '/sources', icon: 'qq', primary: true },
          { label: '去配置 QQ 私聊推送', to: '/channels', icon: 'channels' },
        ],
      },
      {
        id: 'src-wecom',
        title: '企业微信接入（wecom.archive_import）保姆级配置',
        shortLabel: '企业微信',
        icon: 'wecom',
        badge: '零逆向合规',
        summary: '企业微信采用洁净室合规归档导入模式：绝不扫描企微进程内存或提取密钥，仅只读解析你合法持有的企业微信「会话内容存档」本地导出目录（JSON / JSONL）或标准聊天导出文件。',
        steps: [
          '准备合规导出文件：在企业微信管理后台开通「会话内容存档」并通过官方合规归档服务将解密后的聊天记录落盘为 JSON / JSONL（标准字段如 msgid、msgtime、roomid、roomname、from、msgtype、text.content 等），或整理为 ChatLab / WDA / CSV / TXT 导出文件。',
          '整理本地归档目录：新建一个专门的本地文件夹（例如 D:\\Archive\\WeComExports），或直接使用项目默认目录 data\\inbox\\wecom\\。重要：将导出文件直接放在该目录的「顶层」，不要再套多层子文件夹！',
          '查找并复制 archive_dir 路径：在 Windows 文件资源管理器进入该文件夹 → 点击顶部地址栏全选复制完整路径（或按住 Shift 右键文件夹选「复制文件地址」并去掉两端双引号）。',
          '填写工作台表单：进入「情报源 → 企业微信」，选择适配器「企业微信合规归档导入 (wecom.archive_import)」，将路径粘贴到「企微合规归档目录 (archive_dir)」（想用默认 data/inbox/wecom/ 直接留空即可），打开右上角「启用」→「保存配置」。',
          '测试与识别群聊：点「测试连接」看到「企微合规归档目录就绪（共 N 个归档文件）」后，点下方「刷新群列表」，系统会按每条消息的 roomid 自动拆分成各个企业微信群，勾选白名单（涉密项目群开启「涉密 NDA」）。',
        ],
        table: {
          title: 'wecom.archive_import 表单逐项填法',
          headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
          rows: [
            ['企微合规归档目录 (archive_dir)', '留空（默认 data/inbox/wecom/）', '填写存放企微会话存档文件的本机目录绝对路径（如 D:\\Archive\\WeComExports），支持环境变量与 ~；只读扫描目录顶层，不修改源文件'],
            ['企业 ID（可选） (corp_id)', '留空', '仅用于标注来源归属，不填完全不影响采集；如需填写，在「企业微信管理后台 → 我的企业 → 企业信息」页面最底部复制（形如 wwxxxxxxxxxxxxxxxx）'],
            ['归档校验 Token（可选） (archive_token)', '留空（密钥）', '可选的本地归档清单校验令牌，仅隔离保存在 config/secrets.yaml；常规本地目录解析留空即可'],
          ],
        },
        callout: {
          kind: 'info',
          title: '目录结构与支持格式要求',
          text: '1) 仅扫描 archive_dir 顶层文件（不递归子目录），自动跳过以 "." 或 "~$" 开头的隐藏/临时文件；2) 支持扩展名：.json、.jsonl、.csv、.tsv、.txt、.zip；3) JSON 支持消息数组 [...]、{"chatdata": [...]}、{"messages": [...]}、单条对象以及逐行 JSONL，自动忽略 action="switch" 切换事件；若记录不含 roomid，系统会以文件名（去后缀）作为群名归类。',
        },
        links: [
          { label: '前往配置企业微信', to: '/sources', icon: 'wecom', primary: true },
        ],
      },
      {
        id: 'src-dingtalk',
        title: '钉钉接入（dingtalk.dws_cli）保姆级配置',
        shortLabel: '钉钉',
        icon: 'dingtalk',
        badge: '官方 DWS 只读',
        summary: '通过钉钉官方 DWS CLI（dws）纯只读采集你所在的钉钉群列表与消息。工作台仅执行三条官方只读查询命令，绝不抢认证锁、绝不执行任何发消息或写操作。',
        steps: [
          '安装官方 dws CLI：从钉钉开放平台 / 官方渠道安装 dws CLI 并确保可执行文件所在目录已加入系统或用户 PATH。',
          '终端扫码授权登录：打开 PowerShell 或终端，运行 dws auth login，按屏幕指引使用钉钉扫码完成个人授权。',
          '验证只读状态与获取 cli_path / profile：运行 dws auth status --readonly --format json 确认返回已登录；如需填绝对路径，运行 (Get-Command dws).Source（或 where.exe dws）查真实路径；如账号加入多个钉钉组织，运行 dws profile list（或查看 auth status 输出）确认目标组织 profile 名称。',
          '填写工作台表单：进入「情报源 → 钉钉」，选择适配器「钉钉官方 dws CLI（只读） (dingtalk.dws_cli)」，按需填写 cli_path 与 profile（已加 PATH 且单组织时两项均可留空），打开右上角「启用」→「保存配置」。',
          '测试与勾选白名单：点「测试连接」看到「dws CLI 只读通道可用」，再点下方「刷新群列表」（底层调用 dws chat +chat-list --types group），把需要汇总的钉钉群加入白名单。',
        ],
        table: {
          title: 'dingtalk.dws_cli 表单逐项填法',
          headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
          rows: [
            ['dws 命令路径 (cli_path)', '留空（自动从 PATH 查找）', '已加入系统 PATH 时留空即可；未加入 PATH 或要固定版本时，在 PowerShell 跑 (Get-Command dws).Source 或 where.exe dws（macOS/Linux 用 which dws），把完整路径如 C:\\Tools\\dws\\dws.exe 粘贴进来'],
            ['组织 Profile (profile)', '留空（使用默认组织）', '单组织留空即可；多组织环境下填具体 profile 名（如 corp_work），工作台会在每次命令前自动追加 --profile <profile>。可用 dws profile list 或 dws auth status --readonly 查看'],
            ['单次命令超时（秒） (timeout_sec)', '60', '默认 60 秒；群内消息量很大、跨多天补采时可适当调大到 120'],
          ],
        },
        snippets: [
          {
            title: '钉钉 dws 登录、路径与多组织 profile 速查命令',
            code: '# 1. 扫码登录授权\ndws auth login\n\n# 2. 只读验证登录状态（与工作台体检完全一致）\ndws auth status --readonly --format json\n\n# 3. 查询 dws 可执行文件绝对路径（cli_path）\n(Get-Command dws).Source\n\n# 4. 多组织环境查看已配置的组织 profile 列表\ndws profile list',
          },
        ],
        callout: {
          kind: 'info',
          title: '关于钉钉只读采集与推送边界',
          text: '工作台对钉钉严格执行洁净室只读（仅调用 auth status --readonly、chat +chat-list、chat +chat-messages），目前不支持通过 dws 向钉钉群自动发消息。如需把日报分享到钉钉，可在「情报档案」导出 Markdown / HTML / Word，或配合邮箱/飞书通道同步。',
        },
        links: [
          { label: '前往配置钉钉情报源', to: '/sources', icon: 'dingtalk', primary: true },
        ],
      },
      {
        id: 'src-whitelist-nda',
        title: '文件导入、链接增强、白名单与涉密 NDA 四闸隔离',
        shortLabel: '导入与 NDA',
        icon: 'shield',
        badge: '隐私红线',
        summary: '不想折腾任何第三方工具也可直接拖拽导入；只有勾选「白名单」的群会被采集入库，签约/内部机密群可一键加锁执行四闸物理级隔离。',
        bullets: [
          '零门槛文件 / 文本导入：在「情报源」页右侧「导入聊天记录」卡片，支持拖入最大 50 MB 的 .json / .jsonl / .csv / .tsv / .txt / .html / .zip 文件或直接粘贴三行格式聊天文本，导入时即可勾选「标记为涉密签约群（NDA）」；大文件（最大 300 MB）也可放入 data/inbox/<平台>/ 目录并选「导入聊天记录文件 (<平台>.file_import)」自动消费（重复导入自动按文件哈希去重，进度记在 .processed.json）。',
          '白名单与群权重：点「刷新群列表」后，仅打开「白名单」开关的群才会被采集和存储；可拖动「权重」滑块（0.0~3.0，默认 1.0）抬高核心干货群评分，并可打标签、批量勾选「加入白名单 / 移出白名单」。',
          '涉密 NDA 四闸物理级隔离：打开群的「涉密 NDA」开关后，该群的历史消息、热词、FTS5 公开检索、SSE 实时流、Word 导出与公开网盘流均强制隔离，公开渠道 0 混入，独立生成带红锁水印的涉密内参。',
          '隐私脱敏层：前往「系统 → 隐私」勾选手机号、邮箱、身份证号、银行卡号、微信号打码规则并在右侧实时预览，所有文本发往云端模型前必经此层脱敏。',
          '外部链接自动监测增强：群消息中出现的 GitHub、X/推特、公众号、B站/YouTube、网盘链接（含上下文提取码）与普通网页会自动分类并抓取元数据（24 小时缓存）；开启「专题与联网研究」后还会对重点专题自动补充最新公开网页资料。',
        ],
        links: [
          { label: '管理白名单与 NDA', to: '/sources', icon: 'shield', primary: true },
          { label: '测试隐私脱敏规则', to: '/system', icon: 'lock' },
        ],
      },
    ],
  },

  // ===========================================================================
  // 03 · 调度中心与手动补采（72h 不走游标）指南
  // ===========================================================================
  {
    id: 'schedules',
    num: '03',
    code: 'SCHEDULER · MANUAL RUN',
    title: '调度中心与 72 小时手动补采指南',
    subtitle: '手动补采指定时间窗（不走游标）、Cron 定时任务、仅预览模式、关机补跑与开机自启',
    icon: 'schedules',
    accent: 'var(--violet)',
    links: [
      { label: '打开调度中心', to: '/schedules', icon: 'schedules', primary: true },
      { label: '前往作战大屏', to: '/', icon: 'screen' },
    ],
    topics: [
      {
        id: 'sch-manual-window',
        title: '手动补采 / 指定时间窗运行（如 72 小时，不走游标）',
        shortLabel: '72h 手动补采',
        icon: 'play',
        badge: '补采必看',
        summary: '当微信解密恢复、飞书重新授权恢复、刚新加白名单群或改完兴趣画像想重跑近几天消息时，使用「手动补采 / 指定窗口运行」可强制跳过群游标，完整重拉指定小时数（1~744 小时）内的全部消息。',
        steps: [
          '打开弹窗（两个官方 UI 入口任选其一）：\n• 入口一（作战大屏 /）：看屏幕右上角「立即出报」主按钮，点击紧挨其右侧的拼接副按钮「补采 ▾」（悬停提示：手动补采 / 指定回溯窗口（默认 72 小时，不走游标））。\n• 入口二（调度中心 /schedules）：点击页面顶部工具栏「新建任务」左侧的「手动补采 / 指定窗口」按钮。',
          '选择采集窗口：弹窗默认已为你预选「近 72 小时（推荐补采）」；也可一键切换「自上次运行 / 近 24 小时 / 近 48 小时 / 近 72 小时 / 近 7 天 / 自定义」。选中任一固定窗口后，可在下方「回溯小时数」输入框填入 1~744 之间的任意整数（最大回溯 31 天）。',
          '限定平台范围（可选）：默认「全部已启用平台」；如果你只想单独补采刚恢复的微信群，点亮「微信」胶囊即可只拉微信白名单群，不影响其他平台（标有「未启用」的平台仅读取本地已入库消息）。',
          '决定是否仅预览：如果只想补采入库并在工作台内审阅成稿、暂时不想给飞书群/邮箱发通知，打开「仅预览（不推送外发通道）」开关。',
          '核对并启动：确认底部蓝色摘要条（例如「回溯近 72 小时（固定窗口，不走游标） · 微信 · 正式出报并按启用通道投递」），点击右下角「开始手动运行」即可。',
        ],
        callout: {
          kind: 'ok',
          title: '为什么手动补采「不走游标」也不会产生重复消息？',
          text: '定时任务采集时会从上次的群游标位置增量续拉；而手动触发运行（trigger=manual）在后端采集阶段会强制忽略群增量游标（use_cursor=false），按你选定的完整时间窗向平台重新拉取。数据库会按每条消息的原生 ID 自动去重跳过已入库记录，既补齐漏采时段与附件元数据，又绝不会造成重复情报。同一时间只允许运行一条流水线，若大屏正在运行请先等其结束或点运行中的按钮取消。',
        },
        links: [
          { label: '去调度中心点「手动补采」', to: '/schedules', icon: 'play', primary: true },
          { label: '去大屏右上角点「补采」', to: '/', icon: 'screen' },
        ],
      },
      {
        id: 'sch-cron',
        title: '定时出报频率、Cron 表达式与无人值守开机自启',
        shortLabel: 'Cron 与自启',
        icon: 'schedules',
        summary: '调度中心默认内置一条每日 08:00 的晨报任务，可按需修改或点击「新建任务」创建早报、晚报、周报等多条独立任务。系统统一按 Asia/Shanghai（东八区）时区触发，并实时翻译成人话与接下来 3 次运行时间。',
        table: {
          headers: ['常见场景', '标准 5 位 Cron', '说明'],
          rows: [
            ['每天早上 8 点出晨报', '0 8 * * *', '最推荐：配合「自上次运行」汇总过去 24 小时全部白名单群精华'],
            ['工作日早晚各一次', '0 9,19 * * 1-5', '周一至周五上午 9 点与傍晚 7 点各出报一次'],
            ['每 6 小时滚动简报', '0 */6 * * *', '适合高频热点群，配合「自上次运行」窗口去重'],
            ['每周日晚 9 点周报', '0 21 * * 0', '配合定时任务的「固定小时 168」生成一周深度复盘'],
          ],
        },
        snippets: [
          {
            title: '开启 / 取消 Windows 开机无人值守常驻（PowerShell）',
            code: '# 安装开机自启（每天准点自动出报，无需一直开着浏览器）\npowershell -ExecutionPolicy Bypass -File scripts\\install-autostart.ps1\n\n# 取消开机自启\npowershell -ExecutionPolicy Bypass -File scripts\\uninstall-autostart.ps1',
          },
        ],
        callouts: [
          {
            kind: 'info',
            title: 'Cron 填写防错提示',
            text: '标准 5 位格式为「分 时 日 月 周」。注意「日」和「周」不能同时限定（同时填非 * 值会被拒绝保存），其中周日为 0 或 7、周一为 1。',
          },
          {
            kind: 'warn',
            title: '普通双击启动与开机自启的区别',
            text: '普通双击「启动情报局.bat」时，关掉全部浏览器标签约 20 秒后后台服务会自动退出。如需电脑开机后无人值守准点跑定时任务，请运行上方 install-autostart.ps1（macOS 运行 scripts/install-autostart-mac.sh）。',
          },
        ],
      },
      {
        id: 'sch-window',
        title: '定时任务采集窗口、仅预览、关机补跑与运行历史排错',
        shortLabel: '窗口与历史',
        icon: 'pulse',
        summary: '每个定时任务卡片均可独立配置时间窗、平台/群范围、头条数与推送通道，并可在页面底部查看 12 阶段运行详情。',
        bullets: [
          '自上次运行（since_last，推荐）：自动从上次成功运行的结束时间无缝衔接至当前时刻（最多回溯 72 小时，首次运行默认取 24 小时），不漏消息也不重复统计。',
          '固定小时（fixed_hours，定时任务支持 1~168 小时）：强制回溯最近 N 小时，适合做每周 168 小时周报或固定 48 小时滚动汇总。',
          '平台范围 / 只选部分群 / 头条数 TOP N：可勾选特定平台或打开「只选部分群」为某条业务线建专属任务；TOP N 控制首页头条条数（任务卡片支持 1~10）。',
          '仅预览（不投递）（dry_run）：打开后完整执行采集、清洗、分析与本地归档，但绝不发往外部推送通道，最适合调模型和提示词时零打扰验收。',
          '任务卡片「立即运行」与关机补跑：点任务卡片右下角「立即运行」会按该任务自己的配置手工触发一次（同样不走群游标）；若电脑关机错过定时点，下次启动工作台时（36 小时内）会自动补跑一次（catchup）。',
          '运行历史抽屉排错：点击底部「运行历史」表格中任意一行，右侧会滑出详情抽屉，逐一展示 12 个阶段的耗时、Token、费用与告警日志，定位失败原因后直接重跑。',
        ],
      },
    ],
  },

  // ===========================================================================
  // 04 · 十大推送通道保姆级逐项配置指南
  // ===========================================================================
  {
    id: 'channels',
    num: '04',
    code: 'DELIVERY · 10 CHANNELS',
    title: '十大推送通道保姆级配置指南',
    subtitle: '代码真实支持的全部 10 种推送通道：逐项表单字段、密钥/Token/ID/授权码查法与限流说明',
    icon: 'channels',
    accent: 'var(--amber)',
    links: [
      { label: '打开推送通道页', to: '/channels', icon: 'channels', primary: true },
      { label: '在调度中绑定通道', to: '/schedules', icon: 'schedules' },
    ],
    topics: [
      {
        id: 'ch-matrix',
        title: '10 大真实支持推送通道总览与推荐组合',
        shortLabel: '总览对比',
        icon: 'channels',
        badge: '支持多通道并行',
        summary: '一份日报可同时投递到多个通道，单个通道失败不影响其他通道；所有通道均内置自动分段、网络重试、幂等防重复发送，密钥统一加密存放在本机 config/secrets.yaml（界面仅显示末 4 位掩码）。',
        table: {
          headers: ['通道类型 (kind)', '推荐用途', '核心特点与投递顺序'],
          rows: [
            ['飞书文档 / 知识库 (feishu_doc)', '完整长文阅读与知识沉淀', '投递优先级最高！先生成当天总览页与各篇专题子文档，再自动把直达链接注入其他通道摘要'],
            ['飞书群机器人 Webhook (feishu_webhook)', '飞书群卡片每日播报', '无需应用权限，支持签名校验或关键词，超 20 KB 自动拆多张交互卡片'],
            ['飞书应用机器人 (feishu_app)', '飞书私聊个人或发指定群', '复用 lark-cli 机器人身份，支持 open_id (ou_) / chat_id (oc_)，末尾自动附飞书知识库直达链接'],
            ['企业微信群机器人 (wecom_webhook)', '企微群团队同步', '支持 markdown_v2 列表/表格，超 4096 字节自动分段，每分钟限 20 条'],
            ['Server酱 (serverchan)', '微信个人轻量提醒', '自动识别 Turbo (SCT) 与 Server酱³ (sctp)；Turbo 免费版每日 5 条'],
            ['PushPlus 推送加 (pushplus)', '微信个人/群组高频提醒', '需实名认证，微信渠道每日 200 次，支持扩展至企微/邮箱/Webhook 等多子渠道'],
            ['WxPusher (wxpusher)', '极简单人或多人主题订阅', '极简模式扫码拿 SPT_ 即可用；标准模式支持 appToken + UID / Topic 群发'],
            ['QQ OneBot 11 (qq_onebot)', 'QQ 小号私聊主号或推群', '复用 QQ 采集器的 OneBot 11 服务；私聊需互加好友，每段 ≤1500 字最多 6 段'],
            ['邮箱 SMTP (email_smtp)', '正式归档与多人抄送', '默认适配 QQ 邮箱 465 SSL（用授权码非密码）；HTML 正文 + 完整版 .md 附件'],
            ['本地归档 (local_archive)', '永不丢失的本地兜底', '始终内置且无需配置，每份报告自动写入 data/reports/<日期>/<id>.{md,html,json}'],
          ],
        },
        callout: {
          kind: 'info',
          title: '关于钉钉通知边界说明',
          text: '当前版本的推送通道注册表真实支持上述 10 个通道，暂未内置钉钉群机器人推送。如需在钉钉查看日报，可在「情报档案」导出 Markdown / HTML / Word 分享，或用邮箱 / 飞书同步。',
        },
      },
      {
        id: 'ch-feishu',
        title: '飞书三通道保姆级配置（知识库文档 / 群 Webhook / 应用机器人）',
        shortLabel: '飞书三通道',
        icon: 'feishu',
        badge: '最推荐组合',
        summary: '飞书用户最推荐「飞书文档 / 知识库 + 飞书应用机器人（或群 Webhook）」双通道组合：先自动落盘知识库树，再把直达链接推到聊天窗口。',
        tables: [
          {
            title: '1) 飞书文档 / 知识库 (feishu_doc) — 前置：lark-cli auth login --domain im,docs,wiki',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['写入方式 (mode)', 'wiki（知识库树）', '推荐保持「知识库树（每天一页总览，每篇专题一篇子文档，自动插图最多 6 张）」；如只想生成整篇单文档选「单篇文档 (single)」'],
              ['创建身份 (identity)', 'user（用户身份）', '强烈推荐「用户身份」（文档归你所有，且可自动创建「情报局知识库」空间）；选「机器人身份 (bot)」时必须手填 space_id 且把应用加为空间编辑成员'],
              ['知识空间 ID（知识库模式） (space_id)', '留空（自动建/找空间）', '留空会自动查找或新建「情报局知识库」（并缓存在 data/cache/feishu_wiki.json）。想指定已有空间时填纯数字 ID（或用户身份填 my_library）；查法：终端跑 lark-cli wiki +space-list --as user，或看飞书知识库空间设置页网址中的数字'],
              ['「每日风向标」节点（知识库模式） (parent_node)', '留空（自动建/复用节点）', '想挂载到某个已有知识库页面下时，直接复制该页面网址（https://xxx.feishu.cn/wiki/wikcnxxxxxxxx）或 node_token 粘贴即可（填此项后可不填 space_id）'],
              ['父文件夹 / 知识库节点 token（单篇模式） (parent_token)', '留空', '仅「单篇文档」模式生效。放云盘文件夹：打开目标飞书云盘文件夹，复制网址 /drive/folder/fldcnxxxxxxxx 末尾的 folder_token（fldcn...）；放知识库：填目标节点 token。与下一项二选一，不可同时填'],
              ['父节点位置（单篇模式） (parent_position)', '留空', '仅「单篇文档」模式生效，可填如 my_library（与上一项 parent_token 二选一）'],
              ['飞书网页地址（可选） (base_url)', '留空（自动识别）', '形如 https://your-org.feishu.cn，用于拼接知识库链接；一般留空会自动从飞书返回值学习'],
              ['lark-cli 路径 (cli_path)', '留空（自动查找）', '留空自动复用已安装的 lark-cli'],
            ],
          },
          {
            title: '2) 飞书群机器人 Webhook (feishu_webhook) — 无需应用权限',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['Webhook 地址 (webhook_url)', '必填（密钥）', '打开目标飞书群 → 群设置 →「群机器人」→「添加机器人」→「自定义机器人」→ 复制完整 Webhook（https://open.feishu.cn/open-apis/bot/v2/hook/YOUR_HOOK_ID）'],
              ['签名密钥 (sign_secret)', '可选（密钥）', '在机器人「安全设置」勾选「签名校验」并复制密钥粘贴（最推荐）。若改用「自定义关键词」校验，请留空此栏并在飞书侧添加关键词「情报局」（否则报错 19024）'],
              ['卡片标题颜色 (header_color)', 'blue（蓝）', '可选蓝/浅蓝/青/绿/橙/红/紫/灰，影响飞书卡片顶部色条'],
            ],
          },
          {
            title: '3) 飞书应用机器人 (feishu_app) — 私聊个人或发群',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['发送到 (target_type)', 'user_id（私聊某人）', '选「私聊某人（open_id，ou_ 开头）」或「群聊（chat_id，oc_ 开头）」'],
              ['接收方 ID (target_id)', '必填', '私聊填 ou_xxxxxxxx：终端跑 lark-cli auth status 查看 user.openId（确认你在飞书开发者后台应用的「可用范围」内）；群聊填 oc_xxxxxxxx：跑 lark-cli im +chat-search --query 群名 或在「情报源 → 飞书群列表」复制（机器人必须先被拉入该群）'],
              ['lark-cli 路径 (cli_path)', '留空（自动查找）', '留空自动查找'],
            ],
          },
        ],
        callout: {
          kind: 'warn',
          title: '飞书常见错误码速查',
          text: 'Webhook 报 19021 = 签名密钥填错或本机系统时间偏差超 1 小时；19024 = 关键词校验未添加「情报局」；11232 = 限流（单机器人 100 次/分、5 次/秒）。应用机器人报 not in chat = 未把机器人拉进群或接收人不在应用可用范围内。知识库树若一年后报 131003（单节点子页上限），在 parent_node 换一个新父节点即可。',
        },
        links: [
          { label: '去新增飞书通道', to: '/channels', icon: 'feishu', primary: true },
        ],
      },
      {
        id: 'ch-wechat-wecom',
        title: '企业微信与微信个人提醒通道（企微 / Server酱 / PushPlus / WxPusher）',
        shortLabel: '企微与微信提醒',
        icon: 'wecom',
        summary: '团队协作推荐企业微信群机器人；想在个人微信里收到每日推送提醒，在 Server酱、PushPlus、WxPusher 中任选其一即可。',
        tables: [
          {
            title: '1) 企业微信群机器人 (wecom_webhook) — 每分钟限 20 条，单段 4096 字节自动分段',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['Webhook 地址或 key (webhook)', '必填（密钥）', '打开企业微信群 → 右上角「…」→「消息推送（群机器人）」→「添加」→ 复制完整 Webhook（https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=YOUR_KEY），也支持只粘贴 key= 后面的那串字符'],
              ['消息格式 (msgtype)', 'markdown_v2', '推荐保持「markdown_v2（支持列表、表格与链接）」；如旧版客户端渲染异常可切「markdown」'],
            ],
          },
          {
            title: '2) Server酱 (serverchan) — Turbo 免费版每日 5 条 / Server酱³ App 自动识别',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['SendKey (sendkey)', '必填（密钥）', 'Turbo 版访问 sct.ftqq.com 微信扫码登录 →「SendKey」页复制（SCT 开头，如 SCTxxxxxxxx）；Server酱³ 访问 sc3.ft07.com 复制（sctp 开头，如 sctp123tXXXX），工作台自动识别接口地址与双换行规则'],
              ['消息通道（仅 Turbo） (channel)', '留空（官网默认）', 'Turbo 版多通道用竖线分隔如 9|66；使用 Server酱³ 时自动忽略'],
              ['标签（仅 Server酱³） (tags)', '情报局', 'Server酱³ 消息标签，多个用竖线分隔'],
            ],
          },
          {
            title: '3) PushPlus 推送加 (pushplus) — 需先实名认证，微信每日 200 次',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['Token (token)', '必填（密钥）', '访问 www.pushplus.plus 微信扫码登录 → 先完成「实名认证」（未实名报 905 拒发）→ 在「一对一推送」或个人中心复制用户 Token'],
              ['群组编码 (topic)', '留空（仅推给自己）', '一对多群发时，在官网「一对多推送」创建群组后填入群组编码'],
              ['发送渠道 (channel)', 'wechat（微信公众号）', '默认微信公众号；另可选 webhook、cp（企微应用）、mail、app、extension、clawbot、qq'],
              ['渠道配置编码 (option)', '留空', '仅选 webhook / 企微 / 邮箱等自定义渠道时，在 PushPlus 官网「个人中心 → 渠道配置」新增后复制编码填入'],
            ],
          },
          {
            title: '4) WxPusher (wxpusher) — 极简 SPT 扫码即用，标准模式支持多人订阅',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['推送方式 (mode)', 'spt（极简推送）', '只推给自己选「极简推送（SPT，最简单）」；多人或主题订阅选「标准推送（appToken + UID / Topic）」'],
              ['SPT (spt)', '极简模式必填（密钥）', '访问 wxpusher.zjiecode.com/docs/ 微信扫描「获取 SPT」二维码获得（SPT_ 开头）；多个用逗号分隔，最多 10 个'],
              ['appToken (app_token)', '标准模式必填（密钥）', '登录 wxpusher.zjiecode.com/admin 创建应用后复制（AT_ 开头）'],
              ['UID 列表 (uids)', '标准模式可选', '接收人关注应用后获取的 UID_xxx，逗号或换行分隔（与 Topic ID 至少填一项）'],
              ['Topic ID 列表 (topic_ids)', '标准模式可选', '群发主题纯数字 ID，如 123,456（最多 5 个）'],
            ],
          },
        ],
        callout: {
          kind: 'warn',
          title: '微信个人通道限流提醒',
          text: 'Server酱 Turbo 免费版每天仅 5 条（报 429 需停 24 小时恢复）；PushPlus 每分钟限 5 次（工作台已内置 13 秒段间隔）、相同内容 1 小时限 3 条，报 900 说明当日触发限流请次日再试。',
        },
        links: [
          { label: '去新增微信 / 企微通道', to: '/channels', icon: 'channels', primary: true },
        ],
      },
      {
        id: 'ch-qq-email-local',
        title: 'QQ 推送、SMTP 邮箱与本地归档保姆级配置',
        shortLabel: 'QQ·邮箱·本地',
        icon: 'mail',
        summary: 'QQ 推送复用 OneBot 11 服务端，SMTP 邮箱支持主流邮箱并自动附带完整 .md 附件，本地归档作为兜底永久开启。',
        tables: [
          {
            title: '1) QQ（OneBot 11）(qq_onebot) — 纯文本每段 ≤1500 字、最多 6 段、间隔 1.5 秒',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['OneBot HTTP 地址 (base_url)', 'http://127.0.0.1:3010', '与第 02 节「情报源 → QQ」中配置的 OneBot 11 HTTP 地址完全相同'],
              ['Token (token)', '密钥（建议填写）', '与 OneBot 服务端「HTTP 服务端」中的 token / access_token 完全一致'],
              ['发送到 (target_type)', 'private（私聊）', '强烈推荐「私聊（小号私聊主号）」防刷屏风控；也可切「群聊 (group)」'],
              ['QQ 号 / 群号 (target_id)', '必填（纯数字）', '私聊填你的主号 QQ 号（如 100000001，前提：小号必须先与主号互为好友！）；群聊填目标群号（小号须在群内且未被禁言）'],
            ],
          },
          {
            title: '2) 邮箱（SMTP）(email_smtp) — 授权码非登录密码！默认附带完整版 .md 附件',
            headers: ['表单字段 (key)', '默认值', '怎么填 & 去哪里查'],
            rows: [
              ['SMTP 服务器 (smtp_host)', 'smtp.qq.com', 'QQ 邮箱填 smtp.qq.com；163 邮箱 smtp.163.com；126 邮箱 smtp.126.com；阿里企业邮 smtp.qiye.aliyun.com；Gmail 填 smtp.gmail.com'],
              ['端口 (smtp_port)', '465', 'SSL 加密固定填 465；STARTTLS 加密固定填 587（端口与加密方式不匹配会报 SSL 握手失败）'],
              ['加密方式 (security)', 'ssl（SSL 465）', '465 端口选「SSL（465）」；587 端口选「STARTTLS（587）」'],
              ['邮箱账号 (username)', '必填', '发件人的完整邮箱地址，如 yourname@example.com'],
              ['授权码 (password)', '必填（密钥）', '必须是邮箱开启 SMTP 后生成的「授权码 / 应用专用密码」，绝不是邮箱登录密码！QQ 邮箱获取路径：网页版 QQ 邮箱 → 设置 → 账号与安全 → 安全设置 → 开启「POP3/SMTP 或 IMAP/SMTP 服务」→ 按短信验证生成 16 位授权码'],
              ['收件人 (recipients)', '必填', '可填写多个收件人邮箱，用逗号或换行分隔'],
              ['发件人名称 (sender_name)', '情报局', '收件箱里显示的发件人昵称'],
              ['正文 (body)', 'summary（精简版）', '推荐保持「推送精简版（邮件客户端显示最稳）」；选「完整 HTML 报告」在部分客户端可能会丢失深色样式'],
              ['附带完整版 .md 附件 (attach_markdown)', '开启 (true)', '自动把完整版 UTF-8 Markdown 日报作为附件随邮件发出，方便归档与二次编辑'],
            ],
          },
          {
            title: '3) 本地归档 (local_archive) — 内置零配置兜底',
            headers: ['表单字段', '默认路径', '说明'],
            rows: [
              ['无需任何配置项', 'data/reports/<YYYY-MM-DD>/', '始终可用且受保护不可删，每次出报自动写入 <report_id>.md、.html、.json 三份完整档案'],
            ],
          },
        ],
        links: [
          { label: '去配置 QQ / 邮箱通道', to: '/channels', icon: 'mail', primary: true },
        ],
      },
      {
        id: 'ch-test',
        title: '测试推送、幂等防重、绑定调度与失败补发',
        shortLabel: '测试与补发',
        icon: 'beaker',
        summary: '新建通道后务必先「发送测试」验证实收，再在调度任务里点亮绑定；依托内置幂等保护，重发绝不重复轰炸。',
        steps: [
          '新建并保存通道：在「推送通道」页点右上角「新增通道」→ 选择类型 → 填名称与表单 → 点「保存」（密钥自动加密写入 config/secrets.yaml，后续编辑留空密钥框表示保持原值不变）。',
          '一键实测连通：点击该通道卡片上的「发送测试」按钮（每次点击都会真实发出一条测试消息），亲眼确认手机/群聊/邮箱收到测试消息。',
          '绑定到定时任务：前往「调度中心」，在目标任务的「推送通道」栏点亮要投递的通道胶囊并点击「保存」。',
          '幂等防重与按段补发：同一份报告已投递成功的段落会被幂等跳过；若部分段落因网络波动失败，前往「情报档案」打开该报告点击「重新投递」，系统只会补发失败的那几段。',
        ],
      },
    ],
  },

  // ===========================================================================
  // 05 · 智能体模型与本机独立 CLI 探测指南
  // ===========================================================================
  {
    id: 'agents',
    num: '05',
    code: 'AI AGENTS · LLM & CLI',
    title: '智能体模型与本机独立 CLI 配置指南',
    subtitle: '严格锁模（所选即所用）、OpenAI 兼容一键拉取模型、本机独立 codex / agy / claude CLI 探测与云端同意',
    icon: 'agents',
    accent: 'var(--cyan)',
    links: [
      { label: '打开智能体配置', to: '/agents', icon: 'agents', primary: true },
    ],
    topics: [
      {
        id: 'ag-strict',
        title: '严格锁模（所选即所用）与离线纯规则模式',
        shortLabel: '严格锁模',
        icon: 'agents',
        summary: '工作台全面采用「所选即所用」严格锁模策略：绝不私自更换模型或跨服务商乱跳，选免费跑免费、选付费跑付费。',
        steps: [
          '首次开箱默认使用「离线规则提取（offline）」：零费用、不发数据上云，按关键词、线索词和权重打分并忠实摘录原文。',
          '切换到 OpenAI 兼容接口或 Anthropic API 时：必须填写具体模型名（可点右侧「拉取列表」一键挑选）；切换服务商预设会自动同步默认地址并清空旧模型名防止串台。',
          '切换到本机独立 CLI（Codex / Claude Code / Antigravity）时：自动探测本机路径，所有云端接口与本机 CLI 均严格遵守「云端同意」开关，绝不留暗门。',
          '若老版本配置文件仍保留旧版「auto」选项，进入「智能体」页后会弹出黄色升级提示，只需点选任一具体提供方并保存即可。',
        ],
      },
      {
        id: 'ag-openai',
        title: 'OpenAI 兼容接口与「一键拉取模型列表」',
        shortLabel: 'OpenAI 兼容',
        icon: 'bolt',
        badge: '支持拉取模型',
        summary: '内置置顶本机 Magpie 号池与禾杨算力，同时兼容 DeepSeek、通义千问、Kimi、智谱 GLM、硅基流动、OpenRouter、本地 Ollama 及任意标准中转站。',
        steps: [
          '在「智能体 → 模型提供方」选择「OpenAI 兼容接口」，在「预设」下拉挑选服务商（如 Magpie http://127.0.0.1:3425/v1、禾杨算力 https://api.heyangai.com/v1、DeepSeek、OpenRouter 等；自定义网关选 custom 并填接口地址）。',
          '填写 API Key（本机 Magpie 与 Ollama 可留空；后续修改其他字段时密钥框留空表示保持原有密钥不变）。',
          '点击「拉取模型列表」按钮：后端自动请求 <base_url>/models（10 秒超时，回环地址自动绕过系统代理防劫持），成功后可用关键词搜索框、下拉菜单或快捷标签一键填入准确模型 ID，杜绝拼写错误。',
          '极简中转站兼容：如果目标网关关闭了 /models（报 HTTP 404），完全不影响使用——直接在上方「模型」输入框手打模型名即可。',
          '点击右下角「保存」，再点左下角「测试调用」看到绿色 ✓ 调用成功与延迟毫秒数即就绪。',
        ],
        callout: {
          kind: 'info',
          title: 'DeepSeek 用户必看：关闭思考模式',
          text: '使用 DeepSeek 官方预设时，保持「思考模式（仅 DeepSeek）」为「关闭（推荐）」。开启思考模式会让推理文本占用 max_tokens 输出额度，极易导致结构化 JSON 被截断。',
        },
      },
      {
        id: 'ag-cli',
        title: '本机独立 CLI（codex / agy / claude）探测与自定义路径配置',
        shortLabel: '本机独立 CLI',
        icon: 'terminal',
        badge: '免重启 PATH 探测',
        summary: '已在本机独立安装 Codex CLI、Antigravity CLI（agy）或 Claude Code CLI 的用户，可直接复用本机 CLI 订阅额度，无需另购 API Key。后端同时支持系统 PATH（含 Windows 注册表实时读取）与自定义绝对路径。',
        steps: [
          '推荐方式一（加入 PATH，免填路径）：将独立安装的 codex / agy / claude 所在目录加入系统或用户 PATH，并在表单中保持默认命令名（codex / agy / claude）。Windows 下后端会实时读取注册表最新用户/系统 PATH，刚装好或刚改完环境变量无需重启电脑或工作台即可被探测到，且会自动把 .cmd / .bat / .ps1 外壳解析为真实原生 .exe。',
          '推荐方式二（探测一键填入 / 手填自定义路径）：在「智能体 → 模型提供方」选中对应 CLI 后，下方「本机 CLI 自动探测」卡片会自动扫描并展示全部候选路径（附带来源徽章如「系统 PATH」「系统 PATH（注册表）」与版本号）。点击目标行的「一键填入」（或直接手动粘贴绝对路径如 C:\\Tools\\codex\\codex.exe），再点右下角「保存」。',
          '旧路径迁移一键修复：若你之前锁定过已卸载工具（如旧版工具链）里的旧绝对路径，探测卡片会自动显示橙色提示「当前命令栏中的旧路径已不存在」并出现「还原默认名」按钮——点击「还原默认名」或对新发现的独立 CLI 点击「一键填入」，再点「保存」即可恢复。',
          '验证连通与开启云端同意：先点「保存」，再点「测试调用」确认最小 JSON 往返成功；正式出报前务必打开右侧「云端同意」开关（本机 CLI 也会把脱敏后的文本送往对应云端模型）。若返回未登录，按提示在终端完成一次对应 CLI 登录即可。',
        ],
        table: {
          title: '三大本机 CLI 真实表单字段与安全隔离机制',
          headers: ['CLI 提供方', '表单字段与默认值', '探测优先级与沙盒安全机制'],
          rows: [
            ['Codex CLI (codex_cli)', 'codex 命令 (codex)、模型 (留空默认)、超时 (600s)、并发上限 (2)', '探测顺序：显式自定义路径 → 进程 PATH → Windows 注册表最新 PATH → npm/常见独立目录（自动解析原生 codex.exe）。以 --sandbox read-only --json 在空临时目录运行，提示词经 stdin 传入，默认 600s 超时并配 Fail-Closed 熔断保护'],
            ['Antigravity CLI (agy_cli)', 'agy 命令 (agy)、模型 (留空默认)、独立沙盒配置目录 (留空默认 data/tmp/agy_cli_sandbox)、超时 (180s)、并发上限 (2)', '同样支持进程 PATH / 注册表 PATH 与自定义路径探测。强制使用独立隔离沙盒承载配置与缓存，严禁把 sandbox_dir 指向用户主目录或全局 ~/.gemini/（触碰即拒绝执行，绝不污染日常登录态）'],
            ['Claude Code CLI (claude_code)', 'claude 命令 (claude)、模型 (留空默认)、超时 (180s)、并发上限 (2)、使用 --json-schema 约束输出 (开启)', '同样支持进程 PATH / 注册表 PATH / npm 全局目录探测（优先原生 claude.exe）。以 --no-session-persistence --tools "" --strict-mcp-config 纯文本模式运行'],
          ],
        },
        callout: {
          kind: 'warn',
          title: 'Antigravity CLI 独立沙盒红线',
          text: '请保持「独立沙盒配置目录 (sandbox_dir)」留空（自动落盘至 data/tmp/agy_cli_sandbox），或填写项目外的独立空目录；严禁填写 ~/.gemini 或用户主目录。如果测试调用提示沙盒未登录，请按报错提示在独立沙盒环境变量下完成一次独立登录，不会影响你的全局 ~/.gemini/。',
        },
      },
      {
        id: 'ag-guardrails',
        title: '云端同意开关、Token 护栏与成本上限',
        shortLabel: '预算与护栏',
        icon: 'shield',
        summary: '四道预算与隐私护栏，确保群聊数据可控、账单绝不失控：',
        bullets: [
          '云端同意（Cloud Consent）：默认关闭。打开后系统才允许把「白名单群 + 已脱敏」的文本发给云端 API、本机 CLI 和联网研究；随时一键关闭并立即退回离线规则。',
          '单次费用上限（元，默认 5 元）：按输入/输出单价估算，触顶后剩余对话块自动切离线规则收尾，设 0 表示不限。',
          '单轮 Token 护栏（默认 500,000）与单轮最长耗时（默认 1800 秒）：在「专题与联网研究」面板配置，防长尾大群导致耗时或 Token 暴涨。',
          '并发数（默认 3）与每次最多块数（默认 40）：根据模型 RPM 限速灵活调节，遇到 429 限流时适当将并发调低至 1~2。',
        ],
      },
    ],
  },

  // ===========================================================================
  // 06 · 专题联网研究、图片 OCR、系统维护与高频排错 FAQ
  // ===========================================================================
  {
    id: 'research-system',
    num: '06',
    code: 'RESEARCH · OCR · FAQ',
    title: '专题研究、图片 OCR、系统维护与排错 FAQ',
    subtitle: '跟随主模型研究、GitHub Token 创建、本地 OCR、备份与 14 大高频报错一键定位',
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
        shortLabel: '研究与 GitHub',
        icon: 'globe',
        badge: '已解绑 DeepSeek',
        summary: '专题联网研究默认走免费内置通用抓取（绝不暗自按次扣费），大模型默认跟随上方主模型 / CLI，也支持在面板底部自由覆盖指定其他模型或 CLI。',
        bullets: [
          '网页搜索引擎默认为「免费内置通用抓取」：完全免费，绝不会因主模型恰好选了 DeepSeek 而暗调付费搜索；只有主动选为「DeepSeek Search API（官方按次计费 $0.75/千次）」并填独立密钥时才会启用。',
          '研究大模型默认跟随上方主模型 / CLI，也可打开「高级覆盖：单独指定研究模型 / CLI」自由选用 OpenAI 兼容 / Anthropic / Codex / Claude Code / AGY。',
          'GitHub 链接补全原理：直接请求公开接口 api.github.com 获取仓库星数、主语言与简介；匿名每小时限 60 次，超限时自动回落抓取页面 og 标签。',
          '如何获取 GitHub Token（限额从 60 次/小时提升到 5000 次/小时）：打开 github.com/settings/personal-access-tokens/new（Fine-grained，推荐）选 Public Repositories (read-only) 且不勾任何写权限，复制 github_pat_YOUR_TOKEN；或打开 github.com/settings/tokens（Classic）生成时所有 Scope 全部不勾选，复制 ghp_YOUR_TOKEN，填入「智能体 → 专题与联网研究 → GitHub Token」保存即可。',
        ],
        links: [
          { label: '前往填写 GitHub Token', to: '/agents', icon: 'link', primary: true },
        ],
      },
      {
        id: 'rs-media-backup',
        title: '图片 OCR、群文档解析、系统体检与数据备份',
        shortLabel: 'OCR 与备份',
        icon: 'archive',
        summary: '群内干货截图与附件自动进入情报正文，同时所有核心数据集中存放在独立目录便于一键备份迁移。',
        bullets: [
          '图片文字识别（OCR）：默认采用 Windows 本机离线 OCR（零费用、不发图上云）；切换为「视觉模型」时默认跟随上方主模型 / CLI，也可自定义单独指定其他看图模型或 CLI（若主模型离线或不支持看图则自动回退 Windows OCR）。表情包会自动忽略。',
          '群文档提取：支持 PDF、Word (.docx)、Excel (.xlsx)、PPT (.pptx)、TXT、Markdown、CSV、HTML，自动提炼正文要点，超过体积上限（默认 20 MB）的文件仅记文件名不下载。',
          '系统体检（Doctor）：定期在「系统」页点「重新体检」，一站式核查 Python、依赖、数据库 FTS5、5 大平台健康状态、三大本机 CLI 路径、推送通道与端口状态。',
          '数据目录与安全备份：核心运行数据全在 data/（含 bureau.db 数据库、reports/ 报告、cache/ 缓存），非密钥配置在 config/settings.yaml，密钥在 config/secrets.yaml。升级程序前只需备份这三个位置，且绝不要把 secrets.yaml 或 data/ 发给别人或提交到公开仓库。',
        ],
      },
      {
        id: 'rs-faq',
        title: '常见报错一键排错 FAQ',
        shortLabel: '排错 FAQ',
        icon: 'alert',
        badge: '14 项速查',
        summary: '遇到采集、推送、CLI 或调度异常不用慌，按以下对照表 30 秒定位根因：',
        faqs: [
          {
            q: 'QQ 测试连接报 HTTP 401 / 403「服务端拒绝访问：token 不正确」或 retcode 1403？',
            a: '99% 是填错 Token 或混淆了「WebUI 登录密码」。请打开 NapCat WebUI →「网络配置」→ 点开端口 3010 的 HTTP 服务器条目（或直接查看 config/onebot11_<小号QQ号>.json 中的 network.httpServers[].token；Lagrange 看 appsettings.json 的 AccessToken），确认与工作台「情报源 → QQ → Token」完全一致且无首尾空格，保存后再测。',
            to: '/sources',
            toLabel: '核对 QQ Token',
          },
          {
            q: 'QQ 连不上 OneBot 11 服务端，或把 ws:// 地址填进去报错？',
            a: '工作台仅使用 OneBot 11 HTTP 协议，不走 WebSocket。请确认 OneBot 服务端已启动且小号在线、已启用「HTTP 服务器」并监听 127.0.0.1:3010，工作台「OneBot HTTP 地址」填 http://127.0.0.1:3010。',
            to: '/sources',
            toLabel: '检查 QQ 地址',
          },
          {
            q: '微信 WDA 提示实时内核过期（fixed expiration time / NativeCorePolicyError）怎么办？',
            a: '在「情报源 → 微信」保持「数据来源 = 自动」且开启「实时失效时自动解密快照兜底」。只要 WDA 运行在本机回环地址且已保存数据库密钥，采集时会自动调用 WDA 纯 Python 解密接口刷新快照并继续采集；若提示未找到有效密钥，回 WDA 重新点一次「获取密钥」和「解密数据库」。',
            to: '/sources',
            toLabel: '检查微信 WDA 设置',
          },
          {
            q: '飞书提示「用户授权已过期」或「缺少权限 im:chat:read / wiki」？',
            a: '直接双击项目根目录「飞书重新授权.bat」（macOS 用 .command）在浏览器确认即可，无需重启工作台；若同时用飞书知识库树推送，请在终端运行 lark-cli auth login --domain im,docs,wiki 补齐 wiki 权限。',
            to: '/sources',
            toLabel: '复检飞书连接',
          },
          {
            q: '钉钉提示「没有找到钉钉官方 dws 命令」或未登录？',
            a: '确认已安装官方 dws CLI 并在终端执行 dws auth login 完成扫码；若 dws 不在系统 PATH 中，在 PowerShell 运行 (Get-Command dws).Source 复制完整路径填入「情报源 → 钉钉 → dws 命令路径」保存再测。',
            to: '/sources',
            toLabel: '检查钉钉配置',
          },
          {
            q: '企业微信归档目录里放了文件，但「刷新群列表」查不到群？',
            a: 'wecom.archive_import 只扫描 archive_dir 顶层文件（不递归子文件夹），且仅识别 .json / .jsonl / .csv / .tsv / .txt / .zip。请把导出文件直接放到目录顶层，并确认路径无多余引号后点「测试连接」看识别到的文件数。',
            to: '/sources',
            toLabel: '检查企微目录',
          },
          {
            q: '想重拉最近 72 小时漏采的群消息，点「立即出报」为什么没全拉回来？',
            a: '补采请点击大屏右上角「立即出报」右侧紧邻的「补采」按钮（或在「调度中心」点顶部「手动补采 / 指定窗口」），选择「近 72 小时（推荐补采）」或自定义 1~744 小时。手动运行会强制跳过群游标全量重拉并自动去重。',
            to: '/schedules',
            toLabel: '打开调度中心补采',
          },
          {
            q: '点 Codex CLI / Antigravity CLI 测试调用，提示「没有找到命令」或旧路径已失效？',
            a: '前往「智能体」页选中对应 CLI 提供方，查看下方「本机 CLI 自动探测」卡片并点「自动探测」。系统会实时扫描进程 PATH 与 Windows 注册表最新 PATH（免重启生效）；若之前锁定了已卸载工具的旧路径，点「还原默认名」或对新路径点「一键填入」再点「保存」即可。',
            to: '/agents',
            toLabel: '去智能体页探测',
          },
          {
            q: 'Antigravity CLI 提示沙盒目录配置违规怎么办？',
            a: '安全红线严禁将 llm.agy_cli.sandbox_dir 指向用户主目录或全局 ~/.gemini/，避免污染日常登录态。将「独立沙盒配置目录」留空即可自动使用安全的 data/tmp/agy_cli_sandbox 独立目录。',
            to: '/agents',
            toLabel: '修复 AGY 沙盒配置',
          },
          {
            q: 'SMTP 邮箱推送提示「邮箱登录失败」或「加密握手失败」？',
            a: '1) 登录失败：密码栏必须填邮箱开启 SMTP 后生成的「授权码 / 应用专用密码」，绝不是邮箱登录密码；2) 加密握手失败：465 端口必须配「SSL（465）」，587 端口必须配「STARTTLS（587）」。',
            to: '/channels',
            toLabel: '核对邮箱通道',
          },
          {
            q: 'OpenAI 兼容接口点击「拉取模型列表」失败（404 / 401 / 连接失败）？',
            a: '401/403 表示 API Key 无效或未填；连接失败请检查本机 Magpie (:3425) / Ollama (:11434) 是否已启动或接口地址是否拼错；部分中转站关闭了 /models（返回 404），直接在上方「模型」输入框手打模型名保存即可。',
            to: '/agents',
            toLabel: '检查模型配置',
          },
          {
            q: '配好了 AI 模型或本机 CLI，但报告里还是「离线规则摘录」？',
            a: '90% 的原因是「智能体」页右侧的「云端同意」开关未打开！未同意前系统强制保护隐私，自动退回离线规则提取（本机 Codex / AGY / Claude CLI 同样需要开启云端同意）。打开开关后再运行即可。',
            to: '/agents',
            toLabel: '开启云端同意',
          },
          {
            q: '每天 08:00 到了但定时任务没有自动出报？',
            a: '直接双击打开的模式在关闭大屏 20 秒后会停止后台服务。要让定时任务准点触发，请保持大屏开启，或在项目根目录执行 scripts\\install-autostart.ps1 开启开机常驻后台；关机错过的任务在 36 小时内重启时会自动补跑。',
            to: '/schedules',
            toLabel: '查看调度中心',
          },
          {
            q: '推送通道报「429 / 900 频率超限」或「该报告已投递过」；涉密 NDA 群在大屏查不到？',
            a: 'Server酱免费版每日限 5 条、PushPlus 同内容 1 小时限 3 条，触限后次日或 1 小时恢复；提示「已投递过」是幂等防重保护，验证配置请点「发送测试」。标记「涉密 NDA」的群在大屏和公开搜索中不可见属于四闸物理级隔离的正常保护，涉密内容会单独生成涉密内参。',
            to: '/channels',
            toLabel: '管理推送通道',
          },
        ],
      },
    ],
  },
]

const SOURCE_TOPIC_ID_BY_PLATFORM: Record<string, string> = {
  wechat: 'src-wechat',
  feishu: 'src-feishu',
  qq: 'src-qq',
  wecom: 'src-wecom',
  dingtalk: 'src-dingtalk',
}

/** 根据情报源平台返回对应的单页内嵌教程（与 /guide 共用同一份数据源，杜绝重复维护） */
export function getSourceGuideTopic(platform: string): GuideTopic | null {
  const targetId = SOURCE_TOPIC_ID_BY_PLATFORM[platform]
  if (!targetId) return null
  const sec = GUIDE_SECTIONS.find((s) => s.id === 'sources')
  return sec?.topics.find((t) => t.id === targetId) ?? null
}

/** 按推送通道 kind 精确提取对应的字段填法与密钥查法，用于通道弹窗左右对照填写 */
export function getChannelGuideTopic(kind: string): GuideTopic | null {
  const sec = GUIDE_SECTIONS.find((s) => s.id === 'channels')
  if (!sec) return null
  if (kind === 'matrix') {
    return sec.topics.find((t) => t.id === 'ch-matrix') ?? null
  }
  const needle = `(${kind})`
  for (const topic of sec.topics) {
    const tables = [...(topic.table ? [topic.table] : []), ...(topic.tables ?? [])]
    const matched = tables.find((tb) => tb.title?.includes(needle))
    if (matched) {
      const callouts = [...(topic.callout ? [topic.callout] : []), ...(topic.callouts ?? [])]
      const cleanLabel = (matched.title ?? topic.title)
        .replace(/^\d+\)\s*/, '')
        .split(/\s*[—–-]\s*/)[0]
        .replace(/\s*\([a-z0-9_]+\)\s*$/i, '')
        .trim()
      return {
        id: `inline-ch-${kind}`,
        title: matched.title ?? topic.title,
        shortLabel: cleanLabel || topic.shortLabel,
        icon: topic.icon,
        badge: '字段与密钥查法',
        summary: topic.summary,
        tables: [matched],
        callouts: callouts.length ? callouts : undefined,
      }
    }
  }
  return sec.topics.find((t) => t.id === 'ch-matrix') ?? null
}
