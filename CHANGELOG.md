# 更新日志（CHANGELOG）

本项目遵循清晰的版本迭代记录。公开版本与开源仓、GitHub Release 及 Windows 免环境绿色包保持严格同步。

Copyright (c) 2026 绍兴市柯桥区禾杨智绘软件开发工作室 (Heyang Zhihui Software Studio) & Merziller.

---

## v2.2 (2026-12-05)

### 新增与优化
- **本机 CLI 自动探测与调用契约修复（Cherry Studio / PATH / npm 通用）**
  - 新增 `bureau/llm/cli_detect.py` 与 `GET /api/config/llm/detect-cli` 接口，支持自动扫描 `PATH`、Cherry Studio 工具链（`%APPDATA%\CherryStudio\Toolchain\mise\installs\` 最高版本号优先于 `shims`，跳过 `.old` 备份文件）、全局 `npm` 与用户安装目录。
  - 后端 `codex_cli` / `agy_cli` / `claude_code` 在保留默认命令名（如 `codex`、`agy`）时自动回落使用探测到的最高版本可执行文件；前端「智能体」页提供一键「自动探测」与一键填入。
  - 修复 `agy 1.5.x` 命令行参数解析顺序（`--output-format json` 与 `--disable-slash-commands` 前置，提示词改用 `-p=<prompt>`），并保留 AGY 独立沙盒隔离校验（严禁污染 `~/.gemini/`）。
  - 修复 `codex` CLI JSONL 输出解析，兼容非致命 `item.completed` warning 项并正确提取 `agent_message` 与 token 用量。
- **OpenAI 兼容接口实时拉取 `/models` 与筛选**
  - 新增 `fetch_openai_models` / `parse_models_payload` 及 `POST /api/config/llm/models` 路由：支持留空或掩码 `api_key` 自动复用已保存密钥、回环地址自动绕过系统代理劫持、不带 `/v1` 返回 404 时自动尝试 `/v1/models`、兼容 `{data}` / `{models}` / 顶层数组响应，错误提示严格脱敏不泄露明文密钥。
  - 前端「智能体」页新增「拉取模型列表」、关键词实时筛选与下拉选择，同时保留手动输入框，兼容未开放 `/models` 的中转服务。
- **研究区解除 DeepSeek 误导并内置 GitHub Token 获取教程**
  - 专题与联网研究区明确展示当前激活主模型，默认 `follow_llm` 跟随上方主模型（Magpie / OpenAI 兼容 / Anthropic / Claude / Codex / AGY 通用），彻底消除“必须配置 DeepSeek”的误导；独立 `deepseek_api_key` 仅在选择 DeepSeek Search 模式时按需显示。
  - 内置零高危写权限的 GitHub Token 获取教程（Fine-grained `Public Repositories (read-only)` 与 Classic 空权限两种方案），直达 GitHub 创建页，一键将限额从 60 次/小时提升至 5000 次/小时。
- **内置 6 大板块赛博风新手使用教程与静态文档同步**
  - 前端新增 `/guide` 路由与 `GuideView.vue`（侧栏导航 + 顶栏「新手教程」快捷入口），内置 5 分钟极速路线图、6 大板块（极速上手、情报源接入、调度中心、推送通道、智能体与 CLI、专题研究/OCR/系统与排错 FAQ）、实时关键词搜索、步骤折叠与一键直达配置页按钮。
  - 根目录 `新手使用说明.md` 与 `新手使用说明.html` 完整同步更新至 v2.2，支持离线直接阅读。
- **版本统一与双仓安全同步加固**
  - 统一 `bureau/__init__.py`、`web/package.json`、前端视图与新手说明至 v2.2（`2.2.0`）。
  - 加固 `scripts/sync-to-live.ps1`：根级目录排除改为完整绝对路径，避免误排除 `web/src/mock/data`；哈希校验改为 `FileShare.ReadWrite` 共享只读打开，支持服务运行期间安全校验 SQLite 数据库哈希零改动。

### 测试与安全门禁
- 新增 `tests/test_v2_2_cli_models_research.py`，全量单元测试扩展至 **449 passed (100% PASS)**。
- 通过 `scripts/release_guard.py` 隐私门禁扫描（0 敏感信息 / 0 数据库 / 0 密钥泄漏）。

---

## v2.1 (2026-12-03)

- **涉密四闸隔离（DB v3）**：支持按群标记「🔒 涉密 NDA」，全链路（合并、缓存、FTS5 公开索引、SSE 流、Word 导出、公开网盘进货流）强锁 `WHERE confidential = 0`，涉密内参独立输出。
- **模型通道扩展**：OpenAI 兼容预设置顶本机 Magpie（`http://127.0.0.1:3425/v1`）与禾杨算力（`https://api.heyangai.com/v1`）；新增 `codex_cli` 与 `agy_cli`（强制独立隔离沙盒）。
- **篇数与预算护栏**：`pipeline.max_features` 开放 `0~200`（默认 `0` 自动成篇），配套 `max_tokens_per_run` 与 `max_duration_sec`；联网研究默认 `follow_llm`。
- **商业热度与合规风险分离打分**：新增 `10 网盘拉新与副业实操` 与 `11 轻纺面料与垂直电商` 分类，分别计算 `arbitrage_score` 与 `compliance_risk_score`。
- **可选只读采集与跨进程接口**：新增钉钉 `dws_cli`、企微归档导入 `wecom.archive_import`、公开网盘进货流 `/api/v2/netdisk-feed`、Word 导出 `/api/v2/export-docx`、零外网黑白 PNG 二维码 `/api/v2/auth/qr`。
- **双仓同步与发布门禁**：新增 `scripts/sync-to-live.ps1` 与 `scripts/release_guard.py`。

---

## v2.0

- 升级跨群话题聚合与 12 板块「每日风向标」离线 HTML 报告。
- 引入跨天沉淀的知识库（SQLite FTS5 全文检索 + 历史版本留存）、专题联网研究与图片 OCR / 文档解析。

---

## v1.0

- 首个开源版本：支持微信 / QQ / 飞书只读采集、12 阶段情报流水线、多通道推送与 Vue 3 赛博风作战大屏。
